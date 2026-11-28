"""Elephant-Goldfish two-stage coding architecture + sandboxed test-repair loop.

- **Elephant Stage (Architect)**: Plans multi-file tasks into a crisp
  architectural spec saved at ``~/LiquidityWorkspace/.egm_spec.md`` with zero
  raw implementation code.
- **Goldfish Stage (Fresh-Context Executors)**: Executes each file/step from
  ``.egm_spec.md`` in an isolated, clean-context ``qwen3:8b`` turn
  (``<= 3,600`` input tokens, ``num_ctx=4096``, ``num_thread=6``, ``keep_alive=-1``),
  validates syntax and tests via ``code_harness.py``, and feeds any error
  traceback into a clean-context repair turn (up to 3 retries).
"""

from __future__ import annotations

import asyncio
import inspect
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import httpx

from openjarvis.core.fast_router import (
    DEFAULT_NUM_CTX,
    DEFAULT_NUM_THREAD,
    DEFAULT_OLLAMA_HOST,
    FAST_MODEL,
)
from openjarvis.tools.code_harness import (
    default_code_workspace,
    get_git_diff_preview,
    resolve_sandbox_root,
    run_pytest_harness,
    run_syntax_check,
    safe_resolve_workspace_path,
    write_code_file_safe,
)

MAX_GOLDFISH_INPUT_TOKENS = 3600
MAX_GOLDFISH_INPUT_CHARS = MAX_GOLDFISH_INPUT_TOKENS * 3
DEFAULT_MAX_RETRIES = 3

LLMCallable = Callable[[list[dict[str, str]], dict[str, Any]], str | Awaitable[str]]
ProgressCallback = Callable[[dict[str, Any]], Any]


@dataclass
class SpecStep:
    step_id: int
    title: str
    file_path: str
    interfaces: str = ""
    edge_cases: str = ""
    verify_cmd: str = ""


@dataclass
class ElephantSpec:
    title: str
    workspace_dir: Path
    spec_path: Path
    markdown: str
    steps: list[SpecStep] = field(default_factory=list)
    verification_commands: list[str] = field(default_factory=list)


@dataclass
class GoldfishStepResult:
    step_id: int
    file_path: str
    success: bool
    syntax_ok: bool
    test_ok: bool
    retries: int
    input_tokens_est: int
    error_summary: str = ""


@dataclass
class ElephantGoldfishResult:
    spec: ElephantSpec
    step_results: list[GoldfishStepResult]
    final_test_output: str
    diff_preview: str
    passed: bool
    summary_markdown: str


def estimate_tokens(text: str) -> int:
    """Conservative token estimator (~3 chars/token for mixed code & English)."""
    if not text:
        return 0
    return max(1, (len(text) + 2) // 3)


def _cap_prompt_budget(system_prompt: str, user_prompt: str, max_tokens: int = MAX_GOLDFISH_INPUT_TOKENS) -> str:
    """Ensure combined system + user prompt fits safely inside ``<= 3,600`` tokens."""
    sys_tok = estimate_tokens(system_prompt)
    avail_chars = max(600, (max_tokens - sys_tok - 32) * 3)
    if len(user_prompt) <= avail_chars:
        return user_prompt
    head = avail_chars // 2 - 40
    tail = avail_chars - head - 40
    return f"{user_prompt[:head]}\n\n... [context trimmed for <=3600 tok budget] ...\n\n{user_prompt[-tail:]}"


async def _default_ollama_chat(
    messages: list[dict[str, str]],
    meta: dict[str, Any],
) -> str:
    host = (meta.get("ollama_host") or os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_HOST).rstrip("/")
    model = meta.get("model") or FAST_MODEL
    max_tokens = int(meta.get("max_tokens") or 1024)
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "think": False,
        "keep_alive": -1,
        "options": {
            "temperature": float(meta.get("temperature", 0.2)),
            "num_predict": max_tokens,
            "num_ctx": DEFAULT_NUM_CTX,
            "num_thread": DEFAULT_NUM_THREAD,
        },
    }
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(f"{host}/api/chat", json=payload)
        resp.raise_for_status()
        data = resp.json()
        return (data.get("message", {}).get("content") or "").strip()


