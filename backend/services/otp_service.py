"""Secure OTP service supporting both Zapier Webhooks and Direct Twilio API.

Supported Delivery Modes:
1. Zapier Catch Hook -> Twilio SMS (when ZAPIER_OTP_WEBHOOK_URL is configured).
2. Direct Twilio Verify API (when TWILIO_VERIFY_SERVICE_SID is configured).
3. Direct Twilio Programmable Messaging (when TWILIO_ACCOUNT_SID, AUTH_TOKEN, and PHONE are configured).

Security Properties:
- Cryptographic 6-digit generation (secrets.randbelow).
- PBKDF2-HMAC-SHA256 salted hashing with unique 16-byte random salt.
- Constant-time verification (hmac.compare_digest).
- 5-minute expiry, 5 max attempts, 60s cooldown, 5 sends/hour rate limit.
- One-time invalidation immediately upon successful verification.
- Plaintext OTP is never stored in DB, logs, or API responses.
"""
import asyncio
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import httpx
from sqlalchemy import and_, select, update

from config import settings
from integrations.lock import get_lock_manager
from models.database import OTPRecord, async_session
from services.audit_logger import AuditAction, AuditLogger

_PBKDF2_ITERATIONS = 100_000


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def mask_phone(phone: str) -> str:
    if not phone:
        return ""
    if len(phone) <= 4:
        return "*" * len(phone)
    prefix = phone[:3] if phone.startswith("+") and len(phone) > 7 else ""
    return f"{prefix}****{phone[-4:]}"


