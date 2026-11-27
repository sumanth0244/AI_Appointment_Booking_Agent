# 🦷 Foxwel — Plug-and-Play AI Appointment Booking Agent

A complete, **actually-working** appointment booking platform you can embed on any
clinic website. It ships with an embeddable chat widget, a FastAPI backend, a
booking agent, atomic slot locking, OTP verification, payments, notifications,
an admin dashboard, and a proactive follow-up engine — all wired together and
runnable with **zero external services**.

> **Zero-config by default:** SQLite + in-memory locks + mock OTP/payments.
> Real PostgreSQL, Redis, OpenAI, Razorpay, Twilio and Google Calendar activate
> automatically the moment you provide their credentials.

---

## ✨ What's inside

| Layer | Technology |
|---|---|
| **Backend** | FastAPI, async SQLAlchemy 2.0, Pydantic v2 |
| **Database** | SQLite (default) or PostgreSQL (`asyncpg`) |
| **Concurrency** | Redis `SETNX` atomic locks, with in-memory asyncio fallback |
| **Agent** | Deterministic state-machine booking agent + optional OpenAI LLM |
| **Widget** | Vanilla JS IIFE, WebSocket chat, Web Speech API, SVG symptom chart |
| **Admin** | Single-file HTML+JS dashboard |
| **Integrations** | `BookingInterface` abstraction → Mock FHIR + Google Calendar |
| **Payments** | Razorpay (real) + mock mode |
| **OTP/SMS** | Twilio (real) + test mode (`123456`) |
| **Notifications** | SMS / WhatsApp + `.ics` calendar invites |
| **Voice** | OpenAI Whisper (STT) + TTS, with browser Web Speech fallback |
| **Scheduling** | APScheduler daily follow-up cron (09:00 IST) |
| **Deploy** | Docker + docker-compose (app + PostgreSQL + Redis) |

### The four "WOW" features
1. **Voice-first multilingual agent** — speak to book; Whisper STT + TTS, with
   graceful browser `SpeechRecognition`/`speechSynthesis` fallback. Supports
   **English, हिंदी, ಕನ್ನಡ**.
2. **Interactive SVG symptom selector** — tap a tooth/region on an SVG chart,
   and a symptom→service router maps it to the right treatment and specialist.
3. **Smart Queue Intelligence** — historical delay analysis, slot
   recommendation scoring, and green/yellow/red wait-time badges.
4. **Proactive AI Follow-Up Engine** — cron-driven reminders with one-tap
   rebooking deep links (`/quick/{clinic_id}?d=...`).

---

## 🚀 Quick start (local, no Docker)

```bash
cd foxwel-booking
python -m venv .venv && source .venv/bin/activate   # optional
pip install -r requirements.txt

cd backend
uvicorn main:app --reload --port 8000
```

Then open:

| URL | What |
|---|---|
| `http://localhost:8000/` | Demo landing page with the live widget |
| `http://localhost:8000/admin` | Admin dashboard |
| `http://localhost:8000/docs` | Interactive OpenAPI docs |
| `http://localhost:8000/health` | Health check |

The database is created and seeded automatically on first boot (demo clinic
**Foxwel Dental Studio**, 24 services, 7 doctors, FAQs, a holiday).

### Try a booking
1. Open the widget, type **"I want a dental cleaning tomorrow"**.
2. Pick a slot → accept consent → enter any phone → OTP **`123456`** →
   enter your name → pay (mock) → get a confirmation with an `.ics` download.

---

## 🐳 Run with Docker (PostgreSQL + Redis)

```bash
cd foxwel-booking
docker compose up --build
```

This starts the app on `:8000`, PostgreSQL on `:5432`, and Redis on `:6379`,
with `DATABASE_URL` and `REDIS_URL` pre-wired for production-grade atomic
locking.

---

## 🔌 Embed the widget on any site

```html
<script src="https://your-host/widget.js"
        data-clinic="clinic_demo"
        data-api="https://your-host"
        data-position="bottom-right"
        data-title="Book an appointment"></script>
```

Programmatic control:

```js
FoxwelBooking.open();
FoxwelBooking.close();
FoxwelBooking.send("I need a root canal");
```

React:

```jsx
useEffect(() => {
  const s = document.createElement("script");
  s.src = "/widget.js";
  s.dataset.clinic = "clinic_demo";
  document.body.appendChild(s);
}, []);
```

---

## 🧠 Architecture

```
widget/widget.js ──WebSocket──▶ routers/chat_ws.py
                                     │
                                     ▼
                          services/agent.py (state machine / LLM)
                            │        │          │
             ┌──────────────┘        │          └───────────────┐
             ▼                       ▼                          ▼
  integrations/factory.py     services/otp_service.py   services/payment_service.py
             │                       │                          │
             ▼                       ▼                          ▼
  BookingInterface ──▶ MockFHIRAdapter / GoogleCalendarAdapter
             │
             ▼
  integrations/lock.py  (Redis SETNX ⇄ in-memory asyncio)
             │
             ▼
  models/database.py  (SQLite / PostgreSQL, async SQLAlchemy)
```

