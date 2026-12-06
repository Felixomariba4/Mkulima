"""
Safaricom M-Pesa Daraja Integration Service (STK Push + B2C + Idempotent Callbacks).

Features:
- Sandbox, Live, and Mock modes driven by .env (MPESA_MODE).
- STK Push (Deposit to Farmer SACCO Wallet) + /api/mpesa/stk-callback credit & SMS.
- B2C (Withdrawal from Farmer SACCO Wallet to M-Pesa) + /api/mpesa/b2c/result
  with automatic exact-cent wallet reversal on failure/timeout & bilingual SMS.
- Full double-entry WalletLedger audit trail on every coin movement.
"""
from __future__ import annotations

import base64
import json
import uuid
from decimal import Decimal
from typing import Any, Optional

import requests
from flask import current_app

from models import (
    Farmer,
    MpesaTransaction,
    SaccoRuleConfig,
    WalletLedger,
    db,
    normalize_kenyan_phone,
    now_eat,
    q_money,
)
from services.sms_advisory_service import (
    build_b2c_reversal_sms,
    build_deposit_confirmation_sms,
    build_withdrawal_receipt_sms,
    send_sms,
)

DARAJA_SANDBOX_BASE = "https://sandbox.safaricom.co.ke"
DARAJA_LIVE_BASE = "https://api.safaricom.co.ke"


def _daraja_base_url() -> str:
    mode = current_app.config.get("MPESA_MODE", "mock").lower()
    return DARAJA_LIVE_BASE if mode == "live" else DARAJA_SANDBOX_BASE


def _phone_for_daraja(phone: str) -> str:
    """Convert +2547XXXXXXXX to 2547XXXXXXXX required by Safaricom Daraja."""
    return normalize_kenyan_phone(phone).lstrip("+")


def _generate_ref(prefix: str) -> str:
    stamp = now_eat().strftime("%y%m%d")
    suffix = uuid.uuid4().hex[:5].upper()
    return f"{prefix}{stamp}{suffix}"


def _generate_mock_mpesa_receipt() -> str:
    return f"SL{uuid.uuid4().hex[:8].upper()}"


def _get_active_rules() -> SaccoRuleConfig:
    rules = SaccoRuleConfig.query.filter_by(is_active=True).order_by(SaccoRuleConfig.id.desc()).first()
    if not rules:
        rules = SaccoRuleConfig()
        db.session.add(rules)
        db.session.flush()
    return rules


def get_daraja_access_token() -> str:
    """Fetch OAuth Bearer token from Safaricom Daraja."""
    key = current_app.config.get("MPESA_CONSUMER_KEY", "")
    secret = current_app.config.get("MPESA_CONSUMER_SECRET", "")
    if not key or not secret or key.startswith("your_"):
        raise RuntimeError("Daraja consumer key/secret not configured.")

    url = f"{_daraja_base_url()}/oauth/v1/generate?grant_type=client_credentials"
    resp = requests.get(url, auth=(key, secret), timeout=15)
    resp.raise_for_status()
    return resp.json()["access_token"]


# ==============================================================================
# 1. STK Push — Farmer Deposit to SACCO Wallet
# ==============================================================================

