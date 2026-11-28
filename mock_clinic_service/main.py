"""Standalone Mock Clinic REST API Application.
Operates completely independently of Foxwel and maintains its own SQLite database.
Provides standard healthcare REST endpoints for:
- Services & Doctors
- Doctor Schedules & Working Hours
- Available Slots calculation with conflict checking
- Slot Holds with automatic expiration
- Booking Confirmation with conflict protection
- Cancellations with policy-based refund computation
- Patient Registration and Lookup
"""
import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from mock_clinic_service.database import (
    ClinicAppointment, ClinicBookingStatus, ClinicDoctor, ClinicHoliday,
    ClinicPatient, ClinicService, ClinicSlotHold, async_session, init_mock_clinic_db,
)
from mock_clinic_service.schemas import (
    BookingCreate, BookingOut, CancelRequest, CancelResponse, DoctorOut,
    HoldCreate, HoldResponse, PatientCreate, PatientOut, RescheduleRequest,
    ServiceOut, SlotOut,
)

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULT_WORKING_HOURS = {
    "mon": {"start": "09:00", "end": "17:00"},
    "tue": {"start": "09:00", "end": "17:00"},
    "wed": {"start": "09:00", "end": "17:00"},
    "thu": {"start": "09:00", "end": "17:00"},
    "fri": {"start": "09:00", "end": "17:00"},
    "sat": {"start": "09:00", "end": "13:00"},
}

REFUND_POLICY = {
    "cancel_before_hours": 24,
    "refund_percent": 100,
    "late_cancel_refund_percent": 50,
}


async def seed_initial_data():
    """Seed initial clinic services and doctors if the database is empty."""
    async with async_session() as session:
        doc_count = (await session.execute(select(func.count(ClinicDoctor.id)))).scalar() or 0
        if doc_count == 0:
            d1 = ClinicDoctor(
                id="doc_ganesh",
                name="Dr. Ganesh",
                specialization="Dentist & Orthodontist",
                consultation_fee=300.0,
                slot_duration_minutes=30,
                working_hours=DEFAULT_WORKING_HOURS,
                active=True,
            )
            d2 = ClinicDoctor(
                id="doc_vinayak",
                name="Dr. Vinayak",
                specialization="General Physician",
                consultation_fee=400.0,
                slot_duration_minutes=30,
                working_hours=DEFAULT_WORKING_HOURS,
                active=True,
            )
            session.add_all([d1, d2])

            s1 = ClinicService(
                id="svc_dental",
                name="Dental",
                duration_minutes=30,
                fee=300.0,
                description="Comprehensive dental examination, cleaning, and cavity diagnosis.",
            )
            s2 = ClinicService(
                id="svc_root_canal",
                name="Root Canal Treatment",
                duration_minutes=45,
                fee=1200.0,
                description="Endodontic procedure to relieve pain and preserve the tooth.",
            )
            s3 = ClinicService(
                id="svc_consult",
                name="General Consultation",
                duration_minutes=30,
                fee=400.0,
                description="General health assessment, vitals check, and prescription review.",
            )
            session.add_all([s1, s2, s3])
            await session.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_mock_clinic_db()
    await seed_initial_data()
    yield


app = FastAPI(
    title="Standalone Mock Clinic REST API",
    version="1.0.0",
    description="Independent clinic management service for Foxwel hospital integration.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "mock-clinic-rest-api",
        "version": "1.0.0",
    }


# ── Services ──────────────────────────────────────────────────────────────────
@app.get("/api/v1/clinic/services", response_model=List[ServiceOut])
async def list_services():
    async with async_session() as session:
        res = await session.execute(select(ClinicService))
        services = res.scalars().all()
        return [
            ServiceOut(
                id=s.id,
                name=s.name,
                duration_minutes=s.duration_minutes,
                fee=s.fee,
                description=s.description,
            )
            for s in services
        ]


# ── Doctors ───────────────────────────────────────────────────────────────────
@app.get("/api/v1/clinic/doctors", response_model=List[DoctorOut])
async def list_doctors():
    async with async_session() as session:
        res = await session.execute(select(ClinicDoctor).where(ClinicDoctor.active == True))
        doctors = res.scalars().all()
        return [
            DoctorOut(
                id=d.id,
                name=d.name,
                specialization=d.specialization,
                consultation_fee=d.consultation_fee,
                slot_duration_minutes=d.slot_duration_minutes,
                working_hours=d.working_hours or DEFAULT_WORKING_HOURS,
                active=d.active,
            )
            for d in doctors
        ]


