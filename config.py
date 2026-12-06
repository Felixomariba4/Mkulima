import os
from dotenv import load_dotenv

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def _resolve_database_url() -> str:
    raw = os.getenv("DATABASE_URL", "").strip()
    if not raw:
        return f"sqlite:///{os.path.join(BASE_DIR, 'mkulima_sacco.db')}"
    if raw.startswith("postgres://"):
        return raw.replace("postgres://", "postgresql+psycopg2://", 1)
    if raw.startswith("sqlite:///") and not raw.startswith("sqlite:////") and not (
        len(raw) > 12 and raw[11] == ":"
    ):
        rel = raw.replace("sqlite:///", "", 1)
        return f"sqlite:///{os.path.join(BASE_DIR, rel)}"
    return raw


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-replace-in-production-ktda-sacco-2026")
    SQLALCHEMY_DATABASE_URI = _resolve_database_url()
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Organization
    FACTORY_NAME = os.getenv("FACTORY_NAME", "KTDA Kangaita Factory")
    SACCO_NAME = os.getenv("SACCO_NAME", "Kangaita Tea SACCO")
    USSD_SERVICE_CODE = os.getenv("USSD_SERVICE_CODE", "*384*4582#")
    TIMEZONE = os.getenv("TIMEZONE", "Africa/Nairobi")

    # Africa's Talking
    AT_MODE = os.getenv("AT_MODE", "mock").lower()
    AT_USERNAME = os.getenv("AT_USERNAME", "sandbox")
    AT_API_KEY = os.getenv("AT_API_KEY", "")
    AT_SENDER_ID = os.getenv("AT_SENDER_ID", "KTDA_SACCO")

    # Safaricom M-Pesa Daraja
    MPESA_MODE = os.getenv("MPESA_MODE", "mock").lower()
    MPESA_CONSUMER_KEY = os.getenv("MPESA_CONSUMER_KEY", "")
    MPESA_CONSUMER_SECRET = os.getenv("MPESA_CONSUMER_SECRET", "")
    MPESA_SHORTCODE = os.getenv("MPESA_SHORTCODE", "174379")
    MPESA_PASSKEY = os.getenv("MPESA_PASSKEY", "")
    MPESA_B2C_SHORTCODE = os.getenv("MPESA_B2C_SHORTCODE", "600986")
    MPESA_INITIATOR_NAME = os.getenv("MPESA_INITIATOR_NAME", "testapi")
    MPESA_SECURITY_CREDENTIAL = os.getenv("MPESA_SECURITY_CREDENTIAL", "")
    MPESA_CALLBACK_BASE_URL = os.getenv("MPESA_CALLBACK_BASE_URL", "http://127.0.0.1:5000")

    # Scheduler
    SCHEDULER_ENABLED = os.getenv("SCHEDULER_ENABLED", "true").lower() == "true"
    HOLIDAY_CHECK_HOUR = int(os.getenv("HOLIDAY_CHECK_HOUR", "7"))
    HOLIDAY_CHECK_MINUTE = int(os.getenv("HOLIDAY_CHECK_MINUTE", "0"))
