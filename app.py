"""
Mkulima — Unified KTDA & Tea SACCO Admin Web Application + Farmer USSD/SMS Gateway.

Architectural Boundaries:
- Single Admin Web App protected by Flask-Login (ZERO farmer web login or portal).
- Farmers interact exclusively via USSD (*384*XXXX#) and single-page SMS (<= 160 chars).
- Daily green leaf weighing SMS strictly mirrors hardcopy slips (no balances/KES).
"""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

from flask import (
    Flask,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import LoginManager, current_user, login_required, login_user, logout_user
from sqlalchemy import func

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
    MpesaTransaction,
    SaccoLoan,
    SaccoRuleConfig,
    ScheduledAdvisory,
    SettlementRun,
    SmsLog,
    SubscriptionInvoice,
    SubscriptionPlan,
    WalletLedger,
    db,
    normalize_kenyan_phone,
    now_eat,
    q_kg,
    q_money,
)
from seed import seed_database
from services.mpesa_service import (
    build_mock_b2c_result_payload,
    build_mock_stk_callback_payload,
    process_b2c_result,
    process_stk_callback,
)
from services.scheduler_service import (
    dispatch_due_kenyan_holidays,
    dispatch_due_scheduled_advisories,
    get_scheduler_jobs,
    init_scheduler,
)
from services.settlement_service import (
    execute_settlement,
    get_active_sacco_rules,
    preview_settlement,
)
from services.sms_advisory_service import (
    broadcast_bilingual_advisory,
    enforce_sms_limit,
    send_weighing_receipt,
)
from services.subscription_service import (
    calculate_current_usage,
    generate_monthly_saas_invoice,
    mark_invoice_paid,
    update_subscription_plan,
)
from services.ussd_service import handle_ussd_request