async def _resolve_doctor(session: AsyncSession, doctor_id: str) -> Optional[ClinicDoctor]:
    """Find a doctor by ID, or fallback by normalized name, or fallback from Foxwel DB."""
    doc = await session.get(ClinicDoctor, doctor_id)
    if doc and doc.active:
        return doc

    # 1. Search in ClinicDoctor by matching name or id substring
    clean_target = (doctor_id or "").lower().replace("dr.", "").replace("dr", "").replace(" ", "").replace("_", "").replace("-", "")
    if clean_target:
        all_docs = (await session.execute(select(ClinicDoctor))).scalars().all()
        for d in all_docs:
            clean_name = d.name.lower().replace("dr.", "").replace("dr", "").replace(" ", "").replace("_", "").replace("-", "")
            if clean_target == clean_name or clean_target in d.id.lower() or d.id.lower() in doctor_id.lower():
                if d.active:
                    return d

    # 2. Search in Foxwel Doctor table if available
    try:
        from models.database import Doctor as FoxwelDoctor, async_session as foxwel_async_session
        async with foxwel_async_session() as f_session:
            f_doc = await f_session.get(FoxwelDoctor, doctor_id)
            if not f_doc and clean_target:
                f_docs = (await f_session.execute(select(FoxwelDoctor))).scalars().all()
                for fd in f_docs:
                    clean_fd = fd.name.lower().replace("dr.", "").replace("dr", "").replace(" ", "").replace("_", "").replace("-", "")
                    if clean_target == clean_fd:
                        f_doc = fd
                        break
            if f_doc and f_doc.active:
                doc = ClinicDoctor(
                    id=f_doc.id,
                    name=f_doc.name,
                    specialization=f_doc.specialization or "General Medicine",
                    consultation_fee=f_doc.consultation_fee or 300.0,
                    slot_duration_minutes=f_doc.slot_duration_minutes or 30,
                    working_hours=f_doc.working_hours or DEFAULT_WORKING_HOURS,
                    active=f_doc.active,
                )
                session.add(doc)
                await session.commit()
                return doc
    except Exception as exc:
        pass

    return None


