"""Pytest fixtures. Uses an isolated SQLite database so tests never touch
the developer's working data.
"""
import os
import sys
import tempfile
from pathlib import Path

# ── Make the backend and mock_clinic_service importable ──
BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))
ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

# ── Point the app at a throwaway database BEFORE importing config ──
_db_file = Path(tempfile.gettempdir()) / "foxwel_test.db"
if _db_file.exists():
    _db_file.unlink()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_db_file}"

_mc_test_db = Path(tempfile.gettempdir()) / "mock_clinic_test.db"
if _mc_test_db.exists():
    _mc_test_db.unlink()
os.environ["MOCK_CLINIC_DATABASE_URL"] = f"sqlite+aiosqlite:///{_mc_test_db}"
os.environ["REDIS_URL"] = ""            # force in-memory lock manager
os.environ["TWILIO_ACCOUNT_SID"] = ""   # tests use mocked Twilio client
os.environ["TWILIO_AUTH_TOKEN"] = ""
os.environ["TWILIO_PHONE"] = ""
os.environ["PAYMENT_MOCK_MODE"] = "True"
os.environ["USE_LLM"] = "False"
os.environ["MOCK_CLINIC_INPROCESS"] = "1"
os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"] = ""
os.environ["GOOGLE_CALENDAR_ID"] = ""
# Remove stale vars if present
os.environ.pop("OTP_TEST_MODE", None)
os.environ.pop("ZAPIER_OTP_WEBHOOK_URL", None)

import pytest
import pytest_asyncio


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _prepare_db():
    from models.database import init_db, Doctor, Service, async_session
    from seed import seed_demo_data
    from sqlalchemy import select
    from integrations.mock_fhir import DEFAULT_HOURS

    await init_db()
    await seed_demo_data(force=True)

    # Seed test doctors and services in Foxwel's DB
    async with async_session() as s:
        existing_docs = (
            await s.execute(select(Doctor).where(Doctor.clinic_id == "clinic_demo"))
        ).scalars().all()
        if not existing_docs:
            s.add(
                Doctor(
                    id="test-doc-001",
                    clinic_id="clinic_demo",
                    name="Dr. Test",
                    specialization="General Medicine",
                    consultation_fee=500.0,
                    slot_duration_minutes=30,
                    working_hours=DEFAULT_HOURS,
                    active=True,
                )
            )

        existing_svcs = (
            await s.execute(select(Service).where(Service.clinic_id == "clinic_demo"))
        ).scalars().all()
        if not existing_svcs:
            s.add(
                Service(
                    id="test-svc-001",
                    clinic_id="clinic_demo",
                    name="General Consultation",
                    duration_minutes=30,
                    fee=500.0,
                )
            )

        await s.commit()

    # Also prepare and seed the mock clinic service database
    from mock_clinic_service.database import (
        init_mock_clinic_db, ClinicDoctor, ClinicService, async_session as mc_session
    )
    from mock_clinic_service.main import seed_initial_data
    await init_mock_clinic_db()
    await seed_initial_data()

    async with mc_session() as mc_s:
        td = await mc_s.get(ClinicDoctor, "test-doc-001")
        if not td:
            mc_s.add(
                ClinicDoctor(
                    id="test-doc-001",
                    name="Dr. Test",
                    specialization="General Medicine",
                    consultation_fee=500.0,
                    slot_duration_minutes=30,
                    working_hours=DEFAULT_HOURS,
                    active=True,
                )
            )
        ts = await mc_s.get(ClinicService, "test-svc-001")
        if not ts:
            mc_s.add(
                ClinicService(
                    id="test-svc-001",
                    name="General Consultation",
                    duration_minutes=30,
                    fee=500.0,
                )
            )
        await mc_s.commit()

    yield


@pytest.fixture
def clinic_id():
    return "clinic_demo"


@pytest.fixture
def adapter(clinic_id):
    from integrations.factory import get_adapter
    return get_adapter("mock_fhir", {"clinic_id": clinic_id})
