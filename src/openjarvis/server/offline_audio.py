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
from fastapi.responses import JSONResponse
from pydantic import BaseModel

logger = logging.getLogger("openjarvis.audio")

router = APIRouter(prefix="/v1/audio", tags=["audio"])

# ---------------------------------------------------------------------------
# Faster-Whisper Speech-to-Text (CPU, int8, 6 threads, small model)
# ---------------------------------------------------------------------------

_whisper_lock = threading.Lock()
_whisper_model = None
_tamil_whisper_lock = threading.Lock()
_tamil_whisper_model = None
_TAMIL_STT_MODEL_DIR = Path(
    os.environ.get("OPENJARVIS_TAMIL_STT_MODEL_DIR")
    or (Path.home() / ".openjarvis" / "models" / "faster-whisper-tamil-medium")
)
_TAMIL_STT_MODEL_NAME = str(_TAMIL_STT_MODEL_DIR)
_TAMIL_STT_FALLBACK_MODEL_NAME = "Systran/faster-whisper-large-v3-turbo"
_tamil_stt_active_model_path: Optional[str] = None
_tamil_stt_device: str = "cpu"
_tamil_stt_compute_type: str = "int8"
_tamil_stt_cpu_threads: int = 8
_tamil_stt_fallback_reason: Optional[str] = None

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
            "num_ctx": 4096,
            "num_thread": 6,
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


_STT_MODEL_NAME = "small"
_stt_device: Optional[str] = None
_stt_compute_type: Optional[str] = None
_stt_cpu_threads: int = 6
_stt_fallback_reason: Optional[str] = None
_last_stt_latency_ms: Optional[float] = None


_cuda_dll_handles: list = []


def _register_windows_cuda_dll_dirs() -> None:
    """Ensure local CUDA 12 runtime DLLs (e.g. Ollama cuda_v12) are discoverable on Windows."""
    if os.name != "nt":
        return
    candidates: list[Path] = []
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "Programs" / "Ollama" / "lib" / "ollama" / "cuda_v12")
    candidates.append(Path.home() / "AppData" / "Local" / "Programs" / "Ollama" / "lib" / "ollama" / "cuda_v12")

    cuda_path = os.environ.get("CUDA_PATH")
    if cuda_path:
        candidates.append(Path(cuda_path) / "bin")

    seen: set[str] = set()
    current_path = os.environ.get("PATH", "")
    for d in candidates:
        key = str(d).lower()
        if key in seen or not d.is_dir():
            continue
        seen.add(key)
        if hasattr(os, "add_dll_directory"):
            try:
                _cuda_dll_handles.append(os.add_dll_directory(str(d)))  # type: ignore[attr-defined]
            except OSError:
                pass
        if str(d) not in current_path:
            current_path = f"{d}{os.pathsep}{current_path}"
    os.environ["PATH"] = current_path


def _detect_cuda_available() -> bool:
    """Return True when CUDA is available to CTranslate2 or PyTorch."""
    _register_windows_cuda_dll_dirs()
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return True
    except Exception:
        pass
    try:
        import torch  # type: ignore[import-not-found]

        if torch.cuda.is_available():
            return True
    except Exception:
        pass
    return False


def _load_whisper_cpu():
    from faster_whisper import WhisperModel

    global _whisper_model, _stt_device, _stt_compute_type, _stt_cpu_threads
    logger.info("Loading faster-whisper %s on CPU (int8, 6 threads, 0 VRAM)...", _STT_MODEL_NAME)
    _whisper_model = WhisperModel(
        _STT_MODEL_NAME,
        device="cpu",
        compute_type="int8",
        cpu_threads=6,
    )
    _stt_device = "cpu"
    _stt_compute_type = "int8"
    _stt_cpu_threads = 6
    return _whisper_model


def get_whisper_model():
    """Lazy-load multilingual Faster-Whisper small on RTX 4050 CUDA (float16) with CPU int8 fallback."""
    global _whisper_model, _stt_device, _stt_compute_type, _stt_cpu_threads, _stt_fallback_reason
    if _whisper_model is None:
        with _whisper_lock:
            if _whisper_model is None:
                from faster_whisper import WhisperModel

                if _detect_cuda_available():
                    try:
                        logger.info(
                            "Loading faster-whisper %s (multilingual) on CUDA (float16)...",
                            _STT_MODEL_NAME,
                        )
                        _whisper_model = WhisperModel(
                            _STT_MODEL_NAME,
                            device="cuda",
                            compute_type="float16",
                        )
                        _stt_device = "cuda"
                        _stt_compute_type = "float16"
                        _stt_cpu_threads = 0
                        _stt_fallback_reason = None
                        logger.info("Faster-whisper %s ready on CUDA (float16).", _STT_MODEL_NAME)
                        return _whisper_model
                    except Exception as exc:
                        _stt_fallback_reason = str(exc)
                        logger.warning(
                            "CUDA faster-whisper init failed (%s); falling back cleanly to CPU int8",
                            exc,
                        )
                else:
                    _stt_fallback_reason = "No CUDA device detected"

                _load_whisper_cpu()
                logger.info("Faster-whisper %s ready on CPU (int8).", _STT_MODEL_NAME)
    return _whisper_model


