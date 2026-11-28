"""Admin API: manage doctors, services, holidays, FAQs, bookings, audit logs,
queue intelligence and the proactive follow-up engine.
"""
from datetime import datetime
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import func, select

from models.database import (
    AuditLog, Booking, BookingStatus, Clinic, Doctor, FAQ, Holiday, Patient,
    Service, async_session,
)
from services.clinic_sync import (
    sync_doctor_to_mock_clinic, delete_doctor_from_mock_clinic,
    sync_service_to_mock_clinic, delete_service_from_mock_clinic,
    sync_holiday_to_mock_clinic, delete_holiday_from_mock_clinic,
)
from services.followup_engine import FollowUpEngine
from services.queue_intelligence import QueueIntelligenceEngine

router = APIRouter(prefix="/api/v1/admin/{clinic_id}")


# ── input models ────────────────────────────────────────────────────────────
class DoctorIn(BaseModel):
    name: str
    specialization: Optional[str] = "General Medicine"
    consultation_fee: float = 500.0
    slot_duration_minutes: int = 30
    working_hours: Optional[dict] = None
    active: bool = True


class ServiceIn(BaseModel):
    name: str
    name_hi: Optional[str] = None
    name_kn: Optional[str] = None
    duration_minutes: int = 30
    fee: float = 500.0
    description: Optional[str] = None


class HolidayIn(BaseModel):
    date: datetime
    doctor_id: Optional[str] = None
    reason: Optional[str] = None


class FAQIn(BaseModel):
    question: str
    answer: str
    language: str = "en"


class SettingsIn(BaseModel):
    name: Optional[str] = None
    primary_color: Optional[str] = None
    logo_url: Optional[str] = None
    greeting: Optional[dict] = None
    refund_policy: Optional[dict] = None
    timezone: Optional[str] = None
    integration_type: Optional[str] = None


async def _require_clinic(clinic_id: str):
    async with async_session() as session:
        clinic = await session.get(Clinic, clinic_id)
    if not clinic:
        raise HTTPException(404, "Clinic not found")
    return clinic


# ── dashboard ───────────────────────────────────────────────────────────────
@router.get("/stats")
async def stats(clinic_id: str):
    await _require_clinic(clinic_id)
    async with async_session() as session:
        total = (await session.execute(
            select(func.count(Booking.id)).where(Booking.clinic_id == clinic_id)
        )).scalar() or 0
        confirmed = (await session.execute(
            select(func.count(Booking.id)).where(
                Booking.clinic_id == clinic_id,
                Booking.status == BookingStatus.CONFIRMED)
        )).scalar() or 0
        cancelled = (await session.execute(
            select(func.count(Booking.id)).where(
                Booking.clinic_id == clinic_id,
                Booking.status == BookingStatus.CANCELLED)
        )).scalar() or 0
        revenue = (await session.execute(
            select(func.coalesce(func.sum(Booking.amount), 0)).where(
                Booking.clinic_id == clinic_id,
                Booking.status == BookingStatus.CONFIRMED)
        )).scalar() or 0
        patients = (await session.execute(
            select(func.count(Patient.id)).where(Patient.clinic_id == clinic_id)
        )).scalar() or 0
        upcoming = (await session.execute(
            select(func.count(Booking.id)).where(
                Booking.clinic_id == clinic_id,
                Booking.status == BookingStatus.CONFIRMED,
                Booking.slot_start >= datetime.now())
        )).scalar() or 0
    return {
        "total_bookings": total, "confirmed": confirmed,
        "cancelled": cancelled, "revenue": round(float(revenue), 2),
        "patients": patients, "upcoming": upcoming,
    }


@router.get("/bookings")
async def list_bookings(clinic_id: str, status: Optional[str] = None):
    await _require_clinic(clinic_id)
    async with async_session() as session:
        q = select(Booking).where(Booking.clinic_id == clinic_id)
        if status:
            q = q.where(Booking.status == BookingStatus(status))
        q = q.order_by(Booking.slot_start.desc()).limit(200)
        bookings = (await session.execute(q)).scalars().all()
        out = []
        for b in bookings:
            patient = await session.get(Patient, b.patient_id) if b.patient_id else None
            doctor = await session.get(Doctor, b.doctor_id)
            service = await session.get(Service, b.service_id) if b.service_id else None
            out.append({
                "id": b.id, "reference": b.reference_code,
                "patient": patient.name if patient else None,
                "phone": patient.phone if patient else None,
                "doctor": doctor.name if doctor else None,
                "service": service.name if service else None,
                "slot_start": b.slot_start.isoformat(),
                "slot_end": b.slot_end.isoformat(),
                "status": b.status.value, "amount": b.amount,
                "payment_id": b.payment_id,
                "created_at": b.created_at.isoformat() if b.created_at else None,
            })
    return {"bookings": out}


