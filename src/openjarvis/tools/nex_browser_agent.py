"""Lightweight Liquidity-N2.5 closed-loop Chrome web agent.

Uses Playwright attached to the system Google Chrome (``channel='chrome'``) with
an isolated profile directory and Intel UHD D3D11 rendering so it adds zero
Chromium binary bloat and consumes zero RTX 4050 VRAM. Implements normalized
0-1000 spatial grounding, token-capped DOM distillation, and Act -> Observe ->
Verify -> Self-Correct closed-loop execution.
"""

from __future__ import annotations

import atexit
import concurrent.futures
import hashlib
import logging
import os
import queue
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote_plus, urlparse

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

VIEWPORT_WIDTH = 1280
VIEWPORT_HEIGHT = 720
MAX_DISTILLED_ELEMENTS = 35
MAX_DISTILLED_CHARS = 2400  # <= 2,400 chars (~600-700 tokens max, safe for multi-step num_ctx=4096)
MAX_CLOSED_LOOP_ATTEMPTS = 3
IDLE_CLOSE_SECONDS = 60.0

_CHROME_ARGS: Tuple[str, ...] = (
    "--use-angle=d3d11",
    "--disable-gpu-sandbox",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-features=TranslateUI",
)

_SENSITIVE_ACTION_PATTERN = re.compile(
    r"\b(password|passcode|pin\b|credit\s*card|card\s*number|cvv|cvc|"
    r"ssn|social\s*security|checkout|pay\s*now|buy\s*now|place\s*order|"
    r"submit\s*payment|complete\s*purchase|sign\s*in|log\s*in)\b",
    re.IGNORECASE,
)

# Runs inside the active page to collect visible interactive controls and stamp data-nex-id
_DOM_EXTRACT_JS = """() => {
  const vw = window.innerWidth || 1280;
  const vh = window.innerHeight || 720;
  const selector = [
    'input:not([type="hidden"])',
    'button',
    'a[href]',
    'select',
    'textarea',
    '[role="button"]',
    '[role="link"]',
    '[role="searchbox"]',
    '[role="combobox"]'
  ].join(',');

  // Clear previous stamps
  document.querySelectorAll('[data-nex-id]').forEach(el => el.removeAttribute('data-nex-id'));

  const nodes = Array.from(document.querySelectorAll(selector));
  const elements = [];
  let nextId = 1;

  for (const el of nodes) {
    if (elements.length >= 80) break;
    const rect = el.getBoundingClientRect();
    if (!rect || rect.width < 4 || rect.height < 4) continue;
    if (rect.bottom < 0 || rect.top > vh || rect.right < 0 || rect.left > vw) continue;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') continue;

    const id = nextId++;
    el.setAttribute('data-nex-id', String(id));
    const tag = el.tagName.toLowerCase();
    const inputType = (el.getAttribute('type') || '').toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    const rawLabel = (
      el.innerText ||
      el.getAttribute('aria-label') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('title') ||
      el.value ||
      el.getAttribute('name') ||
      ''
    ).replace(/\\s+/g, ' ').trim();
    const href = tag === 'a' ? (el.getAttribute('href') || '') : '';
    elements.push({
      id,
      tag,
      type: inputType,
      role,
      label: rawLabel.slice(0, 80),
      href: href.slice(0, 120),
      left: rect.left,
      top: rect.top,
      width: rect.width,
      height: rect.height
    });
  }

  const rawText = (document.body && document.body.innerText ? document.body.innerText : '')
    .replace(/[ \\t]+/g, ' ')
    .replace(/\\n{3,}/g, '\\n\\n')
    .trim();

  return {
    url: window.location.href,
    title: document.title || '',
    viewport_w: vw,
    viewport_h: vh,
    elements,
    page_text: rawText.slice(0, 28000),
    scroll_y: Math.round(window.scrollY || 0)
  };
}"""


def get_chrome_profile_dir() -> Path:
    """Return the isolated Chrome automation profile directory."""
    profile_dir = Path.home() / ".openjarvis" / "chrome_agent_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    return profile_dir


