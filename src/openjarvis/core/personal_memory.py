"""Persistent cross-chat long-term memory and searchable transcript store.

Backed by ``~/.openjarvis/long_term_memory.json`` (via ``get_config_dir()``),
designed to extract health notes, personal details, preferences, projects, and
concise per-chat summaries asynchronously with zero LLM overhead and recall
relevant context within strict token/character budgets (<= 1,100 chars for
``num_ctx=4096`` safety).
"""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("openjarvis.personal_memory")

_MEMORY_LOCK = threading.RLock()
_MAX_FACTS = 250
_MAX_TRANSCRIPTS = 250
DEFAULT_RECALL_MAX_CHARS = 1100

_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "after",
        "ago",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "before",
        "but",
        "by",
        "can",
        "chat",
        "days",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "hello",
        "her",
        "here",
        "hey",
        "hi",
        "his",
        "how",
        "i",
        "in",
        "is",
        "it",
        "know",
        "last",
        "me",
        "mentioned",
        "my",
        "of",
        "ok",
        "okay",
        "on",
        "or",
        "please",
        "remember",
        "reply",
        "said",
        "she",
        "so",
        "some",
        "tell",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "they",
        "this",
        "time",
        "to",
        "told",
        "up",
        "us",
        "was",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "you",
        "your",
    }
)

_BROAD_RECALL_PATTERNS = (
    re.compile(r"\bwhat\s+do\s+you\s+know\s+about\s+me\b", re.IGNORECASE),
    re.compile(r"\btell\s+me\s+(?:everything\s+)?about\s+myself\b", re.IGNORECASE),
    re.compile(r"\bwhat\s+(?:all\s+)?do\s+you\s+remember(?:\s+about\s+me)?\b", re.IGNORECASE),
    re.compile(r"\bwho\s+am\s+i\b", re.IGNORECASE),
    re.compile(r"\bsummarize\s+(?:my|our)\s+(?:memories|history|chats?)\b", re.IGNORECASE),
    re.compile(r"(?:எனக்கு|என்னை)\s*பற்றி\s*என்ன\s*தெரியும்"),
)

_TARGETED_RECALL_HINTS = (
    re.compile(r"\bdo\s+you\s+remember\b", re.IGNORECASE),
    re.compile(r"\bdid\s+i\s+(?:tell|mention|say)\b", re.IGNORECASE),
    re.compile(r"\bsome\s+days\s+ago\b|\bearlier\s+chat\b|\blast\s+time\b|\bpreviously\b", re.IGNORECASE),
    re.compile(r"நினைவு\s*(?:இருக்கா|உண்டா)"),
)

_HEALTH_TERMS_RE = re.compile(
    r"\b(?:back\s+pain|neck\s+pain|shoulder\s+pain|knee\s+pain|leg\s+pain|chest\s+pain|"
    r"stomach\s+pain|tooth\s+pain|ear\s+pain|headache|migraine|fever|cold|cough|"
    r"pain|ache|hurts|hurting|sore|cramps|injury|sprain|tired|exhausted|fatigue|"
    r"stressed|anxious|insomnia|doctor|medicine|tablet|hospital)\b|"
    r"(?:வலி|முதுகு\s*வலி|தலைவலி|காய்ச்சல்|சோர்வு|டயர்டு)",
    re.IGNORECASE,
)

_EXTRACTION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "health",
        re.compile(
            r"(?:\b(?:i\s+(?:have|had|got|'ve\s+got|am\s+having|feel|experience|suffer\s+from)|my\s+[a-z\s]{1,24}\s+(?:hurts|aches|is\s+paining))\b[^.!?\n]{2,100})",
            re.IGNORECASE,
        ),
    ),
    (
        "preference",
        re.compile(
            r"(?:\b(?:i\s+(?:really\s+)?(?:like|love|prefer|enjoy|hate|dislike|always\s+use)|my\s+favorite\s+[a-z\s]{1,25}\s+is)\b[^.!?\n]{2,90})",
            re.IGNORECASE,
        ),
    ),
    (
        "project",
        re.compile(
            r"(?:\b(?:i\s*(?:am|'m)\s+(?:working\s+on|building|creating|developing|studying|preparing\s+for|learning)|my\s+(?:project|app|startup|thesis|assignment)\s+(?:is|focuses))\b[^.!?\n]{2,100})",
            re.IGNORECASE,
        ),
    ),
    (
        "personal",
        re.compile(
            r"(?:\b(?:my\s+name\s+is|i\s+live\s+in|i\s*(?:am|'m)\s+from|i\s+work\s+(?:at|as|in)|my\s+(?:laptop|pc|system|gpu|phone)\s+is|i\s+have\s+an?\s+(?:rtx|intel|amd))\b[^.!?\n]{2,90})",
            re.IGNORECASE,
        ),
    ),
    (
        "personal",
        re.compile(
            r"(?:\b(?:remember\s+(?:that|this)|don'?t\s+forget(?:\s+that)?|please\s+note(?:\s+that)?)\b\s*[:,-]?\s*([^.!?\n]{3,110}))",
            re.IGNORECASE,
        ),
    ),
)


