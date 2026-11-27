"""End-to-end booking flow tests against the mock FHIR adapter."""
import pytest
from datetime import datetime, timedelta
from sqlalchemy import select

from models.database import Doctor, async_session


async def _first_doctor(clinic_id):
    async with async_session() as s:
        res = await s.execute(
            select(Doctor).where(Doctor.clinic_id == clinic_id, Doctor.active == True)  # noqa: E712
        )
        return res.scalars().first()


def _next_weekday(days_ahead=1):
    d = datetime.now() + timedelta(days=days_ahead)
    while d.weekday() >= 6:  # skip Sunday
        d += timedelta(days=1)
    return d.replace(hour=0, minute=0, second=0, microsecond=0)


@pytest.mark.asyncio
async def test_available_slots_returned(clinic_id, adapter):
    doc = await _first_doctor(clinic_id)
    assert doc is not None
    slots = await adapter.get_available_slots(doc.id, _next_weekday(1), 30)
    assert isinstance(slots, list)
    assert len(slots) > 0
    for s in slots:
        assert s.available is True
        assert s.doctor_id == doc.id


@pytest.mark.asyncio
async def test_hold_and_confirm_booking(clinic_id, adapter):
    doc = await _first_doctor(clinic_id)
    slots = await adapter.get_available_slots(doc.id, _next_weekday(2), 30)
    assert slots, "expected at least one slot"
    slot = slots[0]

    hold_id = await adapter.hold_slot(
        doc.id, slot.start, slot.end, session_id="test-session", hold_seconds=300
    )
    assert hold_id is not None

    patient_id = await adapter.create_patient(clinic_id, "Test Patient", "+919812345678")
    assert patient_id

    ref = await adapter.confirm_booking(
        hold_id, patient_id, payment_id="pay_test_123", amount=500.0
    )
    assert ref is not None
    assert ref.startswith("BK")


@pytest.mark.asyncio
async def test_cannot_hold_same_slot_twice(clinic_id, adapter):
    doc = await _first_doctor(clinic_id)
    slots = await adapter.get_available_slots(doc.id, _next_weekday(3), 30)
    assert slots
    slot = slots[0]

    first = await adapter.hold_slot(doc.id, slot.start, slot.end, "sess-a", 300)
    second = await adapter.hold_slot(doc.id, slot.start, slot.end, "sess-b", 300)
    assert first is not None
    assert second is None, "second hold on the same slot must fail"

    released = await adapter.release_slot(first)
    assert released is True
    third = await adapter.hold_slot(doc.id, slot.start, slot.end, "sess-c", 300)
    assert third is not None


@pytest.mark.asyncio
async def test_cancel_booking(clinic_id, adapter):
    doc = await _first_doctor(clinic_id)
    slots = await adapter.get_available_slots(doc.id, _next_weekday(4), 30)
    slot = slots[0]
    hold = await adapter.hold_slot(doc.id, slot.start, slot.end, "cancel-sess", 300)
    pid = await adapter.create_patient(clinic_id, "Cancel Me", "+919800000001")
    ref = await adapter.confirm_booking(hold, pid, "pay_cancel", 500.0)
    result = await adapter.cancel_booking(ref, reason="test")
    assert result.get("success") is True or result.get("ok") is True or result.get("status") in ("cancelled", "CANCELLED")