def estimate_tokens(text: str) -> int:
    """Conservative token count estimate (~3.5 chars/token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def normalize_point_to_1000(
    px: float,
    py: float,
    width: float = VIEWPORT_WIDTH,
    height: float = VIEWPORT_HEIGHT,
) -> Tuple[int, int]:
    """Normalize viewport pixel coordinates onto a 0-1000 spatial grid."""
    w = max(1.0, float(width))
    h = max(1.0, float(height))
    nx = max(0, min(1000, int(round((float(px) / w) * 1000.0))))
    ny = max(0, min(1000, int(round((float(py) / h) * 1000.0))))
    return nx, ny


def denormalize_1000_to_viewport(
    x_1000: float,
    y_1000: float,
    width: float = VIEWPORT_WIDTH,
    height: float = VIEWPORT_HEIGHT,
) -> Tuple[float, float]:
    """Convert normalized 0-1000 coordinates back to viewport pixel coordinates."""
    nx = max(0.0, min(1000.0, float(x_1000)))
    ny = max(0.0, min(1000.0, float(y_1000)))
    w = max(1.0, float(width))
    h = max(1.0, float(height))
    return round((nx / 1000.0) * w, 1), round((ny / 1000.0) * h, 1)


_NON_SITE_TOKENS: frozenset[str] = frozenset(
    {
        "the",
        "a",
        "an",
        "my",
        "this",
        "that",
        "web",
        "internet",
        "online",
        "chrome",
        "browser",
        "google",
        "local",
        "file",
        "files",
        "folder",
        "page",
        "site",
        "website",
        "homepage",
        "webpage",
        "url",
        "link",
        "app",
        "window",
        "tab",
        "search",
        "latest",
        "data",
        "news",
    }
)

_QUERY_STOPWORDS: frozenset[str] = frozenset(
    {
        "open",
        "visit",
        "check",
        "show",
        "tell",
        "say",
        "what",
        "is",
        "are",
        "the",
        "a",
        "an",
        "and",
        "or",
        "there",
        "visible",
        "latest",
        "current",
        "data",
        "page",
        "site",
        "website",
        "homepage",
        "chrome",
        "browser",
        "using",
        "for",
        "with",
        "from",
        "on",
        "in",
        "to",
        "of",
        "please",
        "summarize",
        "find",
        "get",
        "me",
        "my",
    }
)

_KEYWORD_ALIASES: Dict[str, Tuple[str, ...]] = {
    "eth": ("ethereum",),
    "ethereum": ("eth",),
    "btc": ("bitcoin",),
    "bitcoin": ("btc",),
    "sol": ("solana",),
}


def resolve_named_site_url(task: str) -> Optional[str]:
    """Resolve explicit domains or named site mentions (e.g. 'coinglass website') to https:// URLs."""
    if not task or not isinstance(task, str):
        return None
    text = task.strip()
    if not text:
        return None

    # 1. Explicit http(s):// or www. URL anywhere in the task
    url_match = re.search(r"(https?://[^\s'\"<>]+|www\.[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+[^\s'\"<>]*)", text, re.IGNORECASE)
    if url_match:
        return validate_browser_url(url_match.group(1).rstrip(".,);"))

    # 2. Explicit bare domain like coinglass.com, python.org, tradingview.com
    domain_match = re.search(
        r"\b([a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.(?:com|org|net|io|ai|dev|co|info|edu|gov)(?:/[^\s'\"<>]*)?)\b",
        text,
        re.IGNORECASE,
    )
    if domain_match:
        return validate_browser_url(domain_match.group(1).rstrip(".,);"))

    # 3. '<sitename> website/site/homepage/dashboard'
    site_noun = re.search(
        r"\b([a-zA-Z][a-zA-Z0-9-]{1,40})\s+(?:website|site|web\s*page|homepage|portal|dashboard)\b",
        text,
        re.IGNORECASE,
    )
    if site_noun:
        name = site_noun.group(1).lower()
        if name not in _NON_SITE_TOKENS:
            return f"https://www.{name}.com"

    # 4. 'open/visit/check/go to <sitename>' before 'and/for/to' or end
    verb_site = re.search(
        r"\b(?:open|visit|go\s+to|browse|load)\s+(?:the\s+)?([a-zA-Z][a-zA-Z0-9-]{2,40})(?:\s+(?:and|for|to)\b|[,.!?\s]*$)",
        text,
        re.IGNORECASE,
    )
    if verb_site:
        name = verb_site.group(1).lower()
        if name not in _NON_SITE_TOKENS:
            return f"https://www.{name}.com"

    return None


