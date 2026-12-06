from __future__ import annotations

from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()

EAT = timezone(timedelta(hours=3))


def now_eat() -> datetime:
    """Return current naive datetime in East Africa Time (UTC+3) for consistent SQLite/Postgres storage."""
    return datetime.now(EAT).replace(tzinfo=None)


def q_money(value) -> Decimal:
    """Quantize monetary values to exact KES cents using ROUND_HALF_UP."""
    if value is None:
        return Decimal("0.00")
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def q_kg(value) -> Decimal:
    """Quantize kilogram weights to 2 decimal places."""
    if value is None:
        return Decimal("0.00")
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def normalize_kenyan_phone(raw: str) -> str:
    """Normalize Kenyan phone numbers to E.164 format (+2547XXXXXXXX or +2541XXXXXXXX)."""
    digits = "".join(ch for ch in (raw or "").strip() if ch.isdigit())
    if digits.startswith("254") and len(digits) == 12:
        return f"+{digits}"
    if digits.startswith("0") and len(digits) == 10:
        return f"+254{digits[1:]}"
    if len(digits) == 9 and digits[0] in ("7", "1"):
        return f"+254{digits}"
    return f"+{digits}" if digits else ""


class AdminUser(UserMixin, db.Model):
    __tablename__ = "admin_users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    role = db.Column(db.String(32), nullable=False, default="clerk")
    password_hash = db.Column(db.String(256), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=now_eat)

    @property
    def normalized_role(self) -> str:
        """Map legacy and canonical role strings to 'clerk', 'manager', or 'admin'."""
        raw = (self.role or "").strip().lower()
        if raw in ("admin", "super_admin"):
            return "admin"
        if raw in ("manager", "sacco_officer"):
            return "manager"
        return "clerk"

    def set_password(self, raw_password: str) -> None:
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password: str) -> bool:
        return check_password_hash(self.password_hash, raw_password)


class BuyingCenter(db.Model):
    __tablename__ = "buying_centers"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(24), unique=True, nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    zone = db.Column(db.String(80), nullable=False, default="Central Zone")
    clerk_name = db.Column(db.String(100), nullable=False, default="")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=now_eat)

    farmers = db.relationship("Farmer", back_populates="buying_center", lazy="dynamic")
    deliveries = db.relationship("GreenLeafDelivery", back_populates="buying_center", lazy="dynamic")


class Farmer(db.Model):
    __tablename__ = "farmers"

    id = db.Column(db.Integer, primary_key=True)
    grower_number = db.Column(db.String(32), unique=True, nullable=False, index=True)
    full_name = db.Column(db.String(120), nullable=False)
    phone_number = db.Column(db.String(20), unique=True, nullable=False, index=True)
    national_id = db.Column(db.String(32), nullable=False, default="")
    buying_center_id = db.Column(db.Integer, db.ForeignKey("buying_centers.id"), nullable=False)
    preferred_lang = db.Column(db.String(4), nullable=False, default="SW")  # EN or SW
    pin_hash = db.Column(db.String(256), nullable=False)
    withdrawable_balance_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    sacco_shares_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=now_eat)
    updated_at = db.Column(db.DateTime, nullable=False, default=now_eat, onupdate=now_eat)

    buying_center = db.relationship("BuyingCenter", back_populates="farmers")
    deliveries = db.relationship("GreenLeafDelivery", back_populates="farmer", lazy="dynamic")
    input_credits = db.relationship("InputCredit", back_populates="farmer", lazy="dynamic")
    loans = db.relationship("SaccoLoan", back_populates="farmer", lazy="dynamic")
    ledger_entries = db.relationship("WalletLedger", back_populates="farmer", lazy="dynamic")
    mpesa_transactions = db.relationship("MpesaTransaction", back_populates="farmer", lazy="dynamic")

    def set_pin(self, raw_pin: str) -> None:
        pin = (raw_pin or "").strip()
        if not (pin.isdigit() and len(pin) == 4):
            raise ValueError("Farmer USSD PIN must be exactly 4 digits.")
        self.pin_hash = generate_password_hash(pin)

    def verify_pin(self, raw_pin: str) -> bool:
        return check_password_hash(self.pin_hash, (raw_pin or "").strip())

    def active_input_balance(self) -> Decimal:
        total = sum(
            (q_money(c.balance_kes) for c in self.input_credits.filter_by(status="ACTIVE").all()),
            Decimal("0.00"),
        )
        return q_money(total)

    def active_loan_balance(self) -> Decimal:
        total = sum(
            (q_money(l.balance_kes) for l in self.loans.filter_by(status="ACTIVE").all()),
            Decimal("0.00"),
        )
        return q_money(total)

    def current_month_net_kg(self, reference_dt: Optional[datetime] = None) -> Decimal:
        ref = reference_dt or now_eat()
        month_start = ref.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        rows = (
            self.deliveries.filter(GreenLeafDelivery.delivery_time >= month_start).all()
        )
        return q_kg(sum((q_kg(r.net_kg) for r in rows), Decimal("0.00")))


