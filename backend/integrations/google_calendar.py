"""Google Calendar adapter.

Overrides get_available_slots() to query the Google Calendar Freebusy API
and filter out slots that conflict with existing calendar events.

If credentials are missing or the API call fails, returns an empty list.
NEVER falls back to mock data — that would mislead users about real availability.

Calendar event insertion on booking confirmation is kept from the original adapter.
"""
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from config import settings
from integrations.mock_fhir import MockFHIRAdapter, DEFAULT_HOURS, DAY_KEYS
from models.schemas import SlotSchema


def _to_utc_iso(dt: datetime) -> str:
    """Return ISO-8601 string in UTC for the Google API."""
    if dt.tzinfo is None:
        # Assume Asia/Kolkata (+05:30) if naive
        dt = dt.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(s: str) -> datetime:
    """Parse an ISO-8601 string returned by Google Calendar to a naive local datetime."""
    # Google returns UTC strings like "2024-01-15T04:30:00Z"
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    # Convert to IST (UTC+5:30)
    ist = timezone(timedelta(hours=5, minutes=30))
    return dt.astimezone(ist).replace(tzinfo=None)


def _generate_slots(
    doctor_id: str,
    doctor_name: str,
    date: datetime,
    working_hours: dict,
    duration_minutes: int,
) -> List[SlotSchema]:
    """Generate all candidate slots for a doctor on a given date."""
    day_key = DAY_KEYS[date.weekday()]
    hours = working_hours.get(day_key) or DEFAULT_HOURS.get(day_key)
    if not hours:
        return []  # Holiday / day off

    start_h, start_m = map(int, hours["start"].split(":"))
    end_h, end_m = map(int, hours["end"].split(":"))

    slot_start = date.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
    day_end = date.replace(hour=end_h, minute=end_m, second=0, microsecond=0)

    slots: List[SlotSchema] = []
    while slot_start + timedelta(minutes=duration_minutes) <= day_end:
        slot_end = slot_start + timedelta(minutes=duration_minutes)
        label = f"{slot_start.strftime('%I:%M %p')} – {slot_end.strftime('%I:%M %p')}"
        slots.append(
            SlotSchema(
                id=f"{doctor_id}_{slot_start.strftime('%Y%m%dT%H%M')}",
                doctor_id=doctor_id,
                doctor_name=doctor_name,
                start=slot_start,
                end=slot_end,
                label=label,
                available=True,
            )
        )
        slot_start = slot_end
    return slots


def _is_busy(slot_start: datetime, slot_end: datetime, busy_intervals: list) -> bool:
    """Return True if the slot overlaps with any busy interval."""
    for b in busy_intervals:
        b_start = _parse_iso(b["start"])
        b_end = _parse_iso(b["end"])
        # Overlap: slot starts before busy ends AND slot ends after busy starts
        if slot_start < b_end and slot_end > b_start:
            return True
    return False