def extract_query_keywords(task: str) -> List[str]:
    """Extract informative keywords (plus crypto/domain aliases) from a browse task."""
    tokens = re.findall(r"[a-zA-Z0-9]+", (task or "").lower())
    keywords: List[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if len(tok) < 2 or tok in _QUERY_STOPWORDS:
            continue
        for candidate in (tok, *_KEYWORD_ALIASES.get(tok, ())):
            if candidate not in seen:
                seen.add(candidate)
                keywords.append(candidate)
    return keywords[:12]


def extract_keyword_prioritized_text(
    page_text: str,
    keywords: Sequence[str],
    max_chars: int,
) -> str:
    """Prioritize visible rows/blocks matching query keywords or metrics within *max_chars*."""
    raw = (page_text or "").strip()
    if not raw:
        return ""

    norm_keys = [k.strip().lower() for k in keywords if k and k.strip()]
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
    lines = [ln for ln in lines if ln]

    if not norm_keys or len(lines) <= 1:
        compact = re.sub(r"\s+", " ", raw).strip()
        return compact[:max_chars] + ("..." if len(compact) > max_chars else "")

    metric_pattern = re.compile(r"([$€£]\s*\d|\d+(?:\.\d+)?%|\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b)")
    priority_blocks: List[str] = []
    seen_idx: set[int] = set()

    for idx, line in enumerate(lines):
        low = line.lower()
        if any(k in low for k in norm_keys):
            # Include keyword line plus up to 7 adjacent cells (price, 24h%, volume, OI, liq)
            start = max(0, idx - 1)
            end = min(len(lines), idx + 8)
            chunk_parts: List[str] = []
            for j in range(start, end):
                if j in seen_idx:
                    continue
                if (
                    j == idx
                    or (j > idx and metric_pattern.search(lines[j]))
                    or any(k in lines[j].lower() for k in norm_keys)
                ):
                    seen_idx.add(j)
                    chunk_parts.append(lines[j])
            if chunk_parts:
                priority_blocks.append(" | ".join(chunk_parts))

    # Build output cleanly inside max_chars: PRIORITY_DATA first, then general visible summary
    parts: List[str] = []
    used = 0
    if priority_blocks:
        parts.append("PRIORITY_MATCHES:")
        used += len("PRIORITY_MATCHES:\n")
        max_priority = int(max_chars * 0.72)
        for blk in priority_blocks:
            entry = f"- {blk[:240]}"
            if used + len(entry) + 1 > max_priority:
                break
            parts.append(entry)
            used += len(entry) + 1

    remaining = max_chars - used - 24
    if remaining > 120:
        other_lines = [ln for i, ln in enumerate(lines) if i not in seen_idx]
        overview = re.sub(r"\s+", " ", " ".join(other_lines)).strip()
        if overview:
            parts.append("PAGE_OVERVIEW: " + overview[:remaining])

    result = "\n".join(parts).strip()
    if not result:
        compact = re.sub(r"\s+", " ", raw).strip()
        result = compact[:max_chars]
    if len(result) > max_chars:
        result = result[: max_chars - 3].rstrip() + "..."
    return result


def validate_browser_url(url: str) -> str:
    """Validate and normalize URLs, blocking file:// and unsafe local schemes."""
    if not url or not isinstance(url, str) or not url.strip():
        raise ValueError("URL must not be empty.")
    cleaned = url.strip()
    lowered = cleaned.lower()

    # Explicitly block file://, chrome://, javascript:, data:, and Windows drive paths
    blocked_prefixes = (
        "file:",
        "chrome:",
        "edge:",
        "about:",
        "javascript:",
        "data:",
        "vbscript:",
        "ms-",
    )
    if lowered.startswith(blocked_prefixes):
        raise ValueError(f"Safety guardrail blocked restricted URL scheme: {cleaned!r}")
    if re.match(r"^[a-zA-Z]:[\\/]", cleaned) or cleaned.startswith("\\\\"):
        raise ValueError(f"Safety guardrail blocked local filesystem path as URL: {cleaned!r}")

    if "://" not in cleaned:
        cleaned = f"https://{cleaned}"

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid or unsupported web URL: {cleaned!r}")
    return cleaned


def is_sensitive_browser_action(label_or_text: str, input_type: str = "") -> bool:
    """Detect credential or payment interactions requiring explicit user confirmation."""
    if (input_type or "").strip().lower() == "password":
        return True
    return bool(_SENSITIVE_ACTION_PATTERN.search(label_or_text or ""))


@dataclass(slots=True)
class DistilledElement:
    """Interactive element normalized onto a 0-1000 spatial grid."""

    id: int
    tag: str
    input_type: str
    role: str
    label: str
    x_1000: int
    y_1000: int
    href: str = ""


@dataclass(slots=True)
class DistilledSnapshot:
    """Token-bounded page observation combining summary text and spatial elements."""

    url: str
    title: str
    viewport_w: int
    viewport_h: int
    elements: List[DistilledElement] = field(default_factory=list)
    summary_text: str = ""
    rendered: str = ""
    estimated_tokens: int = 0
    scroll_y: int = 0
    fingerprint: str = ""


def distill_dom_snapshot(
    raw_elements: Sequence[Dict[str, Any]],
    page_text: str,
    url: str,
    title: str,
    *,
    viewport_w: int = VIEWPORT_WIDTH,
    viewport_h: int = VIEWPORT_HEIGHT,
    scroll_y: int = 0,
    max_elements: int = MAX_DISTILLED_ELEMENTS,
    max_chars: int = MAX_DISTILLED_CHARS,
    keywords: Optional[Sequence[str]] = None,
) -> DistilledSnapshot:
    """Build a compact spatial map (<= ~1,800 tokens) for 6 GB VRAM local inference."""
    distilled_elements: List[DistilledElement] = []
    elem_lines: List[str] = []

    for item in raw_elements:
        if len(distilled_elements) >= max_elements:
            break
        left = float(item.get("left", 0.0))
        top = float(item.get("top", 0.0))
        width = float(item.get("width", 0.0))
        height = float(item.get("height", 0.0))
        cx = left + width / 2.0
        cy = top + height / 2.0
        x_1000, y_1000 = normalize_point_to_1000(cx, cy, viewport_w, viewport_h)

        el_id = int(item.get("id", len(distilled_elements) + 1))
        tag = str(item.get("tag", "el")).lower()
        input_type = str(item.get("type", "") or "").lower()
        role = str(item.get("role", "") or "").lower()
        label = re.sub(r"\s+", " ", str(item.get("label", "") or "")).strip()[:60]
        href = str(item.get("href", "") or "").strip()[:80]
        if not label and not href and tag == "a":
            continue

        de = DistilledElement(
            id=el_id,
            tag=tag,
            input_type=input_type,
            role=role,
            label=label,
            x_1000=x_1000,
            y_1000=y_1000,
            href=href,
        )
        distilled_elements.append(de)
        type_suffix = f":{input_type}" if input_type else ""
        label_part = f'"{label}"' if label else f'"{href}"'
        elem_lines.append(f"[{el_id}] <{tag}{type_suffix}> ({x_1000},{y_1000}) {label_part}")

    header = f"PAGE: {title or '(untitled)'}\nURL: {url}\nVIEWPORT_GRID: 0-1000x0-1000"
    elements_block = "ELEMENTS:\n" + ("\n".join(elem_lines) if elem_lines else "(none visible)")

    # Cap total prompt size strictly within max_chars (~1,400-1,700 tokens)
    budget_for_elements = int(max_chars * (0.42 if keywords else 0.55))
    if len(elements_block) > budget_for_elements:
        kept_lines: List[str] = ["ELEMENTS:"]
        running = len("ELEMENTS:")
        trimmed_elements: List[DistilledElement] = []
        for idx, line in enumerate(elem_lines):
            if running + len(line) + 1 > budget_for_elements:
                break
            kept_lines.append(line)
            trimmed_elements.append(distilled_elements[idx])
            running += len(line) + 1
        elements_block = "\n".join(kept_lines)
        distilled_elements = trimmed_elements

    overhead = len(header) + len(elements_block) + len("\nSUMMARY:\n") + 4
    text_budget = max(250, max_chars - overhead)
    if keywords:
        summary_text = extract_keyword_prioritized_text(page_text, keywords, text_budget)
    else:
        clean_text = re.sub(r"\s+", " ", (page_text or "")).strip()
        summary_text = clean_text[:text_budget]
        if len(clean_text) > text_budget:
            summary_text = summary_text.rstrip() + "..."

    rendered = f"{header}\n{elements_block}\nSUMMARY:\n{summary_text}"
    if len(rendered) > max_chars:
        rendered = rendered[: max_chars - 3] + "..."

    fp_raw = f"{url}|{title}|{scroll_y}|{len(distilled_elements)}|{summary_text[:300]}"
    fingerprint = hashlib.sha256(fp_raw.encode("utf-8", errors="replace")).hexdigest()[:16]

    return DistilledSnapshot(
        url=url,
        title=title,
        viewport_w=viewport_w,
        viewport_h=viewport_h,
        elements=distilled_elements,
        summary_text=summary_text,
        rendered=rendered,
        estimated_tokens=estimate_tokens(rendered),
        scroll_y=scroll_y,
        fingerprint=fingerprint,
    )


def compute_snapshot_diff(
    before: DistilledSnapshot,
    after: DistilledSnapshot,
) -> Dict[str, Any]:
    """Compute state changes between pre-action and post-action observations."""
    return {
        "url_changed": before.url != after.url,
        "title_changed": before.title != after.title,
        "scroll_changed": before.scroll_y != after.scroll_y,
        "dom_changed": before.fingerprint != after.fingerprint,
        "changed": (
            before.url != after.url
            or before.title != after.title
            or before.scroll_y != after.scroll_y
            or before.fingerprint != after.fingerprint
        ),
    }


def run_closed_loop_with_retries(
    before: DistilledSnapshot,
    strategies: Sequence[Tuple[str, Callable[[], None]]],
    observe_fn: Callable[[], DistilledSnapshot],
    *,
    expect_change: bool = True,
    max_attempts: int = MAX_CLOSED_LOOP_ATTEMPTS,
) -> Tuple[bool, int, str, DistilledSnapshot, Dict[str, Any]]:
    """Execute Act -> Observe -> Verify -> Self-Correct across up to *max_attempts* strategies."""
    attempts_limit = max(1, min(int(max_attempts), MAX_CLOSED_LOOP_ATTEMPTS))
    last_error = ""
    current_snap = before
    last_diff: Dict[str, Any] = {"changed": False}
    attempts_used = 0

    for idx, (strategy_name, act_fn) in enumerate(strategies[:attempts_limit], start=1):
        attempts_used = idx
        try:
            act_fn()
            current_snap = observe_fn()
            last_diff = compute_snapshot_diff(before, current_snap)
            if not expect_change or last_diff["changed"]:
                return True, attempts_used, strategy_name, current_snap, last_diff
            last_error = f"Strategy '{strategy_name}' completed but page state did not change."
        except Exception as exc:
            last_error = f"Strategy '{strategy_name}' failed: {exc}"
            try:
                current_snap = observe_fn()
            except Exception:
                pass

    return False, attempts_used, last_error or "All fallback attempts exhausted.", current_snap, last_diff


class _ChromeSessionManager:
    """Dedicated single-thread Playwright controller for isolated Google Chrome."""

    def __init__(self, *, idle_timeout: float = IDLE_CLOSE_SECONDS) -> None:
        self._idle_timeout = idle_timeout
        self._queue: queue.Queue[
            Tuple[Callable[[], Any], concurrent.futures.Future[Any]] | None
        ] = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._idle_timer: Optional[threading.Timer] = None

        # Owned exclusively by the Playwright worker thread
        self._pw: Any = None
        self._context: Any = None
        self._page: Any = None
        self._last_snapshot: Optional[DistilledSnapshot] = None

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._worker_loop,
                name="liquidity-chrome-agent",
                daemon=True,
            )
            self._thread.start()

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._close_on_worker()
                return
            fn, fut = item
            try:
                res = fn()
                fut.set_result(res)
            except BaseException as exc:
                fut.set_exception(exc)
            finally:
                self._queue.task_done()

    def _reset_idle_timer(self) -> None:
        with self._lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
            if self._idle_timeout > 0:
                self._idle_timer = threading.Timer(self._idle_timeout, self.close)
                self._idle_timer.daemon = True
                self._idle_timer.start()

    def _cancel_idle_timer(self) -> None:
        with self._lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None

    def run_on_worker(self, fn: Callable[[], Any], timeout: float = 45.0) -> Any:
        self._ensure_worker()
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._queue.put((fn, fut))
        res = fut.result(timeout=timeout)
        self._reset_idle_timer()
        return res

    def _ensure_page_on_worker(self) -> Any:
        if self._page is not None:
            try:
                if not self._page.is_closed():
                    return self._page
            except Exception:
                self._page = None

        from playwright.sync_api import sync_playwright

        if self._pw is None:
            self._pw = sync_playwright().start()

        profile_dir = get_chrome_profile_dir()
        if self._context is None:
            self._context = self._pw.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                channel="chrome",
                headless=False,
                args=list(_CHROME_ARGS),
                viewport={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT},
            )

        pages = self._context.pages
        self._page = pages[0] if pages else self._context.new_page()
        return self._page

    def _observe_on_worker(
        self,
        *,
        settle_seconds: float = 0.25,
        keywords: Optional[Sequence[str]] = None,
    ) -> DistilledSnapshot:
        page = self._ensure_page_on_worker()
        try:
            page.wait_for_load_state("domcontentloaded", timeout=3500)
        except Exception:
            pass
        if settle_seconds > 0:
            time.sleep(settle_seconds)
        raw = page.evaluate(_DOM_EXTRACT_JS)
        snap = distill_dom_snapshot(
            raw.get("elements", []),
            raw.get("page_text", ""),
            raw.get("url", page.url),
            raw.get("title", ""),
            viewport_w=int(raw.get("viewport_w", VIEWPORT_WIDTH)),
            viewport_h=int(raw.get("viewport_h", VIEWPORT_HEIGHT)),
            scroll_y=int(raw.get("scroll_y", 0)),
            keywords=keywords,
        )
        self._last_snapshot = snap
        return snap

    def _close_on_worker(self) -> None:
        self._cancel_idle_timer()
        for obj, method in ((self._context, "close"), (self._pw, "stop")):
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception:
                    pass
        self._page = None
        self._context = None
        self._pw = None
        self._last_snapshot = None

    def close(self) -> None:
        self._cancel_idle_timer()
        with self._lock:
            alive = self._thread is not None and self._thread.is_alive()
        if not alive:
            return
        try:
            fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
            self._queue.put((self._close_on_worker, fut))
            fut.result(timeout=10.0)
        except Exception:
            pass


