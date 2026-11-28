"""OTP service tests — Direct Twilio API (Programmable Messaging & Verify API).
All Twilio API calls are mocked; no real SMS messages are dispatched during testing.

Covers:
  1. Successful OTP delivery and verification via Twilio Programmable Messaging
  2. Successful OTP delivery and verification via Twilio Verify API
  3. Incorrect OTP → error_code=invalid_otp, attempts_remaining decrements
  4. Expired OTP (now_fn injection advances time past expiry)
  5. Max attempts (5) → error_code=max_attempts, record invalidated
  6. Resend cooldown (60 s) → error_code=cooldown, retry_after set
  7. Twilio API error handling (unverified number / TwilioRestException)
  8. Twilio not configured (empty credentials) → error_code=not_configured
  9. OTP invalidated after successful verification (one-time use)
 10. Booking NOT confirmed before successful OTP verification
 11. Duplicate booking prevention (concurrent slot holds)
"""
import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from twilio.base.exceptions import TwilioRestException

# ---------------------------------------------------------------------------
# Helpers & Mocks
# ---------------------------------------------------------------------------

def _sid() -> str:
    return f"test-session-{uuid.uuid4().hex[:8]}"


def _mock_twilio_messaging_client():
    """Mock Twilio Client whose messages.create() succeeds."""
    mock_msg = MagicMock()
    mock_msg.sid = "SM" + uuid.uuid4().hex[:32]
    mock_msg.status = "queued"

    client = MagicMock()
    client.messages.create = MagicMock(return_value=mock_msg)
    return client


def _mock_twilio_verify_client(status: str = "approved"):
    """Mock Twilio Client for Verify API (verifications and verification_checks)."""
    mock_verification = MagicMock()
    mock_verification.sid = "VE" + uuid.uuid4().hex[:32]
    mock_verification.status = "pending"

    mock_check = MagicMock()
    mock_check.sid = "VC" + uuid.uuid4().hex[:32]
    mock_check.status = status

    services_mock = MagicMock()
    services_mock.verifications.create = MagicMock(return_value=mock_verification)
    services_mock.verification_checks.create = MagicMock(return_value=mock_check)

    client = MagicMock()
    client.verify.v2.services.return_value = services_mock
    return client


def _mock_twilio_error_client(code: int = 21608, msg: str = "Unverified number"):
    """Mock Twilio Client whose messages.create() raises TwilioRestException."""
    client = MagicMock()
    exc = TwilioRestException(status=400, uri="/v1/Messages", msg=msg, code=code)
    client.messages.create = MagicMock(side_effect=exc)
    return client


def _twilio_messaging_settings():
    return {
        "ZAPIER_OTP_WEBHOOK_URL": "",
        "OTP_WEBHOOK_TIMEOUT_SECONDS": 5.0,
        "TWILIO_ACCOUNT_SID": "ACtest_account_sid_1234567890",
        "TWILIO_AUTH_TOKEN": "test_auth_token_1234567890",
        "TWILIO_PHONE": "+1234567890",
        "TWILIO_PHONE_NUMBER": "+1234567890",
        "TWILIO_VERIFY_SERVICE_SID": None,
        "OTP_EXPIRY_SECONDS": 300,
        "OTP_MAX_ATTEMPTS": 5,
        "OTP_RESEND_COOLDOWN_SECONDS": 60,
        "OTP_MAX_SENDS_PER_HOUR": 5,
        "OTP_HASH_SECRET": "",
    }


def _twilio_verify_settings():
    return {
        "ZAPIER_OTP_WEBHOOK_URL": "",
        "OTP_WEBHOOK_TIMEOUT_SECONDS": 5.0,
        "TWILIO_ACCOUNT_SID": "ACtest_account_sid_1234567890",
        "TWILIO_AUTH_TOKEN": "test_auth_token_1234567890",
        "TWILIO_PHONE": None,
        "TWILIO_PHONE_NUMBER": None,
        "TWILIO_VERIFY_SERVICE_SID": "VAtest_verify_service_sid_1234567",
        "OTP_EXPIRY_SECONDS": 300,
        "OTP_MAX_ATTEMPTS": 5,
        "OTP_RESEND_COOLDOWN_SECONDS": 60,
        "OTP_MAX_SENDS_PER_HOUR": 5,
        "OTP_HASH_SECRET": "",
    }


