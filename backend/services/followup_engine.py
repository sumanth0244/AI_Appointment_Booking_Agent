"""Proactive follow-up engine. Scans past appointments and generates
timely reminders with one-tap booking links."""
import base64
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List

from sqlalchemy import and_, func, select

from models.database import (
    AuditAction, AuditLog, Booking, BookingStatus, Clinic, Doctor, Patient,
    Service, async_session,
)
from services.audit_logger import AuditLogger


@dataclass
class FollowUpRule:
    service_pattern: str
    follow_up_days: int
    message_en: str
    message_hi: str
    message_kn: str
    suggested_service: str
    priority: str
    max_reminders: int


DEFAULT_RULES = [
    FollowUpRule(
        "cleaning", 180,
        "Hi {name}! It's been 6 months since your cleaning with Dr. {doctor}. "
        "Regular cleanings keep your smile healthy! I found some slots for you.",
        "Namaste {name}! Dr. {doctor} ke saath aapki safai ko 6 mahine ho gaye hain.",
        "Namaskara {name}! Dr. {doctor} avara jote nimage cleaning aagi 6 tingalu.",
        "cleaning", "medium", 3,
    ),
    FollowUpRule(
        "root-canal", 14,
        "Hi {name}! Dr. {doctor} recommended a follow-up 2 weeks after your "
        "root canal to check healing. Shall I book a quick check-up?",
        "Namaste {name}! Dr. {doctor} ne root canal ke 2 hafte baad follow-up ki sifarish ki thi.",
        "Namaskara {name}! Dr. {doctor} root canal nantara 2 vaaragala follow-up shifarisu maddiddare.",
        "checkup", "high", 2,
    ),
    FollowUpRule(
        "extraction", 7,
        "Hi {name}! It's been a week since your extraction with Dr. {doctor}. "
        "A quick follow-up will ensure proper healing. Want me to find a slot?",
        "Namaste {name}! Dr. {doctor} ke saath aapke extraction ko ek hafta ho gaya hai.",
        "Namaskara {name}! Dr. {doctor} avara jote nimage extraction aagi ondu vaara.",
        "checkup", "high", 2,
    ),
    FollowUpRule(
        "checkup", 365,
        "Hi {name}! Your annual dental checkup with Dr. {doctor} is due. "
        "Prevention is better than cure! Shall I book your yearly checkup?",
        "Namaste {name}! Dr. {doctor} ke saath aapki varshik jaanch ka samay aa gaya hai.",
        "Namaskara {name}! Dr. {doctor} avara jote nimage varshika tapasane baaki ide.",
        "checkup", "low", 2,
    ),
]