@router.get("/audit-logs")
async def audit_logs(clinic_id: str, limit: int = 100):
    await _require_clinic(clinic_id)
    async with async_session() as session:
        res = await session.execute(
            select(AuditLog).where(AuditLog.clinic_id == clinic_id)
            .order_by(AuditLog.timestamp.desc()).limit(limit)
        )
        logs = res.scalars().all()
    return {"logs": [{
        "id": l.id, "session_id": l.session_id, "action": l.action.value,
        "details": l.details,
        "timestamp": l.timestamp.isoformat() if l.timestamp else None,
    } for l in logs]}


@router.get("/receipts/{reference}/download")
async def admin_download_receipt(clinic_id: str, reference: str):
    """Admin endpoint to download appointment receipt without phone auth."""
    await _require_clinic(clinic_id)
    try:
        from services.receipt_service import ReceiptService
        receipt, pdf_bytes = await ReceiptService.get_or_create_receipt(
            booking_reference=reference,
            require_phone_auth=False,
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Receipt generation error: {str(e)}")

    filename = f"Receipt-{receipt.receipt_number}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-cache",
        },
    )


# ── doctors ─────────────────────────────────────────────────────────────────
@router.get("/doctors")
async def list_doctors(clinic_id: str):
    await _require_clinic(clinic_id)
    async with async_session() as session:
        res = await session.execute(
            select(Doctor).where(Doctor.clinic_id == clinic_id)
        )
        docs = res.scalars().all()
    return {"doctors": [{
        "id": d.id, "name": d.name, "specialization": d.specialization,
        "consultation_fee": d.consultation_fee,
        "slot_duration_minutes": d.slot_duration_minutes,
        "working_hours": d.working_hours, "active": d.active,
    } for d in docs]}


@router.post("/doctors")
async def create_doctor(clinic_id: str, payload: DoctorIn):
    await _require_clinic(clinic_id)
    doc = Doctor(clinic_id=clinic_id, name=payload.name,
                 specialization=payload.specialization,
                 consultation_fee=payload.consultation_fee,
                 slot_duration_minutes=payload.slot_duration_minutes,
                 working_hours=payload.working_hours, active=payload.active)
    async with async_session() as session:
        session.add(doc)
        await session.commit()
    await sync_doctor_to_mock_clinic(doc)
    return {"id": doc.id, "ok": True}


@router.put("/doctors/{doctor_id}")
async def update_doctor(clinic_id: str, doctor_id: str, payload: DoctorIn):
    async with async_session() as session:
        doc = await session.get(Doctor, doctor_id)
        if not doc or doc.clinic_id != clinic_id:
            raise HTTPException(404, "Doctor not found")
        for k, v in payload.model_dump(exclude_none=True).items():
            setattr(doc, k, v)
        await session.commit()
        await sync_doctor_to_mock_clinic(doc)
    return {"ok": True}


@router.delete("/doctors/{doctor_id}")
async def delete_doctor(clinic_id: str, doctor_id: str):
    async with async_session() as session:
        doc = await session.get(Doctor, doctor_id)
        if not doc or doc.clinic_id != clinic_id:
            raise HTTPException(404, "Doctor not found")
        await session.delete(doc)
        await session.commit()
    await delete_doctor_from_mock_clinic(doctor_id)
    return {"ok": True}


# ── services ────────────────────────────────────────────────────────────────
@router.get("/services")
async def list_services(clinic_id: str):
    await _require_clinic(clinic_id)
    async with async_session() as session:
        res = await session.execute(
            select(Service).where(Service.clinic_id == clinic_id)
        )
        svcs = res.scalars().all()
    return {"services": [{
        "id": s.id, "name": s.name, "name_hi": s.name_hi,
        "name_kn": s.name_kn, "duration_minutes": s.duration_minutes,
        "fee": s.fee, "description": s.description,
    } for s in svcs]}


@router.post("/services")
async def create_service(clinic_id: str, payload: ServiceIn):
    await _require_clinic(clinic_id)
    svc = Service(clinic_id=clinic_id, **payload.model_dump())
    async with async_session() as session:
        session.add(svc)
        await session.commit()
    await sync_service_to_mock_clinic(svc)
    return {"id": svc.id, "ok": True}


@router.put("/services/{service_id}")
async def update_service(clinic_id: str, service_id: str, payload: ServiceIn):
    async with async_session() as session:
        svc = await session.get(Service, service_id)
        if not svc or svc.clinic_id != clinic_id:
            raise HTTPException(404, "Service not found")
        for k, v in payload.model_dump(exclude_none=True).items():
            setattr(svc, k, v)
        await session.commit()
        await sync_service_to_mock_clinic(svc)
    return {"ok": True}


@router.delete("/services/{service_id}")
async def delete_service(clinic_id: str, service_id: str):
    async with async_session() as session:
        svc = await session.get(Service, service_id)
        if not svc or svc.clinic_id != clinic_id:
            raise HTTPException(404, "Service not found")
        await session.delete(svc)
        await session.commit()
    await delete_service_from_mock_clinic(service_id)
    return {"ok": True}


