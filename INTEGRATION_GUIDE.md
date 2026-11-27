# Foxwel Clinic Integration Guide

This guide describes the two clinic integration features implemented in Foxwel:
1. **Standalone Mock Clinic REST API** (Port 8002)
2. **Google Calendar Live Availability Checking**

---

## 1. Standalone Mock Clinic REST API

### Overview
The Mock Clinic Service is a standalone, independent FastAPI application running on port `8002`. It has its own SQLite database (`mock_clinic_service/mock_clinic.db`) completely separated from Foxwel's database (`foxwel.db`).

Foxwel's `MockFHIRAdapter` communicates with this clinic service strictly over HTTP via `httpx.AsyncClient`. Foxwel does not directly read or write to the mock clinic database for availability, schedules, holds, bookings, or cancellations.

### Starting the Mock Clinic Service
```powershell
# From the foxwel-booking folder:
python -m uvicorn mock_clinic_service.main:app --host 127.0.0.1 --port 8002 --reload
```

### Endpoints Reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health` | Service health status |
| `GET` | `/api/v1/clinic/services` | Retrieve list of offered clinical services |
| `GET` | `/api/v1/clinic/doctors` | Retrieve active doctors and their specialties |
| `GET` | `/api/v1/clinic/schedules/{doctor_id}` | Retrieve weekly working hours & holidays |
| `GET` | `/api/v1/clinic/slots?doctor_id=...&date=YYYY-MM-DD` | Calculate real available slots (excluding booked slots & active holds) |
| `POST` | `/api/v1/clinic/holds` | Temporarily hold a slot (prevents double-booking, returns 409 on collision) |
| `DELETE`| `/api/v1/clinic/holds/{hold_id}` | Explicitly release a slot hold |
| `POST` | `/api/v1/clinic/bookings` | Confirm booking using a valid hold (returns booking reference code) |
| `GET` | `/api/v1/clinic/bookings/{reference}` | Retrieve booking details by reference code |
| `POST` | `/api/v1/clinic/bookings/{reference}/cancel` | Cancel booking with policy-calculated refund amount |
| `POST` | `/api/v1/clinic/bookings/{reference}/reschedule`| Reschedule appointment to a new slot |
| `GET` | `/api/v1/clinic/patients?phone=...` | Patient lookup by phone number |
| `POST` | `/api/v1/clinic/patients` | Register a new patient in clinic system |

### Conflict and Double-Booking Protection
- When a slot is held, `POST /api/v1/clinic/holds` acquires an atomic concurrency lock. If another patient requests the same slot while it is held or booked, the service returns `409 Conflict`.
- When confirming with `POST /api/v1/clinic/bookings`, the hold ID must be active and not expired.

---

## 2. Google Calendar Live Availability

### Overview
The `GoogleCalendarAdapter` (`backend/integrations/google_calendar.py`) queries the **Google Calendar Freebusy API** to detect busy intervals on the clinic's configured calendar.

- Available slots are filtered against these busy intervals.
- Slots overlapping any existing Google Calendar event are removed from availability.
- **Strict Degradation Rule:** If credentials are missing, invalid, or the API fails, the adapter returns `[]` (empty list). It **NEVER** falls back to mock availability, preventing users from seeing inaccurate slots.
- When an appointment is confirmed, it automatically inserts an event onto the calendar with the patient and booking reference.

### Required Google Cloud & Calendar Setup Steps

1. **Create a Google Cloud Project:**
   - Go to [Google Cloud Console](https://console.cloud.google.com/).
   - Create a new project (e.g., `foxwel-hospital-calendar`).

2. **Enable Google Calendar API:**
   - Navigate to **APIs & Services > Library**.
   - Search for **Google Calendar API** and click **Enable**.

3. **Create a Service Account:**
   - Go to **APIs & Services > Credentials**.
   - Click **Create Credentials > Service Account**.
   - Name it (e.g., `foxwel-calendar-sync`).
   - Grant role **Editor** or **Calendar Admin**.

4. **Generate Service Account Key:**
   - Click on the created service account > **Keys** tab.
   - Click **Add Key > Create New Key > JSON**.
   - Download the JSON key file.

5. **Share Your Google Calendar with the Service Account:**
   - Open [Google Calendar](https://calendar.google.com/).
   - Under "My calendars" or "Other calendars", select the calendar you want to use.
   - Go to **Settings and sharing > Share with specific people or groups**.
   - Click **Add people** and paste your service account email (e.g., `foxwel-calendar-sync@...iam.gserviceaccount.com`).
   - Permission setting: **Make changes to events** (required for creating appointments) or **See all event details** (minimum for availability).

6. **Find Calendar ID:**
   - In the calendar settings, scroll to the **Integrate calendar** section.
   - Copy the **Calendar ID** (e.g., `primary` or `your_name@gmail.com` or `c_xxxxxxxx@group.calendar.google.com`).

7. **Configure in `.env`:**
   ```env
   GOOGLE_CALENDAR_ID=your_calendar_id@group.calendar.google.com
   GOOGLE_SERVICE_ACCOUNT_JSON={"type": "service_account", "project_id": "...", ...}
   ```
   *(Paste the minified content of the downloaded JSON file into `GOOGLE_SERVICE_ACCOUNT_JSON`)*.

---

## 3. Running Both Services

### Terminal 1: Start Mock Clinic Service (Port 8002)
```powershell
Set-Location "c:\Users\suman\Downloads\foxwel-admin-managed-hospital\foxwel-booking"
..\.venv\Scripts\python.exe -m uvicorn mock_clinic_service.main:app --host 127.0.0.1 --port 8002
```

### Terminal 2: Start Foxwel Backend (Port 8001)
```powershell
Set-Location "c:\Users\suman\Downloads\foxwel-admin-managed-hospital\foxwel-booking\backend"
..\..\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8001
```

### Terminal 3: Run Full Test Suite (73 Tests)
```powershell
Set-Location "c:\Users\suman\Downloads\foxwel-admin-managed-hospital\foxwel-booking"
..\.venv\Scripts\python.exe -m pytest tests/ -v
```

---

## 4. Demonstrating the Integrations

### Demonstrating the Mock Clinic REST API:
1. Ensure the mock clinic service is running on port 8002.
2. Query health:
   ```bash
   curl http://127.0.0.1:8002/health
   ```
3. Query services:
   ```bash
   curl http://127.0.0.1:8002/api/v1/clinic/services
   ```
4. Query slots for Dr. Ganesh:
   ```bash
   curl "http://127.0.0.1:8002/api/v1/clinic/slots?doctor_id=doc_ganesh&date=2026-12-01"
   ```

### Demonstrating Google Calendar Integration:
1. Run the targeted Google Calendar tests:
   ```powershell
   python -m pytest tests/test_google_calendar_adapter.py -v
   ```
2. Note that:
   - When no credentials exist, `get_available_slots` returns `[]` (safe, clean degradation).
   - When calendar events exist, `freebusy` intervals are deducted and conflicting slots are excluded.
   - Non-conflicting slots remain bookable.
