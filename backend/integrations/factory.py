from integrations.base import BookingInterface
from integrations.google_calendar import GoogleCalendarAdapter
from integrations.mock_fhir import MockFHIRAdapter


def get_adapter(integration_type: str, clinic_config: dict) -> BookingInterface:
    adapters = {
        "google_calendar": GoogleCalendarAdapter,
        "mock_fhir": MockFHIRAdapter,
        "mock_clinic": MockFHIRAdapter,
        "mock_clinic_rest": MockFHIRAdapter,
    }
    cls = adapters.get(integration_type or "mock_fhir", MockFHIRAdapter)
    return cls(clinic_config)