def get_long_term_memory_path(store_path: str | Path | None = None) -> Path:
    """Resolve the persistent long-term memory JSON path."""
    if store_path is not None:
        return Path(store_path).expanduser()
    from openjarvis.core.paths import get_config_dir

    return get_config_dir() / "long_term_memory.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _short_date(iso_str: str | None) -> str:
    if not iso_str:
        return "recent"
    return iso_str[:10]


def _tokenize(text: str) -> list[str]:
    raw_tokens = re.findall(r"[a-zA-Z0-9\u0B80-\u0BFF]+", (text or "").lower())
    return [t for t in raw_tokens if len(t) >= 2 and t not in _STOPWORDS]


def _load_store(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"version": 1, "facts": [], "transcripts": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            facts = data.get("facts")
            transcripts = data.get("transcripts")
            return {
                "version": 1,
                "facts": list(facts) if isinstance(facts, list) else [],
                "transcripts": list(transcripts) if isinstance(transcripts, list) else [],
            }
    except Exception as exc:
        logger.warning("Failed reading %s (%s); starting fresh store", path, exc)
    return {"version": 1, "facts": [], "transcripts": []}


def _save_store(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".ltm_", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except Exception:
                pass
        raise


def _clean_fact_clause(raw: str) -> str:
    text = re.sub(r"\s+", " ", (raw or "").strip(" \t\r\n.,;:-"))
    if len(text) > 140:
        text = text[:137].rstrip() + "..."
    return text


def extract_facts_from_exchange(
    user_text: str,
    assistant_text: str = "",
    *,
    chat_id: str | None = None,
    mode: str = "work",
) -> list[dict[str, Any]]:
    """Extract structured durable facts from a completed exchange without LLM calls."""
    user_clean = re.sub(r"\s+", " ", (user_text or "").strip())
    if not user_clean:
        return []

    # Ignore pure recall questions so asking "do you remember X?" does not overwrite X.
    if any(p.search(user_clean) for p in _BROAD_RECALL_PATTERNS) or any(
        p.search(user_clean) for p in _TARGETED_RECALL_HINTS
    ):
        if len(user_clean.split()) <= 16 and "?" in user_clean:
            return []

    now = _now_iso()
    candidates: list[tuple[str, str]] = []
    seen_norm: set[str] = set()

    for category, pattern in _EXTRACTION_RULES:
        for match in pattern.finditer(user_clean):
            clause = match.group(match.lastindex or 0)
            cleaned = _clean_fact_clause(clause)
            if len(cleaned) < 4:
                continue
            # Require at least one health/symptom keyword for the broad "i have..." rule
            if category == "health" and not _HEALTH_TERMS_RE.search(cleaned):
                # Re-classify general "I have X" into personal only if meaningful (e.g. hardware)
                if re.search(r"\b(?:laptop|pc|rtx|ram|cpu|dog|cat|car|bike|meeting|exam)\b", cleaned, re.IGNORECASE):
                    cat = "personal"
                else:
                    continue
            else:
                cat = category
            key = cleaned.lower()
            if key not in seen_norm:
                seen_norm.add(key)
                candidates.append((cat, cleaned))

    if not candidates and _HEALTH_TERMS_RE.search(user_clean):
        cleaned = _clean_fact_clause(user_clean)
        if cleaned:
            candidates.append(("health", cleaned))

    facts: list[dict[str, Any]] = []
    for category, fact_text in candidates:
        facts.append(
            {
                "id": f"mem_{uuid.uuid4().hex[:10]}",
                "category": category,
                "fact": fact_text,
                "keywords": sorted(set(_tokenize(fact_text)))[:16],
                "chat_id": chat_id or "",
                "mode": (mode or "work").strip().lower(),
                "created_at": now,
                "updated_at": now,
            }
        )
    return facts


def _summarize_exchange(user_text: str, assistant_text: str) -> str:
    u = re.sub(r"\s+", " ", (user_text or "").strip())
    a = re.sub(r"\s+", " ", (assistant_text or "").strip())
    if len(u) > 95:
        u = u[:92].rstrip() + "..."
    if len(a) > 95:
        a = a[:92].rstrip() + "..."
    if a:
        return f'User: "{u}" -> Assistant: "{a}"'
    return f'User: "{u}"'


def record_exchange(
    user_text: str,
    assistant_text: str,
    *,
    chat_id: str | None = None,
    mode: str = "work",
    store_path: str | Path | None = None,
) -> dict[str, Any]:
    """Persist extracted facts and searchable transcript summary synchronously."""
    user_clean = (user_text or "").strip()
    if not user_clean:
        return {"facts_added": 0, "transcript_saved": False}

    path = get_long_term_memory_path(store_path)
    extracted = extract_facts_from_exchange(
        user_clean,
        assistant_text,
        chat_id=chat_id,
        mode=mode,
    )
    # Skip trivial 1-word utterances with no durable facts so memory stays clean
    if not extracted and len(_tokenize(user_clean)) < 2 and len(user_clean) < 12:
        return {"facts_added": 0, "transcript_saved": False}
    now = _now_iso()
    transcript_entry = {
        "id": f"trn_{uuid.uuid4().hex[:10]}",
        "chat_id": chat_id or "",
        "mode": (mode or "work").strip().lower(),
        "timestamp": now,
        "user": user_clean[:400],
        "assistant": (assistant_text or "").strip()[:400],
        "summary": _summarize_exchange(user_clean, assistant_text),
        "keywords": sorted(set(_tokenize(user_clean)))[:20],
    }

    with _MEMORY_LOCK:
        store = _load_store(path)
        facts: list[dict[str, Any]] = store["facts"]
        added = 0
        for item in extracted:
            new_norm = item["fact"].lower()
            matched_existing = None
            for existing in facts:
                ex_norm = str(existing.get("fact", "")).lower()
                if not ex_norm:
                    continue
                if new_norm == ex_norm or new_norm in ex_norm or ex_norm in new_norm:
                    matched_existing = existing
                    break
                if difflib.SequenceMatcher(None, new_norm, ex_norm).ratio() >= 0.86:
                    matched_existing = existing
                    break
            if matched_existing is not None:
                if len(item["fact"]) > len(str(matched_existing.get("fact", ""))):
                    matched_existing["fact"] = item["fact"]
                matched_existing["updated_at"] = now
                matched_existing["keywords"] = sorted(
                    set(matched_existing.get("keywords", [])) | set(item["keywords"])
                )[:16]
                if chat_id:
                    matched_existing["chat_id"] = chat_id
            else:
                facts.append(item)
                added += 1

        if len(facts) > _MAX_FACTS:
            facts[:] = facts[-_MAX_FACTS:]

        transcripts: list[dict[str, Any]] = store["transcripts"]
        transcripts.append(transcript_entry)
        if len(transcripts) > _MAX_TRANSCRIPTS:
            transcripts[:] = transcripts[-_MAX_TRANSCRIPTS:]

        _save_store(path, store)

    return {"facts_added": added, "transcript_saved": True}


def record_exchange_async(
    user_text: str,
    assistant_text: str,
    *,
    chat_id: str | None = None,
    mode: str = "work",
    store_path: str | Path | None = None,
) -> None:
    """Record exchange facts & summary in a non-blocking daemon thread."""
    if not (user_text or "").strip():
        return

    def _worker() -> None:
        try:
            record_exchange(
                user_text,
                assistant_text,
                chat_id=chat_id,
                mode=mode,
                store_path=store_path,
            )
        except Exception as exc:
            logger.debug("Background personal_memory write skipped: %s", exc)

    t = threading.Thread(target=_worker, name="openjarvis-ltm-write", daemon=True)
    t.start()


def _score_text(query_tokens: list[str], raw_query_lower: str, text: str, keywords: list[str]) -> float:
    if not text:
        return 0.0
    haystack = text.lower()
    cand_tokens = set(_tokenize(text)) | {str(k).lower() for k in (keywords or [])}
    score = 0.0
    for qt in query_tokens:
        if qt in cand_tokens or qt in haystack:
            score += 2.0
            continue
        for ct in cand_tokens:
            if difflib.SequenceMatcher(None, qt, ct).ratio() >= 0.8:
                score += 1.2
                break
    # Small phrase match bonus
    for qt in query_tokens:
        if len(qt) >= 4 and qt in raw_query_lower and qt in haystack:
            score += 0.5
    return score


def recall_relevant_memories(
    query: str,
    *,
    max_chars: int = DEFAULT_RECALL_MAX_CHARS,
    store_path: str | Path | None = None,
) -> str:
    """Query saved facts & past chat transcripts and format a concise <=1100-char block."""
    budget = min(int(max_chars or DEFAULT_RECALL_MAX_CHARS), DEFAULT_RECALL_MAX_CHARS)
    path = get_long_term_memory_path(store_path)
    with _MEMORY_LOCK:
        store = _load_store(path)
        facts = list(store.get("facts", []))
        transcripts = list(store.get("transcripts", []))

    if not facts and not transcripts:
        return ""

    q_clean = (query or "").strip()
    q_lower = q_clean.lower()
    q_tokens = _tokenize(q_clean)
    is_broad = any(p.search(q_clean) for p in _BROAD_RECALL_PATTERNS)
    is_targeted_recall = any(p.search(q_clean) for p in _TARGETED_RECALL_HINTS)

    selected_facts: list[dict[str, Any]] = []
    if is_broad:
        selected_facts = list(reversed(facts[-8:]))
    elif q_tokens:
        scored_facts: list[tuple[float, int, dict[str, Any]]] = []
        for idx, f in enumerate(facts):
            s = _score_text(
                q_tokens,
                q_lower,
                str(f.get("fact", "")),
                list(f.get("keywords", [])),
            )
            if s > 0:
                scored_facts.append((s + (idx * 0.001), idx, f))
        scored_facts.sort(key=lambda item: item[0], reverse=True)
        selected_facts = [item[2] for item in scored_facts[:6]]
    if not selected_facts and is_targeted_recall and facts:
        selected_facts = list(reversed(facts[-5:]))

    selected_transcripts: list[dict[str, Any]] = []
    if q_tokens:
        min_trn_score = 1.5 if (is_broad or is_targeted_recall or selected_facts) else 2.8
        scored_trn: list[tuple[float, int, dict[str, Any]]] = []
        for idx, t in enumerate(transcripts):
            combined = f"{t.get('user', '')} {t.get('assistant', '')}"
            s = _score_text(q_tokens, q_lower, combined, list(t.get("keywords", [])))
            if s >= min_trn_score:
                scored_trn.append((s + (idx * 0.001), idx, t))
        scored_trn.sort(key=lambda item: item[0], reverse=True)
        selected_transcripts = [item[2] for item in scored_trn[:4]]
    if not selected_transcripts and (is_broad or is_targeted_recall) and transcripts:
        selected_transcripts = list(reversed(transcripts[-3:]))

    if not selected_facts and not selected_transcripts:
        return ""

    lines: list[str] = ["[Persistent Cross-Chat Memory]"]
    if selected_facts:
        lines.append("Known user details & notes:")
        for f in selected_facts:
            date_str = _short_date(str(f.get("updated_at") or f.get("created_at") or ""))
            cat = str(f.get("category") or "note")
            line = f"- [{date_str}] ({cat}) {f.get('fact', '')}"
            if sum(len(x) + 1 for x in lines) + len(line) > budget:
                break
            lines.append(line)

    if selected_transcripts and sum(len(x) + 1 for x in lines) + 40 < budget:
        lines.append("Relevant past chat excerpts:")
        for t in selected_transcripts:
            date_str = _short_date(str(t.get("timestamp") or ""))
            summary = str(t.get("summary") or t.get("user") or "")
            line = f"- [{date_str}] {summary}"
            if sum(len(x) + 1 for x in lines) + len(line) > budget:
                break
            lines.append(line)

    if len(lines) <= 1:
        return ""
    result = "\n".join(lines)
    if len(result) > budget:
        result = result[: budget - 3].rstrip() + "..."
    return result


def list_memories(
    limit: int = 100,
    *,
    store_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return saved long-term facts and recent per-chat summaries newest-first."""
    path = get_long_term_memory_path(store_path)
    with _MEMORY_LOCK:
        store = _load_store(path)
        facts = list(reversed(store.get("facts", [])))[: max(1, limit)]
        transcripts = list(reversed(store.get("transcripts", [])))[: max(1, limit)]
    return {
        "facts": facts,
        "transcripts": transcripts,
        "total_facts": len(store.get("facts", [])),
        "total_transcripts": len(store.get("transcripts", [])),
        "store_path": str(path),
    }


def delete_memory(
    item_id: str,
    *,
    store_path: str | Path | None = None,
) -> bool:
    """Delete a saved fact or transcript entry by ID (or 'all' to clear)."""
    target = (item_id or "").strip()
    if not target:
        return False
    path = get_long_term_memory_path(store_path)
    with _MEMORY_LOCK:
        store = _load_store(path)
        if target.lower() == "all":
            had_any = bool(store["facts"] or store["transcripts"])
            store["facts"] = []
            store["transcripts"] = []
            _save_store(path, store)
            return had_any

        orig_f = len(store["facts"])
        orig_t = len(store["transcripts"])
        store["facts"] = [f for f in store["facts"] if f.get("id") != target]
        store["transcripts"] = [t for t in store["transcripts"] if t.get("id") != target]
        removed = (len(store["facts"]) < orig_f) or (len(store["transcripts"]) < orig_t)
        if removed:
            _save_store(path, store)
        return removed


__all__ = [
    "DEFAULT_RECALL_MAX_CHARS",
    "delete_memory",
    "extract_facts_from_exchange",
    "get_long_term_memory_path",
    "list_memories",
    "recall_relevant_memories",
    "record_exchange",
    "record_exchange_async",
]
