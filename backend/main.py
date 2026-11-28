"""Foxwel Booking Agent -- FastAPI application entrypoint.

Run from the backend directory:
    uvicorn main:app --reload --port 8000

Everything works out of the box with SQLite + in-memory locks + mock
OTP/payments. Real integrations activate automatically when their env vars
are provided (see .env.example).
"""
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from config import settings
from models.database import init_db
from routers import admin, chat_ws, clinic_config, quick_book, receipts, voice
from seed import seed_demo_data

BASE_DIR = Path(__file__).resolve().parent.parent
WIDGET_DIR = BASE_DIR / "widget"
ADMIN_DIR = BASE_DIR / "admin"

_scheduler = None


async def _run_followups():
    """Daily proactive follow-up scan for the demo clinic."""
    try:
        from services.followup_engine import FollowUpEngine
        engine = FollowUpEngine(settings.DEMO_CLINIC_ID)
        reminders = await engine.scan_and_generate_reminders()
        await engine.send_reminders(reminders)
        print(f"[FOLLOWUP] scanned & sent {len(reminders)} reminders")
    except Exception as exc:
        print(f"[FOLLOWUP] scan failed: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    created = await seed_demo_data()
    print(f"[STARTUP] database ready (demo seed created={created})")

    try:
        from mock_clinic_service.database import init_mock_clinic_db
        from mock_clinic_service.main import seed_initial_data
        await init_mock_clinic_db()
        await seed_initial_data()
        print("[STARTUP] mock clinic service database ready")
        from services.clinic_sync import sync_all_to_mock_clinic
        await sync_all_to_mock_clinic()
    except Exception as exc:
        print(f"[STARTUP] mock clinic init: {exc}")

    global _scheduler
    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        _scheduler = AsyncIOScheduler(timezone="Asia/Kolkata")
        _scheduler.add_job(_run_followups, "cron", hour=9, minute=0,
                           id="daily_followups", replace_existing=True)
        _scheduler.start()
        print("[STARTUP] follow-up scheduler started (daily 09:00 IST)")
    except Exception as exc:
        print(f"[STARTUP] scheduler disabled: {exc}")

    yield

    if _scheduler:
        try:
            _scheduler.shutdown(wait=False)
        except Exception:
            pass


app = FastAPI(
    title="Foxwel AI Appointment Booking Agent",
    version="1.0.0",
    description="Plug-and-play AI appointment booking agent with voice, "
                "symptom routing, queue intelligence and proactive follow-ups.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat_ws.router)
app.include_router(clinic_config.router)
app.include_router(admin.router)
app.include_router(voice.router)
app.include_router(quick_book.router)
app.include_router(receipts.router)


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "foxwel-booking",
        "version": "1.0.0",
        "llm": settings.USE_LLM,
        "payment_mock": settings.PAYMENT_MOCK_MODE or not settings.RAZORPAY_KEY_ID,
        "otp_provider": (
            "twilio_verify"
            if (settings.TWILIO_VERIFY_SERVICE_SID and settings.TWILIO_VERIFY_SERVICE_SID.startswith("VA"))
            else (
                "zapier"
                if (settings.ZAPIER_OTP_WEBHOOK_URL and "YOUR_" not in settings.ZAPIER_OTP_WEBHOOK_URL)
                else ("twilio_messaging" if (settings.TWILIO_PHONE or settings.TWILIO_PHONE_NUMBER) else "unconfigured")
            )
        ),
        "otp_configured": bool(
            (settings.ZAPIER_OTP_WEBHOOK_URL and "YOUR_" not in settings.ZAPIER_OTP_WEBHOOK_URL)
            or (
                settings.TWILIO_ACCOUNT_SID
                and settings.TWILIO_AUTH_TOKEN
                and (settings.TWILIO_PHONE or settings.TWILIO_PHONE_NUMBER or settings.TWILIO_VERIFY_SERVICE_SID)
            )
        ),
        "database": settings.DATABASE_URL.split("://")[0],
        "redis": bool(settings.REDIS_URL),
    }


@app.get("/api/v1/health")
async def api_health():
    return await health()


# ── static asset / demo pages ───────────────────────────────────────────────
@app.get("/widget.js")
async def widget_js():
    path = WIDGET_DIR / "widget.js"
    if not path.exists():
        return JSONResponse({"error": "widget not found"}, status_code=404)
    return FileResponse(
        path,
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.get("/")
@app.get("/index.html")
async def demo_page():
    path = WIDGET_DIR / "index.html"
    if not path.exists():
        return JSONResponse({"message": "Foxwel Booking API",
                             "docs": "/docs", "health": "/health"})
    return FileResponse(path, media_type="text/html")


@app.get("/admin")
@app.get("/admin/")
@app.get("/admin/index.html")
async def admin_page():
    path = ADMIN_DIR / "index.html"
    if not path.exists():
        return JSONResponse({"error": "admin panel not found"}, status_code=404)
    return FileResponse(path, media_type="text/html")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")),
                reload=False)
