"""Standalone Mock Clinic Database layer.
Stores services, doctors, holidays, holds, bookings, and patients independently of Foxwel.
"""
import enum
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Integer, JSON, String,
    Text, Enum as SAEnum, and_, func, or_, select,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

import os
DB_PATH = Path(__file__).resolve().parent / "mock_clinic.db"
DATABASE_URL = os.environ.get("MOCK_CLINIC_DATABASE_URL") or f"sqlite+aiosqlite:///{DB_PATH}"

engine = create_async_engine(DATABASE_URL, echo=False, future=True)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class ClinicBookingStatus(enum.Enum):
    HELD = "held"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    EXPIRED = "expired"


class ClinicService(Base):
    __tablename__ = "clinic_services"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    duration_minutes = Column(Integer, default=30)
    fee = Column(Float, default=500.0)
    description = Column(Text)


class ClinicDoctor(Base):
    __tablename__ = "clinic_doctors"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    specialization = Column(String, default="General Medicine")
    consultation_fee = Column(Float, default=500.0)
    slot_duration_minutes = Column(Integer, default=30)
    working_hours = Column(JSON, default=dict)
    active = Column(Boolean, default=True)


class ClinicHoliday(Base):
    __tablename__ = "clinic_holidays"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    date = Column(DateTime, nullable=False)
    doctor_id = Column(String, ForeignKey("clinic_doctors.id"), nullable=True)
    reason = Column(String)


class ClinicSlotHold(Base):
    __tablename__ = "clinic_slot_holds"
    id = Column(String, primary_key=True, default=lambda: f"hold_{uuid.uuid4().hex[:12]}")
    doctor_id = Column(String, ForeignKey("clinic_doctors.id"), nullable=False)
    slot_start = Column(DateTime, nullable=False)
    slot_end = Column(DateTime, nullable=False)
    session_id = Column(String, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=func.now())


class ClinicPatient(Base):
    __tablename__ = "clinic_patients"
    id = Column(String, primary_key=True, default=lambda: f"pat_{uuid.uuid4().hex[:8]}")
    name = Column(String, nullable=False)
    phone = Column(String, index=True, nullable=False)
    email = Column(String, nullable=True)
    created_at = Column(DateTime, default=func.now())


class ClinicAppointment(Base):
    __tablename__ = "clinic_appointments"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    reference = Column(String, unique=True, index=True, nullable=False)
    doctor_id = Column(String, ForeignKey("clinic_doctors.id"), nullable=False)
    service_id = Column(String, ForeignKey("clinic_services.id"), nullable=True)
    patient_id = Column(String, ForeignKey("clinic_patients.id"), nullable=True)
    patient_name = Column(String, nullable=False)
    patient_phone = Column(String, nullable=False)
    slot_start = Column(DateTime, nullable=False)
    slot_end = Column(DateTime, nullable=False)
    status = Column(SAEnum(ClinicBookingStatus), default=ClinicBookingStatus.CONFIRMED)
    amount = Column(Float, default=0.0)
    payment_id = Column(String, nullable=True)
    problem_description = Column(Text, nullable=True)
    cancellation_reason = Column(String, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)
    refund_amount = Column(Float, default=0.0)
    created_at = Column(DateTime, default=func.now())


async def init_mock_clinic_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
