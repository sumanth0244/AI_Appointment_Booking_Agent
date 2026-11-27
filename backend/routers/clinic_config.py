"""Public clinic configuration endpoints consumed by the embeddable widget."""
from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from models.database import Clinic, Doctor, Service, async_session

router = APIRouter()

# Human-friendly labels for the interactive symptom selector.
REGION_LABELS = {
    "upper-front": "Upper front teeth",
    "upper-left-molar": "Upper left molars",
    "upper-right-molar": "Upper right molars",
    "lower-front": "Lower front teeth",
    "lower-left-molar": "Lower left molars",
    "lower-right-molar": "Lower right molars",
    "upper-gums": "Upper gums",
    "lower-gums": "Lower gums",
    "full-mouth": "Full mouth",
    "jaw": "Jaw / TMJ",
    "child-teeth": "Child's teeth",
}


@router.get("/api/v1/clinics")
async def list_clinics():
    async with async_session() as session:
        res = await session.execute(select(Clinic).where(Clinic.active == True))  # noqa: E712
        clinics = res.scalars().all()
    return {"clinics": [{"id": c.id, "name": c.name,
                         "primary_color": c.primary_color,
                         "logo_url": c.logo_url} for c in clinics]}


@router.get("/api/v1/clinic/{clinic_id}/config")
async def clinic_config(clinic_id: str):
    async with async_session() as session:
        clinic = await session.get(Clinic, clinic_id)
        if not clinic:
            raise HTTPException(404, "Clinic not found")
        sres = await session.execute(
            select(Service).where(Service.clinic_id == clinic_id)
        )
        services = sres.scalars().all()
        dres = await session.execute(
            select(Doctor).where(Doctor.clinic_id == clinic_id,
                                 Doctor.active == True)  # noqa: E712
        )
        doctors = dres.scalars().all()

    # Departments/specialties are admin-managed through doctors and services.
    symptom_regions = []

    return {
        "id": clinic.id,
        "name": clinic.name,
        "logo_url": clinic.logo_url,
        "primary_color": clinic.primary_color,
        "greeting": clinic.greeting or {},
        "timezone": clinic.timezone,
        "refund_policy": clinic.refund_policy or {},
        "languages": ["en", "hi", "kn"],
        "services": [
            {"id": s.id, "name": s.name, "name_hi": s.name_hi,
             "name_kn": s.name_kn, "duration": s.duration_minutes,
             "fee": s.fee, "description": s.description}
            for s in services
        ],
        "doctors": [
            {"id": d.id, "name": d.name, "specialization": d.specialization,
             "fee": d.consultation_fee, "slot_duration": d.slot_duration_minutes}
            for d in doctors
        ],
        "symptom_regions": symptom_regions,
    }
