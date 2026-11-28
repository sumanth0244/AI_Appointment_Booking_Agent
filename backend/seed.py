"""Idempotent demo data seeding.

Creates a generic demo hospital. Department/service and doctor records are
managed by the admin dashboard rather than a bundled dataset.
"""
from datetime import datetime, timedelta

from sqlalchemy import select

from config import settings
from integrations.mock_fhir import DEFAULT_HOURS
from models.database import (
    Clinic, Doctor, FAQ, Holiday, Service, async_session,
)

DEMO_CLINIC_ID = settings.DEMO_CLINIC_ID

SERVICES = [
    (
        "test-svc-001",
        "General",
        "सामान्य परामर्श",
        "ಸಾಮಾನ್ಯ ಸಮಾಲೋಚನೆ",
        30,
        200.0,
        "General health assessment, vitals check, and prescription review.",
    ),
    (
        "svc_dental",
        "Dental",
        "दंत चिकित्सा",
        "ದಂತ ಚಿಕಿತ್ಸೆ",
        30,
        200.0,
        "Comprehensive dental examination, cleaning, and cavity diagnosis.",
    ),
    (
        "svc_eyecare",
        "Eye care",
        "नेत्र देखभाल",
        "ಕಣ್ಣಿನ ಆರೈಕೆ",
        30,
        300.0,
        "Comprehensive eye exam, vision testing, and ophthalmology consultation.",
    ),
]

DOCTORS = [
    (
        "test-doc-001",
        "Dr. Vinayak",
        "General",
        200.0,
        30,
    ),
    (
        "doc_ganesh",
        "Dr. Ganesh",
        "Dentist",
        200.0,
        30,
    ),
    (
        "doc_vignesh",
        "Dr. Vignesh",
        "Eye-Speciality",
        300.0,
        30,
    ),
]

FAQS = [
    ("What are your clinic timings?",
     "We are open Monday to Friday 9:00 AM to 5:00 PM and Saturday "
     "9:00 AM to 1:00 PM. We are closed on Sundays."),
    ("Where is the clinic located?",
     "Foxwel Dental is at 42 MG Road, Indiranagar, Bengaluru 560038. "
     "Free parking is available behind the building."),
    ("Do you accept insurance?",
     "Yes, we work with most major dental insurance providers. Please bring "
     "your policy details and we will verify coverage before treatment."),
    ("How much does a consultation cost?",
     "A standard consultation is Rs.300. Specialist consultations start at "
     "Rs.500. The exact fee is always shown before you pay."),
    ("What is your cancellation policy?",
     "Cancel at least 24 hours before your appointment for a full refund. "
     "Late cancellations may not be refunded."),
    ("Is parking available?",
     "Yes, free patient parking is available behind the clinic."),
    ("Do you treat children?",
     "Absolutely. Dr. Rohan Iyer is our pediatric dentist and we welcome "
     "children of all ages."),
    ("Do you offer emergency appointments?",
     "Yes, we reserve slots for dental emergencies. If you have severe pain "
     "or bleeding, call the clinic immediately."),
]


async def seed_demo_data(force: bool = False) -> bool:
    """Seed the demo clinic. Returns True if data was created."""
    async with async_session() as session:
        existing = await session.get(Clinic, DEMO_CLINIC_ID)
        if not existing:
            clinic = Clinic(
                id=DEMO_CLINIC_ID,
                name="Foxwel Hospital",
                logo_url="https://images.unsplash.com/photo-1629909613654-28e377c37b09?w=120&h=120&fit=crop",
                primary_color="#0ea5e9",
                greeting={
                    "en": "Hi! I'm Aria, your hospital booking assistant. I can help you book an appointment. How can I help?",
                    "hi": "Namaste! Main Aria hoon. Main aapki appointment book kar sakti hoon.",
                    "kn": "Namaskara! Naanu Aria. Naanu nimma appointment book madabahudu.",
                },
                refund_policy={
                    "cancel_before_hours": 24,
                    "refund_percent": 100,
                    "late_cancel_refund_percent": 0,
                },
                integration_type="mock_fhir",
                integration_config={},
                timezone="Asia/Kolkata",
                active=True,
            )
            session.add(clinic)
        else:
            clinic = existing

        # Services
        sres = await session.execute(
            select(Service).where(Service.clinic_id == DEMO_CLINIC_ID)
        )
        have_services = {s.id for s in sres.scalars().all()}
        for sid, name, hi, kn, dur, fee, desc in SERVICES:
            if sid in have_services:
                continue
            session.add(Service(
                id=sid, clinic_id=DEMO_CLINIC_ID, name=name, name_hi=hi,
                name_kn=kn, duration_minutes=dur, fee=fee, description=desc,
            ))

        # Doctors
        dres = await session.execute(
            select(Doctor).where(Doctor.clinic_id == DEMO_CLINIC_ID)
        )
        have_docs = {d.id for d in dres.scalars().all()}
        for did, name, spec, fee, dur in DOCTORS:
            if did in have_docs:
                continue
            session.add(Doctor(
                id=did, clinic_id=DEMO_CLINIC_ID, name=name,
                specialization=spec, consultation_fee=fee,
                slot_duration_minutes=dur, working_hours=DEFAULT_HOURS,
                active=True,
            ))

        # FAQs
        fres = await session.execute(
            select(FAQ).where(FAQ.clinic_id == DEMO_CLINIC_ID)
        )
        have_faqs = {f.question for f in fres.scalars().all()}
        for q, a in FAQS:
            if q in have_faqs:
                continue
            session.add(FAQ(clinic_id=DEMO_CLINIC_ID, question=q, answer=a,
                            language="en"))

        # A sample upcoming holiday two weeks out (clinic-wide)
        hres = await session.execute(
            select(Holiday).where(Holiday.clinic_id == DEMO_CLINIC_ID)
        )
        if not hres.scalars().all():
            session.add(Holiday(
                clinic_id=DEMO_CLINIC_ID, doctor_id=None,
                date=datetime.now().replace(hour=0, minute=0, second=0,
                                            microsecond=0) + timedelta(days=14),
                reason="Staff training day",
            ))

        await session.commit()
        return True
