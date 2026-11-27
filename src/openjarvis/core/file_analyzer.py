"""CPU-only document extraction and local Ollama vision routing for Liquidity AI."""

from __future__ import annotations

import base64
import csv
import io
import json
import logging
import mimetypes
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

import httpx

logger = logging.getLogger("openjarvis.file_analyzer")

MAX_EXTRACTED_CHARS = 4200
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB safety cap
DEFAULT_OLLAMA_HOST = "http://localhost:11434"
DEFAULT_VISION_MODEL = "gemma3:4b"
PREFERRED_VISION_MODELS = ("gemma3:4b", "qwen2.5vl:3b", "moondream", "llava")

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
TEXT_CODE_EXTENSIONS = {
    ".txt",
    ".md",
    ".py",
    ".c",
    ".cpp",
    ".h",
    ".hpp",
    ".ino",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".html",
    ".css",
    ".yaml",
    ".yml",
    ".toml",
    ".log",
    ".ps1",
    ".sh",
    ".sql",
    ".xml",
}
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | {".pdf", ".docx", ".xlsx", ".csv", ".json"} | TEXT_CODE_EXTENSIONS


def strip_data_uri_prefix(value: str) -> str:
    """Return raw base64 payload without any leading data URI prefix."""
    text = (value or "").strip()
    if text.startswith("data:") and "," in text:
        return text.split(",", 1)[1].strip()
    return text


def is_image_file(filename: str, mime_type: str | None = None) -> bool:
    """Return True when filename or MIME type represents a supported image."""
    ext = Path(filename or "").suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        return True
    if mime_type and mime_type.lower().startswith("image/"):
        return True
    return False


def is_vision_model(model_name: str | None) -> bool:
    """Return True if *model_name* is a known local vision-capable model tag."""
    lowered = (model_name or "").strip().lower()
    if not lowered:
        return False
    return any(
        hint in lowered
        for hint in ("gemma3", "vl", "vision", "llava", "moondream", "minicpm-v", "bakllava")
    )


def _truncate_text(text: str, max_chars: int = MAX_EXTRACTED_CHARS) -> tuple[str, bool]:
    """Normalize line endings and cap text safely for a 4096-token context window."""
    cleaned = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(cleaned) <= max_chars:
        return cleaned, False
    suffix = "\n...[truncated to fit local 4096-token context window]"
    keep = max(0, max_chars - len(suffix))
    return cleaned[:keep].rstrip() + suffix, True


def _decode_bytes_text(raw_bytes: bytes) -> str:
    """Decode text bytes using UTF-8 with latin-1 fallback."""
    for encoding in ("utf-8-sig", "utf-8", "utf-16", "latin-1"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _extract_pdf_text(raw_bytes: bytes, max_chars: int) -> tuple[str, dict[str, Any]]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes))
    parts: list[str] = []
    total_len = 0
    page_count = len(reader.pages)
    for idx, page in enumerate(reader.pages, start=1):
        try:
            page_text = (page.extract_text() or "").strip()
        except Exception:
            page_text = ""
        if not page_text:
            continue
        block = f"--- Page {idx}/{page_count} ---\n{page_text}"
        parts.append(block)
        total_len += len(block) + 2
        if total_len >= max_chars + 400:
            break
    return "\n\n".join(parts), {"pages": page_count}


def _extract_docx_text(raw_bytes: bytes, max_chars: int) -> tuple[str, dict[str, Any]]:
    from docx import Document

    doc = Document(io.BytesIO(raw_bytes))
    lines: list[str] = []
    total_len = 0
    for para in doc.paragraphs:
        txt = para.text.strip()
        if not txt:
            continue
        lines.append(txt)
        total_len += len(txt) + 1
        if total_len >= max_chars + 400:
            break

    if total_len < max_chars:
        for table in doc.tables:
            for row in table.rows:
                row_vals = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                if any(row_vals):
                    line = " | ".join(row_vals)
                    lines.append(line)
                    total_len += len(line) + 1
                    if total_len >= max_chars + 400:
                        break
            if total_len >= max_chars + 400:
                break

    return "\n".join(lines), {"paragraphs": len(doc.paragraphs), "tables": len(doc.tables)}


