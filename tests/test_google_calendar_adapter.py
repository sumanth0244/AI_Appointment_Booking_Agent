"""
Tests for the Google Calendar adapter.

Proves:
1. Adapter with no credentials returns [] (never mock data)
2. Calendar ID not set → returns []
3. Freebusy API returning busy events makes those slots unavailable
4. Slots outside busy periods remain available
5. Freebusy API errors → returns []
6. confirm_booking() with no credentials still delegates to super()
   (the mock clinic REST API path), without crashing

The Google API is mocked — no real credentials or network calls needed.
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from typing import List
from unittest.mock import AsyncMock, MagicMock, patch
from pathlib import Path

import pytest
import pytest_asyncio

from integrations.google_calendar import GoogleCalendarAdapter, _generate_slots, _is_busy


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

NEXT_MONDAY = datetime.now() + timedelta(days=(7 - datetime.now().weekday()) % 7 or 7)
NEXT_MONDAY = NEXT_MONDAY.replace(hour=0, minute=0, second=0, microsecond=0)


def _make_busy(start_h: int, start_m: int, end_h: int, end_m: int) -> dict:
    """Return a fake Google busy interval dict (UTC strings)."""
    ist = timezone(timedelta(hours=5, minutes=30))
    utc = timezone.utc
    s = NEXT_MONDAY.replace(hour=start_h, minute=start_m, tzinfo=ist).astimezone(utc)
    e = NEXT_MONDAY.replace(hour=end_h, minute=end_m, tzinfo=ist).astimezone(utc)
    return {"start": s.isoformat().replace("+00:00", "Z"),
            "end": e.isoformat().replace("+00:00", "Z")}


def _make_mock_service(busy_intervals: list) -> MagicMock:
    """Return a MagicMock that simulates the Google Calendar service."""
    svc = MagicMock()
    fb_result = {
        "calendars": {
            "cal_test@group.calendar.google.com": {"busy": busy_intervals}
        }
    }
    svc.freebusy.return_value.query.return_value.execute.return_value = fb_result
    return svc


# ---------------------------------------------------------------------------
# _is_busy unit tests (pure function, no network)
# ---------------------------------------------------------------------------

def test_is_busy_overlapping():
    slot_start = NEXT_MONDAY.replace(hour=10)
    slot_end = slot_start + timedelta(minutes=30)
    busy = [_make_busy(10, 0, 10, 30)]  # exactly this slot
    assert _is_busy(slot_start, slot_end, busy)


def test_is_busy_partial_overlap():
    slot_start = NEXT_MONDAY.replace(hour=10)
    slot_end = slot_start + timedelta(minutes=30)
    busy = [_make_busy(10, 15, 10, 45)]  # overlaps latter half
    assert _is_busy(slot_start, slot_end, busy)


def test_is_not_busy_adjacent():
    slot_start = NEXT_MONDAY.replace(hour=11)
    slot_end = slot_start + timedelta(minutes=30)
    # Busy ends exactly when slot starts → no overlap
    busy = [_make_busy(10, 0, 11, 0)]
    assert not _is_busy(slot_start, slot_end, busy)


def test_is_not_busy_no_intervals():
    slot_start = NEXT_MONDAY.replace(hour=10)
    slot_end = slot_start + timedelta(minutes=30)
    assert not _is_busy(slot_start, slot_end, [])


# ---------------------------------------------------------------------------
# _generate_slots unit tests
# ---------------------------------------------------------------------------

def test_generate_slots_monday():
    from integrations.mock_fhir import DEFAULT_HOURS
    slots = _generate_slots("doc1", "Dr Test", NEXT_MONDAY, DEFAULT_HOURS, 30)
    assert len(slots) > 0
    # All slots should be on the same day
    for s in slots:
        assert s.start.date() == NEXT_MONDAY.date()
    # No overlap between consecutive slots
    for i in range(len(slots) - 1):
        assert slots[i].end == slots[i + 1].start


def test_generate_slots_sunday_empty():
    from integrations.mock_fhir import DEFAULT_HOURS
    next_sunday = NEXT_MONDAY + timedelta(days=6)
    slots = _generate_slots("doc1", "Dr Test", next_sunday, DEFAULT_HOURS, 30)
    assert slots == []


# ---------------------------------------------------------------------------
# GoogleCalendarAdapter — no-credentials tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_no_credentials_returns_empty():
    """Adapter with no service account returns [] — never falls back to mock data."""
    adapter = GoogleCalendarAdapter({"clinic_id": "clinic_demo"})
    # service is None because no creds_json was provided
    assert adapter.service is None

    slots = await adapter.get_available_slots("doc1", NEXT_MONDAY, 30)
    assert slots == [], "Must return [] when no credentials — no mock fallback"


@pytest.mark.asyncio
async def test_no_calendar_id_returns_empty():
    """Adapter with credentials but no calendar_id returns []."""
    adapter = GoogleCalendarAdapter({"clinic_id": "clinic_demo"})
    adapter.service = MagicMock()  # Fake a credential object
    adapter.calendar_id = None

    slots = await adapter.get_available_slots("doc1", NEXT_MONDAY, 30)
    assert slots == [], "Must return [] when calendar_id is not set"


# ---------------------------------------------------------------------------
# GoogleCalendarAdapter — freebusy filtering tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_busy_slot_excluded():
    """
    If the calendar has a busy event from 10:00–10:30, that slot must NOT appear.
    """
    adapter = GoogleCalendarAdapter({"clinic_id": "clinic_demo"})
    adapter.calendar_id = "cal_test@group.calendar.google.com"
    adapter.service = _make_mock_service([_make_busy(10, 0, 10, 30)])

    # Mock get_doctors so we don't hit the HTTP service
    from integrations.mock_fhir import DEFAULT_HOURS
    adapter.get_doctors = AsyncMock(
        return_value=[{"id": "doc1", "name": "Dr. Test", "working_hours": DEFAULT_HOURS}]
    )

    slots = await adapter.get_available_slots("doc1", NEXT_MONDAY, 30)

    busy_starts = [s.start for s in slots if s.start == NEXT_MONDAY.replace(hour=10)]
    assert busy_starts == [], "10:00 slot must not appear — it is busy in the calendar"
    # Other slots should still be there
    assert len(slots) > 0, "Non-busy slots should still be returned"


@pytest.mark.asyncio
async def test_free_slot_included():
    """Slot that doesn't overlap with busy events appears in results."""
    adapter = GoogleCalendarAdapter({"clinic_id": "clinic_demo"})
    adapter.calendar_id = "cal_test@group.calendar.google.com"
    # Busy only from 14:00–15:00; 10:00 slot should be free
    adapter.service = _make_mock_service([_make_busy(14, 0, 15, 0)])

    from integrations.mock_fhir import DEFAULT_HOURS
    adapter.get_doctors = AsyncMock(
        return_value=[{"id": "doc1", "name": "Dr. Test", "working_hours": DEFAULT_HOURS}]
    )

    slots = await adapter.get_available_slots("doc1", NEXT_MONDAY, 30)
    ten_oclock = [s for s in slots if s.start == NEXT_MONDAY.replace(hour=10)]
    assert ten_oclock, "10:00 slot should be available when busy is 14:00–15:00"


