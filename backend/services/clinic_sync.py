"""Synchronization helper between Foxwel Admin DB and Standalone Mock Clinic DB.

Ensures doctors, services, and holidays configured by the admin in Foxwel
are seamlessly synchronized to the Mock Clinic service (and vice versa on initial startup).
"""
import logging
from sqlalchemy import select
from models.database import (
    Doctor, Service, Holiday, async_session as foxwel_session,
)
from mock_clinic_service.database import (
    ClinicDoctor, ClinicService, ClinicHoliday, async_session as mock_clinic_session,
)
from mock_clinic_service.main import DEFAULT_WORKING_HOURS

logger = logging.getLogger(__name__)


async def sync_all_to_mock_clinic():
    """Sync all doctors, services, and holidays from Foxwel DB to Mock Clinic DB."""
    try:
        async with foxwel_session() as f_db:
            f_docs = (await f_db.execute(select(Doctor))).scalars().all()
            f_svcs = (await f_db.execute(select(Service))).scalars().all()
            f_hols = (await f_db.execute(select(Holiday))).scalars().all()

        async with mock_clinic_session() as m_db:
            # Sync Doctors
            for fd in f_docs:
                md = await m_db.get(ClinicDoctor, fd.id)
                wh = fd.working_hours or DEFAULT_WORKING_HOURS
                if not md:
                    md = ClinicDoctor(
                        id=fd.id,
                        name=fd.name,
                        specialization=fd.specialization or "General Medicine",
                        consultation_fee=fd.consultation_fee or 300.0,
                        slot_duration_minutes=fd.slot_duration_minutes or 30,
                        working_hours=wh,
                        active=fd.active,
                    )
                    m_db.add(md)
                else:
                    md.name = fd.name
                    md.specialization = fd.specialization or "General Medicine"
                    md.consultation_fee = fd.consultation_fee or 300.0
                    md.slot_duration_minutes = fd.slot_duration_minutes or 30
                    md.working_hours = wh
                    md.active = fd.active

            # Sync Services
            for fs in f_svcs:
                ms = await m_db.get(ClinicService, fs.id)
                if not ms:
                    ms = ClinicService(
                        id=fs.id,
                        name=fs.name,
                        duration_minutes=fs.duration_minutes or 30,
                        fee=fs.fee or 300.0,
                        description=fs.description or "",
                    )
                    m_db.add(ms)
                else:
                    ms.name = fs.name
                    ms.duration_minutes = fs.duration_minutes or 30
                    ms.fee = fs.fee or 300.0
                    ms.description = fs.description or ""

            # Sync Holidays
            for fh in f_hols:
                mh = await m_db.get(ClinicHoliday, fh.id)
                if not mh:
                    mh = ClinicHoliday(
                        id=fh.id,
                        doctor_id=fh.doctor_id,
                        date=fh.date,
                        reason=fh.reason or "",
                    )
                    m_db.add(mh)
                else:
                    mh.doctor_id = fh.doctor_id
                    mh.date = fh.date
                    mh.reason = fh.reason or ""

            await m_db.commit()
            print(f"[SYNC] Synchronized {len(f_docs)} doctors, {len(f_svcs)} services, {len(f_hols)} holidays to mock clinic.")
    except Exception as exc:
        print(f"[SYNC ERROR] Failed to sync to mock clinic: {exc}")


async def sync_doctor_to_mock_clinic(doctor: Doctor):
    """Sync a single Doctor model to ClinicDoctor in Mock Clinic DB."""
    try:
        async with mock_clinic_session() as m_db:
            md = await m_db.get(ClinicDoctor, doctor.id)
            wh = doctor.working_hours or DEFAULT_WORKING_HOURS
            if not md:
                md = ClinicDoctor(
                    id=doctor.id,
                    name=doctor.name,
                    specialization=doctor.specialization or "General Medicine",
                    consultation_fee=doctor.consultation_fee or 300.0,
                    slot_duration_minutes=doctor.slot_duration_minutes or 30,
                    working_hours=wh,
                    active=doctor.active,
                )
                m_db.add(md)
            else:
                md.name = doctor.name
                md.specialization = doctor.specialization or "General Medicine"
                md.consultation_fee = doctor.consultation_fee or 300.0
                md.slot_duration_minutes = doctor.slot_duration_minutes or 30
                md.working_hours = wh
                md.active = doctor.active
            await m_db.commit()
    except Exception as exc:
        print(f"[SYNC ERROR] Failed to sync doctor {doctor.id}: {exc}")


async def sync_service_to_mock_clinic(service: Service):
    """Sync a single Service model to ClinicService in Mock Clinic DB."""
    try:
        async with mock_clinic_session() as m_db:
            ms = await m_db.get(ClinicService, service.id)
            if not ms:
                ms = ClinicService(
                    id=service.id,
                    name=service.name,
                    duration_minutes=service.duration_minutes or 30,
                    fee=service.fee or 300.0,
                    description=service.description or "",
                )
                m_db.add(ms)
            else:
                ms.name = service.name
                ms.duration_minutes = service.duration_minutes or 30
                ms.fee = service.fee or 300.0
                ms.description = service.description or ""
            await m_db.commit()
    except Exception as exc:
        print(f"[SYNC ERROR] Failed to sync service {service.id}: {exc}")


async def sync_holiday_to_mock_clinic(holiday: Holiday):
    """Sync a single Holiday model to ClinicHoliday in Mock Clinic DB."""
    try:
        async with mock_clinic_session() as m_db:
            mh = await m_db.get(ClinicHoliday, holiday.id)
            if not mh:
                mh = ClinicHoliday(
                    id=holiday.id,
                    doctor_id=holiday.doctor_id,
                    date=holiday.date,
                    reason=holiday.reason or "",
                )
                m_db.add(mh)
            else:
                mh.doctor_id = holiday.doctor_id
                mh.date = holiday.date
                mh.reason = holiday.reason or ""
            await m_db.commit()
    except Exception as exc:
        print(f"[SYNC ERROR] Failed to sync holiday {holiday.id}: {exc}")


async def delete_doctor_from_mock_clinic(doctor_id: str):
    """Remove a doctor from Mock Clinic DB."""
    try:
        async with mock_clinic_session() as m_db:
            md = await m_db.get(ClinicDoctor, doctor_id)
            if md:
                await m_db.delete(md)
                await m_db.commit()
    except Exception as exc:
        print(f"[SYNC ERROR] Failed to delete doctor {doctor_id}: {exc}")


async def delete_service_from_mock_clinic(service_id: str):
    """Remove a service from Mock Clinic DB."""
    try:
        async with mock_clinic_session() as m_db:
            ms = await m_db.get(ClinicService, service_id)
            if ms:
                await m_db.delete(ms)
                await m_db.commit()
    except Exception as exc:
        print(f"[SYNC ERROR] Failed to delete service {service_id}: {exc}")


async def delete_holiday_from_mock_clinic(holiday_id: str):
    """Remove a holiday from Mock Clinic DB."""
    try:
        async with mock_clinic_session() as m_db:
            mh = await m_db.get(ClinicHoliday, holiday_id)
            if mh:
                await m_db.delete(mh)
                await m_db.commit()
    except Exception as exc:
        print(f"[SYNC ERROR] Failed to delete holiday {holiday_id}: {exc}")
