"""Concurrency tests: atomic slot locking must prevent double-booking under
simultaneous holds. This is the core correctness guarantee of the system."""
import asyncio
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from models.database import Doctor, async_session


async def _first_doctor(clinic_id):
    async with async_session() as s:
        res = await s.execute(
            select(Doctor).where(Doctor.clinic_id == clinic_id, Doctor.active == True)  # noqa: E712
        )
        return res.scalars().first()


def _next_weekday(days_ahead=5):
    d = datetime.now() + timedelta(days=days_ahead)
    while d.weekday() >= 6:
        d += timedelta(days=1)
    return d.replace(hour=0, minute=0, second=0, microsecond=0)


@pytest.mark.asyncio
async def test_concurrent_holds_only_one_wins(clinic_id, adapter):
    """Fire N simultaneous holds for the same slot; exactly one must succeed."""
    doc = await _first_doctor(clinic_id)
    slots = await adapter.get_available_slots(doc.id, _next_weekday(5), 30)
    assert slots
    slot = slots[0]

    async def attempt(i):
        return await adapter.hold_slot(
            doc.id, slot.start, slot.end, f"race-{i}", 300
        )

    results = await asyncio.gather(*[attempt(i) for i in range(10)])
    winners = [r for r in results if r is not None]
    assert len(winners) == 1, f"expected exactly 1 winner, got {len(winners)}"


@pytest.mark.asyncio
async def test_concurrent_distinct_slots_all_win(clinic_id, adapter):
    """Holds on different slots must not block each other."""
    doc = await _first_doctor(clinic_id)
    slots = await adapter.get_available_slots(doc.id, _next_weekday(6), 30)
    assert len(slots) >= 3
    picks = slots[:3]

    async def attempt(i, s):
        return await adapter.hold_slot(doc.id, s.start, s.end, f"dist-{i}", 300)

    results = await asyncio.gather(*[attempt(i, s) for i, s in enumerate(picks)])
    assert all(r is not None for r in results), "distinct slots should all be holdable"