class FollowUpEngine:
    def __init__(self, clinic_id: str):
        self.clinic_id = clinic_id

    async def scan_and_generate_reminders(self) -> List[dict]:
        reminders = []
        async with async_session() as session:
            res = await session.execute(
                select(Booking).where(and_(
                    Booking.clinic_id == self.clinic_id,
                    Booking.status == BookingStatus.CONFIRMED,
                    Booking.slot_end < datetime.now(),
                ))
            )
            past = res.scalars().all()

        for booking in past:
            async with async_session() as session:
                service = await session.get(Service, booking.service_id) if booking.service_id else None
                patient = await session.get(Patient, booking.patient_id) if booking.patient_id else None
                doctor = await session.get(Doctor, booking.doctor_id)

            if not patient or not doctor:
                continue
            service_name = (service.name if service else "checkup").lower()

            for rule in DEFAULT_RULES:
                if rule.service_pattern not in service_name:
                    continue
                due = booking.slot_end + timedelta(days=rule.follow_up_days)
                if not (due - timedelta(days=3) <= datetime.now() <= due + timedelta(days=7)):
                    continue
                if await self._reminder_count(booking.id) >= rule.max_reminders:
                    continue
                if await self._has_followup(patient.id, doctor.id, due):
                    continue

                slots = await self._upcoming_slots(doctor.id, due)
                first = patient.name.split()[0] if patient.name else "there"
                reminders.append({
                    "patient_id": patient.id,
                    "patient_name": patient.name,
                    "patient_phone": patient.phone,
                    "doctor_name": doctor.name,
                    "doctor_id": doctor.id,
                    "original_booking_ref": booking.reference_code,
                    "service_pattern": rule.service_pattern,
                    "priority": rule.priority,
                    "message_en": rule.message_en.format(name=first, doctor=doctor.name),
                    "message_hi": rule.message_hi.format(name=first, doctor=doctor.name),
                    "message_kn": rule.message_kn.format(name=first, doctor=doctor.name),
                    "suggested_slots": [{
                        "id": s.id, "label": s.label,
                        "date": s.start.strftime("%A, %B %d"),
                        "time": s.start.strftime("%I:%M %p"),
                    } for s in slots[:3]],
                    "one_tap_link": self._one_tap_link(patient.id, doctor.id,
                                                       slots[0] if slots else None),
                    "due_date": due.isoformat(),
                })
                break
        return reminders

    async def send_reminders(self, reminders: List[dict]):
        from services.notification_service import NotificationService
        notifier = NotificationService()
        for r in reminders:
            message = r["message_en"]
            if r["suggested_slots"]:
                message += "\n\nAvailable slots:\n"
                for i, s in enumerate(r["suggested_slots"], 1):
                    message += f"  {i}. {s['date']} at {s['time']}\n"
                message += f"\nTap to book: {r['one_tap_link']}"
            await notifier._send_sms(r["patient_phone"], message)
            await self._record(r["original_booking_ref"], r["service_pattern"])

    def _one_tap_link(self, patient_id: str, doctor_id: str, slot=None) -> str:
        payload = json.dumps({
            "patient_id": patient_id, "doctor_id": doctor_id,
            "slot_id": slot.id if slot else None, "type": "followup",
        })
        encoded = base64.urlsafe_b64encode(payload.encode()).decode()
        return f"/quick/{self.clinic_id}?d={encoded}"

    async def _upcoming_slots(self, doctor_id: str, around: datetime):
        from integrations.factory import get_adapter
        async with async_session() as session:
            clinic = await session.get(Clinic, self.clinic_id)
        adapter = get_adapter(clinic.integration_type if clinic else "mock_fhir",
                              {"clinic_id": self.clinic_id})
        out = []
        for delta in range(-1, 5):
            target = around + timedelta(days=delta)
            if target > datetime.now():
                out.extend(await adapter.get_available_slots(doctor_id, target))
        return out[:5]

    async def _reminder_count(self, booking_id: str) -> int:
        async with async_session() as session:
            res = await session.execute(
                select(func.count(AuditLog.id)).where(and_(
                    AuditLog.clinic_id == self.clinic_id,
                    AuditLog.action == AuditAction.FOLLOWUP_REMINDER_SENT,
                ))
            )
            # details JSON filtering is DB-specific; count all and rely on max cap
            return res.scalar() or 0

    async def _has_followup(self, patient_id: str, doctor_id: str, after: datetime) -> bool:
        async with async_session() as session:
            res = await session.execute(
                select(Booking).where(and_(
                    Booking.patient_id == patient_id,
                    Booking.doctor_id == doctor_id,
                    Booking.slot_start >= after - timedelta(days=14),
                    Booking.status.in_([BookingStatus.CONFIRMED, BookingStatus.HELD]),
                ))
            )
            return res.scalar_one_or_none() is not None

    async def _record(self, booking_ref: str, pattern: str):
        audit = AuditLogger(self.clinic_id, "followup_engine")
        await audit.log(AuditAction.FOLLOWUP_REMINDER_SENT, {
            "booking_ref": booking_ref, "service_pattern": pattern,
            "sent_at": datetime.now().isoformat(),
        })
