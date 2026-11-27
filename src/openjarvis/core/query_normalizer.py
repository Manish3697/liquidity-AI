"""Fast deterministic pre-thinking spelling, spacing, and phonetic typo normalizer.

Runs purely with compiled regexes + a tiny domain vocabulary (<1-2 ms typical)
before fast_router classification and LLM inference, while preserving code
blocks, inline code, URLs, and filesystem paths untouched.
"""

from __future__ import annotations

import difflib
import re

# Protected spans that must NEVER be altered (fenced code, inline code, URLs, file paths)
_PROTECTED_SPAN_RE = re.compile(
    r"(```[\s\S]*?```"
    r"|`[^`\n]+`"
    r"|https?://[^\s]+"
    r"|www\.[^\s]+"
    r"|[A-Za-z]:\\[^\s\"'`<>|]+"
    r"|~/(?:[^\s\"'`]+)"
    r"|\b[A-Za-z0-9_\-]+\.(?:py|xlsx|xlsm|docx|pdf|csv|json|txt|md|ps1|js|ts|tsx|html|cpp|ino)\b)",
    re.IGNORECASE,
)

# Missing-space compound patterns (e.g. openchrome, openexcel, checkdesktop)
_MISSING_SPACE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(open|launch|start|check|read|edit|create|find)(chrome|excel|word|pdf|notepad|calc|calculator|desktop|documents|downloads|workspace|coinglass|youtube|whatsapp)\b", re.IGNORECASE), r"\1 \2"),
    (re.compile(r"\b([a-z])drive\b", re.IGNORECASE), r"\1 drive"),
    (re.compile(r"\b(what)(is|are)\b", re.IGNORECASE), r"\1 \2"),
    (re.compile(r"\b(show|tell)(me)\b", re.IGNORECASE), r"\1 \2"),
    (re.compile(r"\b(find|open|check)(my)\b", re.IGNORECASE), r"\1 \2"),
    (re.compile(r"\b(how)(to)\b", re.IGNORECASE), r"\1 \2"),
    (re.compile(r"\b(coin)\s*(glass|glas)\b", re.IGNORECASE), "coinglass"),
    (re.compile(r"\b(whats)\s*(app|up)\b", re.IGNORECASE), "whatsapp"),
    (re.compile(r"\b(you)\s*(tube|tub)\b", re.IGNORECASE), "youtube"),
    (re.compile(r"\b(solid)\s*(works|work)\b", re.IGNORECASE), "solidworks"),
    (re.compile(r"\b(power)\s*(shell|shel)\b", re.IGNORECASE), "powershell"),
    (re.compile(r"\be\s*s\s*p\s*-?\s*32\b", re.IGNORECASE), "esp32"),
)

