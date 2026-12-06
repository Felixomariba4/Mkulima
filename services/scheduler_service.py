"""
APScheduler Automation Service for Kenyan Public Holidays & Scheduled KTDA Advisories.
"""
from __future__ import annotations

import atexit
from typing import Optional

from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask

from models import KenyanHoliday, ScheduledAdvisory, db, now_eat
from services.sms_advisory_service import broadcast_bilingual_advisory
from services.subscription_service import ensure_monthly_saas_invoice

_scheduler: Optional[BackgroundScheduler] = None


def dispatch_due_kenyan_holidays(app: Flask, force_date=None) -> int:
    """
    Check KenyanHoliday records matching today's (month, day) in EAT that have not
    been dispatched this year, and broadcast bilingual SMS to all active farmers.
    """
    sent_total = 0
    with app.app_context():
        today = force_date or now_eat().date()
        holidays = KenyanHoliday.query.filter_by(
            month=today.month,
            day=today.day,
            is_active=True,
        ).all()
        for holiday in holidays:
            if holiday.last_sent_year == today.year:
                continue
            logs = broadcast_bilingual_advisory(
                body_en=holiday.message_en,
                body_sw=holiday.message_sw,
                category="HOLIDAY",
            )
            holiday.last_sent_year = today.year
            db.session.commit()
            sent_total += len(logs)
            app.logger.info(
                "Dispatched Kenyan Holiday SMS '%s' to %d farmers.", holiday.name, len(logs)
            )
    return sent_total


def dispatch_due_scheduled_advisories(app: Flask) -> int:
    """Dispatch all PENDING ScheduledAdvisory rows whose scheduled_for <= now_eat()."""
    sent_total = 0
    with app.app_context():
        current_dt = now_eat()
        due_items = (
            ScheduledAdvisory.query.filter(
                ScheduledAdvisory.status == "PENDING",
                ScheduledAdvisory.scheduled_for <= current_dt,
            )
            .order_by(ScheduledAdvisory.scheduled_for.asc())
            .all()
        )
        for item in due_items:
            logs = broadcast_bilingual_advisory(
                body_en=item.body_en,
                body_sw=item.body_sw,
                category=item.category,
                buying_center_id=item.target_center_id,
            )
            item.status = "SENT"
            item.sent_count = len(logs)
            item.sent_at = now_eat()
            db.session.commit()
            sent_total += len(logs)
            app.logger.info(
                "Dispatched Scheduled Advisory '%s' to %d farmers.", item.title, len(logs)
            )
    return sent_total


def dispatch_monthly_saas_invoice_job(app: Flask, period: Optional[str] = None) -> Optional[str]:
    """Generate the monthly SaaS SubscriptionInvoice at end of billing cycle if not already created."""
    with app.app_context():
        inv = ensure_monthly_saas_invoice(period)
        if inv:
            app.logger.info(
                "Generated monthly SaaS invoice %s (%s): KES %s",
                inv.invoice_number,
                inv.billing_mode,
                inv.total_amount_due_kes,
            )
            return inv.invoice_number
    return None


def init_scheduler(app: Flask) -> Optional[BackgroundScheduler]:
    """Start APScheduler once inside the Flask application."""
    global _scheduler
    if not app.config.get("SCHEDULER_ENABLED", True):
        return None
    if _scheduler and _scheduler.running:
        return _scheduler

    tz = app.config.get("TIMEZONE", "Africa/Nairobi")
    hour = int(app.config.get("HOLIDAY_CHECK_HOUR", 7))
    minute = int(app.config.get("HOLIDAY_CHECK_MINUTE", 0))

    scheduler = BackgroundScheduler(timezone=tz)
    scheduler.add_job(
        func=dispatch_due_kenyan_holidays,
        args=[app],
        trigger="cron",
        hour=hour,
        minute=minute,
        id="kenyan_holiday_sms_job",
        replace_existing=True,
    )
    scheduler.add_job(
        func=dispatch_due_scheduled_advisories,
        args=[app],
        trigger="interval",
        minutes=5,
        id="scheduled_advisories_poll_job",
        replace_existing=True,
    )
    scheduler.add_job(
        func=dispatch_monthly_saas_invoice_job,
        args=[app],
        trigger="cron",
        day="last",
        hour=23,
        minute=55,
        id="monthly_saas_billing_job",
        replace_existing=True,
    )
    scheduler.start()
    _scheduler = scheduler

    atexit.register(lambda: scheduler.shutdown(wait=False) if scheduler.running else None)
    return scheduler


def get_scheduler_jobs() -> list[dict]:
    if not _scheduler or not _scheduler.running:
        return []
    return [
        {
            "id": job.id,
            "next_run": job.next_run_time.strftime("%Y-%m-%d %H:%M %Z") if job.next_run_time else "Paused",
            "trigger": str(job.trigger),
        }
        for job in _scheduler.get_jobs()
    ]