def create_app(config_class=Config, start_scheduler: bool = True) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_class)

    db.init_app(app)

    login_manager = LoginManager()
    login_manager.login_view = "login"
    login_manager.login_message = "Please sign in with your SACCO/Factory Admin credentials."
    login_manager.login_message_category = "warning"
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id: str):
        return db.session.get(AdminUser, int(user_id))

    @app.context_processor
    def inject_globals():
        return {
            "factory_name": app.config.get("FACTORY_NAME", "KTDA Kangaita Factory"),
            "sacco_name": app.config.get("SACCO_NAME", "Kangaita Tea SACCO"),
            "ussd_code": app.config.get("USSD_SERVICE_CODE", "*384*4582#"),
            "at_mode": app.config.get("AT_MODE", "mock").upper(),
            "mpesa_mode": app.config.get("MPESA_MODE", "mock").upper(),
            "now_eat": now_eat,
        }

    def _default_route_for_user(user) -> str:
        if getattr(user, "normalized_role", "clerk") == "clerk":
            return url_for("leaf_sales")
        return url_for("dashboard")

    def roles_required(*allowed_roles: str):
        """Enforce authenticated RBAC; returns 403 Forbidden for disallowed roles."""
        def decorator(fn):
            @wraps(fn)
            @login_required
            def wrapper(*args, **kwargs):
                if current_user.normalized_role not in allowed_roles:
                    return (
                        render_template(
                            "403.html",
                            home_url=_default_route_for_user(current_user),
                            required_roles=allowed_roles,
                        ),
                        403,
                    )
                return fn(*args, **kwargs)
            return wrapper
        return decorator

    # ==========================================================================
    # Authentication (Admin Staff Only — Zero Farmer Website)
    # ==========================================================================

    @app.route("/")
    def index():
        if current_user.is_authenticated:
            return redirect(_default_route_for_user(current_user))
        return redirect(url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if current_user.is_authenticated:
            return redirect(_default_route_for_user(current_user))
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            user = AdminUser.query.filter_by(username=username, is_active=True).first()
            if user and user.check_password(password):
                login_user(user)
                flash(f"Welcome back, {user.full_name}.", "success")
                return redirect(_default_route_for_user(user))
            flash("Invalid admin username or password.", "danger")
        return render_template("login.html")

    @app.route("/logout", methods=["POST", "GET"])
    @login_required
    def logout():
        logout_user()
        flash("You have been signed out securely.", "info")
        return redirect(url_for("login"))

    # ==========================================================================
    # 1. Admin Dashboard
    # ==========================================================================

    @app.route("/dashboard")
    @roles_required("manager", "admin")
    def dashboard():
        today_start = now_eat().replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = today_start.replace(day=1)

        total_farmers = Farmer.query.filter_by(is_active=True).count()
        today_leaf_kg = q_kg(
            db.session.query(func.coalesce(func.sum(GreenLeafDelivery.net_kg), 0))
            .filter(GreenLeafDelivery.delivery_time >= today_start)
            .scalar()
        )
        month_leaf_kg = q_kg(
            db.session.query(func.coalesce(func.sum(GreenLeafDelivery.net_kg), 0))
            .filter(GreenLeafDelivery.delivery_time >= month_start)
            .scalar()
        )
        total_wallets_kes = q_money(
            db.session.query(func.coalesce(func.sum(Farmer.withdrawable_balance_kes), 0)).scalar()
        )
        total_shares_kes = q_money(
            db.session.query(func.coalesce(func.sum(Farmer.sacco_shares_kes), 0)).scalar()
        )
        avg_out_turn = db.session.query(func.avg(FactoryProductionLog.out_turn_ratio_pct)).scalar()
        avg_out_turn_pct = round(float(avg_out_turn), 2) if avg_out_turn else 0.0
        pending_mpesa_count = MpesaTransaction.query.filter_by(status="PENDING").count()
        sms_sent_count = SmsLog.query.count()

        recent_deliveries = (
            GreenLeafDelivery.query.order_by(GreenLeafDelivery.delivery_time.desc()).limit(6).all()
        )
        recent_ledger = WalletLedger.query.order_by(WalletLedger.timestamp.desc()).limit(8).all()
        recent_mpesa = MpesaTransaction.query.order_by(MpesaTransaction.created_at.desc()).limit(6).all()

        return render_template(
            "dashboard.html",
            stats={
                "total_farmers": total_farmers,
                "today_leaf_kg": today_leaf_kg,
                "month_leaf_kg": month_leaf_kg,
                "total_wallets_kes": total_wallets_kes,
                "total_shares_kes": total_shares_kes,
                "avg_out_turn_pct": avg_out_turn_pct,
                "pending_mpesa_count": pending_mpesa_count,
                "sms_sent_count": sms_sent_count,
            },
            recent_deliveries=recent_deliveries,
            recent_ledger=recent_ledger,
            recent_mpesa=recent_mpesa,
        )

    # ==========================================================================
    # 2. Green Leaf Weighing & Hardcopy-Equivalent Receipts
    # ==========================================================================

    @app.route("/leaf-sales", methods=["GET", "POST"])
    @roles_required("clerk", "admin")
    def leaf_sales():
        if request.method == "POST":
            action = request.form.get("action", "record_delivery")

            if action == "register_farmer":
                try:
                    gno = request.form.get("grower_number", "").strip().upper()
                    full_name = request.form.get("full_name", "").strip()
                    phone = normalize_kenyan_phone(request.form.get("phone_number", ""))
                    national_id = request.form.get("national_id", "").strip()
                    bc_id = int(request.form.get("buying_center_id", "0"))
                    lang = request.form.get("preferred_lang", "SW").upper()
                    pin = request.form.get("pin", "").strip()

                    if not gno or not full_name or len(phone) < 12:
                        raise ValueError("Grower number, full name, and valid Kenyan phone are required.")
                    if lang not in ("EN", "SW"):
                        lang = "SW"
                    if Farmer.query.filter_by(grower_number=gno).first():
                        raise ValueError(f"Grower number {gno} already exists.")
                    if Farmer.query.filter_by(phone_number=phone).first():
                        raise ValueError(f"Phone {phone} is already registered.")

                    farmer = Farmer(
                        grower_number=gno,
                        full_name=full_name,
                        phone_number=phone,
                        national_id=national_id,
                        buying_center_id=bc_id,
                        preferred_lang=lang,
                    )
                    farmer.set_pin(pin)
                    db.session.add(farmer)
                    db.session.commit()
                    flash(f"Registered grower {farmer.grower_number} ({farmer.full_name}).", "success")
                except Exception as exc:
                    db.session.rollback()
                    flash(f"Registration error: {exc}", "danger")
                return redirect(url_for("leaf_sales"))

            # Default action: record green leaf weighing delivery & send hardcopy SMS receipt
            try:
                farmer_id = int(request.form.get("farmer_id", "0"))
                bc_id = int(request.form.get("buying_center_id", "0"))
                gross = q_kg(Decimal(request.form.get("gross_kg", "0")))
                tare = q_kg(Decimal(request.form.get("tare_kg", "0")))
                reject = q_kg(Decimal(request.form.get("reject_kg", "0")))
                note = request.form.get("leaf_grade_note", "Standard two leaves & bud").strip()

                farmer = db.session.get(Farmer, farmer_id)
                bc = db.session.get(BuyingCenter, bc_id)
                if not farmer or not bc:
                    raise ValueError("Valid grower and buying center are required.")
                if gross <= Decimal("0.00") or tare < Decimal("0.00") or reject < Decimal("0.00"):
                    raise ValueError("Weights must be valid positive numbers.")
                net = q_kg(gross - tare - reject)
                if net <= Decimal("0.00"):
                    raise ValueError("Net kg must be greater than zero after tare & deductions.")

                receipt_no = f"GL{now_eat().strftime('%y%m%d')}{uuid.uuid4().hex[:4].upper()}"
                delivery = GreenLeafDelivery(
                    receipt_no=receipt_no,
                    farmer_id=farmer.id,
                    buying_center_id=bc.id,
                    recorded_by_id=current_user.id,
                    delivery_time=now_eat(),
                    gross_kg=gross,
                    tare_kg=tare,
                    reject_kg=reject,
                    net_kg=net,
                    leaf_grade_note=note,
                )
                db.session.add(delivery)
                db.session.flush()

                sms_log = send_weighing_receipt(delivery, commit=True)
                flash(
                    f"Receipt {delivery.receipt_no} saved ({delivery.net_kg} kg net). "
                    f"Hardcopy SMS dispatched ({sms_log.char_count}/160 chars, {sms_log.lang}).",
                    "success",
                )
            except (ValueError, InvalidOperation) as exc:
                db.session.rollback()
                flash(f"Weighing error: {exc}", "danger")
            return redirect(url_for("leaf_sales"))

        farmers = Farmer.query.filter_by(is_active=True).order_by(Farmer.grower_number.asc()).all()
        buying_centers = BuyingCenter.query.filter_by(is_active=True).order_by(BuyingCenter.code.asc()).all()
        deliveries = (
            GreenLeafDelivery.query.order_by(GreenLeafDelivery.delivery_time.desc()).limit(30).all()
        )
        sms_map = {
            log.id: log
            for log in SmsLog.query.filter(
                SmsLog.id.in_([d.sms_log_id for d in deliveries if d.sms_log_id])
            ).all()
        }
        return render_template(
            "leaf_sales.html",
            farmers=farmers,
            buying_centers=buying_centers,
            deliveries=deliveries,
            sms_map=sms_map,
        )

    # ==========================================================================
    # 3. Factory Production & Out-Turn Tracking
    # ==========================================================================

    @app.route("/factory", methods=["GET", "POST"])
    @roles_required("manager", "admin")
    def factory():
        if request.method == "POST":
            try:
                pdate = date.fromisoformat(request.form.get("production_date", ""))
                fac_gl = q_kg(Decimal(request.form.get("factory_green_leaf_kg", "0")))
                bp1 = q_kg(Decimal(request.form.get("grade_bp1_kg", "0") or "0"))
                pf1 = q_kg(Decimal(request.form.get("grade_pf1_kg", "0") or "0"))
                pd = q_kg(Decimal(request.form.get("grade_pd_kg", "0") or "0"))
                d1 = q_kg(Decimal(request.form.get("grade_d1_kg", "0") or "0"))
                ortho = q_kg(Decimal(request.form.get("grade_orthodox_kg", "0") or "0"))
                sec = q_kg(Decimal(request.form.get("grade_secondary_kg", "0") or "0"))
                notes = request.form.get("notes", "").strip()

                if fac_gl <= Decimal("0.00"):
                    raise ValueError("Factory weighbridge green leaf must be > 0 kg.")
                made_total = q_kg(bp1 + pf1 + pd + d1 + ortho + sec)
                if made_total <= Decimal("0.00"):
                    raise ValueError("Total made tea across grades must be > 0 kg.")
                if made_total > fac_gl:
                    raise ValueError("Made tea kg cannot exceed green leaf received.")

                day_start = datetime.combine(pdate, datetime.min.time())
                day_end = datetime.combine(pdate, datetime.max.time())
                bc_reported = q_kg(
                    db.session.query(func.coalesce(func.sum(GreenLeafDelivery.net_kg), 0))
                    .filter(
                        GreenLeafDelivery.delivery_time >= day_start,
                        GreenLeafDelivery.delivery_time <= day_end,
                    )
                    .scalar()
                )
                variance = q_kg(fac_gl - bc_reported)
                out_turn = (made_total / fac_gl * Decimal("100")).quantize(Decimal("0.01"))
                batch_code = f"FP-{pdate.strftime('%Y%m%d')}-{uuid.uuid4().hex[:3].upper()}"

                log = FactoryProductionLog(
                    batch_code=batch_code,
                    production_date=pdate,
                    factory_green_leaf_kg=fac_gl,
                    buying_center_reported_kg=bc_reported,
                    variance_kg=variance,
                    grade_bp1_kg=bp1,
                    grade_pf1_kg=pf1,
                    grade_pd_kg=pd,
                    grade_d1_kg=d1,
                    grade_orthodox_kg=ortho,
                    grade_secondary_kg=sec,
                    made_tea_total_kg=made_total,
                    out_turn_ratio_pct=out_turn,
                    notes=notes,
                    recorded_by_id=current_user.id,
                )
                db.session.add(log)
                db.session.commit()
                flash(
                    f"Batch {batch_code} saved: {made_total} kg made tea ({out_turn}% out-turn; "
                    f"BC variance {variance:+} kg).",
                    "success",
                )
            except (ValueError, InvalidOperation) as exc:
                db.session.rollback()
                flash(f"Production entry error: {exc}", "danger")
            return redirect(url_for("factory"))

        logs = FactoryProductionLog.query.order_by(FactoryProductionLog.production_date.desc(), FactoryProductionLog.id.desc()).limit(25).all()
        total_fac_gl = q_kg(sum((q_kg(r.factory_green_leaf_kg) for r in logs), Decimal("0.00")))
        total_bc_gl = q_kg(sum((q_kg(r.buying_center_reported_kg) for r in logs), Decimal("0.00")))
        total_made = q_kg(sum((q_kg(r.made_tea_total_kg) for r in logs), Decimal("0.00")))
        overall_out_turn = (
            (total_made / total_fac_gl * Decimal("100")).quantize(Decimal("0.01"))
            if total_fac_gl > Decimal("0.00")
            else Decimal("0.00")
        )
        today_date = now_eat().date()
        today_str = today_date.isoformat()
        day_start = datetime.combine(today_date, datetime.min.time())
        day_end = datetime.combine(today_date, datetime.max.time())
        today_bc_total = q_kg(
            db.session.query(func.coalesce(func.sum(GreenLeafDelivery.net_kg), 0))
            .filter(
                GreenLeafDelivery.delivery_time >= day_start,
                GreenLeafDelivery.delivery_time <= day_end,
            )
            .scalar()
        )
        return render_template(
            "factory.html",
            logs=logs,
            today_str=today_str,
            today_bc_total=today_bc_total,
            totals={
                "factory_gl": total_fac_gl,
                "bc_gl": total_bc_gl,
                "variance": q_kg(total_fac_gl - total_bc_gl),
                "made_tea": total_made,
                "avg_out_turn": overall_out_turn,
            },
        )

    @app.route("/api/buying-center-total")
    @roles_required("manager", "admin")
    def api_buying_center_total():
        raw_date = request.args.get("date", now_eat().date().isoformat())
        try:
            target = date.fromisoformat(raw_date)
        except ValueError:
            return jsonify({"error": "Invalid date"}), 400
        day_start = datetime.combine(target, datetime.min.time())
        day_end = datetime.combine(target, datetime.max.time())
        total_kg = q_kg(
            db.session.query(func.coalesce(func.sum(GreenLeafDelivery.net_kg), 0))
            .filter(
                GreenLeafDelivery.delivery_time >= day_start,
                GreenLeafDelivery.delivery_time <= day_end,
            )
            .scalar()
        )
        slips = GreenLeafDelivery.query.filter(
            GreenLeafDelivery.delivery_time >= day_start,
            GreenLeafDelivery.delivery_time <= day_end,
        ).count()
        return jsonify({"date": raw_date, "total_net_kg": str(total_kg), "delivery_count": slips})

    # ==========================================================================
    # 4. SACCO Rules, Deductions & Settlements
    # ==========================================================================

    @app.route("/sacco-rules", methods=["GET", "POST"])
    @roles_required("manager", "admin")
    def sacco_rules():
        rules = get_active_sacco_rules()
        preview_data = None
        today = now_eat().date()
        default_start = today.replace(day=1)
        default_end = today
        form_state = {
            "settlement_type": "MONTHLY",
            "period_label": today.strftime("%b %Y"),
            "period_start": default_start.isoformat(),
            "period_end": default_end.isoformat(),
        }

        if request.method == "POST":
            action = request.form.get("action", "")

            if action == "update_rules":
                try:
                    rules.effective_label = request.form.get("effective_label", rules.effective_label).strip()
                    rules.monthly_rate_per_kg = q_money(Decimal(request.form.get("monthly_rate_per_kg", "25")))
                    rules.bonus_rate_per_kg = q_money(Decimal(request.form.get("bonus_rate_per_kg", "42.50")))
                    rules.cess_transport_per_kg = q_money(Decimal(request.form.get("cess_transport_per_kg", "2.50")))
                    rules.mandatory_monthly_share_kes = q_money(Decimal(request.form.get("mandatory_monthly_share_kes", "500")))
                    rules.min_withdrawal_kes = q_money(Decimal(request.form.get("min_withdrawal_kes", "100")))
                    rules.withdrawal_fee_kes = q_money(Decimal(request.form.get("withdrawal_fee_kes", "15")))
                    rules.max_single_withdrawal_kes = q_money(Decimal(request.form.get("max_single_withdrawal_kes", "150000")))
                    rules.updated_by_id = current_user.id
                    db.session.commit()
                    flash("SACCO tariff and withdrawal rules updated.", "success")
                except (ValueError, InvalidOperation) as exc:
                    db.session.rollback()
                    flash(f"Rule update failed: {exc}", "danger")
                return redirect(url_for("sacco_rules"))

            if action == "add_input_credit":
                try:
                    farmer_id = int(request.form.get("farmer_id", "0"))
                    desc = request.form.get("item_description", "").strip()
                    principal = q_money(Decimal(request.form.get("principal_kes", "0")))
                    installment = q_money(Decimal(request.form.get("monthly_installment_kes", "0")))
                    if not desc or principal <= 0 or installment <= 0:
                        raise ValueError("Provide description, principal > 0, and monthly installment > 0.")
                    ref = f"FERT-{now_eat().strftime('%y%m')}-{uuid.uuid4().hex[:4].upper()}"
                    db.session.add(
                        InputCredit(
                            reference_code=ref,
                            farmer_id=farmer_id,
                            item_description=desc,
                            principal_kes=principal,
                            balance_kes=principal,
                            monthly_installment_kes=installment,
                            status="ACTIVE",
                        )
                    )
                    db.session.commit()
                    flash(f"Fertilizer/Input credit {ref} (KES {principal:,.2f}) recorded.", "success")
                except Exception as exc:
                    db.session.rollback()
                    flash(f"Input credit error: {exc}", "danger")
                return redirect(url_for("sacco_rules"))

            if action == "add_loan":
                try:
                    farmer_id = int(request.form.get("farmer_id", "0"))
                    ltype = request.form.get("loan_type", "").strip()
                    principal = q_money(Decimal(request.form.get("principal_kes", "0")))
                    rate = q_money(Decimal(request.form.get("interest_rate_pct", "12")))
                    installment = q_money(Decimal(request.form.get("monthly_installment_kes", "0")))
                    if not ltype or principal <= 0 or installment <= 0:
                        raise ValueError("Provide loan type, principal > 0, and monthly installment > 0.")
                    lno = f"LN-{now_eat().strftime('%y%m')}-{uuid.uuid4().hex[:4].upper()}"
                    db.session.add(
                        SaccoLoan(
                            loan_number=lno,
                            farmer_id=farmer_id,
                            loan_type=ltype,
                            principal_kes=principal,
                            interest_rate_pct=rate,
                            balance_kes=principal,
                            monthly_installment_kes=installment,
                            status="ACTIVE",
                        )
                    )
                    db.session.commit()
                    flash(f"SACCO loan {lno} (KES {principal:,.2f}) issued.", "success")
                except Exception as exc:
                    db.session.rollback()
                    flash(f"Loan creation error: {exc}", "danger")
                return redirect(url_for("sacco_rules"))

            if action in ("preview_settlement", "execute_settlement"):
                stype = request.form.get("settlement_type", "MONTHLY")
                plabel = request.form.get("period_label", today.strftime("%b %Y")).strip()
                pstart_s = request.form.get("period_start", default_start.isoformat())
                pend_s = request.form.get("period_end", default_end.isoformat())
                form_state = {
                    "settlement_type": stype,
                    "period_label": plabel,
                    "period_start": pstart_s,
                    "period_end": pend_s,
                }
                try:
                    pstart = date.fromisoformat(pstart_s)
                    pend = date.fromisoformat(pend_s)
                    if action == "preview_settlement":
                        preview_data = preview_settlement(
                            settlement_type=stype,
                            period_start=pstart,
                            period_end=pend,
                        )
                        if not preview_data["rows"]:
                            flash("No unsettled green leaf deliveries in that period.", "warning")
                    else:
                        run = execute_settlement(
                            settlement_type=stype,
                            period_label=plabel,
                            period_start=pstart,
                            period_end=pend,
                            executed_by_id=current_user.id,
                            send_notifications=True,
                        )
                        flash(
                            f"Settlement {run.run_code} completed for {run.total_farmers} farmers: "
                            f"Gross KES {run.total_gross_kes:,.2f} -> Net Credited KES {run.total_net_paid_kes:,.2f}. "
                            f"Bilingual SMS statements dispatched.",
                            "success",
                        )
                        return redirect(url_for("sacco_rules"))
                except Exception as exc:
                    db.session.rollback()
                    flash(f"Settlement error: {exc}", "danger")

        farmers = Farmer.query.filter_by(is_active=True).order_by(Farmer.grower_number.asc()).all()
        active_inputs = InputCredit.query.filter_by(status="ACTIVE").order_by(InputCredit.issued_at.desc()).all()
        active_loans = SaccoLoan.query.filter_by(status="ACTIVE").order_by(SaccoLoan.issued_at.desc()).all()
        runs = SettlementRun.query.order_by(SettlementRun.executed_at.desc()).limit(15).all()
        recent_ledger = WalletLedger.query.order_by(WalletLedger.timestamp.desc()).limit(25).all()

        return render_template(
            "sacco_rules.html",
            rules=rules,
            farmers=farmers,
            active_inputs=active_inputs,
            active_loans=active_loans,
            runs=runs,
            recent_ledger=recent_ledger,
            preview_data=preview_data,
            form_state=form_state,
        )

    # ==========================================================================
    # 5. Official Broadcast & Advisory Sender + Kenyan Holidays Scheduler
    # ==========================================================================

    @app.route("/advisories", methods=["GET", "POST"])
    @roles_required("manager", "admin")
    def advisories():
        if request.method == "POST":
            action = request.form.get("action", "send_now")

            if action == "run_holiday_check":
                sent = dispatch_due_kenyan_holidays(app)
                flash(
                    f"Holiday check executed: {sent} SMS dispatched for today's Kenyan public holidays.",
                    "info",
                )
                return redirect(url_for("advisories"))

            if action == "run_due_scheduled":
                sent = dispatch_due_scheduled_advisories(app)
                flash(f"Scheduled advisories check executed: {sent} SMS dispatched.", "info")
                return redirect(url_for("advisories"))

            if action == "send_holiday_test":
                hid = int(request.form.get("holiday_id", "0"))
                holiday = db.session.get(KenyanHoliday, hid)
                if holiday:
                    logs = broadcast_bilingual_advisory(
                        body_en=holiday.message_en,
                        body_sw=holiday.message_sw,
                        category="HOLIDAY",
                    )
                    flash(
                        f"Dispatched '{holiday.name}' bilingual holiday SMS to {len(logs)} farmers.",
                        "success",
                    )
                return redirect(url_for("advisories"))

            # Send now or Schedule broadcast
            try:
                title = request.form.get("title", "KTDA Official Advisory").strip()
                category = request.form.get("category", "CROP_ADVISORY").strip()
                body_en = enforce_sms_limit(request.form.get("body_en", ""), strict=True)
                body_sw = enforce_sms_limit(request.form.get("body_sw", ""), strict=True)
                target_type = request.form.get("target_type", "ALL")
                bc_id = int(request.form.get("buying_center_id") or 0) or None
                farmer_id = int(request.form.get("farmer_id") or 0) or None
                schedule_at = request.form.get("scheduled_for", "").strip()

                if not body_en or not body_sw:
                    raise ValueError("Both English (EN) and Kiswahili (SW) messages are required.")

                if action == "schedule_later":
                    if not schedule_at:
                        raise ValueError("Select a date/time to schedule this advisory.")
                    sched_dt = datetime.fromisoformat(schedule_at)
                    db.session.add(
                        ScheduledAdvisory(
                            title=title,
                            category=category,
                            body_en=body_en,
                            body_sw=body_sw,
                            target_center_id=bc_id if target_type == "CENTER" else None,
                            scheduled_for=sched_dt,
                            status="PENDING",
                            created_by_id=current_user.id,
                        )
                    )
                    db.session.commit()
                    flash(f"Advisory '{title}' scheduled for {sched_dt.strftime('%Y-%m-%d %H:%M')} EAT.", "success")
                else:
                    logs = broadcast_bilingual_advisory(
                        body_en=body_en,
                        body_sw=body_sw,
                        category=category,
                        buying_center_id=bc_id if target_type == "CENTER" else None,
                        single_farmer_id=farmer_id if target_type == "FARMER" else None,
                    )
                    flash(
                        f"Official bilingual broadcast sent to {len(logs)} farmer(s) "
                        f"(EN {len(body_en)}/160, SW {len(body_sw)}/160).",
                        "success",
                    )
            except Exception as exc:
                db.session.rollback()
                flash(f"Advisory error: {exc}", "danger")
            return redirect(url_for("advisories"))

        templates = AdvisoryTemplate.query.filter_by(is_active=True).order_by(AdvisoryTemplate.category, AdvisoryTemplate.id).all()
        holidays = KenyanHoliday.query.order_by(KenyanHoliday.month, KenyanHoliday.day).all()
        scheduled = ScheduledAdvisory.query.order_by(ScheduledAdvisory.scheduled_for.desc()).limit(15).all()
        sms_logs = SmsLog.query.order_by(SmsLog.created_at.desc()).limit(40).all()
        buying_centers = BuyingCenter.query.filter_by(is_active=True).order_by(BuyingCenter.code).all()
        farmers = Farmer.query.filter_by(is_active=True).order_by(Farmer.grower_number).all()
        jobs = get_scheduler_jobs()

        return render_template(
            "advisories.html",
            templates=templates,
            holidays=holidays,
            scheduled=scheduled,
            sms_logs=sms_logs,
            buying_centers=buying_centers,
            farmers=farmers,
            jobs=jobs,
        )

    # ==========================================================================
    # 6. In-Browser USSD Simulator & Live Farmer Inspector
    # ==========================================================================

    @app.route("/ussd-tester")
    @roles_required("manager", "admin")
    def ussd_tester():
        farmers = Farmer.query.filter_by(is_active=True).order_by(Farmer.id.asc()).all()
        demo_pins = {
            "KTDA-001042": "1234",
            "KTDA-001088": "2345",
            "KTDA-002115": "3456",
            "KTDA-002190": "4567",
            "KTDA-003054": "5678",
            "KTDA-003112": "6789",
        }
        return render_template("ussd_tester.html", farmers=farmers, demo_pins=demo_pins)

    @app.route("/admin/ussd-inspector")
    @roles_required("manager", "admin")
    def admin_ussd_inspector():
        phone = normalize_kenyan_phone(request.args.get("phone", ""))
        farmer = Farmer.query.filter_by(phone_number=phone).first()
        if not farmer:
            return jsonify({"found": False})

        pending_txs = (
            MpesaTransaction.query.filter_by(farmer_id=farmer.id)
            .order_by(MpesaTransaction.created_at.desc())
            .limit(8)
            .all()
        )
        sms_inbox = (
            SmsLog.query.filter_by(farmer_id=farmer.id)
            .order_by(SmsLog.created_at.desc())
            .limit(10)
            .all()
        )
        ledger = (
            WalletLedger.query.filter_by(farmer_id=farmer.id)
            .order_by(WalletLedger.timestamp.desc())
            .limit(8)
            .all()
        )
        return jsonify(
            {
                "found": True,
                "farmer": {
                    "grower_number": farmer.grower_number,
                    "full_name": farmer.full_name,
                    "phone_number": farmer.phone_number,
                    "preferred_lang": farmer.preferred_lang,
                    "withdrawable_balance_kes": f"{q_money(farmer.withdrawable_balance_kes):,.2f}",
                    "sacco_shares_kes": f"{q_money(farmer.sacco_shares_kes):,.2f}",
                    "month_net_kg": f"{farmer.current_month_net_kg():.2f}",
                    "input_balance_kes": f"{farmer.active_input_balance():,.2f}",
                    "loan_balance_kes": f"{farmer.active_loan_balance():,.2f}",
                },
                "mpesa_txs": [
                    {
                        "id": t.id,
                        "tx_type": t.tx_type,
                        "internal_ref": t.internal_ref,
                        "amount_kes": f"{q_money(t.amount_kes):,.2f}",
                        "fee_kes": f"{q_money(t.fee_kes):,.2f}",
                        "status": t.status,
                        "mpesa_receipt": t.mpesa_receipt or "",
                        "created_at": t.created_at.strftime("%d/%m %H:%M"),
                    }
                    for t in pending_txs
                ],
                "sms_inbox": [
                    {
                        "id": s.id,
                        "category": s.category,
                        "lang": s.lang,
                        "message": s.message,
                        "char_count": s.char_count,
                        "status": s.status,
                        "created_at": s.created_at.strftime("%d/%m %H:%M"),
                    }
                    for s in sms_inbox
                ],
                "ledger": [
                    {
                        "entry_type": l.entry_type,
                        "direction": l.direction,
                        "amount_kes": f"{q_money(l.amount_kes):,.2f}",
                        "balance_before": f"{q_money(l.balance_before):,.2f}",
                        "balance_after": f"{q_money(l.balance_after):,.2f}",
                        "reference_code": l.reference_code,
                        "mpesa_receipt": l.mpesa_receipt or "",
                        "timestamp": l.timestamp.strftime("%d/%m %H:%M"),
                    }
                    for l in ledger
                ],
            }
        )

    @app.route("/admin/mpesa/<int:tx_id>/simulate", methods=["POST"])
    @roles_required("manager", "admin")
    def admin_simulate_mpesa(tx_id: int):
        tx = db.session.get(MpesaTransaction, tx_id)
        if not tx:
            return jsonify({"ok": False, "error": "Transaction not found"}), 404

        outcome = request.form.get("outcome") or (request.get_json(silent=True) or {}).get("outcome", "success")
        is_success = outcome == "success"

        if tx.tx_type == "DEPOSIT_STK":
            payload = build_mock_stk_callback_payload(tx, success=is_success)
            result = process_stk_callback(payload)
        else:
            payload = build_mock_b2c_result_payload(tx, success=is_success)
            result = process_b2c_result(payload)

        if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify(result)

        flash(f"Simulated {tx.tx_type} callback ({outcome}): {result.get('status')}", "info")
        return redirect(request.referrer or url_for("dashboard"))

    # ==========================================================================
    # 6b. Admin Settings — About Mkulima App
    # ==========================================================================

    @app.route("/admin/settings/about")
    @roles_required("admin")
    def admin_settings_about():
        app_info = {
            "name": "Mkulima KTDA & Tea SACCO Platform",
            "version": "1.0.0",
            "architecture": "Single Admin Web App + Bilingual USSD & Single-Page SMS",
            "sms_standard": "GSM-7 Single Page (<= 160 chars, EN & SW)",
            "ledger_standard": "Decimal (0.01 ROUND_HALF_UP) Double-Entry WalletLedger",
        }
        return render_template("admin_about.html", app_info=app_info)

    @app.route("/admin/settings/billing", methods=["GET", "POST"])
    @roles_required("manager", "admin")
    def admin_settings_billing():
        if request.method == "POST":
            if current_user.normalized_role != "admin":
                return (
                    render_template(
                        "403.html",
                        home_url=_default_route_for_user(current_user),
                        required_roles=("admin",),
                    ),
                    403,
                )

            action = request.form.get("action", "")
            try:
                if action == "update_plan":
                    plan = update_subscription_plan(
                        billing_mode=request.form.get("billing_mode", "PER_FARMER"),
                        rate_per_farmer_kes=Decimal(request.form.get("rate_per_farmer_kes", "15.00")),
                        rate_per_center_kes=Decimal(request.form.get("rate_per_center_kes", "4000.00")),
                    )
                    flash(
                        f"SaaS billing plan updated: {plan.plan_name} "
                        f"(Farmer KES {plan.rate_per_farmer_kes:,.2f} / Center KES {plan.rate_per_center_kes:,.2f}).",
                        "success",
                    )
                elif action == "generate_invoice":
                    period = request.form.get("billing_period", "").strip() or None
                    inv = generate_monthly_saas_invoice(period)
                    flash(
                        f"Generated SaaS invoice {inv.invoice_number} for {inv.billing_period}: "
                        f"KES {inv.total_amount_due_kes:,.2f}.",
                        "success",
                    )
                elif action == "mark_paid":
                    inv_id = int(request.form.get("invoice_id", "0"))
                    ref = request.form.get("payment_reference", "")
                    inv = mark_invoice_paid(inv_id, ref)
                    flash(
                        f"Invoice {inv.invoice_number} marked PAID (Ref: {inv.payment_reference}).",
                        "success",
                    )
                else:
                    flash("Unknown billing action.", "warning")
            except (ValueError, InvalidOperation) as exc:
                db.session.rollback()
                flash(f"Billing error: {exc}", "danger")
            return redirect(url_for("admin_settings_billing"))

        usage = calculate_current_usage()
        invoices = SubscriptionInvoice.query.order_by(SubscriptionInvoice.billing_period.desc()).all()
        return render_template(
            "saas_billing.html",
            usage=usage,
            plan=usage["plan"],
            invoices=invoices,
            is_admin=(current_user.normalized_role == "admin"),
        )

    # ==========================================================================
    # 7. External Gateway Webhooks (Africa's Talking USSD + Safaricom Daraja)
    # ==========================================================================

    @app.route("/api/ussd", methods=["POST"])
    def api_ussd():
        """Africa's Talking inbound USSD webhook (*384*XXXX#)."""
        session_id = request.values.get("sessionId", "")
        service_code = request.values.get("serviceCode", "")
        phone_number = request.values.get("phoneNumber", "")
        text = request.values.get("text", "")

        response_text = handle_ussd_request(
            phone_number=phone_number,
            text=text,
            session_id=session_id,
            service_code=service_code,
        )
        return Response(response_text, mimetype="text/plain; charset=utf-8")

    @app.route("/api/mpesa/stk-callback", methods=["POST"])
    def api_mpesa_stk_callback():
        """Safaricom Daraja STK Push callback webhook."""
        payload = request.get_json(silent=True) or {}
        result = process_stk_callback(payload)
        return jsonify({"ResultCode": 0, "ResultDesc": "Accepted", "detail": result}), 200

    @app.route("/api/mpesa/b2c/result", methods=["POST"])
    def api_mpesa_b2c_result():
        """Safaricom Daraja B2C ResultURL webhook (with auto-reversal on failure)."""
        payload = request.get_json(silent=True) or {}
        result = process_b2c_result(payload)
        return jsonify({"ResultCode": 0, "ResultDesc": "Accepted", "detail": result}), 200

    @app.route("/api/mpesa/b2c/timeout", methods=["POST"])
    def api_mpesa_b2c_timeout():
        """Safaricom Daraja B2C QueueTimeOutURL webhook — triggers automatic reversal."""
        payload = request.get_json(silent=True) or {}
        if "Result" not in payload:
            payload = {
                "Result": {
                    "ResultCode": 408,
                    "ResultDesc": "Safaricom B2C Queue Timeout",
                    "ConversationID": payload.get("ConversationID"),
                    "OriginatorConversationID": payload.get("OriginatorConversationID"),
                }
            }
        result = process_b2c_result(payload)
        return jsonify({"ResultCode": 0, "ResultDesc": "Timeout handled", "detail": result}), 200

    @app.route("/healthz")
    def healthz():
        """Lightweight Render health check endpoint."""
        return jsonify({"status": "ok"}), 200

    # Initialize DB & seed on first run
    with app.app_context():
        db.create_all()
        if AdminUser.query.count() == 0:
            seed_database()

    if start_scheduler and (not app.debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true"):
        init_scheduler(app)

    return app


app = create_app()

if __name__ == "__main__":
    host = os.getenv("APP_HOST", "127.0.0.1")
    port = int(os.getenv("APP_PORT", "5000"))
    app.run(host=host, port=port, debug=os.getenv("FLASK_ENV") == "development")
