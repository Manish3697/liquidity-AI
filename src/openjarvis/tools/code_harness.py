"""DeepSeek-harness-style sandboxed syntax check, test runner, and diff tools.

Runs cleanly inside ``~/LiquidityWorkspace`` (or the active project repo when
explicitly targeted) with strict path sandboxing and truncated outputs sized
for ``num_ctx=4096`` on RTX 4050 (6 GB VRAM).
"""

from __future__ import annotations

import json
import os
import py_compile
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

_MAX_OUTPUT_CHARS = 2400
_FORBIDDEN_ROOTS = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
)


def default_code_workspace() -> Path:
    """Return the default coding sandbox directory ``~/LiquidityWorkspace``."""
    ws = Path.home() / "LiquidityWorkspace"
    ws.mkdir(parents=True, exist_ok=True)
    return ws.resolve()


def resolve_sandbox_root(workspace_dir: str | Path | None = None) -> Path:
    """Resolve and validate the sandbox directory (rejecting OS system dirs)."""
    if workspace_dir:
        root = Path(workspace_dir).expanduser().resolve()
    else:
        root = default_code_workspace()

    lowered = str(root).lower()
    for forbidden in _FORBIDDEN_ROOTS:
        if lowered == forbidden or lowered.startswith(forbidden + "\\"):
            raise ValueError(f"Refusing to run code harness in system path: {root}")
    root.mkdir(parents=True, exist_ok=True)
    return root


def safe_resolve_workspace_path(
    file_path: str | Path,
    workspace_dir: str | Path | None = None,
) -> Path:
    """Resolve *file_path* strictly inside *workspace_dir* (no traversal escapes)."""
    root = resolve_sandbox_root(workspace_dir)
    candidate = Path(file_path).expanduser()
    resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError(f"Path '{file_path}' escapes sandbox root '{root}'")
    return resolved


def write_code_file_safe(
    file_path: str | Path,
    content: str,
    workspace_dir: str | Path | None = None,
) -> Path:
    """Write *content* to a file strictly inside *workspace_dir*."""
    target = safe_resolve_workspace_path(file_path, workspace_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _truncate(text: str, limit: int = _MAX_OUTPUT_CHARS) -> str:
    clean = (text or "").strip()
    if len(clean) <= limit:
        return clean
    half = limit // 2 - 20
    return f"{clean[:half]}\n... [truncated] ...\n{clean[-half:]}"


def run_syntax_check(
    file_path: str | Path,
    *,
    workspace_dir: str | Path | None = None,
) -> tuple[bool, str]:
    """Verify syntax for ``.py`` (py_compile), ``.ts/.tsx`` (tsc --noEmit), ``.js``, or ``.json``."""
    target = safe_resolve_workspace_path(file_path, workspace_dir)
    if not target.is_file():
        return False, f"File not found: {target}"

    suffix = target.suffix.lower()
    if suffix == ".py":
        try:
            py_compile.compile(str(target), doraise=True)
            return True, f"Python syntax OK: {target.name}"
        except py_compile.PyCompileError as exc:
            return False, _truncate(f"Python syntax error in {target.name}:\n{exc.msg}")
        except Exception as exc:
            return False, _truncate(f"Python compile error in {target.name}: {exc}")

    if suffix == ".json":
        try:
            json.loads(target.read_text(encoding="utf-8"))
            return True, f"JSON syntax OK: {target.name}"
        except Exception as exc:
            return False, _truncate(f"JSON syntax error in {target.name}: {exc}")

    if suffix in (".ts", ".tsx"):
        root = resolve_sandbox_root(workspace_dir)
        tsconfig = root / "tsconfig.json"
        if not tsconfig.is_file() and (root / "frontend" / "tsconfig.json").is_file():
            root = root / "frontend"
        tsc_bin = shutil.which("tsc")
        local_tsc = root / "node_modules" / ".bin" / ("tsc.cmd" if os.name == "nt" else "tsc")
        exe = str(local_tsc) if local_tsc.is_file() else tsc_bin
        if not exe:
            return True, f"Skipped tsc (compiler unavailable in sandbox) for {target.name}"
        cmd = [exe, "--noEmit"] if (root / "tsconfig.json").is_file() else [exe, "--noEmit", str(target)]
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=45,
        )
        out = _truncate((proc.stdout or "") + "\n" + (proc.stderr or ""))
        return (proc.returncode == 0), (out or f"tsc --noEmit passed ({target.name})")

    if suffix in (".js", ".mjs", ".cjs"):
        node_bin = shutil.which("node")
        if not node_bin:
            return True, f"Skipped node --check (node unavailable) for {target.name}"
        proc = subprocess.run(
            [node_bin, "--check", str(target)],
            cwd=str(target.parent),
            capture_output=True,
            text=True,
            timeout=15,
        )
        out = _truncate((proc.stdout or "") + "\n" + (proc.stderr or ""))
        return (proc.returncode == 0), (out or f"JS syntax OK: {target.name}")

    return True, f"No dedicated syntax compiler for '{suffix or 'unknown'}'; file present: {target.name}"