async def _invoke_llm(
    messages: list[dict[str, str]],
    *,
    llm_fn: Optional[LLMCallable],
    meta: dict[str, Any],
) -> str:
    if llm_fn is not None:
        out = llm_fn(messages, meta)
        if inspect.isawaitable(out):
            return str(await out).strip()
        return str(out).strip()
    return await _default_ollama_chat(messages, meta)


def _strip_code_blocks_from_spec(raw_md: str) -> str:
    """Keep architectural spec concise and free of raw implementation code blocks."""
    cleaned = re.sub(r"```[\s\S]*?```", "`[implementation deferred to Goldfish stage]`", raw_md or "")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) > 3600:
        cleaned = cleaned[:3597].rstrip() + "..."
    return cleaned


def parse_architect_spec(
    markdown: str,
    *,
    workspace_dir: Path,
    task: str = "",
) -> ElephantSpec:
    """Parse structured ``.egm_spec.md`` into ordered ``SpecStep`` objects."""
    clean_md = _strip_code_blocks_from_spec(markdown)
    title_match = re.search(r"^#\s+(.+)$", clean_md, re.MULTILINE)
    title = title_match.group(1).strip() if title_match else (task.strip()[:60] or "Architecture Spec")

    steps: list[SpecStep] = []
    # Match sections like "### Step 1: ..." or "1. ..." containing "File:"
    blocks = re.split(r"(?=^(?:###\s+Step\s+\d+|##\s+Step\s+\d+|\d+\.\s+Step\b|\d+\.\s+`?[\w./\\-]+`?))", clean_md, flags=re.MULTILINE | re.IGNORECASE)
    for blk in blocks:
        file_m = re.search(r"(?:^|\n)\s*(?:[-*]\s*)?\*{0,2}File\*{0,2}\s*:\s*`?([^\s`]+)`?", blk, re.IGNORECASE)
        if not file_m:
            continue
        fp = file_m.group(1).strip().lstrip("./\\")
        if fp == ".egm_spec.md":
            continue
        heading_m = re.match(r"^(?:###?\s+|\d+\.\s+)(.+)$", blk.strip().splitlines()[0])
        step_title = heading_m.group(1).strip(" `*") if heading_m else Path(fp).name

        iface_m = re.search(r"(?:^|\n)\s*(?:[-*]\s*)?\*{0,2}Interfaces?\*{0,2}\s*:\s*(.+)", blk, re.IGNORECASE)
        edge_m = re.search(r"(?:^|\n)\s*(?:[-*]\s*)?\*{0,2}Edge\s*Cases?\*{0,2}\s*:\s*(.+)", blk, re.IGNORECASE)
        ver_m = re.search(r"(?:^|\n)\s*(?:[-*]\s*)?\*{0,2}Verify\*{0,2}\s*:\s*(.+)", blk, re.IGNORECASE)

        steps.append(
            SpecStep(
                step_id=len(steps) + 1,
                title=step_title,
                file_path=fp,
                interfaces=iface_m.group(1).strip() if iface_m else "",
                edge_cases=edge_m.group(1).strip() if edge_m else "",
                verify_cmd=ver_m.group(1).strip() if ver_m else "",
            )
        )

    # Fallback: scan bare file mentions (e.g. `math_utils.py`, `tests/test_math.py`)
    if not steps:
        seen_paths: set[str] = set()
        for m in re.finditer(r"`?([a-zA-Z0-9_./\\-]+\.(?:py|ts|tsx|js|json))`?", clean_md):
            fp = m.group(1).lstrip("./\\")
            if fp == ".egm_spec.md" or fp in seen_paths:
                continue
            seen_paths.add(fp)
            steps.append(
                SpecStep(
                    step_id=len(steps) + 1,
                    title=f"Implement {Path(fp).name}",
                    file_path=fp,
                    interfaces=clean_md[:400],
                    edge_cases="Handle invalid inputs cleanly",
                    verify_cmd="pytest -q" if fp.endswith(".py") else "tsc --noEmit",
                )
            )

    if not steps:
        steps = [
            SpecStep(
                step_id=1,
                title="Implement core module",
                file_path="solution.py",
                interfaces=task.strip()[:240],
                edge_cases="Validate inputs and raise explicit errors cleanly.",
                verify_cmd="pytest -q test_solution.py",
            ),
            SpecStep(
                step_id=2,
                title="Implement pytest unit tests",
                file_path="test_solution.py",
                interfaces="Test core module functions and edge cases",
                edge_cases="Cover boundary values and invalid inputs.",
                verify_cmd="pytest -q test_solution.py",
            ),
        ]

    ver_cmds = []
    ver_section = re.search(r"##\s+Verification[^\n]*\n([\s\S]+)$", clean_md, re.IGNORECASE)
    if ver_section:
        for line in ver_section.group(1).splitlines():
            s = line.strip(" -*`\t")
            if s and not s.startswith("#"):
                ver_cmds.append(s)
    if not ver_cmds:
        ver_cmds = ["check_code_syntax", "pytest -q"]

    spec_path = workspace_dir / ".egm_spec.md"
    return ElephantSpec(
        title=title,
        workspace_dir=workspace_dir,
        spec_path=spec_path,
        markdown=clean_md,
        steps=steps,
        verification_commands=ver_cmds,
    )


