"""WebSocket chat router.

One persistent socket per visitor. The socket owns a BookingAgent state
machine plus OTP / payment / notification services, and translates the
typed agent results into JSON frames the widget understands.
"""
import re
import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from config import settings
from integrations.factory import get_adapter
from models.database import Clinic, async_session
from services.agent import BookingAgent
from services.audit_logger import AuditAction, AuditLogger
from services.notification_service import NotificationService
from services.otp_service import OTPService, mask_phone
from services.payment_service import PaymentService
from services.queue_intelligence import QueueIntelligenceEngine

router = APIRouter()


async def _load_clinic(clinic_id: str):
    async with async_session() as session:
        return await session.get(Clinic, clinic_id)


def _make_adapter(clinic, clinic_id: str):
    return get_adapter(
        clinic.integration_type if clinic else "mock_fhir",
        {"clinic_id": clinic_id},
    )


async def _post_process(agent: BookingAgent, result: dict,
                        payment_service: PaymentService,
                        otp_service: OTPService) -> dict:
    """Enrich agent results that need side effects (OTP send / order create)."""
    rtype = result.get("type")

    if rtype == "otp_required":
        phone = agent.state.get("phone")
        if phone:
            clinic_name = agent.clinic.name if agent.clinic else "Foxwel Hospital"
            otp_res = await otp_service.send_otp(
                phone, agent.session_id, clinic_name=clinic_name
            )
            if not otp_res.get("ok"):
                # If OTP delivery failed, revert stage so patient details can be corrected / resubmitted
                agent.state["stage"] = "awaiting_patient_details"
            result.update({
                "phone": mask_phone(phone),
                "sent": otp_res["ok"],
                "message": otp_res["message"],
                "error_code": otp_res.get("error_code"),
                "retry_after": otp_res.get("retry_after"),
                "cooldown_seconds": otp_res.get("cooldown_seconds", settings.OTP_RESEND_COOLDOWN_SECONDS),
                "expiry_seconds": otp_res.get("expiry_seconds", settings.OTP_EXPIRY_SECONDS),
                "max_attempts": otp_res.get("max_attempts", settings.OTP_MAX_ATTEMPTS),
            })
        return result

    if rtype == "payment_required":
        if not agent.state.get("phone_verified"):
            return {
                "type": "bot_message",
                "text": "OTP verification is required before proceeding.",
            }
        payment = result.get("payment", {})
        order = await payment_service.create_order(
            payment.get("amount", 0), agent.state.get("hold_id") or "",
            agent.clinic_id, agent.state.get("phone", ""),
        )
        if order.get("success"):
            agent.state["payment_order_id"] = order.get("order_id", "")
            payment.update({
                "order_id": order.get("order_id", ""),
                "gateway_key": order.get("gateway_key", ""),
                "phone": order.get("phone", agent.state.get("phone", "")),
                "gateway": order.get("gateway", payment.get("gateway")),
                "mock": order.get("mock", True),
            })
            result["payment"] = payment
        else:
            return {"type": "bot_message",
                    "text": "Payment could not be started: "
                            + order.get("error", "unknown error")}
        return result

    return result


