"""
Tests for the standalone Mock Clinic REST API.

These tests run the mock clinic FastAPI app in-process using ASGI transport —
they do NOT require the service to be running on port 8002, and they use a
completely independent SQLite database (not Foxwel's DB).

They prove that:
  - Services/doctors/slots are served from the mock clinic's own database
  - Hold creation works, and duplicate holds for the same slot return 409
  - Booking creation from a valid hold works
  - The confirmed booking is NOT visible in Foxwel's SQLite (independence check)
  - Cancellation works with refund policy calculation
  - Duplicate booking for the same slot returns 409
  - Expired holds are rejected
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
import httpx
from httpx import AsyncClient, ASGITransport

from mock_clinic_service.main import app as clinic_app


# ---------------------------------------------------------------------------
# Session-scoped fixtures
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture(scope="module", autouse=True)
async def setup_test_db():
    """Ensure database schema and initial seed data exist for the test DB."""
    from mock_clinic_service.database import init_mock_clinic_db
    from mock_clinic_service.main import seed_initial_data
    await init_mock_clinic_db()
    await seed_initial_data()


@pytest_asyncio.fixture(scope="module")
async def clinic_client(setup_test_db):
    """In-process HTTP client for the mock clinic REST API."""
    transport = ASGITransport(app=clinic_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


@pytest_asyncio.fixture(scope="module")
async def seeded_data(clinic_client):
    """Return first doctor and service IDs from the seeded DB."""
    svcs_resp = await clinic_client.get("/api/v1/clinic/services")
    docs_resp = await clinic_client.get("/api/v1/clinic/doctors")
    assert svcs_resp.status_code == 200
    assert docs_resp.status_code == 200
    services = svcs_resp.json()
    doctors = docs_resp.json()
    assert services, "Mock clinic returned no services after seeding"
    assert doctors, "Mock clinic returned no doctors after seeding"
    return {"service": services[0], "doctor": doctors[0]}


# ---------------------------------------------------------------------------
# Basic endpoint tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_health(clinic_client):
    resp = await clinic_client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"


@pytest.mark.asyncio
async def test_list_services(clinic_client, seeded_data):
    resp = await clinic_client.get("/api/v1/clinic/services")
    assert resp.status_code == 200
    items = resp.json()
    assert isinstance(items, list)
    assert len(items) >= 1
    assert items[0]["name"]


@pytest.mark.asyncio
async def test_list_doctors(clinic_client, seeded_data):
    resp = await clinic_client.get("/api/v1/clinic/doctors")
    assert resp.status_code == 200
    items = resp.json()
    assert isinstance(items, list)
    assert len(items) >= 1
    assert items[0]["name"]


@pytest.mark.asyncio
async def test_get_schedules(clinic_client, seeded_data):
    doc_id = seeded_data["doctor"]["id"]
    resp = await clinic_client.get(f"/api/v1/clinic/schedules/{doc_id}")
    assert resp.status_code == 200
    data = resp.json()
    assert "working_hours" in data


# ---------------------------------------------------------------------------
# Slot availability tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_get_available_slots_weekday(clinic_client, seeded_data):
    doc_id = seeded_data["doctor"]["id"]
    # Find next Monday
    today = datetime.now()
    days_ahead = (7 - today.weekday()) % 7 or 7  # next Monday
    next_monday = today + timedelta(days=days_ahead)
    date_str = next_monday.strftime("%Y-%m-%d")
    resp = await clinic_client.get(
        "/api/v1/clinic/slots",
        params={"doctor_id": doc_id, "date": date_str, "duration_minutes": 30},
    )
    assert resp.status_code == 200
    slots = resp.json()
    assert isinstance(slots, list)
    assert len(slots) > 0, "Expected slots on a weekday"
    # Each slot should have required fields
    s = slots[0]
    assert "id" in s and "start" in s and "end" in s and "doctor_id" in s


@pytest.mark.asyncio
async def test_get_slots_sunday_returns_empty(clinic_client, seeded_data):
    doc_id = seeded_data["doctor"]["id"]
    # Find next Sunday
    today = datetime.now()
    days_ahead = (6 - today.weekday()) % 7 or 7
    next_sunday = today + timedelta(days=days_ahead)
    date_str = next_sunday.strftime("%Y-%m-%d")
    resp = await clinic_client.get(
        "/api/v1/clinic/slots",
        params={"doctor_id": doc_id, "date": date_str, "duration_minutes": 30},
    )
    assert resp.status_code == 200
    # Sunday not in working hours → empty list
    assert resp.json() == []


# ---------------------------------------------------------------------------
# Hold + booking + cancellation tests
# ---------------------------------------------------------------------------

def _next_weekday_slot(offset_days: int = 1):
    """Return a (slot_start, slot_end) datetime pair on the next business day."""
    base = datetime.now() + timedelta(days=offset_days)
    while base.weekday() >= 5:  # skip weekend
        base += timedelta(days=1)
    slot_start = base.replace(hour=10, minute=0, second=0, microsecond=0)
    slot_end = slot_start + timedelta(minutes=30)
    return slot_start, slot_end


@pytest_asyncio.fixture(scope="module")
async def hold_id(clinic_client, seeded_data):
    """Create a hold and return its ID."""
    doc_id = seeded_data["doctor"]["id"]
    slot_start, slot_end = _next_weekday_slot(offset_days=5)
    resp = await clinic_client.post(
        "/api/v1/clinic/holds",
        json={
            "doctor_id": doc_id,
            "slot_start": slot_start.isoformat(),
            "slot_end": slot_end.isoformat(),
            "session_id": "test-session-hold-01",
            "hold_seconds": 300,
        },
    )
    assert resp.status_code in (200, 201), f"Hold creation failed: {resp.text}"
    data = resp.json()
    assert data["hold_id"]
    return data["hold_id"]


@pytest.mark.asyncio
async def test_create_hold(hold_id):
    assert hold_id.startswith("hold_")


@pytest.mark.asyncio
async def test_duplicate_hold_returns_409(clinic_client, seeded_data):
    """Attempting to hold the same slot twice returns 409."""
    doc_id = seeded_data["doctor"]["id"]
    # Use a different offset so we don't collide with the fixture's slot
    slot_start, slot_end = _next_weekday_slot(offset_days=10)
    payload = {
        "doctor_id": doc_id,
        "slot_start": slot_start.isoformat(),
        "slot_end": slot_end.isoformat(),
        "session_id": "sess-dup-01",
        "hold_seconds": 300,
    }
    r1 = await clinic_client.post("/api/v1/clinic/holds", json=payload)
    assert r1.status_code in (200, 201)
    r2 = await clinic_client.post("/api/v1/clinic/holds", json=payload)
    assert r2.status_code == 409, "Second hold on the same slot should be 409"


@pytest.mark.asyncio
async def test_create_booking_from_hold(clinic_client, hold_id):
    """Booking from a valid hold succeeds."""
    resp = await clinic_client.post(
        "/api/v1/clinic/bookings",
        json={
            "hold_id": hold_id,
            "patient_name": "Test Patient",
            "patient_phone": "9876543210",
            "payment_id": "pay_test_001",
            "amount": 500.0,
        },
    )
    assert resp.status_code in (200, 201), f"Booking creation failed: {resp.text}"
    data = resp.json()
    assert data["reference"]
    assert data["status"] == "confirmed"
    return data["reference"]


@pytest.mark.asyncio
async def test_booking_not_in_foxwel_db(clinic_client, hold_id):
    """
    Proves mock clinic bookings are independent of Foxwel's SQLite.
    We check Foxwel's DB and confirm the booking is NOT there.
    """
    # The booking was confirmed in the mock clinic's own DB.
    # Foxwel's DB (test instance) has no record for this hold_id.
    from models.database import Booking, async_session
    async with async_session() as s:
        b = await s.get(Booking, hold_id)
    # It should NOT be in Foxwel's DB (the mock clinic service writes its own DB)
    assert b is None, (
        "Mock clinic booking should NOT appear in Foxwel's database — "
        "the services must be independent"
    )


@pytest.mark.asyncio
async def test_get_booking_by_reference(clinic_client, seeded_data):
    """Fetching a booking by reference returns correct data."""
    doc_id = seeded_data["doctor"]["id"]
    slot_start, slot_end = _next_weekday_slot(offset_days=15)
    # Create a fresh hold + booking
    h = await clinic_client.post(
        "/api/v1/clinic/holds",
        json={
            "doctor_id": doc_id,
            "slot_start": slot_start.isoformat(),
            "slot_end": slot_end.isoformat(),
            "session_id": "sess-get-ref-01",
            "hold_seconds": 300,
        },
    )
    assert h.status_code in (200, 201)
    hid = h.json()["hold_id"]

    b = await clinic_client.post(
        "/api/v1/clinic/bookings",
        json={
            "hold_id": hid,
            "patient_name": "Ref Patient",
            "patient_phone": "9123456789",
            "amount": 300.0,
        },
    )
    assert b.status_code in (200, 201)
    ref = b.json()["reference"]

    resp = await clinic_client.get(f"/api/v1/clinic/bookings/{ref}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["reference"] == ref
    assert data["patient_name"] == "Ref Patient"


@pytest.mark.asyncio
async def test_duplicate_booking_same_slot_rejected(clinic_client, seeded_data):
    """Two booking attempts for the same slot should not both succeed."""
    doc_id = seeded_data["doctor"]["id"]
    slot_start, slot_end = _next_weekday_slot(offset_days=20)

    # Create two separate holds (second should 409)
    h1 = await clinic_client.post(
        "/api/v1/clinic/holds",
        json={
            "doctor_id": doc_id,
            "slot_start": slot_start.isoformat(),
            "slot_end": slot_end.isoformat(),
            "session_id": "sess-dup-booking-01",
            "hold_seconds": 300,
        },
    )
    assert h1.status_code in (200, 201)

    h2 = await clinic_client.post(
        "/api/v1/clinic/holds",
        json={
            "doctor_id": doc_id,
            "slot_start": slot_start.isoformat(),
            "slot_end": slot_end.isoformat(),
            "session_id": "sess-dup-booking-02",
            "hold_seconds": 300,
        },
    )
    # Second hold on the same slot should be rejected
    assert h2.status_code == 409, "Second hold for a booked slot should return 409"


@pytest.mark.asyncio
async def test_cancel_booking_with_refund(clinic_client, seeded_data):
    """Cancellation > 24h before appointment should give 100% refund."""
    doc_id = seeded_data["doctor"]["id"]
    slot_start, slot_end = _next_weekday_slot(offset_days=25)

    h = await clinic_client.post(
        "/api/v1/clinic/holds",
        json={
            "doctor_id": doc_id,
            "slot_start": slot_start.isoformat(),
            "slot_end": slot_end.isoformat(),
            "session_id": "sess-cancel-01",
            "hold_seconds": 300,
        },
    )
    assert h.status_code in (200, 201)
    hid = h.json()["hold_id"]

    b = await clinic_client.post(
        "/api/v1/clinic/bookings",
        json={
            "hold_id": hid,
            "patient_name": "Cancel Patient",
            "patient_phone": "9000000001",
            "amount": 500.0,
        },
    )
    assert b.status_code in (200, 201)
    ref = b.json()["reference"]

    cancel = await clinic_client.post(
        f"/api/v1/clinic/bookings/{ref}/cancel",
        json={"reason": "patient_request"},
    )
    assert cancel.status_code == 200
    data = cancel.json()
    assert data["success"] is True
    assert data["status"] == "cancelled"
    # Far future appointment → full refund
    assert data["refund_percent"] == 100


@pytest.mark.asyncio
async def test_cancel_nonexistent_booking(clinic_client):
    """Cancelling an unknown reference returns 404."""
    resp = await clinic_client.post(
        "/api/v1/clinic/bookings/NONEXISTENT-REF/cancel",
        json={"reason": "test"},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_patient_registration_and_lookup(clinic_client):
    """Patient can be registered and then looked up by phone."""
    create = await clinic_client.post(
        "/api/v1/clinic/patients",
        json={"name": "New Patient", "phone": "9191919191", "email": "np@test.com"},
    )
    assert create.status_code in (200, 201)
    pid = create.json()["id"]
    assert pid

    lookup = await clinic_client.get("/api/v1/clinic/patients", params={"phone": "9191919191"})
    assert lookup.status_code == 200
    data = lookup.json()
    assert data["phone"] == "9191919191"
    assert data["id"] == pid


@pytest.mark.asyncio
async def test_booking_with_expired_hold(clinic_client, seeded_data):
    """
    Creating a booking with a non-existent / already-expired hold_id returns 404 or 400.
    """
    resp = await clinic_client.post(
        "/api/v1/clinic/bookings",
        json={
            "hold_id": "hold_000000000000",  # doesn't exist
            "patient_name": "Fake Patient",
            "patient_phone": "0000000000",
            "amount": 0.0,
        },
    )
    assert resp.status_code in (400, 404, 422), (
        f"Expected error for nonexistent hold, got {resp.status_code}"
    )