_ELEPHANT_SYSTEM_PROMPT = (
    "You are the Elephant Stage (Software Architect). Your ONLY job is to design a crisp, "
    "minimal architectural spec in Markdown WITHOUT writing raw implementation code blocks.\n"
    "Rules:\n"
    "1. NEVER write fenced code blocks (no ```python ... ```).\n"
    "2. Break the task into ordered steps using exact format:\n"
    "### Step 1: <Short Title>\n"
    "- File: <relative/path.py>\n"
    "- Interfaces: <functions/classes/signatures>\n"
    "- Edge Cases: <validation & failure conditions>\n"
    "- Verify: <command e.g. pytest -q test_file.py>\n"
    "3. Put core implementation files BEFORE test files so each isolated Goldfish step can test cleanly.\n"
    "4. End with `## Verification Commands` listing concise verification commands."
)


async def generate_architect_spec(
    task: str,
    *,
    workspace_dir: str | Path | None = None,
    model: str = FAST_MODEL,
    ollama_host: str | None = None,
    llm_fn: Optional[LLMCallable] = None,
) -> ElephantSpec:
    """Run Elephant (Architect) stage and write ``<workspace_dir>/.egm_spec.md``."""
    ws = resolve_sandbox_root(workspace_dir)
    messages = [
        {"role": "system", "content": _ELEPHANT_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"Workspace: {ws}\n"
                f"Engineering Task: {task.strip()}\n\n"
                "Write the concise architectural specification now (no raw code blocks)."
            ),
        },
    ]
    raw_spec = await _invoke_llm(
        messages,
        llm_fn=llm_fn,
        meta={"stage": "elephant", "model": model, "ollama_host": ollama_host, "max_tokens": 900},
    )
    spec = parse_architect_spec(raw_spec, workspace_dir=ws, task=task)
    spec_text = (
        f"# {spec.title}\n\n"
        + spec.markdown
        + "\n"
    )
    if "# " in spec.markdown[:12]:
        spec_text = spec.markdown + "\n"
    spec.spec_path.write_text(spec_text, encoding="utf-8")
    return spec


def _extract_code_from_response(raw_text: str) -> str:
    """Extract clean source code from fenced or unfenced Goldfish LLM output."""
    text = (raw_text or "").strip()
    m = re.search(r"```[a-zA-Z0-9_+-]*\n([\s\S]*?)```", text)
    if m:
        return m.group(1).strip() + "\n"
    return text + "\n" if text else ""


_GOLDFISH_SYSTEM_PROMPT = (
    "You are a Goldfish Executor operating in a clean isolated context. "
    "Implement ONLY the single target file specified below cleanly and completely. "
    "Output ONLY the full source code for that file inside one fenced code block — "
    "no commentary outside the code block. Ensure imports, types, docstrings, and "
    "edge-case handling are complete and self-contained."
)


def _gather_sibling_signatures(step: SpecStep, spec: ElephantSpec, workspace_dir: Path) -> str:
    """Gather brief module/signature hints from already-written earlier files (<= 900 chars)."""
    snippets: list[str] = []
    for prev in spec.steps:
        if prev.step_id >= step.step_id:
            continue
        p = workspace_dir / prev.file_path
        if p.is_file():
            try:
                content = p.read_text(encoding="utf-8")
                sig_lines = [
                    line
                    for line in content.splitlines()
                    if re.match(r"^\s*(?:def |async def |class |from |import |export )", line)
                ]
                snippet = f"[{prev.file_path}]\n" + "\n".join(sig_lines[:18])
                snippets.append(snippet)
            except Exception:
                pass
    joined = "\n\n".join(snippets)
    return joined[:900]