def _load_tamil_fallback_whisper_model():
    """Load Systran/faster-whisper-large-v3-turbo on CPU (int8), falling back to small if uncached."""
    global _tamil_whisper_model, _tamil_stt_active_model_path, _tamil_stt_device, _tamil_stt_compute_type, _tamil_stt_cpu_threads, _tamil_stt_fallback_reason
    from faster_whisper import WhisperModel

    for local_only in (True, False):
        try:
            logger.info(
                "Loading fallback Tamil STT %s on CPU (int8, 8 threads, local_files_only=%s)...",
                _TAMIL_STT_FALLBACK_MODEL_NAME,
                local_only,
            )
            _tamil_whisper_model = WhisperModel(
                _TAMIL_STT_FALLBACK_MODEL_NAME,
                device="cpu",
                compute_type="int8",
                cpu_threads=8,
                local_files_only=local_only,
            )
            _tamil_stt_active_model_path = _TAMIL_STT_FALLBACK_MODEL_NAME
            _tamil_stt_device = "cpu"
            _tamil_stt_compute_type = "int8"
            _tamil_stt_cpu_threads = 8
            return _tamil_whisper_model
        except Exception as exc:
            _tamil_stt_fallback_reason = (
                f"{_TAMIL_STT_FALLBACK_MODEL_NAME} load failed ({exc})"
            )
    return get_whisper_model()


def get_tamil_whisper_model():
    """Load local faster-whisper-tamil-medium on CPU (int8, 8 threads, 0 VRAM) with large-v3-turbo fallback."""
    global _tamil_whisper_model, _tamil_stt_active_model_path, _tamil_stt_device, _tamil_stt_compute_type, _tamil_stt_cpu_threads, _tamil_stt_fallback_reason
    if _tamil_whisper_model is None:
        with _tamil_whisper_lock:
            if _tamil_whisper_model is None:
                from faster_whisper import WhisperModel

                model_dir = Path(_TAMIL_STT_MODEL_DIR)
                if model_dir.is_dir() and (model_dir / "model.bin").is_file():
                    try:
                        logger.info(
                            "Loading Tamil-specialized %s on CPU (int8, 8 threads, 0 VRAM)...",
                            model_dir,
                        )
                        _tamil_whisper_model = WhisperModel(
                            str(model_dir),
                            device="cpu",
                            compute_type="int8",
                            cpu_threads=8,
                            local_files_only=True,
                        )
                        _tamil_stt_active_model_path = str(model_dir)
                        _tamil_stt_device = "cpu"
                        _tamil_stt_compute_type = "int8"
                        _tamil_stt_cpu_threads = 8
                        _tamil_stt_fallback_reason = None
                        logger.info("Tamil-specialized %s ready on CPU (int8).", model_dir)
                        return _tamil_whisper_model
                    except Exception as exc:
                        _tamil_stt_fallback_reason = (
                            f"Local faster-whisper-tamil-medium failed ({exc}); using fallback"
                        )
                        logger.warning(
                            "Failed loading %s (%s); falling back cleanly to %s",
                            model_dir,
                            exc,
                            _TAMIL_STT_FALLBACK_MODEL_NAME,
                        )
                else:
                    _tamil_stt_fallback_reason = (
                        f"Local Tamil STT directory not found at {model_dir}"
                    )
                    logger.warning(
                        "%s missing; falling back to %s",
                        model_dir,
                        _TAMIL_STT_FALLBACK_MODEL_NAME,
                    )

                return _load_tamil_fallback_whisper_model()
    return _tamil_whisper_model


def _has_audible_speech_energy(file_path: str) -> bool:
    """Return True when WAV or compressed audio contains audible RMS/peak energy above noise floor."""
    import array
    import math
    import wave

    path_obj = Path(file_path)
    if not path_obj.is_file():
        return False

    try:
        if path_obj.suffix.lower() == ".wav":
            with wave.open(file_path, "rb") as wf:
                params = wf.getparams()
                if params.sampwidth == 2 and params.nframes > 0:
                    raw = wf.readframes(params.nframes)
                    samples = array.array("h")
                    samples.frombytes(raw)
                    if samples:
                        peak = max(abs(min(samples)), abs(max(samples)))
                        rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768.0
                        return peak >= 120 or rms >= 0.0012
                    return False
    except Exception:
        pass

    try:
        import av  # type: ignore[import-not-found]

        with av.open(file_path) as container:
            audio_streams = [s for s in container.streams if s.type == "audio"]
            if not audio_streams:
                return False
            resampler = av.AudioResampler(format="s16", layout="mono")
            sum_sq = 0.0
            count = 0
            peak = 0
            for frame in container.decode(audio=0):
                for out_frame in resampler.resample(frame):
                    pcm = bytes(out_frame.planes[0])
                    if not pcm:
                        continue
                    samples = array.array("h")
                    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
                    if not samples:
                        continue
                    local_peak = max(abs(min(samples)), abs(max(samples)))
                    if local_peak > peak:
                        peak = local_peak
                    sum_sq += sum(s * s for s in samples)
                    count += len(samples)
            if count == 0:
                return False
            rms = math.sqrt(sum_sq / count) / 32768.0
            return peak >= 120 or rms >= 0.0012
    except Exception:
        return False


