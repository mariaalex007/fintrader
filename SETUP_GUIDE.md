# FinTrader — Complete Setup & Deployment Guide

## How the login flow works (and why it was breaking before)

```
User clicks "Login with Zerodha"
        │
        ▼
Browser redirects to:
  https://kite.zerodha.com/connect/login?api_key=YOUR_KEY&v=3
        │
        ▼
User logs in on Zerodha with credentials + OTP
        │
        ▼
Zerodha redirects back to YOUR Redirect URL with the request_token:
  https://fintrader.com/login?request_token=ABC123&status=success
        │                        ─────────────────
        │                        THIS must match exactly what you
        │                        set in developers.kite.trade/apps
        ▼
login.html loads, JavaScript detects request_token in the URL
        │
        ▼
JS automatically POSTs { request_token } to /auth on your server
        │
        ▼
/auth calls kite.generate_session() with your API_SECRET (server-side)
  → gets back the access_token
  → sets Flask session as authenticated
        │
        ▼
Returns success → JS redirects to / → Dashboard loads
```

### Why it broke before

The Redirect URL in Zerodha was set to `http://127.0.0.1` (localhost).
On Render, the live URL is `https://fintrader.com/login`.
Zerodha was sending the request_token back to localhost — which doesn't
exist on the cloud server — so the login never completed.

---

## Step 1 — Set up the Redirect URL on Zerodha (DO THIS FIRST)

1. Go to https://developers.kite.trade/apps
2. Log in with your Zerodha account
3. Click on your Kite Connect app
4. Click **Edit**
5. Find the **Redirect URL** field
6. Delete whatever is there and type EXACTLY:

        https://fintrader.com/login

   - No trailing slash
   - Must be https (not http)
   - Must include /login at the end
   - Must match your actual domain exactly

7. Click **Save**

> If you are testing locally first, you need TWO entries or you
> change it back and forth. For local testing set it to:
>   http://127.0.0.1:5000/login
> For production set it to:
>   https://fintrader.com/login

---

## Step 2 — Project structure

After downloading, your folder must look exactly like this:

```
fintrader/
├── templates/
│   ├── login.html
│   └── index.html
├── app.py
├── Procfile
├── requirements.txt
├── .gitignore
└── .env.example
```

The `templates/` folder is required — Flask will not find
login.html or index.html if they are in the root folder.

---

## Step 3 — Push to GitHub

```bash
cd fintrader
git init
git add .
git status          # verify .env is NOT listed
git commit -m "FinTrader initial commit"

# Create a new repo at github.com first, then:
git remote add origin https://github.com/YOUR_USERNAME/fintrader.git
git branch -m main
git push -u origin main
```

---

## Step 4 — Deploy on Render

1. Go to https://render.com — create a free account
2. Click **New → Web Service**
3. Connect your GitHub account, select the `fintrader` repo
4. Fill in:

   | Field            | Value                                          |
   |------------------|------------------------------------------------|
   | Name             | fintrader                                      |
   | Environment      | Python 3                                       |
   | Region           | Singapore (fastest to India)                   |
   | Branch           | main                                           |
   | Build Command    | pip install -r requirements.txt                |
   | Start Command    | gunicorn -w 2 --threads 2 -b 0.0.0.0:$PORT app:app |
   | Instance Type    | Free                                           |

5. **Before clicking Deploy** — scroll down to **Environment** and add these variables:

   | Key                    | Value                              |
   |------------------------|------------------------------------|
   | SECRET_KEY             | any long random string             |
   | ZERODHA_API_KEY        | your API key from Kite Connect     |
   | ZERODHA_API_SECRET     | your API secret from Kite Connect  |

6. Click **Create Web Service**. Wait 1–2 minutes for the first deploy.

---

## Step 5 — Connect fintrader.com

1. On Render, go to your service → **Settings → Custom Domains**
2. Click **Add a custom domain**, type `fintrader.com`, click Add
3. Render shows you the DNS record to add
4. Go to your domain registrar (GoDaddy / Namecheap / etc.)
5. Add a **CNAME** record:
   - Name:  `www`
   - Value: `fintrader.onrender.com`
6. For the root domain (`fintrader.com` without www), add an **A record**
   pointing to the IP Render shows you
7. Wait 5–30 minutes for DNS to propagate
8. Render auto-issues a free SSL certificate

---

## Step 6 — Test end to end

1. Open https://fintrader.com
2. Click **Login with Zerodha**
3. Log in with your Zerodha credentials + OTP
4. You should be redirected back and see the dashboard automatically
5. Type a stock symbol (e.g. RELIANCE), enter an SL price, click Place Order
6. Watch the positions table — it updates every 60 seconds
7. The bot auto-exits at +2% profit or -1% loss

---

## Troubleshooting

| Problem | Fix |
|---------|-----|
| Blank page after Zerodha login | Redirect URL in Kite Connect app is wrong. Must be exactly `https://fintrader.com/login` |
| "ZERODHA_API_SECRET is not set" | You forgot to add it in Render's Environment Variables |
| "Internal Server Error" | Go to Render → Logs. Usually a missing env var or import error |
| Login works locally but not on Render | You set Redirect URL to `http://127.0.0.1:5000/login` — change it to `https://fintrader.com/login` |
| Site goes to sleep after idle | Render free tier sleeps after 15 min inactivity. Use a free uptime monitor (UptimeRobot) to ping it every 5 min, or upgrade to Render paid ($7/mo) |
| Order placed but position stuck on PENDING | Normal — it stays PENDING until the stock price hits your SL trigger price and the order fills |
