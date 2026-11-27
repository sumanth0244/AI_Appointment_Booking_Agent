"""One-tap booking links used by the proactive follow-up engine.

A reminder SMS contains a link like /quick/clinic_demo?d=<base64>. This page
decodes the intent, resolves the doctor, and boots the widget pre-filled so
the patient can confirm a follow-up in a single tap.
"""
import base64
import json

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from models.database import Doctor, async_session

router = APIRouter()


def _decode(token: str) -> dict:
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        return json.loads(raw.decode())
    except Exception:
        return {}


@router.get("/quick/{clinic_id}", response_class=HTMLResponse)
async def quick_book(clinic_id: str, d: str = ""):
    payload = _decode(d)
    doctor_name = ""
    if payload.get("doctor_id"):
        async with async_session() as session:
            doc = await session.get(Doctor, payload["doctor_id"])
            if doc:
                doctor_name = doc.name
    prefill = {
        "doctor_id": payload.get("doctor_id"),
        "doctor_name": doctor_name,
        "slot_id": payload.get("slot_id"),
        "type": payload.get("type", "followup"),
    }
    prefill_json = json.dumps(prefill)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Book your follow-up · Foxwel</title>
<style>
  :root {{ --brand:#0ea5e9; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
    background:linear-gradient(135deg,#0ea5e9 0%,#0369a1 100%);
    min-height:100vh; display:flex; align-items:center; justify-content:center;
    padding:24px; color:#0f172a; }}
  .card {{ background:#fff; border-radius:24px; max-width:460px; width:100%;
    padding:36px 28px; box-shadow:0 30px 60px rgba(2,32,71,.35); text-align:center; }}
  .logo {{ width:64px; height:64px; border-radius:18px; background:var(--brand);
    color:#fff; font-weight:800; font-size:28px; display:flex; align-items:center;
    justify-content:center; margin:0 auto 18px; }}
  h1 {{ font-size:24px; margin:0 0 8px; }}
  p {{ color:#475569; line-height:1.6; margin:0 0 24px; }}
  .pill {{ display:inline-block; background:#e0f2fe; color:#0369a1; font-weight:600;
    padding:6px 14px; border-radius:999px; font-size:13px; margin-bottom:18px; }}
  .hint {{ font-size:13px; color:#64748b; margin-top:20px; }}
</style>
</head>
<body>
  <div class="card">
    <div class="logo">F</div>
    <div class="pill">One-tap follow-up</div>
    <h1>Welcome back!</h1>
    <p>We've pre-filled your follow-up{(' with ' + doctor_name) if doctor_name else ''}.
       Tap the chat bubble to confirm your appointment in seconds.</p>
    <p class="hint">Your assistant Aria is opening now…</p>
  </div>
  <script src="/widget.js"
    data-clinic="{clinic_id}"
    data-autostart="true"
    data-prefill='{prefill_json}'></script>
</body>
</html>"""