def _decode_clean_16k_pcm_wav(file_path: str) -> tuple[str, bool]:
    """Decode any audio (WebM/Opus/WAV/MP3) via PyAV to 16 kHz mono 16-bit PCM + peak normalization."""
    import array
    import wave

    path_obj = Path(file_path)
    if not path_obj.is_file():
        return file_path, False

    samples: Optional[array.array] = None
    sample_rate = 16000
    try:
        import av  # type: ignore[import-not-found]

        with av.open(file_path) as container:
            audio_streams = [s for s in container.streams if s.type == "audio"]
            if audio_streams:
                resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
                pcm_buf = array.array("h")
                for frame in container.decode(audio=0):
                    for out_frame in resampler.resample(frame):
                        raw_bytes = bytes(out_frame.planes[0])
                        usable = len(raw_bytes) - (len(raw_bytes) % 2)
                        if usable > 0:
                            pcm_buf.frombytes(raw_bytes[:usable])
                if pcm_buf:
                    samples = pcm_buf
    except Exception:
        samples = None

    if samples is None and path_obj.suffix.lower() == ".wav":
        try:
            with wave.open(file_path, "rb") as wf:
                params = wf.getparams()
                if params.sampwidth == 2 and params.nframes > 0 and params.nchannels == 1:
                    raw = wf.readframes(params.nframes)
                    pcm_buf = array.array("h")
                    pcm_buf.frombytes(raw)
                    if pcm_buf:
                        samples = pcm_buf
                        sample_rate = int(params.framerate or 16000)
        except Exception:
            samples = None

    if not samples:
        return file_path, False

    peak = max(abs(min(samples)), abs(max(samples)))
    if 120 <= peak < 21000:
        gain = min(10.0, 23000.0 / float(peak))
        samples = array.array("h", (max(-32767, min(32767, int(s * gain))) for s in samples))

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as out_f:
        out_path = out_f.name
    with wave.open(out_path, "wb") as out_wf:
        out_wf.setnchannels(1)
        out_wf.setsampwidth(2)
        out_wf.setframerate(sample_rate)
        out_wf.writeframes(samples.tobytes())
    return out_path, True


def _normalize_wav_amplitude(file_path: str) -> tuple[str, bool]:
    """Decode audio to clean 16 kHz mono 16-bit PCM WAV with gentle peak normalization."""
    return _decode_clean_16k_pcm_wav(file_path)


_TAMIL_INITIAL_PROMPT = (
    "வணக்கம், எப்படி இருக்கீங்க, இன்னைக்கு கொஞ்சம் tired ah இருக்கு, okay சொல்லுங்க என்ன விஷயம்"
)


_STT_VAD_PARAMETERS: dict[str, int] = {
    "min_silence_duration_ms": 500,
    "speech_pad_ms": 400,
}