async def _confirm_locked_booking(agent: BookingAgent, adapter,
                                  notifier: NotificationService,
                                  audit: AuditLogger,
                                  payment_id: str) -> dict:
    """Confirm a held slot only when phone OTP verification has succeeded."""
    if not agent.state.get("phone_verified"):
        return {
            "type": "bot_message",
            "text": "OTP verification is required before confirming your appointment.",
        }

    existing_ref = agent.state.get("booking_reference")
    if existing_ref:
        slot = agent.state.get("selected_slot") or {}
        fee, service_name = await agent.get_fee()
        start = datetime.fromisoformat(slot["start"])
        end = datetime.fromisoformat(slot["end"])
        phone = agent.state.get("phone", "")
        from urllib.parse import quote
        receipt_url = f"/api/v1/receipts/{existing_ref}/download?phone={quote(phone)}" if phone else None
        return {
            "type": "booking_confirmed",
            "otp_verified": True,
            "booking": {
                "reference": existing_ref,
                "doctor": agent.state.get("doctor_name", "Doctor"),
                "service": service_name,
                "amount": fee,
                "date": start.strftime("%A, %B %d, %Y"),
                "time": start.strftime("%I:%M %p"),
                "start_iso": start.isoformat(),
                "end_iso": end.isoformat(),
                "location": agent.clinic.name if agent.clinic else "Foxwel Hospital",
                "receipt_url": receipt_url,
            },
        }

    fee, service_name = await agent.get_fee()
    reference = await adapter.confirm_booking(
        agent.state.get("hold_id"),
        agent.state.get("patient_id"),
        payment_id,
        fee,
        agent.state.get("service_id"),
        problem_description=agent.state.get("problem_description"),
    )
    if not reference:
        hold_id = agent.state.get("hold_id")
        if hold_id:
            await adapter.release_slot(hold_id)
            agent.state["hold_id"] = None
        retry_slots = await agent.show_available_slots_for_selected_doctor(
            "Sorry, that slot just became unavailable. Please select another available slot:"
        )
        retry_slots["otp_verified"] = True
        retry_slots["slot_unavailable"] = True
        return retry_slots

    agent.state.update({
        "payment_completed": True,
        "booking_reference": reference,
        "stage": "done",
    })
    slot = agent.state.get("selected_slot") or {}
    start = datetime.fromisoformat(slot["start"])
    end = datetime.fromisoformat(slot["end"])

    phone = agent.state.get("phone", "")
    receipt_url = None
    receipt_number = None
    try:
        from urllib.parse import quote
        from services.receipt_service import ReceiptService
        rcpt, _ = await ReceiptService.get_or_create_receipt(
            booking_reference=reference,
            requesting_phone=phone,
            require_phone_auth=False,
        )
        receipt_number = rcpt.receipt_number
        receipt_url = f"/api/v1/receipts/{reference}/download?phone={quote(phone)}"
    except Exception as exc:
        print(f"[WARN] Receipt generation on confirmation failed: {exc}")
        if phone:
            from urllib.parse import quote
            receipt_url = f"/api/v1/receipts/{reference}/download?phone={quote(phone)}"

    booking = {
        "reference": reference,
        "doctor": agent.state.get("doctor_name", "Doctor"),
        "service": service_name,
        "amount": fee,
        "date": start.strftime("%A, %B %d, %Y"),
        "time": start.strftime("%I:%M %p"),
        "start_iso": start.isoformat(),
        "end_iso": end.isoformat(),
        "location": agent.clinic.name if agent.clinic else "Foxwel Hospital",
        "receipt_url": receipt_url,
        "receipt_number": receipt_number,
    }
    try:
        await notifier.send_confirmation(booking, agent.state.get("phone", ""))
    except Exception as exc:  # notifications must never break the booking
        print(f"[WARN] notification failed: {exc}")

    await audit.log(AuditAction.BOOKING_CONFIRMED, {
        "reference": reference, "amount": fee,
        "doctor": booking["doctor"], "service": service_name,
    })

    return {"type": "booking_confirmed", "otp_verified": True, "booking": booking}


async def _finalize_verified_booking(agent: BookingAgent, adapter,
                                     payment_service: PaymentService,
                                     otp_service: OTPService,
                                     notifier: NotificationService,
                                     audit: AuditLogger) -> dict:
    """After OTP verification: verify slot is still available, lock atomically, and confirm."""
    if not agent.state.get("phone_verified"):
        return {
            "type": "bot_message",
            "text": "OTP verification is required before confirming your appointment.",
        }

    if agent.state.get("booking_reference"):
        return await _confirm_locked_booking(
            agent, adapter, notifier, audit,
            payment_id=f"otp_verified_{agent.session_id}",
        )

    slot = agent.state.get("selected_slot") or {}
    if not slot.get("start") or not slot.get("end"):
        return await agent.show_available_slots_for_selected_doctor(
            "Please select an available slot:"
        )

    doctor_id = slot.get("doctor_id") or agent.state.get("doctor_id")
    start = datetime.fromisoformat(slot["start"])
    end = datetime.fromisoformat(slot["end"])

    # Atomically acquire slot lock & verify slot wasn't booked during OTP verification
    hold_id = await adapter.hold_slot(
        doctor_id, start, end, agent.session_id, settings.SLOT_HOLD_SECONDS
    )
    if not hold_id:
        retry_slots = await agent.show_available_slots_for_selected_doctor(
            "Your mobile number is verified! However, that slot just became "
            "unavailable during verification. Please choose another available slot:"
        )
        retry_slots["otp_verified"] = True
        retry_slots["slot_unavailable"] = True
        return retry_slots

    agent.state["hold_id"] = hold_id

    # Persist patient record only after OTP verification succeeds
    if not agent.state.get("patient_id"):
        existing = await adapter.find_patient(agent.state["phone"], agent.clinic_id)
        if existing:
            agent.state["patient_id"] = existing["id"]
        else:
            agent.state["patient_id"] = await adapter.create_patient(
                agent.clinic_id,
                agent.state.get("patient_name") or "Patient",
                agent.state["phone"],
            )

    # If real Razorpay gateway is configured, require payment before final confirmation
    if not settings.PAYMENT_MOCK_MODE and settings.RAZORPAY_KEY_ID:
        pay_frame = await _post_process(
            agent, await agent.proceed_to_payment(), payment_service, otp_service
        )
        pay_frame["otp_verified"] = True
        return pay_frame

    return await _confirm_locked_booking(
        agent, adapter, notifier, audit,
        payment_id=f"otp_verified_{uuid.uuid4().hex[:8]}",
    )