async def execute_goldfish_step(
    step: SpecStep,
    spec: ElephantSpec,
    *,
    workspace_dir: Path,
    model: str = FAST_MODEL,
    ollama_host: str | None = None,
    llm_fn: Optional[LLMCallable] = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    progress_cb: Optional[ProgressCallback] = None,
) -> GoldfishStepResult:
    """Execute one step in an isolated Goldfish turn with up to *max_retries* repairs."""

    async def _emit(evt: dict[str, Any]) -> None:
        if progress_cb is not None:
            r = progress_cb(evt)
            if inspect.isawaitable(r):
                await r

    siblings = _gather_sibling_signatures(step, spec, workspace_dir)
    last_error = ""
    retries_used = 0
    syntax_ok = False
    test_ok = False
    max_attempts = 1 + max(0, int(max_retries))
    last_tok_est = 0

    for attempt in range(max_attempts):
        if attempt > 0:
            retries_used += 1
            await _emit(
                {
                    "stage": "goldfish_retry",
                    "step_id": step.step_id,
                    "file_path": step.file_path,
                    "retry": retries_used,
                    "error": last_error[:300],
                }
            )

        if attempt == 0:
            raw_user = (
                f"Spec Title: {spec.title}\n"
                f"Target File: {step.file_path}\n"
                f"Step Goal: {step.title}\n"
                f"Required Interfaces: {step.interfaces or 'As implied by spec'}\n"
                f"Edge Cases: {step.edge_cases or 'Handle invalid inputs cleanly'}\n"
                + (f"\nExisting Workspace Signatures:\n{siblings}\n" if siblings else "")
                + f"\nWrite the complete contents of `{step.file_path}`."
            )
        else:
            existing_code = ""
            target_p = safe_resolve_workspace_path(step.file_path, workspace_dir)
            if target_p.is_file():
                existing_code = target_p.read_text(encoding="utf-8")[:3500]
            raw_user = (
                f"REPAIR ATTEMPT {attempt}/{max_retries} for `{step.file_path}`\n"
                f"Required Interfaces: {step.interfaces}\n"
                + (f"Existing Workspace Signatures:\n{siblings}\n" if siblings else "")
                + f"\nCurrent Broken Code:\n```\n{existing_code}\n```\n\n"
                + f"Verification Error / Traceback:\n{last_error[:1400]}\n\n"
                + f"Fix the issue and output the COMPLETE corrected contents of `{step.file_path}`."
            )

        bounded_user = _cap_prompt_budget(_GOLDFISH_SYSTEM_PROMPT, raw_user, MAX_GOLDFISH_INPUT_TOKENS)
        last_tok_est = estimate_tokens(_GOLDFISH_SYSTEM_PROMPT) + estimate_tokens(bounded_user)
        messages = [
            {"role": "system", "content": _GOLDFISH_SYSTEM_PROMPT},
            {"role": "user", "content": bounded_user},
        ]

        llm_reply = await _invoke_llm(
            messages,
            llm_fn=llm_fn,
            meta={
                "stage": "goldfish_repair" if attempt > 0 else "goldfish",
                "step_id": step.step_id,
                "file_path": step.file_path,
                "attempt": attempt,
                "input_tokens_est": last_tok_est,
                "model": model,
                "ollama_host": ollama_host,
                "max_tokens": 1400,
            },
        )
        code = _extract_code_from_response(llm_reply)
        if not code.strip():
            last_error = f"Goldfish returned empty code for {step.file_path}"
            continue

        write_code_file_safe(step.file_path, code, workspace_dir)

        syntax_ok, syntax_msg = await asyncio.to_thread(
            run_syntax_check,
            step.file_path,
            workspace_dir=workspace_dir,
        )
        if not syntax_ok:
            last_error = syntax_msg
            test_ok = False
            continue

        # Run pytest immediately when writing a test file or when a test file already exists
        is_test_file = "test" in Path(step.file_path).name.lower()
        existing_tests = list(workspace_dir.glob("test_*.py")) + list(workspace_dir.glob("*_test.py"))
        if is_test_file or existing_tests:
            target_arg = step.file_path if is_test_file else ""
            test_ok, test_msg = await asyncio.to_thread(
                run_pytest_harness,
                workspace_dir,
                target=target_arg,
            )
            if not test_ok:
                last_error = test_msg
                continue
        else:
            test_ok = True

        return GoldfishStepResult(
            step_id=step.step_id,
            file_path=step.file_path,
            success=True,
            syntax_ok=syntax_ok,
            test_ok=test_ok,
            retries=retries_used,
            input_tokens_est=last_tok_est,
        )

    return GoldfishStepResult(
        step_id=step.step_id,
        file_path=step.file_path,
        success=False,
        syntax_ok=syntax_ok,
        test_ok=test_ok,
        retries=retries_used,
        input_tokens_est=last_tok_est,
        error_summary=last_error,
    )


