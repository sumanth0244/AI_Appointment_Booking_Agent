from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel


class SlotSchema(BaseModel):
    id: str
    doctor_id: str
    doctor_name: str
    start: datetime
    end: datetime
    label: str
    available: bool = True


class BookingRequest(BaseModel):
    clinic_id: str
    patient_id: str
    doctor_id: str
    service_id: Optional[str] = None
    slot_start: datetime
    slot_end: datetime


class PaymentInfo(BaseModel):
    service: str
    amount: float
    gateway: str = "Razorpay"
    gateway_key: str = ""
    order_id: str = ""
    phone: str = ""
    mock: bool = True


class BookingConfirmation(BaseModel):
    reference: str
    doctor: str
    date: str
    time: str
    service: str
    amount: float
    location: Optional[str] = None


class ClinicConfigResponse(BaseModel):
    name: str
    primaryColor: str
    logoUrl: Optional[str] = None
    greeting: dict
    services: List[dict] = []
    doctors: List[dict] = []