class GreenLeafDelivery(db.Model):
    __tablename__ = "green_leaf_deliveries"

    id = db.Column(db.Integer, primary_key=True)
    receipt_no = db.Column(db.String(32), unique=True, nullable=False, index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    buying_center_id = db.Column(db.Integer, db.ForeignKey("buying_centers.id"), nullable=False, index=True)
    recorded_by_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    delivery_time = db.Column(db.DateTime, nullable=False, default=now_eat, index=True)

    gross_kg = db.Column(db.Numeric(10, 2), nullable=False)
    tare_kg = db.Column(db.Numeric(10, 2), nullable=False, default=Decimal("0.00"))
    reject_kg = db.Column(db.Numeric(10, 2), nullable=False, default=Decimal("0.00"))
    net_kg = db.Column(db.Numeric(10, 2), nullable=False)
    leaf_grade_note = db.Column(db.String(120), nullable=False, default="Standard two leaves & bud")

    monthly_settlement_run_id = db.Column(db.Integer, db.ForeignKey("settlement_runs.id"), nullable=True, index=True)
    bonus_settlement_run_id = db.Column(db.Integer, db.ForeignKey("settlement_runs.id"), nullable=True, index=True)

    sms_sent = db.Column(db.Boolean, nullable=False, default=False)
    sms_log_id = db.Column(db.Integer, db.ForeignKey("sms_logs.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=now_eat)

    farmer = db.relationship("Farmer", back_populates="deliveries")
    buying_center = db.relationship("BuyingCenter", back_populates="deliveries")
    recorded_by = db.relationship("AdminUser", foreign_keys=[recorded_by_id])


class FactoryProductionLog(db.Model):
    __tablename__ = "factory_production_logs"

    id = db.Column(db.Integer, primary_key=True)
    batch_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    production_date = db.Column(db.Date, nullable=False, index=True)

    factory_green_leaf_kg = db.Column(db.Numeric(12, 2), nullable=False)
    buying_center_reported_kg = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    variance_kg = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))

    # Made tea grades (CTC & Orthodox)
    grade_bp1_kg = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    grade_pf1_kg = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    grade_pd_kg = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    grade_d1_kg = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    grade_orthodox_kg = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    grade_secondary_kg = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))

    made_tea_total_kg = db.Column(db.Numeric(12, 2), nullable=False)
    out_turn_ratio_pct = db.Column(db.Numeric(6, 2), nullable=False)
    notes = db.Column(db.String(255), nullable=False, default="")

    recorded_by_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=now_eat)

    recorded_by = db.relationship("AdminUser", foreign_keys=[recorded_by_id])


class SaccoRuleConfig(db.Model):
    __tablename__ = "sacco_rule_configs"

    id = db.Column(db.Integer, primary_key=True)
    effective_label = db.Column(db.String(80), nullable=False, default="FY 2026/2027 Tariff")
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    monthly_rate_per_kg = db.Column(db.Numeric(10, 2), nullable=False, default=Decimal("25.00"))
    bonus_rate_per_kg = db.Column(db.Numeric(10, 2), nullable=False, default=Decimal("42.50"))
    cess_transport_per_kg = db.Column(db.Numeric(10, 2), nullable=False, default=Decimal("2.50"))
    mandatory_monthly_share_kes = db.Column(db.Numeric(10, 2), nullable=False, default=Decimal("500.00"))

    min_withdrawal_kes = db.Column(db.Numeric(10, 2), nullable=False, default=Decimal("100.00"))
    withdrawal_fee_kes = db.Column(db.Numeric(10, 2), nullable=False, default=Decimal("15.00"))
    max_single_withdrawal_kes = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("150000.00"))

    updated_by_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=now_eat, onupdate=now_eat)


class InputCredit(db.Model):
    __tablename__ = "input_credits"

    id = db.Column(db.Integer, primary_key=True)
    reference_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    item_description = db.Column(db.String(160), nullable=False)
    principal_kes = db.Column(db.Numeric(14, 2), nullable=False)
    balance_kes = db.Column(db.Numeric(14, 2), nullable=False)
    monthly_installment_kes = db.Column(db.Numeric(14, 2), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="ACTIVE")  # ACTIVE | CLEARED
    issued_at = db.Column(db.DateTime, nullable=False, default=now_eat)
    updated_at = db.Column(db.DateTime, nullable=False, default=now_eat, onupdate=now_eat)

    farmer = db.relationship("Farmer", back_populates="input_credits")


