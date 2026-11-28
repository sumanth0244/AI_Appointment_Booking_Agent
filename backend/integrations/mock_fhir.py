"""Mock clinic connector calling the standalone Mock Clinic REST API over HTTP.
Does NOT directly access Foxwel's database for clinic availability or bookings.
All services, doctors, slots, holds, bookings, and cancellations are managed
through the independent mock clinic service.
"""
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx

from config import settings
from integrations.base import BookingInterface
from models.schemas import SlotSchema

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

DEFAULT_HOURS = {
    "mon": {"start": "09:00", "end": "17:00"},
    "tue": {"start": "09:00", "end": "17:00"},
    "wed": {"start": "09:00", "end": "17:00"},
    "thu": {"start": "09:00", "end": "17:00"},
    "fri": {"start": "09:00", "end": "17:00"},
    "sat": {"start": "09:00", "end": "13:00"},
}


class MockFHIRAdapter(BookingInterface):
    """Adapter connecting Foxwel to the standalone Mock Clinic REST service over HTTP."""

    def __init__(self, clinic_config: dict):
        self.clinic_id = clinic_config.get("clinic_id") or "clinic_demo"
        self.base_url = (
            clinic_config.get("mock_clinic_url")
            or settings.MOCK_CLINIC_SERVICE_URL
        ).rstrip("/")
        self.timeout = float(getattr(settings, "MOCK_CLINIC_TIMEOUT_SECONDS", 10.0))
        self.last_error: Optional[str] = None

    def _client(self) -> httpx.AsyncClient:
        import os
        if os.environ.get("MOCK_CLINIC_INPROCESS") == "1" or self.base_url in ("inprocess", "http://testserver"):
            from httpx import ASGITransport
            from mock_clinic_service.main import app as mock_clinic_app
            return httpx.AsyncClient(transport=ASGITransport(app=mock_clinic_app), base_url="http://testserver")
        return httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout)

    async def get_services(self) -> List[Dict[str, Any]]:
        """Fetch hospital services from the mock clinic REST service."""
        try:
            async with self._client() as client:
                resp = await client.get("/api/v1/clinic/services")
                if resp.status_code == 200:
                    return resp.json()
        except Exception as exc:
            print(f"[mock_fhir] get_services failed: {exc}")
        return []

    async def get_doctors(self) -> List[Dict[str, Any]]:
        """Fetch active doctors from the mock clinic REST service."""
        try:
            async with self._client() as client:
                resp = await client.get("/api/v1/clinic/doctors")
                if resp.status_code == 200:
                    return resp.json()
        except Exception as exc:
            print(f"[mock_fhir] get_doctors failed: {exc}")
        return []

    async def get_available_slots(self, doctor_id: str, date: datetime,
                                  service_duration_minutes: int = 30) -> List[SlotSchema]:
        """Fetch available slots from the mock clinic REST service."""
        date_str = date.strftime("%Y-%m-%d")
        self.last_error = None
        try:
            async with self._client() as client:
                resp = await client.get(
                    "/api/v1/clinic/slots",
                    params={
                        "doctor_id": doctor_id,
                        "date": date_str,
                        "duration_minutes": service_duration_minutes,
                    },
                )
                if resp.status_code != 200:
                    self.last_error = f"Mock clinic service returned status {resp.status_code}: {resp.text}"
                    print(f"[mock_fhir] get_available_slots error: {self.last_error}")
                    return []
                self.last_error = None
                data = resp.json()
                slots: List[SlotSchema] = []
                for item in data:
                    slots.append(
                        SlotSchema(
                            id=item["id"],
                            doctor_id=item["doctor_id"],
                            doctor_name=item.get("doctor_name", "Doctor"),
                            start=datetime.fromisoformat(item["start"]),
                            end=datetime.fromisoformat(item["end"]),
                            label=item.get("label", ""),
                            available=item.get("available", True),
                        )
                    )
                return slots
        except Exception as exc:
            self.last_error = f"Mock clinic service connection error: {exc}"
            print(f"[mock_fhir] get_available_slots failed: {exc}")
            return []

    async def hold_slot(self, doctor_id: str, slot_start: datetime,
                        slot_end: datetime, session_id: str,
                        hold_seconds: int = 300) -> Optional[str]:
        """Request a slot hold on the standalone mock clinic service."""
        try:
            async with self._client() as client:
                resp = await client.post(
                    "/api/v1/clinic/holds",
                    json={
                        "doctor_id": doctor_id,
                        "slot_start": slot_start.isoformat(),
                        "slot_end": slot_end.isoformat(),
                        "session_id": session_id,
                        "hold_seconds": hold_seconds,
                    },
                )
                if resp.status_code in (200, 201):
                    data = resp.json()
                    return data.get("hold_id")
                # 409 Conflict (slot already held or booked) or other errors
                return None
        except Exception as exc:
            print(f"[mock_fhir] hold_slot failed: {exc}")
            return None

    async def release_slot(self, hold_id: str) -> bool:
        """Release a slot hold on the mock clinic service."""
        if not hold_id:
            return False
        try:
            async with self._client() as client:
                resp = await client.delete(f"/api/v1/clinic/holds/{hold_id}")
                return resp.status_code == 200
        except Exception as exc:
            print(f"[mock_fhir] release_slot failed: {exc}")
            return False

    async def confirm_booking(self, hold_id: str, patient_id: str,
                              payment_id: str, amount: float,
                              service_id: Optional[str] = None,
                              problem_description: Optional[str] = None,
                              patient_name: Optional[str] = None,
                              patient_phone: Optional[str] = None) -> Optional[str]:
        """Confirm booking on the standalone mock clinic REST service."""
        # Retrieve patient information if not passed directly
        p_name = patient_name or "Patient"
        p_phone = patient_phone or ""

        if (not patient_name or not patient_phone) and patient_id:
            # Query patient from clinic or Foxwel database fallback
            from models.database import Patient, async_session
            try:
                async with async_session() as s:
                    p = await s.get(Patient, patient_id)
                    if p:
                        p_name = p.name
                        p_phone = p.phone
            except Exception:
                pass

        async with self._client() as client:
            resp = await client.post(
                "/api/v1/clinic/bookings",
                json={
                    "hold_id": hold_id,
                    "patient_id": patient_id,
                    "patient_name": p_name,
                    "patient_phone": p_phone,
                    "service_id": service_id,
                    "payment_id": payment_id,
                    "amount": float(amount or 0.0),
                    "problem_description": problem_description,
                },
            )
            if resp.status_code in (200, 201):
                data = resp.json()
                ref = data.get("reference")
                # Also record confirmed booking in Foxwel database for local admin views
                try:
                    from models.database import Booking, BookingStatus, async_session
                    async with async_session() as s:
                        fb = Booking(
                            id=hold_id,
                            clinic_id=self.clinic_id,
                            patient_id=patient_id,
                            doctor_id=data.get("doctor_id", "doc"),
                            service_id=service_id,
                            slot_start=datetime.fromisoformat(data["slot_start"]),
                            slot_end=datetime.fromisoformat(data["slot_end"]),
                            status=BookingStatus.CONFIRMED,
                            amount=float(amount or 0.0),
                            payment_id=payment_id,
                            reference_code=ref,
                            problem_description=problem_description,
                            confirmed_at=datetime.now(),
                        )
                        s.add(fb)
                        await s.commit()
                except Exception:
                    pass
                return ref
            # 409 Conflict or 400 Expired
            return None

    async def find_patient(self, phone: str, clinic_id: str) -> Optional[dict]:
        """Find patient by phone number via the mock clinic service."""
        async with self._client() as client:
            resp = await client.get("/api/v1/clinic/patients", params={"phone": phone})
            if resp.status_code == 200 and resp.json():
                return resp.json()

        # Fallback to local Foxwel database if not in mock clinic
        from sqlalchemy import and_, select
        from models.database import Patient, async_session
        try:
            async with async_session() as s:
                res = await s.execute(
                    select(Patient).where(
                        and_(Patient.phone == phone, Patient.clinic_id == clinic_id)
                    )
                )
                p = res.scalar_one_or_none()
                if p:
                    return {"id": p.id, "name": p.name, "phone": p.phone, "email": p.email}
        except Exception:
            pass
        return None

    async def create_patient(self, clinic_id: str, name: str, phone: str,
                             email: Optional[str] = None,
                             dob: Optional[datetime] = None) -> str:
        """Register patient on the mock clinic service."""
        async with self._client() as client:
            resp = await client.post(
                "/api/v1/clinic/patients",
                json={"name": name, "phone": phone, "email": email},
            )
            if resp.status_code in (200, 201):
                p_data = resp.json()
                pid = p_data.get("id")
                # Also store in Foxwel DB for local relations
                try:
                    from models.database import Patient, async_session
                    async with async_session() as s:
                        lp = Patient(
                            id=pid,
                            clinic_id=clinic_id,
                            name=name,
                            phone=phone,
                            email=email,
                            date_of_birth=dob,
                            consent_given_at=datetime.now(),
                        )
                        s.add(lp)
                        await s.commit()
                except Exception:
                    pass
                return pid

        # Fallback local create if mock service unreachable
        import uuid
        pid = f"pat_{uuid.uuid4().hex[:8]}"
        from models.database import Patient, async_session
        async with async_session() as s:
            lp = Patient(
                id=pid,
                clinic_id=clinic_id,
                name=name,
                phone=phone,
                email=email,
                date_of_birth=dob,
                consent_given_at=datetime.now(),
            )
            s.add(lp)
            await s.commit()
        return pid

    async def cancel_booking(self, booking_reference: str, reason: str = "") -> dict:
        """Cancel appointment through the mock clinic REST service."""
        async with self._client() as client:
            resp = await client.post(
                f"/api/v1/clinic/bookings/{booking_reference}/cancel",
                json={"reason": reason or "patient_request"},
            )
            if resp.status_code == 200:
                data = resp.json()
                # Update Foxwel local DB if present
                try:
                    from sqlalchemy import select
                    from models.database import Booking, BookingStatus, async_session
                    async with async_session() as s:
                        res = await s.execute(
                            select(Booking).where(Booking.reference_code == booking_reference)
                        )
                        b = res.scalar_one_or_none()
                        if b:
                            b.status = BookingStatus.CANCELLED
                            b.cancelled_at = datetime.now()
                            b.cancellation_reason = reason
                            b.refund_amount = data.get("refund_amount", 0.0)
                            await s.commit()
                except Exception as exc:
                    print(f"[mock_fhir] local booking cancel sync error: {exc}")
                return {
                    "success": True,
                    "refund_amount": data.get("refund_amount", 0.0),
                    "refund_percent": data.get("refund_percent", 100),
                    "message": data.get("message", "Cancelled."),
                }
            elif resp.status_code == 404:
                return {"success": False, "message": "Booking not found in clinic system."}
            else:
                err_detail = resp.json().get("detail", "Cancellation failed.") if resp.headers.get("content-type") == "application/json" else "Cancellation failed."
                return {"success": False, "message": err_detail}

    async def reschedule_booking(self, booking_reference: str,
                                 new_slot_start: datetime,
                                 new_slot_end: datetime) -> Optional[str]:
        """Reschedule appointment via the mock clinic REST service."""
        async with self._client() as client:
            resp = await client.post(
                f"/api/v1/clinic/bookings/{booking_reference}/reschedule",
                json={
                    "new_slot_start": new_slot_start.isoformat(),
                    "new_slot_end": new_slot_end.isoformat(),
                },
            )
            if resp.status_code == 200:
                return booking_reference
            return None
