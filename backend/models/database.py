"""SQLAlchemy async models. Works with SQLite (default) or PostgreSQL."""
import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Integer, JSON, String,
    Text, Enum as SAEnum, func, text,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from config import settings

engine = create_async_engine(settings.DATABASE_URL, echo=False, future=True)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class BookingStatus(enum.Enum):
    HELD = "held"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    RESCHEDULED = "rescheduled"
    EXPIRED = "expired"
    PAYMENT_PENDING = "payment_pending"


class AuditAction(enum.Enum):
    SLOT_SEARCHED = "slot_searched"
    SLOT_HELD = "slot_held"
    SLOT_RELEASED = "slot_released"
    OTP_SENT = "otp_sent"
    OTP_VERIFIED = "otp_verified"
    OTP_FAILED = "otp_failed"
    CONSENT_GIVEN = "consent_given"
    PAYMENT_INITIATED = "payment_initiated"
    PAYMENT_SUCCESS = "payment_success"
    PAYMENT_FAILED = "payment_failed"
    BOOKING_CONFIRMED = "booking_confirmed"
    BOOKING_CANCELLED = "booking_cancelled"
    BOOKING_RESCHEDULED = "booking_rescheduled"
    HANDOFF_TRIGGERED = "handoff_triggered"
    EMERGENCY_DETECTED = "emergency_detected"
    SYMPTOM_ROUTED = "symptom_routed"
    QUEUE_UPDATE_SENT = "queue_update_sent"
    FOLLOWUP_REMINDER_SENT = "followup_reminder_sent"


class Clinic(Base):
    __tablename__ = "clinics"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    logo_url = Column(String)
    primary_color = Column(String, default="#2563eb")
    greeting = Column(JSON, default=dict)
    refund_policy = Column(JSON, default=dict)
    integration_type = Column(String, default="mock_fhir")
    integration_config = Column(JSON, default=dict)
    timezone = Column(String, default="Asia/Kolkata")
    active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=func.now())


class Doctor(Base):
    __tablename__ = "doctors"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    clinic_id = Column(String, ForeignKey("clinics.id"), nullable=False)
    name = Column(String, nullable=False)
    specialization = Column(String)
    consultation_fee = Column(Float, default=500.0)
    slot_duration_minutes = Column(Integer, default=30)
    working_hours = Column(JSON, default=dict)
    active = Column(Boolean, default=True)


class Service(Base):
    __tablename__ = "services"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    clinic_id = Column(String, ForeignKey("clinics.id"), nullable=False)
    name = Column(String, nullable=False)
    name_hi = Column(String)
    name_kn = Column(String)
    duration_minutes = Column(Integer, default=30)
    fee = Column(Float, default=500.0)
    description = Column(Text)


class Holiday(Base):
    __tablename__ = "holidays"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    clinic_id = Column(String, ForeignKey("clinics.id"), nullable=False)
    doctor_id = Column(String, ForeignKey("doctors.id"), nullable=True)
    date = Column(DateTime, nullable=False)
    reason = Column(String)


class Patient(Base):
    __tablename__ = "patients"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    clinic_id = Column(String, ForeignKey("clinics.id"), nullable=False)
    name = Column(String, nullable=False)
    phone = Column(String, nullable=False)
    email = Column(String)
    date_of_birth = Column(DateTime)
    created_at = Column(DateTime, default=func.now())
    consent_given_at = Column(DateTime)


class Booking(Base):
    __tablename__ = "bookings"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    clinic_id = Column(String, ForeignKey("clinics.id"), nullable=False)
    patient_id = Column(String, ForeignKey("patients.id"), nullable=True)
    doctor_id = Column(String, ForeignKey("doctors.id"), nullable=False)
    service_id = Column(String, ForeignKey("services.id"), nullable=True)
    slot_start = Column(DateTime, nullable=False)
    slot_end = Column(DateTime, nullable=False)
    status = Column(SAEnum(BookingStatus), default=BookingStatus.HELD)
    amount = Column(Float)
    payment_id = Column(String)
    payment_order_id = Column(String)
    reference_code = Column(String, unique=True, nullable=True)
    held_at = Column(DateTime)
    confirmed_at = Column(DateTime)
    cancelled_at = Column(DateTime)
    cancellation_reason = Column(String)
    refund_amount = Column(Float)
    problem_description = Column(Text, nullable=True)
    session_id = Column(String)
    created_at = Column(DateTime, default=func.now())


class OTPRecord(Base):
    """Stores hashed OTP verification records (never plaintext OTP)."""
    __tablename__ = "otp_records"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(String, index=True, nullable=False)
    phone = Column(String, index=True, nullable=False)
    otp_hash = Column(String, nullable=False)
    otp_salt = Column(String, nullable=False)
    attempts = Column(Integer, default=0, nullable=False)
    max_attempts = Column(Integer, default=5, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    verified_at = Column(DateTime, nullable=True)
    invalidated = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=func.now())


class FAQ(Base):
    __tablename__ = "faqs"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    clinic_id = Column(String, ForeignKey("clinics.id"), nullable=False)
    question = Column(Text, nullable=False)
    answer = Column(Text, nullable=False)
    language = Column(String, default="en")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    clinic_id = Column(String, nullable=False)
    session_id = Column(String, nullable=False)
    action = Column(SAEnum(AuditAction), nullable=False)
    details = Column(JSON, default=dict)
    timestamp = Column(DateTime, default=func.now())


class Receipt(Base):
    """Stores unique payment receipt records generated after server-verified payments."""
    __tablename__ = "receipts"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    receipt_number = Column(String, unique=True, nullable=False, index=True)
    booking_id = Column(String, ForeignKey("bookings.id"), nullable=False, unique=True, index=True)
    booking_reference = Column(String, index=True, nullable=False)
    clinic_id = Column(String, ForeignKey("clinics.id"), nullable=False)
    patient_id = Column(String, ForeignKey("patients.id"), nullable=False)
    patient_name = Column(String, nullable=False)
    patient_phone = Column(String, index=True, nullable=False)
    doctor_name = Column(String, nullable=False)
    service_name = Column(String, nullable=False)
    appointment_time = Column(DateTime, nullable=False)
    amount = Column(Float, nullable=False)
    currency = Column(String, default="INR", nullable=False)
    payment_id = Column(String, nullable=False, index=True)
    payment_order_id = Column(String, nullable=True)
    payment_status = Column(String, default="Paid", nullable=False)
    payment_date = Column(DateTime, default=func.now(), nullable=False)
    pdf_filename = Column(String, nullable=True)
    created_at = Column(DateTime, default=func.now(), nullable=False)


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Idempotent migration for existing SQLite/PostgreSQL databases.
        dialect = conn.dialect.name
        if dialect == "sqlite":
            cols = (await conn.execute(text("PRAGMA table_info(bookings)"))).fetchall()
            col_names = {row[1] for row in cols}
            if "problem_description" not in col_names:
                await conn.execute(text("ALTER TABLE bookings ADD COLUMN problem_description TEXT"))
        elif dialect == "postgresql":
            await conn.execute(text(
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS problem_description TEXT"
            ))