def run_pytest_harness(
    workspace_dir: str | Path | None = None,
    *,
    target: str = "",
    timeout_sec: int = 45,
) -> tuple[bool, str]:
    """Run ``pytest -q`` inside the sandboxed workspace/project directory."""
    root = resolve_sandbox_root(workspace_dir)
    cmd = [sys.executable, "-m", "pytest", "-q"]
    if target and target.strip():
        resolved_target = safe_resolve_workspace_path(target.strip(), root)
        cmd.append(str(resolved_target))

    env = dict(os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    pp_parts = [str(root)]
    src_dir = root / "src"
    if src_dir.is_dir():
        pp_parts.append(str(src_dir))
    if existing_pp:
        pp_parts.append(existing_pp)
    env["PYTHONPATH"] = os.pathsep.join(pp_parts)

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=max(5, int(timeout_sec)),
        )
    except subprocess.TimeoutExpired:
        return False, f"pytest timed out after {timeout_sec}s in {root}"
    except Exception as exc:
        return False, f"Failed running pytest in {root}: {exc}"

    combined = _truncate(((proc.stdout or "") + "\n" + (proc.stderr or "")).strip())
    # pytest exit code 5 means "no tests collected" — report clearly as info when target wasn't specified
    if proc.returncode == 0:
        return True, combined or f"pytest passed in {root}"
    if proc.returncode == 5 and not target:
        return True, f"No pytest test files found in {root} (exit 5)"
    return False, combined or f"pytest failed with exit code {proc.returncode}"