async def _confirm(agent: BookingAgent, adapter, payment_service,
                   notifier: NotificationService, audit: AuditLogger,
                   payment_id: str, order_id: str, signature: str) -> dict:
    if not agent.state.get("phone_verified"):
        return {
            "type": "bot_message",
            "text": "OTP verification is required before confirming your appointment.",
        }

    # Security check: verify order_id matches the one generated for this session
    expected_order_id = agent.state.get("payment_order_id")
    if expected_order_id and order_id != expected_order_id:
        await audit.log(AuditAction.PAYMENT_FAILED, {
            "order_id": order_id,
            "expected_order_id": expected_order_id,
            "reason": "order_id_mismatch",
        })
        return {
            "type": "bot_message",
            "text": "Payment verification failed: order ID does not match current session.",
        }

    ok, msg = await payment_service.verify_payment(payment_id, order_id, signature)
    if not ok:
        return {"type": "bot_message", "text": msg}
    return await _confirm_locked_booking(agent, adapter, notifier, audit, payment_id)


async def _dispatch(agent: BookingAgent, adapter, audit: AuditLogger,
                    otp_service: OTPService, payment_service: PaymentService,
                    notifier: NotificationService, data: dict) -> dict:
    mtype = (data or {}).get("type", "user_message")

    if mtype == "select_initial_option":
        opt = (data or {}).get("option", "book")
        if opt == "cancel":
            return await agent.start_cancel_flow()
        return await agent.start_booking_flow()

    if mtype == "start_booking":
        return await agent.start_booking_flow()

    if mtype == "start_cancellation":
        return await agent.start_cancel_flow()

    if mtype == "submit_cancel_reference":
        return await agent.handle_cancel_reference(data.get("reference", ""))

    if mtype == "submit_cancel_auth":
        return await agent.handle_cancel_auth(data.get("phone", ""))

    if mtype == "confirm_cancellation":
        return await agent.handle_cancel_confirm(data.get("confirmed", False))

    if mtype == "show_initial_menu":
        return agent.show_initial_menu()

    if mtype == "select_service":
        if data.get("description"):
            agent.state["problem_description"] = data.get("description")
        if data.get("body_region"):
            agent.state["body_region"] = data.get("body_region")
        return await agent.handle_select_service(data.get("service_id", ""))

    if mtype == "select_date":
        return await agent.handle_select_date(data.get("date", ""))

    if mtype == "select_doctor":
        return await agent.handle_select_doctor(data.get("doctor_id", ""))

    if mtype == "select_slot":
        result = await agent.handle_select_slot(data.get("slot_id", ""))
        if result.get("type") == "ready_to_confirm":
            return await _finalize_verified_booking(
                agent, adapter, payment_service, otp_service, notifier, audit
            )
        return await _post_process(agent, result, payment_service, otp_service)

    if mtype == "submit_patient_details":
        result = await agent.handle_patient_details(
            data.get("name", ""),
            data.get("phone", ""),
            consent=bool(data.get("consent", True)),
        )
        return await _post_process(agent, result, payment_service, otp_service)

    if mtype == "change_phone":
        if agent.state.get("booking_reference"):
            return {"type": "bot_message", "text": "Your booking is already confirmed."}
        agent.state["phone_verified"] = False
        agent.state["stage"] = "awaiting_patient_details"
        return {
            "type": "patient_details_required",
            "text": "Please enter your updated name and mobile number:",
            "patient_name": agent.state.get("patient_name") or "",
            "phone": "",
        }

    if mtype == "user_message":
        text = (data.get("text") or "").strip()
        if agent.state.get("stage") == "awaiting_otp":
            if re.fullmatch(r"\d{6}", text):
                data = {"type": "verify_otp", "otp": text}
                mtype = "verify_otp"
            elif text.lower() in ("resend", "resend otp", "resend code"):
                mtype = "resend_otp"
            else:
                result = await agent.process_message(text)
                return await _post_process(agent, result, payment_service, otp_service)
        else:
            result = await agent.process_message(text)
            return await _post_process(agent, result, payment_service, otp_service)

    if mtype == "consent_given":
        agent.set_consent(bool(data.get("consent", True)))
        await audit.log(AuditAction.CONSENT_GIVEN, {"consent": True})
        return {"type": "bot_message", "text": "Consent recorded. Thank you!"}

    if mtype == "verify_otp":
        if agent.state.get("booking_reference"):
            return await _confirm_locked_booking(
                agent, adapter, notifier, audit,
                payment_id=f"otp_verified_{agent.session_id}",
            )
        phone = agent.state.get("phone")
        if not phone:
            return {"type": "bot_message", "text": "Please enter your name and mobile number first."}
        res = await otp_service.verify_otp(phone, agent.session_id, data.get("otp", ""))
        if not res["ok"]:
            return {
                "type": "otp_verification_failed",
                "error_code": res.get("error_code"),
                "attempts_remaining": res.get("attempts_remaining", 0),
                "message": res["message"],
            }
        agent.state["phone_verified"] = True
        return await _finalize_verified_booking(
            agent, adapter, payment_service, otp_service, notifier, audit
        )

    if mtype == "resend_otp":
        if agent.state.get("booking_reference"):
            return {"type": "bot_message", "text": "Your booking is already confirmed."}
        phone = agent.state.get("phone")
        if not phone:
            return {"type": "bot_message", "text": "Please enter your name and mobile number first."}
        clinic_name = agent.clinic.name if agent.clinic else "Foxwel Hospital"
        res = await otp_service.send_otp(phone, agent.session_id, clinic_name=clinic_name)
        return {
            "type": "otp_required",
            "phone": mask_phone(phone),
            "sent": res["ok"],
            "error_code": res.get("error_code"),
            "retry_after": res.get("retry_after"),
            "cooldown_seconds": res.get("cooldown_seconds", settings.OTP_RESEND_COOLDOWN_SECONDS),
            "expiry_seconds": res.get("expiry_seconds", settings.OTP_EXPIRY_SECONDS),
            "max_attempts": res.get("max_attempts", settings.OTP_MAX_ATTEMPTS),
            "message": res["message"],
        }

    if mtype == "payment_success":
        return await _confirm(
            agent, adapter, payment_service, notifier, audit,
            data.get("payment_id", ""), data.get("order_id", ""),
            data.get("signature", ""),
        )

    if mtype == "payment_cancelled":
        if agent.state.get("hold_id") and not agent.state.get("booking_reference"):
            await adapter.release_slot(agent.state["hold_id"])
            agent.state["hold_id"] = None
        return await agent.show_available_slots_for_selected_doctor(
            "Payment cancelled. Would you like to select a slot again?"
        )

    if mtype == "set_language":
        agent.set_language(data.get("language", "en"))
        return {"type": "bot_message", "text": "Language updated.", "language": agent.language}

    if mtype == "symptom_selection":
        result = await agent.handle_symptom(
            data.get("region", ""), data.get("description", "")
        )
        return await _post_process(agent, result, payment_service, otp_service)

    if mtype == "queue_update":
        engine = QueueIntelligenceEngine(agent.clinic_id)
        info = await engine.get_queue_update(data.get("reference", ""))
        if not info:
            return {"type": "bot_message", "text": "Booking not found."}
        return {"type": "queue_update", **info}

    if mtype == "get_receipt":
        ref = data.get("reference") or agent.state.get("booking_reference")
        phone = data.get("phone") or agent.state.get("phone")
        if not ref:
            return {"type": "bot_message", "text": "Please provide your appointment booking reference."}
        try:
            from services.receipt_service import ReceiptService
            from urllib.parse import quote
            rcpt, _ = await ReceiptService.get_or_create_receipt(
                booking_reference=ref,
                requesting_phone=phone,
                require_phone_auth=bool(phone),
            )
            download_url = f"/api/v1/receipts/{ref}/download?phone={quote(phone or rcpt.patient_phone)}"
            return {
                "type": "receipt_details",
                "receipt_number": rcpt.receipt_number,
                "booking_id": ref,
                "amount": rcpt.amount,
                "currency": rcpt.currency,
                "payment_status": rcpt.payment_status,
                "download_url": download_url,
            }
        except Exception as e:
            return {"type": "bot_message", "text": f"Receipt not available: {str(e)}"}

    if mtype == "ping":
        return {"type": "pong"}

    return {"type": "bot_message", "text": "Sorry, I didn't understand that."}


