"""Offline speech-to-text and text-to-speech engine for Liquidity AI.

Optimized for Intel i5-14450HX CPU (24 GB RAM, Windows 11) with 0 GPU VRAM usage,
preserving all 6 GB VRAM of the RTX 4050 exclusively for the LLM (Ollama).
"""

from __future__ import annotations

import asyncio
import difflib
import io
import logging
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Optional

import httpx
from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile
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
_WHISPER_HOTWORDS = (
    "ChatGPT, Gemini, Claude, Liquidity AI, Ollama, Python, PowerShell, "
    "Rust, JavaScript, SolidWorks, Arduino, ESP32"
)

_PHONETIC_PHRASE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(?:chagipati|chagibiti|chagipt|chagpt|chat\s*gbt|chat\s*gpt|chat-gpt|chad\s*gpt|chat\s*jept)\b",
            re.IGNORECASE,
        ),
        "ChatGPT",
    ),
    (
        re.compile(
            r"\b(?:gemni|gemeni|geminy|jemini|jemni|jimini|gemini)\b",
            re.IGNORECASE,
        ),
        "Gemini",
    ),
    (
        re.compile(
            r"\b(?:claud|cloude|klod|claude)\b",
            re.IGNORECASE,
        ),
        "Claude",
    ),
    (
        re.compile(
            r"\b(?:likwidity|likuidity|liqudity|liquidty|liquidity)(?:\s+a\.?\s*i\.?)?\b",
            re.IGNORECASE,
        ),
        "Liquidity AI",
    ),
    (
        re.compile(
            r"\b(?:olama|ohlama|o\s+llama|ollama)\b",
            re.IGNORECASE,
        ),
        "Ollama",
    ),
    (
        re.compile(r"\b(?:pyton|pithon|pie\s+thon|python)\b", re.IGNORECASE),
        "Python",
    ),
    (
        re.compile(r"\b(?:power\s+shell|powershel|power-shell|powershell)\b", re.IGNORECASE),
        "PowerShell",
    ),
    (
        re.compile(r"\b(?:java\s+script|javascript)\b", re.IGNORECASE),
        "JavaScript",
    ),
    (
        re.compile(r"\b(?:solid\s+works|solidwork|solidworks)\b", re.IGNORECASE),
        "SolidWorks",
    ),
    (
        re.compile(r"\b(?:ardweeno|ardwino|ardino|arduino)\b", re.IGNORECASE),
        "Arduino",
    ),
    (
        re.compile(r"\b(?:e\s*s\s*p\s*-?\s*32|esp\s+thirty\s*-?\s*two|esp32)\b", re.IGNORECASE),
        "ESP32",
    ),
)

_FUZZY_CANONICAL_TERMS: tuple[str, ...] = (
    "ChatGPT",
    "Gemini",
    "Claude",
    "Liquidity",
    "Ollama",
    "Python",
    "PowerShell",
    "JavaScript",
    "SolidWorks",
    "Arduino",
    "ESP32",
)

_AUTOCORRECT_SYSTEM_PROMPT = (
    "Fix any speech-to-text phonetic or spelling errors in this transcript "
    "while preserving exact meaning. Return ONLY the corrected text."
)