class SaccoLoan(db.Model):
    __tablename__ = "sacco_loans"

    id = db.Column(db.Integer, primary_key=True)
    loan_number = db.Column(db.String(32), unique=True, nullable=False, index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    loan_type = db.Column(db.String(100), nullable=False)
    principal_kes = db.Column(db.Numeric(14, 2), nullable=False)
    interest_rate_pct = db.Column(db.Numeric(5, 2), nullable=False, default=Decimal("12.00"))
    balance_kes = db.Column(db.Numeric(14, 2), nullable=False)
    monthly_installment_kes = db.Column(db.Numeric(14, 2), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="ACTIVE")  # ACTIVE | CLEARED
    issued_at = db.Column(db.DateTime, nullable=False, default=now_eat)
    updated_at = db.Column(db.DateTime, nullable=False, default=now_eat, onupdate=now_eat)

    farmer = db.relationship("Farmer", back_populates="loans")


class SettlementRun(db.Model):
    __tablename__ = "settlement_runs"

    id = db.Column(db.Integer, primary_key=True)
    run_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    settlement_type = db.Column(db.String(20), nullable=False)  # MONTHLY | ANNUAL_BONUS
    period_label = db.Column(db.String(64), nullable=False)
    period_start = db.Column(db.Date, nullable=False)
    period_end = db.Column(db.Date, nullable=False)

    rate_per_kg = db.Column(db.Numeric(10, 2), nullable=False)
    cess_per_kg = db.Column(db.Numeric(10, 2), nullable=False)

    total_farmers = db.Column(db.Integer, nullable=False, default=0)
    total_net_kg = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    total_gross_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    total_cess_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    total_input_recovery_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    total_shares_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    total_loan_recovery_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    total_net_paid_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))

    executed_by_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    executed_at = db.Column(db.DateTime, nullable=False, default=now_eat)

    lines = db.relationship("SettlementLine", back_populates="settlement_run", lazy="dynamic")