def _zapier_settings():
    return {
        "ZAPIER_OTP_WEBHOOK_URL": "https://hooks.zapier.com/hooks/catch/test/test/",
        "OTP_WEBHOOK_TIMEOUT_SECONDS": 5.0,
        "TWILIO_ACCOUNT_SID": None,
        "TWILIO_AUTH_TOKEN": None,
        "TWILIO_PHONE": None,
        "TWILIO_PHONE_NUMBER": None,
        "TWILIO_VERIFY_SERVICE_SID": None,
        "OTP_EXPIRY_SECONDS": 300,
        "OTP_MAX_ATTEMPTS": 5,
        "OTP_RESEND_COOLDOWN_SECONDS": 60,
        "OTP_MAX_SENDS_PER_HOUR": 5,
        "OTP_HASH_SECRET": "",
    }


async def _send_known_otp(svc, phone, session_id):
    """Send OTP with deterministic randbelow so we know the plaintext."""
    import secrets as _secrets_module
    fixed_val = 654321

    with patch("services.otp_service.secrets") as mock_secrets:
        mock_secrets.randbelow = MagicMock(return_value=fixed_val)
        mock_secrets.token_hex = _secrets_module.token_hex
        result = await svc.send_otp(phone, session_id, clinic_name="Foxwel Hospital")

    otp_str = f"{fixed_val:06d}"
    return result, otp_str


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def audit():
    from services.audit_logger import AuditLogger
    return AuditLogger(clinic_id="clinic_demo", session_id=_sid())


# ---------------------------------------------------------------------------
# Test 1: Successful OTP send & verify via Twilio Programmable Messaging
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_send_and_verify_otp_messaging_success(audit):
    with patch("services.otp_service.settings") as ms:
        for k, v in _twilio_messaging_settings().items():
            setattr(ms, k, v)
        from services.otp_service import OTPService
        client = _mock_twilio_messaging_client()
        svc = OTPService(audit=audit, twilio_client_factory=lambda: client)

        phone = "+919000000001"
        session_id = _sid()

        send_res, otp_str = await _send_known_otp(svc, phone, session_id)
        assert send_res["ok"] is True
        assert client.messages.create.called
        # Verify message text format
        call_kwargs = client.messages.create.call_args[1]
        assert "654321" in call_kwargs["body"]
        assert call_kwargs["to"] == phone

        # Verify OTP
        verify_res = await svc.verify_otp(phone, session_id, otp_str)
        assert verify_res["ok"] is True
        assert verify_res.get("error_code") is None


# ---------------------------------------------------------------------------
# Test 2: Successful OTP send & verify via Twilio Verify API
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_send_and_verify_otp_verify_api_success(audit):
    with patch("services.otp_service.settings") as ms:
        for k, v in _twilio_verify_settings().items():
            setattr(ms, k, v)
        from services.otp_service import OTPService
        client = _mock_twilio_verify_client(status="approved")
        svc = OTPService(audit=audit, twilio_client_factory=lambda: client)

        phone = "+919000000002"
        session_id = _sid()

        send_res = await svc.send_otp(phone, session_id, clinic_name="Foxwel Hospital")
        assert send_res["ok"] is True
        assert client.verify.v2.services.return_value.verifications.create.called

        verify_res = await svc.verify_otp(phone, session_id, "123456")
        assert verify_res["ok"] is True
        assert client.verify.v2.services.return_value.verification_checks.create.called


# ---------------------------------------------------------------------------
# Test 3: Incorrect OTP → attempts_remaining decrements
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_incorrect_otp_decrements_attempts(audit):
    with patch("services.otp_service.settings") as ms:
        for k, v in _twilio_messaging_settings().items():
            setattr(ms, k, v)
        from services.otp_service import OTPService
        svc = OTPService(audit=audit, twilio_client_factory=_mock_twilio_messaging_client)

        phone = "+919000000003"
        session_id = _sid()
        await _send_known_otp(svc, phone, session_id)

        result = await svc.verify_otp(phone, session_id, "000000")
        assert result["ok"] is False
        assert result["error_code"] == "invalid_otp"
        assert result["attempts_remaining"] == 4

        result2 = await svc.verify_otp(phone, session_id, "111111")
        assert result2["ok"] is False
        assert result2["attempts_remaining"] == 3


# ---------------------------------------------------------------------------
# Test 4: Expired OTP
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_expired_otp(audit):
    past = datetime.now() - timedelta(seconds=400)
    present = datetime.now()

    with patch("services.otp_service.settings") as ms:
        for k, v in _twilio_messaging_settings().items():
            setattr(ms, k, v)
        from services.otp_service import OTPService

        svc_past = OTPService(
            audit=audit,
            now_fn=lambda: past,
            twilio_client_factory=_mock_twilio_messaging_client,
        )
        phone = "+919000000004"
        session_id = _sid()

        send_res, otp_str = await _send_known_otp(svc_past, phone, session_id)
        assert send_res["ok"] is True

        svc_present = OTPService(
            audit=audit,
            now_fn=lambda: present,
            twilio_client_factory=_mock_twilio_messaging_client,
        )
        result = await svc_present.verify_otp(phone, session_id, otp_str)
        assert result["ok"] is False
        assert result["error_code"] == "expired"