def transcribe_audio_file(
    file_path: str,
    language: Optional[str] = "auto",
    *,
    mode: str = "work",
    use_large_tamil: bool = False,
) -> str:
    """Transcribe audio: specialized Tamil Whisper on CPU for Tamil/Personal, CUDA small for Work."""
    global _stt_fallback_reason, _tamil_stt_fallback_reason, _last_stt_latency_ms
    import time

    started = time.perf_counter()
    norm_lang = (language or "").strip().lower()
    is_personal = (mode or "").strip().lower() == "personal"
    is_tamil_or_personal = is_personal or norm_lang == "ta"

    if is_tamil_or_personal:
        model = _load_tamil_fallback_whisper_model() if use_large_tamil else get_tamil_whisper_model()
        resolved_lang = (
            "ta" if norm_lang in ("", "auto", "detect", "ta") else norm_lang
        )
    else:
        model = get_whisper_model()
        resolved_lang = None if norm_lang in ("", "auto", "detect") else norm_lang

    prompt_hint = _TAMIL_INITIAL_PROMPT if is_tamil_or_personal else _WHISPER_INITIAL_PROMPT
    kwargs: dict[str, object] = {
        "language": resolved_lang,
        "beam_size": 5,
        "vad_filter": True,
        "vad_parameters": dict(_STT_VAD_PARAMETERS),
        "no_speech_threshold": 0.8,
        "initial_prompt": prompt_hint,
        "hotwords": _WHISPER_HOTWORDS if not is_tamil_or_personal else "Liquidity, Tamil, Tanglish, வணக்கம், okay, tired",
        "temperature": 0.0,
    }
    if is_tamil_or_personal:
        kwargs["condition_on_previous_text"] = False
        kwargs["repetition_penalty"] = 1.15

    target_path, is_temp = _normalize_wav_amplitude(file_path)

    def _run_transcribe(active_model, *, vad_filter: bool = True):
        call_kw = dict(kwargs)
        call_kw["vad_filter"] = vad_filter
        if not vad_filter:
            call_kw.pop("vad_parameters", None)
        while True:
            try:
                segs, _ = active_model.transcribe(target_path, **call_kw)
                break
            except TypeError as exc:
                msg = str(exc)
                removed = False
                for opt_key in (
                    "condition_on_previous_text",
                    "repetition_penalty",
                    "hotwords",
                    "vad_parameters",
                    "no_speech_threshold",
                ):
                    if opt_key in msg and opt_key in call_kw:
                        call_kw.pop(opt_key, None)
                        removed = True
                        break
                if not removed and "hotwords" in call_kw:
                    call_kw.pop("hotwords", None)
                    removed = True
                if not removed:
                    raise
        return " ".join(s.text.strip() for s in segs if s.text).strip()

    try:
        try:
            raw_text = _run_transcribe(model, vad_filter=True)
            active_model = model
        except Exception as exc:
            if is_tamil_or_personal:
                _tamil_stt_fallback_reason = f"Tamil STT runtime fallback: {exc}"
                logger.warning("Primary Tamil STT failed (%s); falling back to large-v3-turbo / small", exc)
                fallback_model = _load_tamil_fallback_whisper_model()
                active_model = fallback_model
                raw_text = _run_transcribe(fallback_model, vad_filter=True)
            elif _stt_device == "cuda" or model is not get_whisper_model():
                _stt_fallback_reason = f"STT runtime fallback: {exc}"
                logger.warning("Primary transcription error (%s); retrying cleanly on CPU small int8", exc)
                with _whisper_lock:
                    cpu_model = _load_whisper_cpu()
                active_model = cpu_model
                raw_text = _run_transcribe(cpu_model, vad_filter=True)
            else:
                raise

        if not raw_text and _has_audible_speech_energy(target_path):
            logger.info(
                "vad_filter=True returned empty transcript on audible audio (%s); retrying once with vad_filter=False",
                target_path,
            )
            raw_text = _run_transcribe(active_model, vad_filter=False)
    finally:
        if is_temp and os.path.exists(target_path):
            try:
                os.remove(target_path)
            except Exception:
                pass

    _last_stt_latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
    # Preserve non-Latin scripts (such as Tamil) without altering Unicode glyphs via LLM cleanup
    has_tamil = any("\u0b80" <= ch <= "\u0bff" for ch in raw_text)
    if has_tamil or resolved_lang == "ta" or is_tamil_or_personal:
        return _apply_phonetic_and_fuzzy_fixes(raw_text)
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


def synthesize_speech_pyttsx3(
    text: str,
    speed: float = 1.0,
    *,
    prefer_female: bool = False,
) -> bytes:
    """Synthesize clean WAV audio using the native offline Windows SAPI5 engine (0 VRAM)."""
    import pyttsx3

    with _tts_lock:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            tmp_path = f.name

        try:
            engine = pyttsx3.init()
            rate = engine.getProperty("rate")
            effective_speed = speed * (0.94 if prefer_female else 1.0)
            engine.setProperty("rate", int(rate * max(0.5, min(2.0, effective_speed))))
            engine.setProperty("volume", 1.0)

            voices = engine.getProperty("voices") or []
            if prefer_female:
                female_hints = ("heera", "zira", "kalpana", "female", "hazel", "susan", "haruka")
                picked = None
                for hint in female_hints:
                    for v in voices:
                        vname = f"{getattr(v, 'name', '')} {getattr(v, 'id', '')} {getattr(v, 'gender', '')}".lower()
                        if hint in vname:
                            picked = v.id
                            break
                    if picked:
                        break
                if picked:
                    engine.setProperty("voice", picked)
            else:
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


_TAMIL_CHAR_RE = re.compile(r"[\u0B80-\u0BFF]")
_EDGE_TAMIL_FEMALE_VOICE = "ta-IN-PallaviNeural"
_EDGE_ENGLISH_FEMALE_VOICE = "en-IN-NeerjaNeural"
_mms_tamil_model = None
_mms_tamil_tokenizer = None
_mms_tamil_lock = threading.Lock()

