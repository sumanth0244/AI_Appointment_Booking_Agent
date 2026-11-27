"""Tests for Receipt Generation, Security, and Duplicate Prevention.
Validates:
- Generation of downloadable PDF receipts only after backend-verified payments.
- Rejection of receipts for pending, held, cancelled, or unverified payments.
- Duplicate receipt prevention (same payment returns existing receipt without duplicates).
- Patient access control (patients can access only their own receipts by phone).
- REST API download and details endpoints.
"""
import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from main import app
from models.database import Booking, BookingStatus, Clinic, Doctor, Patient, Receipt, Service, async_session
from services.receipt_service import ReceiptService, normalize_phone, verify_patient_access


@pytest.fixture
def sample_phone():
    return "+919876543210"


@pytest.fixture
def other_phone():
    return "+919123456789"


@pytest_asyncio.fixture
async def verified_booking(sample_phone):
    """Seed a verified, confirmed booking with payment ID in the test DB."""
    async with async_session() as s:
        clinic = await s.get(Clinic, "clinic_demo")
        if not clinic:
            clinic = Clinic(id="clinic_demo", name="Foxwel Dental Studio")
            s.add(clinic)

        patient = Patient(
            id=f"pat-{uuid.uuid4().hex[:8]}",
            clinic_id="clinic_demo",
            name="John Doe",
            phone=sample_phone,
        )
        s.add(patient)

        start = datetime.now() + timedelta(days=2, hours=10)
        end = start + timedelta(minutes=30)
        ref = f"FX-TEST-{uuid.uuid4().hex[:6].upper()}"
        payment_id = f"pay_test_{uuid.uuid4().hex[:10]}"

        booking = Booking(
            id=f"bk-{uuid.uuid4().hex[:8]}",
            clinic_id="clinic_demo",
            patient_id=patient.id,
            doctor_id="test-doc-001",
            service_id="test-svc-001",
            slot_start=start,
            slot_end=end,
            status=BookingStatus.CONFIRMED,
            amount=500.0,
            payment_id=payment_id,
            payment_order_id=f"order_test_{uuid.uuid4().hex[:8]}",
            reference_code=ref,
            confirmed_at=datetime.now(),
        )
        s.add(booking)
        await s.commit()
        await s.refresh(booking)
        return booking, patient


@pytest_asyncio.fixture
async def pending_booking(sample_phone):
    """Seed an unconfirmed/pending booking with NO payment ID."""
    async with async_session() as s:
        patient = Patient(
            id=f"pat-pend-{uuid.uuid4().hex[:8]}",
            clinic_id="clinic_demo",
            name="Pending Patient",
            phone=sample_phone,
        )
        s.add(patient)

        start = datetime.now() + timedelta(days=3)
        end = start + timedelta(minutes=30)
        ref = f"FX-PEND-{uuid.uuid4().hex[:6].upper()}"

        booking = Booking(
            id=f"bk-pend-{uuid.uuid4().hex[:8]}",
            clinic_id="clinic_demo",
            patient_id=patient.id,
            doctor_id="test-doc-001",
            service_id="test-svc-001",
            slot_start=start,
            slot_end=end,
            status=BookingStatus.PAYMENT_PENDING,
            amount=500.0,
            payment_id=None,
            reference_code=ref,
        )
        s.add(booking)
        await s.commit()
        await s.refresh(booking)
        return booking, patient


# ---------------------------------------------------------------------------
# Test 1: Successful receipt generation for verified payment
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_receipt_generation_for_verified_payment(verified_booking, sample_phone):
    booking, patient = verified_booking

    receipt, pdf_bytes = await ReceiptService.get_or_create_receipt(
        booking_reference=booking.reference_code,
        requesting_phone=sample_phone,
        require_phone_auth=True,
    )

    assert receipt is not None
    assert receipt.receipt_number.startswith("RCP-")
    assert receipt.booking_reference == booking.reference_code
    assert receipt.payment_id == booking.payment_id
    assert receipt.amount == 500.0
    assert receipt.currency == "INR"
    assert receipt.payment_status == "Paid"
    assert receipt.patient_name == "John Doe"

    # Verify that valid PDF binary is returned (starts with %PDF header)
    assert isinstance(pdf_bytes, bytes)
    assert pdf_bytes.startswith(b"%PDF")
    assert len(pdf_bytes) > 500


