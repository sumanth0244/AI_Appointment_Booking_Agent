"""Voice endpoints (Whisper transcription + TTS synthesis).

Both endpoints degrade gracefully: if OPENAI_API_KEY is not configured they
return a clear signal so the widget can fall back to the browser Web Speech
API (SpeechRecognition + SpeechSynthesis).
"""
from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from config import settings
from services import voice_service

router = APIRouter(prefix="/api/v1/voice")


@router.get("/status")
async def voice_status():
    return {
        "stt_available": bool(settings.OPENAI_API_KEY),
        "tts_available": bool(settings.OPENAI_API_KEY),
        "fallback": "browser_web_speech",
        "languages": ["en", "hi", "kn"],
    }


@router.post("/transcribe")
async def transcribe(file: UploadFile = File(...), language: str = Form("en")):
    audio = await file.read()
    if not audio:
        return JSONResponse({"error": "empty audio"}, status_code=400)
    result = await voice_service.transcribe(audio, language)
    return result


class TTSRequest(BaseModel):
    text: str
    language: str = "en"


@router.post("/synthesize")
async def synthesize(payload: TTSRequest):
    if not settings.OPENAI_API_KEY:
        return JSONResponse(
            {"error": "TTS not configured; use browser speech synthesis.",
             "fallback": "browser_web_speech"},
            status_code=503,
        )
    try:
        audio = await voice_service.synthesize(payload.text, payload.language)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    return Response(content=audio, media_type="audio/mpeg")