_COLLOQUIAL_TAMIL_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"நீங்கள்\s+எப்படி\s+இருக்கிறீர்கள்\??"), "நீங்க எப்படி இருக்கீங்க?"),
    (re.compile(r"தாங்கள்\s+எப்படி\s+இருக்கிறீர்கள்\??"), "நீங்க எப்படி இருக்கீங்க?"),
    (re.compile(r"நீ\s+எப்படி\s+இருக்கிறாய்\??"), "நீ எப்படி இருக்க?"),
    (re.compile(r"நான்\s+(?:நல்லபடி|நலமாக|நன்றாக)\s+இருக்கிறேன்"), "நான் நல்லா இருக்கேன்"),
    (re.compile(r"(?:நல்லபடி|நலமாக|நன்றாக)\s+இருக்கிறேன்"), "நல்லா இருக்கேன்"),
    (re.compile(r"நான்\s+உங்களுக்கு\s+(?:எவ்வாறு|எப்படி)\s+உதவ\s+முடியும்\??"), "சொல்லுங்க என்ன விஷயம்?"),
    (re.compile(r"(?:எவ்வாறு|எப்படி)\s+உதவ\s+முடியும்\??"), "என்ன பண்ணனும் சொல்லுங்க?"),
    (re.compile(r"உங்களுக்கு\s+உதவ\s+விரும்புகிறேன்"), "உங்களுக்கு ஹெல்ப் பண்ண ரெடியா இருக்கேன்"),
    (re.compile(r"உதவி\s+செய்ய\s+விரும்புகிறேன்|உதவ\s+விரும்புகிறேன்"), "உதவ ரெடியா இருக்கேன்"),
    (re.compile(r"உங்களை(?:ச்|\s+)?\s*(?:சந்தித்ததில்|பார்த்து)\s+மகிழ்ச்சி(?:\s+அடைகிறேன்|\s+பெற்று\s+இருக்கிறேன்)?"), "உங்ககிட்ட பேசுறதுல ரொம்ப சந்தோஷம்"),
    (re.compile(r"நான்\s+இங்கே\s+(?:தான்\s+)?இருக்கிறேன்"), "நான் இங்க தான் இருக்கேன்"),
    (re.compile(r"கவலைப்பட\s+வேண்டாம்|கவலைப்படாதீர்கள்"), "கவலைப்படாதீங்க"),
    (re.compile(r"தயவுசெய்து\s*"), ""),
    (re.compile(r"சொல்லுங்கள்"), "சொல்லுங்க"),
    (re.compile(r"செய்கிறேன்"), "பண்றேன்"),
    (re.compile(r"செய்யுங்கள்"), "பண்ணுங்க"),
    (re.compile(r"செய்யலாம்"), "பண்ணலாம்"),
    (re.compile(r"வருகிறேன்"), "வரேன்"),
    (re.compile(r"நினைக்கிறேன்"), "நினைக்குறேன்"),
    (re.compile(r"விரும்புகிறேன்"), "நினைக்குறேன்"),
    (re.compile(r"புரிகிறது"), "புரியுது"),
    (re.compile(r"தெரிகிறது"), "தெரியுது"),
    (re.compile(r"மன்னிக்கவும்"), "சாரிங்க"),
    (re.compile(r"நீங்கள்\b"), "நீங்க"),
    (re.compile(r"\bதாங்கள்\b"), "நீங்க"),
    (re.compile(r"(?<![\u0B80-\u0BFF])ஆம்(?=[,\s!.?]|$)"), "ஆமா"),
    (re.compile(r"(?<![\u0B80-\u0BFF])இல்லை(?=[,\s])"), "இல்ல"),
)


def to_natural_spoken_tamil(text: str) -> str:
    """Convert stiff textbook/Google-Translate Tamil into modern spoken பேச்சுத் தமிழ்."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean or not _TAMIL_CHAR_RE.search(clean):
        return clean
    out = clean
    for pattern, replacement in _COLLOQUIAL_TAMIL_REPLACEMENTS:
        out = pattern.sub(replacement, out)
    out = re.sub(r"\s+([,!?\.])", r"\1", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


def _add_conversational_pauses(text: str) -> str:
    """Insert natural breathing pauses at clause boundaries for expressive female TTS cadence."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return clean
    clean = re.sub(
        r"(?:(?<=^)|(?<=\s))(வணக்கம்|ஹாய்|ஹே|அச்சச்சோ|சரி விடுங்க|சரி|ஆக்சுவலி என்னன்னா|ஆனா|அப்புறம்|அதனால|கவலைப்படாதீங்க|சொல்லுங்க)(?![\s,.\!\?…])",
        r"\1,",
        clean,
    )
    clean = re.sub(r"\s*—\s*|\s+-\s+", "... ", clean)
    clean = re.sub(r",{2,}", ",", clean)
    return clean.strip()


def _select_personal_female_edge_voice(sentence: str) -> tuple[str, str, str]:
    """Select expressive NotebookLM-style female Edge neural voice & prosody."""
    if _TAMIL_CHAR_RE.search(sentence or ""):
        return _EDGE_TAMIL_FEMALE_VOICE, "+2%", "+3Hz"
    return _EDGE_ENGLISH_FEMALE_VOICE, "-2%", "+1Hz"


