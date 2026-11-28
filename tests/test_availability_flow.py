"""Tests for service-to-doctor matching, slot retrieval, and empty results vs API failures.
"""
import uuid
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from integrations.mock_fhir import MockFHIRAdapter, DEFAULT_HOURS
from integrations.google_calendar import GoogleCalendarAdapter
from models.database import Clinic, Doctor, Service, async_session
from services.agent import BookingAgent
from services.audit_logger import AuditLogger
from services.clinic_sync import sync_all_to_mock_clinic


def _future_weekday(days_ahead: int = 2) -> datetime:
    """Return a future non-Sunday datetime."""
    dt = datetime.now() + timedelta(days=days_ahead)
    while dt.weekday() == 6:  # Skip Sunday
        dt += timedelta(days=1)
    return dt


@pytest.mark.asyncio
async def test_fetch_doctors_by_service_matching():
    """Test that doctors are properly matched to their respective services."""
    clinic_id = "clinic_demo"
    sid = "sess_match_test"
    audit = AuditLogger(clinic_id, sid)
    adapter = MockFHIRAdapter({"clinic_id": clinic_id})

    async with async_session() as session:
        # Create a clinic
        clinic = await session.get(Clinic, clinic_id)
        if not clinic:
            clinic = Clinic(id=clinic_id, name="Test Clinic")
            session.add(clinic)

        # Create service "General" and "Dental"
        s_gen = Service(id=str(uuid.uuid4()), clinic_id=clinic_id, name="General", duration_minutes=30, fee=200.0)
        s_dent = Service(id=str(uuid.uuid4()), clinic_id=clinic_id, name="Dental", duration_minutes=30, fee=250.0)
        session.add_all([s_gen, s_dent])

        # Create doctor "Dr. Vinayak" (General) and "Dr. Ganesh" (Dentist) with UUIDs
        d_gen = Doctor(
            id=str(uuid.uuid4()),
            clinic_id=clinic_id,
            name="Dr. Vinayak",
            specialization="General",
            consultation_fee=200.0,
            active=True,
        )
        d_dent = Doctor(
            id=str(uuid.uuid4()),
            clinic_id=clinic_id,
            name="Dr. Ganesh",
            specialization="Dentist",
            consultation_fee=250.0,
            active=True,
        )
        session.add_all([d_gen, d_dent])
        await session.commit()

    agent = BookingAgent(clinic_id, adapter, audit, sid, clinic=clinic)
    all_docs = await agent._doctors()

    assert agent._doctor_provides_service(d_gen, s_gen) is True
    assert agent._doctor_provides_service(d_dent, s_gen) is False
    assert agent._doctor_provides_service(d_dent, s_dent) is True
    assert agent._doctor_provides_service(d_gen, s_dent) is False


@pytest.mark.asyncio
async def test_retrieve_slots_for_admin_created_doctor_uuid():
    """Test retrieving slots for a doctor with a UUID created in Foxwel Admin."""
    clinic_id = "clinic_demo"
    doc_uuid = str(uuid.uuid4())
    svc_uuid = str(uuid.uuid4())

    async with async_session() as session:
        clinic = await session.get(Clinic, clinic_id)
        if not clinic:
            clinic = Clinic(id=clinic_id, name="Test Clinic")
            session.add(clinic)

        doc = Doctor(
            id=doc_uuid,
            clinic_id=clinic_id,
            name="Dr. AdminDoc",
            specialization="General Medicine",
            consultation_fee=300.0,
            working_hours=None,  # Null working hours should fallback to DEFAULT_WORKING_HOURS
            active=True,
        )
        svc = Service(
            id=svc_uuid,
            clinic_id=clinic_id,
            name="General Consultation",
            duration_minutes=30,
            fee=300.0,
        )
        session.add_all([doc, svc])
        await session.commit()

    # Sync to mock clinic
    await sync_all_to_mock_clinic()

    adapter = MockFHIRAdapter({"clinic_id": clinic_id})
    target_date = _future_weekday(3)
    slots = await adapter.get_available_slots(doc_uuid, target_date, 30)

    assert len(slots) > 0, "Slots must be returned for doctor with UUID after sync"
    assert slots[0].doctor_id == doc_uuid
    assert slots[0].available is True
    assert adapter.last_error is None


@pytest.mark.asyncio
async def test_empty_results_vs_api_failures():
    """Test that BookingAgent distinguishes between genuine empty slots and API failures."""
    clinic_id = "clinic_demo"
    sid = "sess_err_test"
    audit = AuditLogger(clinic_id, sid)

    async with async_session() as session:
        clinic = await session.get(Clinic, clinic_id)
        if not clinic:
            clinic = Clinic(id=clinic_id, name="Test Clinic")
            session.add(clinic)

        svc = Service(id=str(uuid.uuid4()), clinic_id=clinic_id, name="General", duration_minutes=30, fee=200.0)
        doc = Doctor(id=str(uuid.uuid4()), clinic_id=clinic_id, name="Dr. Vinayak", specialization="General", active=True)
        session.add_all([svc, doc])
        await session.commit()

    # Case 1: Genuine empty slots (e.g. Sunday or all slots booked)
    mock_adapter_empty = MagicMock(spec=MockFHIRAdapter)
    mock_adapter_empty.last_error = None
    mock_adapter_empty.get_available_slots = AsyncMock(return_value=[])

    agent_empty = BookingAgent(clinic_id, mock_adapter_empty, audit, sid, clinic=clinic)
    agent_empty.state["service_id"] = svc.id
    agent_empty.state["service_duration"] = 30

    target_date_str = _future_weekday(2).strftime("%Y-%m-%d")
    res_empty = await agent_empty.handle_select_date(target_date_str)

    assert res_empty["type"] == "date_prompt"
    assert "No doctors for General have open slots" in res_empty["text"]

    # Case 2: API/Integration failure (e.g. clinic service down or returning 500)
    mock_adapter_fail = MagicMock(spec=MockFHIRAdapter)
    mock_adapter_fail.last_error = "Mock clinic service returned status 500"
    mock_adapter_fail.get_available_slots = AsyncMock(return_value=[])

    agent_fail = BookingAgent(clinic_id, mock_adapter_fail, audit, sid, clinic=clinic)
    agent_fail.state["service_id"] = svc.id
    agent_fail.state["service_duration"] = 30

    res_fail = await agent_fail.handle_select_date(target_date_str)

    assert res_fail["type"] == "bot_message"
    assert "unable to retrieve availability" in res_fail["text"]
    assert "technical issue" in res_fail["text"]
    assert "No doctors for General have open slots" not in res_fail["text"]