# ---------------------------------------------------------------------------
# Test 2: Rejection of receipt for pending or unverified payment
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_receipt_rejection_for_pending_payment(pending_booking, sample_phone):
    booking, patient = pending_booking

    with pytest.raises(ValueError) as excinfo:
        await ReceiptService.get_or_create_receipt(
            booking_reference=booking.reference_code,
            requesting_phone=sample_phone,
            require_phone_auth=True,
        )
    assert "not confirmed" in str(excinfo.value).lower()


@pytest.mark.asyncio
async def test_receipt_rejection_for_missing_payment_id(sample_phone):
    """Even if status is CONFIRMED, missing payment_id must reject receipt."""
    async with async_session() as s:
        ref = f"FX-NOPAY-{uuid.uuid4().hex[:6].upper()}"
        patient = Patient(id=f"pat-{uuid.uuid4().hex[:6]}", clinic_id="clinic_demo", name="NoPay", phone=sample_phone)
        s.add(patient)
        booking = Booking(
            id=f"bk-{uuid.uuid4().hex[:6]}",
            clinic_id="clinic_demo",
            patient_id=patient.id,
            doctor_id="test-doc-001",
            slot_start=datetime.now(),
            slot_end=datetime.now() + timedelta(minutes=30),
            status=BookingStatus.CONFIRMED,
            amount=500.0,
            payment_id=None,  # Missing payment ID
            reference_code=ref,
        )
        s.add(booking)
        await s.commit()

    with pytest.raises(ValueError) as excinfo:
        await ReceiptService.get_or_create_receipt(
            booking_reference=ref,
            requesting_phone=sample_phone,
            require_phone_auth=True,
        )
    assert "payment id is missing" in str(excinfo.value).lower()


# ---------------------------------------------------------------------------
# Test 3: Duplicate receipt prevention (same payment returns existing receipt)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_duplicate_receipt_prevention(verified_booking, sample_phone):
    booking, patient = verified_booking

    # Generate first time
    rcpt1, pdf1 = await ReceiptService.get_or_create_receipt(
        booking_reference=booking.reference_code,
        requesting_phone=sample_phone,
        require_phone_auth=True,
    )

    # Generate second time
    rcpt2, pdf2 = await ReceiptService.get_or_create_receipt(
        booking_reference=booking.reference_code,
        requesting_phone=sample_phone,
        require_phone_auth=True,
    )

    assert rcpt1.id == rcpt2.id
    assert rcpt1.receipt_number == rcpt2.receipt_number
    assert pdf1 == pdf2

    # Verify in DB that only exactly 1 receipt record exists for this booking
    async with async_session() as s:
        from sqlalchemy import select, func
        count = (await s.execute(
            select(func.count(Receipt.id)).where(Receipt.booking_id == booking.id)
        )).scalar()
        assert count == 1


# ---------------------------------------------------------------------------
# Test 4: Unauthorized access prevention (patient can only access own receipt)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_unauthorized_receipt_access(verified_booking, other_phone):
    booking, patient = verified_booking

    with pytest.raises(PermissionError) as excinfo:
        await ReceiptService.get_or_create_receipt(
            booking_reference=booking.reference_code,
            requesting_phone=other_phone,
            require_phone_auth=True,
        )
    assert "access denied" in str(excinfo.value).lower()


# ---------------------------------------------------------------------------
# Test 5: REST API endpoints for receipt download and details
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_api_receipt_download_success(verified_booking, sample_phone):
    booking, _ = verified_booking
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            f"/api/v1/receipts/{booking.reference_code}/download",
            params={"phone": sample_phone},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/pdf"
        assert "attachment; filename=" in resp.headers["content-disposition"]
        assert resp.content.startswith(b"%PDF")


@pytest.mark.asyncio
async def test_api_receipt_download_unauthorized(verified_booking, other_phone):
    booking, _ = verified_booking
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            f"/api/v1/receipts/{booking.reference_code}/download",
            params={"phone": other_phone},
        )
        assert resp.status_code == 403
        data = resp.json()
        assert "access denied" in data["detail"].lower()


@pytest.mark.asyncio
async def test_api_receipt_download_missing_phone(verified_booking):
    booking, _ = verified_booking
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(f"/api/v1/receipts/{booking.reference_code}/download")
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_api_receipt_details_endpoint(verified_booking, sample_phone):
    booking, _ = verified_booking
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            f"/api/v1/receipts/{booking.reference_code}/details",
            params={"phone": sample_phone},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["booking_id"] == booking.reference_code
        assert data["receipt_number"].startswith("RCP-")
        assert data["payment_status"] == "Paid"
        assert data["amount"] == 500.0
        assert "/download?phone=" in data["download_url"]