def _extract_xlsx_text(raw_bytes: bytes, max_chars: int) -> tuple[str, dict[str, Any]]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    try:
        parts: list[str] = []
        total_len = 0
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            parts.append(f"=== Sheet: {sheet_name} ===")
            row_count = 0
            for row in ws.iter_rows(values_only=True):
                vals = ["" if v is None else str(v).strip() for v in row]
                if not any(vals):
                    continue
                line = " | ".join(vals)
                parts.append(line)
                row_count += 1
                total_len += len(line) + 1
                if total_len >= max_chars + 400 or row_count >= 120:
                    break
            if total_len >= max_chars + 400:
                break
        return "\n".join(parts), {"sheets": list(wb.sheetnames)}
    finally:
        wb.close()


def _extract_csv_text(raw_bytes: bytes, max_chars: int) -> tuple[str, dict[str, Any]]:
    decoded = _decode_bytes_text(raw_bytes)
    reader = csv.reader(io.StringIO(decoded))
    lines: list[str] = []
    total_len = 0
    row_count = 0
    for row in reader:
        row_count += 1
        line = " | ".join(cell.strip() for cell in row)
        lines.append(line)
        total_len += len(line) + 1
        if total_len >= max_chars + 400 or row_count >= 200:
            break
    return "\n".join(lines), {"rows_sampled": row_count}


def _extract_json_text(raw_bytes: bytes) -> tuple[str, dict[str, Any]]:
    decoded = _decode_bytes_text(raw_bytes)
    try:
        parsed = json.loads(decoded)
        pretty = json.dumps(parsed, indent=2, ensure_ascii=False)
        kind_hint = type(parsed).__name__
        return pretty, {"json_type": kind_hint}
    except Exception:
        return decoded, {"json_type": "raw"}


def extract_document_text(
    filename: str,
    raw_bytes: bytes,
    max_chars: int = MAX_EXTRACTED_CHARS,
) -> dict[str, Any]:
    """Extract readable text/tables from supported documents strictly on CPU."""
    ext = Path(filename or "").suffix.lower()
    metadata: dict[str, Any] = {"extension": ext or ""}

    if ext == ".pdf":
        raw_text, meta = _extract_pdf_text(raw_bytes, max_chars)
        metadata.update(meta)
        kind = "pdf"
    elif ext == ".docx":
        raw_text, meta = _extract_docx_text(raw_bytes, max_chars)
        metadata.update(meta)
        kind = "docx"
    elif ext == ".xlsx":
        raw_text, meta = _extract_xlsx_text(raw_bytes, max_chars)
        metadata.update(meta)
        kind = "xlsx"
    elif ext == ".csv":
        raw_text, meta = _extract_csv_text(raw_bytes, max_chars)
        metadata.update(meta)
        kind = "csv"
    elif ext == ".json":
        raw_text, meta = _extract_json_text(raw_bytes)
        metadata.update(meta)
        kind = "json"
    elif ext in TEXT_CODE_EXTENSIONS or ext == "":
        raw_text = _decode_bytes_text(raw_bytes)
        kind = "code" if ext in TEXT_CODE_EXTENSIONS - {".txt", ".md", ".log"} else "text"
    else:
        # Best-effort plain text decode for unknown small text files
        raw_text = _decode_bytes_text(raw_bytes)
        kind = "text"

    capped, truncated = _truncate_text(raw_text, max_chars=max_chars)
    return {
        "filename": filename,
        "kind": kind,
        "text": capped,
        "truncated": truncated,
        "metadata": metadata,
    }