_chrome_session = _ChromeSessionManager()
atexit.register(_chrome_session.close)


def close_browser_session() -> None:
    """Close the active Chrome automation session cleanly."""
    _chrome_session.close()


def _find_element_by_id(
    snap: Optional[DistilledSnapshot],
    element_id: int,
) -> Optional[DistilledElement]:
    if snap is None:
        return None
    for el in snap.elements:
        if el.id == element_id:
            return el
    return None


def browser_action(
    action: str,
    *,
    url: Optional[str] = None,
    query: Optional[str] = None,
    target: Optional[Any] = None,
    text: Optional[str] = None,
    x: Optional[float] = None,
    y: Optional[float] = None,
    scroll_y: int = 500,
    confirm_sensitive: bool = False,
    wait_js: float = 0.25,
    keywords: Optional[Sequence[str]] = None,
) -> ToolResult:
    """Execute one closed-loop browser action using normalized 0-1000 grounding."""
    act = (action or "").strip().lower()
    valid_actions = {
        "goto",
        "search",
        "click_id",
        "click_xy_1000",
        "type_id",
        "scroll",
        "extract_summary",
        "close",
    }
    if act not in valid_actions:
        return ToolResult(
            tool_name="browser_action",
            content=f"Unsupported browser action {action!r}. Valid: {', '.join(sorted(valid_actions))}.",
            success=False,
        )

    if act == "close":
        close_browser_session()
        return ToolResult(
            tool_name="browser_action",
            content="Closed isolated Chrome automation session cleanly.",
            success=True,
        )

    def _run() -> ToolResult:
        page = _chrome_session._ensure_page_on_worker()

        if act == "goto":
            dest = validate_browser_url(url or (str(target) if target is not None else ""))
            page.goto(dest, wait_until="domcontentloaded", timeout=20000)
            snap = _chrome_session._observe_on_worker(
                settle_seconds=max(0.25, float(wait_js)),
                keywords=keywords,
            )
            return ToolResult(
                tool_name="browser_action",
                content=snap.rendered,
                success=True,
                metadata={"url": snap.url, "title": snap.title, "tokens": snap.estimated_tokens},
            )

        if act == "search":
            q = (query or text or (str(target) if target is not None else "")).strip()
            if not q:
                return ToolResult(
                    tool_name="browser_action",
                    content="Search query is required for action='search'.",
                    success=False,
                )
            search_url = f"https://duckduckgo.com/?q={quote_plus(q)}&ia=web"
            page.goto(search_url, wait_until="domcontentloaded", timeout=20000)
            try:
                page.wait_for_selector(
                    '[data-testid="result-title-a"], .result__a, article[data-testid="result"]',
                    timeout=3500,
                )
            except Exception:
                pass
            snap = _chrome_session._observe_on_worker(
                settle_seconds=max(1.0, float(wait_js)),
                keywords=keywords,
            )
            return ToolResult(
                tool_name="browser_action",
                content=snap.rendered,
                success=True,
                metadata={"url": snap.url, "title": snap.title, "tokens": snap.estimated_tokens},
            )

        if act == "extract_summary":
            snap = _chrome_session._observe_on_worker()
            return ToolResult(
                tool_name="browser_action",
                content=snap.rendered,
                success=True,
                metadata={"url": snap.url, "title": snap.title, "tokens": snap.estimated_tokens},
            )

        if act == "scroll":
            before = _chrome_session._last_snapshot or _chrome_session._observe_on_worker()
            delta = int(scroll_y or 500)
            strategies = [
                ("wheel_scroll", lambda: page.mouse.wheel(0, delta)),
                ("js_scroll", lambda: page.evaluate(f"window.scrollBy(0, {delta})")),
            ]
            ok, attempts, detail, snap, diff = run_closed_loop_with_retries(
                before,
                strategies,
                _chrome_session._observe_on_worker,
                expect_change=False,
            )
            return ToolResult(
                tool_name="browser_action",
                content=f"[Scrolled by {delta}px | attempts={attempts} ({detail})]\n{snap.rendered}",
                success=ok,
                metadata={"attempts": attempts, "diff": diff, "url": snap.url},
            )

        if act == "click_id":
            if target is None:
                return ToolResult(tool_name="browser_action", content="Element 'target' ID is required.", success=False)
            el_id = int(target)
            before = _chrome_session._last_snapshot or _chrome_session._observe_on_worker()
            el = _find_element_by_id(before, el_id)
            if el is None:
                return ToolResult(
                    tool_name="browser_action",
                    content=f"Element [{el_id}] not found in current viewport.",
                    success=False,
                )
            if is_sensitive_browser_action(el.label, el.input_type) and not confirm_sensitive:
                return ToolResult(
                    tool_name="browser_action",
                    content=(
                        f"Safety guardrail blocked clicking credential/payment element [{el_id}] "
                        f"({el.label!r}) without explicit user confirmation (confirm_sensitive=True)."
                    ),
                    success=False,
                )

            vx, vy = denormalize_1000_to_viewport(el.x_1000, el.y_1000, before.viewport_w, before.viewport_h)
            loc = page.locator(f'[data-nex-id="{el_id}"]').first
            strategies = [
                ("locator_click", lambda: loc.click(timeout=3000)),
                ("js_click", lambda: loc.evaluate("node => node.click()")),
                ("xy_1000_click", lambda: page.mouse.click(vx, vy)),
            ]
            ok, attempts, detail, snap, diff = run_closed_loop_with_retries(
                before,
                strategies,
                _chrome_session._observe_on_worker,
                expect_change=True,
            )
            return ToolResult(
                tool_name="browser_action",
                content=f"[click_id={el_id} | verified={ok} attempts={attempts} ({detail})]\n{snap.rendered}",
                success=ok,
                metadata={"attempts": attempts, "diff": diff, "url": snap.url},
            )

        if act == "click_xy_1000":
            if x is None or y is None:
                return ToolResult(tool_name="browser_action", content="Both x and y (0-1000) are required.", success=False)
            before = _chrome_session._last_snapshot or _chrome_session._observe_on_worker()
            vx, vy = denormalize_1000_to_viewport(x, y, before.viewport_w, before.viewport_h)
            strategies = [
                ("mouse_click", lambda: page.mouse.click(vx, vy)),
                ("mouse_dblclick", lambda: page.mouse.dblclick(vx, vy)),
            ]
            ok, attempts, detail, snap, diff = run_closed_loop_with_retries(
                before,
                strategies,
                _chrome_session._observe_on_worker,
                expect_change=False,
            )
            return ToolResult(
                tool_name="browser_action",
                content=f"[click_xy_1000=({int(x)},{int(y)}) -> ({vx},{vy})px]\n{snap.rendered}",
                success=ok,
                metadata={"attempts": attempts, "diff": diff, "url": snap.url},
            )

        # act == "type_id"
        if target is None or text is None:
            return ToolResult(
                tool_name="browser_action",
                content="Parameters 'target' (element ID) and 'text' are required for type_id.",
                success=False,
            )
        el_id = int(target)
        before = _chrome_session._last_snapshot or _chrome_session._observe_on_worker()
        el = _find_element_by_id(before, el_id)
        if el is None:
            return ToolResult(
                tool_name="browser_action",
                content=f"Input element [{el_id}] not found in current viewport.",
                success=False,
            )
        if (is_sensitive_browser_action(el.label, el.input_type) or is_sensitive_browser_action(text)) and not confirm_sensitive:
            return ToolResult(
                tool_name="browser_action",
                content=(
                    f"Safety guardrail blocked typing into credential/payment input [{el_id}] "
                    "without explicit user confirmation (confirm_sensitive=True)."
                ),
                success=False,
            )

        vx, vy = denormalize_1000_to_viewport(el.x_1000, el.y_1000, before.viewport_w, before.viewport_h)
        loc = page.locator(f'[data-nex-id="{el_id}"]').first

        def _fill_and_enter() -> None:
            loc.fill(text, timeout=3000)
            loc.press("Enter")

        def _click_and_type() -> None:
            loc.click(timeout=3000)
            page.keyboard.type(text)
            page.keyboard.press("Enter")

        def _xy_type() -> None:
            page.mouse.click(vx, vy)
            page.keyboard.type(text)
            page.keyboard.press("Enter")

        strategies = [
            ("locator_fill_enter", _fill_and_enter),
            ("focus_type_enter", _click_and_type),
            ("xy_1000_type_enter", _xy_type),
        ]
        ok, attempts, detail, snap, diff = run_closed_loop_with_retries(
            before,
            strategies,
            _chrome_session._observe_on_worker,
            expect_change=True,
        )
        return ToolResult(
            tool_name="browser_action",
            content=f"[type_id={el_id} | verified={ok} attempts={attempts} ({detail})]\n{snap.rendered}",
            success=ok,
            metadata={"attempts": attempts, "diff": diff, "url": snap.url},
        )

    try:
        return _chrome_session.run_on_worker(_run, timeout=45.0)
    except ValueError as exc:
        return ToolResult(tool_name="browser_action", content=str(exc), success=False)
    except Exception as exc:
        return ToolResult(
            tool_name="browser_action",
            content=f"Browser action failed: {exc}",
            success=False,
        )


