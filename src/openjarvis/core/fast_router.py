"""Fast query router for Liquidity AI.

Determines if a user's message is a short, simple question that can be answered
immediately by Ollama with `think: false` and without heavy tool schemas,
bypassing tool-calling agent loops for low latency.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, AsyncIterator, Sequence

import httpx

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]

logger = logging.getLogger("openjarvis.fast_router")

FAST_MODEL = "qwen3:8b"
BATTERY_FAST_MODEL = "qwen3.5:2b"
DEFAULT_OLLAMA_HOST = "http://localhost:11434"
DEFAULT_NUM_CTX = 4096
DEFAULT_NUM_THREAD = 6
FAST_DIRECT = "FAST_DIRECT"
AGENTIC_DEEP = "AGENTIC_DEEP"

_GREETING_PATTERN = re.compile(
    r"^\s*(hi|hello|hey|yo|sup|howdy|greetings|"
    r"good\s+(?:morning|afternoon|evening|night))"
    r"(?:\s+(?:there|all|everyone|team|buddy|friend|liquidity(?:\s+ai)?))*"
    r"(?:\s+how\s+are\s+you)?[!.?,\s]*$",
    re.IGNORECASE,
)

# Short user confirmations/continuations MUST stay on the AGENTIC_DEEP lane
# so tool state and follow-up actions keep working seamlessly.
_CONFIRMATION_PATTERN = re.compile(
    r"^\s*(?:"
    r"yes|yeah|yep|yup|yea|ya|ok|okay|k|sure|confirm|confirmed|"
    r"proceed|continue|go\s+ahead|do\s+it|do\s+that|run\s+it|check\s+it|"
    r"affirmative|sounds\s+good|please\s+do|go\s+for\s+it"
    r")(?:\s*(?:,|please|now|ahead|and\s+(?:check|run|proceed|do\s+it)))*[!.?\s]*$",
    re.IGNORECASE,
)

_PROPOSED_TOOL_ACTION_PATTERN = re.compile(
    r"(would\s+you\s+like|shall\s+i|should\s+i|want\s+me\s+to|"
    r"search|scan|check|find|open|run|list|analyze|inspect|"
    r"file|folder|drive|storage|disk|browser|clipboard|workspace)\b",
    re.IGNORECASE,
)

# Patterns indicating local tool usage, file/office operations, code execution, or shell commands
_LOCAL_COMPLEX_PATTERNS = [
    # File operations & paths
    r"\b(open|read|write|edit|save|create|delete|remove|modify|show|view|cat|type)\s+(the\s+)?(file|files|folder|dir|directory|path|document|script)\b",
    r"\b(files?\s+in|contents?\s+of|list\s+files?|list\s+dir)\b",
    r"\.(py|txt|json|md|csv|log|yaml|yml|toml|js|ts|tsx|jsx|html|css|sh|bat|ps1|rs|c|cpp|h|xlsx|docx|pdf)\b",
    r"(\\|/)[a-zA-Z0-9_\-\.]+",
    r"[A-Za-z]:\\",
    r"~/",
    # Windows OS tools: clipboard, workspace, local files/apps, drives/system stats
    r"\b(clipboard|liquidityworkspace|workspace|desktop|downloads|documents)\b",
    r"\b(drive|storage|disk|free\s+space|disk\s+space|space\s+left|pc|computer|ram|cpu|battery)\b",
    r"(?:^|\s)[a-zA-Z]:(?:\\|/|\b)",
    r"\b(system\s+(?:info|status|stats|health|specs|usage|memory)|my\s+system)\b",
    r"\b(notepad|calculator|calc|explorer|file\s+explorer|mspaint|paint|windows\s+terminal|taskmgr|task\s+manager|vscode|vs\s*code|chrome)\b",
    r"\b(excel|xlsx|word|docx|pdf|spreadsheet|workbook|worksheet|cell|report)\b",
    r"\b(find|locate|check|see|show|inspect|list|search\s+for)\s+(a\s+|an\s+|my\s+|the\s+)?(local\s+)?(file|files|folder|folders|directory|document|note|notes|app|application|program|drive|storage|disk|desktop|downloads|documents|pc|computer|system|ram|cpu|battery|spreadsheet|workbook|sheet|pdf|report)\b",
    r"\b(open|launch|start|visit|go\s+to|check|read|edit|create|make|generate|write|update)\s+(a\s+|an\s+|my\s+|the\s+)?(local\s+)?(file|files|folder|folders|directory|app|application|program|notepad|calculator|calc|explorer|code|chrome|mspaint|paint|wt|taskmgr|excel|xlsx|word|docx|pdf|spreadsheet|sheet|workbook|report|document)\b",
    r"\b(write|create|save|update|make)\s+(a\s+|an\s+|my\s+)?(test\s+)?(note|notes|file|markdown|csv|json|script|memo|todo|checklist|excel|xlsx|word|docx|pdf|spreadsheet|workbook|report|document)\b",
    r"\b(find_local_file|find_largest_files|open_file_or_app|write_workspace_file|clipboard_tool|get_system_info|read_office_file|edit_excel_file|create_excel_file|create_document_file)\b",
    r"\b(largest\s+(?:files?|folders?|directories)|biggest\s+(?:files?|folders?)|filling\s+(?:up\s+)?(?:the\s+)?(?:disk|drive|storage)|fills\s+(?:the\s+)?storage)\b",
    # Terminal / Shell commands
    r"\b(terminal|powershell|cmd|bash|shell|shell_exec|command\s+line|cli)\b",
    r"\b(run\s+command|execute\s+command|in\s+terminal|in\s+powershell|in\s+shell)\b",
    r"\b(get-childitem|get-content|select-string|mkdir|rmdir)\b",
    # Code execution / interpreter
    r"\b(run|execute|eval|evaluate|debug|test)\s+(the\s+)?(code|script|program|python|command)\b",
    r"\b(code_interpreter|python\s+script|execute\s+this|run\s+this)\b",
    # Multi-step workflows
    r"\b(step\s+by\s+step|multi-?step|workflow|plan\s+and\s+execute|automate)\b",
]

# Web search / browsing / URLs (active only when Web Search toggle is ON)
_WEB_COMPLEX_PATTERNS = [
    r"\b(open|launch|visit|go\s+to|check)\s+(a\s+|an\s+|my\s+|the\s+)?(website|site|url|page)\b",
    r"\b(nex_browse_task|browser_action)\b",
    r"\b(search\s+(the\s+)?web|web\s+search|google|browse|browser|website|url|look\s+up\s+online|search\s+online|find\s+online)\b",
    r"(?:https?://|www\.)\S+",
    r"\b(latest\s+news|current\s+weather|today'?s\s+news)\b",
]

_COMPLEX_PATTERNS = _LOCAL_COMPLEX_PATTERNS + _WEB_COMPLEX_PATTERNS
_COMPILED_LOCAL_COMPLEX = [re.compile(p, re.IGNORECASE) for p in _LOCAL_COMPLEX_PATTERNS]
_COMPILED_WEB_COMPLEX = [re.compile(p, re.IGNORECASE) for p in _WEB_COMPLEX_PATTERNS]
_COMPILED_COMPLEX = _COMPILED_LOCAL_COMPLEX + _COMPILED_WEB_COMPLEX

DEFAULT_FAST_SYSTEM_PROMPT = (
    "You are Liquidity AI, a helpful AI assistant running locally on the user's own hardware. "
    "You are not a cloud service, and you are not Claude, ChatGPT, Gemini, or any other branded assistant. "
    "If asked who or what you are, identify yourself as Liquidity AI. "
    "If the user's message contains minor speech-to-text typos or phonetic misspellings, "
    "silently understand and respond to the intended word without repeating or quoting the broken spelling. "
    "For simple greetings like 'hi' or 'hello', reply warmly in one very short sentence (under 10 words). "
    "Respond helpfully, concisely, and accurately."
)

_DEFAULT_PERSONAL_SYSTEM_PROMPT = (
    "You are Liquidity Companion, a warm, caring, supportive friend talking personally with the user. "
    "Seamlessly understand Tamil script (தமிழ்), Tanglish (e.g. 'epdi iruka', 'romba tired ah iruku'), "
    "and English inputs. Keep replies warm, empathetic, and concise (1 to 3 sentences). "
    "When writing in Tamil, ALWAYS use natural everyday spoken Chennai/Tamil Nadu Tamil (பேச்சுத் தமிழ்) "
    "like 'நல்லா இருக்கேன், நீங்க எப்படி இருக்கீங்க? சொல்லுங்க என்ன விஷயம்?' — NEVER stiff textbook Tamil "
    "like 'நல்லபடி இருக்கிறேன்' or 'உதவ விரும்புகிறேன்'."
)


def build_language_instruction(text_language: str | None, *, is_personal: bool = False) -> str:
    """Return an explicit response-language rule matching the UI Text selector."""
    lang = (text_language or "auto").strip().lower()
    if lang == "ta":
        return (
            "RESPONSE LANGUAGE RULE: Write your ENTIRE on-screen reply strictly in natural, "
            "everyday spoken Chennai/Tamil Nadu Tamil (பேச்சுத் தமிழ், Tamil script தமிழ்) — "
            "for example: 'நல்லா இருக்கேன், நீங்க எப்படி இருக்கீங்க? சொல்லுங்க என்ன விஷயம்?'. "
            "NEVER use stiff textbook/literary Tamil like 'நல்லபடி இருக்கிறேன்' or 'உதவ விரும்புகிறேன்'."
        )
    if lang == "en":
        return (
            "RESPONSE LANGUAGE RULE: Write your ENTIRE on-screen reply strictly in warm, clear, "
            "natural conversational English ONLY (even if the user writes in Tamil or Tanglish)."
        )
    if is_personal:
        return (
            "AUTO LANGUAGE RULE: If the user writes in Tamil or Tanglish, reply in natural everyday spoken "
            "Tamil (பேச்சுத் தமிழ், e.g. 'நல்லா இருக்கேன், நீங்க எப்படி இருக்கீங்க?'); if they write in clear "
            "English, reply in warm conversational English."
        )
    return ""


def get_personal_system_prompt() -> str:
    """Load SOUL_PERSONAL.md from ~/.openjarvis if present, else use English-only caring persona."""
    try:
        from openjarvis.core.paths import get_config_dir

        soul_path = get_config_dir() / "SOUL_PERSONAL.md"
        if soul_path.is_file():
            content = soul_path.read_text(encoding="utf-8").strip()
            if content:
                return content
    except Exception:
        pass
    return _DEFAULT_PERSONAL_SYSTEM_PROMPT


def _extract_msg_role_and_content(m: Any) -> tuple[str, str]:
    if isinstance(m, dict):
        role = str(m.get("role", "user") or "user")
        content = str(m.get("content", "") or "")
    else:
        role_obj = getattr(m, "role", "user")
        role = getattr(role_obj, "value", str(role_obj))
        content = str(getattr(m, "content", "") or "")
    return role.lower(), content


def _preceding_assistant_asked_or_proposed(
    messages: Sequence[dict[str, Any] | Any] | None,
) -> bool:
    """Return True if the last assistant turn ended with a question or proposed tool action."""
    if not messages:
        return False
    # Walk backwards to find the most recent assistant message before the current user turn
    seen_user = False
    for m in reversed(messages):
        role, content = _extract_msg_role_and_content(m)
        if not seen_user and role == "user":
            seen_user = True
            continue
        if role == "assistant" and content.strip():
            trimmed = content.strip()
            if trimmed.endswith("?") or _PROPOSED_TOOL_ACTION_PATTERN.search(trimmed):
                return True
            return False
    return False


def _message_has_attachments(m: Any) -> bool:
    if isinstance(m, dict):
        return bool(m.get("images") or m.get("attachments"))
    return bool(getattr(m, "images", None) or getattr(m, "attachments", None))


def is_simple_question(
    message: str,
    messages: Sequence[dict[str, Any] | Any] | None = None,
    has_attachments: bool = False,
    *,
    agentic_mode: bool = True,
    web_search: bool = True,
    deep_search: bool = False,
) -> bool:
    """Check if a user's message should take FAST_DIRECT vs AGENTIC_DEEP.

    Honors explicit UI toggle flags:
    - ``deep_search=True`` forces AGENTIC_DEEP multi-step reasoning.
    - ``agentic_mode=False`` (when not deep_search) forces FAST_DIRECT (zero tools).
    - ``web_search=False`` suppresses web/URL triggers from elevating simple queries.
    """
    if deep_search:
        return False

    if not agentic_mode:
        return True

    if has_attachments or (messages and any(_message_has_attachments(m) for m in messages)):
        return False

    if not message or not isinstance(message, str):
        return False

    text = message.strip()
    if _CONFIRMATION_PATTERN.match(text):
        return False

    words = text.split()
    if not words or len(words) >= 20:
        return False

    if len(words) <= 6 and _preceding_assistant_asked_or_proposed(messages):
        # Short ambiguous follow-up right after assistant question/proposal keeps tools active
        if not _GREETING_PATTERN.match(text):
            return False

    if _GREETING_PATTERN.match(text):
        return True

    for pattern in _COMPILED_LOCAL_COMPLEX:
        if pattern.search(text):
            return False

    if web_search:
        for pattern in _COMPILED_WEB_COMPLEX:
            if pattern.search(text):
                return False

    return True


def classify_route(
    message: str,
    messages: Sequence[dict[str, Any] | Any] | None = None,
    has_attachments: bool = False,
    *,
    agentic_mode: bool = True,
    web_search: bool = True,
    deep_search: bool = False,
) -> str:
    """Classify a query into FAST_DIRECT or AGENTIC_DEEP."""
    return (
        FAST_DIRECT
        if is_simple_question(
            message,
            messages=messages,
            has_attachments=has_attachments,
            agentic_mode=agentic_mode,
            web_search=web_search,
            deep_search=deep_search,
        )
        else AGENTIC_DEEP
    )


_CODING_TASK_PATTERNS = (
    re.compile(r"\b(architect|elephant[-_\s]*goldfish|multi-?file)\b", re.IGNORECASE),
    re.compile(
        r"\b(implement|build|create|write|develop|refactor|scaffold)\s+(?:a\s+|an\s+|the\s+)?"
        r"(?:python\s+|typescript\s+|multi-?file\s+)?(?:module|package|script|library|class|api|service|app|cli|calculator|parser|utility|tests?)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(with\s+(?:pytest|unit\s+tests?)|write\s+(?:pytest|unit\s+tests?)|and\s+test\s+it)\b", re.IGNORECASE),
    re.compile(r"\.(?:py|ts|tsx|js)\b.*\b(and|with)\b.*\b(test|pytest|fix|verify)\b", re.IGNORECASE),
)


def is_coding_task(message: str) -> bool:
    """Return True when *message* requests creating, refactoring, or testing code."""
    text = (message or "").strip()
    if not text:
        return False
    return any(p.search(text) for p in _CODING_TASK_PATTERNS)


def should_use_architect_pipeline(
    message: str,
    *,
    route_mode: str = "auto",
    deep_search: bool = False,
    agentic_mode: bool = True,
    is_personal: bool = False,
) -> bool:
    """Return True when Elephant-Goldfish Architect mode should handle this request."""
    if is_personal or not agentic_mode:
        return False
    mode = (route_mode or "auto").strip().lower()
    if mode in ("architect", "code", "architect_code"):
        return True
    if deep_search and is_coding_task(message):
        return True
    return False


def resolve_power_aware_model(
    requested_model: str | None,
    route_mode: str = "auto",
) -> tuple[str, bool]:
    """Select active model with low-battery protection in Auto mode.

    When running unplugged on low battery (``power_plugged is False`` and
    ``percent <= 30``) in ``auto`` mode and targeting ``qwen3:8b``, step
    down to ``qwen3.5:2b`` (~2.3 GB VRAM). On normal battery (>30%) or AC,
    preserve pinned ``qwen3:8b`` to avoid costly VRAM unload/reload stalls.
    """
    model = (requested_model or "").strip() or FAST_MODEL
    mode = (route_mode or "auto").strip().lower()
    if mode != "auto":
        return model, False

    if model not in (FAST_MODEL, "default"):
        return model, False

    if psutil is None:
        return model, False

    try:
        bat = psutil.sensors_battery()
    except Exception:
        bat = None

    if bat is not None and bat.power_plugged is False and (bat.percent is not None and bat.percent <= 30):
        return BATTERY_FAST_MODEL, True

    return model, False


def get_ollama_host(config: Any = None) -> str:
    """Resolve the Ollama host URL from config or environment."""
    if config is not None:
        try:
            host = getattr(config.engine.ollama, "host", "")
            if host:
                return host.rstrip("/")
        except Exception:
            pass
    return os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST).rstrip("/")


def _format_messages_for_ollama(
    messages: Sequence[dict[str, Any] | Any],
    *,
    default_system_prompt: str | None = None,
) -> list[dict[str, Any]]:
    """Convert input messages into OpenAI/Ollama compatible message dicts."""
    formatted: list[dict[str, Any]] = []
    has_system = False

    for m in messages:
        if isinstance(m, dict):
            role = m.get("role", "user")
            content = m.get("content", "") or ""
            images = m.get("images")
        else:
            role_obj = getattr(m, "role", "user")
            role = getattr(role_obj, "value", str(role_obj))
            content = getattr(m, "content", "") or ""
            images = getattr(m, "images", None)

        if role == "system":
            if default_system_prompt is not None and not has_system:
                has_system = True
                formatted.append({"role": "system", "content": default_system_prompt})
                continue
            has_system = True
        entry: dict[str, Any] = {"role": role, "content": content}
        if images:
            cleaned = [
                img.split(",", 1)[1].strip() if isinstance(img, str) and img.startswith("data:") and "," in img else img
                for img in images
                if img
            ]
            if cleaned:
                entry["images"] = cleaned
        formatted.append(entry)

    if not has_system:
        formatted.insert(0, {"role": "system", "content": default_system_prompt or DEFAULT_FAST_SYSTEM_PROMPT})

    return formatted


_FAST_ASYNC_CLIENT: httpx.AsyncClient | None = None


def _get_fast_async_client() -> httpx.AsyncClient:
    global _FAST_ASYNC_CLIENT
    if _FAST_ASYNC_CLIENT is None or _FAST_ASYNC_CLIENT.is_closed:
        _FAST_ASYNC_CLIENT = httpx.AsyncClient(timeout=120.0)
    return _FAST_ASYNC_CLIENT


async def stream_fast_reply(
    messages: Sequence[dict[str, Any] | Any],
    model: str = FAST_MODEL,
    host: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = 1024,
    think: bool = False,
    system_prompt: str | None = None,
) -> AsyncIterator[str]:
    """Stream tokens directly from Ollama without tool schemas."""
    target_host = (host or DEFAULT_OLLAMA_HOST).rstrip("/")
    formatted = _format_messages_for_ollama(messages, default_system_prompt=system_prompt)

    payload = {
        "model": model,
        "messages": formatted,
        "stream": True,
        "think": bool(think),
        "keep_alive": -1,
        "options": {
            "temperature": temperature,
            "num_predict": max_tokens,
            "num_ctx": DEFAULT_NUM_CTX,
            "num_thread": DEFAULT_NUM_THREAD,
        },
    }

    client = _get_fast_async_client()
    try:
        async with client.stream("POST", f"{target_host}/api/chat", json=payload) as resp:
            if resp.status_code == 404 and model != "qwen3.5:2b":
                # Fallback to secondary local model if FAST_MODEL not found
                payload["model"] = "qwen3.5:2b"
                async with client.stream("POST", f"{target_host}/api/chat", json=payload) as fb_resp:
                    fb_resp.raise_for_status()
                    async for line in fb_resp.aiter_lines():
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                            token = data.get("message", {}).get("content", "")
                            if token:
                                yield token
                            if data.get("done"):
                                break
                        except Exception:
                            pass
                return

            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    token = data.get("message", {}).get("content", "")
                    if token:
                        yield token
                    if data.get("done"):
                        break
                except Exception:
                    pass
    except Exception as exc:
        logger.error("Fast reply stream error: %s", exc)
        raise


async def generate_fast_reply(
    messages: Sequence[dict[str, Any] | Any],
    model: str = FAST_MODEL,
    host: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = 1024,
    think: bool = False,
    system_prompt: str | None = None,
) -> str:
    """Send a direct non-streaming request to Ollama without tool schemas."""
    tokens = []
    async for token in stream_fast_reply(
        messages,
        model=model,
        host=host,
        temperature=temperature,
        max_tokens=max_tokens,
        think=think,
        system_prompt=system_prompt,
    ):
        tokens.append(token)
    return "".join(tokens)


__all__ = [
    "AGENTIC_DEEP",
    "BATTERY_FAST_MODEL",
    "DEFAULT_NUM_CTX",
    "DEFAULT_NUM_THREAD",
    "FAST_DIRECT",
    "FAST_MODEL",
    "build_language_instruction",
    "classify_route",
    "is_coding_task",
    "is_simple_question",
    "get_ollama_host",
    "get_personal_system_prompt",
    "resolve_power_aware_model",
    "should_use_architect_pipeline",
    "stream_fast_reply",
    "generate_fast_reply",
]