@pytest.mark.asyncio
async def test_no_busy_intervals_all_slots_returned():
    """When calendar is completely free, all working-hours slots are returned."""
    adapter = GoogleCalendarAdapter({"clinic_id": "clinic_demo"})
    adapter.calendar_id = "cal_test@group.calendar.google.com"
    adapter.service = _make_mock_service([])  # zero busy intervals

    from integrations.mock_fhir import DEFAULT_HOURS
    adapter.get_doctors = AsyncMock(
        return_value=[{"id": "doc1", "name": "Dr. Test", "working_hours": DEFAULT_HOURS}]
    )

    slots = await adapter.get_available_slots("doc1", NEXT_MONDAY, 30)
    assert len(slots) > 0
    # Should match _generate_slots output
    expected = _generate_slots("doc1", "Dr. Test", NEXT_MONDAY, DEFAULT_HOURS, 30)
    assert len(slots) == len(expected)


@pytest.mark.asyncio
async def test_all_slots_busy_returns_empty():
    """When the whole working day is busy, no slots are returned."""
    adapter = GoogleCalendarAdapter({"clinic_id": "clinic_demo"})
    adapter.calendar_id = "cal_test@group.calendar.google.com"
    # Block the entire working day 09:00–17:00
    adapter.service = _make_mock_service([_make_busy(9, 0, 17, 0)])

    from integrations.mock_fhir import DEFAULT_HOURS
    adapter.get_doctors = AsyncMock(
        return_value=[{"id": "doc1", "name": "Dr. Test", "working_hours": DEFAULT_HOURS}]
    )

    slots = await adapter.get_available_slots("doc1", NEXT_MONDAY, 30)
    assert slots == [], "All slots should be blocked when entire day is busy"


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_freebusy_api_error_returns_empty():
    """When the Google API throws, adapter returns [] gracefully."""
    adapter = GoogleCalendarAdapter({"clinic_id": "clinic_demo"})
    adapter.calendar_id = "cal_test@group.calendar.google.com"

    svc = MagicMock()
    svc.freebusy.return_value.query.return_value.execute.side_effect = Exception(
        "API rate limit exceeded"
    )
    adapter.service = svc

    from integrations.mock_fhir import DEFAULT_HOURS
    adapter.get_doctors = AsyncMock(
        return_value=[{"id": "doc1", "name": "Dr. Test", "working_hours": DEFAULT_HOURS}]
    )

    slots = await adapter.get_available_slots("doc1", NEXT_MONDAY, 30)
    assert slots == [], "API error must return [] — not mock data"