# ── holidays ────────────────────────────────────────────────────────────────
@router.get("/holidays")
async def list_holidays(clinic_id: str):
    await _require_clinic(clinic_id)
    async with async_session() as session:
        res = await session.execute(
            select(Holiday).where(Holiday.clinic_id == clinic_id)
        )
        hs = res.scalars().all()
    return {"holidays": [{
        "id": h.id, "date": h.date.isoformat(),
        "doctor_id": h.doctor_id, "reason": h.reason,
    } for h in hs]}


@router.post("/holidays")
async def create_holiday(clinic_id: str, payload: HolidayIn):
    await _require_clinic(clinic_id)
    h = Holiday(clinic_id=clinic_id, **payload.model_dump())
    async with async_session() as session:
        session.add(h)
        await session.commit()
    await sync_holiday_to_mock_clinic(h)
    return {"id": h.id, "ok": True}


@router.delete("/holidays/{holiday_id}")
async def delete_holiday(clinic_id: str, holiday_id: str):
    async with async_session() as session:
        h = await session.get(Holiday, holiday_id)
        if not h or h.clinic_id != clinic_id:
            raise HTTPException(404, "Holiday not found")
        await session.delete(h)
        await session.commit()
    await delete_holiday_from_mock_clinic(holiday_id)
    return {"ok": True}


# ── faqs ────────────────────────────────────────────────────────────────────
@router.get("/faqs")
async def list_faqs(clinic_id: str):
    await _require_clinic(clinic_id)
    async with async_session() as session:
        res = await session.execute(
            select(FAQ).where(FAQ.clinic_id == clinic_id)
        )
        fs = res.scalars().all()
    return {"faqs": [{"id": f.id, "question": f.question,
                      "answer": f.answer, "language": f.language} for f in fs]}


@router.post("/faqs")
async def create_faq(clinic_id: str, payload: FAQIn):
    await _require_clinic(clinic_id)
    f = FAQ(clinic_id=clinic_id, **payload.model_dump())
    async with async_session() as session:
        session.add(f)
        await session.commit()
    return {"id": f.id, "ok": True}


@router.put("/faqs/{faq_id}")
async def update_faq(clinic_id: str, faq_id: str, payload: FAQIn):
    async with async_session() as session:
        f = await session.get(FAQ, faq_id)
        if not f or f.clinic_id != clinic_id:
            raise HTTPException(404, "FAQ not found")
        for k, v in payload.model_dump(exclude_none=True).items():
            setattr(f, k, v)
        await session.commit()
    return {"ok": True}


@router.delete("/faqs/{faq_id}")
async def delete_faq(clinic_id: str, faq_id: str):
    async with async_session() as session:
        f = await session.get(FAQ, faq_id)
        if not f or f.clinic_id != clinic_id:
            raise HTTPException(404, "FAQ not found")
        await session.delete(f)
        await session.commit()
    return {"ok": True}


# ── settings ────────────────────────────────────────────────────────────────
@router.get("/settings")
async def get_settings(clinic_id: str):
    clinic = await _require_clinic(clinic_id)
    return {
        "id": clinic.id, "name": clinic.name,
        "primary_color": clinic.primary_color, "logo_url": clinic.logo_url,
        "greeting": clinic.greeting, "refund_policy": clinic.refund_policy,
        "timezone": clinic.timezone, "integration_type": clinic.integration_type,
    }


@router.put("/settings")
async def update_settings(clinic_id: str, payload: SettingsIn):
    async with async_session() as session:
        clinic = await session.get(Clinic, clinic_id)
        if not clinic:
            raise HTTPException(404, "Clinic not found")
        for k, v in payload.model_dump(exclude_none=True).items():
            setattr(clinic, k, v)
        await session.commit()
    return {"ok": True}


# ── queue intelligence ──────────────────────────────────────────────────────
@router.get("/queue/{reference}")
async def queue_status(clinic_id: str, reference: str):
    engine = QueueIntelligenceEngine(clinic_id)
    info = await engine.get_queue_update(reference)
    if not info:
        raise HTTPException(404, "Booking not found")
    return info


# ── follow-up engine ────────────────────────────────────────────────────────
@router.post("/followups/scan")
async def scan_followups(clinic_id: str):
    await _require_clinic(clinic_id)
    engine = FollowUpEngine(clinic_id)
    reminders = await engine.scan_and_generate_reminders()
    return {"count": len(reminders), "reminders": reminders}


@router.post("/followups/send")
async def send_followups(clinic_id: str):
    await _require_clinic(clinic_id)
    engine = FollowUpEngine(clinic_id)
    reminders = await engine.scan_and_generate_reminders()
    await engine.send_reminders(reminders)
    return {"sent": len(reminders)}