def initiate_stk_push(farmer: Farmer, amount_kes: Decimal) -> MpesaTransaction:
    """
    Initiate Lipa Na M-Pesa Online STK Push for a farmer deposit.
    Wallet is NOT credited yet; credit occurs upon verified /api/mpesa/stk-callback.
    """
    amt = q_money(amount_kes)
    if amt < Decimal("10.00"):
        raise ValueError("Minimum deposit amount is KES 10.00.")
    if amt > Decimal("300000.00"):
        raise ValueError("Maximum single M-Pesa deposit is KES 300,000.00.")

    internal_ref = _generate_ref("DEP")
    checkout_id = f"ws_CO_{now_eat().strftime('%d%m%Y%H%M%S')}_{uuid.uuid4().hex[:6]}"
    mode = current_app.config.get("MPESA_MODE", "mock").lower()

    if mode in ("sandbox", "live"):
        consumer_key = current_app.config.get("MPESA_CONSUMER_KEY", "")
        passkey = current_app.config.get("MPESA_PASSKEY", "")
        shortcode = current_app.config.get("MPESA_SHORTCODE", "174379")
        callback_base = current_app.config.get("MPESA_CALLBACK_BASE_URL", "").rstrip("/")

        if consumer_key and not consumer_key.startswith("your_") and passkey and not passkey.startswith("your_"):
            token = get_daraja_access_token()
            timestamp = now_eat().strftime("%Y%m%d%H%M%S")
            password = base64.b64encode(f"{shortcode}{passkey}{timestamp}".encode()).decode()
            payload = {
                "BusinessShortCode": shortcode,
                "Password": password,
                "Timestamp": timestamp,
                "TransactionType": "CustomerPayBillOnline",
                "Amount": int(amt),
                "PartyA": _phone_for_daraja(farmer.phone_number),
                "PartyB": shortcode,
                "PhoneNumber": _phone_for_daraja(farmer.phone_number),
                "CallBackURL": f"{callback_base}/api/mpesa/stk-callback",
                "AccountReference": farmer.grower_number,
                "TransactionDesc": f"SACCO Deposit {farmer.grower_number}",
            }
            resp = requests.post(
                f"{_daraja_base_url()}/mpesa/stkpush/v1/processrequest",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json=payload,
                timeout=20,
            )
            resp.raise_for_status()
            body = resp.json()
            checkout_id = body.get("CheckoutRequestID", checkout_id)

    tx = MpesaTransaction(
        farmer_id=farmer.id,
        tx_type="DEPOSIT_STK",
        phone_number=farmer.phone_number,
        amount_kes=amt,
        fee_kes=Decimal("0.00"),
        total_debited_kes=Decimal("0.00"),
        internal_ref=internal_ref,
        checkout_request_id=checkout_id,
        status="PENDING",
        result_desc="STK Push sent to handset; awaiting farmer M-Pesa PIN",
        created_at=now_eat(),
    )
    db.session.add(tx)
    db.session.commit()
    return tx


def process_stk_callback(payload: dict[str, Any]) -> dict[str, Any]:
    """
    Idempotent handler for /api/mpesa/stk-callback.
    Credits farmer.withdrawable_balance_kes and writes WalletLedger + SMS on ResultCode == 0.
    """
    stk = payload.get("Body", {}).get("stkCallback", {})
    checkout_id = stk.get("CheckoutRequestID")
    result_code = str(stk.get("ResultCode", ""))
    result_desc = stk.get("ResultDesc", "")

    if not checkout_id:
        return {"ok": False, "error": "Missing CheckoutRequestID"}

    tx = MpesaTransaction.query.filter_by(checkout_request_id=checkout_id).first()
    if not tx:
        return {"ok": False, "error": f"Unknown CheckoutRequestID: {checkout_id}"}

    # Idempotency guard
    if tx.status in ("COMPLETED", "FAILED"):
        return {"ok": True, "idempotent": True, "status": tx.status, "internal_ref": tx.internal_ref}

    tx.raw_callback_json = json.dumps(payload)
    tx.result_code = result_code
    tx.result_desc = result_desc
    tx.completed_at = now_eat()

    if result_code == "0":
        items = stk.get("CallbackMetadata", {}).get("Item", [])
        meta = {item.get("Name"): item.get("Value") for item in items if isinstance(item, dict)}
        confirmed_amount = q_money(meta.get("Amount", tx.amount_kes))
        mpesa_receipt = str(meta.get("MpesaReceiptNumber") or _generate_mock_mpesa_receipt())

        farmer = db.session.get(Farmer, tx.farmer_id)
        bal_before = q_money(farmer.withdrawable_balance_kes)
        bal_after = q_money(bal_before + confirmed_amount)
        farmer.withdrawable_balance_kes = bal_after

        tx.amount_kes = confirmed_amount
        tx.mpesa_receipt = mpesa_receipt
        tx.status = "COMPLETED"

        db.session.add(
            WalletLedger(
                farmer_id=farmer.id,
                entry_type="MPESA_DEPOSIT",
                direction="CREDIT",
                amount_kes=confirmed_amount,
                balance_before=bal_before,
                balance_after=bal_after,
                reference_code=tx.internal_ref,
                mpesa_receipt=mpesa_receipt,
                description=f"M-Pesa STK Deposit ({mpesa_receipt})",
                timestamp=now_eat(),
            )
        )
        db.session.flush()

        sms_body = build_deposit_confirmation_sms(
            lang=farmer.preferred_lang,
            mpesa_receipt=mpesa_receipt,
            amount_kes=confirmed_amount,
            grower_number=farmer.grower_number,
            new_balance_kes=bal_after,
            internal_ref=tx.internal_ref,
            tx_time=tx.completed_at,
        )
        send_sms(
            phone_number=farmer.phone_number,
            message=sms_body,
            category="DEPOSIT",
            lang=farmer.preferred_lang,
            farmer=farmer,
            commit=False,
        )
        db.session.commit()
        return {
            "ok": True,
            "status": "COMPLETED",
            "internal_ref": tx.internal_ref,
            "mpesa_receipt": mpesa_receipt,
            "new_balance_kes": str(bal_after),
        }

    tx.status = "FAILED"
    db.session.commit()
    return {"ok": True, "status": "FAILED", "internal_ref": tx.internal_ref, "result_desc": result_desc}