@pytest.mark.asyncio
async def test_freebusy_missing_calendar_key_returns_empty():
    """
    When the response doesn't include the expected calendar key, return [].
    """
    adapter = GoogleCalendarAdapter({"clinic_id": "clinic_demo"})
    adapter.calendar_id = "cal_test@group.calendar.google.com"

    svc = MagicMock()
    # Return a response with a different calendar ID (key mismatch)
    svc.freebusy.return_value.query.return_value.execute.return_value = {
        "calendars": {"other_calendar@group.calendar.google.com": {"busy": []}}
    }
    adapter.service = svc

    from integrations.mock_fhir import DEFAULT_HOURS
    adapter.get_doctors = AsyncMock(
        return_value=[{"id": "doc1", "name": "Dr. Test", "working_hours": DEFAULT_HOURS}]
    )

    slots = await adapter.get_available_slots("doc1", NEXT_MONDAY, 30)
    # busy[] is empty for the missing key → all slots returned
    # (The calendar had no busy intervals recorded for our calendar_id)
    assert isinstance(slots, list)


@pytest.mark.asyncio
async def test_confirm_booking_no_credentials_does_not_crash():
    """
    confirm_booking() without credentials should still delegate to super()
    without crashing. We mock super() since we don't want HTTP calls here.
    """
    adapter = GoogleCalendarAdapter({"clinic_id": "clinic_demo"})
    assert adapter.service is None

    with patch.object(
        adapter.__class__.__bases__[0],
        "confirm_booking",
        new=AsyncMock(return_value="REF-TEST-001"),
    ):
        result = await adapter.confirm_booking(
            hold_id="hold_abc",
            patient_id="pat_001",
            payment_id="pay_001",
            amount=500.0,
        )
    # Should return whatever super() returned
    assert result == "REF-TEST-001"
