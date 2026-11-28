"""Conversational booking agent following the strict 10-step booking flow.

Sequence:
1. Select a service from admin-configured services.
2. Ask for the appointment date.
3. Display doctors providing the selected service who are available on that date.
4. Display only unbooked appointment slots for the selected doctor and date.
5. Ask the patient to describe their problem.
6. Collect the patient's name and mobile number.
7. Send OTP via Zapier + Twilio.
8. Ask the patient to enter the OTP.
9. Verify the OTP securely.
10. Only after successful verification, check slot availability & confirm appointment.
"""
import re
from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy import select

from config import settings
from integrations.base import BookingInterface
from integrations.mock_fhir import DAY_KEYS, DEFAULT_HOURS
from models.database import Doctor, FAQ, Service, async_session
from services.audit_logger import AuditAction, AuditLogger
from services.otp_service import mask_phone
from services.queue_intelligence import QueueIntelligenceEngine
from services.symptom_router import REGION_MAP, SymptomRouter

EMERGENCY_KEYWORDS = [
    "chest pain", "heart attack", "heavy bleeding", "can't breathe",
    "cannot breathe", "unconscious", "severe pain", "stroke", "seizure",
    "choking", "accident", "emergency", "dying", "suicide",
    "chhati mein dard", "khoon bah raha", "saans nahi", "behosh",
    "ede novu", "raktasrava", "usirata",
]
MEDICAL_ADVICE_PATTERNS = [
    "should i take", "what medicine", "is this cancer", "diagnose",
    "prescription", "what disease", "treatment for", "which tablet",
]

TRANSLATIONS = {
    "en": {
        "emergency": ("This sounds like an emergency. Please call your clinic "
                      "immediately or dial 112 for emergency services. Do NOT wait."),
        "no_medical_advice": ("I'm an appointment booking assistant. I cannot provide "
                              "medical advice or diagnoses. Please consult a doctor. "
                              "Shall I help you book an appointment?"),
        "handoff": ("I'm connecting you with the clinic staff for further assistance. "
                    "Someone will respond shortly."),
        "ask_service": "Please select a service from the options below:",
        "ask_date": "Which date would you like to book your appointment for?",
        "ask_problem": "Please briefly describe your problem or reason for the visit:",
        "ask_patient_details": "Please share your full name and mobile number so we can send an OTP to verify your booking.",
        "ask_name": "What is your full name?",
        "ask_phone": "What is your mobile number (e.g. 9876543210 or +919876543210)?",
    },
    "hi": {
        "emergency": ("Yeh emergency lagti hai. Kripya turant clinic ko call karein "
                      "ya 112 par call karein."),
        "no_medical_advice": ("Main appointment booking assistant hoon. Main medical "
                              "salah nahi de sakta. Kya main appointment book karun?"),
        "handoff": "Main aapko clinic staff se jod raha hoon.",
        "ask_service": "Kripya neeche di gayi services mein se ek chunein:",
        "ask_date": "Aap kis tareekh (date) ke liye appointment book karna chahte hain?",
        "ask_problem": "Kripya apni samasya ya visit ka kaaran batayein:",
        "ask_patient_details": "OTP verification ke liye kripya apna poora naam aur mobile number batayein.",
        "ask_name": "Kripya apna poora naam batayein.",
        "ask_phone": "Kripya apna 10-digit mobile number batayein.",
    },
    "kn": {
        "emergency": ("Idu ture paristhiti. Dayavittu clinic ge kare maadi athava "
                      "112 ge kare maadi."),
        "no_medical_advice": ("Naanu appointment booking sahaya. Naanu vaidya salah "
                              "needa saadhya illa."),
        "handoff": "Naanu nimage clinic sibbandige samparkisuttiddene.",
        "ask_service": "Dayavittu kelagina sevegalalli ondu aayke maadi:",
        "ask_date": "Neevu yaava dinaanka (date) ge appointment book maadabeku?",
        "ask_problem": "Dayavittu nimma samasye athava kaaranavannu tilisi:",
        "ask_patient_details": "OTP verification gaagi nimma poora hesaru mattu mobile number tilisi.",
        "ask_name": "Dayavittu nimma poora hesaru heli.",
        "ask_phone": "Dayavittu nimma 10 ankada mobile number heli.",
    },
}

WEEKDAYS = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "friday": 4, "fri": 4, "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

# Domain groups so admin-named services (e.g. "Dental") match doctor specializations (e.g. "Dentist")
_SPECIALTY_GROUPS = [
    {"dent", "dental", "dentist", "tooth", "teeth", "root", "canal", "scaling", "filling", "orthodont", "endodont", "periodont", "oral"},
    {"general", "physician", "medicine", "checkup", "consult", "consultation", "family", "primary"},
    {"cardio", "cardiology", "cardiologist", "heart"},
    {"derma", "dermatology", "dermatologist", "skin"},
    {"pediatr", "pediatrics", "pediatrician", "child", "children", "kids"},
    {"ophthalm", "ophthalmology", "ophthalmologist", "eye", "vision", "optom"},
    {"ent", "ear", "nose", "throat", "otolaryng"},
    {"ortho", "orthopedic", "orthopedics", "orthopaedic", "bone", "joint"},
    {"gynec", "gynecology", "gynecologist", "obstetric", "obgyn", "women"},
    {"neuro", "neurology", "neurologist", "brain", "nerve"},
]

_GENERIC_SERVICE_WORDS = {"consultation", "consult", "checkup", "appointment", "visit", "follow-up", "followup"}