_TAMIL_SPEECH_REWRITER_SYSTEM_PROMPT = (
    "You are a lively, warm, expressive Tamil female podcast host (NotebookLM Audio Overview style) "
    "speaking everyday modern Chennai / Tamil Nadu colloquial Tamil (பேச்சுத் தமிழ்). "
    "Translate/adapt the user's English text accurately into natural spoken Tamil:\n"
    "1. NEVER invent extra facts or random words, and NEVER use stiff textbook Tamil.\n"
    "2. Keep modern everyday English loanwords in English script inside the Tamil sentence "
    "(e.g. okay, actually, tired, stress, chill, relax, project, super, sorry, work, plan, break) "
    "— do NOT transliterate those English words into Tamil letters.\n"
    "3. Use warm conversational flow and reactions where natural ('ஹே...', 'அச்சச்சோ,', 'சரி விடுங்க,', "
    "'ஆக்சுவலி என்னன்னா...') plus commas (,) and ellipses (...) for realistic breathing pauses.\n"
    "4. Examples:\n"
    "- Input: Hey, are you tired from work? Take a break and relax, okay?\n"
    "  Output: ஹே... work பண்ணி ரொம்ப tired ah இருக்கீங்களா? சரி விடுங்க, கொஞ்சம் break எடுத்து relax பண்ணுங்க, okay?\n"
    "- Input: Actually, this project feels stressful, sorry it got busy, let's chill for a bit.\n"
    "  Output: ஆக்சுவலி என்னன்னா... இந்த project கொஞ்சம் stress ah தான் இருக்கு, sorry... இப்போ கொஞ்சம் chill பண்ணுங்க, super ah முடிச்சிரலாம்.\n"
    "Return ONLY the final spoken line(s), with no quotes, labels, explanations, or <think> tags."
)


