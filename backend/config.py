"""Application configuration. All values have safe defaults so the app
runs out-of-the-box with SQLite + in-memory locks + mock payments."""
from pathlib import Path
from typing import Optional
from pydantic_settings import BaseSettings

_BACKEND_DIR = Path(__file__).resolve().parent
_PROJECT_DIR = _BACKEND_DIR.parent


class Settings(BaseSettings):
    # Database -- SQLite by default so `uvicorn main:app` just works.
    DATABASE_URL: str = "sqlite+aiosqlite:///./foxwel.db"
    REDIS_URL: str = ""  # empty => in-memory lock manager

    # AI (optional). If empty, a deterministic booking engine is used.
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4o"
    USE_LLM: bool = False

    # OTP Provider Configuration (supports both Zapier Webhook & Direct Twilio API)
    ZAPIER_OTP_WEBHOOK_URL: str = ""
    OTP_WEBHOOK_TIMEOUT_SECONDS: float = 10.0

    # Direct Twilio API (Twilio Verify or Twilio Programmable Messaging)
    TWILIO_ACCOUNT_SID: Optional[str] = None
    TWILIO_AUTH_TOKEN: Optional[str] = None
    TWILIO_PHONE: Optional[str] = None          # Twilio phone number e.g. +1234567890
    TWILIO_PHONE_NUMBER: Optional[str] = None   # Alias for TWILIO_PHONE
    TWILIO_VERIFY_SERVICE_SID: Optional[str] = None  # If set, uses Twilio Verify API (VAxxxxxxxx)

    # OTP Policies (used with Programmable Messaging, Zapier, and session rate limits)
    OTP_EXPIRY_SECONDS: int = 300
    OTP_MAX_ATTEMPTS: int = 5
    OTP_RESEND_COOLDOWN_SECONDS: int = 60
    OTP_MAX_SENDS_PER_HOUR: int = 5
    OTP_HASH_SECRET: str = ""

    # Payment
    RAZORPAY_KEY_ID: str = ""
    RAZORPAY_KEY_SECRET: str = ""
    PAYMENT_MOCK_MODE: bool = True
    PAYMENT_TIMEOUT_SECONDS: int = 600

    # Slot hold
    SLOT_HOLD_SECONDS: int = 300

    # Standalone Mock Clinic REST Service
    MOCK_CLINIC_SERVICE_URL: str = "http://127.0.0.1:8002"
    MOCK_CLINIC_TIMEOUT_SECONDS: float = 10.0

    # Google Calendar (optional)
    GOOGLE_CALENDAR_ID: Optional[str] = None
    GOOGLE_SERVICE_ACCOUNT_JSON: Optional[str] = None

    # Notifications
    WHATSAPP_API_KEY: Optional[str] = None

    # Demo clinic
    DEMO_CLINIC_ID: str = "clinic_demo"

    class Config:
        env_file = (
            str(_PROJECT_DIR / ".env"),
            str(_BACKEND_DIR / ".env"),
            ".env",
        )
        extra = "ignore"


settings = Settings()

# Auto-disable LLM if key looks like a placeholder
if settings.OPENAI_API_KEY and not settings.OPENAI_API_KEY.startswith("sk-"):
    settings.USE_LLM = False
if not settings.OPENAI_API_KEY:
    settings.USE_LLM = False