class BookingAgent:
    def __init__(self, clinic_id: str, adapter: BookingInterface,
                 audit: AuditLogger, session_id: str, clinic=None):
        self.clinic_id = clinic_id
        self.adapter = adapter
        self.audit = audit
        self.session_id = session_id
        self.clinic = clinic
        self.language = "en"
        self.queue = QueueIntelligenceEngine(clinic_id)
        self.state = {
            "stage": "initial_menu",
            "service_id": None,
            "service_name": None,
            "service_duration": None,
            "service_fee": None,
            "preferred_date": None,
            "doctor_id": None,
            "doctor_name": None,
            "available_doctors": [],
            "selected_slot": None,
            "hold_id": None,
            "problem_description": None,
            "phone": None,
            "phone_verified": False,
            "patient_id": None,
            "patient_name": None,
            "is_new_patient": None,
            "consent_given": False,
            "payment_completed": False,
            "booking_reference": None,
            "message_count": 0,
            "last_slots": [],
            "cancel_booking_ref": None,
            "cancel_booking_data": None,
            "cancel_auth_verified": False,
        }
        self.history = []

    # ── helpers ──────────────────────────────────────────────────────
    @property
    def llm_available(self) -> bool:
        return bool(settings.USE_LLM and settings.OPENAI_API_KEY)

    def t(self, key: str) -> str:
        return TRANSLATIONS.get(self.language, TRANSLATIONS["en"]).get(key, key)

    def set_language(self, lang: str):
        if lang in ("en", "hi", "kn"):
            self.language = lang

    def set_consent(self, consent: bool):
        self.state["consent_given"] = bool(consent)

    def _check_emergency(self, text: str) -> bool:
        low = text.lower()
        return any(k in low for k in EMERGENCY_KEYWORDS)

    def _check_medical_advice(self, text: str) -> bool:
        low = text.lower()
        return any(p in low for p in MEDICAL_ADVICE_PATTERNS)

    async def _doctors(self) -> List[Doctor]:
        async with async_session() as session:
            res = await session.execute(
                select(Doctor).where(
                    Doctor.clinic_id == self.clinic_id,
                    Doctor.active == True,  # noqa: E712
                )
            )
            return list(res.scalars().all())

    async def _services(self) -> List[Service]:
        async with async_session() as session:
            res = await session.execute(
                select(Service).where(Service.clinic_id == self.clinic_id)
            )
            return list(res.scalars().all())

    @staticmethod
    def _tokenize(text: str) -> set[str]:
        return {w for w in re.findall(r"[a-z]+", (text or "").lower()) if len(w) >= 3}

    @classmethod
    def _doctor_provides_service(cls, doctor: Doctor, service: Service) -> bool:
        spec_tokens = cls._tokenize(doctor.specialization or "")
        svc_tokens = cls._tokenize(f"{service.name} {service.description or ''}")
        if not spec_tokens:
            return False

        # Direct or shared >=4-char stem match (e.g. "dental" vs "dentist")
        for st in spec_tokens:
            for vt in svc_tokens:
                if st == vt or st in vt or vt in st:
                    return True
                if len(st) >= 4 and len(vt) >= 4 and st[:4] == vt[:4]:
                    return True

        # Specialty group match
        for group in _SPECIALTY_GROUPS:
            spec_hit = any(any(st.startswith(g) or g in st for g in group) for st in spec_tokens)
            svc_hit = any(any(vt.startswith(g) or g in vt for g in group) for vt in svc_tokens)
            if spec_hit and svc_hit:
                return True

        return False

    @property
    def clinic_timezone(self) -> str:
        return (self.clinic.timezone if self.clinic and self.clinic.timezone else "Asia/Kolkata")

    def _now(self) -> datetime:
        try:
            from zoneinfo import ZoneInfo
            return datetime.now(ZoneInfo(self.clinic_timezone)).replace(tzinfo=None)
        except Exception:
            return datetime.now().replace(tzinfo=None)

    def _parse_date(self, text: str, now: Optional[datetime] = None) -> Optional[datetime]:
        low = (text or "").strip().lower()
        if not low:
            return None
        if now is None:
            now = self._now().replace(hour=0, minute=0, second=0, microsecond=0)
        else:
            now = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if any(w in low for w in ("today", "aaj", "indu")):
            return now
        if any(w in low for w in ("tomorrow", "tmrw", "kal", "naale")):
            return now + timedelta(days=1)

        m = re.search(r"(\d{4}-\d{2}-\d{2})", low)
        if m:
            try:
                return datetime.strptime(m.group(1), "%Y-%m-%d")
            except ValueError:
                pass

        m = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", low)
        if m:
            d, mo, y = m.groups()
            y_int = int(y) + (2000 if len(y) == 2 else 0)
            try:
                return datetime(y_int, int(mo), int(d))
            except ValueError:
                pass

        # e.g. "30 Nov" or "Nov 30" or "30 November 2026"
        for fmt in ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y", "%d %b", "%d %B", "%b %d", "%B %d"):
            try:
                parsed = datetime.strptime(low.title(), fmt)
                if "%Y" not in fmt:
                    parsed = parsed.replace(year=now.year)
                    if parsed < now:
                        parsed = parsed.replace(year=now.year + 1)
                return parsed
            except ValueError:
                continue

        for name, idx in WEEKDAYS.items():
            if re.search(rf"\b{name}\b", low):
                ahead = (idx - now.weekday()) % 7
                if ahead == 0:
                    ahead = 7
                return now + timedelta(days=ahead)

        return None

    @staticmethod
    def normalize_phone(text: str) -> Optional[str]:
        raw = (text or "").strip()
        if raw.startswith("+"):
            cleaned = "+" + re.sub(r"\D", "", raw)
            if re.fullmatch(r"\+[1-9]\d{7,14}", cleaned):
                if cleaned.startswith("+91") and len(cleaned) == 13:
                    if cleaned[3] not in "6789":
                        return None
                return cleaned
        digits = re.sub(r"\D", "", raw)
        if len(digits) == 10 and digits[0] in "6789":
            return "+91" + digits
        if len(digits) == 11 and digits.startswith("0") and digits[1] in "6789":
            return "+91" + digits[1:]
        if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
            return "+" + digits
        if 11 <= len(digits) <= 15 and digits[0] != "0":
            return "+" + digits
        return None

    def _reset_booking_flow(self):
        self.state.update({
            "service_id": None,
            "service_name": None,
            "service_duration": None,
            "service_fee": None,
            "preferred_date": None,
            "doctor_id": None,
            "doctor_name": None,
            "available_doctors": [],
            "selected_slot": None,
            "hold_id": None,
            "problem_description": None,
            "phone": None,
            "phone_verified": False,
            "patient_id": None,
            "patient_name": None,
            "is_new_patient": None,
            "payment_completed": False,
            "booking_reference": None,
            "last_slots": [],
        })

    # ── Step 1: Select Service ───────────────────────────────────────
    async def prompt_services(self, intro: Optional[str] = None) -> dict:
        services = await self._services()
        if not services:
            return {
                "type": "bot_message",
                "text": "No hospital services are configured yet. Please contact the clinic administrator.",
            }
        self._reset_booking_flow()
        self.state["stage"] = "selecting_service"
        return {
            "type": "service_options",
            "text": intro or self.t("ask_service"),
            "services": [
                {
                    "id": s.id,
                    "name": s.name,
                    "name_hi": s.name_hi,
                    "name_kn": s.name_kn,
                    "duration_minutes": s.duration_minutes,
                    "fee": s.fee,
                    "description": s.description or "",
                }
                for s in services
            ],
        }

    async def handle_select_service(self, service_id_or_text: str) -> dict:
        services = await self._services()
        if not services:
            return {
                "type": "bot_message",
                "text": "No hospital services are configured yet.",
            }
        query = (service_id_or_text or "").strip()
        low = query.lower()
        chosen = None

        for s in services:
            if s.id == query:
                chosen = s
                break
        if not chosen and query.isdigit():
            idx = int(query) - 1
            if 0 <= idx < len(services):
                chosen = services[idx]
        if not chosen:
            for s in services:
                if s.name.lower() == low or s.name.lower() in low or low in s.name.lower():
                    chosen = s
                    break
        if not chosen:
            for s in services:
                if any(w in low for w in s.name.lower().split() if len(w) > 3):
                    chosen = s
                    break

        if not chosen:
            return await self.prompt_services("Please select one of the available services:")

        self.state.update({
            "service_id": chosen.id,
            "service_name": chosen.name,
            "service_duration": chosen.duration_minutes or 30,
            "service_fee": chosen.fee,
            "stage": "selecting_date",
        })
        return {
            "type": "date_prompt",
            "text": f"Selected {chosen.name} (Rs.{chosen.fee:.0f}, {chosen.duration_minutes} min). {self.t('ask_date')}",
            "min_date": datetime.now().strftime("%Y-%m-%d"),
            "service": {
                "id": chosen.id,
                "name": chosen.name,
                "fee": chosen.fee,
                "duration_minutes": chosen.duration_minutes,
            },
        }

    # ── Step 2 & 3: Date -> Doctors providing service & available ────
    async def handle_select_date(self, date_text: str) -> dict:
        if not self.state.get("service_id"):
            return await self.prompt_services()

        today = self._now().replace(hour=0, minute=0, second=0, microsecond=0)
        target = self._parse_date(date_text)
        if not target:
            return {
                "type": "date_prompt",
                "text": "I couldn't recognize that date. Please pick a date (e.g. today, tomorrow, or YYYY-MM-DD):",
                "min_date": today.strftime("%Y-%m-%d"),
            }

        if target < today:
            return {
                "type": "date_prompt",
                "text": "Please choose today or a future date for your appointment:",
                "min_date": today.strftime("%Y-%m-%d"),
            }

        self.state["preferred_date"] = target.strftime("%Y-%m-%d")

        # Find doctors providing the selected service
        async with async_session() as session:
            service = await session.get(Service, self.state["service_id"])
        all_doctors = await self._doctors()
        if not service or not all_doctors:
            return {
                "type": "bot_message",
                "text": "No doctors are currently available at this clinic.",
            }

        matching_doctors = [d for d in all_doctors if self._doctor_provides_service(d, service)]
        if not matching_doctors:
            svc_words = self._tokenize(service.name)
            if svc_words & _GENERIC_SERVICE_WORDS:
                matching_doctors = [
                    d for d in all_doctors if "general" in (d.specialization or "").lower()
                ] or all_doctors

        if not matching_doctors:
            self.state["stage"] = "selecting_service"
            return await self.prompt_services(
                f"Sorry, no active doctors currently provide {service.name}. Please choose another service:"
            )

        duration = self.state.get("service_duration") or 30
        day_key = DAY_KEYS[target.weekday()]
        available_doctors = []
        errors = []
        for doc in matching_doctors:
            slots = await self.adapter.get_available_slots(doc.id, target, duration)
            last_err = getattr(self.adapter, "last_error", None)
            if last_err:
                errors.append(last_err)
            if not slots:
                continue
            hours_map = doc.working_hours or DEFAULT_HOURS
            hrs = hours_map.get(day_key)
            hours_label = f"{hrs['start']} - {hrs['end']}" if hrs else "Available"
            available_doctors.append({
                "id": doc.id,
                "name": doc.name,
                "specialization": doc.specialization or "General",
                "consultation_fee": doc.consultation_fee,
                "slot_duration_minutes": doc.slot_duration_minutes,
                "working_hours": hours_label,
                "available_slots_count": len(slots),
            })

        if not available_doctors:
            if errors and len(errors) == len(matching_doctors):
                print(f"[AVAILABILITY] Integration error for service {service.name} on {target.strftime('%Y-%m-%d')}: {errors[0]}")
                return {
                    "type": "bot_message",
                    "text": (
                        f"We are temporarily unable to retrieve availability for {service.name} due to a technical "
                        f"issue with our clinic scheduling system. Please try again shortly or contact clinic reception."
                    ),
                }

            self.state["stage"] = "selecting_date"
            return {
                "type": "date_prompt",
                "text": (
                    f"No doctors for {service.name} have open slots on "
                    f"{target.strftime('%A, %B %d, %Y')}. Please choose another date:"
                ),
                "min_date": today.strftime("%Y-%m-%d"),
            }

        self.state["available_doctors"] = available_doctors
        self.state["stage"] = "selecting_doctor"
        return {
            "type": "doctor_options",
            "text": (
                f"Doctors available for {service.name} on "
                f"{target.strftime('%A, %B %d, %Y')}. Please choose a doctor:"
            ),
            "date": self.state["preferred_date"],
            "doctors": available_doctors,
        }

    # ── Step 4: Display only unbooked slots for doctor & date ────────
    async def handle_select_doctor(self, doctor_id_or_text: str) -> dict:
        if not self.state.get("preferred_date"):
            return await self.prompt_services()

        candidates = self.state.get("available_doctors") or []
        query = (doctor_id_or_text or "").strip()
        low = query.lower()
        chosen = None

        for d in candidates:
            if d["id"] == query:
                chosen = d
                break
        if not chosen and query.isdigit():
            idx = int(query) - 1
            if 0 <= idx < len(candidates):
                chosen = candidates[idx]
        if not chosen:
            for d in candidates:
                name_low = d["name"].lower()
                parts = [p for p in name_low.replace("dr.", "").replace("dr", "").split() if p]
                if name_low == low or low in name_low or any(p in low for p in parts):
                    chosen = d
                    break

        if not chosen:
            return {
                "type": "doctor_options",
                "text": "Please select one of the available doctors below:",
                "date": self.state["preferred_date"],
                "doctors": candidates,
            }

        self.state["doctor_id"] = chosen["id"]
        self.state["doctor_name"] = chosen["name"]
        return await self.show_available_slots_for_selected_doctor()

    async def show_available_slots_for_selected_doctor(self, prefix_text: Optional[str] = None) -> dict:
        doctor_id = self.state.get("doctor_id")
        date_str = self.state.get("preferred_date")
        if not doctor_id or not date_str:
            return await self.prompt_services()

        target = datetime.strptime(date_str, "%Y-%m-%d")
        duration = self.state.get("service_duration") or 30
        slots = await self.adapter.get_available_slots(doctor_id, target, duration)

        await self.audit.log(AuditAction.SLOT_SEARCHED, {
            "doctor_id": doctor_id,
            "date": date_str,
            "slots_found": len(slots),
        })

        if not slots:
            last_err = getattr(self.adapter, "last_error", None)
            if last_err:
                print(f"[AVAILABILITY] Failed to fetch slots for doctor {doctor_id}: {last_err}")
                return {
                    "type": "bot_message",
                    "text": "Unable to load slots for this doctor due to a scheduling system issue. Please choose another doctor or try again shortly.",
                }
            self.state["stage"] = "selecting_date"
            today = self._now().replace(hour=0, minute=0, second=0, microsecond=0)
            return {
                "type": "date_prompt",
                "text": (
                    f"{prefix_text + ' ' if prefix_text else ''}"
                    f"No unbooked slots remain for {self.state.get('doctor_name')} on "
                    f"{target.strftime('%A, %B %d, %Y')}. Please choose another date:"
                ),
                "min_date": today.strftime("%Y-%m-%d"),
            }

        raw = [{
            "id": s.id,
            "label": s.label,
            "start": s.start.isoformat(),
            "end": s.end.isoformat(),
            "doctor_id": s.doctor_id,
            "doctor_name": s.doctor_name,
        } for s in slots]
        enriched = await self.queue.analyze_slots(raw, doctor_id, target)
        self.state["last_slots"] = enriched
        self.state["stage"] = "showing_slots"

        msg = (
            prefix_text
            or f"Available unbooked slots for {self.state.get('doctor_name')} on {target.strftime('%A, %B %d, %Y')}:"
        )
        return {
            "type": "slot_options",
            "text": msg,
            "slots": enriched,
        }

    # ── Step 5: Select slot (without locking!) & ask problem ─────────
    async def is_slot_still_available(self, doctor_id: str, start: datetime,
                                       duration: int) -> bool:
        slots = await self.adapter.get_available_slots(doctor_id, start, duration)
        return any(s.start == start for s in slots)

    async def handle_select_slot(self, slot_id_or_text: str) -> dict:
        query = (slot_id_or_text or "").strip()
        last_slots = self.state.get("last_slots", [])
        slot = next((s for s in last_slots if s["id"] == query), None)

        if not slot and query.isdigit():
            idx = int(query) - 1
            if 0 <= idx < len(last_slots):
                slot = last_slots[idx]
        if not slot:
            low = query.lower()
            slot = next((s for s in last_slots if low and low in s.get("label", "").lower()), None)

        if not slot:
            return {
                "type": "slot_options",
                "text": "Please pick one of the available slots below:",
                "slots": last_slots,
            }

        doctor_id = slot.get("doctor_id") or self.state.get("doctor_id")
        start = datetime.fromisoformat(slot["start"])
        duration = self.state.get("service_duration") or 30
        still_open = await self.is_slot_still_available(doctor_id, start, duration)
        if not still_open:
            return await self.show_available_slots_for_selected_doctor(
                "Sorry, that slot was just taken. Please pick another unbooked slot:"
            )

        self.state["selected_slot"] = {
            "id": slot["id"],
            "start": slot["start"],
            "end": slot["end"],
            "doctor_id": doctor_id,
            "label": slot.get("label", start.strftime("%I:%M %p")),
        }

        # If phone is already verified (e.g., slot became unavailable during verification and user picked a new slot)
        if self.state.get("phone_verified"):
            return {"type": "ready_to_confirm"}

        # Otherwise Step 5: Ask patient to describe their problem (do NOT permanently reserve slot yet!)
        self.state["stage"] = "awaiting_problem"
        problem_desc = self.state.get("problem_description")
        prompt_txt = self.t("ask_problem")
        if problem_desc:
            prompt_txt = f"Reason for visit recorded: {problem_desc}.\nFeel free to add any additional notes, or reply 'ok' to proceed to patient details:"
        return {
            "type": "bot_message",
            "text": (
                f"You selected {slot.get('label', start.strftime('%I:%M %p'))} with "
                f"{self.state.get('doctor_name')}.\n{prompt_txt}"
            ),
        }

    # ── Step 6: Problem -> Collect Name & Mobile Number ──────────────
    async def handle_problem(self, text: str) -> dict:
        desc = (text or "").strip()
        if desc.lower() in ("ok", "yes", "confirm", "proceed", "continue") and self.state.get("problem_description"):
            pass
        elif len(desc) >= 2:
            self.state["problem_description"] = desc
        elif not self.state.get("problem_description"):
            return {"type": "bot_message", "text": self.t("ask_problem")}
        self.state["stage"] = "awaiting_patient_details"
        return {
            "type": "patient_details_required",
            "text": self.t("ask_patient_details"),
            "patient_name": self.state.get("patient_name") or "",
            "phone": self.state.get("phone") or "",
        }

    async def handle_patient_details(self, name: str, phone: str, consent: bool = True) -> dict:
        clean_name = (name or "").strip()
        if len(clean_name) < 2:
            return {"type": "bot_message", "text": "Please enter your full name (at least 2 characters)."}

        norm_phone = self.normalize_phone(phone)
        if not norm_phone:
            return {
                "type": "bot_message",
                "text": "Please enter a valid mobile number (e.g. 9876543210 or +919876543210).",
            }

        if not consent:
            return {
                "type": "patient_details_required",
                "text": "Please accept the privacy consent to proceed with OTP verification.",
                "patient_name": clean_name,
                "phone": phone,
            }

        self.set_consent(True)
        await self.audit.log(AuditAction.CONSENT_GIVEN, {"consent": True})

        self.state.update({
            "patient_name": clean_name,
            "phone": norm_phone,
            "phone_verified": False,
            "stage": "awaiting_otp",
        })
        existing = await self.adapter.find_patient(norm_phone, self.clinic_id)
        if existing:
            self.state.update({
                "patient_id": existing["id"],
                "is_new_patient": False,
            })
        else:
            self.state["is_new_patient"] = True

        return {
            "type": "otp_required",
            "phone": mask_phone(norm_phone),
        }

    async def _handle_patient_details_text(self, text: str) -> dict:
        raw = (text or "").strip()
        # Try extracting both name & phone if provided together (e.g. "John Doe, 9876543210")
        phone_match = re.search(r"(\+?\d[\d\s\-()]{7,16}\d)", raw)
        if phone_match:
            phone_part = phone_match.group(1)
            norm = self.normalize_phone(phone_part)
            name_part = (raw[:phone_match.start()] + " " + raw[phone_match.end():]).strip(" ,;-")
            if name_part and len(name_part) >= 2 and norm:
                return await self.handle_patient_details(name_part, norm, consent=True)
            if norm:
                self.state["phone"] = norm
                if self.state.get("patient_name"):
                    return await self.handle_patient_details(self.state["patient_name"], norm, consent=True)
                return {"type": "bot_message", "text": self.t("ask_name")}

        # Otherwise treat as name if name not yet collected
        if not self.state.get("patient_name") and len(raw) >= 2 and not raw.isdigit():
            self.state["patient_name"] = raw
            if self.state.get("phone"):
                return await self.handle_patient_details(raw, self.state["phone"], consent=True)
            return {"type": "bot_message", "text": f"Thanks, {raw}. {self.t('ask_phone')}"}

        return {
            "type": "patient_details_required",
            "text": self.t("ask_patient_details"),
            "patient_name": self.state.get("patient_name") or "",
            "phone": self.state.get("phone") or "",
        }

    # ── Fee helper ───────────────────────────────────────────────────
    async def get_fee(self):
        fee, service_name = 500.0, "Consultation"
        if self.state.get("service_id"):
            async with async_session() as session:
                svc = await session.get(Service, self.state["service_id"])
                if svc:
                    fee, service_name = svc.fee, svc.name
        elif self.state.get("doctor_id"):
            async with async_session() as session:
                doc = await session.get(Doctor, self.state["doctor_id"])
                if doc:
                    fee, service_name = doc.consultation_fee, "Consultation"
        return fee, service_name

    async def proceed_to_payment(self) -> dict:
        fee, service_name = await self.get_fee()
        self.state["stage"] = "awaiting_payment"
        return {
            "type": "payment_required",
            "payment": {
                "service": service_name,
                "doctor": self.state.get("doctor_name", "Doctor"),
                "amount": fee,
                "gateway": "Razorpay (Mock)" if settings.PAYMENT_MOCK_MODE or not settings.RAZORPAY_KEY_ID else "Razorpay",
                "gateway_key": settings.RAZORPAY_KEY_ID,
                "order_id": "",
                "phone": mask_phone(self.state.get("phone", "")),
                "mock": settings.PAYMENT_MOCK_MODE or not settings.RAZORPAY_KEY_ID,
            },
        }

    # ── FAQ / cancel / reschedule ────────────────────────────────────
    async def answer_faq(self, question: str) -> dict:
        async with async_session() as session:
            res = await session.execute(
                select(FAQ).where(FAQ.clinic_id == self.clinic_id)
            )
            faqs = list(res.scalars().all())
        if not faqs:
            return {"type": "handoff", "message": self.t("handoff")}
        q = set((question or "").lower().split())
        best, score = None, 0
        for f in faqs:
            s = len(q & set(f.question.lower().split()))
            if s > score:
                best, score = f, s
        if best and score >= 2:
            return {"type": "bot_message", "text": best.answer}
        return {"type": "handoff", "message": self.t("handoff")}

    def show_initial_menu(self, text: Optional[str] = None) -> dict:
        self.state["stage"] = "initial_menu"
        clinic_name = self.clinic.name if self.clinic else "Foxwel Hospital"
        msg = text or f"Welcome to {clinic_name}! Please choose an option to get started:"
        return {
            "type": "initial_menu",
            "text": msg,
            "options": [
                {"id": "book", "label": "📅 Book an Appointment"},
                {"id": "cancel", "label": "❌ Cancel an Appointment"},
            ],
        }

    async def start_booking_flow(self) -> dict:
        self.state["stage"] = "selecting_service"
        return await self.prompt_services("Let's get your appointment booked! Which hospital service do you need?")

    async def start_cancel_flow(self) -> dict:
        self.state["stage"] = "awaiting_cancel_reference"
        self.state["cancel_booking_ref"] = None
        self.state["cancel_booking_data"] = None
        self.state["cancel_auth_verified"] = False
        return {
            "type": "cancel_reference_prompt",
            "text": "Please enter your appointment Booking Reference (e.g. BK12345678):",
        }

    async def handle_cancel_reference(self, reference_text: str) -> dict:
        ref = (reference_text or "").strip().upper()
        m = re.search(r"BK[A-Z0-9]{6,}", ref)
        if m:
            ref = m.group(0)

        if not ref or len(ref) < 4:
            return {
                "type": "cancel_reference_prompt",
                "text": "Please provide a valid Booking Reference (e.g. BK12345678):",
            }

        async with async_session() as session:
            from models.database import Booking, Patient, Doctor, Service, Clinic, BookingStatus
            q = (
                select(Booking, Patient, Doctor, Service, Clinic)
                .join(Doctor, Booking.doctor_id == Doctor.id)
                .join(Clinic, Booking.clinic_id == Clinic.id)
                .outerjoin(Patient, Booking.patient_id == Patient.id)
                .outerjoin(Service, Booking.service_id == Service.id)
                .where(Booking.reference_code == ref)
            )
            res = await session.execute(q)
            row = res.first()

            if not row:
                return {
                    "type": "cancel_reference_prompt",
                    "error": True,
                    "text": f"No appointment was found with reference '{ref}'. Please check the reference and try again, or type 'menu' to return:",
                }

            booking, patient, doctor, service, clinic = row

            if booking.status == BookingStatus.CANCELLED:
                return {
                    "type": "bot_message",
                    "text": f"Appointment {ref} is already cancelled in our system.",
                    "show_menu": True,
                }

            self.state["cancel_booking_ref"] = ref
            self.state["cancel_booking_data"] = {
                "booking_id": booking.id,
                "reference": ref,
                "patient_name": patient.name if patient else "Patient",
                "patient_phone": patient.phone if patient else "",
                "doctor_name": doctor.name if doctor else "Doctor",
                "service_name": service.name if service else "Consultation",
                "slot_start": booking.slot_start.isoformat(),
                "slot_end": booking.slot_end.isoformat(),
                "amount": float(booking.amount or 0.0),
                "clinic_name": clinic.name if clinic else "Clinic",
                "clinic_refund_policy": clinic.refund_policy or {},
            }
            self.state["stage"] = "awaiting_cancel_auth"

            # Step 2: Verify patient identity before displaying appointment details
            phone_suffix = patient.phone[-4:] if patient and patient.phone else "****"
            return {
                "type": "cancel_auth_prompt",
                "reference": ref,
                "text": f"For your security and privacy, please enter the mobile number registered with booking {ref} (ending in {phone_suffix}) to verify your identity:",
            }

    async def handle_cancel_auth(self, phone_text: str) -> dict:
        b_data = self.state.get("cancel_booking_data")
        if not b_data:
            return await self.start_cancel_flow()

        ref = b_data["reference"]
        booked_phone = b_data["patient_phone"]
        req_phone = (phone_text or "").strip()

        from services.receipt_service import verify_patient_access
        if not verify_patient_access(booked_phone, req_phone):
            return {
                "type": "cancel_auth_prompt",
                "reference": ref,
                "error": True,
                "text": f"Verification failed: The mobile number entered does not match booking {ref}. Please enter the correct registered mobile number:",
            }

        # Identity verified!
        self.state["cancel_auth_verified"] = True
        self.state["stage"] = "awaiting_cancel_confirmation"

        # Calculate refund policy
        policy = b_data["clinic_refund_policy"] or {}
        start_dt = datetime.fromisoformat(b_data["slot_start"])
        hours_until = (start_dt - datetime.now()).total_seconds() / 3600
        cancel_before = policy.get("cancel_before_hours", 24)

        if hours_until >= cancel_before:
            pct = policy.get("refund_percent", 100)
            policy_desc = f"Eligible for a {pct}% refund (cancelled {cancel_before}h+ in advance)."
        else:
            pct = policy.get("late_cancel_refund_percent", 0)
            policy_desc = f"Late cancellation (< {cancel_before}h): {pct}% refund applies."

        refund_amt = round((b_data["amount"] or 0) * pct / 100, 2)
        b_data["calculated_refund_amount"] = refund_amt
        b_data["calculated_refund_percent"] = pct

        appt_time_fmt = start_dt.strftime("%A, %d %b %Y at %I:%M %p")

        # Step 3 & 4: Show appointment details, cancellation/refund policy, and ask for explicit confirmation
        return {
            "type": "cancel_confirm_prompt",
            "reference": ref,
            "patient_name": b_data["patient_name"],
            "doctor": b_data["doctor_name"],
            "service": b_data["service_name"],
            "appointment_time": appt_time_fmt,
            "amount_paid": b_data["amount"],
            "refund_amount": refund_amt,
            "refund_percent": pct,
            "policy_summary": policy_desc,
            "text": (
                f"Appointment Verified!\n\n"
                f"• Reference: {ref}\n"
                f"• Doctor: Dr. {b_data['doctor_name']}\n"
                f"• Service: {b_data['service_name']}\n"
                f"• When: {appt_time_fmt}\n"
                f"• Paid: Rs.{b_data['amount']:.2f}\n"
                f"• Refund Policy: {policy_desc} (Refund amount: Rs.{refund_amt:.2f})\n\n"
                f"Are you sure you want to cancel this appointment?"
            ),
            "options": [
                {"id": "confirm_cancel", "label": "❌ Confirm Cancellation", "danger": True},
                {"id": "keep_appointment", "label": "✓ Keep Appointment"},
            ],
        }

    async def handle_cancel_confirm(self, confirmed: bool) -> dict:
        b_data = self.state.get("cancel_booking_data")
        if not b_data or not self.state.get("cancel_auth_verified"):
            return self.show_initial_menu("Session expired. Please choose an option:")

        ref = b_data["reference"]

        if not confirmed:
            self.state["stage"] = "initial_menu"
            return {
                "type": "bot_message",
                "text": f"Cancellation aborted. Your appointment {ref} remains active and confirmed!\n\nHow else can I help you today?",
                "show_menu": True,
            }

        # Step 5 & 6: Cancel through connected clinic system, update records, release slot
        result = await self.adapter.cancel_booking(ref, "patient_requested_cancellation")
        await self.audit.log(AuditAction.BOOKING_CANCELLED, {
            "reference": ref, "result": result,
        })

        if not result.get("success"):
            return {
                "type": "bot_message",
                "text": f"Cancellation failed: {result.get('message', 'Unable to cancel appointment with clinic system.')} Please contact clinic reception.",
                "show_menu": True,
            }

        refund_amt = result.get("refund_amount", b_data.get("calculated_refund_amount", 0.0))
        pct = result.get("refund_percent", b_data.get("calculated_refund_percent", 0))

        self.state["stage"] = "done"
        return {
            "type": "cancellation_complete",
            "reference": ref,
            "refund_amount": refund_amt,
            "refund_percent": pct,
            "text": (
                f"✓ Appointment {ref} has been successfully cancelled in our clinic system.\n\n"
                f"• Refund Status: Eligible refund of Rs.{refund_amt:.2f} ({pct}%) has been processed to your original payment method.\n"
                f"• Slot Released: The appointment slot has been released back to clinic availability."
            ),
        }

    async def cancel(self, reference: str) -> dict:
        return await self.handle_cancel_reference(reference)

    async def reschedule(self, reference: str, text: str) -> dict:
        target = self._parse_date(text) or (datetime.now() + timedelta(days=1))
        async with async_session() as session:
            from models.database import Booking
            res = await session.execute(
                select(Booking).where(Booking.reference_code == reference)
            )
            booking = res.scalar_one_or_none()
        if not booking:
            return {"type": "bot_message", "text": "Booking not found."}
        slots = await self.adapter.get_available_slots(booking.doctor_id, target, 30)
        if not slots:
            return {"type": "bot_message", "text": "No slots available on that date."}
        new_ref = await self.adapter.reschedule_booking(
            reference, slots[0].start, slots[0].end
        )
        if not new_ref:
            return {"type": "bot_message", "text": "Could not reschedule. Try another date."}
        await self.audit.log(AuditAction.BOOKING_RESCHEDULED, {
            "old_reference": reference, "new_reference": new_ref,
        })
        return {"type": "bot_message",
                "text": (f"Rescheduled! New ref: {new_ref} on "
                         f"{slots[0].start.strftime('%A, %B %d at %I:%M %p')}.")}

    # ── symptom routing (secondary helper) ───────────────────────────
    async def handle_symptom(self, region: str, description: str = "") -> dict:
        router = SymptomRouter(self.clinic_id)
        result = await router.route(description, region, REGION_MAP.get(region))
        await self.audit.log(AuditAction.SYMPTOM_ROUTED, {
            "region": region, "confidence": result.confidence,
        })
        if self.state.get("stage") == "awaiting_problem":
            return await self.handle_problem(description or region.replace("-", " "))
        return await self.prompt_services(
            "Let's get you booked! First, please select a hospital service:"
        )

    # ── main text entry ──────────────────────────────────────────────
    async def process_message(self, user_text: str) -> dict:
        self.state["message_count"] += 1
        text = (user_text or "").strip()
        self.history.append(("user", text))

        if self._check_emergency(text):
            await self.audit.log(AuditAction.EMERGENCY_DETECTED, {"text": text})
            return {"type": "emergency_detected", "message": self.t("emergency")}

        if self._check_medical_advice(text):
            return {"type": "bot_message", "text": self.t("no_medical_advice")}

        low = text.lower()

        # Global cancel / reschedule commands with booking reference
        if any(w in low for w in ["cancel", "radd", "cancel kar"]):
            m = re.search(r"BK[A-Z0-9]{6,}", text.upper())
            if m:
                return await self.cancel(m.group(0))
            if self.state["stage"] in ("idle", "done"):
                return {"type": "bot_message",
                        "text": "Please share your booking reference (e.g. BK1A2B3C4D)."}

        if any(w in low for w in ["reschedule", "change appointment", "postpone"]):
            m = re.search(r"BK[A-Z0-9]{6,}", text.upper())
            if m:
                return await self.reschedule(m.group(0), text)
            if self.state["stage"] in ("idle", "done"):
                return {"type": "bot_message",
                        "text": "Please share your booking reference and preferred new date."}

        # Global receipt query
        if any(w in low for w in ["receipt", "invoice", "bill", "slip"]):
            ref = self.state.get("booking_reference")
            m = re.search(r"BK[A-Z0-9]{6,}", text.upper())
            if m:
                ref = m.group(0)
            if ref:
                phone = self.state.get("phone", "")
                from urllib.parse import quote
                from services.receipt_service import ReceiptService
                try:
                    rcpt, _ = await ReceiptService.get_or_create_receipt(
                        booking_reference=ref,
                        requesting_phone=phone,
                        require_phone_auth=bool(phone),
                    )
                    dl_url = f"/api/v1/receipts/{ref}/download?phone={quote(phone or rcpt.patient_phone)}"
                    return {
                        "type": "bot_message",
                        "text": f"Here is your official receipt (#{rcpt.receipt_number}) for booking {ref}:<br/><br/><a href='{dl_url}' target='_blank' download style='display:inline-block;padding:8px 14px;background:#2563eb;color:#fff;border-radius:8px;font-weight:bold;text-decoration:none'>📄 Download PDF Receipt</a>",
                    }
                except Exception as exc:
                    return {
                        "type": "bot_message",
                        "text": f"Could not retrieve receipt for {ref}: {str(exc)}",
                    }
            return {
                "type": "bot_message",
                "text": "Please share your booking reference (e.g. BK1A2B3C4D) to download your receipt.",
            }

        # Global menu reset
        if text.strip().lower() in ("menu", "start", "restart", "home"):
            return self.show_initial_menu()

        stage = self.state["stage"]

        if stage == "initial_menu":
            if any(w in low for w in ["cancel", "radd", "2"]):
                m = re.search(r"BK[A-Z0-9]{6,}", text.upper())
                res = await self.start_cancel_flow()
                if m:
                    return await self.handle_cancel_reference(m.group(0))
                return res
            if any(w in low for w in ["book", "appointment", "schedule", "new", "1"]):
                return await self.start_booking_flow()
            return self.show_initial_menu("Please select an option to get started:")

        if stage == "awaiting_cancel_reference":
            if any(w in low for w in ["menu", "back", "restart", "cancel"]):
                return self.show_initial_menu()
            return await self.handle_cancel_reference(text)

        if stage == "awaiting_cancel_auth":
            if any(w in low for w in ["menu", "back", "restart"]):
                return self.show_initial_menu()
            return await self.handle_cancel_auth(text)

        if stage == "awaiting_cancel_confirmation":
            if any(w in low for w in ["yes", "confirm", "cancel it", "cancel booking", "proceed", "sure"]):
                return await self.handle_cancel_confirm(True)
            elif any(w in low for w in ["no", "keep", "abort", "back", "dont", "don't", "keep appointment"]):
                return await self.handle_cancel_confirm(False)
            return {
                "type": "bot_message",
                "text": "Please confirm: Do you want to cancel this appointment? Type 'yes' to cancel or 'no' to keep it.",
            }

        if stage == "selecting_service":
            return await self.handle_select_service(text)

        if stage == "selecting_date":
            return await self.handle_select_date(text)

        if stage == "selecting_doctor":
            return await self.handle_select_doctor(text)

        if stage == "showing_slots":
            return await self.handle_select_slot(text)

        if stage == "awaiting_problem":
            return await self.handle_problem(text)

        if stage == "awaiting_patient_details":
            return await self._handle_patient_details_text(text)

        if stage == "awaiting_otp":
            return {
                "type": "bot_message",
                "text": "Please enter the 6-digit OTP sent to your mobile number.",
            }

        # FAQ when idle
        if any(w in low for w in ["where", "address", "timing", "open", "parking",
                                  "insurance", "fee", "cost", "price", "how much"]):
            if not any(w in low for w in ["book", "appointment", "slot"]):
                return await self.answer_faq(text)

        # Start Step 1 for greetings or booking requests
        return await self.prompt_services()