def _apply_phonetic_and_fuzzy_fixes(text: str) -> str:
    """Layer 1: Deterministic phonetic rules + fuzzy canonical term matching."""
    if not text:
        return ""

    fixed = text
    for pattern, replacement in _PHONETIC_PHRASE_RULES:
        fixed = pattern.sub(replacement, fixed)

    # Fuzzy single-token pass for distinctive multi-syllable technical names
    def _replace_fuzzy(match: re.Match[str]) -> str:
        word = match.group(0)
        if len(word) < 5:
            return word
        lower = word.lower()
        # Skip if already exact canonical
        for term in _FUZZY_CANONICAL_TERMS:
            if lower == term.lower():
                return term
        best_term = None
        best_ratio = 0.0
        for term in _FUZZY_CANONICAL_TERMS:
            ratio = difflib.SequenceMatcher(None, lower, term.lower()).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_term = term
        if best_term is not None and best_ratio >= 0.78:
            return "Liquidity AI" if best_term == "Liquidity" else best_term
        return word

    fixed = re.sub(r"\b[A-Za-z][A-Za-z0-9]{4,}\b", _replace_fuzzy, fixed)
    # Collapse duplicate "Liquidity AI AI" if "Liquidity" matched before "AI"
    fixed = re.sub(r"\bLiquidity AI(?:\s+AI)+\b", "Liquidity AI", fixed, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", fixed).strip()


def _resolve_ollama_autocorrect_target() -> tuple[str, str]:
    """Return (ollama_host, model_name) keeping the active VRAM model hot."""
    host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
    model = os.environ.get("OPENJARVIS_AUTOCORRECT_MODEL", "")
    if not model:
        try:
            from openjarvis.core.config import load_config

            cfg = load_config()
            cfg_host = getattr(cfg.engine.ollama, "host", "")
            if cfg_host:
                host = cfg_host.rstrip("/")
            model = getattr(cfg.intelligence, "default_model", "") or ""
        except Exception:
            pass
    return host, (model or "qwen3.5:2b")


def _ollama_context_cleanup(text: str) -> str:
    """Layer 2: Fast local Ollama context-aware transcript cleanup."""
    if not text or len(text) < 3:
        return text

    host, model = _resolve_ollama_autocorrect_target()
    payload = {
        "model": model,
        "stream": False,
        "think": False,
        "options": {
            "temperature": 0.0,
            "num_predict": 80,
        },
        "messages": [
            {"role": "system", "content": _AUTOCORRECT_SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
    }

    try:
        resp = httpx.post(f"{host}/api/chat", json=payload, timeout=4.0)
        if resp.status_code != 200:
            return text
        data = resp.json()
        raw_out = ((data.get("message") or {}).get("content") or "").strip()
        # Strip any residual think tags or surrounding quotes
        cleaned = re.sub(r"<think>[\s\S]*?</think>\s*", "", raw_out, flags=re.IGNORECASE).strip()
        if (
            len(cleaned) >= 2
            and cleaned[0] == cleaned[-1]
            and cleaned[0] in ('"', "'")
        ):
            cleaned = cleaned[1:-1].strip()
        # Sanity guard: reject empty outputs or responses that invent extra clauses
        if not cleaned or len(cleaned) > len(text) + max(25, len(text) // 2):
            return text
        return cleaned
    except Exception as exc:
        logger.debug("Ollama transcript cleanup skipped: %s", exc)
        return text


def _normalize_transcript(text: str, *, use_llm: bool = True) -> str:
    """Two-layer speech transcript autocorrect (phonetic/fuzzy + fast Ollama cleanup)."""
    cleaned = text.strip()
    if not cleaned:
        return ""

    layer1 = _apply_phonetic_and_fuzzy_fixes(cleaned)
    if not use_llm:
        return layer1

    layer2 = _ollama_context_cleanup(layer1)
    # Re-apply deterministic domain rules in case the LLM slightly altered casing
    return _apply_phonetic_and_fuzzy_fixes(layer2)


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
    """Transcribe an audio file using Faster-Whisper small on CPU and normalize output."""
    model = get_whisper_model()
    kwargs = {
        "language": language if language != "auto" else None,
        "beam_size": 5,
        "vad_filter": True,
        "initial_prompt": _WHISPER_INITIAL_PROMPT,
        "hotwords": _WHISPER_HOTWORDS,
        "temperature": 0.0,
    }
    try:
        segments, _ = model.transcribe(file_path, **kwargs)
    except TypeError:
        kwargs.pop("hotwords", None)
        segments, _ = model.transcribe(file_path, **kwargs)
    raw_text = " ".join(s.text.strip() for s in segments if s.text).strip()
    return _normalize_transcript(raw_text)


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
            rate = engine.getProperty("rate")
            engine.setProperty("rate", int(rate * max(0.5, min(2.0, speed))))
            engine.setProperty("volume", 1.0)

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
            "autocorrect": True,
            "vram_usage": "0 MB",
        },
        "tts": {
            "backend": "kokoro-onnx" if kokoro_available else "native-offline",
            "device": "cpu",
            "vram_usage": "0 MB",
        },
    }
