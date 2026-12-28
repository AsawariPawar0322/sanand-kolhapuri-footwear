# Sanand Kolhapuri Footwear — Public Launch & Deployment Guide

Everything is ready to deploy publicly for **Customers**, **Workshop Owner (Bhanudas)**, and **Delivery Partners** with real online payments (Razorpay) and Cash on Delivery (COD).

---

## 1. One-Click Hosting + HTTPS (Required for Razorpay)
- **Render (recommended):** Connect this repo to Render — the included [`render.yaml`](./render.yaml) builds [`Dockerfile`](./Dockerfile), auto-generates `SECRET_KEY`, sets `ENVIRONMENT=production` and `DEMO_MODE=false`, and health-checks `/api/health`.
- **Railway / Fly.io / VPS:** Build using [`Dockerfile`](./Dockerfile) or run [`Procfile`](./Procfile):
  ```bash
  uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000}
  ```
- **Database:** Use **PostgreSQL** in production (`DATABASE_URL=postgresql://...`). `Dockerfile` installs `psycopg2-binary` automatically. (SQLite is fine only for local dev or single-disk testing.)

---

## 2. Production Environment Variables
Copy `.env.example` to `.env` (or configure in your host's dashboard):
- `ENVIRONMENT=production` — hides `/docs`, `/redoc`, and `/openapi.json`; enables `Strict-Transport-Security`.
- `DEMO_MODE=false` — hides demo login cards, disables sandbox mock payments, and requires real Razorpay keys or COD.
- `ALLOW_SEED_IN_PRODUCTION=false` — prevents demo accounts with default passwords from being created automatically in production.
- `SECRET_KEY=<min 32 random chars>` — generate via:
  ```bash
  python -c "import secrets; print(secrets.token_urlsafe(48))"
  ```
- `SITE_URL=https://yourdomain.in`
- `CORS_ORIGINS=https://yourdomain.in,https://www.yourdomain.in`
- `CONTACT_EMAIL`, `CONTACT_PHONE`, `WORKSHOP_ADDRESS` — shown automatically on `/policies.html` and printable customer receipts.
- `COD_ENABLED=true` (or `false` for prepaid-only).

---

## 3. Activate Razorpay (Live UPI / Cards / Netbanking / Wallets)
1. Complete business KYC at https://dashboard.razorpay.com/.
   - Live policy pages are built in at `/policies.html` (Shipping, Cancellation/Refunds, Privacy, Terms, Contact). Update `CONTACT_EMAIL`, `CONTACT_PHONE`, and `WORKSHOP_ADDRESS` in your env vars before KYC review.
2. Verify end-to-end with **Test Keys** (`rzp_test_...`) first:
   - `RAZORPAY_KEY_ID`
   - `RAZORPAY_KEY_SECRET`
3. Configure a **Webhook** in Razorpay Dashboard:
   - URL: `https://yourdomain.in/api/payments/webhook`
   - Events: `payment.captured`, `payment.failed`
   - Set the matching secret in `RAZORPAY_WEBHOOK_SECRET`.
4. Switch to **Live Keys** (`rzp_live_...`).

---

## 4. Built-In Launch Safeguards
- **Auth & Rate Limiting:** Case-insensitive email login, bcrypt password hashing, per-IP/email sliding-window rate limits (`429`) on `/api/auth/login` and `/api/auth/register`, and authenticated `POST /api/auth/change-password` (plus **Security & Password** card in Customer Portal).
- **Zero Static Credential Leaks:** `login.html` ships empty inputs and hides demo buttons unless `/api/config/public` explicitly returns `demo_mode: true`.
- **Headers & Caching:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `Strict-Transport-Security` (prod), `/assets/*` 24-hour cache, `.html` `no-cache`, and dev file `/test_orders.js` blocked (`404`).
- **SEO & Fallbacks:** Meta descriptions, Open Graph tags, `robots.txt`, `sitemap.xml`, branded `404.html`, and live DB health probe at `/api/health`.

---

## 5. Final Owner Checklist Before Sharing the Public URL
1. Rotate all seeded passwords immediately (Owner & delivery accounts) via `POST /api/auth/change-password` or Customer Portal **My Profile → Security & Password**.
2. Confirm stock counts and prices in **Products** (`/products.html`) and delivery partner availability in **Deliveries** (`/deliveries.html`).
3. Update `frontend/sitemap.xml` `<loc>` URLs to your real HTTPS domain (e.g. `https://yourdomain.in/product.html?id=1`).
4. Replace `frontend/assets/size-guide.webm` with a real workshop measuring video anytime (keep the same filename).
5. Never commit `.env` or share `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`, or `SECRET_KEY`.
