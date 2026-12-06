# Mkulima KTDA & Tea SACCO Platform

Unified KTDA & Tea SACCO **Admin Web Application** (`Flask` + `Flask-Login` + `SQLAlchemy`) paired with a **bilingual (`EN` / `SW`) USSD (`*384*XXXX#`)** and **single-page (`<= 160` char) SMS** gateway for smallholder tea farmers.

> **Architecture Policy:** Zero farmer-facing web pages or logins. Staff interact via the RBAC-protected Admin Web Console (`clerk`, `manager`, `admin`); farmers interact exclusively via USSD and SMS.

---

## Key Features
- **Strict RBAC (`clerk`, `manager`, `admin`):**
  - `clerk`: Green Leaf Weighing (`/leaf-sales`) only.
  - `manager`: Operations Dashboard, Factory Out-Turn Reconciliation, SACCO Rules & Settlements, SMS Advisories & Holidays, and USSD Simulator.
  - `admin`: Full access + Settings (`About Mkulima App`).
- **Hardcopy-Equivalent Weighing Receipts:** Daily green leaf SMS slips mirror physical KTDA receipts (`gross_kg`, `tare_kg`, `reject_kg`, `net_kg`, ref, center, grower) with zero balance or KES leaks.
- **Exact `Decimal` SACCO Waterfall & Ledger:** Cess → Input Credits → Mandatory Shares → SACCO Loans → Net Wallet (`0.01 ROUND_HALF_UP`), backed by immutable `WalletLedger` entries.
- **M-Pesa Daraja STK Push & B2C:** Idempotent callbacks with automatic wallet reversal on failed B2C payouts.
- **Bilingual USSD & Holiday Scheduler:** Interactive `*384*XXXX#` menu and APScheduler Kenyan public holiday dispatches.

---

## Local Setup (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python seed.py
python app.py
```

Open `http://127.0.0.1:5000/login` and sign in with:
- **Admin:** `admin` / `Admin@2026`
- **Manager:** `manager1` / `Manager@2026`
- **Clerk:** `clerk` / `Clerk@2026`

Run the automated end-to-end verification suite:
```powershell
.\.venv\Scripts\python.exe tests\verify_system.py
```

---

## Deploying to Render

This repository includes [render.yaml](render.yaml) (Render Blueprint) with:
- A Python Web Service (`gunicorn app:app --workers 1 --threads 4 --bind 0.0.0.0:$PORT`, single worker so APScheduler runs once).
- Health check endpoint at `/healthz`.
- Runs on SQLite out of the box, or set `DATABASE_URL` in Render's **Environment** tab to connect a PostgreSQL database (e.g., Neon, Supabase, or Render Postgres).

### Steps on Render.com
1. Click **New + → Blueprint** and connect your private GitHub repository (`Felixomariba4/Mkulima`, branch `main`).
2. Click **Apply** — Render will deploy `mkulima-sacco`.
3. Once deployed, set `MPESA_CALLBACK_BASE_URL` in Render's **Environment** tab to your live service URL (e.g., `https://mkulima-sacco.onrender.com`).
4. When ready for production SMS/M-Pesa, switch `AT_MODE=live` / `MPESA_MODE=live` and add your Africa's Talking and Safaricom Daraja credentials.