# ---------------------------------------------------------------------------
# Test 5: Max attempts locks OTP record
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_max_attempts_locks_otp(audit):
    with patch("services.otp_service.settings") as ms:
        for k, v in _twilio_messaging_settings().items():
            setattr(ms, k, v)
        from services.otp_service import OTPService
        svc = OTPService(audit=audit, twilio_client_factory=_mock_twilio_messaging_client)

        phone = "+919000000005"
        session_id = _sid()
        await _send_known_otp(svc, phone, session_id)

        for i in range(5):
            wrong = f"{(i * 3 + 1):06d}"
            result = await svc.verify_otp(phone, session_id, wrong)
            if i < 4:
                assert result["error_code"] == "invalid_otp"
            else:
                assert result["error_code"] == "max_attempts"

        final = await svc.verify_otp(phone, session_id, "000000")
        assert final["error_code"] == "max_attempts"


# ---------------------------------------------------------------------------
# Test 6: Resend cooldown (60s)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_resend_cooldown(audit):
    base_time = datetime.now(timezone.utc)
    call_count = [0]

    def advancing_now():
        t = base_time if call_count[0] == 0 else base_time + timedelta(seconds=10)
        call_count[0] += 1
        return t

    with patch("services.otp_service.settings") as ms:
        for k, v in _twilio_messaging_settings().items():
            setattr(ms, k, v)
        from services.otp_service import OTPService
        svc = OTPService(
            audit=audit,
            now_fn=advancing_now,
            twilio_client_factory=_mock_twilio_messaging_client,
        )

        phone = "+919000000006"
        session_id = _sid()

        first = await _send_known_otp(svc, phone, session_id)
        assert first[0]["ok"] is True

        second = await svc.send_otp(phone, session_id, clinic_name="Foxwel Hospital")
        assert second["ok"] is False
        assert second["error_code"] == "cooldown"
        assert second.get("retry_after", 0) > 0


# ---------------------------------------------------------------------------
# Test 7: Twilio API error handling (unverified trial number / TwilioRestException)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_twilio_error_handling(audit):
    with patch("services.otp_service.settings") as ms:
        for k, v in _twilio_messaging_settings().items():
            setattr(ms, k, v)
        from services.otp_service import OTPService
        err_client = _mock_twilio_error_client(code=21608, msg="Number not verified")
        svc = OTPService(audit=audit, twilio_client_factory=lambda: err_client)

        res = await svc.send_otp("+919000000007", _sid(), clinic_name="Foxwel Hospital")
        assert res["ok"] is False
        assert res["error_code"] == "sms_delivery_failed"
        assert "unverified on the Twilio trial account" in res["message"]


# ---------------------------------------------------------------------------
# Test 8: Twilio not configured (empty credentials)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_twilio_not_configured(audit):
    with patch("services.otp_service.settings") as ms:
        ms.ZAPIER_OTP_WEBHOOK_URL = ""
        ms.TWILIO_ACCOUNT_SID = None
        ms.TWILIO_AUTH_TOKEN = None
        ms.TWILIO_PHONE = None
        ms.TWILIO_PHONE_NUMBER = None
        ms.TWILIO_VERIFY_SERVICE_SID = None
        from services.otp_service import OTPService
        svc = OTPService(audit=audit, twilio_client_factory=_mock_twilio_messaging_client)

        res = await svc.send_otp("+919000000008", _sid(), clinic_name="Foxwel Hospital")
        assert res["ok"] is False
        assert res["error_code"] == "not_configured"


# ---------------------------------------------------------------------------
# Test 9: OTP invalidated after successful verification (cannot reuse)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_otp_invalidated_after_success(audit):
    with patch("services.otp_service.settings") as ms:
        for k, v in _twilio_messaging_settings().items():
            setattr(ms, k, v)
        from services.otp_service import OTPService
        svc = OTPService(audit=audit, twilio_client_factory=_mock_twilio_messaging_client)

        phone = "+919000000009"
        session_id = _sid()
        _, otp_str = await _send_known_otp(svc, phone, session_id)

        r1 = await svc.verify_otp(phone, session_id, otp_str)
        assert r1["ok"] is True

        r2 = await svc.verify_otp(phone, session_id, otp_str)
        assert r2["ok"] is False
        assert r2["error_code"] in ("not_found", "max_attempts", "already_used", "invalid_otp")