@router.websocket("/ws/chat/{clinic_id}")
async def chat_ws(websocket: WebSocket, clinic_id: str,
                  session_id: str = None):
    await websocket.accept()
    clinic = await _load_clinic(clinic_id)
    if not clinic:
        await websocket.send_json({"type": "error", "message": "Clinic not found"})
        await websocket.close()
        return

    sid = session_id or f"sess_{uuid.uuid4().hex[:12]}"
    audit = AuditLogger(clinic_id, sid)
    adapter = _make_adapter(clinic, clinic_id)
    agent = BookingAgent(clinic_id, adapter, audit, sid, clinic=clinic)
    otp_service = OTPService(audit)
    payment_service = PaymentService(audit)
    notifier = NotificationService()

    greeting = (clinic.greeting or {}).get("en") if clinic.greeting else None
    initial_menu = agent.show_initial_menu(greeting)
    await websocket.send_json({
        "type": "connected",
        "session_id": sid,
        "clinic": {"id": clinic.id, "name": clinic.name,
                   "primary_color": clinic.primary_color,
                   "logo_url": clinic.logo_url},
        "greeting": initial_menu["text"],
        "options": initial_menu["options"],
        "initial_menu": True,
    })

    try:
        while True:
            data = await websocket.receive_json()
            try:
                result = await _dispatch(agent, adapter, audit, otp_service,
                                         payment_service, notifier, data)
            except Exception as exc:
                import traceback
                print(f"[WS ERROR] {type(exc).__name__}: {exc}")
                traceback.print_exc()
                result = {"type": "error",
                          "message": "Something went wrong. Please try again."}
            await websocket.send_json(result)
    except WebSocketDisconnect:
        # Release any unconfirmed hold so the slot returns to the pool.
        hold_id = agent.state.get("hold_id")
        if hold_id and not agent.state.get("payment_completed"):
            try:
                await adapter.release_slot(hold_id)
            except Exception:
                pass
    except Exception as exc:
        print(f"[WS FATAL] {exc}")
        try:
            await websocket.close()
        except Exception:
            pass


class ChatMessage(BaseModel):
    clinic_id: str = "clinic_demo"
    session_id: str = None
    text: str = ""


@router.post("/api/v1/chat/message")
async def chat_rest(payload: ChatMessage):
    """Stateless REST fallback for quick testing / curl.

    NOTE: booking requires a persistent socket because the agent keeps state.
    This endpoint is intended for smoke-testing single turns.
    """
    clinic = await _load_clinic(payload.clinic_id)
    if not clinic:
        raise HTTPException(404, "Clinic not found")
    sid = payload.session_id or f"rest_{uuid.uuid4().hex[:8]}"
    audit = AuditLogger(payload.clinic_id, sid)
    adapter = _make_adapter(clinic, payload.clinic_id)
    agent = BookingAgent(payload.clinic_id, adapter, audit, sid, clinic=clinic)
    result = await agent.process_message(payload.text)
    return await _post_process(agent, result, PaymentService(audit), OTPService(audit))
