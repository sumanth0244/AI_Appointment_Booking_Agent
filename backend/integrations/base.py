from abc import ABC, abstractmethod
from datetime import datetime
from typing import List, Optional

from models.schemas import SlotSchema


class BookingInterface(ABC):
    """Common Booking Interface. The agent calls ONLY these methods and
    never writes to the database directly."""

    @abstractmethod
    async def get_available_slots(self, doctor_id: str, date: datetime,
                                  service_duration_minutes: int = 30) -> List[SlotSchema]:
        ...

    @abstractmethod
    async def hold_slot(self, doctor_id: str, slot_start: datetime,
                        slot_end: datetime, session_id: str,
                        hold_seconds: int = 300) -> Optional[str]:
        ...

    @abstractmethod
    async def release_slot(self, hold_id: str) -> bool:
        ...

    @abstractmethod
    async def confirm_booking(self, hold_id: str, patient_id: str,
                              payment_id: str, amount: float,
                              service_id: Optional[str] = None,
                              problem_description: Optional[str] = None) -> Optional[str]:
        ...

    @abstractmethod
    async def find_patient(self, phone: str, clinic_id: str) -> Optional[dict]:
        ...

    @abstractmethod
    async def create_patient(self, clinic_id: str, name: str, phone: str,
                             email: Optional[str] = None,
                             dob: Optional[datetime] = None) -> str:
        ...

    @abstractmethod
    async def cancel_booking(self, booking_reference: str, reason: str = "") -> dict:
        ...

    @abstractmethod
    async def reschedule_booking(self, booking_reference: str,
                                 new_slot_start: datetime,
                                 new_slot_end: datetime) -> Optional[str]:
        ...
