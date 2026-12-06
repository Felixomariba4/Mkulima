"""
Bilingual (English 'EN' & Kenyan Kiswahili 'SW') Farmer USSD Self-Service Engine (*384*XXXX#).

Zero Farmer Website Policy:
Farmers NEVER log into a web portal. All self-service inquiries, balances, statements,
M-Pesa STK Push deposits, and M-Pesa B2C withdrawals occur through this USSD gateway.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from models import (
    Farmer,
    GreenLeafDelivery,
    WalletLedger,
    db,
    normalize_kenyan_phone,
    q_kg,
    q_money,
)
from services.mpesa_service import initiate_b2c_withdrawal, initiate_stk_push
from services.settlement_service import get_active_sacco_rules
from services.sms_advisory_service import build_on_demand_statement_sms, send_sms


def _fmt_kes(val) -> str:
    return f"KES {q_money(val):,.2f}"


def _toggle_lang(farmer: Farmer) -> str:
    farmer.preferred_lang = "EN" if (farmer.preferred_lang or "SW").upper() == "SW" else "SW"
    db.session.commit()
    return farmer.preferred_lang


def _pin_prompt(farmer: Farmer) -> str:
    first_name = farmer.full_name.split()[0]
    if farmer.preferred_lang == "EN":
        return (
            f"CON KTDA Tea SACCO\n"
            f"Welcome {first_name} ({farmer.grower_number})\n"
            f"Enter 4-digit PIN:\n"
            f"98. Badili kwa Kiswahili"
        )
    return (
        f"CON KTDA Tea SACCO\n"
        f"Karibu {first_name} ({farmer.grower_number})\n"
        f"Weka PIN ya tarakimu 4:\n"
        f"98. Switch to English"
    )


def _main_menu(farmer: Farmer, notice: str = "") -> str:
    prefix = f"{notice}\n" if notice else ""
    if farmer.preferred_lang == "EN":
        return (
            f"CON {prefix}KTDA SACCO Menu:\n"
            f"1. Balance & Month Kilos\n"
            f"2. Withdraw to M-Pesa\n"
            f"3. Deposit via M-Pesa\n"
            f"4. Mini Statement\n"
            f"5. Shares, Loans & Inputs\n"
            f"6. Recent Leaf Slips\n"
            f"7. Change PIN\n"
            f"0. Badili kwa Kiswahili"
        )
    return (
        f"CON {prefix}Menyu ya KTDA SACCO:\n"
        f"1. Salio na Kilo za Mwezi\n"
        f"2. Toa Pesa M-Pesa\n"
        f"3. Weka Pesa (M-Pesa)\n"
        f"4. Taarifa Fupi\n"
        f"5. Hisa, Mikopo na Mbolea\n"
        f"6. Risiti za Majani\n"
        f"7. Badilisha PIN\n"
        f"0. Switch to English"
    )


def handle_ussd_request(phone_number: str, text: str, session_id: str = "", service_code: str = "") -> str:
    """
    Process Africa's Talking USSD POST callback and return 'CON ...' or 'END ...'.
    Statelessly handles leading '98' (PIN-screen language toggle) and '0' (menu language toggle)
    without re-toggling on subsequent turns of the same USSD session.
    """
    norm_phone = normalize_kenyan_phone(phone_number)
    farmer = Farmer.query.filter_by(phone_number=norm_phone, is_active=True).first()
    if not farmer:
        return (
            "END Number not registered with KTDA Tea SACCO.\n"
            "Nambari haijasajiliwa na KTDA Tea SACCO. Tembelea kituo chako."
        )

    raw_text = (text or "").strip()
    if raw_text == "":
        return _pin_prompt(farmer)

    tokens = [t.strip() for t in raw_text.split("*")]

    # Handle PIN-screen language toggle ('98')
    if all(t == "98" for t in tokens):
        _toggle_lang(farmer)
        return _pin_prompt(farmer)

    # Strip already-processed leading '98' toggles from earlier turns
    idx = 0
    while idx < len(tokens) and tokens[idx] == "98":
        idx += 1
    post_lang_tokens = tokens[idx:]
    if not post_lang_tokens:
        return _pin_prompt(farmer)

    # Authenticate 4-digit PIN
    pin_input = post_lang_tokens[0]
    if not farmer.verify_pin(pin_input):
        if farmer.preferred_lang == "EN":
            return "END Invalid PIN. Please dial again and enter your 4-digit SACCO PIN."
        return "END PIN si sahihi. Tafadhali piga tena na uweke PIN yako ya tarakimu 4."

    menu_tokens = post_lang_tokens[1:]
    if not menu_tokens:
        return _main_menu(farmer)

    # Handle Main Menu language toggle ('0') cleanly
    if all(t == "0" for t in menu_tokens):
        new_lang = _toggle_lang(farmer)
        notice = "Language set to English." if new_lang == "EN" else "Lugha imebadilishwa: Kiswahili."
        return _main_menu(farmer, notice=notice)

    m_idx = 0
    while m_idx < len(menu_tokens) and menu_tokens[m_idx] == "0":
        m_idx += 1
    path = menu_tokens[m_idx:]
    if not path:
        return _main_menu(farmer)

    choice = path[0]
    lang = farmer.preferred_lang
    rules = get_active_sacco_rules()

    # ==========================================================================
    # Option 1: Check Cleared Balance & Current Month Kilos
    # ==========================================================================
    if choice == "1":
        month_kg = farmer.current_month_net_kg()
        bal = q_money(farmer.withdrawable_balance_kes)
        shares = q_money(farmer.sacco_shares_kes)
        if len(path) == 1:
            if lang == "EN":
                return (
                    f"CON Account: {farmer.grower_number}\n"
                    f"Withdrawable: {_fmt_kes(bal)}\n"
                    f"Month Leaf: {month_kg:.2f} kg\n"
                    f"SACCO Shares: {_fmt_kes(shares)}\n"
                    f"1. Send Full SMS Statement"
                )
            return (
                f"CON Akaunti: {farmer.grower_number}\n"
                f"Salio la Kutoa: {_fmt_kes(bal)}\n"
                f"Majani Mwezi: {month_kg:.2f} kg\n"
                f"Hisa SACCO: {_fmt_kes(shares)}\n"
                f"1. Tuma Taarifa kwa SMS"
            )
        if path[1] == "1":
            sms_body = build_on_demand_statement_sms(farmer)
            send_sms(
                phone_number=farmer.phone_number,
                message=sms_body,
                category="STATEMENT",
                lang=lang,
                farmer=farmer,
            )
            if lang == "EN":
                return "END Official SACCO balance statement sent to your phone via SMS."
            return "END Taarifa rasmi ya salio la SACCO imetumwa kwa simu yako kupitia SMS."
        return "END Thank you for using KTDA Tea SACCO." if lang == "EN" else "END Asante kwa kutumia KTDA Tea SACCO."

    # ==========================================================================
    # Option 2: Withdraw Any Amount to M-Pesa (B2C)
    # ==========================================================================
    if choice == "2":
        bal = q_money(farmer.withdrawable_balance_kes)
        fee = q_money(rules.withdrawal_fee_kes)
        min_w = q_money(rules.min_withdrawal_kes)
        if len(path) == 1:
            if lang == "EN":
                return (
                    f"CON Withdraw to M-Pesa\n"
                    f"Available: {_fmt_kes(bal)}\n"
                    f"Min: KES {min_w:,.0f} | Fee: KES {fee:,.0f}\n"
                    f"Enter amount in KES:"
                )
            return (
                f"CON Toa Pesa kwenda M-Pesa\n"
                f"Salio: {_fmt_kes(bal)}\n"
                f"Kiwango: KES {min_w:,.0f} | Ada: KES {fee:,.0f}\n"
                f"Weka kiasi (KES):"
            )

        try:
            amount = q_money(Decimal(path[1]))
        except (InvalidOperation, ValueError):
            return "END Invalid amount entered." if lang == "EN" else "END Kiasi ulichoweka si sahihi."

        if amount < min_w:
            if lang == "EN":
                return f"END Minimum withdrawal is KES {min_w:,.2f}."
            return f"END Kiwango cha chini cha kutoa ni KES {min_w:,.2f}."

        total_needed = q_money(amount + fee)
        if total_needed > bal:
            if lang == "EN":
                return (
                    f"END Insufficient balance. Need {_fmt_kes(total_needed)} "
                    f"(incl. KES {fee:,.2f} fee). Available: {_fmt_kes(bal)}."
                )
            return (
                f"END Salio halitoshi. Unahitaji {_fmt_kes(total_needed)} "
                f"(na ada KES {fee:,.2f}). Salio: {_fmt_kes(bal)}."
            )

        if len(path) == 2:
            if lang == "EN":
                return (
                    f"CON Confirm M-Pesa Withdrawal:\n"
                    f"Amount: {_fmt_kes(amount)}\n"
                    f"Fee: {_fmt_kes(fee)}\n"
                    f"To: {farmer.phone_number}\n"
                    f"1. Confirm\n"
                    f"2. Cancel"
                )
            return (
                f"CON Thibitisha Kutoa M-Pesa:\n"
                f"Kiasi: {_fmt_kes(amount)}\n"
                f"Ada: {_fmt_kes(fee)}\n"
                f"Kwenda: {farmer.phone_number}\n"
                f"1. Thibitisha\n"
                f"2. Ghairi"
            )

        if path[2] == "1":
            try:
                tx = initiate_b2c_withdrawal(farmer, amount)
            except ValueError as exc:
                return f"END {exc}"
            if lang == "EN":
                return (
                    f"END Withdrawal of {_fmt_kes(amount)} initiated (Ref: {tx.internal_ref}). "
                    f"You will receive M-Pesa SMS shortly."
                )
            return (
                f"END Utoaji wa {_fmt_kes(amount)} umeanzishwa (Kumb: {tx.internal_ref}). "
                f"Utapokea ujumbe wa M-Pesa hivi punde."
            )
        return "END Withdrawal cancelled." if lang == "EN" else "END Utoaji umeghairiwa."

    # ==========================================================================
    # Option 3: Deposit Any Amount via M-Pesa STK Push
    # ==========================================================================
    if choice == "3":
        if len(path) == 1:
            if lang == "EN":
                return (
                    f"CON Deposit to SACCO Wallet\n"
                    f"Account: {farmer.grower_number}\n"
                    f"Enter deposit amount in KES (Min 10):"
                )
            return (
                f"CON Weka Pesa Akaunti ya SACCO\n"
                f"Akaunti: {farmer.grower_number}\n"
                f"Weka kiasi cha KES (Chini 10):"
            )

        try:
            amount = q_money(Decimal(path[1]))
        except (InvalidOperation, ValueError):
            return "END Invalid amount entered." if lang == "EN" else "END Kiasi ulichoweka si sahihi."

        if amount < Decimal("10.00"):
            return "END Minimum deposit is KES 10.00." if lang == "EN" else "END Kiwango cha chini cha kuweka ni KES 10.00."

        if len(path) == 2:
            if lang == "EN":
                return (
                    f"CON Confirm M-Pesa Deposit:\n"
                    f"Amount: {_fmt_kes(amount)}\n"
                    f"Phone: {farmer.phone_number}\n"
                    f"1. Send M-Pesa Prompt\n"
                    f"2. Cancel"
                )
            return (
                f"CON Thibitisha Kuweka Pesa:\n"
                f"Kiasi: {_fmt_kes(amount)}\n"
                f"Simu: {farmer.phone_number}\n"
                f"1. Tuma Ombi la M-Pesa\n"
                f"2. Ghairi"
            )

        if path[2] == "1":
            try:
                tx = initiate_stk_push(farmer, amount)
            except ValueError as exc:
                return f"END {exc}"
            if lang == "EN":
                return (
                    f"END M-Pesa prompt for {_fmt_kes(amount)} sent (Ref: {tx.internal_ref}). "
                    f"Enter your M-Pesa PIN to complete deposit."
                )
            return (
                f"END Ombi la M-Pesa la {_fmt_kes(amount)} limetumwa (Kumb: {tx.internal_ref}). "
                f"Weka PIN yako ya M-Pesa kukamilisha."
            )
        return "END Deposit cancelled." if lang == "EN" else "END Kuweka pesa kumeghairiwa."

    # ==========================================================================
    # Option 4: Mini Statement (Last 5 Wallet Ledger Transactions)
    # ==========================================================================
    if choice == "4":
        entries = (
            farmer.ledger_entries.order_by(WalletLedger.timestamp.desc()).limit(5).all()
        )
        if not entries:
            return (
                "END No wallet transactions recorded yet."
                if lang == "EN"
                else "END Hakuna miamala ya akaunti bado."
            )
        lines = []
        for e in entries:
            sign = "+" if e.direction == "CREDIT" else "-"
            dt = e.timestamp.strftime("%d/%m")
            lines.append(f"{dt} {sign}{q_money(e.amount_kes):,.0f} {e.reference_code[:10]}")
        body = "\n".join(lines)
        header = "Mini Statement (KES):" if lang == "EN" else "Taarifa Fupi (KES):"
        return f"END {header}\n{body}\nBal: {_fmt_kes(farmer.withdrawable_balance_kes)}"

    # ==========================================================================
    # Option 5: Shares, Active Loans & Fertilizer Credits
    # ==========================================================================
    if choice == "5":
        shares = q_money(farmer.sacco_shares_kes)
        inp_bal = farmer.active_input_balance()
        loan_bal = farmer.active_loan_balance()
        if lang == "EN":
            return (
                f"END SACCO Portfolio ({farmer.grower_number}):\n"
                f"Shares: {_fmt_kes(shares)}\n"
                f"Fertilizer/Inputs Bal: {_fmt_kes(inp_bal)}\n"
                f"Active Loans Bal: {_fmt_kes(loan_bal)}"
            )
        return (
            f"END Taarifa za SACCO ({farmer.grower_number}):\n"
            f"Hisa: {_fmt_kes(shares)}\n"
            f"Deni la Mbolea: {_fmt_kes(inp_bal)}\n"
            f"Deni la Mikopo: {_fmt_kes(loan_bal)}"
        )

    # ==========================================================================
    # Option 6: Recent Green Leaf Deliveries (Last 4 Slips)
    # ==========================================================================
    if choice == "6":
        slips = (
            farmer.deliveries.order_by(GreenLeafDelivery.delivery_time.desc()).limit(4).all()
        )
        if not slips:
            return (
                "END No green leaf deliveries recorded yet."
                if lang == "EN"
                else "END Hakuna rekodi za majani ya chai bado."
            )
        lines = [
            f"{s.delivery_time.strftime('%d/%m')} {s.receipt_no[-6:]}: {q_kg(s.net_kg):.1f}kg"
            for s in slips
        ]
        header = "Recent Leaf Slips (Net):" if lang == "EN" else "Risiti za Majani (Halisi):"
        return f"END {header}\n" + "\n".join(lines)

    # ==========================================================================
    # Option 7: Change 4-Digit USSD PIN
    # ==========================================================================
    if choice == "7":
        if len(path) == 1:
            return (
                "CON Enter new 4-digit PIN:"
                if lang == "EN"
                else "CON Weka PIN mpya ya tarakimu 4:"
            )
        new_pin = path[1]
        if not (new_pin.isdigit() and len(new_pin) == 4):
            return (
                "END PIN must be exactly 4 digits."
                if lang == "EN"
                else "END PIN lazima iwe tarakimu 4 kamili."
            )
        if len(path) == 2:
            return (
                "CON Re-enter new 4-digit PIN to confirm:"
                if lang == "EN"
                else "CON Rudia PIN mpya kuthibitisha:"
            )
        if path[2] != new_pin:
            return (
                "END PINs do not match. Try again."
                if lang == "EN"
                else "END PIN hazifanani. Jaribu tena."
            )
        farmer.set_pin(new_pin)
        db.session.commit()
        return (
            "END Your KTDA SACCO USSD PIN has been updated successfully."
            if lang == "EN"
            else "END PIN yako ya KTDA SACCO imebadilishwa kikamilifu."
        )

    return "END Invalid menu choice." if lang == "EN" else "END Chaguo si sahihi."
