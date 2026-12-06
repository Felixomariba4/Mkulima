"""
End-to-end verification suite for Mkulima KTDA & Tea SACCO Admin Backend + USSD/SMS System.
Uses an isolated in-memory SQLite database so the seeded production/demo DB stays untouched.
"""
from __future__ import annotations

import os
import sys
from datetime import date
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import Config
from app import create_app
from models import (
    AdvisoryTemplate,
    Farmer,
    GreenLeafDelivery,
    KenyanHoliday,
    MpesaTransaction,
    SmsLog,
    SubscriptionInvoice,
    WalletLedger,
    db,
    q_money,
)
from seed import seed_database
from services.mpesa_service import (
    build_mock_b2c_result_payload,
    build_mock_stk_callback_payload,
)
from services.scheduler_service import dispatch_due_kenyan_holidays
from services.settlement_service import execute_settlement
from services.subscription_service import (
    calculate_current_usage,
    generate_monthly_saas_invoice,
    mark_invoice_paid,
    update_subscription_plan,
)
from services.sms_advisory_service import (
    MAX_SMS_LENGTH,
    build_b2c_reversal_sms,
    build_deposit_confirmation_sms,
    build_on_demand_statement_sms,
    build_settlement_sms,
    build_weighing_receipt_sms,
    build_withdrawal_receipt_sms,
)


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SCHEDULER_ENABLED = False
    AT_MODE = "mock"
    MPESA_MODE = "mock"