# ==============================================================================
# 2. B2C Disbursement — Farmer Withdrawal to M-Pesa (with Auto-Reversal)
# ==============================================================================

def initiate_b2c_withdrawal(farmer: Farmer, amount_kes: Decimal) -> MpesaTransaction:
    """
    Atomically debit farmer.withdrawable_balance_kes (amount + SACCO withdrawal fee),
    record double-entry WalletLedger debit, and trigger Safaricom Daraja B2C payout.
    If Daraja B2C callback reports failure/timeout, the debit is automatically reversed.
    """
    rules = _get_active_rules()
    amt = q_money(amount_kes)
    fee = q_money(rules.withdrawal_fee_kes)
    min_w = q_money(rules.min_withdrawal_kes)
    max_w = q_money(rules.max_single_withdrawal_kes)

    if amt < min_w:
        raise ValueError(f"Minimum withdrawal is KES {min_w:,.2f}.")
    if amt > max_w:
        raise ValueError(f"Maximum single withdrawal is KES {max_w:,.2f}.")

    total_debit = q_money(amt + fee)
    bal_before = q_money(farmer.withdrawable_balance_kes)
    if total_debit > bal_before:
        raise ValueError(
            f"Insufficient cleared balance. Need KES {total_debit:,.2f} "
            f"(KES {amt:,.2f} + KES {fee:,.2f} fee); available KES {bal_before:,.2f}."
        )

    bal_after = q_money(bal_before - total_debit)
    farmer.withdrawable_balance_kes = bal_after

    internal_ref = _generate_ref("WDR")
    orig_conv_id = f"AG_{now_eat().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:8]}"
    conv_id = f"CONV_{uuid.uuid4().hex[:10].upper()}"

    db.session.add(
        WalletLedger(
            farmer_id=farmer.id,
            entry_type="MPESA_WITHDRAWAL",
            direction="DEBIT",
            amount_kes=total_debit,
            balance_before=bal_before,
            balance_after=bal_after,
            reference_code=internal_ref,
            mpesa_receipt=None,
            description=f"M-Pesa B2C Withdrawal KES {amt:,.2f} + Fee KES {fee:,.2f}",
            timestamp=now_eat(),
        )
    )

    tx = MpesaTransaction(
        farmer_id=farmer.id,
        tx_type="WITHDRAWAL_B2C",
        phone_number=farmer.phone_number,
        amount_kes=amt,
        fee_kes=fee,
        total_debited_kes=total_debit,
        internal_ref=internal_ref,
        conversation_id=conv_id,
        originator_conversation_id=orig_conv_id,
        status="PENDING",
        result_desc="B2C payout queued with Safaricom M-Pesa",
        created_at=now_eat(),
    )
    db.session.add(tx)
    db.session.flush()

    mode = current_app.config.get("MPESA_MODE", "mock").lower()
    if mode in ("sandbox", "live"):
        consumer_key = current_app.config.get("MPESA_CONSUMER_KEY", "")
        sec_cred = current_app.config.get("MPESA_SECURITY_CREDENTIAL", "")
        if consumer_key and not consumer_key.startswith("your_") and sec_cred and not sec_cred.startswith("your_"):
            try:
                token = get_daraja_access_token()
                callback_base = current_app.config.get("MPESA_CALLBACK_BASE_URL", "").rstrip("/")
                payload = {
                    "OriginatorConversationID": orig_conv_id,
                    "InitiatorName": current_app.config.get("MPESA_INITIATOR_NAME", "testapi"),
                    "SecurityCredential": sec_cred,
                    "CommandID": "BusinessPayment",
                    "Amount": int(amt),
                    "PartyA": current_app.config.get("MPESA_B2C_SHORTCODE", "600986"),
                    "PartyB": _phone_for_daraja(farmer.phone_number),
                    "Remarks": f"KTDA SACCO Withdrawal {internal_ref}",
                    "QueueTimeOutURL": f"{callback_base}/api/mpesa/b2c/timeout",
                    "ResultURL": f"{callback_base}/api/mpesa/b2c/result",
                    "Occasion": farmer.grower_number,
                }
                resp = requests.post(
                    f"{_daraja_base_url()}/mpesa/b2c/v3/paymentrequest",
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    json=payload,
                    timeout=20,
                )
                resp.raise_for_status()
                body = resp.json()
                tx.conversation_id = body.get("ConversationID", conv_id)
                tx.originator_conversation_id = body.get("OriginatorConversationID", orig_conv_id)
            except Exception as exc:
                # Immediate dispatch failure -> reverse wallet debit automatically
                db.session.commit()
                process_b2c_result(
                    {
                        "Result": {
                            "ResultCode": 1,
                            "ResultDesc": f"Daraja dispatch error: {exc}",
                            "OriginatorConversationID": tx.originator_conversation_id,
                            "ConversationID": tx.conversation_id,
                        }
                    }
                )
                return tx

    db.session.commit()
    return tx


