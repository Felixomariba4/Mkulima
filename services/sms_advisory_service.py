"""
Africa's Talking SMS & Official Bilingual KTDA/SACCO Advisory Service.

Strict Rules:
1. Every outbound SMS MUST be <= 160 characters (single GSM page).
2. Daily green leaf weighing receipts MUST mirror the hardcopy weighing slip
   and MUST NEVER contain balances, cumulative monthly kilos, or KES estimates.
3. All farmer notifications honor farmer.preferred_lang ('EN' or 'SW').
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Iterable, Optional

import requests
from flask import current_app

from models import (
    BuyingCenter,
    Farmer,
    GreenLeafDelivery,
    SmsLog,
    db,
    normalize_kenyan_phone,
    now_eat,
    q_kg,
    q_money,
)

MAX_SMS_LENGTH = 160

AT_SANDBOX_SMS_URL = "https://api.sandbox.africastalking.com/version1/messaging"
AT_LIVE_SMS_URL = "https://api.africastalking.com/version1/messaging"


def _fmt_money(amount) -> str:
    return f"{q_money(amount):,.2f}"


def _fmt_kg(weight) -> str:
    return f"{q_kg(weight):.2f}"


def _fmt_dt(dt: Optional[datetime] = None) -> str:
    return (dt or now_eat()).strftime("%d/%m/%y %H:%M")


def _short_bc_name(name: str, max_len: int = 14) -> str:
    clean = " ".join((name or "").strip().split())
    return clean[:max_len]


def enforce_sms_limit(message: str, strict: bool = True) -> str:
    """Validate and normalize single-page SMS length <= 160 characters."""
    cleaned = " ".join((message or "").replace("\r", " ").replace("\n", " ").split())
    if len(cleaned) <= MAX_SMS_LENGTH:
        return cleaned
    if strict:
        raise ValueError(
            f"SMS exceeds {MAX_SMS_LENGTH} characters ({len(cleaned)} chars): {cleaned}"
        )
    return cleaned[: MAX_SMS_LENGTH - 1].rstrip() + "."


# ==============================================================================
# Official Bilingual Institutional SMS Builders (All <= 160 chars)
# ==============================================================================

def build_weighing_receipt_sms(delivery: GreenLeafDelivery, lang: Optional[str] = None) -> str:
    """
    Build hardcopy-equivalent green leaf weighing SMS receipt.
    STRICT BOUNDARY: NEVER includes monthly kilo totals, account balances, or KES values.
    """
    use_lang = (lang or delivery.farmer.preferred_lang or "SW").upper()
    dt_str = _fmt_dt(delivery.delivery_time)
    bc_name = _short_bc_name(delivery.buying_center.name, 14)
    gno = delivery.farmer.grower_number
    gross = _fmt_kg(delivery.gross_kg)
    tare = _fmt_kg(delivery.tare_kg)
    ded = _fmt_kg(delivery.reject_kg)
    net = _fmt_kg(delivery.net_kg)

    if use_lang == "EN":
        msg = (
            f"KTDA RECEIPT {delivery.receipt_no} {dt_str} {bc_name} "
            f"Grw:{gno} Gross:{gross}kg Tare:{tare}kg Ded:{ded}kg Net:{net}kg. Retain slip."
        )
    else:
        msg = (
            f"RISITI KTDA {delivery.receipt_no} {dt_str} {bc_name} "
            f"Mkl:{gno} Jum:{gross}kg Gunia:{tare}kg Kata:{ded}kg Halisi:{net}kg. Hifadhi."
        )

    # Hard architectural assertion against balance/earnings leaks on weighing receipts
    upper_msg = msg.upper()
    for forbidden in ("KES", "BAL", "SALIO", "EST"):
        if forbidden in upper_msg:
            raise RuntimeError(
                f"Architecture violation: weighing receipt contains forbidden token '{forbidden}'."
            )

    return enforce_sms_limit(msg, strict=True)


def build_settlement_sms(
    *,
    lang: str,
    reference_code: str,
    period_label: str,
    total_net_kg: Decimal,
    gross_kes: Decimal,
    total_deductions_kes: Decimal,
    net_payout_kes: Decimal,
    new_balance_kes: Decimal,
    ussd_code: str = "*384*4582#",
) -> str:
    use_lang = (lang or "SW").upper()
    period_short = period_label.strip()[:14]
    kg_str = f"{q_kg(total_net_kg):.1f}"
    gross_s = _fmt_money(gross_kes)
    ded_s = _fmt_money(total_deductions_kes)
    net_s = _fmt_money(net_payout_kes)
    bal_s = _fmt_money(new_balance_kes)

    if use_lang == "EN":
        msg = (
            f"{reference_code} {period_short} Pay: {kg_str}kg Gross {gross_s}, "
            f"Ded {ded_s}, Net KES {net_s} credited. Bal KES {bal_s}. Dial {ussd_code}"
        )
    else:
        msg = (
            f"{reference_code} Malipo {period_short}: {kg_str}kg Jum {gross_s}, "
            f"Makato {ded_s}, Halisi KES {net_s} imewekwa. Salio KES {bal_s}. {ussd_code}"
        )
    return enforce_sms_limit(msg, strict=True)


def build_deposit_confirmation_sms(
    *,
    lang: str,
    mpesa_receipt: str,
    amount_kes: Decimal,
    grower_number: str,
    new_balance_kes: Decimal,
    internal_ref: str,
    tx_time: Optional[datetime] = None,
) -> str:
    use_lang = (lang or "SW").upper()
    dt_str = _fmt_dt(tx_time)
    amt_s = _fmt_money(amount_kes)
    bal_s = _fmt_money(new_balance_kes)

    if use_lang == "EN":
        msg = (
            f"{mpesa_receipt} Confirmed. KES {amt_s} deposited to KTDA SACCO {grower_number} "
            f"on {dt_str}. New Bal: KES {bal_s}. Ref:{internal_ref}"
        )
    else:
        msg = (
            f"{mpesa_receipt} Imethibitishwa. KES {amt_s} imewekwa KTDA SACCO {grower_number} "
            f"tar {dt_str}. Salio: KES {bal_s}. Kumb:{internal_ref}"
        )
    return enforce_sms_limit(msg, strict=True)


def build_withdrawal_receipt_sms(
    *,
    lang: str,
    mpesa_receipt: str,
    amount_kes: Decimal,
    fee_kes: Decimal,
    new_balance_kes: Decimal,
    internal_ref: str,
    tx_time: Optional[datetime] = None,
) -> str:
    use_lang = (lang or "SW").upper()
    dt_str = _fmt_dt(tx_time)
    amt_s = _fmt_money(amount_kes)
    fee_s = _fmt_money(fee_kes)
    bal_s = _fmt_money(new_balance_kes)

    if use_lang == "EN":
        msg = (
            f"{mpesa_receipt} Confirmed. KES {amt_s} sent from KTDA SACCO to M-Pesa "
            f"on {dt_str}. Fee KES {fee_s}. Bal: KES {bal_s}. Ref:{internal_ref}"
        )
    else:
        msg = (
            f"{mpesa_receipt} Imethibitishwa. KES {amt_s} imetumwa M-Pesa kutoka KTDA SACCO "
            f"tar {dt_str}. Ada KES {fee_s}. Salio: KES {bal_s}. {internal_ref}"
        )
    return enforce_sms_limit(msg, strict=True)


def build_b2c_reversal_sms(
    *,
    lang: str,
    internal_ref: str,
    amount_kes: Decimal,
    total_reversed_kes: Decimal,
    new_balance_kes: Decimal,
    tx_time: Optional[datetime] = None,
) -> str:
    use_lang = (lang or "SW").upper()
    dt_str = _fmt_dt(tx_time)
    amt_s = _fmt_money(amount_kes)
    tot_s = _fmt_money(total_reversed_kes)
    bal_s = _fmt_money(new_balance_kes)

    if use_lang == "EN":
        msg = (
            f"KTDA SACCO: Withdrawal {internal_ref} of KES {amt_s} failed on {dt_str}. "
            f"KES {tot_s} (incl. fee) reversed. Bal: KES {bal_s}."
        )
    else:
        msg = (
            f"KTDA SACCO: Utoaji {internal_ref} wa KES {amt_s} umeshindikana {dt_str}. "
            f"KES {tot_s} (na ada) imerejeshwa. Salio: KES {bal_s}."
        )
    return enforce_sms_limit(msg, strict=True)


def build_on_demand_statement_sms(farmer: Farmer) -> str:
    use_lang = (farmer.preferred_lang or "SW").upper()
    dt_str = _fmt_dt(now_eat())
    bal = _fmt_money(farmer.withdrawable_balance_kes)
    shares = _fmt_money(farmer.sacco_shares_kes)
    month_kg = f"{farmer.current_month_net_kg():.1f}"
    inp = _fmt_money(farmer.active_input_balance())
    loan = _fmt_money(farmer.active_loan_balance())

    if use_lang == "EN":
        msg = (
            f"KTDA SACCO {farmer.grower_number} {dt_str}: Bal KES {bal}, Shares KES {shares}, "
            f"Month {month_kg}kg, Inputs {inp}, Loans {loan}."
        )
    else:
        msg = (
            f"KTDA SACCO {farmer.grower_number} {dt_str}: Salio KES {bal}, Hisa KES {shares}, "
            f"Mwezi {month_kg}kg, Mbolea {inp}, Mikopo {loan}."
        )
    return enforce_sms_limit(msg, strict=True)


# ==============================================================================
# Africa's Talking Dispatch Engine (Mock / Sandbox / Live)
# ==============================================================================

def send_sms(
    *,
    phone_number: str,
    message: str,
    category: str,
    lang: str = "SW",
    farmer: Optional[Farmer] = None,
    commit: bool = True,
) -> SmsLog:
    """
    Dispatch a single-page SMS (<= 160 chars) via Africa's Talking API or Mock mode,
    and persist an immutable SmsLog audit row.
    """
    validated_msg = enforce_sms_limit(message, strict=True)
    normalized_phone = normalize_kenyan_phone(phone_number)
    mode = current_app.config.get("AT_MODE", "mock").lower()
    username = current_app.config.get("AT_USERNAME", "sandbox")
    api_key = current_app.config.get("AT_API_KEY", "")
    sender_id = current_app.config.get("AT_SENDER_ID", "")

    provider_msg_id = f"MOCK-{uuid.uuid4().hex[:10].upper()}"
    status = "SIMULATED"

    if mode in ("sandbox", "live") and api_key and api_key != "your_africas_talking_api_key":
        endpoint = AT_LIVE_SMS_URL if mode == "live" else AT_SANDBOX_SMS_URL
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "apiKey": api_key,
        }
        payload = {
            "username": username,
            "to": normalized_phone,
            "message": validated_msg,
        }
        if sender_id and mode == "live":
            payload["from"] = sender_id
        try:
            resp = requests.post(endpoint, headers=headers, data=payload, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            recipients = data.get("SMSMessageData", {}).get("Recipients", [])
            if recipients:
                provider_msg_id = recipients[0].get("messageId", provider_msg_id)
                at_status = recipients[0].get("status", "Success")
                status = "SENT" if "success" in at_status.lower() else "FAILED"
            else:
                status = "SENT"
        except Exception as exc:
            provider_msg_id = f"ERR-{uuid.uuid4().hex[:8].upper()}"
            status = "FAILED"
            current_app.logger.warning("Africa's Talking SMS dispatch failed: %s", exc)
    else:
        mode = "mock"

    log = SmsLog(
        farmer_id=farmer.id if farmer else None,
        phone_number=normalized_phone,
        lang=(lang or "SW").upper(),
        category=category,
        message=validated_msg,
        char_count=len(validated_msg),
        provider_mode=mode,
        provider_message_id=provider_msg_id,
        status=status,
        created_at=now_eat(),
    )
    db.session.add(log)
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return log


def send_weighing_receipt(delivery: GreenLeafDelivery, commit: bool = True) -> SmsLog:
    msg = build_weighing_receipt_sms(delivery, lang=delivery.farmer.preferred_lang)
    log = send_sms(
        phone_number=delivery.farmer.phone_number,
        message=msg,
        category="WEIGHING_RECEIPT",
        lang=delivery.farmer.preferred_lang,
        farmer=delivery.farmer,
        commit=False,
    )
    delivery.sms_sent = True
    delivery.sms_log_id = log.id
    if commit:
        db.session.commit()
    return log


def broadcast_bilingual_advisory(
    *,
    body_en: str,
    body_sw: str,
    category: str,
    farmers: Optional[Iterable[Farmer]] = None,
    buying_center_id: Optional[int] = None,
    single_farmer_id: Optional[int] = None,
) -> list[SmsLog]:
    """
    Send a bilingual official advisory to targeted farmers in each farmer's preferred_lang.
    Both EN and SW bodies are validated <= 160 chars before dispatching any SMS.
    """
    clean_en = enforce_sms_limit(body_en, strict=True)
    clean_sw = enforce_sms_limit(body_sw, strict=True)

    if farmers is None:
        query = Farmer.query.filter_by(is_active=True)
        if single_farmer_id:
            query = query.filter_by(id=single_farmer_id)
        elif buying_center_id:
            query = query.filter_by(buying_center_id=buying_center_id)
        target_farmers = query.order_by(Farmer.id).all()
    else:
        target_farmers = list(farmers)

    logs: list[SmsLog] = []
    for farmer in target_farmers:
        lang = (farmer.preferred_lang or "SW").upper()
        body = clean_en if lang == "EN" else clean_sw
        log = send_sms(
            phone_number=farmer.phone_number,
            message=body,
            category=category,
            lang=lang,
            farmer=farmer,
            commit=False,
        )
        logs.append(log)

    db.session.commit()
    return logs