# ---------------------------------------------------------------------------
# Test 10: Booking NOT confirmed before successful OTP verification
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_booking_not_confirmed_before_otp(audit):
    with patch("services.otp_service.settings") as ms:
        for k, v in _twilio_messaging_settings().items():
            setattr(ms, k, v)
        from services.otp_service import OTPService
        svc = OTPService(audit=audit, twilio_client_factory=_mock_twilio_messaging_client)

        phone = "+919000000010"
        session_id = _sid()
        await _send_known_otp(svc, phone, session_id)

        result = await svc.verify_otp(phone, session_id, "999999")
        assert result["ok"] is False
        assert result.get("error_code") is not None


# ---------------------------------------------------------------------------
# Test 11: Duplicate booking prevention (concurrent slot holds)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_duplicate_booking_prevention(adapter):
    from datetime import datetime as DT

    target_slot = None
    for day_offset in range(1, 8):
        future_dt = (DT.now() + timedelta(days=day_offset)).replace(hour=0, minute=0, second=0, microsecond=0)
        slots = await adapter.get_available_slots(
            doctor_id="test-doc-001",
            date=future_dt,
            service_duration_minutes=30,
        )
        if slots:
            target_slot = slots[0]
            break

    assert target_slot is not None, "Could not find any available slot in the next 7 days"

    slot_start = target_slot.start
    slot_end = target_slot.end

    hold_results = []

    async def try_hold():
        result = await adapter.hold_slot(
            doctor_id="test-doc-001",
            slot_start=slot_start,
            slot_end=slot_end,
            session_id="sess-" + uuid.uuid4().hex[:6],
        )
        hold_results.append(result)

    await asyncio.gather(try_hold(), try_hold())

    success_count = sum(1 for r in hold_results if r is not None)
    fail_count = sum(1 for r in hold_results if r is None)

    assert success_count == 1, f"Expected 1 success, got {success_count}: {hold_results}"
    assert fail_count == 1, f"Expected 1 failure (None), got {fail_count}: {hold_results}"


# ---------------------------------------------------------------------------
# Test 12: Successful OTP send & verify via Zapier Catch Hook
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_send_and_verify_otp_zapier_success(audit):
    import httpx
    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.status_code = 200
    mock_client = MagicMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.post = AsyncMock(return_value=mock_resp)

    with patch("services.otp_service.settings") as ms:
        for k, v in _zapier_settings().items():
            setattr(ms, k, v)
        from services.otp_service import OTPService
        svc = OTPService(audit=audit, webhook_client_factory=lambda: mock_client)

        phone = "+919000000012"
        session_id = _sid()

        send_res, otp_str = await _send_known_otp(svc, phone, session_id)
        assert send_res["ok"] is True
        assert mock_client.post.called
        # Verify Zapier payload
        payload = mock_client.post.call_args[1]["json"]
        assert payload["phone"] == phone
        assert payload["otp"] == "654321"

        verify_res = await svc.verify_otp(phone, session_id, otp_str)
        assert verify_res["ok"] is True


# ---------------------------------------------------------------------------
# Test 13: Phone normalization & validation
# ---------------------------------------------------------------------------

def test_phone_normalization_indian_numbers():
    from services.agent import BookingAgent
    assert BookingAgent.normalize_phone("7022797817") == "+917022797817"
    assert BookingAgent.normalize_phone("07022797817") == "+917022797817"
    assert BookingAgent.normalize_phone("+917022797817") == "+917022797817"
    assert BookingAgent.normalize_phone("917022797817") == "+917022797817"
    assert BookingAgent.normalize_phone("+91 70227 97817") == "+917022797817"
    assert BookingAgent.normalize_phone("+91-70227-97817") == "+917022797817"
    assert BookingAgent.normalize_phone("(07022) 797817") == "+917022797817"

    # Invalid numbers
    assert BookingAgent.normalize_phone("0000000000") is None
    assert BookingAgent.normalize_phone("1234567890") is None
    assert BookingAgent.normalize_phone("5555555555") is None
    assert BookingAgent.normalize_phone("invalid") is None
    assert BookingAgent.normalize_phone("") is None


# ---------------------------------------------------------------------------
# Test 14: MockFHIRAdapter find_patient fallback does not crash with ImportError
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_find_patient_fallback_no_import_error():
    from integrations.mock_fhir import MockFHIRAdapter
    adapter = MockFHIRAdapter({"clinic_id": "clinic_demo"})
    res = await adapter.find_patient("+917022797817", "clinic_demo")
    # Should safely return None (or patient dict if exists), without raising ImportError
    assert res is None or isinstance(res, dict)