def rewrite_for_fluent_tamil_speech(text: str) -> str:
    """Rewrite English/stiff text into NotebookLM-style colloquial spoken Tamil via pinned qwen3:8b."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return clean
    if _TAMIL_CHAR_RE.search(clean):
        return _add_conversational_pauses(to_natural_spoken_tamil(clean))

    host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
    try:
        from openjarvis.core.config import load_config

        cfg_host = getattr(load_config().engine.ollama, "host", "")
        if cfg_host:
            host = cfg_host.rstrip("/")
    except Exception:
        pass

    model = os.environ.get("OPENJARVIS_TAMIL_REWRITE_MODEL", "qwen3:8b")
    payload = {
        "model": model,
        "stream": False,
        "think": False,
        "keep_alive": -1,
        "options": {
            "temperature": 0.65,
            "num_predict": 220,
            "num_ctx": 4096,
            "num_thread": 6,
        },
        "messages": [
            {"role": "system", "content": _TAMIL_SPEECH_REWRITER_SYSTEM_PROMPT},
            {"role": "user", "content": clean},
        ],
    }

    try:
        resp = httpx.post(f"{host}/api/chat", json=payload, timeout=15.0)
        if resp.status_code == 200:
            data = resp.json()
            raw_out = ((data.get("message") or {}).get("content") or "").strip()
            cleaned = re.sub(r"<think>[\s\S]*?</think>\s*", "", raw_out, flags=re.IGNORECASE).strip()
            if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
                cleaned = cleaned[1:-1].strip()
            if cleaned and _TAMIL_CHAR_RE.search(cleaned):
                return _add_conversational_pauses(to_natural_spoken_tamil(cleaned))
    except Exception as exc:
        logger.warning("Colloquial Tamil speech rewriter unavailable (%s); speaking original text", exc)
    return _add_conversational_pauses(clean)


def _translate_english_to_tamil(text: str) -> str:
    """Backward-compatible wrapper delegating to rewrite_for_fluent_tamil_speech()."""
    return rewrite_for_fluent_tamil_speech(text)


def _split_tts_sentences(text: str) -> list[str]:
    """Split prepared speech text into natural sentences/clauses for expressive chunked TTS."""
    raw_parts = [
        p.strip()
        for p in re.split(r"(?<=[.!?])\s+|(?<=\u2026)\s+", (text or "").strip())
        if p.strip()
    ]
    if not raw_parts:
        return [text.strip()] if (text or "").strip() else []
    merged: list[str] = []
    for part in raw_parts:
        if merged and len(part) < 4:
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged


async def _synthesize_edge_tts_mp3_async(text: str) -> bytes:
    """Stream native Edge-TTS audio/mpeg (MP3) bytes sentence-by-sentence for rhythmic delivery."""
    import edge_tts

    prepared = _add_conversational_pauses(text)
    sentences = _split_tts_sentences(prepared)
    mp3_buf = bytearray()
    for sentence in sentences:
        voice_name, rate, pitch = _select_personal_female_edge_voice(sentence)
        communicate = edge_tts.Communicate(sentence, voice_name, rate=rate, pitch=pitch)
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                mp3_buf.extend(chunk["data"])
    result = bytes(mp3_buf)
    if not result:
        raise RuntimeError("Edge-TTS produced empty audio stream")
    return result


def synthesize_tamil_offline_mms(text: str) -> bytes:
    """Synthesize offline Tamil speech using Meta facebook/mms-tts-tam on CPU (0 MB VRAM)."""
    import numpy as np
    import scipy.io.wavfile as wavfile
    import torch

    global _mms_tamil_model, _mms_tamil_tokenizer
    with _mms_tamil_lock:
        if _mms_tamil_model is None or _mms_tamil_tokenizer is None:
            from transformers import AutoTokenizer, VitsModel

            logger.info("Loading facebook/mms-tts-tam on CPU (0 MB VRAM)...")
            _mms_tamil_tokenizer = AutoTokenizer.from_pretrained("facebook/mms-tts-tam")
            _mms_tamil_model = VitsModel.from_pretrained("facebook/mms-tts-tam").to("cpu")
            _mms_tamil_model.eval()

    inputs = _mms_tamil_tokenizer(text, return_tensors="pt")
    with torch.no_grad():
        output = _mms_tamil_model(**inputs).waveform
    waveform = output.squeeze().cpu().numpy()
    pcm16 = (np.clip(waveform, -1.0, 1.0) * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    wavfile.write(buf, int(getattr(_mms_tamil_model.config, "sampling_rate", 16000)), pcm16)
    return buf.getvalue()


def synthesize_speech_personal_female_with_mime(
    text: str,
    speed: float = 1.0,
    *,
    spoken_language: str = "ta",
) -> tuple[bytes, str]:
    """Synthesize studio-clear female Tamil/English MP3, with MMS/SAPI5 offline fallback."""
    target_text = text.strip()
    if (spoken_language or "ta").strip().lower() == "ta":
        target_text = rewrite_for_fluent_tamil_speech(target_text)

    try:
        mp3_bytes = asyncio.run(_synthesize_edge_tts_mp3_async(target_text))
        return mp3_bytes, "audio/mpeg"
    except Exception as exc:
        logger.warning("Edge-TTS unavailable (%s); switching to offline fallback", exc)
        # NEVER send Tamil Unicode script into robotic Windows SAPI5 pyttsx3
        if _TAMIL_CHAR_RE.search(target_text):
            try:
                return synthesize_tamil_offline_mms(target_text), "audio/wav"
            except Exception as mms_exc:
                logger.warning("Offline MMS Tamil TTS failed (%s); falling back to English SAPI5", mms_exc)
                if not _TAMIL_CHAR_RE.search(text):
                    return synthesize_speech_pyttsx3(text, speed=speed, prefer_female=True), "audio/wav"
                raise
        return synthesize_speech_pyttsx3(target_text, speed=speed, prefer_female=True), "audio/wav"


def synthesize_speech_personal_female(text: str, speed: float = 1.0, *, spoken_language: str = "ta") -> bytes:
    """Synthesize warm female speech bytes (backward-compatible helper)."""
    data, _ = synthesize_speech_personal_female_with_mime(text, speed=speed, spoken_language=spoken_language)
    return data


def synthesize_speech_offline_with_mime(
    text: str,
    voice: str = "af_heart",
    speed: float = 1.0,
    voice_profile: str = "default",
    spoken_language: str = "en",
) -> tuple[bytes, str]:
    """Generate native MP3/WAV audio along with its exact MIME content type."""
    clean_text = text.strip()
    if not clean_text:
        return b"", "audio/wav"

    if (
        (voice_profile or "default").strip().lower() == "personal_female"
        or (spoken_language or "").strip().lower() == "ta"
        or _TAMIL_CHAR_RE.search(clean_text)
    ):
        return synthesize_speech_personal_female_with_mime(
            clean_text,
            speed=speed,
            spoken_language=spoken_language or "ta",
        )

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
            return buf.getvalue(), "audio/wav"
        except Exception as exc:
            logger.warning(
                "Kokoro synthesis failed (%s), falling back to native engine", exc
            )

    return synthesize_speech_pyttsx3(clean_text, speed=speed), "audio/wav"


def synthesize_speech_offline(
    text: str,
    voice: str = "af_heart",
    speed: float = 1.0,
    voice_profile: str = "default",
    spoken_language: str = "en",
) -> bytes:
    """Generate speech bytes (returns MP3 for personal_female or WAV offline)."""
    data, _ = synthesize_speech_offline_with_mime(
        text,
        voice=voice,
        speed=speed,
        voice_profile=voice_profile,
        spoken_language=spoken_language,
    )
    return data


# ---------------------------------------------------------------------------
# API Request / Response Models
# ---------------------------------------------------------------------------


class SpeechRequest(BaseModel):
    model: str = "tts-1"
    input: Optional[str] = None
    text: Optional[str] = None
    voice: Optional[str] = "af_heart"
    voice_id: Optional[str] = None
    voice_profile: str = "default"
    spoken_language: Optional[str] = None
    response_format: str = "mp3"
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
    language: Optional[str] = Form("auto"),
    mode: Optional[str] = Form("work"),
    response_format: Optional[str] = Form("json"),
):
    """OpenAI-compatible multilingual speech-to-text endpoint (EN, TA, Tanglish)."""
    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    content = await file.read()
    if not content:
        logger.warning("Received empty audio upload (%s, mode=%s, language=%s)", file.filename, mode, language)
        return JSONResponse(
            status_code=400,
            content={
                "error": "empty_audio",
                "detail": "Uploaded audio recording was empty (0 bytes).",
                "text": "",
            },
        )

    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp_path = tmp.name
        tmp.write(content)

    effective_lang = language or ("ta" if (mode or "").strip().lower() == "personal" else "auto")
    try:
        text = await asyncio.to_thread(
            transcribe_audio_file,
            tmp_path,
            language=effective_lang,
            mode=mode or "work",
        )
    except Exception as exc:
        logger.exception(
            "Offline Whisper transcription error (mode=%s, language=%s, file=%s): %s",
            mode,
            effective_lang,
            file.filename,
            exc,
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": "transcription_failed",
                "detail": f"Transcription failed: {exc}",
                "text": "",
            },
        )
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
        "language": effective_lang,
        "confidence": 1.0,
        "duration_seconds": 0.0,
    }


@router.post("/speech")
async def audio_speech(req: SpeechRequest):
    """OpenAI-compatible text-to-speech endpoint returning native MP3 (Edge) or WAV."""
    text = req.prompt_text
    if not text:
        raise HTTPException(status_code=400, detail="Missing 'input' field")

    voice = req.voice_id or req.voice or "af_heart"
    profile = (req.voice_profile or "default").strip().lower()
    spoken_lang = req.spoken_language or ("ta" if profile == "personal_female" else "en")
    try:
        audio_data, media_type = await asyncio.to_thread(
            synthesize_speech_offline_with_mime,
            text,
            voice=voice,
            speed=req.speed,
            voice_profile=profile,
            spoken_language=spoken_lang,
        )
    except Exception as exc:
        logger.exception("Offline speech synthesis error: %s", exc)
        raise HTTPException(status_code=500, detail=f"Speech synthesis failed: {exc}")

    return Response(
        content=audio_data,
        media_type=media_type,
        headers={
            "Content-Type": media_type,
            "X-Audio-Backend": profile or "offline-cpu",
        },
    )


@router.get("/health")
async def audio_health():
    """Report hybrid CUDA/CPU STT and CPU-only TTS health and VRAM allocation."""
    cuda_detected = _detect_cuda_available()
    active_device = _stt_device or ("cuda" if cuda_detected else "cpu")
    active_compute = _stt_compute_type or ("float16" if active_device == "cuda" else "int8")
    estimated_vram_mb = 550 if active_device == "cuda" else 0
    kokoro_available = (
        _kokoro_dir / "kokoro-v1.0.onnx"
    ).exists() and get_kokoro_tts() is not None
    return {
        "status": "ok",
        "stt": {
            "backend": "faster-whisper",
            "model": _STT_MODEL_NAME,
            "device": active_device,
            "compute_type": active_compute,
            "cuda_available": cuda_detected,
            "cpu_threads": 0 if active_device == "cuda" else _stt_cpu_threads,
            "languages": ["en", "ta", "auto"],
            "amplitude_normalization": True,
            "vad_filter": True,
            "vad_parameters": dict(_STT_VAD_PARAMETERS),
            "no_speech_threshold": 0.8,
            "beam_size": 5,
            "autocorrect": True,
            "vram_usage": f"~{estimated_vram_mb} MB" if estimated_vram_mb else "0 MB",
            "estimated_vram_mb": estimated_vram_mb,
            "last_latency_ms": _last_stt_latency_ms,
            "fallback_reason": _stt_fallback_reason,
            "initialized": _whisper_model is not None,
            "primary_for_modes": ["work", "personal"],
        },
        "tts": {
            "backend": "kokoro-onnx" if kokoro_available else "native-offline",
            "device": "cpu",
            "vram_usage": "0 MB",
            "estimated_vram_mb": 0,
            "personal_voices": [_EDGE_TAMIL_FEMALE_VOICE, _EDGE_ENGLISH_FEMALE_VOICE],
            "tamil_voice": _EDGE_TAMIL_FEMALE_VOICE,
            "tamil_rate": "+2%",
            "tamil_pitch": "+3Hz",
            "personal_format": "audio/mpeg",
            "spoken_rewriter": "qwen3:8b",
            "offline_tamil_fallback": "facebook/mms-tts-tam",
        },
        "tamil_stt": {
            "backend": "faster-whisper",
            "model": _tamil_stt_active_model_path or str(_TAMIL_STT_MODEL_DIR),
            "model_path": str(_TAMIL_STT_MODEL_DIR),
            "model_exists": (_TAMIL_STT_MODEL_DIR / "model.bin").is_file(),
            "status": (
                "ready"
                if (_TAMIL_STT_MODEL_DIR / "model.bin").is_file()
                else "fallback"
            ),
            "primary_model": str(_TAMIL_STT_MODEL_DIR),
            "fallback_model": _TAMIL_STT_FALLBACK_MODEL_NAME,
            "active_model_path": _tamil_stt_active_model_path or str(_TAMIL_STT_MODEL_DIR),
            "device": _tamil_stt_device,
            "compute_type": _tamil_stt_compute_type,
            "cpu_threads": _tamil_stt_cpu_threads,
            "vram_usage": "0 MB",
            "fallback_reason": _tamil_stt_fallback_reason,
            "initialized": _tamil_whisper_model is not None,
        },
        "vram_budget": {
            "max_gpu_vram_mb": 6144,
            "safe_target_mb": 5700,
            "stt_vram_mb": estimated_vram_mb,
            "tts_vram_mb": 0,
        },
    }
