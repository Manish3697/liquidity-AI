"""Safe Windows 11 OS tools — local file search, app/file launch, sandboxed workspace writes, and clipboard."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.security.file_policy import is_sensitive_file
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

# Heavy system/build folders skipped during local file search
_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        "dist",
        "build",
        "target",
        "$recycle.bin",
        "system volume information",
        "appdata",
    }
)

# Explicit allowlist of safe Windows desktop applications
_ALLOWED_APPS: Dict[str, str] = {
    "notepad": "notepad.exe",
    "calc": "calc.exe",
    "calculator": "calc.exe",
    "explorer": "explorer.exe",
    "code": "code",
    "vscode": "code",
    "mspaint": "mspaint.exe",
    "paint": "mspaint.exe",
    "wt": "wt.exe",
    "chrome": "chrome.exe",
    "taskmgr": "taskmgr.exe",
}

# File extensions blocked from direct execution via open_file_or_app
_BLOCKED_EXEC_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".exe",
        ".bat",
        ".cmd",
        ".ps1",
        ".psm1",
        ".psd1",
        ".vbs",
        ".vbe",
        ".js",
        ".jse",
        ".wsf",
        ".wsh",
        ".msi",
        ".msp",
        ".msu",
        ".scr",
        ".reg",
        ".com",
        ".pif",
        ".hta",
        ".cpl",
        ".inf",
        ".lnk",
        ".dll",
        ".sys",
    }
)

# Allowed extensions for sandboxed workspace / Desktop file writes
_ALLOWED_WRITE_EXTENSIONS: frozenset[str] = frozenset(
    {".md", ".txt", ".csv", ".json", ".py"}
)

_MAX_WRITE_BYTES = 5 * 1024 * 1024  # 5 MB
_MAX_CLIPBOARD_BYTES = 1 * 1024 * 1024  # 1 MB
_MAX_SEARCH_RESULTS = 100

# Destructive commands, registry keys/tools, and unallowlisted system utilities
_DANGEROUS_PATTERN = re.compile(
    r"(?:^|[\s\\/\"'])("
    r"reg|regedit|regsvr32|hklm|hkcu|hkcr|hkey_[a-z_]+|"
    r"cmd(?:\.exe)?|powershell(?:\.exe)?|pwsh(?:\.exe)?|"
    r"diskpart|bcdedit|format|rmdir|remove-item|move-item|rename-item|"
    r"takeown|icacls|schtasks|sc(?:\.exe)?|netsh|shutdown|"
    r"restart-computer|stop-computer|cipher|sdelete|wmic|"
    r"windows[/\\]system32|windows[/\\]syswow64"
    r")(?:$|[\s\\/\"':])",
    re.IGNORECASE,
)

_SHELL_META_PATTERN = re.compile(r"[;&|`><\x00\r\n]|\$\(")


def _format_size(size_bytes: int | None) -> str:
    """Format byte counts into concise human-readable units."""
    if size_bytes is None:
        return "unknown size"
    value = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size_bytes} B"


def _default_search_roots() -> List[Path]:
    """Return deduplicated user search roots (Desktop, Documents, Downloads)."""
    home = Path.home()
    candidates = [
        home / "Desktop",
        home / "Documents",
        home / "Downloads",
        Path(r"C:\Users\itzma\Downloads"),
    ]
    roots: List[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        try:
            key = os.path.normcase(str(candidate.resolve(strict=False)))
        except OSError:
            key = os.path.normcase(str(candidate))
        if key in seen:
            continue
        if candidate.exists() and candidate.is_dir():
            seen.add(key)
            roots.append(candidate)
    return roots


def _resolve_workspace_root(folder: str = "workspace") -> Path:
    """Resolve the sandboxed destination root ('workspace' or 'desktop')."""
    normalized = (folder or "workspace").strip().lower()
    home = Path.home()
    if normalized == "workspace":
        return home / "LiquidityWorkspace"
    if normalized == "desktop":
        return home / "Desktop"
    raise ValueError(
        f"Invalid folder {folder!r}. Only 'workspace' (~/LiquidityWorkspace) "
        "and 'desktop' (~/Desktop) are permitted."
    )


def _normalize_app_key(target: str) -> str:
    """Normalize an application name/exe string for allowlist lookup."""
    cleaned = target.strip().strip('"').strip("'").lower()
    if cleaned.endswith(".exe"):
        cleaned = cleaned[:-4]
    return cleaned


def _check_safe_target(target: str) -> Optional[str]:
    """Return an error message if *target* contains unsafe patterns or commands."""
    if not target or not isinstance(target, str) or not target.strip():
        return "Target path or application name must not be empty."
    if _SHELL_META_PATTERN.search(target):
        return (
            "Safety guardrail blocked shell metacharacters or control "
            "characters in target."
        )
    if _DANGEROUS_PATTERN.search(target):
        return (
            "Safety guardrail blocked potentially destructive, system, or "
            "registry target."
        )
    return None


def find_local_file(
    query: str,
    extension: Optional[str] = None,
    max_results: int = 15,
    *,
    search_roots: Optional[Sequence[Path]] = None,
) -> ToolResult:
    """Search Desktop, Documents, and Downloads for matching files or folders.

    Skips heavy build/system folders (``.git``, ``node_modules``, ``.venv``,
    ``__pycache__``, etc.) and returns full paths with file sizes.
    """
    if not query or not isinstance(query, str) or not query.strip():
        return ToolResult(
            tool_name="find_local_file",
            content="Search query must not be empty.",
            success=False,
        )

    needle = query.strip().lower()
    norm_ext: Optional[str] = None
    if extension is not None and str(extension).strip():
        norm_ext = "." + str(extension).strip().lower().lstrip(".")

    try:
        limit = max(1, min(int(max_results), _MAX_SEARCH_RESULTS))
    except (TypeError, ValueError):
        limit = 15

    roots = (
        [Path(r) for r in search_roots if Path(r).exists() and Path(r).is_dir()]
        if search_roots is not None
        else _default_search_roots()
    )
    if not roots:
        return ToolResult(
            tool_name="find_local_file",
            content="No searchable user directories found (Desktop, Documents, Downloads).",
            success=False,
        )

    matches: List[Dict[str, Any]] = []
    seen_paths: set[str] = set()

    for root in roots:
        if len(matches) >= limit:
            break
        try:
            root_resolved = str(root.resolve())
        except OSError:
            root_resolved = str(root)

        for dirpath, dirnames, filenames in os.walk(root_resolved, followlinks=False):
            # Prune heavy or hidden system folders in-place before descending
            pruned_dirs: List[str] = []
            for dname in dirnames:
                lowered = dname.lower()
                if lowered in _SKIP_DIRS:
                    continue
                full_dir = Path(dirpath) / dname
                if full_dir.is_symlink():
                    continue
                pruned_dirs.append(dname)
                if norm_ext is None and needle in lowered:
                    norm_key = os.path.normcase(str(full_dir))
                    if norm_key not in seen_paths:
                        seen_paths.add(norm_key)
                        matches.append(
                            {
                                "path": str(full_dir),
                                "type": "dir",
                                "size_bytes": None,
                                "size_human": "<DIR>",
                            }
                        )
                        if len(matches) >= limit:
                            break
            dirnames[:] = pruned_dirs
            if len(matches) >= limit:
                break

            for fname in filenames:
                lowered = fname.lower()
                if norm_ext is not None and not lowered.endswith(norm_ext):
                    continue
                if needle not in lowered:
                    # Also allow matching against relative path when query contains separators
                    full_candidate = Path(dirpath) / fname
                    rel_lower = str(full_candidate).lower()
                    if needle not in rel_lower:
                        continue
                else:
                    full_candidate = Path(dirpath) / fname

                norm_key = os.path.normcase(str(full_candidate))
                if norm_key in seen_paths:
                    continue
                seen_paths.add(norm_key)
                try:
                    size_bytes: int | None = full_candidate.stat().st_size
                except OSError:
                    size_bytes = None
                matches.append(
                    {
                        "path": str(full_candidate),
                        "type": "file",
                        "size_bytes": size_bytes,
                        "size_human": _format_size(size_bytes),
                    }
                )
                if len(matches) >= limit:
                    break

    if not matches:
        ext_hint = f" with extension {norm_ext}" if norm_ext else ""
        return ToolResult(
            tool_name="find_local_file",
            content=f"No files or folders matching {query!r}{ext_hint} were found.",
            success=True,
            metadata={"matches": [], "count": 0},
        )

    lines = [
        f"Found {len(matches)} match(es) for {query!r}:",
    ]
    for item in matches:
        tag = "[DIR]" if item["type"] == "dir" else "[FILE]"
        lines.append(f"{tag} {item['path']} ({item['size_human']})")

    return ToolResult(
        tool_name="find_local_file",
        content="\n".join(lines),
        success=True,
        metadata={
            "matches": matches,
            "count": len(matches),
            "roots_searched": [str(r) for r in roots],
        },
    )


def open_file_or_app(target: str) -> ToolResult:
    """Safely open an existing local file/folder or launch an allowlisted Windows app."""
    guard_err = _check_safe_target(target)
    if guard_err:
        return ToolResult(
            tool_name="open_file_or_app",
            content=guard_err,
            success=False,
        )

    raw_target = target.strip().strip('"').strip("'")
    app_key = _normalize_app_key(raw_target)

    # 1. Check allowlisted safe Windows applications
    if app_key in _ALLOWED_APPS:
        exe_cmd = _ALLOWED_APPS[app_key]
        resolved_bin = shutil.which(exe_cmd)
        try:
            if resolved_bin:
                subprocess.Popen(
                    [resolved_bin],
                    shell=False,
                    start_new_session=True,
                )
            else:
                startfile = getattr(os, "startfile", None)
                if startfile is None:
                    return ToolResult(
                        tool_name="open_file_or_app",
                        content=(
                            f"Application {app_key!r} could not be located on PATH "
                            "and os.startfile is unavailable on this platform."
                        ),
                        success=False,
                    )
                startfile(exe_cmd)
        except OSError as exc:
            return ToolResult(
                tool_name="open_file_or_app",
                content=f"Failed to launch application {app_key!r}: {exc}",
                success=False,
            )

        return ToolResult(
            tool_name="open_file_or_app",
            content=f"Launched allowlisted application: {exe_cmd}",
            success=True,
            metadata={"mode": "app", "app": app_key, "executable": resolved_bin or exe_cmd},
        )

    # 2. Otherwise target must be an existing safe local file or folder
    path = Path(raw_target).expanduser()
    if is_sensitive_file(path):
        return ToolResult(
            tool_name="open_file_or_app",
            content=f"Safety guardrail denied opening sensitive file: {raw_target}",
            success=False,
        )

    if not path.exists():
        allowed_list = ", ".join(sorted({"notepad", "calc", "explorer", "code", "mspaint", "wt", "chrome", "taskmgr"}))
        return ToolResult(
            tool_name="open_file_or_app",
            content=(
                f"Target {raw_target!r} does not exist as a local path and is not "
                f"in the allowlisted applications ({allowed_list})."
            ),
            success=False,
        )

    resolved = path.resolve()
    if resolved.is_file() and resolved.suffix.lower() in _BLOCKED_EXEC_EXTENSIONS:
        return ToolResult(
            tool_name="open_file_or_app",
            content=(
                f"Safety guardrail blocked executing {resolved.suffix} file directly: "
                f"{resolved}"
            ),
            success=False,
        )

    startfile = getattr(os, "startfile", None)
    if startfile is None:
        return ToolResult(
            tool_name="open_file_or_app",
            content="os.startfile() is only available on Windows.",
            success=False,
        )

    try:
        startfile(str(resolved))
    except OSError as exc:
        return ToolResult(
            tool_name="open_file_or_app",
            content=f"Failed to open {resolved}: {exc}",
            success=False,
        )

    return ToolResult(
        tool_name="open_file_or_app",
        content=f"Opened local target via Windows Shell: {resolved}",
        success=True,
        metadata={"mode": "path", "path": str(resolved)},
    )


def write_workspace_file(
    filename: str,
    content: str,
    folder: str = "workspace",
) -> ToolResult:
    """Safely create or update .md, .txt, .csv, .json, or .py inside ~/LiquidityWorkspace or Desktop."""
    if not filename or not isinstance(filename, str) or not filename.strip():
        return ToolResult(
            tool_name="write_workspace_file",
            content="Filename must not be empty.",
            success=False,
        )
    if content is None or not isinstance(content, str):
        return ToolResult(
            tool_name="write_workspace_file",
            content="Content must be a string.",
            success=False,
        )

    try:
        base_dir = _resolve_workspace_root(folder)
    except ValueError as exc:
        return ToolResult(
            tool_name="write_workspace_file",
            content=str(exc),
            success=False,
        )

    raw_name = filename.strip()
    if "\x00" in raw_name or raw_name.startswith(("/", "\\")):
        return ToolResult(
            tool_name="write_workspace_file",
            content="Safety guardrail blocked invalid or absolute path.",
            success=False,
        )

    rel_path = Path(raw_name)
    if rel_path.is_absolute() or rel_path.drive or ".." in rel_path.parts:
        return ToolResult(
            tool_name="write_workspace_file",
            content=(
                f"Safety guardrail blocked path traversal outside {base_dir}: "
                f"{filename!r}"
            ),
            success=False,
        )

    ext = rel_path.suffix.lower()
    if ext not in _ALLOWED_WRITE_EXTENSIONS:
        allowed_exts = ", ".join(sorted(_ALLOWED_WRITE_EXTENSIONS))
        return ToolResult(
            tool_name="write_workspace_file",
            content=(
                f"Unsupported file extension {ext!r}. Allowed extensions: {allowed_exts}."
            ),
            success=False,
        )

    base_resolved = base_dir.resolve(strict=False)
    target_path = (base_dir / rel_path).resolve(strict=False)
    if target_path == base_resolved or not target_path.is_relative_to(base_resolved):
        return ToolResult(
            tool_name="write_workspace_file",
            content=(
                f"Safety guardrail blocked writing outside {base_resolved}: "
                f"{filename!r}"
            ),
            success=False,
        )

    if is_sensitive_file(target_path):
        return ToolResult(
            tool_name="write_workspace_file",
            content=f"Safety guardrail blocked writing sensitive file: {filename!r}",
            success=False,
        )

    encoded = content.encode("utf-8")
    if len(encoded) > _MAX_WRITE_BYTES:
        return ToolResult(
            tool_name="write_workspace_file",
            content=(
                f"Content exceeds maximum allowed size ({len(encoded)} > "
                f"{_MAX_WRITE_BYTES} bytes)."
            ),
            success=False,
        )

    # Check existing path segments inside base_dir are not symlinks
    check_cursor = target_path
    while check_cursor != base_resolved and check_cursor != check_cursor.parent:
        if check_cursor.exists() and check_cursor.is_symlink():
            return ToolResult(
                tool_name="write_workspace_file",
                content="Safety guardrail blocked writing through a symlink.",
                success=False,
            )
        check_cursor = check_cursor.parent

    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        existed = target_path.exists()
        target_path.write_text(content, encoding="utf-8")
    except OSError as exc:
        return ToolResult(
            tool_name="write_workspace_file",
            content=f"Failed to write workspace file {target_path}: {exc}",
            success=False,
        )

    verb = "Updated" if existed else "Created"
    return ToolResult(
        tool_name="write_workspace_file",
        content=f"{verb} {target_path} ({len(encoded)} bytes).",
        success=True,
        metadata={
            "path": str(target_path),
            "folder": (folder or "workspace").strip().lower(),
            "bytes": len(encoded),
            "updated": existed,
        },
    )


def clipboard_tool(
    action: str = "read",
    text: Optional[str] = None,
) -> ToolResult:
    """Read or write the Windows clipboard using native PowerShell cmdlets."""
    normalized_action = (action or "read").strip().lower()
    if normalized_action not in ("read", "write"):
        return ToolResult(
            tool_name="clipboard_tool",
            content=f"Invalid clipboard action {action!r}. Use 'read' or 'write'.",
            success=False,
        )

    ps_bin = shutil.which("powershell.exe") or shutil.which("powershell") or "powershell.exe"

    if normalized_action == "read":
        cmd = [
            ps_bin,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-Clipboard -Raw",
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return ToolResult(
                tool_name="clipboard_tool",
                content=f"Clipboard read failed: {exc}",
                success=False,
            )

        if proc.returncode != 0:
            err = (proc.stderr or "").strip() or f"exit code {proc.returncode}"
            return ToolResult(
                tool_name="clipboard_tool",
                content=f"Clipboard read failed: {err}",
                success=False,
            )

        # PowerShell emits a trailing newline after Get-Clipboard -Raw
        clip_text = proc.stdout
        if clip_text.endswith("\r\n"):
            clip_text = clip_text[:-2]
        elif clip_text.endswith("\n"):
            clip_text = clip_text[:-1]

        return ToolResult(
            tool_name="clipboard_tool",
            content=clip_text if clip_text else "(Clipboard is empty.)",
            success=True,
            metadata={"action": "read", "text": clip_text, "length": len(clip_text)},
        )

    # action == "write"
    if text is None or not isinstance(text, str):
        return ToolResult(
            tool_name="clipboard_tool",
            content="Parameter 'text' is required when action='write'.",
            success=False,
        )

    encoded = text.encode("utf-8")
    if len(encoded) > _MAX_CLIPBOARD_BYTES:
        return ToolResult(
            tool_name="clipboard_tool",
            content=(
                f"Clipboard text too large ({len(encoded)} > {_MAX_CLIPBOARD_BYTES} bytes)."
            ),
            success=False,
        )

    cmd = [
        ps_bin,
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        (
            "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
            "$value = [Console]::In.ReadToEnd(); "
            "Set-Clipboard -Value $value"
        ),
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return ToolResult(
            tool_name="clipboard_tool",
            content=f"Clipboard write failed: {exc}",
            success=False,
        )

    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or f"exit code {proc.returncode}"
        return ToolResult(
            tool_name="clipboard_tool",
            content=f"Clipboard write failed: {err}",
            success=False,
        )

    return ToolResult(
        tool_name="clipboard_tool",
        content=f"Copied {len(text)} character(s) to the Windows clipboard.",
        success=True,
        metadata={"action": "write", "length": len(text)},
    )


@ToolRegistry.register("find_local_file")
class FindLocalFileTool(BaseTool):
    """Search user folders (Desktop, Documents, Downloads) for files or folders."""

    tool_id = "find_local_file"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="find_local_file",
            description=(
                "Search Desktop, Documents, and Downloads for local files or folders "
                "matching a query string (skipping heavy build/VCS folders like .git, "
                "node_modules, .venv, __pycache__) and return full paths with sizes."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Filename, partial name, or folder keyword to search for.",
                    },
                    "extension": {
                        "type": "string",
                        "description": "Optional file extension filter (e.g. 'py', '.md', '.pdf').",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of matches to return (default 15, max 100).",
                    },
                },
                "required": ["query"],
            },
            category="filesystem",
            required_capabilities=["file:read"],
        )

    def execute(self, **params: Any) -> ToolResult:
        return find_local_file(
            query=params.get("query", ""),
            extension=params.get("extension"),
            max_results=params.get("max_results", 15),
        )


@ToolRegistry.register("open_file_or_app")
class OpenFileOrAppTool(BaseTool):
    """Open an existing local file/folder or launch an allowlisted Windows app."""

    tool_id = "open_file_or_app"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="open_file_or_app",
            description=(
                "Safely open an existing local file or folder via Windows Shell, or "
                "launch an allowlisted Windows application (notepad, calc, explorer, "
                "code, mspaint, wt, chrome, taskmgr)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": (
                            "Full path to an existing file/folder OR an allowlisted app name "
                            "(notepad, calc, explorer, code, mspaint, wt, chrome, taskmgr)."
                        ),
                    },
                },
                "required": ["target"],
            },
            category="system",
            required_capabilities=["file:read"],
        )

    def execute(self, **params: Any) -> ToolResult:
        return open_file_or_app(target=params.get("target", ""))


@ToolRegistry.register("write_workspace_file")
class WriteWorkspaceFileTool(BaseTool):
    """Safely create or update .md, .txt, .csv, .json, or .py files in workspace or Desktop."""

    tool_id = "write_workspace_file"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="write_workspace_file",
            description=(
                "Safely create or update .md, .txt, .csv, .json, or .py files inside "
                "~/LiquidityWorkspace (folder='workspace', default) or Desktop "
                "(folder='desktop'). Blocks any path traversal outside those folders."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": (
                            "Relative filename (e.g. 'notes.md' or 'reports/summary.csv') "
                            "ending in .md, .txt, .csv, .json, or .py."
                        ),
                    },
                    "content": {
                        "type": "string",
                        "description": "Text content to write to the file.",
                    },
                    "folder": {
                        "type": "string",
                        "description": "Target directory: 'workspace' (default) or 'desktop'.",
                    },
                },
                "required": ["filename", "content"],
            },
            category="filesystem",
            required_capabilities=["file:write"],
        )

    def execute(self, **params: Any) -> ToolResult:
        return write_workspace_file(
            filename=params.get("filename", ""),
            content=params.get("content", ""),
            folder=params.get("folder", "workspace"),
        )


@ToolRegistry.register("clipboard_tool")
class ClipboardTool(BaseTool):
    """Read or write text on the Windows clipboard via PowerShell."""

    tool_id = "clipboard_tool"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="clipboard_tool",
            description=(
                "Read the current Windows clipboard text (action='read') or copy text "
                "to the Windows clipboard (action='write')."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "description": "Clipboard operation: 'read' (default) or 'write'.",
                    },
                    "text": {
                        "type": "string",
                        "description": "Text to copy to the clipboard when action='write'.",
                    },
                },
            },
            category="system",
        )

    def execute(self, **params: Any) -> ToolResult:
        return clipboard_tool(
            action=params.get("action", "read"),
            text=params.get("text"),
        )


__all__ = [
    "ClipboardTool",
    "FindLocalFileTool",
    "OpenFileOrAppTool",
    "WriteWorkspaceFileTool",
    "clipboard_tool",
    "find_local_file",
    "open_file_or_app",
    "write_workspace_file",
]
