"""Predicts wait times and recommends optimal appointment slots."""
import statistics
from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy import and_, func, select

from models.database import Booking, BookingStatus, async_session


class QueueIntelligenceEngine:
    def __init__(self, clinic_id: str):
        self.clinic_id = clinic_id

    async def analyze_slots(self, slots: List[dict], doctor_id: str,
                            target_date: datetime) -> List[dict]:
        history = await self._doctor_history(doctor_id)
        day_name = target_date.strftime("%A")
        hour_delays = history["hour_delays"]
        day_factor = history["day_patterns"].get(day_name, 1.0)
        avg_overrun = history["avg_overrun_minutes"]

        existing = await self._day_bookings(doctor_id, target_date)
        out = []
        for slot in slots:
            start = slot["start"]
            if isinstance(start, str):
                start = datetime.fromisoformat(start)
            end = slot["end"]
            if isinstance(end, str):
                end = datetime.fromisoformat(end)

            hour = start.hour
            historical = hour_delays.get(str(hour), 0)
            position = len([b for b in existing if b.slot_start < start])
            cumulative = position * avg_overrun * 0.7
            reset = 0.2 if hour in (9, 14) else 1.0
            predicted = max(0.0, (historical + cumulative) * day_factor * reset)

            if predicted <= 5:
                badge, text, prob = "green", "Usually on time", 0.1
            elif predicted <= 15:
                badge, text, prob = "yellow", f"~{int(predicted)} min wait likely", 0.4
            else:
                badge, text, prob = "red", f"~{int(predicted)} min delay expected", 0.7

            score = 100 - predicted * 2 - prob * 20 + (10 - position) * 3
            if hour in (9, 14):
                score += 15

            tip = ""
            if position == 0:
                tip = "First appointment of the day - minimal wait!"
            elif hour == 14 and position <= 1:
                tip = "Right after lunch break - fresh start!"
            elif predicted > 20:
                tip = "Consider an earlier slot for a shorter wait."
            if day_name == "Saturday":
                tip = (tip + " Saturdays are usually busier.").strip()

            out.append({
                **slot,
                "predicted_wait_minutes": round(predicted, 1),
                "delay_probability": prob,
                "queue_position": position + 1,
                "recommendation_score": round(max(0, score), 1),
                "badge": badge,
                "badge_text": text,
                "smart_tip": tip,
            })

        out.sort(key=lambda s: s["recommendation_score"], reverse=True)
        return out

    async def _doctor_history(self, doctor_id: str) -> dict:
        async with async_session() as session:
            since = datetime.now() - timedelta(days=90)
            res = await session.execute(
                select(Booking).where(and_(
                    Booking.doctor_id == doctor_id,
                    Booking.status == BookingStatus.CONFIRMED,
                    Booking.confirmed_at.isnot(None),
                    Booking.confirmed_at >= since,
                ))
            )
            bookings = res.scalars().all()

        if not bookings:
            return {"hour_delays": {}, "day_patterns": {}, "avg_overrun_minutes": 5}

        hour_delays, day_counts, overruns = {}, {}, []
        for b in bookings:
            duration = (b.slot_end - b.slot_start).total_seconds() / 60
            overrun = max(0.0, duration * 0.15)
            overruns.append(overrun)
            hour_delays.setdefault(str(b.slot_start.hour), []).append(overrun)
            day = b.slot_start.strftime("%A")
            day_counts[day] = day_counts.get(day, 0) + 1

        avg_hour = {h: statistics.mean(v) for h, v in hour_delays.items()}
        avg_daily = statistics.mean(day_counts.values()) if day_counts else 1
        patterns = {d: c / avg_daily for d, c in day_counts.items()}
        return {
            "hour_delays": avg_hour,
            "day_patterns": patterns,
            "avg_overrun_minutes": statistics.mean(overruns) if overruns else 5,
        }

    async def _day_bookings(self, doctor_id: str, date: datetime) -> List[Booking]:
        start = date.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        async with async_session() as session:
            res = await session.execute(
                select(Booking).where(and_(
                    Booking.doctor_id == doctor_id,
                    Booking.slot_start >= start,
                    Booking.slot_start < end,
                    Booking.status.in_([BookingStatus.CONFIRMED, BookingStatus.HELD]),
                )).order_by(Booking.slot_start)
            )
            return list(res.scalars().all())

    async def get_queue_update(self, booking_reference: str) -> Optional[dict]:
        async with async_session() as session:
            res = await session.execute(
                select(Booking).where(Booking.reference_code == booking_reference)
            )
            booking = res.scalar_one_or_none()
            if not booking:
                return None
            day_start = booking.slot_start.replace(hour=0, minute=0, second=0, microsecond=0)
            count_res = await session.execute(
                select(func.count(Booking.id)).where(and_(
                    Booking.doctor_id == booking.doctor_id,
                    Booking.slot_start < booking.slot_start,
                    Booking.slot_start >= day_start,
                    Booking.status == BookingStatus.CONFIRMED,
                ))
            )
            position = count_res.scalar() or 0

        history = await self._doctor_history(booking.doctor_id)
        delay = int(position * history["avg_overrun_minutes"] * 0.7)
        estimated = booking.slot_start + timedelta(minutes=delay)
        if delay <= 5:
            message = f"Doctor is on schedule. See you at {booking.slot_start.strftime('%I:%M %p')}!"
        else:
            message = (f"Running about {delay} mins behind. Estimated time: "
                       f"{estimated.strftime('%I:%M %p')}. You are #{position + 1} in queue.")
        return {
            "booking_reference": booking_reference,
            "original_time": booking.slot_start.isoformat(),
            "estimated_actual_time": estimated.isoformat(),
            "delay_minutes": delay,
            "queue_position": position + 1,
            "message": message,
        }