The agent **never** writes to the database directly — it only calls the
`BookingInterface` methods (`get_available_slots`, `hold_slot`, `release_slot`,
`confirm_booking`, `find_patient`, `create_patient`, `cancel_booking`,
`reschedule_booking`). Swapping in a real clinic system means writing one
adapter.

### Booking state machine
`idle → showing_slots → awaiting_consent → awaiting_phone → awaiting_otp →
awaiting_name → awaiting_payment → done`

---

## 🔒 Correctness & safety

- **Atomic slot locking** — Redis `SETNX` (or an `asyncio.Lock` in memory)
  guarantees that when N users race for the same slot, **exactly one** wins.
  Proven by `tests/test_concurrency.py`.
- **OTP rate limiting** — max retries + expiry.
- **DPDP consent** — explicit consent capture before storing personal data.
- **Emergency guardrail** — keywords (incl. Hindi/Kannada) immediately surface
  a "call 112 / call the clinic" message and log an audit event.
- **No medical advice** — the agent refuses diagnosis/prescription requests.
- **Immutable audit log** — append-only `AuditLog` for every sensitive action.

---

## 🧪 Tests

```bash
cd foxwel-booking
pip install -r requirements.txt
pytest -q
```

Covers: slot availability, hold→confirm, double-booking prevention,
release, cancellation, emergency detection, medical-advice refusal, symptom
routing, and 10-way concurrent hold races.

---

## 📡 Key API endpoints

**Chat**
- `WS  /ws/chat/{clinic_id}` — real-time booking
- `POST /api/v1/chat/message` — REST fallback

**Clinic config**
- `GET /api/v1/clinics`
- `GET /api/v1/clinic/{clinic_id}/config`

**Voice**
- `GET  /api/v1/voice/status`
- `POST /api/v1/voice/transcribe`
- `POST /api/v1/voice/synthesize`

**Admin** (`/api/v1/admin/{clinic_id}/…`)
- `GET /stats`, `GET /bookings`, `GET /audit-logs`
- CRUD: `/doctors`, `/services`, `/holidays`, `/faqs`
- `GET/PUT /settings`
- `GET /queue/{reference}`
- `POST /followups/scan`, `POST /followups/send`

**Quick rebook** — `GET /quick/{clinic_id}?d=<base64>`

---

## ⚙️ Configuration

Copy `.env.example` → `.env` and set what you need. Highlights:

| Variable | Default | Effect |
|---|---|---|
| `DATABASE_URL` | `sqlite+aiosqlite:///./foxwel.db` | DB backend |
| `REDIS_URL` | *(empty)* | Empty ⇒ in-memory locks |
| `USE_LLM` / `OPENAI_API_KEY` | `false` / — | Enable LLM agent |
| `OTP_TEST_MODE` | `true` | OTP always `123456` |
| `PAYMENT_MOCK_MODE` | `true` | Simulated payment |
| `RAZORPAY_KEY_ID/SECRET` | — | Real payments |
| `TWILIO_*` | — | Real SMS OTP |
| `SLOT_HOLD_SECONDS` | `300` | Hold TTL |

---

## 📁 Project layout

```
foxwel-booking/
├── backend/
│   ├── main.py                 # FastAPI app + scheduler + static serving
│   ├── config.py               # Pydantic settings
│   ├── seed.py                 # demo clinic / services / doctors / FAQs
│   ├── models/                 # database.py, schemas.py
│   ├── integrations/           # base, mock_fhir, google_calendar, factory, lock
│   ├── services/               # agent, otp, payment, notification, symptom_router,
│   │                           #   queue_intelligence, followup_engine, voice, audit
│   └── routers/                # chat_ws, admin, clinic_config, voice, quick_book
├── widget/                     # widget.js (embeddable) + index.html (demo)
├── admin/                      # index.html (dashboard)
├── tests/                      # booking, emergency, concurrency
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
├── .env.example
└── README.md
```

---

## 📝 Notes

- The demo clinic id is `clinic_demo`; change it in the admin "Clinic" field to
  manage multiple clinics (each has its own doctors, services, branding).
- In test mode, **OTP is `123456`** and payments are simulated — no real money
  moves and no SMS is sent.
- Voice transcription/synthesis requires `OPENAI_API_KEY`; otherwise the widget
  transparently uses the browser's Web Speech APIs.

Built as a complete, self-contained reference implementation — every layer is
real, runnable code, not a stub.

## Admin-managed multispecialty setup

The demo seed intentionally does not preload a dental-only catalogue or doctor list. Configure the hospital from the admin dashboard using the existing **Doctors** and **Services** management screens. Enter each doctor's specialization (for example General Medicine, Dental, Ophthalmology, ENT, or Pediatrics), consultation fee, slot duration, and working hours; add the corresponding services and fees. The public clinic configuration reads active doctors and services from the database. No external appointment dataset is required.

This version is a configuration-ready starting point: the existing admin CRUD supports doctors and services, while the booking assistant's deeper symptom-triage logic still contains dental-specific behavior and should be generalized before clinical use.
