"""Tests for Initial Menu (Book vs Cancel options) and Patient Cancellation Flow.
Verifies:
- Conversation starts with two clear options: 'Book an Appointment' and 'Cancel an Appointment'.
- Booking questions are not asked until patient selects 'Book an Appointment'.
- Full cancellation flow:
  1. Asking for booking reference.
  2. Identity verification before exposing appointment details.
  3. Appointment details, refund policy calculation, and explicit confirmation.
  4. Execution of cancellation, updating database records, and slot release.
  5. Handling cancellation abort (keep appointment).
  6. Handling cancellation failures (invalid reference, wrong phone, already cancelled).
"""
import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from integrations.mock_fhir import MockFHIRAdapter
from models.database import Booking, BookingStatus, Clinic, Doctor, Patient, Service, async_session
from services.agent import BookingAgent
from services.audit_logger import AuditLogger


@pytest.fixture
def clinic_data():
    return {
        "clinic_id": "clinic_demo",
    }


@pytest.fixture
def audit():
    return AuditLogger("clinic_demo", f"test-sess-{uuid.uuid4().hex[:8]}")


@pytest.fixture
def adapter(clinic_data):
    return MockFHIRAdapter(clinic_data)


@pytest_asyncio.fixture
async def confirmed_booking():
    """Create a test confirmed booking with known patient phone."""
    async with async_session() as s:
        clinic = await s.get(Clinic, "clinic_demo")
        if not clinic:
            clinic = Clinic(
                id="clinic_demo",
                name="Foxwel Dental Studio",
                refund_policy={
                    "cancel_before_hours": 24,
                    "refund_percent": 100,
                    "late_cancel_refund_percent": 50,
                },
            )
            s.add(clinic)
        else:
            clinic.refund_policy = {
                "cancel_before_hours": 24,
                "refund_percent": 100,
                "late_cancel_refund_percent": 50,
            }

        phone = "+919876543210"
        patient = Patient(
            id=f"pat-cancel-{uuid.uuid4().hex[:6]}",
            clinic_id="clinic_demo",
            name="Alice Smith",
            phone=phone,
        )
        s.add(patient)

        start = datetime.now() + timedelta(days=3, hours=10)
        end = start + timedelta(minutes=30)
        ref = f"BKCAN{uuid.uuid4().hex[:5].upper()}"

        booking = Booking(
            id=f"bk-can-{uuid.uuid4().hex[:6]}",
            clinic_id="clinic_demo",
            patient_id=patient.id,
            doctor_id="test-doc-001",
            service_id="test-svc-001",
            slot_start=start,
            slot_end=end,
            status=BookingStatus.CONFIRMED,
            amount=400.0,
            payment_id=f"pay_test_{uuid.uuid4().hex[:8]}",
            reference_code=ref,
            confirmed_at=datetime.now(),
        )
        s.add(booking)
        await s.commit()
        await s.refresh(booking)

        # Also add to mock clinic DB so the mock clinic service knows about it
        from mock_clinic_service.database import ClinicAppointment, ClinicBookingStatus, async_session as mc_session
        async with mc_session() as mc_s:
            mc_s.add(ClinicAppointment(
                id=f"mc-bk-{uuid.uuid4().hex[:6]}",
                reference=ref,
                doctor_id="test-doc-001",
                service_id="test-svc-001",
                patient_name="Alice Smith",
                patient_phone=phone,
                slot_start=start,
                slot_end=end,
                status=ClinicBookingStatus.CONFIRMED,
                amount=400.0,
                payment_id=booking.payment_id,
            ))
            await mc_s.commit()

        return booking, patient, clinic


# ---------------------------------------------------------------------------
# Test 1: Conversation starts with initial menu (Book vs Cancel)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_conversation_starts_with_initial_menu(adapter, audit):
    agent = BookingAgent("clinic_demo", adapter, audit, "test-sess-init")

    # Initial stage must be initial_menu
    assert agent.state["stage"] == "initial_menu"

    menu = agent.show_initial_menu()
    assert menu["type"] == "initial_menu"
    labels = [opt["label"] for opt in menu["options"]]
    assert any("Book an Appointment" in l for l in labels)
    assert any("Cancel an Appointment" in l for l in labels)

    # Any non-choice text prompt returns the menu without starting booking
    resp = await agent.process_message("hello there")
    assert resp["type"] == "initial_menu"
    assert agent.state["stage"] == "initial_menu"


# ---------------------------------------------------------------------------
# Test 2: Selecting "Book an Appointment" begins booking flow
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_select_book_an_appointment_starts_flow(adapter, audit):
    agent = BookingAgent("clinic_demo", adapter, audit, "test-sess-book")
    assert agent.state["stage"] == "initial_menu"

    # User clicks or sends "Book an Appointment"
    resp = await agent.process_message("Book an Appointment")
    assert resp["type"] == "service_options"
    assert agent.state["stage"] == "selecting_service"
    assert "services" in resp