def analyze_uploaded_bytes(
    filename: str,
    raw_bytes: bytes,
    mime_type: str | None = None,
    max_chars: int = MAX_EXTRACTED_CHARS,
) -> dict[str, Any]:
    """Analyze either an image upload (to base64) or a document upload (CPU text extraction)."""
    resolved_mime = mime_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    size = len(raw_bytes)

    if is_image_file(filename, resolved_mime):
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        return {
            "filename": filename,
            "kind": "image",
            "mime_type": resolved_mime,
            "size": size,
            "extracted_text": None,
            "image_base64": b64,
            "truncated": False,
            "metadata": {"encoding": "base64"},
        }

    doc_result = extract_document_text(filename, raw_bytes, max_chars=max_chars)
    return {
        "filename": filename,
        "kind": doc_result["kind"],
        "mime_type": resolved_mime,
        "size": size,
        "extracted_text": doc_result["text"],
        "image_base64": None,
        "truncated": doc_result["truncated"],
        "metadata": doc_result["metadata"],
    }


def _get_attr_or_key(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def prepare_attachment_payload(
    attachments: Sequence[Any] | None = None,
    messages: Sequence[Any] | None = None,
    *,
    max_total_doc_chars: int = MAX_EXTRACTED_CHARS,
) -> tuple[list[str], str]:
    """Collect normalized base64 images and capped document context from request payloads."""
    images: list[str] = []
    doc_blocks: list[str] = []

    def _consume_attachment(att: Any) -> None:
        name = str(_get_attr_or_key(att, "name", "") or "attachment")
        mime = _get_attr_or_key(att, "mime_type", None)
        kind = str(_get_attr_or_key(att, "kind", "") or "")
        text_val = _get_attr_or_key(att, "text", None)
        b64_val = _get_attr_or_key(att, "base64", None)

        if kind == "image" or is_image_file(name, mime):
            if b64_val:
                cleaned_b64 = strip_data_uri_prefix(str(b64_val))
                if cleaned_b64:
                    images.append(cleaned_b64)
            return

        if text_val:
            doc_blocks.append(f"[File: {name}]\n{str(text_val).strip()}")
        elif b64_val:
            try:
                raw = base64.b64decode(strip_data_uri_prefix(str(b64_val)))
                extracted = extract_document_text(name, raw, max_chars=max_total_doc_chars)
                if extracted["text"]:
                    doc_blocks.append(f"[File: {name}]\n{extracted['text']}")
            except Exception as exc:
                logger.warning("Failed to decode inline attachment %s: %s", name, exc)

    if attachments:
        for att in attachments:
            _consume_attachment(att)

    if messages:
        # Only gather inline images/attachments from the latest user message unless older ones had images
        last_user = None
        for m in reversed(messages):
            role_obj = _get_attr_or_key(m, "role", "")
            role = getattr(role_obj, "value", str(role_obj))
            if role == "user":
                last_user = m
                break
        if last_user is not None:
            msg_images = _get_attr_or_key(last_user, "images", None) or []
            for img in msg_images:
                cleaned = strip_data_uri_prefix(str(img))
                if cleaned:
                    images.append(cleaned)
            msg_atts = _get_attr_or_key(last_user, "attachments", None) or []
            for att in msg_atts:
                _consume_attachment(att)

    # Deduplicate images preserving order
    deduped_images: list[str] = []
    seen: set[str] = set()
    for img in images:
        if img not in seen:
            seen.add(img)
            deduped_images.append(img)

    joined_docs = "\n\n".join(doc_blocks).strip()
    if joined_docs:
        joined_docs, _ = _truncate_text(joined_docs, max_chars=max_total_doc_chars)

    return deduped_images, joined_docs


async def select_vision_model(
    host: str | None = None,
    preferred: str | None = None,
) -> str:
    """Pick the best installed Ollama vision model while keeping default text model intact."""
    target_host = (host or DEFAULT_OLLAMA_HOST).rstrip("/")
    installed: list[str] = []
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{target_host}/api/tags")
            if resp.status_code == 200:
                models = resp.json().get("models", [])
                installed = [m.get("name", "") for m in models if m.get("name")]
    except Exception:
        installed = []

    if preferred and is_vision_model(preferred):
        if not installed or preferred in installed:
            return preferred

    for candidate in PREFERRED_VISION_MODELS:
        for inst in installed:
            if inst == candidate or inst.startswith(candidate.split(":")[0] + ":"):
                return inst

    for inst in installed:
        if is_vision_model(inst):
            return inst

    return preferred if (preferred and is_vision_model(preferred)) else DEFAULT_VISION_MODEL


def _build_vision_ollama_messages(
    messages: Sequence[Any],
    images: Sequence[str],
) -> list[dict[str, Any]]:
    """Format conversation messages for Ollama /api/chat with images on the last user message."""
    formatted: list[dict[str, Any]] = []
    last_user_idx = -1

    for m in messages:
        role_obj = _get_attr_or_key(m, "role", "user")
        role = getattr(role_obj, "value", str(role_obj))
        content = str(_get_attr_or_key(m, "content", "") or "")
        entry: dict[str, Any] = {"role": role, "content": content}
        if role == "user":
            last_user_idx = len(formatted)
        formatted.append(entry)

    if last_user_idx == -1:
        formatted.append({"role": "user", "content": "Analyze the attached image(s)."})
        last_user_idx = len(formatted) - 1

    if not formatted[last_user_idx]["content"].strip():
        formatted[last_user_idx]["content"] = "Describe and analyze the attached image(s) clearly and concisely."

    formatted[last_user_idx]["images"] = [strip_data_uri_prefix(img) for img in images if img]
    return formatted


async def stream_vision_reply(
    messages: Sequence[Any],
    images: Sequence[str],
    model: str = DEFAULT_VISION_MODEL,
    host: str | None = None,
    temperature: float = 0.4,
    max_tokens: int = 1024,
) -> AsyncIterator[str]:
    """Stream a multimodal vision response directly from local Ollama (/api/chat)."""
    target_host = (host or DEFAULT_OLLAMA_HOST).rstrip("/")
    formatted = _build_vision_ollama_messages(messages, images)
    payload = {
        "model": model,
        "messages": formatted,
        "stream": True,
        "think": False,
        "options": {
            "temperature": temperature,
            "num_predict": max_tokens,
            "num_ctx": 4096,
            "num_thread": 6,
        },
    }

    async with httpx.AsyncClient(timeout=180.0) as client:
        async with client.stream("POST", f"{target_host}/api/chat", json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except Exception:
                    continue
                token = data.get("message", {}).get("content", "")
                if token:
                    yield token
                if data.get("done"):
                    break


async def generate_vision_reply(
    messages: Sequence[Any],
    images: Sequence[str],
    model: str = DEFAULT_VISION_MODEL,
    host: str | None = None,
    temperature: float = 0.4,
    max_tokens: int = 1024,
) -> str:
    """Generate a complete multimodal vision response via Ollama (/api/chat)."""
    tokens: list[str] = []
    async for token in stream_vision_reply(
        messages=messages,
        images=images,
        model=model,
        host=host,
        temperature=temperature,
        max_tokens=max_tokens,
    ):
        tokens.append(token)
    return "".join(tokens)


__all__ = [
    "DEFAULT_VISION_MODEL",
    "IMAGE_EXTENSIONS",
    "MAX_EXTRACTED_CHARS",
    "MAX_UPLOAD_BYTES",
    "PREFERRED_VISION_MODELS",
    "SUPPORTED_EXTENSIONS",
    "analyze_uploaded_bytes",
    "extract_document_text",
    "generate_vision_reply",
    "is_image_file",
    "is_vision_model",
    "prepare_attachment_payload",
    "select_vision_model",
    "stream_vision_reply",
    "strip_data_uri_prefix",
]