def nex_browse_task(
    task: str,
    *,
    url: Optional[str] = None,
    max_steps: int = 4,
    confirm_sensitive: bool = False,
) -> ToolResult:
    """Run a self-contained closed-loop Chrome lookup and close cleanly on completion."""
    if not task or not isinstance(task, str) or not task.strip():
        return ToolResult(
            tool_name="nex_browse_task",
            content="Task description must not be empty.",
            success=False,
        )

    cleaned_task = task.strip()
    if is_sensitive_browser_action(cleaned_task) and not confirm_sensitive:
        return ToolResult(
            tool_name="nex_browse_task",
            content=(
                "Safety guardrail blocked automated login/payment task without explicit "
                "user confirmation (confirm_sensitive=True)."
            ),
            success=False,
        )

    keywords = extract_query_keywords(cleaned_task)
    resolved_site_url = None if url else resolve_named_site_url(cleaned_task)
    target_url = url or resolved_site_url

    try:
        if target_url:
            validated_url = validate_browser_url(target_url)
            res = browser_action(
                "goto",
                url=validated_url,
                confirm_sensitive=confirm_sensitive,
                wait_js=2.0,
                keywords=keywords,
            )
            # If direct <sitename>.com navigation failed and no explicit URL was passed, fall back to search
            if (not res.success or not res.content.strip()) and not url:
                res = browser_action(
                    "search",
                    query=cleaned_task,
                    confirm_sensitive=confirm_sensitive,
                    keywords=keywords,
                )
        else:
            res = browser_action(
                "search",
                query=cleaned_task,
                confirm_sensitive=confirm_sensitive,
                keywords=keywords,
            )
        if not res.success:
            return ToolResult(
                tool_name="nex_browse_task",
                content=res.content,
                success=False,
                metadata=res.metadata,
            )

        final_content = res.content
        final_meta = dict(res.metadata)

        # Scroll or follow top organic result when searching so rich page details are extracted
        snap = _chrome_session._last_snapshot
        if not target_url and max_steps >= 2 and snap is not None:
            result_links = [
                el
                for el in snap.elements
                if el.tag == "a"
                and el.href.startswith("http")
                and "duckduckgo.com" not in el.href
                and "duck.ai" not in el.href
                and len(el.label.strip()) > 10
            ]
            if result_links:
                follow = browser_action("click_id", target=result_links[0].id, confirm_sensitive=confirm_sensitive)
                if follow.success:
                    final_content = (
                        f"SEARCH_SNIPPETS:\n{snap.summary_text[:1200]}\n\n"
                        f"TOP_RESULT_PAGE:\n{follow.content}"
                    )[:MAX_DISTILLED_CHARS]
                    final_meta = dict(follow.metadata)
            else:
                scrolled = browser_action("scroll", scroll_y=550, confirm_sensitive=confirm_sensitive)
                if scrolled.success:
                    final_content = scrolled.content
                    final_meta = dict(scrolled.metadata)

        # Keep visible Chrome briefly open for user inspection; idle timer auto-closes cleanly
        _chrome_session._reset_idle_timer()

        return ToolResult(
            tool_name="nex_browse_task",
            content=(final_content or "")[:MAX_DISTILLED_CHARS],
            success=True,
            metadata=final_meta,
        )
    except ValueError as exc:
        close_browser_session()
        return ToolResult(tool_name="nex_browse_task", content=str(exc), success=False)
    except Exception as exc:
        close_browser_session()
        return ToolResult(tool_name="nex_browse_task", content=f"Browse task failed: {exc}", success=False)


