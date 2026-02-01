"""
FinTrader — Zerodha Kite Trading Bot
=====================================
Full automatic OAuth login → SL order placement → position monitor → auto exit.

Environment variables required (set these in Render dashboard):
    SECRET_KEY              – any long random string
    ZERODHA_API_KEY         – from developers.kite.trade/apps
    ZERODHA_API_SECRET      – from developers.kite.trade/apps

Optional (defaults shown):
    PROFIT_TARGET           – 2.0   (exit at +2%)
    STOPLOSS                – 1.0   (exit at -1%)
    CHECK_INTERVAL          – 10    (seconds between price checks)
"""

import os, threading, time, logging
from datetime import datetime
from flask import Flask, render_template, request, jsonify, session, redirect, url_for
from kiteconnect import KiteConnect

# ─── App & config ────────────────────────────────────────────────────────────
app = Flask(__name__)
app.secret_key     = os.environ.get("SECRET_KEY", "dev-key-replace-in-prod")
API_KEY            = os.environ.get("ZERODHA_API_KEY", "")
API_SECRET         = os.environ.get("ZERODHA_API_SECRET", "")
PROFIT_TARGET      = float(os.environ.get("PROFIT_TARGET", "2.0"))
STOPLOSS           = float(os.environ.get("STOPLOSS", "1.0"))
CHECK_INTERVAL     = int(os.environ.get("CHECK_INTERVAL", "10"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

# ─── Global trading state ───────────────────────────────────────────────────
kite: KiteConnect | None = None
active_positions: dict   = {}
position_lock            = threading.Lock()
monitoring_active        = False


# ═══════════════════════════════════════════════════════════════════════════════
# Position dataclass
# ═══════════════════════════════════════════════════════════════════════════════
class Position:
    def __init__(self, symbol, sl_price, quantity, order_id):
        self.symbol         = symbol
        self.sl_price       = sl_price
        self.buy_price      = 0.0
        self.quantity       = quantity
        self.order_id       = order_id
        self.current_price  = 0.0
        self.pnl            = 0.0
        self.pnl_pct        = 0.0
        self.status         = "PENDING"          # PENDING → ACTIVE → CLOSED
        self.entry_time     = datetime.now()
        self.exit_time      = None
        self.exit_price     = None
        self.exit_reason    = None

    def to_dict(self):
        return {
            "symbol":       self.symbol,
            "sl_price":     round(self.sl_price, 2),
            "buy_price":    round(self.buy_price, 2) if self.buy_price else 0,
            "current_price":round(self.current_price, 2),
            "quantity":     self.quantity,
            "pnl":          round(self.pnl, 2),
            "pnl_pct":      round(self.pnl_pct, 2),
            "status":       self.status,
            "entry_time":   self.entry_time.strftime("%H:%M:%S"),
            "exit_time":    self.exit_time.strftime("%H:%M:%S") if self.exit_time else None,
            "exit_price":   round(self.exit_price, 2) if self.exit_price else None,
            "exit_reason":  self.exit_reason,
        }


# ═══════════════════════════════════════════════════════════════════════════════
# Kite helpers
# ═══════════════════════════════════════════════════════════════════════════════
def init_kite(access_token):
    """Point the global kite client at a fresh access token. Returns (ok, profile_or_error)."""
    global kite
    try:
        kite = KiteConnect(api_key=API_KEY)
        kite.set_access_token(access_token)
        profile = kite.profile()
        logging.info("Authenticated as %s", profile["user_name"])
        return True, profile
    except Exception as exc:
        logging.error("init_kite failed: %s", exc)
        return False, str(exc)


def place_sl_order(symbol, sl_price, quantity):
    try:
        oid = kite.place_order(
            variety=kite.VARIETY_REGULAR,
            exchange=kite.EXCHANGE_NSE,
            tradingsymbol=symbol,
            transaction_type=kite.TRANSACTION_TYPE_BUY,
            quantity=quantity,
            product=kite.PRODUCT_MIS,
            order_type=kite.ORDER_TYPE_SL,
            price=sl_price,
            trigger_price=sl_price,
            validity=kite.VALIDITY_DAY,
        )
        logging.info("SL order placed: %s | %s @ %s", oid, symbol, sl_price)
        return oid
    except Exception as exc:
        logging.error("place_sl_order failed: %s", exc)
        return None


def get_ltp(symbol):
    try:
        return kite.ltp(f"NSE:{symbol}")[f"NSE:{symbol}"]["last_price"]
    except Exception as exc:
        logging.error("get_ltp(%s): %s", symbol, exc)
        return None


def get_order_status(order_id):
    try:
        hist = kite.order_history(order_id)
        return hist[-1] if hist else None
    except Exception as exc:
        logging.error("order_history(%s): %s", order_id, exc)
        return None


def exit_position(symbol, reason):
    pos = active_positions[symbol]
    try:
        kite.place_order(
            variety=kite.VARIETY_REGULAR,
            exchange=kite.EXCHANGE_NSE,
            tradingsymbol=symbol,
            transaction_type=kite.TRANSACTION_TYPE_SELL,
            quantity=pos.quantity,
            product=kite.PRODUCT_MIS,
            order_type=kite.ORDER_TYPE_MARKET,
        )
        pos.status      = "CLOSED"
        pos.exit_time   = datetime.now()
        pos.exit_price  = pos.current_price
        pos.exit_reason = reason
        logging.info("EXIT %s — %s | P&L ₹%.2f", symbol, reason, pos.pnl)
    except Exception as exc:
        logging.error("exit_position(%s): %s", symbol, exc)


# ═══════════════════════════════════════════════════════════════════════════════
# Background monitor thread
# ═══════════════════════════════════════════════════════════════════════════════
def _monitor():
    global monitoring_active
    logging.info("Monitor thread started")
    while monitoring_active:
        if not kite:
            time.sleep(5)
            continue
        try:
            with position_lock:
                for sym, pos in active_positions.items():
                    if pos.status == "CLOSED":
                        continue

                    # ── check if pending order has filled ──
                    if pos.status == "PENDING":
                        st = get_order_status(pos.order_id)
                        if st and st["status"] == "COMPLETE":
                            pos.buy_price = float(st["average_price"])
                            pos.status    = "ACTIVE"
                            logging.info("FILLED %s @ ₹%.2f", sym, pos.buy_price)
                        continue          # nothing more to do while pending

                    # ── active position: track price ──
                    ltp = get_ltp(sym)
                    if ltp is None:
                        continue
                    pos.current_price = ltp
                    pos.pnl           = (ltp - pos.buy_price) * pos.quantity
                    pos.pnl_pct       = ((ltp - pos.buy_price) / pos.buy_price) * 100

                    if pos.pnl_pct >= PROFIT_TARGET:
                        exit_position(sym, f"TARGET +{PROFIT_TARGET}%")
                    elif pos.pnl_pct <= -STOPLOSS:
                        exit_position(sym, f"STOPLOSS -{STOPLOSS}%")
        except Exception as exc:
            logging.error("Monitor loop error: %s", exc)
        time.sleep(CHECK_INTERVAL)
    logging.info("Monitor thread stopped")


def start_monitor():
    global monitoring_active
    if not monitoring_active:
        monitoring_active = True
        threading.Thread(target=_monitor, daemon=True).start()


# ═══════════════════════════════════════════════════════════════════════════════
# Flask routes
# ═══════════════════════════════════════════════════════════════════════════════

# ── / ────────────────────────────────────────────────────────────────────────
@app.route("/")
def index():
    if "authenticated" not in session:
        return redirect(url_for("login"))
    return render_template("index.html")


# ── /login ───────────────────────────────────────────────────────────────────
# This is BOTH:
#   a) the page that shows the "Login with Zerodha" button, AND
#   b) the URL Zerodha redirects back to after the user authenticates.
#
# When Zerodha redirects here it appends ?request_token=XXX&status=success.
# The JavaScript in login.html detects that on page load and automatically
# POSTs the request_token to /auth.  No manual action needed.
# ─────────────────────────────────────────────────────────────────────────────
@app.route("/login")
def login():
    if "authenticated" in session:
        return redirect(url_for("index"))
    return render_template("login.html", api_key=API_KEY)


# ── /auth (POST) ─────────────────────────────────────────────────────────────
# Receives { request_token } from login.html's JS.
# Exchanges it for an access_token using the API secret (server-side only).
# ─────────────────────────────────────────────────────────────────────────────
@app.route("/auth", methods=["POST"])
def auth():
    try:
        req_token = (request.json or {}).get("request_token", "").strip()
        if not req_token:
            return jsonify(status="error", message="request_token missing")
        if not API_SECRET:
            return jsonify(status="error", message="ZERODHA_API_SECRET env var is not set")

        # Exchange request_token → access_token (uses API_SECRET)
        tmp   = KiteConnect(api_key=API_KEY)
        data  = tmp.generate_session(req_token, api_secret=API_SECRET)
        token = data["access_token"]
        logging.info("Token exchanged successfully")

        # Initialise global kite client
        ok, result = init_kite(token)
        if not ok:
            return jsonify(status="error", message=result)

        # Persist in Flask session
        session["authenticated"] = True
        session["access_token"]  = token
        session["user_name"]     = result["user_name"]

        start_monitor()
        return jsonify(status="success", message=f"Welcome {result['user_name']}!", user=result["user_name"])

    except Exception as exc:
        logging.error("/auth error: %s", exc)
        return jsonify(status="error", message=str(exc))


# ── /place_order (POST) ─────────────────────────────────────────────────────
@app.route("/place_order", methods=["POST"])
def place_order():
    if "authenticated" not in session:
        return jsonify(status="error", message="Not logged in")
    try:
        body     = request.json or {}
        symbol   = body.get("symbol", "").upper().strip()
        sl_price = float(body.get("sl_price", 0))
        qty      = int(body.get("quantity", 1))

        if not symbol:
            return jsonify(status="error", message="Stock symbol is required")
        if sl_price <= 0:
            return jsonify(status="error", message="SL price must be > 0")
        if qty <= 0:
            return jsonify(status="error", message="Quantity must be > 0")

        with position_lock:
            if symbol in active_positions and active_positions[symbol].status != "CLOSED":
                return jsonify(status="error", message=f"An open position already exists for {symbol}")

        oid = place_sl_order(symbol, sl_price, qty)
        if not oid:
            return jsonify(status="error", message="Order placement failed — check Render logs")

        with position_lock:
            active_positions[symbol] = Position(symbol, sl_price, qty, oid)

        return jsonify(status="success", message=f"SL order placed for {symbol} @ ₹{sl_price}", order_id=oid)

    except (ValueError, TypeError) as exc:
        return jsonify(status="error", message=f"Invalid input: {exc}")
    except Exception as exc:
        logging.error("place_order: %s", exc)
        return jsonify(status="error", message=str(exc))


# ── /get_positions (GET) ─────────────────────────────────────────────────────
@app.route("/get_positions")
def get_positions():
    with position_lock:
        rows = [p.to_dict() for p in active_positions.values()]
    return jsonify(status="success", positions=rows, timestamp=datetime.now().strftime("%H:%M:%S"))


# ── /logout ──────────────────────────────────────────────────────────────────
@app.route("/logout")
def logout():
    global monitoring_active
    monitoring_active = False
    session.clear()
    return redirect(url_for("login"))


# ─── local dev entry point ───────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 55)
    print("  FinTrader — local dev server")
    print(f"  API Key    : {'✓' if API_KEY else '✗ set ZERODHA_API_KEY'}")
    print(f"  API Secret : {'✓' if API_SECRET else '✗ set ZERODHA_API_SECRET'}")
    print("  URL        : http://localhost:5000")
    print("=" * 55)
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
