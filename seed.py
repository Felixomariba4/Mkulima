"""
Idempotent database seeder for Mkulima KTDA & Tea SACCO Admin System.
Creates:
- Default SACCO Admin & Factory Clerk accounts
- 3 Kenyan Tea Buying Centers
- Active SACCO Rule Configuration
- 6 Realistic Kenyan Tea Farmers (3 EN, 3 SW) with 4-digit PINs, wallets, shares, loans & fertilizer credits
- Sample Green Leaf Deliveries (including unsettled deliveries ready for settlement demo)
- Sample Factory Production Logs with CTC/Orthodox grade breakdown & out-turn ratios
- Kenyan Public Holidays (all messages strictly <= 160 chars in EN & SW)
- Official KTDA/SACCO Advisory Templates (weather safety, crop/plucking, fertilizer, service updates; all <= 160 chars)
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from flask import Flask

from config import Config
from models import (
    AdminUser,
    AdvisoryTemplate,
    BuyingCenter,
    FactoryProductionLog,
    Farmer,
    GreenLeafDelivery,
    InputCredit,
    KenyanHoliday,
    SaccoLoan,
    SaccoRuleConfig,
    SubscriptionInvoice,
    SubscriptionPlan,
    WalletLedger,
    db,
    now_eat,
    q_kg,
    q_money,
)


def _assert_sms_len(label: str, text: str) -> str:
    if len(text) > 160:
        raise ValueError(f"Seed SMS template '{label}' exceeds 160 chars ({len(text)}): {text}")
    return text


def seed_database() -> None:
    db.create_all()

    # 1. Admin Users (RBAC: admin, manager, clerk)
    staff_specs = [
        ("admin", "Grace Wanjiku (System Admin)", "admin@kangaitasacco.co.ke", "admin", "Admin@2026"),
        ("manager1", "Josephine Muthoni (Operations Manager)", "manager1@kangaitasacco.co.ke", "manager", "Manager@2026"),
        ("clerk", "Peter Kamau (Leaf Clerk)", "clerk@kangaitasacco.co.ke", "clerk", "Clerk@2026"),
        ("clerk1", "Samuel Mwangi (Buying Center Clerk)", "clerk1@kangaitasacco.co.ke", "clerk", "Clerk@2026"),
    ]
    staff_map = {}
    for uname, fname, email, role, pwd in staff_specs:
        staff = AdminUser.query.filter_by(username=uname).first()
        if not staff:
            staff = AdminUser(
                username=uname,
                full_name=fname,
                email=email,
                role=role,
            )
            staff.set_password(pwd)
            db.session.add(staff)
        else:
            staff.role = role
        staff_map[uname] = staff
    db.session.flush()
    admin = staff_map["admin"]
    clerk = staff_map["clerk"]

    # 2. Buying Centers
    centers_data = [
        ("KNG-BC01", "Kagumo BC", "Upper Kirinyaga", "Samuel Mwangi"),
        ("KNG-BC02", "Kianyaga BC", "East Kirinyaga", "Beatrice Njeri"),
        ("KNG-BC03", "Kerugoya BC", "Central Zone", "David Kariuki"),
    ]
    centers = {}
    for code, name, zone, clerk_name in centers_data:
        bc = BuyingCenter.query.filter_by(code=code).first()
        if not bc:
            bc = BuyingCenter(code=code, name=name, zone=zone, clerk_name=clerk_name)
            db.session.add(bc)
            db.session.flush()
        centers[code] = bc

    # 3. Active SACCO Rule Config
    if not SaccoRuleConfig.query.filter_by(is_active=True).first():
        rules = SaccoRuleConfig(
            effective_label="KTDA FY 2026/2027 Tariff",
            is_active=True,
            monthly_rate_per_kg=Decimal("25.00"),
            bonus_rate_per_kg=Decimal("42.50"),
            cess_transport_per_kg=Decimal("2.50"),
            mandatory_monthly_share_kes=Decimal("500.00"),
            min_withdrawal_kes=Decimal("100.00"),
            withdrawal_fee_kes=Decimal("15.00"),
            max_single_withdrawal_kes=Decimal("150000.00"),
            updated_by_id=admin.id,
        )
        db.session.add(rules)
        db.session.flush()

    # 4. Sample Farmers (3 EN, 3 SW)
    farmers_data = [
        {
            "grower_number": "KTDA-001042",
            "full_name": "Mary Wambui Njoroge",
            "phone_number": "+254712345601",
            "national_id": "23456781",
            "bc": "KNG-BC01",
            "lang": "SW",
            "pin": "1234",
            "wallet": Decimal("4850.00"),
            "shares": Decimal("18500.00"),
        },
        {
            "grower_number": "KTDA-001088",
            "full_name": "John Kipchoge Tanui",
            "phone_number": "+254712345602",
            "national_id": "24891234",
            "bc": "KNG-BC01",
            "lang": "EN",
            "pin": "2345",
            "wallet": Decimal("7200.50"),
            "shares": Decimal("24000.00"),
        },
        {
            "grower_number": "KTDA-002115",
            "full_name": "Esther Nyambura Mugo",
            "phone_number": "+254712345603",
            "national_id": "26718902",
            "bc": "KNG-BC02",
            "lang": "SW",
            "pin": "3456",
            "wallet": Decimal("3120.00"),
            "shares": Decimal("12000.00"),
        },
        {
            "grower_number": "KTDA-002190",
            "full_name": "Daniel Mutua Kilonzo",
            "phone_number": "+254712345604",
            "national_id": "21908765",
            "bc": "KNG-BC02",
            "lang": "EN",
            "pin": "4567",
            "wallet": Decimal("1590.00"),
            "shares": Decimal("9500.00"),
        },
        {
            "grower_number": "KTDA-003054",
            "full_name": "Faith Chebet Korir",
            "phone_number": "+254712345605",
            "national_id": "28903412",
            "bc": "KNG-BC03",
            "lang": "SW",
            "pin": "5678",
            "wallet": Decimal("6400.00"),
            "shares": Decimal("21000.00"),
        },
        {
            "grower_number": "KTDA-003112",
            "full_name": "Samuel Ochieng Otieno",
            "phone_number": "+254712345606",
            "national_id": "25671209",
            "bc": "KNG-BC03",
            "lang": "EN",
            "pin": "6789",
            "wallet": Decimal("950.00"),
            "shares": Decimal("15000.00"),
        },
    ]

    farmers = {}
    now = now_eat()
    for row in farmers_data:
        f = Farmer.query.filter_by(grower_number=row["grower_number"]).first()
        if not f:
            f = Farmer(
                grower_number=row["grower_number"],
                full_name=row["full_name"],
                phone_number=row["phone_number"],
                national_id=row["national_id"],
                buying_center_id=centers[row["bc"]].id,
                preferred_lang=row["lang"],
                withdrawable_balance_kes=row["wallet"],
                sacco_shares_kes=row["shares"],
            )
            f.set_pin(row["pin"])
            db.session.add(f)
            db.session.flush()

            # Opening balance ledger entry for complete auditability
            if row["wallet"] > Decimal("0.00"):
                db.session.add(
                    WalletLedger(
                        farmer_id=f.id,
                        entry_type="SETTLEMENT_CREDIT",
                        direction="CREDIT",
                        amount_kes=row["wallet"],
                        balance_before=Decimal("0.00"),
                        balance_after=row["wallet"],
                        reference_code=f"OPEN-{f.grower_number}",
                        mpesa_receipt=None,
                        description="Opening cleared SACCO wallet balance",
                        timestamp=now - timedelta(days=10),
                    )
                )
        farmers[row["grower_number"]] = f

    # 5. Active Fertilizer / Input Credits & SACCO Loans
    credits_data = [
        ("FERT-2026-001", "KTDA-001042", "NPK 26:5:5 Fertilizer (3x50kg)", Decimal("9600.00"), Decimal("4800.00"), Decimal("1200.00")),
        ("FERT-2026-002", "KTDA-001088", "NPK 26:5:5 Fertilizer (4x50kg)", Decimal("12800.00"), Decimal("6400.00"), Decimal("1600.00")),
        ("FERT-2026-003", "KTDA-002115", "NPK 26:5:5 Fertilizer (2x50kg)", Decimal("6400.00"), Decimal("2400.00"), Decimal("800.00")),
        ("FERT-2026-004", "KTDA-003054", "Pruning Knives & Baskets Kit", Decimal("3500.00"), Decimal("1750.00"), Decimal("700.00")),
    ]
    for ref, gno, desc, principal, bal, inst in credits_data:
        if not InputCredit.query.filter_by(reference_code=ref).first():
            db.session.add(
                InputCredit(
                    reference_code=ref,
                    farmer_id=farmers[gno].id,
                    item_description=desc,
                    principal_kes=principal,
                    balance_kes=bal,
                    monthly_installment_kes=inst,
                    status="ACTIVE",
                    issued_at=now - timedelta(days=45),
                )
            )

    loans_data = [
        ("LN-2026-001", "KTDA-001042", "School Fees Loan", Decimal("25000.00"), Decimal("12.00"), Decimal("12500.00"), Decimal("2500.00")),
        ("LN-2026-002", "KTDA-001088", "Tea Bush Replanting Loan", Decimal("40000.00"), Decimal("12.00"), Decimal("28000.00"), Decimal("3000.00")),
        ("LN-2026-003", "KTDA-002190", "Emergency Medical Loan", Decimal("10000.00"), Decimal("10.00"), Decimal("4000.00"), Decimal("1000.00")),
    ]
    for lno, gno, ltype, principal, rate, bal, inst in loans_data:
        if not SaccoLoan.query.filter_by(loan_number=lno).first():
            db.session.add(
                SaccoLoan(
                    loan_number=lno,
                    farmer_id=farmers[gno].id,
                    loan_type=ltype,
                    principal_kes=principal,
                    interest_rate_pct=rate,
                    balance_kes=bal,
                    monthly_installment_kes=inst,
                    status="ACTIVE",
                    issued_at=now - timedelta(days=60),
                )
            )

    # 6. Sample Green Leaf Deliveries (last 5 days, unsettled so admin can test settlements immediately)
    if GreenLeafDelivery.query.count() == 0:
        sample_deliveries = [
            ("GL2612020001", "KTDA-001042", "KNG-BC01", 4, Decimal("68.50"), Decimal("1.50"), Decimal("0.50"), "Good 2 leaves & bud"),
            ("GL2612020002", "KTDA-001088", "KNG-BC01", 4, Decimal("94.00"), Decimal("2.00"), Decimal("1.00"), "Good 2 leaves & bud"),
            ("GL2612030001", "KTDA-002115", "KNG-BC02", 3, Decimal("54.00"), Decimal("1.50"), Decimal("0.00"), "Fine plucking"),
            ("GL2612030002", "KTDA-002190", "KNG-BC02", 3, Decimal("41.50"), Decimal("1.00"), Decimal("1.50"), "Minor coarse leaf deduct"),
            ("GL2612040001", "KTDA-003054", "KNG-BC03", 2, Decimal("82.00"), Decimal("2.00"), Decimal("0.00"), "Good 2 leaves & bud"),
            ("GL2612040002", "KTDA-003112", "KNG-BC03", 2, Decimal("48.00"), Decimal("1.00"), Decimal("0.50"), "Standard leaf"),
            ("GL2612050001", "KTDA-001042", "KNG-BC01", 1, Decimal("76.00"), Decimal("1.50"), Decimal("0.00"), "Fine plucking"),
            ("GL2612050002", "KTDA-001088", "KNG-BC01", 1, Decimal("112.50"), Decimal("2.00"), Decimal("0.50"), "Good 2 leaves & bud"),
            ("GL2612050003", "KTDA-002115", "KNG-BC02", 1, Decimal("61.00"), Decimal("1.50"), Decimal("0.50"), "Standard leaf"),
            ("GL2612060001", "KTDA-003054", "KNG-BC03", 0, Decimal("79.50"), Decimal("1.50"), Decimal("0.00"), "Fine plucking"),
        ]
        for rno, gno, bc_code, days_ago, gross, tare, reject, note in sample_deliveries:
            net = q_kg(gross - tare - reject)
            db.session.add(
                GreenLeafDelivery(
                    receipt_no=rno,
                    farmer_id=farmers[gno].id,
                    buying_center_id=centers[bc_code].id,
                    recorded_by_id=clerk.id,
                    delivery_time=now - timedelta(days=days_ago, hours=2),
                    gross_kg=gross,
                    tare_kg=tare,
                    reject_kg=reject,
                    net_kg=net,
                    leaf_grade_note=note,
                    sms_sent=True,
                )
            )

    # 7. Sample Factory Production Logs
    if FactoryProductionLog.query.count() == 0:
        today = now.date()
        prod_samples = [
            (
                "FP-20261204-A",
                today - timedelta(days=2),
                Decimal("127.00"),
                Decimal("126.50"),
                Decimal("6.40"),
                Decimal("10.20"),
                Decimal("5.50"),
                Decimal("3.10"),
                Decimal("1.80"),
                Decimal("1.90"),
                "Optimal withering; high PF1 share",
            ),
            (
                "FP-20261205-A",
                today - timedelta(days=1),
                Decimal("242.50"),
                Decimal("243.50"),
                Decimal("12.10"),
                Decimal("19.80"),
                Decimal("10.40"),
                Decimal("6.20"),
                Decimal("3.40"),
                Decimal("3.60"),
                "Slight moisture loss in transit (-1.00kg)",
            ),
        ]
        for bcode, pdate, fac_gl, bc_gl, bp1, pf1, pd, d1, ortho, sec, notes in prod_samples:
            made = q_kg(bp1 + pf1 + pd + d1 + ortho + sec)
            ratio = (made / fac_gl * Decimal("100")).quantize(Decimal("0.01"))
            variance = q_kg(fac_gl - bc_gl)
            db.session.add(
                FactoryProductionLog(
                    batch_code=bcode,
                    production_date=pdate,
                    factory_green_leaf_kg=fac_gl,
                    buying_center_reported_kg=bc_gl,
                    variance_kg=variance,
                    grade_bp1_kg=bp1,
                    grade_pf1_kg=pf1,
                    grade_pd_kg=pd,
                    grade_d1_kg=d1,
                    grade_orthodox_kg=ortho,
                    grade_secondary_kg=sec,
                    made_tea_total_kg=made,
                    out_turn_ratio_pct=ratio,
                    notes=notes,
                    recorded_by_id=admin.id,
                )
            )

    # 8. Kenyan Public Holidays (strictly <= 160 chars)
    holidays_data = [
        (
            "New Year's Day",
            1,
            1,
            "KTDA SACCO: Happy New Year! Buying centers open 8AM-1PM today. Maintain 2 leaves & a bud for top quality. Dial *384*4582# for services.",
            "KTDA SACCO: Heri ya Mwaka Mpya! Vituo vitafunguliwa 8AM-1PM leo. Chuma majani 2 na chipukizi kwa ubora. Piga *384*4582# kwa huduma.",
        ),
        (
            "Labour Day",
            5,
            1,
            "KTDA SACCO: Happy Labour Day! We honor our tea growers. Leaf collection runs as scheduled today. Dial *384*4582# for self-service.",
            "KTDA SACCO: Heri ya Siku ya Wafanyakazi! Tunawathamini wakulima wetu. Ukusanyaji majani unaendelea kawaida leo. Piga *384*4582#.",
        ),
        (
            "Madaraka Day",
            6,
            1,
            "KTDA SACCO: Happy Madaraka Day! Buying centers open normal hours. SACCO offices closed today; use *384*4582# for 24/7 M-Pesa access.",
            "KTDA SACCO: Heri ya Siku ya Madaraka! Vituo viko wazi kawaida. Ofisi za SACCO zimefungwa leo; tumia *384*4582# kwa huduma za M-Pesa.",
        ),
        (
            "Mazingira Day",
            10,
            10,
            "KTDA SACCO: Happy Mazingira Day! Plant shade trees & protect catchment streams around tea farms. Normal leaf buying today. *384*4582#",
            "KTDA SACCO: Heri ya Siku ya Mazingira! Panda miti ya kivuli na linda vyanzo vya maji shambani. Ununuzi wa majani unaendelea. *384*4582#",
        ),
        (
            "Mashujaa Day",
            10,
            20,
            "KTDA SACCO: Happy Mashujaa Day! SACCO offices are closed today, buying centers open 8AM-2PM. Access funds anytime via *384*4582#.",
            "KTDA SACCO: Heri ya Siku ya Mashujaa! Ofisi za SACCO zimefungwa leo, vituo wazi 8AM-2PM. Pata fedha wakati wowote kupitia *384*4582#.",
        ),
        (
            "Jamhuri Day",
            12,
            12,
            "KTDA SACCO: Happy Jamhuri Day! Buying centers open 8AM-1PM; SACCO offices resume next working day. Use *384*4582# for instant services.",
            "KTDA SACCO: Heri ya Siku ya Jamhuri! Vituo wazi 8AM-1PM; ofisi za SACCO zitarudi siku ya kazi inayofuata. Tumia *384*4582# kwa huduma.",
        ),
        (
            "Christmas Day",
            12,
            25,
            "KTDA SACCO: Merry Christmas! No leaf collection on 25 Dec. Buying resumes 26 Dec 8AM. Withdraw or check balances anytime via *384*4582#.",
            "KTDA SACCO: Krismasi Njema! Hakuna ukusanyaji majani 25 Des. Ununuzi unarejea 26 Des 8AM. Toa au angalia salio wakati wowote *384*4582#.",
        ),
        (
            "Utamaduni Day",
            12,
            26,
            "KTDA SACCO: Happy Utamaduni Day! Buying centers are open 8AM-2PM today. Keep leaf dry and airy in baskets. Self-service: *384*4582#.",
            "KTDA SACCO: Heri ya Siku ya Utamaduni! Vituo viko wazi 8AM-2PM leo. Weka majani makavu kwenye vikapu. Huduma binafsi: *384*4582#.",
        ),
    ]
    for name, month, day, en, sw in holidays_data:
        _assert_sms_len(f"holiday:{name}:EN", en)
        _assert_sms_len(f"holiday:{name}:SW", sw)
        if not KenyanHoliday.query.filter_by(name=name).first():
            db.session.add(
                KenyanHoliday(
                    name=name,
                    month=month,
                    day=day,
                    message_en=en,
                    message_sw=sw,
                    is_active=True,
                )
            )

    # 9. Official KTDA / SACCO Advisory Templates (strictly <= 160 chars)
    templates_data = [
        (
            "WEATHER_HEAVY_RAIN",
            "WEATHER",
            "Weather Safety: Heavy Rain, Lightning & Landslides",
            "KTDA SAFETY: Heavy rains & lightning expected. Avoid plucking in storms, stay off steep slopes & flooded paths. Keep harvested leaf dry.",
            "USALAMA KTDA: Mvua kubwa na radi zinatarajiwa. Epuka kuchuma majani wakati wa dhoruba, kaa mbali na miteremko mikali. Linda majani.",
        ),
        (
            "WEATHER_FROST",
            "WEATHER",
            "Weather Safety: Early Morning Frost Alert",
            "KTDA ADVISORY: Frost risk tonight. Delay morning plucking until sun warms tea bushes to prevent scorched leaf & quality rejects.",
            "TAHADHARI KTDA: Baridi kali na theluji usiku. Chelewesha kuchuma asubuhi hadi jua lipashe chai joto kuzuia uharibifu wa majani.",
        ),
        (
            "WEATHER_DRY_SPELL",
            "WEATHER",
            "Weather Advisory: Dry Spell & Mulching",
            "KTDA ADVISORY: Dry spell ahead. Mulch young tea, avoid deep weeding & pluck lightly to preserve bush moisture. Contact field officer.",
            "USHAURI KTDA: Kiangazi kinatarajiwa. Weka matandazo kwa chai changa, epuka palizi nzito na chuma kwa uangalifu kuhifadhi unyevu.",
        ),
        (
            "CROP_PLUCKING_QUALITY",
            "CROP_ADVISORY",
            "Crop Quality: Two Leaves & A Bud Standard",
            "KTDA QUALITY: Pluck strictly 2 leaves & a bud on a 7-10 day round. Use woven baskets, never polythene bags, to avoid weight rejects.",
            "UBORA KTDA: Chuma majani 2 na chipukizi kila siku 7-10. Tumia vikapu vya hewa, si mifuko ya plastiki, kuepuka kukatwa uzito kituoni.",
        ),
        (
            "CROP_FERTILIZER_APPLY",
            "CROP_ADVISORY",
            "Crop Advisory: NPK Fertilizer Application",
            "KTDA ADVISORY: Apply NPK 26:5:5 when soil is moist around the drip line. Avoid applying during heavy downpours to stop nutrient runoff.",
            "USHAURI KTDA: Weka mbolea NPK 26:5:5 udongo ukiwa na unyevu chini ya matawi. Usiweke wakati wa mvua kubwa kuzuia kusombwa kwa virutubisho.",
        ),
        (
            "SACCO_SERVICE_UPDATE",
            "SERVICE_UPDATE",
            "SACCO Service Update: Instant USSD M-Pesa Access",
            "KTDA SACCO: No bank queues needed. Dial *384*4582# anytime to check balances, view statements, deposit or withdraw straight to M-Pesa.",
            "KTDA SACCO: Hakuna foleni benki. Piga *384*4582# wakati wowote kuangalia salio, taarifa, kuweka au kutoa pesa moja kwa moja M-Pesa.",
        ),
        (
            "HOLIDAY_COLLECTION_NOTICE",
            "HOLIDAY",
            "Public Holiday Collection Hours Notice",
            "KTDA NOTICE: Buying centers operate 8AM-1PM on the upcoming public holiday. Deliver leaf early. SACCO USSD *384*4582# remains 24/7.",
            "TAARIFA KTDA: Vituo vitafanya kazi 8AM-1PM siku ya sikukuu. Leta majani mapema. Huduma ya SACCO *384*4582# inafanya kazi saa 24.",
        ),
    ]
    for code, cat, title, en, sw in templates_data:
        _assert_sms_len(f"template:{code}:EN", en)
        _assert_sms_len(f"template:{code}:SW", sw)
        if not AdvisoryTemplate.query.filter_by(code=code).first():
            db.session.add(
                AdvisoryTemplate(
                    code=code,
                    category=cat,
                    title=title,
                    body_en=en,
                    body_sw=sw,
                    is_active=True,
                )
            )

    # 10. Default SaaS Subscription Plan & Sample Invoice
    if not SubscriptionPlan.query.filter_by(is_active=True).first():
        db.session.add(
            SubscriptionPlan(
                plan_name="SaaS Per-Active-Farmer",
                billing_mode="PER_FARMER",
                rate_per_farmer_kes=Decimal("15.00"),
                rate_per_center_kes=Decimal("4000.00"),
                billing_cycle="MONTHLY",
                is_active=True,
            )
        )
    if not SubscriptionInvoice.query.filter_by(billing_period="2026-11").first():
        db.session.add(
            SubscriptionInvoice(
                invoice_number="INV-2026-11",
                billing_period="2026-11",
                billing_mode="PER_FARMER",
                active_farmers_count=6,
                active_centers_count=3,
                unit_rate_kes=Decimal("15.00"),
                total_amount_due_kes=Decimal("90.00"),
                status="PAID",
                payment_reference="MPESA-SAAS-261130",
                paid_at=now_eat(),
            )
        )

    db.session.commit()


if __name__ == "__main__":
    app = Flask(__name__)
    app.config.from_object(Config)
    db.init_app(app)
    with app.app_context():
        seed_database()
        print("Mkulima KTDA & Tea SACCO database seeded successfully.")
        print("Admin Login -> username: admin | password: Admin@2026")
        print("Clerk Login -> username: clerk | password: Clerk@2026")
        print("Sample Farmers:")
        for farmer in Farmer.query.order_by(Farmer.id).all():
            print(
                f"  {farmer.grower_number} | {farmer.full_name} | {farmer.phone_number} | "
                f"Lang={farmer.preferred_lang} | Wallet=KES {farmer.withdrawable_balance_kes}"
            )