class OTPService:
    def __init__(
        self,
        audit: AuditLogger,
        now_fn: Optional[Callable[[], datetime]] = None,
        twilio_client_factory: Optional[Callable[[], Any]] = None,
        webhook_client_factory: Optional[Callable[[], httpx.AsyncClient]] = None,
    ):
        self.store = get_lock_manager()
        self.audit = audit
        self.expiry_seconds = int(settings.OTP_EXPIRY_SECONDS)
        self.max_attempts = int(settings.OTP_MAX_ATTEMPTS)
        self.cooldown_seconds = int(settings.OTP_RESEND_COOLDOWN_SECONDS)
        self.max_sends_per_hour = int(settings.OTP_MAX_SENDS_PER_HOUR)
        self.now_fn = now_fn or _utcnow_naive
        self._twilio_client_factory = twilio_client_factory
        self._webhook_client_factory = webhook_client_factory
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def _get_twilio_client(self) -> Any:
        if self._twilio_client_factory is not None:
            return self._twilio_client_factory()
        from twilio.rest import Client
        return Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)

    def _get_provider_mode(self) -> str:
        """Return 'verify', 'zapier', 'messaging', or 'unconfigured'."""
        # Direct Twilio Verify API takes top priority because it works globally and bypasses
        # carrier/trial template restrictions (such as Twilio Error 572006 for India).
        sid = getattr(settings, "TWILIO_ACCOUNT_SID", None)
        token = getattr(settings, "TWILIO_AUTH_TOKEN", None)
        if isinstance(sid, str) and sid and isinstance(token, str) and token:
            verify_sid = getattr(settings, "TWILIO_VERIFY_SERVICE_SID", None)
            if isinstance(verify_sid, str) and verify_sid.strip().startswith("VA"):
                return "verify"

        webhook_raw = getattr(settings, "ZAPIER_OTP_WEBHOOK_URL", "")
        if isinstance(webhook_raw, str):
            webhook_url = webhook_raw.strip()
            if webhook_url.startswith(("http://", "https://")) and "YOUR_" not in webhook_url:
                return "zapier"

        if isinstance(sid, str) and sid and isinstance(token, str) and token:
            phone = getattr(settings, "TWILIO_PHONE", None) or getattr(settings, "TWILIO_PHONE_NUMBER", None)
            if isinstance(phone, str) and phone:
                return "messaging"

        return "unconfigured"

    @staticmethod
    def _hash_otp(otp: str, salt_hex: str) -> str:
        pepper = (settings.OTP_HASH_SECRET or "").encode("utf-8")
        material = otp.encode("utf-8") + pepper
        salt = bytes.fromhex(salt_hex)
        return hashlib.pbkdf2_hmac("sha256", material, salt, _PBKDF2_ITERATIONS).hex()

    @staticmethod
    def _generate_otp() -> str:
        return f"{secrets.randbelow(1_000_000):06d}"

    def _handle_twilio_error(self, exc: Exception) -> tuple[str, str]:
        """Map Twilio exception to a safe (error_code, user_message) tuple."""
        code = getattr(exc, "code", None)
        status = getattr(exc, "status", None)

        if code == 21608:
            return (
                "sms_delivery_failed",
                "This phone number is unverified on the Twilio trial account. "
                "Please add it to Verified Caller IDs in the Twilio Console or use a verified number.",
            )
        if code in (21211, 21408, 21614, 60220):
            return (
                "invalid_phone",
                "The phone number format is invalid or cannot receive SMS. "
                "Please enter a valid mobile number with country code (e.g. +919876543210).",
            )
        if code == 20003 or status == 401:
            return (
                "auth_error",
                "Twilio authentication failed. Please verify TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN in .env.",
            )
        if code in (60202, 60203, 60212):
            return (
                "max_attempts",
                "Too many verification attempts for this code or number. Please wait a moment and request a new OTP.",
            )
        if code in (20429, 60207):
            return (
                "rate_limited",
                "Too many verification requests sent to this number. Please wait a few minutes before trying again.",
            )
        if code == 60200:
            return (
                "invalid_otp",
                "Invalid verification code. Please check the code and try again.",
            )

        return (
            "sms_delivery_failed",
            "Unable to deliver SMS via Twilio. Please check your phone number and try again.",
        )

    async def _post_to_zapier(self, payload: dict) -> tuple[bool, Optional[str], str]:
        webhook_url = (settings.ZAPIER_OTP_WEBHOOK_URL or "").strip()
        timeout = float(settings.OTP_WEBHOOK_TIMEOUT_SECONDS or 10.0)

        try:
            if self._webhook_client_factory is not None:
                async with self._webhook_client_factory() as client:
                    resp = await client.post(webhook_url, json=payload, timeout=timeout)
            else:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.post(webhook_url, json=payload)
        except httpx.TimeoutException:
            return (
                False,
                "zapier_unavailable",
                "The SMS verification service timed out while contacting Zapier. Please try again.",
            )
        except httpx.RequestError:
            return (
                False,
                "zapier_unavailable",
                "The SMS verification service is currently unreachable via Zapier. Please try again shortly.",
            )

        if resp.status_code >= 500:
            return (
                False,
                "zapier_unavailable",
                "Zapier returned a temporary server error. Please retry sending the OTP.",
            )
        if resp.status_code >= 400:
            return (
                False,
                "sms_delivery_failed",
                "Failed to deliver the SMS OTP via Zapier/Twilio. Please check your mobile number and retry.",
            )

        return True, None, "ok"

    async def send_otp(
        self,
        phone: str,
        session_id: str,
        clinic_name: str = "Foxwel Hospital",
    ) -> dict:
        if not phone or not session_id:
            return {
                "ok": False,
                "error_code": "invalid_request",
                "message": "Phone number and booking session are required.",
            }

        mode = self._get_provider_mode()
        if mode == "unconfigured":
            return {
                "ok": False,
                "error_code": "not_configured",
                "message": (
                    "SMS delivery is not configured. Please set ZAPIER_OTP_WEBHOOK_URL or "
                    "Twilio credentials (TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_PHONE) in .env."
                ),
            }

        lock = self._get_lock(f"send:{session_id}:{phone}")
        async with lock:
            now = self.now_fn()
            now_ts = now.timestamp()

            # 1. Resend cooldown check (per session + phone)
            cooldown_key = f"otp_cooldown:{session_id}:{phone}"
            cd = await self.store.get_hold(cooldown_key)
            if cd:
                until_ts = float(cd.get("until_ts", 0))
                remaining = int(max(0, round(until_ts - now_ts)))
                if remaining > 0:
                    await self.audit.log(AuditAction.OTP_FAILED, {
                        "phone": phone[-4:],
                        "reason": "resend_cooldown",
                        "retry_after": remaining,
                    })
                    return {
                        "ok": False,
                        "error_code": "cooldown",
                        "retry_after": remaining,
                        "cooldown_seconds": self.cooldown_seconds,
                        "message": f"Please wait {remaining} second(s) before requesting a new OTP.",
                    }

            # 2. Hourly rate limit check (per phone across sessions)
            rate_key = f"otp_rate:{phone}"
            rate = await self.store.get_hold(rate_key)
            send_count = int(rate.get("count", 0)) if rate else 0
            if send_count >= self.max_sends_per_hour:
                await self.audit.log(AuditAction.OTP_FAILED, {
                    "phone": phone[-4:],
                    "reason": "hourly_rate_limit",
                })
                return {
                    "ok": False,
                    "error_code": "rate_limited",
                    "message": "Too many OTP requests for this mobile number. Please try again later.",
                }

            # 3. Dispatch OTP via active provider
            salt_hex = secrets.token_hex(16)
            expires_at = now + timedelta(seconds=self.expiry_seconds)
            expiry_mins = max(1, round(self.expiry_seconds / 60))

            if mode == "zapier":
                # Zapier Webhook delivery
                otp = self._generate_otp()
                sms_message = (
                    f"Your {clinic_name} appointment verification code is {otp}. "
                    f"It expires in {expiry_mins} minute(s). Do not share this code with anyone."
                )
                payload = {
                    "phone": phone,
                    "to": phone,
                    "message": sms_message,
                    "otp": otp,
                    "clinic_name": clinic_name,
                    "purpose": "appointment_otp",
                    "session_id": session_id,
                }
                delivered, err_code, err_msg = await self._post_to_zapier(payload)
                if not delivered:
                    await self.audit.log(AuditAction.OTP_FAILED, {
                        "phone": phone[-4:],
                        "reason": err_code or "delivery_failed",
                        "provider": "zapier",
                    })
                    return {
                        "ok": False,
                        "error_code": err_code or "sms_delivery_failed",
                        "message": err_msg,
                    }
                otp_hash = self._hash_otp(otp, salt_hex)

            elif mode == "verify":
                # Twilio Verify Service API
                service_sid = settings.TWILIO_VERIFY_SERVICE_SID
                try:
                    def _send_verify():
                        client = self._get_twilio_client()
                        return client.verify.v2.services(service_sid).verifications.create(
                            to=phone,
                            channel="sms",
                        )

                    await asyncio.to_thread(_send_verify)
                except Exception as exc:
                    err_code, err_msg = self._handle_twilio_error(exc)
                    await self.audit.log(AuditAction.OTP_FAILED, {
                        "phone": phone[-4:],
                        "reason": err_code,
                        "provider": "twilio_verify",
                    })
                    return {
                        "ok": False,
                        "error_code": err_code,
                        "message": err_msg,
                    }
                otp_hash = "twilio_verify"

            else:
                # Twilio Programmable Messaging API
                otp = self._generate_otp()
                from_phone = settings.TWILIO_PHONE or settings.TWILIO_PHONE_NUMBER
                sms_message = (
                    f"Your {clinic_name} appointment verification code is {otp}. "
                    f"It expires in {expiry_mins} minute(s). Do not share this code with anyone."
                )
                try:
                    def _send_sms():
                        client = self._get_twilio_client()
                        return client.messages.create(
                            body=sms_message,
                            from_=from_phone,
                            to=phone,
                        )

                    await asyncio.to_thread(_send_sms)
                except Exception as exc:
                    err_code, err_msg = self._handle_twilio_error(exc)
                    await self.audit.log(AuditAction.OTP_FAILED, {
                        "phone": phone[-4:],
                        "reason": err_code,
                        "provider": "twilio_messaging",
                    })
                    return {
                        "ok": False,
                        "error_code": err_code,
                        "message": err_msg,
                    }
                otp_hash = self._hash_otp(otp, salt_hex)

            # 4. Save record to DB (never stores plaintext OTP)
            async with async_session() as db:
                await db.execute(
                    update(OTPRecord)
                    .where(and_(
                        OTPRecord.session_id == session_id,
                        OTPRecord.phone == phone,
                        OTPRecord.invalidated == False,  # noqa: E712
                    ))
                    .values(invalidated=True)
                )
                db.add(OTPRecord(
                    session_id=session_id,
                    phone=phone,
                    otp_hash=otp_hash,
                    otp_salt=salt_hex,
                    attempts=0,
                    max_attempts=self.max_attempts,
                    expires_at=expires_at,
                    invalidated=False,
                    created_at=now,
                ))
                await db.commit()

            # 5. Set cooldown & rate limits in lock store
            await self.store.set_hold(
                cooldown_key,
                {"until_ts": now_ts + self.cooldown_seconds},
                self.cooldown_seconds,
            )
            await self.store.set_hold(
                rate_key,
                {"count": send_count + 1},
                3600,
            )

            await self.audit.log(AuditAction.OTP_SENT, {
                "phone": phone[-4:],
                "provider": mode,
                "expiry_seconds": self.expiry_seconds,
            })

            return {
                "ok": True,
                "message": (
                    f"A 6-digit verification code has been sent to {mask_phone(phone)}. "
                    f"It expires in {expiry_mins} minutes."
                ),
                "cooldown_seconds": self.cooldown_seconds,
                "expiry_seconds": self.expiry_seconds,
                "max_attempts": self.max_attempts,
                "attempts_remaining": self.max_attempts,
            }

    async def verify_otp(
        self,
        phone: str,
        session_id: str,
        entered_otp: str,
    ) -> dict:
        if not phone or not session_id:
            return {
                "ok": False,
                "error_code": "invalid_request",
                "message": "Phone number and booking session are required.",
            }

        code = (entered_otp or "").strip()
        lock = self._get_lock(f"verify:{session_id}:{phone}")
        async with lock:
            now = self.now_fn()
            async with async_session() as db:
                res = await db.execute(
                    select(OTPRecord)
                    .where(and_(
                        OTPRecord.session_id == session_id,
                        OTPRecord.phone == phone,
                    ))
                    .order_by(OTPRecord.invalidated.asc(), OTPRecord.created_at.desc())
                    .limit(1)
                )
                record = res.scalar_one_or_none()

                if not record:
                    await self.audit.log(AuditAction.OTP_FAILED, {
                        "phone": phone[-4:],
                        "reason": "not_found",
                    })
                    return {
                        "ok": False,
                        "error_code": "not_found",
                        "message": "No active OTP found for this session. Please request a new OTP.",
                    }

                if record.verified_at is not None or record.invalidated:
                    reason = "max_attempts" if record.attempts >= record.max_attempts else "already_used"
                    await self.audit.log(AuditAction.OTP_FAILED, {
                        "phone": phone[-4:],
                        "reason": reason,
                    })
                    msg = (
                        "Too many incorrect OTP attempts. Please request a new OTP."
                        if reason == "max_attempts"
                        else "This OTP is no longer valid. Please request a new OTP."
                    )
                    return {
                        "ok": False,
                        "error_code": reason,
                        "attempts_remaining": 0,
                        "message": msg,
                    }

                if now > record.expires_at:
                    record.invalidated = True
                    await db.commit()
                    await self.audit.log(AuditAction.OTP_FAILED, {
                        "phone": phone[-4:],
                        "reason": "expired",
                    })
                    return {
                        "ok": False,
                        "error_code": "expired",
                        "attempts_remaining": 0,
                        "message": "Your OTP has expired (5-minute limit). Please request a new OTP.",
                    }

                if record.attempts >= record.max_attempts:
                    record.invalidated = True
                    await db.commit()
                    await self.audit.log(AuditAction.OTP_FAILED, {
                        "phone": phone[-4:],
                        "reason": "max_attempts",
                    })
                    return {
                        "ok": False,
                        "error_code": "max_attempts",
                        "attempts_remaining": 0,
                        "message": "Too many incorrect verification attempts. Please request a new OTP.",
                    }

                # Check code verification
                record.attempts += 1
                mode = self._get_provider_mode()

                if mode == "verify" or record.otp_hash == "twilio_verify":
                    # Verify via Twilio Verify API
                    service_sid = settings.TWILIO_VERIFY_SERVICE_SID
                    try:
                        def _check_verify():
                            client = self._get_twilio_client()
                            return client.verify.v2.services(service_sid).verification_checks.create(
                                to=phone,
                                code=code,
                            )

                        check = await asyncio.to_thread(_check_verify)
                        is_match = getattr(check, "status", "") == "approved"
                    except Exception:
                        is_match = False
                else:
                    # Verify via constant-time hash comparison (Zapier or Programmable Messaging)
                    format_ok = bool(re.fullmatch(r"\d{6}", code))
                    candidate_hash = self._hash_otp(code, record.otp_salt) if format_ok else ""
                    is_match = format_ok and hmac.compare_digest(candidate_hash, record.otp_hash)

                if is_match:
                    record.verified_at = now
                    record.invalidated = True
                    await db.commit()
                    await self.audit.log(AuditAction.OTP_VERIFIED, {
                        "phone": phone[-4:],
                    })
                    return {
                        "ok": True,
                        "message": "Phone number verified successfully!",
                    }

                remaining = max(0, record.max_attempts - record.attempts)
                if remaining == 0:
                    record.invalidated = True
                await db.commit()

                await self.audit.log(AuditAction.OTP_FAILED, {
                    "phone": phone[-4:],
                    "reason": "wrong_otp",
                    "attempts_remaining": remaining,
                })

                if remaining == 0:
                    return {
                        "ok": False,
                        "error_code": "max_attempts",
                        "attempts_remaining": 0,
                        "message": (
                            "Incorrect OTP. Maximum verification attempts (5) reached. "
                            "Please request a new OTP."
                        ),
                    }

                return {
                    "ok": False,
                    "error_code": "invalid_otp",
                    "attempts_remaining": remaining,
                    "message": f"Invalid OTP. {remaining} verification attempt(s) remaining.",
                }