async def run_elephant_goldfish_pipeline(
    task: str,
    *,
    workspace_dir: str | Path | None = None,
    model: str = FAST_MODEL,
    ollama_host: str | None = None,
    llm_fn: Optional[LLMCallable] = None,
    progress_cb: Optional[ProgressCallback] = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> ElephantGoldfishResult:
    """Run full Elephant -> Goldfish -> Sandboxed Harness coding pipeline."""
    ws = resolve_sandbox_root(workspace_dir) if workspace_dir is not None else default_code_workspace()

    async def _emit(evt: dict[str, Any]) -> None:
        if progress_cb is not None:
            r = progress_cb(evt)
            if inspect.isawaitable(r):
                await r

    await _emit({"stage": "elephant_start", "workspace": str(ws)})
    spec = await generate_architect_spec(
        task,
        workspace_dir=ws,
        model=model,
        ollama_host=ollama_host,
        llm_fn=llm_fn,
    )
    await _emit(
        {
            "stage": "elephant_done",
            "spec_path": str(spec.spec_path),
            "steps": [s.file_path for s in spec.steps],
        }
    )

    step_results: list[GoldfishStepResult] = []
    for step in spec.steps:
        await _emit(
            {
                "stage": "goldfish_step_start",
                "step_id": step.step_id,
                "file_path": step.file_path,
                "title": step.title,
            }
        )
        res = await execute_goldfish_step(
            step,
            spec,
            workspace_dir=ws,
            model=model,
            ollama_host=ollama_host,
            llm_fn=llm_fn,
            max_retries=max_retries,
            progress_cb=progress_cb,
        )
        step_results.append(res)
        await _emit(
            {
                "stage": "goldfish_step_done",
                "step_id": step.step_id,
                "file_path": step.file_path,
                "success": res.success,
                "retries": res.retries,
                "input_tokens_est": res.input_tokens_est,
            }
        )

    await _emit({"stage": "harness_verify", "workspace": str(ws)})
    final_ok, final_test_out = await asyncio.to_thread(run_pytest_harness, ws)
    _, diff_out = await asyncio.to_thread(get_git_diff_preview, ws)
    all_steps_ok = all(r.success for r in step_results)
    passed = bool(all_steps_ok and final_ok)

    lines = [
        f"### Elephant–Goldfish Coding Run: {spec.title}",
        f"- **Architectural Spec**: `{spec.spec_path}`",
        f"- **Workspace**: `{ws}`",
        "",
        "| Step | File | Syntax | Tests | Retries | Input Est. | Status |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in step_results:
        st = "PASS" if r.success else f"FAIL ({r.error_summary[:60]})"
        lines.append(
            f"| {r.step_id} | `{r.file_path}` | {'OK' if r.syntax_ok else 'ERR'} | "
            f"{'OK' if r.test_ok else 'ERR'} | {r.retries} | ~{r.input_tokens_est} tok | {st} |"
        )
    lines.extend(
        [
            "",
            f"**Harness Verification**:\n```\n{final_test_out}\n```",
        ]
    )
    summary_md = "\n".join(lines)
    await _emit({"stage": "pipeline_done", "passed": passed})

    return ElephantGoldfishResult(
        spec=spec,
        step_results=step_results,
        final_test_output=final_test_out,
        diff_preview=diff_out,
        passed=passed,
        summary_markdown=summary_md,
    )


__all__ = [
    "DEFAULT_MAX_RETRIES",
    "ElephantGoldfishResult",
    "ElephantSpec",
    "GoldfishStepResult",
    "MAX_GOLDFISH_INPUT_TOKENS",
    "SpecStep",
    "estimate_tokens",
    "execute_goldfish_step",
    "generate_architect_spec",
    "parse_architect_spec",
    "run_elephant_goldfish_pipeline",
]