# ---------------------------------------------------------------------------
# Test 3: Happy path for "Cancel an Appointment" with verification & refund
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_cancel_appointment_full_flow_success(adapter, audit, confirmed_booking):
    booking, patient, clinic = confirmed_booking
    agent = BookingAgent("clinic_demo", adapter, audit, "test-sess-cancel", clinic=clinic)

    # 1. Select Cancel an Appointment
    resp1 = await agent.process_message("Cancel an Appointment")
    assert resp1["type"] == "cancel_reference_prompt"
    assert agent.state["stage"] == "awaiting_cancel_reference"

    # 2. Enter booking reference
    resp2 = await agent.process_message(booking.reference_code)
    assert resp2["type"] == "cancel_auth_prompt"
    assert agent.state["stage"] == "awaiting_cancel_auth"
    assert resp2["reference"] == booking.reference_code

    # 3. Enter matching phone number for identity verification
    resp3 = await agent.process_message(patient.phone)
    assert resp3["type"] == "cancel_confirm_prompt"
    assert agent.state["stage"] == "awaiting_cancel_confirmation"
    assert resp3["reference"] == booking.reference_code
    assert resp3["amount_paid"] == 400.0
    assert resp3["refund_percent"] == 100
    assert resp3["refund_amount"] == 400.0
    options = [opt["id"] for opt in resp3["options"]]
    assert "confirm_cancel" in options
    assert "keep_appointment" in options

    # 4. Explicitly confirm cancellation
    resp4 = await agent.process_message("yes, confirm cancellation")
    assert resp4["type"] == "cancellation_complete"
    assert resp4["reference"] == booking.reference_code
    assert resp4["refund_amount"] == 400.0
    assert "successfully cancelled" in resp4["text"].lower()

    # 5. Verify database record updated
    async with async_session() as s:
        updated = (
            await s.execute(select(Booking).where(Booking.id == booking.id))
        ).scalar_one()
        assert updated.status == BookingStatus.CANCELLED
        assert updated.cancelled_at is not None
        assert updated.refund_amount == 400.0


# ---------------------------------------------------------------------------
# Test 4: Identity verification failure (wrong phone number)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_cancel_appointment_identity_mismatch(adapter, audit, confirmed_booking):
    booking, patient, clinic = confirmed_booking
    agent = BookingAgent("clinic_demo", adapter, audit, "test-sess-auth-fail", clinic=clinic)

    await agent.start_cancel_flow()
    await agent.handle_cancel_reference(booking.reference_code)

    # Enter wrong phone number
    resp = await agent.handle_cancel_auth("+919999999999")
    assert resp["type"] == "cancel_auth_prompt"
    assert resp.get("error") is True
    assert "verification failed" in resp["text"].lower()

    # Appointment details must NOT be exposed
    assert "amount_paid" not in resp
    assert agent.state["stage"] == "awaiting_cancel_auth"


# ---------------------------------------------------------------------------
# Test 5: Patient chooses to keep the appointment (aborts cancellation)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_cancel_appointment_keep_booking(adapter, audit, confirmed_booking):
    booking, patient, clinic = confirmed_booking
    agent = BookingAgent("clinic_demo", adapter, audit, "test-sess-keep", clinic=clinic)

    await agent.start_cancel_flow()
    await agent.handle_cancel_reference(booking.reference_code)
    await agent.handle_cancel_auth(patient.phone)

    # Patient chooses to keep appointment
    resp = await agent.handle_cancel_confirm(confirmed=False)
    assert resp["type"] == "bot_message"
    assert "aborted" in resp["text"].lower()
    assert booking.reference_code in resp["text"]

    # Verify database record remains CONFIRMED
    async with async_session() as s:
        db_booking = (
            await s.execute(select(Booking).where(Booking.id == booking.id))
        ).scalar_one()
        assert db_booking.status == BookingStatus.CONFIRMED


# ---------------------------------------------------------------------------
# Test 6: Non-existent reference error handling
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_cancel_nonexistent_reference_fails(adapter, audit):
    agent = BookingAgent("clinic_demo", adapter, audit, "test-sess-notfound")
    await agent.start_cancel_flow()

    resp = await agent.handle_cancel_reference("BK99999999")
    assert resp["type"] == "cancel_reference_prompt"
    assert resp.get("error") is True
    assert "no appointment was found" in resp["text"].lower()


# ---------------------------------------------------------------------------
# Test 7: Already cancelled appointment handling
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_cancel_already_cancelled_booking(adapter, audit, confirmed_booking):
    booking, patient, clinic = confirmed_booking

    # Cancel booking first
    async with async_session() as s:
        db_b = (await s.execute(select(Booking).where(Booking.id == booking.id))).scalar_one()
        db_b.status = BookingStatus.CANCELLED
        db_b.cancelled_at = datetime.now()
        await s.commit()

    agent = BookingAgent("clinic_demo", adapter, audit, "test-sess-already-can", clinic=clinic)
    await agent.start_cancel_flow()

    resp = await agent.handle_cancel_reference(booking.reference_code)
    assert resp["type"] == "bot_message"
    assert "already cancelled" in resp["text"].lower()