class SettlementLine(db.Model):
    __tablename__ = "settlement_lines"

    id = db.Column(db.Integer, primary_key=True)
    settlement_run_id = db.Column(db.Integer, db.ForeignKey("settlement_runs.id"), nullable=False, index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    reference_code = db.Column(db.String(36), unique=True, nullable=False, index=True)

    total_net_kg = db.Column(db.Numeric(12, 2), nullable=False)
    gross_amount_kes = db.Column(db.Numeric(14, 2), nullable=False)
    cess_deduction_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    input_credit_deduction_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    share_contribution_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    loan_deduction_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    net_payout_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    created_at = db.Column(db.DateTime, nullable=False, default=now_eat)

    settlement_run = db.relationship("SettlementRun", back_populates="lines")
    farmer = db.relationship("Farmer")


class WalletLedger(db.Model):
    __tablename__ = "wallet_ledger"

    id = db.Column(db.Integer, primary_key=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    entry_type = db.Column(db.String(32), nullable=False)
    # SETTLEMENT_CREDIT | MPESA_DEPOSIT | MPESA_WITHDRAWAL | MPESA_REVERSAL | ADJUSTMENT
    direction = db.Column(db.String(10), nullable=False)  # CREDIT | DEBIT
    amount_kes = db.Column(db.Numeric(14, 2), nullable=False)
    balance_before = db.Column(db.Numeric(14, 2), nullable=False)
    balance_after = db.Column(db.Numeric(14, 2), nullable=False)
    reference_code = db.Column(db.String(40), nullable=False, index=True)
    mpesa_receipt = db.Column(db.String(40), nullable=True, index=True)
    description = db.Column(db.String(200), nullable=False, default="")
    timestamp = db.Column(db.DateTime, nullable=False, default=now_eat, index=True)

    farmer = db.relationship("Farmer", back_populates="ledger_entries")


class MpesaTransaction(db.Model):
    __tablename__ = "mpesa_transactions"

    id = db.Column(db.Integer, primary_key=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    tx_type = db.Column(db.String(20), nullable=False)  # DEPOSIT_STK | WITHDRAWAL_B2C
    phone_number = db.Column(db.String(20), nullable=False)
    amount_kes = db.Column(db.Numeric(14, 2), nullable=False)
    fee_kes = db.Column(db.Numeric(10, 2), nullable=False, default=Decimal("0.00"))
    total_debited_kes = db.Column(db.Numeric(14, 2), nullable=False, default=Decimal("0.00"))

    internal_ref = db.Column(db.String(40), unique=True, nullable=False, index=True)
    checkout_request_id = db.Column(db.String(80), unique=True, nullable=True, index=True)
    conversation_id = db.Column(db.String(80), unique=True, nullable=True, index=True)
    originator_conversation_id = db.Column(db.String(80), unique=True, nullable=True, index=True)
    mpesa_receipt = db.Column(db.String(40), nullable=True, index=True)

    status = db.Column(db.String(24), nullable=False, default="PENDING")
    # PENDING | COMPLETED | FAILED | FAILED_REVERSED
    result_code = db.Column(db.String(32), nullable=True)
    result_desc = db.Column(db.String(255), nullable=True)
    raw_callback_json = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.DateTime, nullable=False, default=now_eat, index=True)
    completed_at = db.Column(db.DateTime, nullable=True)

    farmer = db.relationship("Farmer", back_populates="mpesa_transactions")


class SmsLog(db.Model):
    __tablename__ = "sms_logs"

    id = db.Column(db.Integer, primary_key=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=True, index=True)
    phone_number = db.Column(db.String(20), nullable=False, index=True)
    lang = db.Column(db.String(4), nullable=False, default="SW")
    category = db.Column(db.String(32), nullable=False, index=True)
    message = db.Column(db.String(160), nullable=False)
    char_count = db.Column(db.Integer, nullable=False)
    provider_mode = db.Column(db.String(16), nullable=False, default="mock")
    provider_message_id = db.Column(db.String(80), nullable=True)
    status = db.Column(db.String(24), nullable=False, default="SIMULATED")
    created_at = db.Column(db.DateTime, nullable=False, default=now_eat, index=True)

    farmer = db.relationship("Farmer")


class AdvisoryTemplate(db.Model):
    __tablename__ = "advisory_templates"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(40), unique=True, nullable=False, index=True)
    category = db.Column(db.String(32), nullable=False)
    # HOLIDAY | WEATHER | CROP_ADVISORY | SERVICE_UPDATE
    title = db.Column(db.String(120), nullable=False)
    body_en = db.Column(db.String(160), nullable=False)
    body_sw = db.Column(db.String(160), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=now_eat)


class KenyanHoliday(db.Model):
    __tablename__ = "kenyan_holidays"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    month = db.Column(db.Integer, nullable=False)
    day = db.Column(db.Integer, nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    message_en = db.Column(db.String(160), nullable=False)
    message_sw = db.Column(db.String(160), nullable=False)
    last_sent_year = db.Column(db.Integer, nullable=True)


class ScheduledAdvisory(db.Model):
    __tablename__ = "scheduled_advisories"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(32), nullable=False, default="CROP_ADVISORY")
    body_en = db.Column(db.String(160), nullable=False)
    body_sw = db.Column(db.String(160), nullable=False)
    target_center_id = db.Column(db.Integer, db.ForeignKey("buying_centers.id"), nullable=True)
    scheduled_for = db.Column(db.DateTime, nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default="PENDING")  # PENDING | SENT | CANCELLED
    sent_count = db.Column(db.Integer, nullable=False, default=0)
    created_by_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=now_eat)
    sent_at = db.Column(db.DateTime, nullable=True)

    target_center = db.relationship("BuyingCenter")


class SubscriptionPlan(db.Model):
    __tablename__ = "subscription_plans"

    id = db.Column(db.Integer, primary_key=True)
    plan_name = db.Column(db.String(100), nullable=False, default="SaaS Per-Active-Farmer")
    billing_mode = db.Column(db.String(24), nullable=False, default="PER_FARMER")  # PER_FARMER | PER_CENTER
    rate_per_farmer_kes = db.Column(db.Numeric(10, 2), nullable=False, default=Decimal("15.00"))
    rate_per_center_kes = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("4000.00"))
    billing_cycle = db.Column(db.String(20), nullable=False, default="MONTHLY")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=now_eat, onupdate=now_eat)


class SubscriptionInvoice(db.Model):
    __tablename__ = "subscription_invoices"

    id = db.Column(db.Integer, primary_key=True)
    invoice_number = db.Column(db.String(32), unique=True, nullable=False, index=True)
    billing_period = db.Column(db.String(16), unique=True, nullable=False, index=True)  # YYYY-MM
    billing_mode = db.Column(db.String(24), nullable=False)
    active_farmers_count = db.Column(db.Integer, nullable=False, default=0)
    active_centers_count = db.Column(db.Integer, nullable=False, default=0)
    unit_rate_kes = db.Column(db.Numeric(12, 2), nullable=False)
    total_amount_due_kes = db.Column(db.Numeric(14, 2), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="UNPAID")  # UNPAID | PAID | OVERDUE
    payment_reference = db.Column(db.String(64), nullable=True)
    paid_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=now_eat)
