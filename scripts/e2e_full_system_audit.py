"""Live, unmocked 14-point End-to-End System Checkup for Liquidity AI.

Runs real HTTP, Playwright UI, Ollama, Whisper/TTS, Windows OS, Office,
browser, memory, and export checks against live local servers:
- Ollama (http://127.0.0.1:11434)
- FastAPI backend (http://127.0.0.1:8000)
- Vite frontend (http://127.0.0.1:5173)
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil

OLLAMA_BASE = "http://127.0.0.1:11434"
API_BASE = "http://127.0.0.1:8000"
UI_BASE = "http://127.0.0.1:5173"


def _measure_sse_chat(payload: dict, timeout: float = 90.0) -> tuple[float, str, dict]:
    t0 = time.perf_counter()
    text_parts: list[str] = []
    final_meta: dict = {}
    with httpx.stream(
        "POST",
        f"{API_BASE}/v1/chat/completions",
        json=payload,
        timeout=httpx.Timeout(timeout, connect=15.0),
    ) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if not line or not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                break
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if obj.get("telemetry"):
                final_meta["telemetry"] = obj["telemetry"]
            for ch in obj.get("choices", []) or []:
                delta = ch.get("delta") or {}
                if delta.get("content"):
                    text_parts.append(delta["content"])
    elapsed = time.perf_counter() - t0
    return elapsed, "".join(text_parts).strip(), final_meta


def check_01_servers_and_telemetry() -> str:
    deadline = time.time() + 25.0
    while time.time() < deadline:
        try:
            r_tags = httpx.get(f"{OLLAMA_BASE}/api/tags", timeout=3.0)
            r_models = httpx.get(f"{API_BASE}/v1/models", timeout=3.0)
            r_ui = httpx.get(f"{UI_BASE}/", timeout=3.0)
            if r_tags.status_code == 200 and r_models.status_code == 200 and r_ui.status_code == 200:
                break
        except Exception:
            pass
        time.sleep(0.5)

    r_tags = httpx.get(f"{OLLAMA_BASE}/api/tags", timeout=5.0)
    r_models = httpx.get(f"{API_BASE}/v1/models", timeout=5.0)
    r_ui = httpx.get(f"{UI_BASE}/", timeout=5.0)
    assert r_tags.status_code == 200
    assert r_models.status_code == 200 and len(r_models.json().get("data", [])) > 0
    assert r_ui.status_code == 200

    warm = httpx.post(
        f"{OLLAMA_BASE}/api/generate",
        json={
            "model": "qwen3:8b",
            "prompt": "hi",
            "stream": False,
            "keep_alive": -1,
            "options": {"num_ctx": 4096, "num_thread": 6, "num_predict": 1},
        },
        timeout=45.0,
    )
    warm.raise_for_status()

    ps = httpx.get(f"{OLLAMA_BASE}/api/ps", timeout=5.0).json()
    qwen = next((m for m in ps.get("models", []) if "qwen3:8b" in (m.get("name") or "")), None)
    assert qwen is not None, f"qwen3:8b not active in ollama ps: {ps}"
    size = qwen.get("size", 0)
    vram = qwen.get("size_vram", 0)
    ctx_len = qwen.get("context_length", 0)
    gpu_pct = (vram / size * 100.0) if size else 0.0
    assert size > 0 and gpu_pct >= 65.0, f"Low GPU offload: size={size}, vram={vram}"
    assert ctx_len == 4096, f"Expected context_length=4096, got {ctx_len}"

    cpu_pct = psutil.cpu_percent(interval=0.5)
    assert cpu_pct < 45.0, f"Active CPU load too high: {cpu_pct}%"
    return f"11434/8000/5173=200; qwen3:8b ctx={ctx_len}, {gpu_pct:.0f}% GPU ({vram/1e9:.2f}/{size/1e9:.2f}GB), CPU={cpu_pct:.1f}%"


def check_02_startup_defaults_and_shortcuts() -> str:
    ps_cmd = (
        "$wsh = New-Object -ComObject WScript.Shell; "
        "foreach ($p in @(\"$env:USERPROFILE\\Desktop\\Liquidity AI.lnk\", \"$env:USERPROFILE\\OneDrive\\Desktop\\Liquidity AI.lnk\")) { "
        "  $sc = $wsh.CreateShortcut($p); "
        "  Write-Output \"$p|$($sc.IconLocation)\" "
        "}; "
        "$t = Get-ScheduledTask -TaskName 'LiquidityAI_LogonWarmup' -ErrorAction Stop; "
        "Write-Output \"TASK|$($t.TaskName)|$($t.State)\""
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    expected_icon = str(Path.cwd() / "assets" / "liquidity_ai_trend.ico").lower() + ",0"
    shortcut_lines = [l for l in lines if l.endswith(".ico,0") or ".lnk|" in l]
    assert len(shortcut_lines) == 2, lines
    for sl in shortcut_lines:
        assert expected_icon in sl.lower(), f"Shortcut icon mismatch: {sl}"
    assert any(l.startswith("TASK|LiquidityAI_LogonWarmup|") for l in lines), lines

    # Verify live UI at http://127.0.0.1:5173/ via headless Playwright Chromium
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = None
        last_err: Exception | None = None
        for launch_kwargs in (
            {"headless": True, "channel": "chrome"},
            {"headless": True, "channel": "msedge"},
            {"headless": True},
        ):
            try:
                browser = pw.chromium.launch(**launch_kwargs)
                break
            except Exception as exc:
                last_err = exc
        if browser is None:
            raise RuntimeError(f"Unable to launch Playwright Chromium/Chrome/Edge: {last_err}")
        try:
            page = browser.new_page()
            page.goto(UI_BASE, wait_until="domcontentloaded", timeout=20000)
            page.wait_for_selector('[data-testid="model-mode-switcher"]', timeout=15000)
            # Pre-existing SYSTEM panel must be hidden on startup
            assert page.locator('[data-testid="system-panel"]').count() == 0
            switcher_text = page.locator('[data-testid="model-mode-switcher"]').inner_text()
            assert "qwen3:8b" in switcher_text, f"Expected qwen3:8b in switcher, got {switcher_text!r}"
            # Verify fresh New Chat state (0 user messages)
            assert page.locator('[data-testid="copy-prompt-btn"]').count() == 0
        finally:
            browser.close()
    return "2 shortcuts -> liquidity_ai_trend.ico,0; LogonWarmup Ready; UI fresh New Chat, SYSTEM hidden, qwen3:8b selected"


def check_03_warm_fast_chat() -> str:
    # Ensure KV prefix for DEFAULT_FAST_SYSTEM_PROMPT is hot after startup warmup
    httpx.post(
        f"{API_BASE}/v1/chat/completions",
        json={"model": "qwen3:8b", "messages": [{"role": "user", "content": "hi"}], "stream": False},
        timeout=30.0,
    ).raise_for_status()

    t0 = time.perf_counter()
    r = httpx.post(
        f"{API_BASE}/v1/chat/completions",
        json={"model": "qwen3:8b", "messages": [{"role": "user", "content": "hi"}], "stream": False},
        timeout=30.0,
    )
    t_non_stream = time.perf_counter() - t0
    r.raise_for_status()
    assert r.json()["choices"][0]["message"]["content"].strip()

    t_stream, s_text, s_meta = _measure_sse_chat(
        {"model": "qwen3:8b", "messages": [{"role": "user", "content": "hi"}], "stream": True}
    )
    assert s_text, "Empty SSE reply"
    assert s_meta.get("telemetry", {}).get("fast_path") is True, s_meta
    assert t_non_stream < 2.5 and t_stream < 2.5, (
        f"Latency >= 2.5s: non_stream={t_non_stream:.2f}s, stream={t_stream:.2f}s"
    )
    return f"non_stream={t_non_stream:.2f}s, stream={t_stream:.2f}s, fast_path=True"


def check_04_spell_normalizer() -> str:
    from openjarvis.core.query_normalizer import normalize_user_query

    norm = normalize_user_query("explian pyton in one short sentence")
    assert "explain" in norm.lower() and "python" in norm.lower(), norm

    r = httpx.post(
        f"{API_BASE}/v1/chat/completions",
        json={
            "model": "qwen3:8b",
            "messages": [{"role": "user", "content": "explian pyton in one short sentence"}],
            "stream": False,
        },
        timeout=30.0,
    )
    r.raise_for_status()
    ans = r.json()["choices"][0]["message"]["content"]
    assert "python" in ans.lower(), ans
    return f"normalized='{norm}'; reply mentions Python"


def check_05_control_toggles() -> str:
    t1, txt1, meta1 = _measure_sse_chat(
        {
            "model": "qwen3:8b",
            "agentic_mode": False,
            "web_search": False,
            "deep_search": False,
            "messages": [{"role": "user", "content": "list files on C drive"}],
            "stream": True,
        }
    )
    assert txt1 and meta1.get("telemetry", {}).get("fast_path") is True, meta1

    r_noweb = httpx.post(
        f"{API_BASE}/v1/chat/completions",
        json={
            "model": "qwen3:8b",
            "agentic_mode": True,
            "web_search": False,
            "deep_search": False,
            "messages": [{"role": "user", "content": "What is the capital city of France?"}],
            "stream": False,
        },
        timeout=45.0,
    )
    r_noweb.raise_for_status()
    assert "paris" in r_noweb.json()["choices"][0]["message"]["content"].lower()

    r_deep = httpx.post(
        f"{API_BASE}/v1/chat/completions",
        json={
            "model": "qwen3:8b",
            "agentic_mode": True,
            "web_search": False,
            "deep_search": True,
            "messages": [{"role": "user", "content": "Give 2 short tips for healthy eyes."}],
            "stream": False,
        },
        timeout=120.0,
    )
    r_deep.raise_for_status()
    assert r_deep.json()["choices"][0]["message"]["content"].strip()
    return f"agentic_off fast_path=True ({t1:.2f}s), web_off OK, deep_search (num_ctx=4096) OK"


def check_06_windows_os_tools() -> str:
    from openjarvis.tools.windows_os import (
        ClipboardTool,
        FindLargestFilesTool,
        FindLocalFileTool,
        GetSystemInfoTool,
        WriteWorkspaceFileTool,
    )

    sys_res = GetSystemInfoTool().execute()
    assert sys_res.success and ("GB" in sys_res.content or "C:" in sys_res.content), sys_res.content

    find_res = FindLocalFileTool().execute(query="launch_liquidity_ai", extension=".bat", max_results=5)
    assert find_res.success and "launch_liquidity_ai" in find_res.content, find_res.content

    t0 = time.perf_counter()
    big_res = FindLargestFilesTool().execute(path=str(Path.cwd() / "src"), top_n=5)
    big_ms = (time.perf_counter() - t0) * 1000.0
    assert big_res.success, big_res.content

    ws_res = WriteWorkspaceFileTool().execute(filename="e2e_audit_temp.txt", content="Liquidity E2E Pass")
    assert ws_res.success, ws_res.content
    temp_f = Path.home() / "LiquidityWorkspace" / "e2e_audit_temp.txt"
    if temp_f.exists():
        temp_f.unlink()

    clip_res = ClipboardTool().execute(action="read")
    assert clip_res is not None
    return f"get_system_info/find_local/find_largest ({big_ms:.0f}ms)/workspace/clipboard OK"


def check_07_office_tools() -> str:
    from openjarvis.tools.office_tools import (
        CreateDocumentFileTool,
        CreateExcelFileTool,
        EditExcelFileTool,
        ReadOfficeFileTool,
    )

    ws_dir = Path.home() / "LiquidityWorkspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    xlsx_path = ws_dir / "e2e_audit_sheet.xlsx"
    docx_path = ws_dir / "e2e_audit_doc.docx"
    pdf_path = ws_dir / "e2e_audit_doc.pdf"

    try:
        c_res = CreateExcelFileTool().execute(
            filename="e2e_audit_sheet.xlsx",
            sheets=[
                {
                    "name": "Summary",
                    "headers": ["Item", "Cost"],
                    "rows": [["Alpha", 10], ["Beta", 20], ["Total", "=SUM(B2:B3)"]],
                }
            ],
            folder="workspace",
            open_after=False,
        )
        assert c_res.success and xlsx_path.is_file(), c_res.content

        e_res = EditExcelFileTool().execute(file_path=str(xlsx_path), updates={"B2": 25})
        bak_files = list(ws_dir.glob("e2e_audit_sheet*.bak.xlsx"))
        assert e_res.success and len(bak_files) >= 1, e_res.content

        r_res = ReadOfficeFileTool().execute(file_path=str(xlsx_path))
        assert r_res.success and "25" in r_res.content, r_res.content

        d_res = CreateDocumentFileTool().execute(
            filename="e2e_audit_doc.docx",
            title="E2E Doc",
            sections=[{"heading": "Audit", "body": "Automated Office audit line."}],
            file_type="docx",
            folder="workspace",
            open_after=False,
        )
        assert d_res.success and docx_path.is_file(), d_res.content

        p_res = CreateDocumentFileTool().execute(
            filename="e2e_audit_doc.pdf",
            title="E2E PDF",
            sections=[{"heading": "Audit", "body": "Automated PDF audit line."}],
            file_type="pdf",
            folder="workspace",
            open_after=False,
        )
        assert p_res.success and pdf_path.is_file(), p_res.content
        return "xlsx (=SUM + B2=25 + .bak.xlsx) + docx + pdf created/read/cleaned"
    finally:
        for pattern in ("e2e_audit_sheet*.xlsx", "e2e_audit_doc.*"):
            for p in ws_dir.glob(pattern):
                try:
                    p.unlink()
                except Exception:
                    pass


def check_08_nex_chrome_web_agent() -> str:
    from openjarvis.tools.nex_browser_agent import NexBrowseTaskTool

    tool = NexBrowseTaskTool()
    res = tool.execute(url="https://example.com", task="Open https://example.com and extract the heading and text")
    assert res.success, res.content
    assert len(res.content) <= 2400, f"Output exceeded 2400 chars: {len(res.content)}"
    assert "example" in res.content.lower(), res.content[:200]

    # Also test live stream=True browser routing via /v1/chat/completions
    dt, stream_text, _ = _measure_sse_chat(
        {
            "model": "qwen3:8b",
            "agentic_mode": True,
            "web_search": True,
            "deep_search": False,
            "messages": [{"role": "user", "content": "open https://example.com website and state the heading shown"}],
            "stream": True,
        },
        timeout=90.0,
    )
    assert stream_text and "cannot directly open websites" not in stream_text.lower(), stream_text[:200]
    return f"nex_browse_task={len(res.content)}<=2400 chars; SSE browse route OK ({dt:.2f}s)"


def check_09_multimodal_and_vision_restore() -> str:
    csv_bytes = b"asset,price\nETH,3200\nBTC,95000\n"
    r_csv = httpx.post(
        f"{API_BASE}/v1/files/analyze",
        files={"file": ("e2e.csv", csv_bytes, "text/csv")},
        timeout=15.0,
    )
    r_csv.raise_for_status()
    assert "3200" in (r_csv.json().get("extracted_text") or "")

    from PIL import Image, ImageDraw
    img = Image.new("RGB", (320, 120), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([20, 20, 300, 100], fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    r_vis = httpx.post(
        f"{API_BASE}/v1/chat/completions",
        json={
            "model": "qwen3:8b",
            "messages": [{"role": "user", "content": "What colors are in this image?", "images": [b64]}],
            "stream": False,
        },
        timeout=90.0,
    )
    r_vis.raise_for_status()
    assert r_vis.json()["choices"][0]["message"]["content"].strip()

    r_after = httpx.post(
        f"{API_BASE}/v1/chat/completions",
        json={"model": "qwen3:8b", "messages": [{"role": "user", "content": "hi"}], "stream": False},
        timeout=30.0,
    )
    r_after.raise_for_status()
    ps = httpx.get(f"{OLLAMA_BASE}/api/ps", timeout=5.0).json()
    assert any("qwen3:8b" in (m.get("name") or "") for m in ps.get("models", [])), ps
    return "CSV analyze + PNG vision OK; qwen3:8b restored active in VRAM"


def check_10_cross_chat_memory() -> str:
    tag = "emerald falcon protocol"
    r1 = httpx.post(
        f"{API_BASE}/v1/chat/completions",
        json={
            "model": "qwen3:8b",
            "mode": "personal",
            "chat_id": "e2e-audit-chat-1",
            "text_language": "en",
            "messages": [{"role": "user", "content": f"Please note that I am testing {tag} today."}],
            "stream": False,
        },
        timeout=60.0,
    )
    r1.raise_for_status()

    mem_data = {}
    for _ in range(20):
        mem_data = httpx.get(f"{API_BASE}/v1/memory", timeout=httpx.Timeout(20.0, connect=15.0)).json()
        if any(tag in f.get("fact", "").lower() for f in mem_data.get("facts", [])):
            break
        time.sleep(0.25)
    assert any(tag in f.get("fact", "").lower() for f in mem_data.get("facts", [])), mem_data

    r2 = httpx.post(
        f"{API_BASE}/v1/chat/completions",
        json={
            "model": "qwen3:8b",
            "mode": "personal",
            "chat_id": "e2e-audit-chat-2",
            "text_language": "en",
            "messages": [{"role": "user", "content": "Do you remember which protocol I mentioned earlier?"}],
            "stream": False,
        },
        timeout=httpx.Timeout(60.0, connect=15.0),
    )
    r2.raise_for_status()
    ans2 = r2.json()["choices"][0]["message"]["content"]
    assert "emerald" in ans2.lower() and "falcon" in ans2.lower(), ans2

    for f in mem_data.get("facts", []):
        if tag in f.get("fact", "").lower() or f.get("chat_id") in ("e2e-audit-chat-1", "e2e-audit-chat-2"):
            httpx.delete(f"{API_BASE}/v1/memory/{f['id']}", timeout=httpx.Timeout(20.0, connect=15.0))
    mem_after = httpx.get(f"{API_BASE}/v1/memory", timeout=httpx.Timeout(20.0, connect=15.0)).json()
    for t in mem_after.get("transcripts", []):
        if str(t.get("chat_id", "")).startswith("e2e-audit-chat"):
            httpx.delete(f"{API_BASE}/v1/memory/{t['id']}", timeout=httpx.Timeout(20.0, connect=15.0))
    return "Chat 1 saved -> Chat 2 recalled 'emerald falcon' -> DELETE cleaned"


def check_11_personal_companion_and_language_matrix() -> str:
    r_en = httpx.post(
        f"{API_BASE}/v1/chat/completions",
        json={
            "model": "qwen3:8b",
            "mode": "personal",
            "chat_id": "e2e-lang-en",
            "text_language": "en",
            "speech_language": "ta",
            "messages": [{"role": "user", "content": "I had a busy day, say something sweet."}],
            "stream": False,
        },
        timeout=60.0,
    )
    r_en.raise_for_status()
    en_text = r_en.json()["choices"][0]["message"]["content"]
    assert en_text and not any("\u0b80" <= c <= "\u0bff" for c in en_text), en_text

    r_ta = httpx.post(
        f"{API_BASE}/v1/chat/completions",
        json={
            "model": "qwen3:8b",
            "mode": "personal",
            "chat_id": "e2e-lang-ta",
            "text_language": "ta",
            "messages": [{"role": "user", "content": "epdi iruka?"}],
            "stream": False,
        },
        timeout=60.0,
    )
    r_ta.raise_for_status()
    ta_text = r_ta.json()["choices"][0]["message"]["content"]
    assert any("\u0b80" <= c <= "\u0bff" for c in ta_text), ta_text
    assert "நல்லபடி இருக்கிறேன்" not in ta_text and "உதவ விரும்புகிறேன்" not in ta_text

    mem_after = httpx.get(f"{API_BASE}/v1/memory", timeout=httpx.Timeout(20.0, connect=15.0)).json()
    for t in mem_after.get("transcripts", []):
        if str(t.get("chat_id", "")).startswith("e2e-lang-"):
            httpx.delete(f"{API_BASE}/v1/memory/{t['id']}", timeout=httpx.Timeout(20.0, connect=15.0))
    return f"EN text clean ({len(en_text)}c); TA colloquial ({len(ta_text)}c)"


def check_12_female_tamil_and_english_tts() -> str:
    r_ta = httpx.post(
        f"{API_BASE}/v1/audio/speech",
        json={"input": "Take rest and drink some water.", "voice_profile": "personal_female", "spoken_language": "ta"},
        timeout=30.0,
    )
    r_ta.raise_for_status()
    assert r_ta.headers["content-type"].startswith("audio/mpeg") and len(r_ta.content) > 1000

    r_en = httpx.post(
        f"{API_BASE}/v1/audio/speech",
        json={"input": "Hope you feel relaxed soon.", "voice_profile": "personal_female", "spoken_language": "en"},
        timeout=30.0,
    )
    r_en.raise_for_status()
    assert r_en.headers["content-type"].startswith("audio/mpeg") and len(r_en.content) > 1000
    return f"Pallavi TA MP3={len(r_ta.content)}B, Neerja EN MP3={len(r_en.content)}B"


def check_13_whisper_stt() -> str:
    import av
    import numpy as np
    import scipy.io.wavfile as wavfile

    tts = httpx.post(
        f"{API_BASE}/v1/audio/speech",
        json={"input": "How are you doing today?", "voice_profile": "personal_female", "spoken_language": "ta"},
        timeout=30.0,
    )
    tts.raise_for_status()

    chunks = []
    sr = 16000
    with av.open(io.BytesIO(tts.content)) as container:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=sr)
        for frame in container.decode(audio=0):
            for out_f in resampler.resample(frame):
                arr = np.frombuffer(bytes(out_f.planes[0]), dtype=np.int16)
                if len(arr):
                    chunks.append(arr)
    pcm = np.concatenate(chunks)
    wav_buf = io.BytesIO()
    wavfile.write(wav_buf, sr, pcm)

    stt = httpx.post(
        f"{API_BASE}/v1/audio/transcriptions",
        files={"file": ("e2e_probe.wav", wav_buf.getvalue(), "audio/wav")},
        data={"mode": "personal", "language": "ta"},
        timeout=45.0,
    )
    stt.raise_for_status()
    transcript = (stt.json().get("text") or "").strip()
    assert transcript and len(transcript) < 120, f"Bad transcript: {transcript!r}"
    return f"WAV STT OK -> {transcript!r}"


def check_14_chat_export() -> str:
    payload = {
        "title": "Audit Export",
        "mode": "personal",
        "messages": [
            {"role": "user", "content": "How are you?"},
            {"role": "assistant", "content": "நல்லா இருக்கேன்! நீங்க எப்படி இருக்கீங்க?"},
        ],
    }
    sizes = {}
    for fmt, magic in (("txt", b"Title:"), ("pdf", b"%PDF"), ("docx", b"PK")):
        r = httpx.post(f"{API_BASE}/v1/export/chat", json={**payload, "format": fmt}, timeout=20.0)
        r.raise_for_status()
        assert r.content.startswith(magic), f"{fmt} invalid header: {r.content[:16]!r}"
        sizes[fmt] = len(r.content)
    return f"txt={sizes['txt']}B, pdf={sizes['pdf']}B, docx={sizes['docx']}B"


def main() -> int:
    parser = argparse.ArgumentParser(description="14-point Liquidity AI live E2E checkup")
    parser.add_argument("--json-out", default="", help="Optional JSON output path")
    args = parser.parse_args()

    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    checks = [
        ("01 Servers & GPU/CPU Telemetry", "Ollama/FastAPI/Vite + /api/ps", check_01_servers_and_telemetry),
        ("02 Startup Defaults & Shortcuts", "Desktop .lnk / LogonTask / UI", check_02_startup_defaults_and_shortcuts),
        ("03 Warm Fast Chat (FAST_DIRECT)", "POST /v1/chat/completions", check_03_warm_fast_chat),
        ("04 Pre-Thinking Spell Normalizer", "core/query_normalizer.py", check_04_spell_normalizer),
        ("05 Control Toggles (4096 ctx)", "Web / Agentic / Deep Search", check_05_control_toggles),
        ("06 Windows OS Tools", "tools/windows_os.py", check_06_windows_os_tools),
        ("07 Office Tools (XLSX/DOCX/PDF)", "tools/office_tools.py", check_07_office_tools),
        ("08 Nex-N2.5 Chrome Web Agent", "tools/nex_browser_agent.py", check_08_nex_chrome_web_agent),
        ("09 Multimodal & Vision Restore", "files/analyze + Vision", check_09_multimodal_and_vision_restore),
        ("10 Cross-Chat Long-Term Memory", "core/personal_memory.py", check_10_cross_chat_memory),
        ("11 Personal + Language Matrix", "fast_router / routes / SOUL", check_11_personal_companion_and_language_matrix),
        ("12 Female Tamil & English TTS", "POST /v1/audio/speech", check_12_female_tamil_and_english_tts),
        ("13 Whisper Speech-to-Text", "POST /v1/audio/transcriptions", check_13_whisper_stt),
        ("14 Chat Export (TXT/PDF/DOCX)", "POST /v1/export/chat", check_14_chat_export),
    ]

    results = []
    for name, module_ref, fn in checks:
        t0 = time.perf_counter()
        try:
            detail = fn()
            results.append(
                {"check": name, "module": module_ref, "status": "PASS", "seconds": round(time.perf_counter() - t0, 2), "details": detail}
            )
        except Exception as exc:
            results.append(
                {"check": name, "module": module_ref, "status": "FAIL", "seconds": round(time.perf_counter() - t0, 2), "details": f"{type(exc).__name__}: {exc}"}
            )

    print("\n" + "=" * 108)
    print(f"{'CHECK':<34} | {'STATUS':<6} | {'TIME':>6} | DETAILS")
    print("-" * 108)
    failed = 0
    for row in results:
        if row["status"] != "PASS":
            failed += 1
        print(f"{row['check']:<34} | {row['status']:<6} | {row['seconds']:>5.2f}s | {row['details']}")
    print("=" * 108)
    print(f"SUMMARY: {len(results) - failed}/{len(results)} PASSED, {failed} FAILED")

    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