class GoogleCalendarAdapter(MockFHIRAdapter):
    """Foxwel adapter that uses Google Calendar for live slot availability."""

    def __init__(self, clinic_config: dict):
        super().__init__(clinic_config)
        self.calendar_id = (
            clinic_config.get("calendar_id") or settings.GOOGLE_CALENDAR_ID
        )
        self.timezone = clinic_config.get("timezone", "Asia/Kolkata")
        self.service = None

        creds_json = (
            clinic_config.get("service_account_json")
            or settings.GOOGLE_SERVICE_ACCOUNT_JSON
        )
        if creds_json:
            try:
                import json
                import os
                from google.oauth2.service_account import Credentials
                from googleapiclient.discovery import build

                if isinstance(creds_json, str):
                    resolved_path = None
                    if os.path.isfile(creds_json):
                        resolved_path = creds_json
                    else:
                        from pathlib import Path
                        cand = Path(__file__).resolve().parent.parent.parent / creds_json
                        if cand.is_file():
                            resolved_path = str(cand)

                    if resolved_path:
                        with open(resolved_path, "r", encoding="utf-8") as f:
                            data = json.load(f)
                    else:
                        data = json.loads(creds_json)
                else:
                    data = creds_json
                creds = Credentials.from_service_account_info(
                    data,
                    scopes=["https://www.googleapis.com/auth/calendar"],
                )
                self.service = build("calendar", "v3", credentials=creds)
            except Exception as exc:  # pragma: no cover
                print(f"[google_calendar] credentials error — adapter disabled: {exc}")
                self.service = None

    # ------------------------------------------------------------------
    # Live availability via Google Calendar Freebusy API
    # ------------------------------------------------------------------

    async def get_available_slots(
        self,
        doctor_id: str,
        date: datetime,
        service_duration_minutes: int = 30,
    ) -> List[SlotSchema]:
        """
        Return slots that are NOT blocked by existing Google Calendar events.

        Returns an empty list when:
        - No Google credentials are configured
        - Calendar ID is not set
        - The Freebusy API call fails

        NEVER returns mock data as a fallback — that would show fake availability.
        """
        self.last_error = None
        if not self.service or not self.calendar_id:
            self.last_error = "Google Calendar integration not configured (missing credentials or calendar ID)"
            print(
                f"[google_calendar] get_available_slots: {self.last_error}"
            )
            return []

        # Build query window for the full day
        day_start = date.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)

        try:
            body = {
                "timeMin": _to_utc_iso(day_start),
                "timeMax": _to_utc_iso(day_end),
                "timeZone": self.timezone,
                "items": [{"id": self.calendar_id}],
            }
            result = (
                self.service.freebusy()
                .query(body=body)
                .execute()
            )
            busy_intervals = (
                result.get("calendars", {})
                .get(self.calendar_id, {})
                .get("busy", [])
            )
        except Exception as exc:
            self.last_error = f"Google Calendar freebusy query failed: {exc}"
            print(f"[google_calendar] {self.last_error}")
            return []

        # Fetch doctor working hours from the clinic service or defaults
        try:
            doctors = await self.get_doctors()
            doctor_info = next((d for d in doctors if d.get("id") == doctor_id), None)
            working_hours = (
                doctor_info.get("working_hours", DEFAULT_HOURS) if doctor_info else DEFAULT_HOURS
            )
            doctor_name = doctor_info.get("name", "Doctor") if doctor_info else "Doctor"
        except Exception:
            working_hours = DEFAULT_HOURS
            doctor_name = "Doctor"

        # Generate all candidate slots and filter out busy ones
        all_slots = _generate_slots(
            doctor_id, doctor_name, date, working_hours, service_duration_minutes
        )
        try:
            from zoneinfo import ZoneInfo
            now_dt = datetime.now(ZoneInfo(self.timezone)).replace(tzinfo=None)
        except Exception:
            now_dt = datetime.now(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)

        available = [
            s for s in all_slots
            if not _is_busy(s.start, s.end, busy_intervals)
            and (s.start > now_dt or date.date() > now_dt.date())
        ]
        return available

    # ------------------------------------------------------------------
    # Booking confirmation — calls super() then inserts Google Calendar event
    # ------------------------------------------------------------------

    async def confirm_booking(
        self,
        hold_id: str,
        patient_id: str,
        payment_id: str,
        amount: float,
        service_id: Optional[str] = None,
        problem_description: Optional[str] = None,
    ) -> Optional[str]:
        ref = await super().confirm_booking(
            hold_id, patient_id, payment_id, amount, service_id, problem_description
        )
        if ref and self.service and self.calendar_id:
            try:
                from models.database import Booking, async_session
                async with async_session() as session:
                    b = await session.get(Booking, hold_id)
                if b:
                    self.service.events().insert(
                        calendarId=self.calendar_id,
                        body={
                            "summary": "Clinic appointment",
                            "start": {
                                "dateTime": b.slot_start.isoformat(),
                                "timeZone": self.timezone,
                            },
                            "end": {
                                "dateTime": b.slot_end.isoformat(),
                                "timeZone": self.timezone,
                            },
                            "description": (
                                f"Ref {ref} | Patient {patient_id} | Paid ₹{amount}"
                            ),
                        },
                    ).execute()
            except Exception as exc:  # pragma: no cover
                print(f"[google_calendar] event insert failed: {exc}")
        return ref
