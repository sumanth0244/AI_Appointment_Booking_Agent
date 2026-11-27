"""Pydantic schemas for the Standalone Mock Clinic REST API."""
from datetime import datetime
from typing import Dict, List, Optional
from pydantic import BaseModel, Field


class ServiceOut(BaseModel):
    id: str
    name: str
    duration_minutes: int
    fee: float
    description: Optional[str] = None


class DoctorOut(BaseModel):
    id: str
    name: str
    specialization: str
    consultation_fee: float
    slot_duration_minutes: int
    working_hours: Dict[str, dict]
    active: bool


class SlotOut(BaseModel):
    id: str
    doctor_id: str
    doctor_name: str
    start: datetime
    end: datetime
    label: str
    available: bool = True


class HoldCreate(BaseModel):
    doctor_id: str
    slot_start: datetime
    slot_end: datetime
    session_id: str
    hold_seconds: int = 300


class HoldResponse(BaseModel):
    success: bool
    hold_id: str
    expires_at: datetime
    doctor_id: str
    slot_start: datetime
    slot_end: datetime


class BookingCreate(BaseModel):
    hold_id: str
    patient_id: Optional[str] = None
    patient_name: str
    patient_phone: str
    service_id: Optional[str] = None
    payment_id: Optional[str] = None
    amount: float = 0.0
    problem_description: Optional[str] = None


class BookingOut(BaseModel):
    id: str
    reference: str
    doctor_id: str
    doctor_name: Optional[str] = None
    service_id: Optional[str] = None
    service_name: Optional[str] = None
    patient_name: str
    patient_phone: str
    slot_start: datetime
    slot_end: datetime
    status: str
    amount: float
    payment_id: Optional[str] = None
    created_at: Optional[datetime] = None


class CancelRequest(BaseModel):
    reason: Optional[str] = "patient_request"


class CancelResponse(BaseModel):
    success: bool
    reference: str
    status: str
    refund_amount: float
    refund_percent: int
    message: str


class RescheduleRequest(BaseModel):
    new_slot_start: datetime
    new_slot_end: datetime


class PatientCreate(BaseModel):
    name: str
    phone: str
    email: Optional[str] = None


class PatientOut(BaseModel):
    id: str
    name: str
    phone: str
    email: Optional[str] = None
