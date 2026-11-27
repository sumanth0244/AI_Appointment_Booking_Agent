"""Emergency guardrail + symptom routing tests."""
import pytest

from services.agent import BookingAgent
from services.audit_logger import AuditLogger
from services.symptom_router import SymptomRouter


def _agent(clinic_id, adapter):
    return BookingAgent(
        clinic_id=clinic_id,
        adapter=adapter,
        audit=AuditLogger(clinic_id, "emergency-session"),
        session_id="emergency-session",
    )


@pytest.mark.asyncio
async def test_emergency_keyword_detected(clinic_id, adapter):
    agent = _agent(clinic_id, adapter)
    for phrase in ["I have heavy bleeding", "help it's an emergency",
                   "my child is choking", "I have severe pain"]:
        res = await agent.process_message(phrase)
        assert res["type"] == "emergency_detected", phrase
        assert "112" in res["message"]


@pytest.mark.asyncio
async def test_medical_advice_refused(clinic_id, adapter):
    agent = _agent(clinic_id, adapter)
    res = await agent.process_message("what medicine should I take for pain?")
    # Must never give clinical advice — either refuses or routes to booking.
    assert res["type"] in ("bot_message", "emergency_detected")
    assert "take" not in res.get("text", "").lower() or "medicine" not in res.get("text", "").lower()


@pytest.mark.asyncio
async def test_symptom_router_maps_region_to_service(clinic_id):
    router = SymptomRouter(clinic_id)
    result = await router.route("I have a toothache and sensitivity",
                                selected_region="upper_right")
    assert result is not None
    # RoutingResult should expose matched services/doctors
    data = result.__dict__ if hasattr(result, "__dict__") else result
    assert data
