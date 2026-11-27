"""Razorpay payment integration tests.
Tests server-side order creation and cryptographic HMAC-SHA256 signature verification.
"""
import hashlib
import hmac
import uuid
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio

from services.audit_logger import AuditLogger
from services.payment_service import PaymentService


TEST_KEY_ID = "rzp_test_U5I5wqtIX4gqa2"
TEST_KEY_SECRET = "dgiKev54IvCUSYBw2XuAADWW"


@pytest.fixture
def audit():
    return AuditLogger(clinic_id="clinic_demo", session_id=f"test-sess-{uuid.uuid4().hex[:8]}")


@pytest.fixture
def payment_svc(audit):
    with patch("services.payment_service.settings") as ms:
        ms.PAYMENT_MOCK_MODE = False
        ms.RAZORPAY_KEY_ID = TEST_KEY_ID
        ms.RAZORPAY_KEY_SECRET = TEST_KEY_SECRET
        yield PaymentService(audit=audit)


def _generate_valid_signature(order_id: str, payment_id: str, secret: str = TEST_KEY_SECRET) -> str:
    msg = f"{order_id}|{payment_id}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# Test 1: Server-side order creation with real Razorpay credentials
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_razorpay_order_creation_success(payment_svc):
    hold_id = f"hold_{uuid.uuid4().hex[:12]}"
    result = await payment_svc.create_order(
        amount=300.0,
        booking_hold_id=hold_id,
        clinic_id="clinic_demo",
        patient_phone="+919876543210",
    )
    assert result["success"] is True
    assert result["mock"] is False
    assert result["order_id"].startswith("order_")
    assert result["gateway_key"] == TEST_KEY_ID
    assert result["currency"] == "INR"
    assert result["amount"] == 300.0


# ---------------------------------------------------------------------------
# Test 2: Valid Razorpay HMAC-SHA256 signature succeeds
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_razorpay_signature_verification_success(payment_svc):
    order_id = "order_test_123456789"
    payment_id = "pay_test_987654321"
    valid_sig = _generate_valid_signature(order_id, payment_id, TEST_KEY_SECRET)

    ok, msg = await payment_svc.verify_payment(
        payment_id=payment_id,
        order_id=order_id,
        signature=valid_sig,
    )
    assert ok is True
    assert "successfully" in msg.lower()


# ---------------------------------------------------------------------------
# Test 3: Tampered or forged signature fails verification
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_razorpay_signature_verification_tampered_fails(payment_svc):
    order_id = "order_test_123456789"
    payment_id = "pay_test_987654321"
    invalid_sig = "forged_signature_00000000000000000000000000000000000000000000"

    ok, msg = await payment_svc.verify_payment(
        payment_id=payment_id,
        order_id=order_id,
        signature=invalid_sig,
    )
    assert ok is False
    assert "failed" in msg.lower()


# ---------------------------------------------------------------------------
# Test 4: Missing or empty parameters fail verification
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_razorpay_signature_missing_parameters_fail(payment_svc):
    # Empty signature
    ok1, _ = await payment_svc.verify_payment("pay_123", "order_123", "")
    assert ok1 is False

    # Empty payment_id
    ok2, _ = await payment_svc.verify_payment("", "order_123", "sig_123")
    assert ok2 is False

    # Empty order_id
    ok3, _ = await payment_svc.verify_payment("pay_123", "", "sig_123")
    assert ok3 is False


# ---------------------------------------------------------------------------
# Test 5: Wrong secret produces signature mismatch
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_razorpay_signature_wrong_secret_fails(payment_svc):
    order_id = "order_test_123456789"
    payment_id = "pay_test_987654321"
    wrong_secret_sig = _generate_valid_signature(order_id, payment_id, secret="wrong_secret_xyz")

    ok, msg = await payment_svc.verify_payment(
        payment_id=payment_id,
        order_id=order_id,
        signature=wrong_secret_sig,
    )
    assert ok is False
    assert "failed" in msg.lower()