def process_b2c_result(payload: dict[str, Any]) -> dict[str, Any]:
    """
    Idempotent handler for /api/mpesa/b2c/result (and /api/mpesa/b2c/timeout).
    - ResultCode == 0: mark COMPLETED, stamp M-Pesa receipt, send withdrawal SMS.
    - ResultCode != 0: automatically reverse wallet debit (amount + fee),
      record WalletLedger reversal entry, and send bilingual failure reversal SMS.
    """
    result = payload.get("Result", payload)
    conv_id = result.get("ConversationID")
    orig_conv_id = result.get("OriginatorConversationID")
    result_code = str(result.get("ResultCode", "1"))
    result_desc = result.get("ResultDesc", "B2C processing result")

    tx = None
    if conv_id:
        tx = MpesaTransaction.query.filter_by(conversation_id=conv_id).first()
    if not tx and orig_conv_id:
        tx = MpesaTransaction.query.filter_by(originator_conversation_id=orig_conv_id).first()
    if not tx:
        return {"ok": False, "error": "Unknown B2C ConversationID / OriginatorConversationID"}

    # Idempotency guard
    if tx.status in ("COMPLETED", "FAILED_REVERSED"):
        return {"ok": True, "idempotent": True, "status": tx.status, "internal_ref": tx.internal_ref}

    tx.raw_callback_json = json.dumps(payload)
    tx.result_code = result_code
    tx.result_desc = result_desc
    tx.completed_at = now_eat()
    farmer = db.session.get(Farmer, tx.farmer_id)

    if result_code == "0":
        mpesa_receipt = str(result.get("TransactionID") or _generate_mock_mpesa_receipt())
        tx.mpesa_receipt = mpesa_receipt
        tx.status = "COMPLETED"

        # Stamp M-Pesa receipt onto the original withdrawal WalletLedger entry
        ledger_entry = (
            WalletLedger.query.filter_by(
                farmer_id=farmer.id,
                reference_code=tx.internal_ref,
                entry_type="MPESA_WITHDRAWAL",
            )
            .order_by(WalletLedger.id.desc())
            .first()
        )
        if ledger_entry:
            ledger_entry.mpesa_receipt = mpesa_receipt

        sms_body = build_withdrawal_receipt_sms(
            lang=farmer.preferred_lang,
            mpesa_receipt=mpesa_receipt,
            amount_kes=q_money(tx.amount_kes),
            fee_kes=q_money(tx.fee_kes),
            new_balance_kes=q_money(farmer.withdrawable_balance_kes),
            internal_ref=tx.internal_ref,
            tx_time=tx.completed_at,
        )
        send_sms(
            phone_number=farmer.phone_number,
            message=sms_body,
            category="WITHDRAWAL",
            lang=farmer.preferred_lang,
            farmer=farmer,
            commit=False,
        )
        db.session.commit()
        return {
            "ok": True,
            "status": "COMPLETED",
            "internal_ref": tx.internal_ref,
            "mpesa_receipt": mpesa_receipt,
            "new_balance_kes": str(q_money(farmer.withdrawable_balance_kes)),
        }

    # Failure or Timeout -> Automatic Exact-Cent Reversal
    refund_total = q_money(tx.total_debited_kes)
    bal_before = q_money(farmer.withdrawable_balance_kes)
    bal_after = q_money(bal_before + refund_total)
    farmer.withdrawable_balance_kes = bal_after
    tx.status = "FAILED_REVERSED"

    db.session.add(
        WalletLedger(
            farmer_id=farmer.id,
            entry_type="MPESA_REVERSAL",
            direction="CREDIT",
            amount_kes=refund_total,
            balance_before=bal_before,
            balance_after=bal_after,
            reference_code=f"REV-{tx.internal_ref}",
            mpesa_receipt=None,
            description=f"Auto-reversal for failed B2C {tx.internal_ref} ({result_desc[:80]})",
            timestamp=now_eat(),
        )
    )
    db.session.flush()

    sms_body = build_b2c_reversal_sms(
        lang=farmer.preferred_lang,
        internal_ref=tx.internal_ref,
        amount_kes=q_money(tx.amount_kes),
        total_reversed_kes=refund_total,
        new_balance_kes=bal_after,
        tx_time=tx.completed_at,
    )
    send_sms(
        phone_number=farmer.phone_number,
        message=sms_body,
        category="REVERSAL",
        lang=farmer.preferred_lang,
        farmer=farmer,
        commit=False,
    )
    db.session.commit()
    return {
        "ok": True,
        "status": "FAILED_REVERSED",
        "internal_ref": tx.internal_ref,
        "reversed_kes": str(refund_total),
        "new_balance_kes": str(bal_after),
    }


