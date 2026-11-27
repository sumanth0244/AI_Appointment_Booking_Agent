"""Optional voice transcription / synthesis via OpenAI. The widget falls
back to the browser Web Speech API when these endpoints are unavailable."""
import os
import tempfile

from config import settings


def _client():
    if not settings.OPENAI_API_KEY:
        return None
    from openai import AsyncOpenAI
    return AsyncOpenAI(api_key=settings.OPENAI_API_KEY)


async def transcribe(audio_bytes: bytes, language: str = "en") -> dict:
    client = _client()
    if client is None:
        return {"text": "", "detected_language": language,
                "error": "OPENAI_API_KEY not configured; use browser speech recognition."}
    with tempfile.NamedTemporaryFile(suffix=".webm", delete=False) as tmp:
        tmp.write(audio_bytes)
        path = tmp.name
    try:
        with open(path, "rb") as f:
            transcript = await client.audio.transcriptions.create(
                model="whisper-1", file=f, response_format="verbose_json",
                language=language if language in ("en", "hi", "kn") else None,
            )
        return {
            "text": transcript.text,
            "detected_language": getattr(transcript, "language", language),
            "duration": getattr(transcript, "duration", None),
        }
    except Exception as exc:
        return {"text": "", "error": str(exc), "detected_language": language}
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


async def synthesize(text: str, language: str = "en") -> bytes:
    client = _client()
    if client is None:
        raise RuntimeError("OPENAI_API_KEY not configured")
    voice = {"en": "nova", "hi": "shimmer", "kn": "shimmer"}.get(language, "nova")
    response = await client.audio.speech.create(
        model="tts-1", voice=voice, input=text,
        speed=0.95 if language != "en" else 1.0,
    )
    return response.content