@ToolRegistry.register("nex_browse_task")
class NexBrowseTaskTool(BaseTool):
    """Autonomous closed-loop Chrome search and page distillation tool."""

    tool_id = "nex_browse_task"
    is_local = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="nex_browse_task",
            description="Search the web or open a URL in isolated Google Chrome and return a compact summary.",
            parameters={
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "Full user query & site/keywords (e.g. 'coinglass latest ETH data')."},
                    "url": {"type": "string", "description": "Optional starting http(s) URL."},
                    "max_steps": {"type": "integer", "description": "Max browse steps (default 4)."},
                },
                "required": ["task"],
            },
            category="browser",
            required_capabilities=["network:fetch"],
        )

    def execute(self, **params: Any) -> ToolResult:
        return nex_browse_task(
            task=params.get("task", ""),
            url=params.get("url"),
            max_steps=int(params.get("max_steps", 4) or 4),
            confirm_sensitive=bool(params.get("confirm_sensitive", False)),
        )


@ToolRegistry.register("browser_action")
class BrowserActionTool(BaseTool):
    """Step-by-step closed-loop Chrome control using 0-1000 spatial grounding."""

    tool_id = "browser_action"
    is_local = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser_action",
            description="Control Chrome with goto, search, click_id, click_xy_1000, type_id, scroll, extract_summary, or close.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "description": "Action: goto, search, click_id, click_xy_1000, type_id, scroll, extract_summary, close."},
                    "url": {"type": "string", "description": "URL for action='goto'."},
                    "query": {"type": "string", "description": "Query for action='search'."},
                    "target": {"type": "integer", "description": "Element ID from spatial map."},
                    "text": {"type": "string", "description": "Text for action='type_id'."},
                    "x": {"type": "number", "description": "Normalized X (0-1000)."},
                    "y": {"type": "number", "description": "Normalized Y (0-1000)."},
                },
                "required": ["action"],
            },
            category="browser",
            required_capabilities=["network:fetch"],
        )

    def execute(self, **params: Any) -> ToolResult:
        return browser_action(
            action=params.get("action", ""),
            url=params.get("url"),
            query=params.get("query"),
            target=params.get("target"),
            text=params.get("text"),
            x=params.get("x"),
            y=params.get("y"),
            scroll_y=int(params.get("scroll_y", 500) or 500),
            confirm_sensitive=bool(params.get("confirm_sensitive", False)),
        )


__all__ = [
    "BrowserActionTool",
    "DistilledElement",
    "DistilledSnapshot",
    "MAX_DISTILLED_CHARS",
    "NexBrowseTaskTool",
    "browser_action",
    "close_browser_session",
    "compute_snapshot_diff",
    "denormalize_1000_to_viewport",
    "distill_dom_snapshot",
    "extract_keyword_prioritized_text",
    "extract_query_keywords",
    "get_chrome_profile_dir",
    "is_sensitive_browser_action",
    "nex_browse_task",
    "normalize_point_to_1000",
    "resolve_named_site_url",
    "run_closed_loop_with_retries",
    "validate_browser_url",
]