# ==============================================================================
# 3. Sandbox / Mock Callback Payload Builders (for Admin USSD Simulator)
# ==============================================================================

def build_mock_stk_callback_payload(tx: MpesaTransaction, success: bool = True) -> dict[str, Any]:
    if success:
        return {
            "Body": {
                "stkCallback": {
                    "MerchantRequestID": f"MOCK-MR-{tx.id}",
                    "CheckoutRequestID": tx.checkout_request_id,
                    "ResultCode": 0,
                    "ResultDesc": "The service request is processed successfully.",
                    "CallbackMetadata": {
                        "Item": [
                            {"Name": "Amount", "Value": float(q_money(tx.amount_kes))},
                            {"Name": "MpesaReceiptNumber", "Value": _generate_mock_mpesa_receipt()},
                            {"Name": "PhoneNumber", "Value": _phone_for_daraja(tx.phone_number)},
                        ]
                    },
                }
            }
        }
    return {
        "Body": {
            "stkCallback": {
                "MerchantRequestID": f"MOCK-MR-{tx.id}",
                "CheckoutRequestID": tx.checkout_request_id,
                "ResultCode": 1032,
                "ResultDesc": "Request cancelled by user",
            }
        }
    }


def build_mock_b2c_result_payload(tx: MpesaTransaction, success: bool = True) -> dict[str, Any]:
    if success:
        return {
            "Result": {
                "ResultType": 0,
                "ResultCode": 0,
                "ResultDesc": "The service request is processed successfully.",
                "OriginatorConversationID": tx.originator_conversation_id,
                "ConversationID": tx.conversation_id,
                "TransactionID": _generate_mock_mpesa_receipt(),
            }
        }
    return {
        "Result": {
            "ResultType": 0,
            "ResultCode": 2001,
            "ResultDesc": "B2C payout failed: recipient M-Pesa account limit/timeout",
            "OriginatorConversationID": tx.originator_conversation_id,
            "ConversationID": tx.conversation_id,
            "TransactionID": "",
        }
    }
