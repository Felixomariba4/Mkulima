# Mkulima KTDA & Tea SACCO — Build & Architecture Tracker

**Last Audited:** 2026-12-06  
**Repository:** `Felixomariba4/Mkulima` (private)

---

## 1. Architectural Compliance Audit

| Guardrail | Status | Verification Notes |
|---|---|---|
| **Single Admin Web App Only (Zero Farmer Website)** | `[x] VERIFIED` | All HTML routes (`/dashboard`, `/leaf-sales`, `/factory`, `/sacco-rules`, `/advisories`, `/ussd-tester`) require `@login_required` (`AdminUser`). `/` redirects to `/login`. `/api/*` exposes only USSD and Daraja M-Pesa machine webhooks. Zero farmer web templates exist in `/templates/`. |
| **Business Logic Isolated in `/services/`** | `[x] VERIFIED` (with minor note) | SMS formatting/limits, Daraja STK/B2C & auto-reversals, SACCO deduction waterfall, USSD state machine, and APScheduler jobs all live in `/services/`. *(Minor note: `leaf_sales()` and `factory()` in `app.py` perform simple inline `Decimal` subtraction/out-turn ratio math when saving form entries; no SMS formatting or M-Pesa calculation exists in `app.py`.)* |
| **Weighing Receipt Balance-Visibility Rule** | `[x] VERIFIED` | `send_weighing_receipt` in `services/sms_advisory_service.py` emits hardcopy slip fields only (`gross_kg`, `tare_kg`, `reject_kg`, `net_kg`, ref, center, grower) with zero balances or KES estimates. |
| **160-Char Single-Page Bilingual SMS (`EN`/`SW`)** | `[x] VERIFIED` | Enforced via `enforce_sms_limit(..., MAX_SMS_LENGTH=160)` in `services/sms_advisory_service.py`. |
| **Exact `Decimal` Double-Entry Ledger** | `[x] VERIFIED` | `q_money` (`0.01`, `ROUND_HALF_UP`) and immutable `WalletLedger` entries implemented across `models.py`, `services/mpesa_service.py`, and `services/settlement_service.py`. |

---

## 2. Modular Directory & File Status

### Root (`/`)
- `[x] BUILT` — `app.py` (Flask app factory, Admin-only routes, `/api/ussd`, `/api/mpesa/*` webhooks) — **see Section 3 for 1 bug fix needed in `factory()`**
- `[x] BUILT` — `models.py` (SQLAlchemy ORM, `WalletLedger`, `MpesaTransaction`, `GreenLeafDelivery`, `FactoryProductionLog`, `SaccoRuleConfig`, `SettlementRun`, etc.)
- `[x] BUILT` — `seed.py` (Idempotent Kenyan sample data, admin user, buying centers, farmers, SACCO rules, holidays, advisory templates)
- `[x] BUILT` — `config.py` (Environment-driven Flask, AT, and Daraja configuration)
- `[x] BUILT` — `requirements.txt`
- `[x] BUILT` — `.env.example`
- `[x] BUILT` — `AGENTS.md`
- `[x] BUILT` — `.gitignore`
- `[x] BUILT` — `README.md`
- `[x] BUILT` — `render.yaml` (Render Blueprint: single-worker Gunicorn + `/healthz`)

### Services (`/services/`)
- `[x] BUILT` — `services/__init__.py`
- `[x] BUILT` — `services/sms_advisory_service.py` (Africa's Talking SMS gateway + bilingual `<= 160` char templates)
- `[x] BUILT` — `services/mpesa_service.py` (Safaricom Daraja STK Push, B2C, idempotent callbacks, automatic B2C failure reversals)
- `[x] BUILT` — `services/settlement_service.py` (Exact `Decimal` SACCO deduction waterfall & settlement runner)
- `[x] BUILT` — `services/scheduler_service.py` (APScheduler Kenyan public holidays, scheduled advisories & monthly SaaS billing job)
- `[x] BUILT` — `services/subscription_service.py` (SaaS Per-Farmer / Per-Buying-Center usage metering, invoice generation & payment tracking)
- `[x] BUILT` — `services/ussd_service.py` (Bilingual `EN`/`SW` `*384*XXXX#` USSD state machine)

### Admin Templates (`/templates/`)
- `[x] BUILT` — `templates/base.html`
- `[x] BUILT` — `templates/login.html`
- `[x] BUILT` — `templates/dashboard.html`
- `[x] BUILT` — `templates/leaf_sales.html`
- `[x] BUILT` — `templates/factory.html` (Expects `totals.factory_gl`, `totals.bc_gl`, `totals.variance`, `totals.made_tea`, `totals.avg_out_turn`)
- `[x] BUILT` — `templates/sacco_rules.html`
- `[x] BUILT` — `templates/advisories.html`
- `[x] BUILT` — `templates/ussd_tester.html`
- `[x] BUILT` — `templates/admin_about.html` (Settings &rarr; About Mkulima App, `@roles_required("admin")` at `/admin/settings/about`, `Eng. omariba` &rarr; `https://fello-portfolio.onrender.com/`)
- `[x] BUILT` — `templates/saas_billing.html` (SaaS Billing &amp; Usage Metering at `/admin/settings/billing`; `admin` full control, `manager` read-only, `clerk` `403`)
- `[x] BUILT` — `templates/403.html` (`403 Forbidden` page for RBAC)

### Static Assets (`/static/`)
- `[x] BUILT` — `static/css/admin.css`
- `[x] BUILT` — `static/js/admin.js`

### Tests (`/tests/`)
- `[x] BUILT` — `tests/verify_system.py` (All 14 end-to-end verification suites passing, including RBAC &amp; SaaS billing)

### Docs (`/docs/`)
- `[x] BUILT` — `docs/BUILD_TRACKER.md`

---

## 3. Open Fixes & Remaining Work

- `[x] BUILT` — **SaaS Per-Farmer / Per-Buying-Center Subscription Module:** Added `SubscriptionPlan`, `SubscriptionInvoice`, `services/subscription_service.py`, monthly APScheduler billing job, and `/admin/settings/billing` (`admin` full control, `manager` read-only, `clerk` `403`).
- `[x] BUILT` — **Role-Based Access Control (RBAC):** `@roles_required` enforced for `clerk` (Leaf Weighing only), `manager` (Operations, Factory, SACCO, Advisories, USSD Simulator), and `admin` (full access + About App), with simplified role menus and `403 Forbidden` page.
- `[x] FIXED` — **`app.py` (`factory()` route) & `templates/factory.html`:** Aligned `totals`, `today_bc_total`, and `FactoryProductionLog` field names; `GET /factory` and `tests/verify_system.py` now pass cleanly.
- `[x] BUILT` — **`README.md` & `render.yaml`:** Added Render Blueprint (PostgreSQL + single-worker Gunicorn + `/healthz` health check) and setup documentation.

---

## 4. Deployment & Next Action

1. **Ready for Render:** Deploy via **New + → Blueprint** on Render.com using `Felixomariba4/Mkulima` (`main`), then set `MPESA_CALLBACK_BASE_URL` to your live `.onrender.com` URL.
