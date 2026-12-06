"""
SaaS Per-Farmer / Per-Buying-Center Subscription Metering & Billing Service.
All subscription calculations, usage metering, and invoice state transitions live here.
"""
from __future__ import annotations

import calendar
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import func

from models import (
    BuyingCenter,
    Farmer,
    GreenLeafDelivery,
    SubscriptionInvoice,
    SubscriptionPlan,
    WalletLedger,
    db,
    now_eat,
    q_money,
)


def _parse_period_bounds(period: Optional[str] = None) -> tuple[str, datetime, datetime]:
    """Return (YYYY-MM, period_start_dt, period_end_dt) in EAT."""
    if not period:
        period = now_eat().strftime("%Y-%m")
    parts = period.strip().split("-")
    if len(parts) != 2:
        raise ValueError("Billing period must be in YYYY-MM format.")
    year, month = int(parts[0]), int(parts[1])
    if month < 1 or month > 12:
        raise ValueError("Billing period month must be between 01 and 12.")
    last_day = calendar.monthrange(year, month)[1]
    start_dt = datetime(year, month, 1, 0, 0, 0)
    end_dt = datetime(year, month, last_day, 23, 59, 59, 999999)
    return f"{year:04d}-{month:02d}", start_dt, end_dt


def get_active_subscription_plan() -> SubscriptionPlan:
    """Fetch the active SaaS SubscriptionPlan, creating a default if missing."""
    plan = SubscriptionPlan.query.filter_by(is_active=True).order_by(SubscriptionPlan.id.asc()).first()
    if not plan:
        plan = SubscriptionPlan(
            plan_name="SaaS Per-Active-Farmer",
            billing_mode="PER_FARMER",
            rate_per_farmer_kes=Decimal("15.00"),
            rate_per_center_kes=Decimal("4000.00"),
            billing_cycle="MONTHLY",
            is_active=True,
        )
        db.session.add(plan)
        db.session.commit()
    return plan


def update_subscription_plan(
    billing_mode: str,
    rate_per_farmer_kes: Decimal,
    rate_per_center_kes: Decimal,
) -> SubscriptionPlan:
    """Update the active SaaS pricing mode and unit rates."""
    mode = (billing_mode or "PER_FARMER").strip().upper()
    if mode not in ("PER_FARMER", "PER_CENTER"):
        raise ValueError("Billing mode must be PER_FARMER or PER_CENTER.")
    farmer_rate = q_money(rate_per_farmer_kes)
    center_rate = q_money(rate_per_center_kes)
    if farmer_rate <= Decimal("0.00") or center_rate <= Decimal("0.00"):
        raise ValueError("Subscription unit rates must be greater than KES 0.00.")

    plan = get_active_subscription_plan()
    plan.billing_mode = mode
    plan.plan_name = "SaaS Per-Active-Farmer" if mode == "PER_FARMER" else "SaaS Per-Buying-Center"
    plan.rate_per_farmer_kes = farmer_rate
    plan.rate_per_center_kes = center_rate
    plan.updated_at = now_eat()
    db.session.commit()
    return plan


def calculate_current_usage(period: Optional[str] = None) -> dict:
    """
    Count active farmers (delivered green leaf or held an active wallet/account during `period`)
    and active buying centers, and compute the estimated monthly SaaS fee.
    """
    norm_period, start_dt, end_dt = _parse_period_bounds(period)
    plan = get_active_subscription_plan()

    delivered_ids = {
        row[0]
        for row in db.session.query(GreenLeafDelivery.farmer_id)
        .filter(
            GreenLeafDelivery.delivery_time >= start_dt,
            GreenLeafDelivery.delivery_time <= end_dt,
        )
        .distinct()
        .all()
    }
    ledger_ids = {
        row[0]
        for row in db.session.query(WalletLedger.farmer_id)
        .filter(
            WalletLedger.timestamp >= start_dt,
            WalletLedger.timestamp <= end_dt,
        )
        .distinct()
        .all()
    }
    active_account_ids = {
        row[0]
        for row in db.session.query(Farmer.id)
        .filter(
            Farmer.is_active.is_(True),
            Farmer.created_at <= end_dt,
        )
        .all()
    }

    active_farmers_count = len(delivered_ids | ledger_ids | active_account_ids)
    active_centers_count = (
        db.session.query(func.count(BuyingCenter.id))
        .filter(BuyingCenter.is_active.is_(True))
        .scalar()
        or 0
    )

    if plan.billing_mode == "PER_CENTER":
        unit_rate = q_money(plan.rate_per_center_kes)
        billable_units = active_centers_count
    else:
        unit_rate = q_money(plan.rate_per_farmer_kes)
        billable_units = active_farmers_count

    estimated_total = q_money(Decimal(billable_units) * unit_rate)
    return {
        "period": norm_period,
        "active_farmers_count": active_farmers_count,
        "delivered_farmers_count": len(delivered_ids),
        "active_centers_count": int(active_centers_count),
        "billing_mode": plan.billing_mode,
        "plan_name": plan.plan_name,
        "unit_rate_kes": unit_rate,
        "estimated_total_kes": estimated_total,
        "plan": plan,
    }


def generate_monthly_saas_invoice(period: Optional[str] = None) -> SubscriptionInvoice:
    """
    Generate and persist a SubscriptionInvoice for `period` (YYYY-MM).
    Prevents duplicate invoices for the same billing period.
    """
    usage = calculate_current_usage(period)
    norm_period = usage["period"]

    existing = SubscriptionInvoice.query.filter_by(billing_period=norm_period).first()
    if existing:
        raise ValueError(
            f"SaaS invoice {existing.invoice_number} already exists for period {norm_period}."
        )

    invoice = SubscriptionInvoice(
        invoice_number=f"INV-{norm_period}",
        billing_period=norm_period,
        billing_mode=usage["billing_mode"],
        active_farmers_count=usage["active_farmers_count"],
        active_centers_count=usage["active_centers_count"],
        unit_rate_kes=usage["unit_rate_kes"],
        total_amount_due_kes=usage["estimated_total_kes"],
        status="UNPAID",
    )
    db.session.add(invoice)
    db.session.commit()
    return invoice


def ensure_monthly_saas_invoice(period: Optional[str] = None) -> Optional[SubscriptionInvoice]:
    """Idempotent helper for APScheduler: generates invoice if not already created for `period`."""
    norm_period, _, _ = _parse_period_bounds(period)
    if SubscriptionInvoice.query.filter_by(billing_period=norm_period).first():
        return None
    return generate_monthly_saas_invoice(norm_period)


def mark_invoice_paid(invoice_id: int, payment_reference: str) -> SubscriptionInvoice:
    """Mark a SaaS SubscriptionInvoice as PAID with M-Pesa/Bank reference and timestamp."""
    invoice = db.session.get(SubscriptionInvoice, invoice_id)
    if not invoice:
        raise ValueError("Subscription invoice not found.")
    ref = (payment_reference or "").strip().upper()
    if not ref:
        raise ValueError("M-Pesa or bank payment reference is required.")
    if invoice.status == "PAID":
        raise ValueError(f"Invoice {invoice.invoice_number} is already marked PAID.")

    invoice.status = "PAID"
    invoice.payment_reference = ref
    invoice.paid_at = now_eat()
    db.session.commit()
    return invoice
