"""Symptom -> service router. This is SERVICE ROUTING, not diagnosis."""
from dataclasses import dataclass
from typing import List, Optional

from sqlalchemy import select

from models.database import Doctor, Service, async_session

REGION_MAP = {
    "upper-front": {
        "services": ["checkup", "whitening", "bonding", "veneer"],
        "specialists": ["cosmetic", "general"],
        "followUp": "Is this tooth chipped, discolored, or causing pain?",
    },
    "upper-left-molar": {
        "services": ["root-canal", "filling", "extraction", "crown"],
        "specialists": ["endodontist", "general"],
        "followUp": "Do you feel pain when chewing, or sensitivity to hot/cold?",
    },
    "upper-right-molar": {
        "services": ["root-canal", "filling", "extraction", "crown"],
        "specialists": ["endodontist", "general"],
        "followUp": "Do you feel pain when chewing, or sensitivity to hot/cold?",
    },
    "lower-front": {
        "services": ["checkup", "scaling", "bonding"],
        "specialists": ["periodontist", "general"],
        "followUp": "Are your gums bleeding or is a tooth loose?",
    },
    "lower-left-molar": {
        "services": ["root-canal", "filling", "extraction", "wisdom"],
        "specialists": ["oral-surgeon", "endodontist"],
        "followUp": "Is this a wisdom tooth area? Any swelling?",
    },
    "lower-right-molar": {
        "services": ["root-canal", "filling", "extraction", "wisdom"],
        "specialists": ["oral-surgeon", "endodontist"],
        "followUp": "Is this a wisdom tooth area? Any swelling?",
    },
    "upper-gums": {
        "services": ["scaling", "deep-cleaning", "gum-treatment"],
        "specialists": ["periodontist"],
        "followUp": "Are your gums swollen, bleeding, or receding?",
    },
    "lower-gums": {
        "services": ["scaling", "deep-cleaning", "gum-treatment"],
        "specialists": ["periodontist"],
        "followUp": "Are your gums swollen, bleeding, or receding?",
    },
    "full-mouth": {
        "services": ["checkup", "cleaning", "screening"],
        "specialists": ["general"],
        "followUp": "Is this for a routine checkup or a specific concern?",
    },
    "jaw": {
        "services": ["tmj", "consultation", "x-ray"],
        "specialists": ["oral-surgeon", "general"],
        "followUp": "Do you hear clicking sounds or have difficulty opening your mouth?",
    },
    "child-teeth": {
        "services": ["pediatric", "fluoride", "sealant"],
        "specialists": ["pediatric"],
        "followUp": "Is this for a child? What is their age?",
    },
    "front-head": {"services": ["general"], "specialists": ["general", "neurologist"]},
    "back-head": {"services": ["general"], "specialists": ["general", "neurologist"]},
    "front-eyes": {"services": ["eye care", "eye"], "specialists": ["ophthalmologist", "eye-speciality"]},
    "front-mouth": {"services": ["dental"], "specialists": ["dentist", "oral-surgeon"]},
    "front-throat": {"services": ["general"], "specialists": ["general", "ent"]},
    "back-neck": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "front-chest": {"services": ["general"], "specialists": ["general", "cardiologist"]},
    "front-stomach": {"services": ["general"], "specialists": ["general"]},
    "front-pelvis": {"services": ["general"], "specialists": ["general"]},
    "back-upper": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "back-lower": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "back-glutes": {"services": ["general"], "specialists": ["general"]},
    "front-arm-l": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "front-arm-r": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "front-hand-l": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "front-hand-r": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "back-arm-l": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "back-arm-r": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "back-hand-l": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "back-hand-r": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "front-thigh-l": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "front-thigh-r": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "front-leg-l": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "front-leg-r": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "back-thigh-l": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "back-thigh-r": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "back-leg-l": {"services": ["general"], "specialists": ["general", "orthopedic"]},
    "back-leg-r": {"services": ["general"], "specialists": ["general", "orthopedic"]},
}

SYMPTOM_SERVICE_MAP = {
    "pain": ["checkup", "root-canal", "filling"],
    "sensitivity": ["filling", "checkup"],
    "bleeding": ["scaling", "gum-treatment"],
    "swelling": ["consultation", "extraction", "root-canal"],
    "broken": ["crown", "bonding", "extraction"],
    "cavity": ["filling", "root-canal"],
    "yellow": ["whitening", "scaling"],
    "cleaning": ["scaling", "cleaning"],
    "braces": ["orthodontic"],
    "wisdom": ["wisdom", "extraction"],
    "missing": ["implant", "bridge", "denture"],
    "breath": ["scaling", "checkup"],
    "loose": ["periodontal", "consultation"],
    "clicking": ["tmj", "consultation"],
    "dard": ["checkup", "root-canal", "filling"],
    "safai": ["scaling", "cleaning"],
    "novu": ["checkup", "root-canal"],
    "hallu": ["checkup", "filling"],
}


@dataclass
class RoutingResult:
    suggested_services: List[dict]
    suggested_doctors: List[dict]
    follow_up_question: Optional[str]
    confidence: float
    needs_clarification: bool


class SymptomRouter:
    def __init__(self, clinic_id: str):
        self.clinic_id = clinic_id

    async def route(self, symptom_text: str, selected_region: Optional[str] = None,
                    region_mapping: Optional[dict] = None) -> RoutingResult:
        candidate_services = set()
        candidate_specialists = set()
        mapping = region_mapping or REGION_MAP.get(selected_region or "", {})
        candidate_services.update(mapping.get("services", []))
        candidate_specialists.update(mapping.get("specialists", []))

        text = (symptom_text or "").lower()
        for kw, svcs in SYMPTOM_SERVICE_MAP.items():
            if kw in text:
                candidate_services.update(svcs)

        async with async_session() as session:
            sres = await session.execute(
                select(Service).where(Service.clinic_id == self.clinic_id)
            )
            services = sres.scalars().all()
            dres = await session.execute(
                select(Doctor).where(Doctor.clinic_id == self.clinic_id,
                                     Doctor.active == True)  # noqa: E712
            )
            doctors = dres.scalars().all()

        matched_services = []
        for svc in services:
            slug = svc.name.lower().replace(" ", "-")
            if any(c in slug for c in candidate_services):
                matched_services.append({
                    "id": svc.id, "name": svc.name, "fee": svc.fee,
                    "duration": svc.duration_minutes,
                })

        matched_doctors = []
        for doc in doctors:
            spec = (doc.specialization or "").lower().replace(" ", "-")
            if any(c in spec for c in candidate_specialists) or "general" in spec:
                matched_doctors.append({
                    "id": doc.id, "name": doc.name,
                    "specialization": doc.specialization,
                    "fee": doc.consultation_fee,
                })

        if not matched_services:
            matched_services = [{
                "id": s.id, "name": s.name, "fee": s.fee,
                "duration": s.duration_minutes,
            } for s in services[:2]]
        if not matched_doctors:
            matched_doctors = [{
                "id": d.id, "name": d.name,
                "specialization": d.specialization,
                "fee": d.consultation_fee,
            } for d in doctors[:3]]

        confidence = min(1.0, len(matched_services) * 0.3 + (0.3 if selected_region else 0))
        return RoutingResult(
            suggested_services=matched_services[:3],
            suggested_doctors=matched_doctors[:3],
            follow_up_question=mapping.get("followUp"),
            confidence=confidence,
            needs_clarification=confidence < 0.4,
        )
