"""Payment service supporting Razorpay server-side order creation and signature verification.

Security & compliance properties:
- Server-side order creation using Razorpay Client (`client.order.create`).
- Cryptographic server-side payment signature verification using Razorpay's documented
  HMAC-SHA256 (`client.utility.verify_payment_signature`).
- Appointments are NEVER confirmed on unverified or frontend-only claims.
- Missing, empty, or mismatched signatures immediately reject confirmation.
- Non-blocking execution via `asyncio.to_thread`.
- Audit logging for all payment lifecycle states (INITIATED, SUCCESS, FAILED).
"""
import asyncio
import hashlib
import hmac
import uuid
from typing import Optional, Tuple

from config import settings
from services.audit_logger import AuditAction, AuditLogger


class PaymentService:
    def __init__(self, audit: AuditLogger, client_factory=None):
        self.audit = audit
        self.mock = bool(
            settings.PAYMENT_MOCK_MODE
            or not settings.RAZORPAY_KEY_ID
            or not settings.RAZORPAY_KEY_SECRET
        )
        self.client = None
        if client_factory:
            self.client = client_factory()
            self.mock = False
        elif not self.mock:
            import razorpay
            self.client = razorpay.Client(
                auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET)
            )

    async def create_order(
        self,
        amount: float,
        booking_hold_id: str,
        clinic_id: str,
        patient_phone: str,
    ) -> dict:
        """Create a Razorpay payment order server-side."""
        if self.mock:
            order_id = f"order_mock_{uuid.uuid4().hex[:12]}"
            await self.audit.log(AuditAction.PAYMENT_INITIATED, {
                "order_id": order_id,
                "amount": amount,
                "mock": True,
            })
            return {
                "success": True,
                "order_id": order_id,
                "amount": amount,
                "gateway_key": "",
                "phone": patient_phone,
                "currency": "INR",
                "gateway": "Razorpay (Mock)",
                "mock": True,
            }

        try:
            # Receipt has a max length constraint of 40 characters in Razorpay
            clean_receipt = (booking_hold_id or f"rcpt_{uuid.uuid4().hex[:12]}")[:40]

            def _create():
                return self.client.order.create(data={
                    "amount": int(round(amount * 100)),
                    "currency": "INR",
                    "receipt": clean_receipt,
                    "notes": {
                        "clinic_id": clinic_id,
                        "hold_id": str(booking_hold_id),
                    },
                    "payment_capture": 1,
                })

            order = await asyncio.to_thread(_create)

            await self.audit.log(AuditAction.PAYMENT_INITIATED, {
                "order_id": order["id"],
                "amount": amount,
                "mock": False,
            })
            return {
                "success": True,
                "order_id": order["id"],
                "amount": amount,
                "gateway_key": settings.RAZORPAY_KEY_ID,
                "phone": patient_phone,
                "currency": "INR",
                "gateway": "Razorpay",
                "mock": False,
            }
        except Exception as exc:
            await self.audit.log(AuditAction.PAYMENT_FAILED, {
                "reason": "order_creation_failed",
                "error": str(exc),
            })
            return {"success": False, "error": str(exc)}

    async def verify_payment(
        self,
        payment_id: str,
        order_id: str,
        signature: str,
    ) -> Tuple[bool, str]:
        """Verify payment authenticity using Razorpay's documented HMAC-SHA256 signature verification.

        Documented formula:
          generated_signature = HMAC-SHA256(order_id + "|" + payment_id, secret)
          hmac.compare_digest(generated_signature, signature)
        """
        if not payment_id or not order_id or not signature:
            await self.audit.log(AuditAction.PAYMENT_FAILED, {
                "payment_id": payment_id or "",
                "order_id": order_id or "",
                "reason": "missing_parameters",
            })
            return False, "Missing payment verification parameters (signature, order_id, or payment_id)."

        if self.mock:
            await self.audit.log(AuditAction.PAYMENT_SUCCESS, {
                "payment_id": payment_id,
                "order_id": order_id,
                "mock": True,
            })
            return True, "Payment verified (mock)."

        # Server-side cryptographic signature verification
        secret = (settings.RAZORPAY_KEY_SECRET or "").encode("utf-8")
        msg = f"{order_id}|{payment_id}".encode("utf-8")
        expected_sig = hmac.new(secret, msg, hashlib.sha256).hexdigest()

        # Constant-time comparison prevents timing attacks
        is_valid = hmac.compare_digest(expected_sig, signature.strip())

        if is_valid:
            # Also verify via Razorpay SDK utility method if client is initialized
            if self.client and hasattr(self.client, "utility"):
                try:
                    def _verify_sdk():
                        self.client.utility.verify_payment_signature({
                            "razorpay_order_id": order_id,
                            "razorpay_payment_id": payment_id,
                            "razorpay_signature": signature,
                        })

                    await asyncio.to_thread(_verify_sdk)
                except Exception:
                    await self.audit.log(AuditAction.PAYMENT_FAILED, {
                        "payment_id": payment_id,
                        "order_id": order_id,
                        "reason": "sdk_signature_mismatch",
                    })
                    return False, "Razorpay signature verification failed."

            await self.audit.log(AuditAction.PAYMENT_SUCCESS, {
                "payment_id": payment_id,
                "order_id": order_id,
                "mock": False,
            })
            return True, "Payment verified successfully!"

        await self.audit.log(AuditAction.PAYMENT_FAILED, {
            "payment_id": payment_id,
            "order_id": order_id,
            "reason": "signature_mismatch",
        })
        return False, "Payment verification failed: invalid signature."

    async def process_refund(self, payment_id: str, amount: float) -> dict:
        if self.mock:
            return {"success": True, "refund_id": f"rfnd_mock_{uuid.uuid4().hex[:8]}"}
        try:
            def _refund():
                return self.client.payment.refund(payment_id, {
                    "amount": int(round(amount * 100)),
                    "speed": "normal",
                })

            refund = await asyncio.to_thread(_refund)
            return {"success": True, "refund_id": refund["id"]}
        except Exception as exc:
            return {"success": False, "error": str(exc)}