def run_all_checks() -> None:
    app = create_app(config_class=TestConfig, start_scheduler=False)

    with app.app_context():
        db.create_all()
        seed_database()

        client = app.test_client()

        # 1. Verify Admin Route Protection (Zero unauthenticated access)
        for path in ("/dashboard", "/leaf-sales", "/factory", "/sacco-rules", "/advisories", "/ussd-tester"):
            resp = client.get(path, follow_redirects=False)
            assert resp.status_code == 302 and "/login" in resp.location, f"{path} not login-protected"

        # Login as seeded admin
        login_resp = client.post("/login", data={"username": "admin", "password": "Admin@2026"}, follow_redirects=True)
        assert login_resp.status_code == 200 and b"Operations" in login_resp.data

        # Verify all Admin pages render 200 OK
        for path in ("/dashboard", "/leaf-sales", "/factory", "/sacco-rules", "/advisories", "/ussd-tester"):
            resp = client.get(path)
            assert resp.status_code == 200, f"Admin page {path} failed with {resp.status_code}"

        # 2. Verify ALL seeded Holiday & Advisory Templates are strictly <= 160 chars in EN & SW
        for h in KenyanHoliday.query.all():
            assert len(h.message_en) <= MAX_SMS_LENGTH, f"Holiday EN > 160: {h.name}"
            assert len(h.message_sw) <= MAX_SMS_LENGTH, f"Holiday SW > 160: {h.name}"
        for t in AdvisoryTemplate.query.all():
            assert len(t.body_en) <= MAX_SMS_LENGTH, f"Template EN > 160: {t.code}"
            assert len(t.body_sw) <= MAX_SMS_LENGTH, f"Template SW > 160: {t.code}"

        # 3. Verify Green Leaf Weighing & Strict Hardcopy Receipt Rule (NO KES, NO BAL, <= 160)
        farmer_sw = Farmer.query.filter_by(grower_number="KTDA-001042").first()
        farmer_en = Farmer.query.filter_by(grower_number="KTDA-001088").first()

        weigh_resp = client.post(
            "/leaf-sales",
            data={
                "action": "record_delivery",
                "farmer_id": farmer_sw.id,
                "buying_center_id": farmer_sw.buying_center_id,
                "gross_kg": "55.50",
                "tare_kg": "1.50",
                "reject_kg": "0.50",
                "leaf_grade_note": "Fine plucking",
            },
            follow_redirects=True,
        )
        assert weigh_resp.status_code == 200
        latest_delivery = GreenLeafDelivery.query.order_by(GreenLeafDelivery.id.desc()).first()
        assert latest_delivery.net_kg == Decimal("53.50")
        assert latest_delivery.sms_sent is True
        receipt_sms = db.session.get(SmsLog, latest_delivery.sms_log_id)
        assert receipt_sms is not None and receipt_sms.char_count <= MAX_SMS_LENGTH
        for forbidden in ("KES", "BAL", "SALIO", "EST"):
            assert forbidden not in receipt_sms.message.upper(), f"Forbidden token '{forbidden}' in weighing SMS!"
        # Also test EN hardcopy builder directly
        en_receipt = build_weighing_receipt_sms(latest_delivery, lang="EN")
        assert len(en_receipt) <= MAX_SMS_LENGTH and "KES" not in en_receipt.upper() and "BAL" not in en_receipt.upper()

        # 4. Verify Factory Production & Out-Turn Ratio + Buying Center Reconciliation
        today_iso = date.today().isoformat()
        fac_resp = client.post(
            "/factory",
            data={
                "production_date": today_iso,
                "factory_green_leaf_kg": "200.00",
                "grade_bp1_kg": "10.00",
                "grade_pf1_kg": "16.00",
                "grade_pd_kg": "8.00",
                "grade_d1_kg": "5.00",
                "grade_orthodox_kg": "3.00",
                "grade_secondary_kg": "2.00",
                "notes": "Test batch verification",
            },
            follow_redirects=True,
        )
        assert fac_resp.status_code == 200 and b"22.00%" in fac_resp.data

        # 5. Verify Exact SACCO Deduction Waterfall (Decimal Coin Accuracy)
        wallet_before = q_money(farmer_sw.withdrawable_balance_kes)
        shares_before = q_money(farmer_sw.sacco_shares_kes)
        run = execute_settlement(
            settlement_type="MONTHLY",
            period_label="Dec 2026",
            period_start=date(2026, 12, 1),
            period_end=date(2026, 12, 31),
            executed_by_id=1,
            send_notifications=True,
        )
        assert run.total_farmers >= 6
        assert q_money(
            run.total_cess_kes
            + run.total_input_recovery_kes
            + run.total_shares_kes
            + run.total_loan_recovery_kes
            + run.total_net_paid_kes
        ) == q_money(run.total_gross_kes), "Waterfall sum mismatch!"

        db.session.refresh(farmer_sw)
        line_sw = run.lines.filter_by(farmer_id=farmer_sw.id).first()
        assert q_money(farmer_sw.withdrawable_balance_kes) == q_money(wallet_before + line_sw.net_payout_kes)
        assert q_money(farmer_sw.sacco_shares_kes) == q_money(shares_before + line_sw.share_contribution_kes)

        # Verify settlement SMS <= 160 chars
        set_sms = SmsLog.query.filter_by(farmer_id=farmer_sw.id, category="SETTLEMENT").order_by(SmsLog.id.desc()).first()
        assert set_sms and set_sms.char_count <= MAX_SMS_LENGTH

        # 6. Verify Bilingual USSD Flows (*384*4582#)
        # 6a. Initial dial (SW farmer)
        r = client.post("/api/ussd", data={"sessionId": "S1", "serviceCode": "*384*4582#", "phoneNumber": farmer_sw.phone_number, "text": ""})
        assert r.status_code == 200 and r.data.decode().startswith("CON ") and "Weka PIN" in r.data.decode()

        # 6b. Toggle language at PIN screen using 98 -> switches SW to EN and persists
        r = client.post("/api/ussd", data={"sessionId": "S1", "serviceCode": "*384*4582#", "phoneNumber": farmer_sw.phone_number, "text": "98"})
        assert "Enter 4-digit PIN" in r.data.decode()
        db.session.refresh(farmer_sw)
        assert farmer_sw.preferred_lang == "EN"

        # 6c. Continue session with 98*1234 -> MUST NOT toggle back to SW!
        r = client.post("/api/ussd", data={"sessionId": "S1", "serviceCode": "*384*4582#", "phoneNumber": farmer_sw.phone_number, "text": "98*1234"})
        assert "KTDA SACCO Menu:" in r.data.decode()
        db.session.refresh(farmer_sw)
        assert farmer_sw.preferred_lang == "EN"

        # 6d. Toggle language on main menu using 0 -> switches EN back to SW
        r = client.post("/api/ussd", data={"sessionId": "S1", "serviceCode": "*384*4582#", "phoneNumber": farmer_sw.phone_number, "text": "98*1234*0"})
        assert "Menyu ya KTDA SACCO:" in r.data.decode()
        db.session.refresh(farmer_sw)
        assert farmer_sw.preferred_lang == "SW"

        # 6e. Balance check + request SMS statement (1*1)
        r = client.post("/api/ussd", data={"sessionId": "S2", "serviceCode": "*384*4582#", "phoneNumber": farmer_en.phone_number, "text": "2345*1*1"})
        assert "statement sent" in r.data.decode().lower()

        # 7. Verify USSD STK Push Deposit + Callback Credit + Idempotency
        bal_pre_dep = q_money(farmer_en.withdrawable_balance_kes)
        r = client.post("/api/ussd", data={"sessionId": "S3", "serviceCode": "*384*4582#", "phoneNumber": farmer_en.phone_number, "text": "2345*3*1500*1"})
        assert r.data.decode().startswith("END ") and "prompt" in r.data.decode().lower()
        stk_tx = MpesaTransaction.query.filter_by(farmer_id=farmer_en.id, tx_type="DEPOSIT_STK").order_by(MpesaTransaction.id.desc()).first()
        assert stk_tx and stk_tx.status == "PENDING"

        stk_payload = build_mock_stk_callback_payload(stk_tx, success=True)
        cb1 = client.post("/api/mpesa/stk-callback", json=stk_payload)
        assert cb1.status_code == 200
        db.session.refresh(farmer_en)
        assert q_money(farmer_en.withdrawable_balance_kes) == q_money(bal_pre_dep + Decimal("1500.00"))

        # Duplicate callback MUST be idempotent (no double credit)
        cb2 = client.post("/api/mpesa/stk-callback", json=stk_payload)
        assert cb2.status_code == 200 and cb2.get_json()["detail"].get("idempotent") is True
        db.session.refresh(farmer_en)
        assert q_money(farmer_en.withdrawable_balance_kes) == q_money(bal_pre_dep + Decimal("1500.00"))

        # 8. Verify USSD B2C Withdrawal Success + Fee + SMS
        bal_pre_wdr = q_money(farmer_en.withdrawable_balance_kes)
        r = client.post("/api/ussd", data={"sessionId": "S4", "serviceCode": "*384*4582#", "phoneNumber": farmer_en.phone_number, "text": "2345*2*1000*1"})
        assert r.data.decode().startswith("END ") and "initiated" in r.data.decode().lower()
        b2c_ok_tx = MpesaTransaction.query.filter_by(farmer_id=farmer_en.id, tx_type="WITHDRAWAL_B2C").order_by(MpesaTransaction.id.desc()).first()
        db.session.refresh(farmer_en)
        assert q_money(farmer_en.withdrawable_balance_kes) == q_money(bal_pre_wdr - Decimal("1015.00"))

        ok_payload = build_mock_b2c_result_payload(b2c_ok_tx, success=True)
        res_ok = client.post("/api/mpesa/b2c/result", json=ok_payload)
        assert res_ok.status_code == 200 and res_ok.get_json()["detail"]["status"] == "COMPLETED"

        # 9. Verify USSD B2C Withdrawal Failure -> Automatic Exact-Cent Reversal + Reversal SMS + Idempotency
        bal_pre_fail = q_money(farmer_en.withdrawable_balance_kes)
        r = client.post("/api/ussd", data={"sessionId": "S5", "serviceCode": "*384*4582#", "phoneNumber": farmer_en.phone_number, "text": "2345*2*500*1"})
        assert r.data.decode().startswith("END ")
        b2c_fail_tx = MpesaTransaction.query.filter_by(farmer_id=farmer_en.id, tx_type="WITHDRAWAL_B2C").order_by(MpesaTransaction.id.desc()).first()
        db.session.refresh(farmer_en)
        assert q_money(farmer_en.withdrawable_balance_kes) == q_money(bal_pre_fail - Decimal("515.00"))

        fail_payload = build_mock_b2c_result_payload(b2c_fail_tx, success=False)
        res_fail = client.post("/api/mpesa/b2c/result", json=fail_payload)
        assert res_fail.status_code == 200 and res_fail.get_json()["detail"]["status"] == "FAILED_REVERSED"
        db.session.refresh(farmer_en)
        assert q_money(farmer_en.withdrawable_balance_kes) == bal_pre_fail, "Failed B2C did not restore exact balance!"

        # Duplicate failure callback MUST NOT double-reverse!
        res_fail_dup = client.post("/api/mpesa/b2c/result", json=fail_payload)
        assert res_fail_dup.get_json()["detail"].get("idempotent") is True
        db.session.refresh(farmer_en)
        assert q_money(farmer_en.withdrawable_balance_kes) == bal_pre_fail

        # 10. Verify Automated Kenyan Public Holiday Scheduler Dispatch (Jamhuri Day 12 Dec)
        sent_count = dispatch_due_kenyan_holidays(app, force_date=date(2026, 12, 12))
        assert sent_count == 6, f"Expected 6 holiday SMS, got {sent_count}"
        # Running again on same year MUST NOT resend
        sent_again = dispatch_due_kenyan_holidays(app, force_date=date(2026, 12, 12))
        assert sent_again == 0

        # 11. Verify EVERY SINGLE SmsLog in the database is <= 160 chars
        all_sms = SmsLog.query.all()
        assert len(all_sms) > 10
        for log in all_sms:
            assert len(log.message) <= MAX_SMS_LENGTH and log.char_count <= MAX_SMS_LENGTH, (
                f"SMS {log.id} ({log.category}) exceeded 160 chars: {log.char_count}"
            )

        # 12. Verify WalletLedger double-entry continuity for farmer_en
        entries = WalletLedger.query.filter_by(farmer_id=farmer_en.id).order_by(WalletLedger.id.asc()).all()
        assert len(entries) >= 5
        for i in range(1, len(entries)):
            assert q_money(entries[i].balance_before) == q_money(entries[i - 1].balance_after), (
                f"Ledger discontinuity at entry {entries[i].id}"
            )

        # 13. Verify RBAC (clerk, manager, admin) & 403 Forbidden enforcement
        client.post("/logout")
        clerk_client = app.test_client()
        clerk_login = clerk_client.post(
            "/login", data={"username": "clerk1", "password": "Clerk@2026"}, follow_redirects=False
        )
        assert clerk_login.status_code == 302 and "/leaf-sales" in (clerk_login.location or ""), (
            f"clerk_login got {clerk_login.status_code} -> {clerk_login.location}"
        )
        assert clerk_client.get("/leaf-sales").status_code == 200
        for forbidden_path in ("/dashboard", "/factory", "/sacco-rules", "/advisories", "/ussd-tester", "/admin/settings/about", "/admin/settings/billing"):
            assert clerk_client.get(forbidden_path).status_code == 403, f"clerk should get 403 on {forbidden_path}"

        clerk_client.post("/logout")
        mgr_client = app.test_client()
        mgr_login = mgr_client.post(
            "/login", data={"username": "manager1", "password": "Manager@2026"}, follow_redirects=False
        )
        assert mgr_login.status_code == 302 and "/dashboard" in (mgr_login.location or "")
        for allowed_path in ("/dashboard", "/factory", "/sacco-rules", "/advisories", "/ussd-tester", "/admin/settings/billing"):
            assert mgr_client.get(allowed_path).status_code == 200, f"manager should get 200 on {allowed_path}"
        assert mgr_client.post("/admin/settings/billing", data={"action": "generate_invoice"}).status_code == 403
        for forbidden_path in ("/leaf-sales", "/admin/settings/about"):
            assert mgr_client.get(forbidden_path).status_code == 403, f"manager should get 403 on {forbidden_path}"

        mgr_client.post("/logout")
        admin_client = app.test_client()
        admin_client.post("/login", data={"username": "admin", "password": "Admin@2026"}, follow_redirects=True)
        assert admin_client.get("/admin/settings/about").status_code == 200
        assert admin_client.get("/admin/settings/billing").status_code == 200

        # 14. Verify SaaS Per-Farmer / Per-Buying-Center Metering & Billing
        usage = calculate_current_usage("2026-12")
        assert usage["active_farmers_count"] == 6 and usage["active_centers_count"] == 3
        assert usage["estimated_total_kes"] == Decimal("90.00")

        update_subscription_plan("PER_CENTER", Decimal("15.00"), Decimal("4000.00"))
        center_usage = calculate_current_usage("2026-12")
        assert center_usage["estimated_total_kes"] == Decimal("12000.00")

        inv = generate_monthly_saas_invoice("2026-12")
        assert inv.invoice_number == "INV-2026-12" and inv.total_amount_due_kes == Decimal("12000.00")
        assert inv.status == "UNPAID"
        try:
            generate_monthly_saas_invoice("2026-12")
            raise AssertionError("Duplicate SaaS invoice for same period should fail")
        except ValueError:
            pass

        paid_inv = mark_invoice_paid(inv.id, "MPESA-SAAS-DEC26")
        assert paid_inv.status == "PAID" and paid_inv.payment_reference == "MPESA-SAAS-DEC26"

        print("ALL 14 VERIFICATION SUITES PASSED SUCCESSFULLY!")
        print(f"  - Checked {len(all_sms)} dispatched SMS messages (max length = {max(s.char_count for s in all_sms)}/160 chars)")
        print(f"  - Verified exact Decimal waterfall on SettlementRun {run.run_code}")
        print(f"  - Verified bilingual EN/SW USSD toggles, STK Push credit, B2C payout, and B2C auto-reversal")


if __name__ == "__main__":
    run_all_checks()
