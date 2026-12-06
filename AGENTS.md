# AGENTS.md — Mkulima KTDA & Tea SACCO Governance & Guardrails

> **STRICT APPROVAL RULE:** Do NOT modify, refactor, rename, delete, or add features to any file in this project without **explicit user approval**. Before making any code or architecture change, present the exact proposed diff/plan, explain why it is needed, and wait for the user to confirm.

---

## 1. Non-Negotiable Architectural Boundaries

1. **Single Admin Web Application Only (Zero Farmer Website)**
   - This repository serves **ONE** Flask web application protected by `Flask-Login` for SACCO/Factory Admins and Staff.
   - **NEVER** create farmer web login pages, farmer web portals, farmer REST dashboards, or browser-facing farmer accounts.
   - Farmers interact **exclusively** via **USSD (`*384*XXXX#`)** and **SMS**.

2. **Strict Weighing Receipt Balance-Visibility Rule**
   - Daily green leaf weighing SMS receipts MUST strictly mirror the physical KTDA hardcopy weighing slip:
     - Receipt/Transaction Reference
     - Date & Time
     - Buying Center
     - Grower Number
     - `gross_kg`, `tare_kg`, `reject_kg` (SACCO deduction), and `net_kg`
   - **NEVER** display monthly kilo balances, cumulative kilos, account balances, or estimated KES earnings on a daily green leaf weighing receipt.
   - Farmers only view balances, cumulative kilos, shares, loans, or statements when they explicitly request them via **USSD**, or in explicit **settlement / deposit / withdrawal / reversal** notifications.

3. **Strict 160-Character Single-Page SMS Rule**
   - Every outbound SMS (in both English `EN` and Kenyan Kiswahili `SW`) MUST be **<= 160 characters** (single GSM page).
   - Tone MUST remain institutional, crisp, Safaricom M-Pesa / KTDA style — never informal hype, slang, or emojis.
   - Always send in `farmer.preferred_lang` (`EN` or `SW`).

4. **Exact Coin Accounting & Double-Entry Ledger**
   - All money calculations MUST use `Decimal` quantized to `0.01` (`ROUND_HALF_UP`) — never binary floats.
   - Every movement into or out of `farmer.withdrawable_balance_kes` MUST create an immutable `WalletLedger` record containing `balance_before`, `balance_after`, `amount_kes`, `reference_code`, `mpesa_receipt` (when applicable), and `timestamp`.
   - M-Pesa callbacks (`/api/mpesa/stk-callback` and `/api/mpesa/b2c/result`) MUST remain **idempotent**. Failed B2C payouts MUST automatically reverse the wallet debit (`amount + fee`) and notify the farmer via SMS.

5. **SACCO Deduction Waterfall Order (Settlement)**
   During monthly or annual bonus settlement, deductions MUST execute in this exact order:
   1. Transport & Factory Cess (`net_kg * cess_per_kg`)
   2. Active Fertilizer / Input Credit Recovery
   3. Mandatory SACCO Monthly Share Contribution (monthly runs) & Active SACCO Loan Installments
   4. Remaining Net Amount credited to `farmer.withdrawable_balance_kes` + `WalletLedger` entry.
   - Never let a deduction drive a settlement net payout negative; cap recoveries to remaining available gross proceeds.

---

## 2. Project File Map

| Path | Responsibility | Change Approval Required |
|---|---|---|
| `AGENTS.md` | Governance & strict architectural guardrails | Yes |
| `requirements.txt` | Python dependencies | Yes |
| `.env.example` | Environment variable template (AT, Daraja, DB, Flask) | Yes |
| `config.py` | Environment-driven Flask & integration configuration | Yes |
| `models.py` | SQLAlchemy ORM models & double-entry ledger schema | Yes |
| `seed.py` | Idempotent Kenyan sample data (admin, centers, farmers, rules, holidays, templates) | Yes |
| `services/sms_advisory_service.py` | Africa's Talking SMS gateway + bilingual <=160-char templates | Yes |
| `services/mpesa_service.py` | Safaricom Daraja STK Push, B2C, callbacks, auto-reversals | Yes |
| `services/settlement_service.py` | Exact Decimal SACCO deduction waterfall & settlement runner | Yes |
| `services/ussd_service.py` | Bilingual (`EN`/`SW`) `*384*XXXX#` USSD state machine | Yes |
| `services/scheduler_service.py` | APScheduler Kenyan public holidays & scheduled advisories | Yes |
| `app.py` | Unified Flask Admin app + `/api/ussd` & `/api/mpesa/*` webhooks | Yes |
| `templates/*.html` | Admin-only Jinja2 templates (`base`, `login`, `dashboard`, `leaf_sales`, `factory`, `sacco_rules`, `advisories`, `ussd_tester`) | Yes |
| `static/css/admin.css`, `static/js/admin.js` | Admin UI styling and interactive client scripts | Yes |

---

## 3. Mandatory Change Protocol for AI Agents

When asked to work on this repository, any AI agent MUST:
1. **Read `AGENTS.md` first** before touching any file.
2. **Audit proposed changes against Section 1** (Boundaries, Balance Visibility, <=160 chars, Decimal ledger, Deduction Waterfall).
3. **Ask for explicit user approval** before editing, creating, or deleting files, stating:
   - Exact files to be touched
   - Concrete summary of changes
   - Confirmation that zero architectural boundaries in Section 1 are violated
4. **Never leak secrets**: Never commit `.env`, API keys, Daraja initiator passwords, or real farmer PII.
5. **Verify after approved edits**: Run the verification checks confirming:
   - All SMS templates (`EN` & `SW`) are `<= 160` characters.
   - Daily leaf weighing receipts contain zero balance/KES info.
   - Settlement waterfall and B2C failure reversal balance to the exact cent (`0.01`).
   - All Admin routes require authentication, and zero farmer web routes exist.

---

## 4. Quick Local Run Commands

```powershell
# 1. Create & activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Copy environment template
Copy-Item .env.example .env

# 4. Seed database
python seed.py

# 5. Run application
python app.py
```