@app.get("/api/v1/clinic/schedules/{doctor_id}")
async def get_doctor_schedule(doctor_id: str):
    async with async_session() as session:
        doc = await _resolve_doctor(session, doctor_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Doctor not found")
        return {
            "doctor_id": doc.id,
            "name": doc.name,
            "working_hours": doc.working_hours or DEFAULT_WORKING_HOURS,
            "active": doc.active,
        }


# ── Slots ─────────────────────────────────────────────────────────────────────
@app.get("/api/v1/clinic/slots", response_model=List[SlotOut])
async def get_available_slots(
    doctor_id: str = Query(..., description="Doctor ID"),
    date: str = Query(..., description="Target date in YYYY-MM-DD format"),
    duration_minutes: int = Query(30, description="Service duration in minutes"),
):
    try:
        target_date = datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format. Use YYYY-MM-DD.")

    async with async_session() as session:
        doc = await _resolve_doctor(session, doctor_id)
        if not doc or not doc.active:
            raise HTTPException(status_code=404, detail="Doctor not found or inactive")
        resolved_doc_id = doc.id

        # Check holidays
        h_res = await session.execute(
            select(ClinicHoliday).where(
                or_(ClinicHoliday.doctor_id == None, ClinicHoliday.doctor_id == resolved_doc_id)
            )
        )
        for h in h_res.scalars().all():
            if h.date.date() == target_date.date():
                return []

        hours_map = doc.working_hours or DEFAULT_WORKING_HOURS
        day_key = DAY_KEYS[target_date.weekday()]
        day_hours = hours_map.get(day_key)
        if not day_hours:
            return []

        day_start = target_date.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        try:
            from zoneinfo import ZoneInfo
            now_dt = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
        except Exception:
            now_dt = datetime.now(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)

        # Gather confirmed/held appointments in mock clinic database
        b_res = await session.execute(
            select(ClinicAppointment).where(
                and_(
                    ClinicAppointment.doctor_id == resolved_doc_id,
                    ClinicAppointment.slot_start >= day_start,
                    ClinicAppointment.slot_start < day_end,
                    ClinicAppointment.status == ClinicBookingStatus.CONFIRMED,
                )
            )
        )
        busy_spans = [(b.slot_start, b.slot_end) for b in b_res.scalars().all()]

        # Gather active unexpired holds
        hold_res = await session.execute(
            select(ClinicSlotHold).where(
                and_(
                    ClinicSlotHold.doctor_id == resolved_doc_id,
                    ClinicSlotHold.slot_start >= day_start,
                    ClinicSlotHold.slot_start < day_end,
                    ClinicSlotHold.active == True,
                    ClinicSlotHold.expires_at > now_dt,
                )
            )
        )
        for hd in hold_res.scalars().all():
            busy_spans.append((hd.slot_start, hd.slot_end))

        # Generate candidate slots
        sh, sm = map(int, day_hours["start"].split(":"))
        eh, em = map(int, day_hours["end"].split(":"))
        current = target_date.replace(hour=sh, minute=sm, second=0, microsecond=0)
        end_time = target_date.replace(hour=eh, minute=em, second=0, microsecond=0)
        delta = timedelta(minutes=duration_minutes or 30)

        slots: List[SlotOut] = []
        while current + delta <= end_time:
            slot_end = current + delta
            is_busy = any(not (slot_end <= bs or current >= be) for bs, be in busy_spans)
            if not is_busy and (current > now_dt or target_date.date() > now_dt.date()):
                slots.append(
                    SlotOut(
                        id=f"{resolved_doc_id}_{current.strftime('%Y%m%d%H%M')}",
                        doctor_id=resolved_doc_id,
                        doctor_name=doc.name,
                        start=current,
                        end=slot_end,
                        label=f"{current.strftime('%I:%M %p')} - {slot_end.strftime('%I:%M %p')}",
                        available=True,
                    )
                )
            current += delta

        return slots


# ── Slot Holds ────────────────────────────────────────────────────────────────
def _get_hold_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    if not hasattr(loop, "_clinic_hold_lock"):
        loop._clinic_hold_lock = asyncio.Lock()
    return loop._clinic_hold_lock

@app.post("/api/v1/clinic/holds", response_model=HoldResponse)
async def hold_slot(req: HoldCreate):
    async with _get_hold_lock():
        async with async_session() as session:
            doc = await _resolve_doctor(session, req.doctor_id)
            if not doc or not doc.active:
                raise HTTPException(status_code=404, detail="Doctor not found or inactive")
            resolved_doc_id = doc.id

            try:
                from zoneinfo import ZoneInfo
                now_dt = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
            except Exception:
                now_dt = datetime.now(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)
            if req.slot_start < now_dt and req.slot_start.date() == now_dt.date():
                raise HTTPException(status_code=400, detail="Cannot hold past slots.")

            # Check overlapping confirmed bookings
            conf_res = await session.execute(
                select(ClinicAppointment).where(
                    and_(
                        ClinicAppointment.doctor_id == resolved_doc_id,
                        ClinicAppointment.slot_start < req.slot_end,
                        ClinicAppointment.slot_end > req.slot_start,
                        ClinicAppointment.status == ClinicBookingStatus.CONFIRMED,
                    )
                )
            )
            if conf_res.scalar_one_or_none():
                raise HTTPException(status_code=409, detail="Slot is already booked.")

            # Check overlapping active holds
            hold_res = await session.execute(
                select(ClinicSlotHold).where(
                    and_(
                        ClinicSlotHold.doctor_id == resolved_doc_id,
                        ClinicSlotHold.slot_start < req.slot_end,
                        ClinicSlotHold.slot_end > req.slot_start,
                        ClinicSlotHold.active == True,
                        ClinicSlotHold.expires_at > now_dt,
                    )
                )
            )
            if hold_res.scalar_one_or_none():
                raise HTTPException(status_code=409, detail="Slot is currently held by another patient.")

            hold_id = f"hold_{uuid.uuid4().hex[:12]}"
            expires_at = now_dt + timedelta(seconds=req.hold_seconds)
            hold = ClinicSlotHold(
                id=hold_id,
                doctor_id=resolved_doc_id,
                slot_start=req.slot_start,
                slot_end=req.slot_end,
                session_id=req.session_id,
                expires_at=expires_at,
                active=True,
            )
            session.add(hold)
            await session.commit()

            return HoldResponse(
                success=True,
                hold_id=hold_id,
                expires_at=expires_at,
                doctor_id=resolved_doc_id,
                slot_start=req.slot_start,
                slot_end=req.slot_end,
            )


@app.delete("/api/v1/clinic/holds/{hold_id}")
async def release_slot_hold(hold_id: str):
    async with async_session() as session:
        hold = await session.get(ClinicSlotHold, hold_id)
        if hold:
            hold.active = False
            await session.commit()
            return {"success": True, "message": "Hold released."}
        return {"success": False, "message": "Hold not found."}


# ── Bookings ──────────────────────────────────────────────────────────────────
@app.post("/api/v1/clinic/bookings", response_model=BookingOut)
async def create_booking(req: BookingCreate):
    async with async_session() as session:
        # Validate hold
        hold = await session.get(ClinicSlotHold, req.hold_id)
        now_dt = datetime.now()
        if not hold or not hold.active or hold.expires_at < now_dt:
            raise HTTPException(status_code=400, detail="Hold has expired or does not exist.")

        # Check conflicts
        conf_res = await session.execute(
            select(ClinicAppointment).where(
                and_(
                    ClinicAppointment.doctor_id == hold.doctor_id,
                    ClinicAppointment.slot_start < hold.slot_end,
                    ClinicAppointment.slot_end > hold.slot_start,
                    ClinicAppointment.status == ClinicBookingStatus.CONFIRMED,
                )
            )
        )
        if conf_res.scalar_one_or_none():
            hold.active = False
            await session.commit()
            raise HTTPException(status_code=409, detail="Slot has already been booked.")

        # Deactivate hold
        hold.active = False

        # Generate unique booking reference
        reference = f"BK{uuid.uuid4().hex[:8].upper()}"
        doc = await session.get(ClinicDoctor, hold.doctor_id)
        svc = await session.get(ClinicService, req.service_id) if req.service_id else None

        appt = ClinicAppointment(
            id=str(uuid.uuid4()),
            reference=reference,
            doctor_id=hold.doctor_id,
            service_id=req.service_id,
            patient_id=req.patient_id,
            patient_name=req.patient_name,
            patient_phone=req.patient_phone,
            slot_start=hold.slot_start,
            slot_end=hold.slot_end,
            status=ClinicBookingStatus.CONFIRMED,
            amount=req.amount,
            payment_id=req.payment_id,
            problem_description=req.problem_description,
        )
        session.add(appt)
        await session.commit()
        await session.refresh(appt)

        return BookingOut(
            id=appt.id,
            reference=appt.reference,
            doctor_id=appt.doctor_id,
            doctor_name=doc.name if doc else "Doctor",
            service_id=appt.service_id,
            service_name=svc.name if svc else "Consultation",
            patient_name=appt.patient_name,
            patient_phone=appt.patient_phone,
            slot_start=appt.slot_start,
            slot_end=appt.slot_end,
            status=appt.status.value,
            amount=appt.amount,
            payment_id=appt.payment_id,
            created_at=appt.created_at,
        )


@app.get("/api/v1/clinic/bookings/{reference}", response_model=BookingOut)
async def get_booking(reference: str):
    async with async_session() as session:
        res = await session.execute(
            select(ClinicAppointment).where(ClinicAppointment.reference == reference)
        )
        appt = res.scalar_one_or_none()
        if not appt:
            raise HTTPException(status_code=404, detail="Booking reference not found.")

        doc = await session.get(ClinicDoctor, appt.doctor_id)
        svc = await session.get(ClinicService, appt.service_id) if appt.service_id else None

        return BookingOut(
            id=appt.id,
            reference=appt.reference,
            doctor_id=appt.doctor_id,
            doctor_name=doc.name if doc else "Doctor",
            service_id=appt.service_id,
            service_name=svc.name if svc else "Consultation",
            patient_name=appt.patient_name,
            patient_phone=appt.patient_phone,
            slot_start=appt.slot_start,
            slot_end=appt.slot_end,
            status=appt.status.value,
            amount=appt.amount,
            payment_id=appt.payment_id,
            created_at=appt.created_at,
        )


@app.post("/api/v1/clinic/bookings/{reference}/cancel", response_model=CancelResponse)
async def cancel_booking(reference: str, req: Optional[CancelRequest] = None):
    async with async_session() as session:
        res = await session.execute(
            select(ClinicAppointment).where(ClinicAppointment.reference == reference)
        )
        appt = res.scalar_one_or_none()
        if not appt:
            raise HTTPException(status_code=404, detail="Booking reference not found.")

        if appt.status == ClinicBookingStatus.CANCELLED:
            raise HTTPException(status_code=400, detail="Booking is already cancelled.")

        hours_until = (appt.slot_start - datetime.now()).total_seconds() / 3600
        cancel_before = REFUND_POLICY["cancel_before_hours"]
        if hours_until >= cancel_before:
            pct = REFUND_POLICY["refund_percent"]
        else:
            pct = REFUND_POLICY["late_cancel_refund_percent"]

        refund = round((appt.amount or 0.0) * pct / 100, 2)
        appt.status = ClinicBookingStatus.CANCELLED
        appt.cancelled_at = datetime.now()
        appt.cancellation_reason = req.reason if req else "patient_request"
        appt.refund_amount = refund
        await session.commit()

        return CancelResponse(
            success=True,
            reference=reference,
            status="cancelled",
            refund_amount=refund,
            refund_percent=pct,
            message=f"Appointment {reference} cancelled. Eligible refund: Rs.{refund:.2f} ({pct}%).",
        )


@app.post("/api/v1/clinic/bookings/{reference}/reschedule")
async def reschedule_booking(reference: str, req: RescheduleRequest):
    async with async_session() as session:
        res = await session.execute(
            select(ClinicAppointment).where(ClinicAppointment.reference == reference)
        )
        appt = res.scalar_one_or_none()
        if not appt:
            raise HTTPException(status_code=404, detail="Booking reference not found.")

        # Check overlapping confirmed bookings on new slot
        conf_res = await session.execute(
            select(ClinicAppointment).where(
                and_(
                    ClinicAppointment.id != appt.id,
                    ClinicAppointment.doctor_id == appt.doctor_id,
                    ClinicAppointment.slot_start < req.new_slot_end,
                    ClinicAppointment.slot_end > req.new_slot_start,
                    ClinicAppointment.status == ClinicBookingStatus.CONFIRMED,
                )
            )
        )
        if conf_res.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="New slot is already booked.")

        appt.slot_start = req.new_slot_start
        appt.slot_end = req.new_slot_end
        await session.commit()
        return {"success": True, "reference": reference, "new_slot_start": req.new_slot_start.isoformat()}


# ── Patients ──────────────────────────────────────────────────────────────────
@app.get("/api/v1/clinic/patients", response_model=Optional[PatientOut])
async def find_patient(phone: str = Query(..., description="Patient mobile number")):
    async with async_session() as session:
        res = await session.execute(
            select(ClinicPatient).where(ClinicPatient.phone == phone)
        )
        p = res.scalar_one_or_none()
        if not p:
            return None
        return PatientOut(id=p.id, name=p.name, phone=p.phone, email=p.email)


@app.post("/api/v1/clinic/patients", response_model=PatientOut)
async def create_patient(req: PatientCreate):
    async with async_session() as session:
        res = await session.execute(
            select(ClinicPatient).where(ClinicPatient.phone == req.phone)
        )
        existing = res.scalar_one_or_none()
        if existing:
            return PatientOut(id=existing.id, name=existing.name, phone=existing.phone, email=existing.email)

        p = ClinicPatient(
            id=f"pat_{uuid.uuid4().hex[:8]}",
            name=req.name,
            phone=req.phone,
            email=req.email,
        )
        session.add(p)
        await session.commit()
        await session.refresh(p)
        return PatientOut(id=p.id, name=p.name, phone=p.phone, email=p.email)
