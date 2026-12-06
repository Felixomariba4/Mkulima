"""
KTDA & Tea SACCO Settlement & Exact Deduction Waterfall Service.

Deduction Waterfall Order (strictly enforced in Decimal to exact 0.01 KES):
1. Transport & Factory Cess (net_kg * cess_per_kg)
2. Active Fertilizer / Input Credit Recovery
3. Mandatory SACCO Monthly Share Contribution (monthly runs) & Active SACCO Loan Installments
4. Remaining Net Amount credited to farmer.withdrawable_balance_kes + WalletLedger double-entry
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Optional

from flask import current_app

from models import (
    Farmer,
    GreenLeafDelivery,
    InputCredit,
    SaccoLoan,
    SaccoRuleConfig,
    SettlementLine,
    SettlementRun,
    WalletLedger,
    db,
    now_eat,
    q_kg,
    q_money,
)
from services.sms_advisory_service import build_settlement_sms, send_sms


def get_active_sacco_rules() -> SaccoRuleConfig:
    rules = SaccoRuleConfig.query.filter_by(is_active=True).order_by(SaccoRuleConfig.id.desc()).first()
    if not rules:
        rules = SaccoRuleConfig()
        db.session.add(rules)
        db.session.commit()
    return rules


def _eligible_deliveries(
    settlement_type: str,
    period_start: date,
    period_end: date,
) -> list[GreenLeafDelivery]:
    start_dt = datetime.combine(period_start, time.min)
    end_dt = datetime.combine(period_end, time.max)

    query = GreenLeafDelivery.query.filter(
        GreenLeafDelivery.delivery_time >= start_dt,
        GreenLeafDelivery.delivery_time <= end_dt,
    )
    if settlement_type == "MONTHLY":
        query = query.filter(GreenLeafDelivery.monthly_settlement_run_id.is_(None))
    elif settlement_type == "ANNUAL_BONUS":
        query = query.filter(GreenLeafDelivery.bonus_settlement_run_id.is_(None))
    else:
        raise ValueError("settlement_type must be 'MONTHLY' or 'ANNUAL_BONUS'.")

    return query.order_by(GreenLeafDelivery.delivery_time.asc()).all()


def _calculate_farmer_waterfall(
    *,
    farmer: Farmer,
    total_net_kg: Decimal,
    settlement_type: str,
    rate_per_kg: Decimal,
    cess_per_kg: Decimal,
    mandatory_share_kes: Decimal,
    apply_mutations: bool = False,
) -> dict[str, Decimal]:
    """
    Execute the exact 4-step SACCO deduction waterfall using Decimal arithmetic.
    Guarantees: gross == cess + input_ded + share_ded + loan_ded + net_payout.
    """
    net_kg = q_kg(total_net_kg)
    gross = q_money(net_kg * q_money(rate_per_kg))
    remaining = gross

    # Step 1: Transport & Factory Cess
    raw_cess = q_money(net_kg * q_money(cess_per_kg))
    cess_ded = min(remaining, raw_cess)
    remaining = q_money(remaining - cess_ded)

    # Step 2: Active Fertilizer / Input Credit Recovery
    input_ded = Decimal("0.00")
    active_inputs = (
        farmer.input_credits.filter_by(status="ACTIVE")
        .order_by(InputCredit.issued_at.asc())
        .all()
    )
    for credit in active_inputs:
        if remaining <= Decimal("0.00"):
            break
        bal = q_money(credit.balance_kes)
        cap = bal if settlement_type == "ANNUAL_BONUS" else min(bal, q_money(credit.monthly_installment_kes))
        recovered = min(remaining, cap)
        if recovered > Decimal("0.00"):
            input_ded = q_money(input_ded + recovered)
            remaining = q_money(remaining - recovered)
            if apply_mutations:
                new_bal = q_money(bal - recovered)
                credit.balance_kes = new_bal
                if new_bal <= Decimal("0.00"):
                    credit.balance_kes = Decimal("0.00")
                    credit.status = "CLEARED"

    # Step 3a: Mandatory SACCO Monthly Share Contribution (monthly settlements)
    share_ded = Decimal("0.00")
    if settlement_type == "MONTHLY" and remaining > Decimal("0.00"):
        share_ded = min(remaining, q_money(mandatory_share_kes))
        remaining = q_money(remaining - share_ded)
        if apply_mutations and share_ded > Decimal("0.00"):
            farmer.sacco_shares_kes = q_money(q_money(farmer.sacco_shares_kes) + share_ded)

    # Step 3b: Active SACCO Loan Installments
    loan_ded = Decimal("0.00")
    active_loans = (
        farmer.loans.filter_by(status="ACTIVE")
        .order_by(SaccoLoan.issued_at.asc())
        .all()
    )
    for loan in active_loans:
        if remaining <= Decimal("0.00"):
            break
        bal = q_money(loan.balance_kes)
        cap = bal if settlement_type == "ANNUAL_BONUS" else min(bal, q_money(loan.monthly_installment_kes))
        recovered = min(remaining, cap)
        if recovered > Decimal("0.00"):
            loan_ded = q_money(loan_ded + recovered)
            remaining = q_money(remaining - recovered)
            if apply_mutations:
                new_bal = q_money(bal - recovered)
                loan.balance_kes = new_bal
                if new_bal <= Decimal("0.00"):
                    loan.balance_kes = Decimal("0.00")
                    loan.status = "CLEARED"

    # Step 4: Remaining Net Payout
    net_payout = q_money(remaining)
    total_deductions = q_money(cess_ded + input_ded + share_ded + loan_ded)

    # Exact-cent invariant check
    if q_money(total_deductions + net_payout) != gross:
        raise RuntimeError(
            f"Coin accounting invariant failed for {farmer.grower_number}: "
            f"{total_deductions} + {net_payout} != {gross}"
        )

    return {
        "total_net_kg": net_kg,
        "gross_kes": gross,
        "cess_kes": cess_ded,
        "input_kes": input_ded,
        "share_kes": share_ded,
        "loan_kes": loan_ded,
        "total_deductions_kes": total_deductions,
        "net_payout_kes": net_payout,
    }


def preview_settlement(
    *,
    settlement_type: str,
    period_start: date,
    period_end: date,
    override_rate_per_kg: Optional[Decimal] = None,
    override_cess_per_kg: Optional[Decimal] = None,
) -> dict[str, Any]:
    """Dry-run settlement preview without mutating balances, loans, or deliveries."""
    rules = get_active_sacco_rules()
    rate = q_money(
        override_rate_per_kg
        if override_rate_per_kg is not None
        else (rules.monthly_rate_per_kg if settlement_type == "MONTHLY" else rules.bonus_rate_per_kg)
    )
    cess = q_money(
        override_cess_per_kg
        if override_cess_per_kg is not None
        else (rules.cess_transport_per_kg if settlement_type == "MONTHLY" else Decimal("0.00"))
    )

    deliveries = _eligible_deliveries(settlement_type, period_start, period_end)
    by_farmer: dict[int, list[GreenLeafDelivery]] = defaultdict(list)
    for d in deliveries:
        by_farmer[d.farmer_id].append(d)

    rows = []
    totals = {
        "farmers": 0,
        "deliveries": len(deliveries),
        "net_kg": Decimal("0.00"),
        "gross_kes": Decimal("0.00"),
        "cess_kes": Decimal("0.00"),
        "input_kes": Decimal("0.00"),
        "share_kes": Decimal("0.00"),
        "loan_kes": Decimal("0.00"),
        "net_payout_kes": Decimal("0.00"),
    }

    for farmer_id, f_deliveries in sorted(by_farmer.items()):
        farmer = db.session.get(Farmer, farmer_id)
        kg = q_kg(sum((q_kg(d.net_kg) for d in f_deliveries), Decimal("0.00")))
        wf = _calculate_farmer_waterfall(
            farmer=farmer,
            total_net_kg=kg,
            settlement_type=settlement_type,
            rate_per_kg=rate,
            cess_per_kg=cess,
            mandatory_share_kes=q_money(rules.mandatory_monthly_share_kes),
            apply_mutations=False,
        )
        rows.append({"farmer": farmer, "delivery_count": len(f_deliveries), **wf})
        totals["farmers"] += 1
        totals["net_kg"] = q_kg(totals["net_kg"] + wf["total_net_kg"])
        totals["gross_kes"] = q_money(totals["gross_kes"] + wf["gross_kes"])
        totals["cess_kes"] = q_money(totals["cess_kes"] + wf["cess_kes"])
        totals["input_kes"] = q_money(totals["input_kes"] + wf["input_kes"])
        totals["share_kes"] = q_money(totals["share_kes"] + wf["share_kes"])
        totals["loan_kes"] = q_money(totals["loan_kes"] + wf["loan_kes"])
        totals["net_payout_kes"] = q_money(totals["net_payout_kes"] + wf["net_payout_kes"])

    return {
        "settlement_type": settlement_type,
        "rate_per_kg": rate,
        "cess_per_kg": cess,
        "rows": rows,
        "totals": totals,
    }


def execute_settlement(
    *,
    settlement_type: str,
    period_label: str,
    period_start: date,
    period_end: date,
    executed_by_id: Optional[int] = None,
    override_rate_per_kg: Optional[Decimal] = None,
    override_cess_per_kg: Optional[Decimal] = None,
    send_notifications: bool = True,
) -> SettlementRun:
    """
    Commit a monthly or annual bonus settlement run atomically:
    - Applies the exact 4-step SACCO deduction waterfall per farmer
    - Updates fertilizer credit & loan balances and SACCO shares
    - Credits remaining net payout to farmer.withdrawable_balance_kes
    - Writes immutable double-entry WalletLedger credit rows
    - Links settled deliveries so they cannot be double-settled
    - Sends bilingual <= 160-char settlement SMS notifications
    """
    rules = get_active_sacco_rules()
    rate = q_money(
        override_rate_per_kg
        if override_rate_per_kg is not None
        else (rules.monthly_rate_per_kg if settlement_type == "MONTHLY" else rules.bonus_rate_per_kg)
    )
    cess = q_money(
        override_cess_per_kg
        if override_cess_per_kg is not None
        else (rules.cess_transport_per_kg if settlement_type == "MONTHLY" else Decimal("0.00"))
    )

    deliveries = _eligible_deliveries(settlement_type, period_start, period_end)
    if not deliveries:
        raise ValueError(
            f"No unsettled green leaf deliveries found for {settlement_type} "
            f"between {period_start} and {period_end}."
        )

    prefix = "SETM" if settlement_type == "MONTHLY" else "SETB"
    run_code = f"{prefix}-{now_eat().strftime('%y%m%d')}-{uuid.uuid4().hex[:4].upper()}"
    ussd_code = current_app.config.get("USSD_SERVICE_CODE", "*384*4582#")

    run = SettlementRun(
        run_code=run_code,
        settlement_type=settlement_type,
        period_label=period_label.strip(),
        period_start=period_start,
        period_end=period_end,
        rate_per_kg=rate,
        cess_per_kg=cess,
        executed_by_id=executed_by_id,
        executed_at=now_eat(),
    )
    db.session.add(run)
    db.session.flush()

    by_farmer: dict[int, list[GreenLeafDelivery]] = defaultdict(list)
    for d in deliveries:
        by_farmer[d.farmer_id].append(d)

    for farmer_id, f_deliveries in sorted(by_farmer.items()):
        farmer = db.session.get(Farmer, farmer_id)
        kg = q_kg(sum((q_kg(d.net_kg) for d in f_deliveries), Decimal("0.00")))

        wf = _calculate_farmer_waterfall(
            farmer=farmer,
            total_net_kg=kg,
            settlement_type=settlement_type,
            rate_per_kg=rate,
            cess_per_kg=cess,
            mandatory_share_kes=q_money(rules.mandatory_monthly_share_kes),
            apply_mutations=True,
        )

        short_ref = f"ST{now_eat().strftime('%y%m')}-{farmer.id:04d}{uuid.uuid4().hex[:2].upper()}"

        line = SettlementLine(
            settlement_run_id=run.id,
            farmer_id=farmer.id,
            reference_code=short_ref,
            total_net_kg=wf["total_net_kg"],
            gross_amount_kes=wf["gross_kes"],
            cess_deduction_kes=wf["cess_kes"],
            input_credit_deduction_kes=wf["input_kes"],
            share_contribution_kes=wf["share_kes"],
            loan_deduction_kes=wf["loan_kes"],
            net_payout_kes=wf["net_payout_kes"],
            created_at=now_eat(),
        )
        db.session.add(line)

        # Credit farmer withdrawable wallet & record WalletLedger double entry
        bal_before = q_money(farmer.withdrawable_balance_kes)
        bal_after = q_money(bal_before + wf["net_payout_kes"])
        farmer.withdrawable_balance_kes = bal_after

        if wf["net_payout_kes"] > Decimal("0.00"):
            db.session.add(
                WalletLedger(
                    farmer_id=farmer.id,
                    entry_type="SETTLEMENT_CREDIT",
                    direction="CREDIT",
                    amount_kes=wf["net_payout_kes"],
                    balance_before=bal_before,
                    balance_after=bal_after,
                    reference_code=short_ref,
                    mpesa_receipt=None,
                    description=(
                        f"{period_label} ({settlement_type}) "
                        f"{wf['total_net_kg']}kg net credit"
                    ),
                    timestamp=now_eat(),
                )
            )

        # Mark deliveries settled for this type
        for d in f_deliveries:
            if settlement_type == "MONTHLY":
                d.monthly_settlement_run_id = run.id
            else:
                d.bonus_settlement_run_id = run.id

        # Aggregate run totals
        run.total_farmers += 1
        run.total_net_kg = q_kg(q_kg(run.total_net_kg) + wf["total_net_kg"])
        run.total_gross_kes = q_money(q_money(run.total_gross_kes) + wf["gross_kes"])
        run.total_cess_kes = q_money(q_money(run.total_cess_kes) + wf["cess_kes"])
        run.total_input_recovery_kes = q_money(q_money(run.total_input_recovery_kes) + wf["input_kes"])
        run.total_shares_kes = q_money(q_money(run.total_shares_kes) + wf["share_kes"])
        run.total_loan_recovery_kes = q_money(q_money(run.total_loan_recovery_kes) + wf["loan_kes"])
        run.total_net_paid_kes = q_money(q_money(run.total_net_paid_kes) + wf["net_payout_kes"])

        if send_notifications:
            sms_body = build_settlement_sms(
                lang=farmer.preferred_lang,
                reference_code=short_ref,
                period_label=period_label,
                total_net_kg=wf["total_net_kg"],
                gross_kes=wf["gross_kes"],
                total_deductions_kes=wf["total_deductions_kes"],
                net_payout_kes=wf["net_payout_kes"],
                new_balance_kes=bal_after,
                ussd_code=ussd_code,
            )
            send_sms(
                phone_number=farmer.phone_number,
                message=sms_body,
                category="SETTLEMENT",
                lang=farmer.preferred_lang,
                farmer=farmer,
                commit=False,
            )

    db.session.commit()
    return run