# Exact word-level spelling, phonetic STT, and common English/Tanglish fixes
_TYPO_MAP: dict[str, str] = {
    # Domain & tool terms
    "coinglas": "coinglass",
    "coinglss": "coinglass",
    "coingalss": "coinglass",
    "conglass": "coinglass",
    "excell": "excel",
    "exel": "excel",
    "excl": "excel",
    "excle": "excel",
    "pyton": "python",
    "pithon": "python",
    "pythn": "python",
    "pytohn": "python",
    "ardweeno": "arduino",
    "ardino": "arduino",
    "ardwino": "arduino",
    "ardiuno": "arduino",
    "solidwork": "solidworks",
    "soliworks": "solidworks",
    "desktp": "desktop",
    "destop": "desktop",
    "dsktop": "desktop",
    "dekstop": "desktop",
    "documnts": "documents",
    "documnets": "documents",
    "documets": "documents",
    "docuemnts": "documents",
    "donwloads": "downloads",
    "downlods": "downloads",
    "downlaods": "downloads",
    "wattsap": "whatsapp",
    "watsapp": "whatsapp",
    "whatsap": "whatsapp",
    "whastapp": "whatsapp",
    "youtbe": "youtube",
    "youtub": "youtube",
    "utube": "youtube",
    "chagpt": "ChatGPT",
    "chagipati": "ChatGPT",
    "gemni": "Gemini",
    "jemini": "Gemini",
    "olama": "Ollama",
    "ohlama": "Ollama",
    "likwidity": "Liquidity AI",
    "likuidity": "Liquidity AI",
    "powershel": "powershell",
    "powrshell": "powershell",
    "sprdsheet": "spreadsheet",
    "spreadsheat": "spreadsheet",
    "spreadhseet": "spreadsheet",
    "workbok": "workbook",
    "wrkbok": "workbook",
    "chrom": "chrome",
    "chorme": "chrome",
    "notpad": "notepad",
    "notepd": "notepad",
    "calcultor": "calculator",
    "calculater": "calculator",
    # Common English typos
    "teh": "the",
    "waht": "what",
    "wht": "what",
    "wher": "where",
    "wich": "which",
    "plz": "please",
    "pls": "please",
    "opne": "open",
    "opn": "open",
    "serach": "search",
    "saerch": "search",
    "seach": "search",
    "srch": "search",
    "creat": "create",
    "cretae": "create",
    "summrize": "summarize",
    "sumarize": "summarize",
    "sumrize": "summarize",
    "analyz": "analyze",
    "analize": "analyze",
    "explian": "explain",
    "explan": "explain",
    "latst": "latest",
    "lastest": "latest",
    "websit": "website",
    "webiste": "website",
    "wbesite": "website",
    "stroage": "storage",
    "storge": "storage",
    "storag": "storage",
    "flie": "file",
    "fiel": "file",
    "fiels": "files",
    "flis": "files",
    "fodler": "folder",
    "foldr": "folder",
    "recieve": "receive",
    "seperate": "separate",
    "definately": "definitely",
    "occured": "occurred",
    # Tanglish / phonetic conversational normalizations
    "epdi": "eppadi",
    "epadi": "eppadi",
    "panu": "pannu",
    "panunga": "pannunga",
    "solu": "sollu",
    "iruku": "irukku",
    "vennum": "venum",
    "kudunga": "kodunga",
}

_FUZZY_DOMAIN_VOCAB: tuple[str, ...] = (
    "coinglass",
    "excel",
    "python",
    "arduino",
    "esp32",
    "solidworks",
    "desktop",
    "documents",
    "downloads",
    "whatsapp",
    "youtube",
    "powershell",
    "spreadsheet",
    "workbook",
    "website",
    "chrome",
    "notepad",
    "calculator",
    "storage",
    "summarize",
    "explain",
)

_WORD_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9]{1,})\b")


def _normalize_prose_segment(segment: str) -> str:
    """Normalize spelling and missing spaces inside non-code/non-URL prose."""
    if not segment:
        return segment

    text = segment
    for pattern, repl in _MISSING_SPACE_RULES:
        text = pattern.sub(repl, text)

    def _fix_word(match: re.Match[str]) -> str:
        word = match.group(1)
        lower = word.lower()
        if lower in _TYPO_MAP:
            return _TYPO_MAP[lower]
        if len(lower) >= 6 and lower not in _FUZZY_DOMAIN_VOCAB:
            # High threshold (0.85) prevents false positives while catching close 1-char slips
            hits = difflib.get_close_matches(lower, _FUZZY_DOMAIN_VOCAB, n=1, cutoff=0.85)
            if hits:
                return hits[0]
        return word

    return _WORD_RE.sub(_fix_word, text)


def normalize_user_query(text: str) -> str:
    """Correct common spelling/spacing/STT typos while preserving code, URLs, and paths."""
    if not text or not isinstance(text, str):
        return ""

    out: list[str] = []
    pos = 0
    for match in _PROTECTED_SPAN_RE.finditer(text):
        start, end = match.span()
        if start > pos:
            out.append(_normalize_prose_segment(text[pos:start]))
        out.append(match.group(0))
        pos = end

    if pos < len(text):
        out.append(_normalize_prose_segment(text[pos:]))

    normalized = "".join(out)
    # Collapse accidental multiple spaces while preserving newlines
    normalized = re.sub(r"[ \t]{2,}", " ", normalized)
    return normalized


def normalize_query_with_info(text: str) -> tuple[str, bool]:
    """Return ``(normalized_text, was_changed)``."""
    normalized = normalize_user_query(text)
    return normalized, normalized != (text or "")


__all__ = ["normalize_query_with_info", "normalize_user_query"]