def get_git_diff_preview(
    workspace_dir: str | Path | None = None,
    *,
    file_path: str = "",
    max_chars: int = _MAX_OUTPUT_CHARS,
) -> tuple[bool, str]:
    """Return concise ``git status -s`` and ``git diff`` inside a repository/workspace."""
    root = resolve_sandbox_root(workspace_dir)
    git_bin = shutil.which("git")
    if not git_bin:
        return False, "git executable not found on PATH"

    probe = subprocess.run(
        [git_bin, "rev-parse", "--is-inside-work-tree"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=5,
    )
    if probe.returncode != 0:
        return True, f"Workspace '{root}' is not a git repository (no diff to show)."

    status_proc = subprocess.run(
        [git_bin, "status", "--short"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=10,
    )
    diff_cmd = [git_bin, "diff"]
    if file_path and file_path.strip():
        resolved = safe_resolve_workspace_path(file_path.strip(), root)
        diff_cmd.extend(["--", str(resolved)])
    diff_proc = subprocess.run(
        diff_cmd,
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=10,
    )
    text = f"Status:\n{(status_proc.stdout or '(clean)').strip()}\n\nDiff:\n{(diff_proc.stdout or '(no unstaged changes)').strip()}"
    return True, _truncate(text, limit=min(int(max_chars or _MAX_OUTPUT_CHARS), _MAX_OUTPUT_CHARS))


@ToolRegistry.register("run_workspace_tests")
class RunWorkspaceTestsTool(BaseTool):
    """Run pytest inside ~/LiquidityWorkspace or a safe project directory."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="run_workspace_tests",
            description=(
                "Run pytest unit tests safely inside ~/LiquidityWorkspace or the active project "
                "repository, returning concise pass/fail results and truncated tracebacks."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "workspace_dir": {
                        "type": "string",
                        "description": "Optional sandbox/repo directory (defaults to ~/LiquidityWorkspace).",
                    },
                    "target": {
                        "type": "string",
                        "description": "Optional relative test file or directory path.",
                    },
                    "timeout_sec": {
                        "type": "integer",
                        "default": 45,
                    },
                },
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            ok, out = run_pytest_harness(
                kwargs.get("workspace_dir") or None,
                target=str(kwargs.get("target") or ""),
                timeout_sec=int(kwargs.get("timeout_sec") or 45),
            )
            return ToolResult(tool_name="run_workspace_tests", success=ok, content=out)
        except Exception as exc:
            return ToolResult(tool_name="run_workspace_tests", success=False, content=str(exc))


@ToolRegistry.register("check_code_syntax")
class CheckCodeSyntaxTool(BaseTool):
    """Run py_compile, tsc --noEmit, or node --check on a sandboxed file."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="check_code_syntax",
            description=(
                "Check syntax cleanly for a Python (.py via py_compile), TypeScript (.ts/.tsx via "
                "tsc --noEmit), JavaScript (.js), or JSON file inside ~/LiquidityWorkspace."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "Relative or sandboxed file path to validate.",
                    },
                    "workspace_dir": {
                        "type": "string",
                        "description": "Optional sandbox directory (defaults to ~/LiquidityWorkspace).",
                    },
                },
                "required": ["file_path"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            fp = str(kwargs.get("file_path") or "").strip()
            if not fp:
                return ToolResult(
                    tool_name="check_code_syntax",
                    success=False,
                    content="Missing required 'file_path' parameter.",
                )
            ok, out = run_syntax_check(fp, workspace_dir=kwargs.get("workspace_dir") or None)
            return ToolResult(tool_name="check_code_syntax", success=ok, content=out)
        except Exception as exc:
            return ToolResult(tool_name="check_code_syntax", success=False, content=str(exc))


@ToolRegistry.register("preview_git_diff")
class PreviewGitDiffTool(BaseTool):
    """Preview concise git status and diff inside a sandboxed repository."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="preview_git_diff",
            description="Preview concise git status and diff inside the active repo or workspace.",
            parameters={
                "type": "object",
                "properties": {
                    "repo_dir": {
                        "type": "string",
                        "description": "Repository directory path (defaults to current project or workspace).",
                    },
                    "file_path": {
                        "type": "string",
                        "description": "Optional file path filter.",
                    },
                },
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            repo_dir = kwargs.get("repo_dir") or str(Path.cwd())
            ok, out = get_git_diff_preview(
                repo_dir,
                file_path=str(kwargs.get("file_path") or ""),
            )
            return ToolResult(tool_name="preview_git_diff", success=ok, content=out)
        except Exception as exc:
            return ToolResult(tool_name="preview_git_diff", success=False, content=str(exc))


__all__ = [
    "CheckCodeSyntaxTool",
    "PreviewGitDiffTool",
    "RunWorkspaceTestsTool",
    "default_code_workspace",
    "get_git_diff_preview",
    "resolve_sandbox_root",
    "run_pytest_harness",
    "run_syntax_check",
    "safe_resolve_workspace_path",
    "write_code_file_safe",
]
