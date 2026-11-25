"""Offline speech-to-text and text-to-speech engine for Liquidity AI.

Optimized for Intel i5-14450HX CPU (24 GB RAM, Windows 11) with 0 GPU VRAM usage,
preserving all 6 GB VRAM of the RTX 4050 exclusively for the LLM (Ollama).
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel

logger = logging.getLogger("openjarvis.audio")

router = APIRouter(prefix="/v1/audio", tags=["audio"])

# ---------------------------------------------------------------------------
# Faster-Whisper Speech-to-Text (CPU, int8, 6 threads, small model)
# ---------------------------------------------------------------------------

_whisper_lock = threading.Lock()
_whisper_model = None
_WHISPER_INITIAL_PROMPT = (
    "Liquidity AI, Python, engineering, code, terminal, Chrome, files, Windows PowerShell"
)


def get_whisper_model():
    """Lazy-load the Faster-Whisper small model on CPU using int8 quantization and 6 threads."""
    global _whisper_model
    if _whisper_model is None:
        with _whisper_lock:
            if _whisper_model is None:
                from faster_whisper import WhisperModel

                logger.info(
                    "Loading faster-whisper small on CPU (int8, 6 threads, 0 VRAM)..."
                )
                _whisper_model = WhisperModel(
                    "small",
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=6,
                )
                logger.info("Faster-whisper small ready on CPU.")
    return _whisper_model


def transcribe_audio_file(file_path: str, language: str = "en") -> str:
    """Transcribe an audio file using Faster-Whisper small on CPU with VAD and beam search."""
    model = get_whisper_model()
    segments, _ = model.transcribe(
        file_path,
        language=language if language != "auto" else None,
        beam_size=5,
        vad_filter=True,
        initial_prompt=_WHISPER_INITIAL_PROMPT,
        temperature=0.0,
    )
    return " ".join(s.text.strip() for s in segments if s.text).strip()


# ---------------------------------------------------------------------------
# Offline Text-to-Speech (CPU)
# ---------------------------------------------------------------------------

_tts_lock = threading.Lock()
_kokoro_instance = None
_kokoro_dir = Path.home() / ".openjarvis" / "models" / "kokoro"


def get_kokoro_tts():
    """Load Kokoro ONNX model if downloaded on CPU."""
    global _kokoro_instance
    if _kokoro_instance is not None:
        return _kokoro_instance

    model_path = _kokoro_dir / "kokoro-v1.0.onnx"
    voices_path = _kokoro_dir / "voices-v1.0.bin"

    if model_path.exists() and voices_path.exists():
        with _tts_lock:
            if _kokoro_instance is None:
                try:
                    import kokoro_onnx

                    logger.info("Loading Kokoro ONNX TTS on CPU...")
                    _kokoro_instance = kokoro_onnx.Kokoro(
                        model_path=str(model_path),
                        voices_path=str(voices_path),
                    )
                    logger.info("Kokoro ONNX TTS ready on CPU.")
                    return _kokoro_instance
                except Exception as exc:
                    logger.warning("Could not initialize kokoro_onnx: %s", exc)
    return None


def synthesize_speech_pyttsx3(text: str, speed: float = 1.0) -> bytes:
    """Synthesize clean WAV audio using the native offline Windows SAPI5 engine (0 VRAM)."""
    import pyttsx3

    with _tts_lock:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            tmp_path = f.name

        try:
            engine = pyttsx3.init()
            # Set rate and volume
            rate = engine.getProperty("rate")
            engine.setProperty("rate", int(rate * max(0.5, min(2.0, speed))))
            engine.setProperty("volume", 1.0)

            # Use clean English voice if available (e.g. Zira or David)
            voices = engine.getProperty("voices")
            for v in voices:
                if "zira" in v.name.lower() or "david" in v.name.lower():
                    engine.setProperty("voice", v.id)
                    break

            engine.save_to_file(text, tmp_path)
            engine.runAndWait()

            with open(tmp_path, "rb") as f:
                wav_bytes = f.read()
            return wav_bytes
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass


def synthesize_speech_offline(
    text: str, voice: str = "af_heart", speed: float = 1.0
) -> bytes:
    """Generate WAV audio on CPU using Kokoro-ONNX or the native offline Windows engine."""
    clean_text = text.strip()
    if not clean_text:
        return b""

    # Try Kokoro ONNX first if models are installed
    kokoro = get_kokoro_tts()
    if kokoro is not None:
        try:
            import soundfile as sf

            samples, sample_rate = kokoro.create(
                clean_text,
                voice=voice if voice in kokoro.get_voices() else "af_heart",
                speed=speed,
            )
            buf = io.BytesIO()
            sf.write(buf, samples, sample_rate, format="WAV")
            return buf.getvalue()
        except Exception as exc:
            logger.warning(
                "Kokoro synthesis failed (%s), falling back to native engine", exc
            )

    # Fast, dependable native offline CPU fallback
    return synthesize_speech_pyttsx3(clean_text, speed=speed)


# ---------------------------------------------------------------------------
# API Request / Response Models
# ---------------------------------------------------------------------------


class SpeechRequest(BaseModel):
    model: str = "tts-1"
    input: Optional[str] = None
    text: Optional[str] = None
    voice: Optional[str] = "af_heart"
    voice_id: Optional[str] = None
    response_format: str = "wav"
    speed: float = 1.0

    @property
    def prompt_text(self) -> str:
        return (self.input or self.text or "").strip()


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post("/transcriptions")
async def audio_transcriptions(
    file: UploadFile = File(...),
    model: Optional[str] = Form("small"),
    language: Optional[str] = Form("en"),
    response_format: Optional[str] = Form("json"),
):
    """OpenAI-compatible speech-to-text endpoint running Faster-Whisper on CPU."""
    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp_path = tmp.name
        content = await file.read()
        tmp.write(content)

    try:
        text = await asyncio.to_thread(
            transcribe_audio_file, tmp_path, language=language or "en"
        )
    except Exception as exc:
        logger.exception("Offline Whisper transcription error: %s", exc)
        raise HTTPException(
            status_code=500, detail=f"Transcription failed: {exc}"
        ) from exc
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass

    if response_format == "text":
        return Response(content=text, media_type="text/plain")

    return {
        "text": text,
        "language": language or "en",
        "confidence": 1.0,
        "duration_seconds": 0.0,
    }


@router.post("/speech")
async def audio_speech(req: SpeechRequest):
    """OpenAI-compatible text-to-speech endpoint running on CPU."""
    text = req.prompt_text
    if not text:
        raise HTTPException(status_code=400, detail="Missing 'input' field")

    voice = req.voice_id or req.voice or "af_heart"
    try:
        audio_data = await asyncio.to_thread(
            synthesize_speech_offline, text, voice=voice, speed=req.speed
        )
    except Exception as exc:
        logger.exception("Offline speech synthesis error: %s", exc)
        raise HTTPException(status_code=500, detail=f"Speech synthesis failed: {exc}")

    return Response(
        content=audio_data,
        media_type="audio/wav",
        headers={
            "Content-Type": "audio/wav",
            "X-Audio-Backend": "offline-cpu",
        },
    )


@router.get("/health")
async def audio_health():
    """Report offline STT and TTS health and configuration."""
    kokoro_available = (
        _kokoro_dir / "kokoro-v1.0.onnx"
    ).exists() and get_kokoro_tts() is not None
    return {
        "status": "ok",
        "stt": {
            "backend": "faster-whisper",
            "model": "small",
            "device": "cpu",
            "compute_type": "int8",
            "cpu_threads": 6,
            "vad_filter": True,
            "beam_size": 5,
            "vram_usage": "0 MB",
        },
        "tts": {
            "backend": "kokoro-onnx" if kokoro_available else "native-offline",
            "device": "cpu",
            "vram_usage": "0 MB",
        },
    }
