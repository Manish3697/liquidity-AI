"""Unit tests for Phase 3A Windows OS tools (src/openjarvis/tools/windows_os.py)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from openjarvis.tools.windows_os import (
    ClipboardTool,
    FindLocalFileTool,
    OpenFileOrAppTool,
    WriteWorkspaceFileTool,
    clipboard_tool,
    find_largest_files,
    find_local_file,
    get_system_info,
    open_file_or_app,
    write_workspace_file,
)


class TestRegistrationAndSpecs:
    """Verify ToolRegistry registration and default serve availability."""

    def test_tools_registered_in_registry(self):
        import importlib
        import openjarvis.tools as tools_pkg
        from openjarvis.core.registry import ToolRegistry

        if not ToolRegistry.keys():
            importlib.reload(tools_pkg)
            import openjarvis.tools.windows_os as win_mod
            importlib.reload(win_mod)

        for name in (
            "find_local_file",
            "find_largest_files",
            "open_file_or_app",
            "write_workspace_file",
            "clipboard_tool",
            "get_system_info",
        ):
            assert ToolRegistry.contains(name), f"{name} missing from ToolRegistry"

    def test_build_serve_tools_includes_windows_tools_on_nt(self, monkeypatch):
        import importlib
        import openjarvis.tools.windows_os as win_mod
        from openjarvis.cli.serve import _build_serve_tools
        from openjarvis.core.config import JarvisConfig
        from openjarvis.core.registry import ToolRegistry

        if not ToolRegistry.contains("find_local_file"):
            importlib.reload(win_mod)

        monkeypatch.setattr(os, "name", "nt")
        tools = _build_serve_tools(JarvisConfig(), engine=None, model_name="")
        names = {t.spec.name for t in tools}
        assert {
            "find_local_file",
            "find_largest_files",
            "open_file_or_app",
            "write_workspace_file",
            "clipboard_tool",
            "get_system_info",
        }.issubset(names)

    def test_tool_specs_and_wrappers(self):
        assert FindLocalFileTool().spec.name == "find_local_file"
        assert OpenFileOrAppTool().spec.name == "open_file_or_app"
        assert WriteWorkspaceFileTool().spec.name == "write_workspace_file"
        assert ClipboardTool().spec.name == "clipboard_tool"


class TestFindLocalFile:
    """Tests for find_local_file search, skipping, extension filter, and limits."""

    def test_finds_files_and_folders_and_skips_heavy_dirs(self, tmp_path: Path):
        desktop = tmp_path / "Desktop"
        docs = tmp_path / "Documents"
        desktop.mkdir()
        docs.mkdir()

        # Matching file and folder
        report = desktop / "liquidity_report.md"
        report.write_text("# Report\nhello", encoding="utf-8")
        proj_dir = docs / "LiquidityNotes"
        proj_dir.mkdir()

        # Heavy ignored directories containing matching names that MUST be skipped
        for ignored in (".git", "node_modules", ".venv", "__pycache__"):
            bad_dir = docs / ignored
            bad_dir.mkdir()
            (bad_dir / "liquidity_ignored.txt").write_text("skip", encoding="utf-8")

        res = find_local_file("liquidity", search_roots=[desktop, docs])
        assert res.success is True
        matches = res.metadata["matches"]
        found_paths = {Path(m["path"]) for m in matches}
        assert report in found_paths
        assert proj_dir in found_paths
        for m in matches:
            assert ".git" not in m["path"]
            assert "node_modules" not in m["path"]
            assert ".venv" not in m["path"]
            assert "__pycache__" not in m["path"]
        assert "B)" in res.content or "KB)" in res.content

    def test_extension_filter_and_max_results(self, tmp_path: Path):
        folder = tmp_path / "Downloads"
        folder.mkdir()
        for i in range(5):
            (folder / f"notes_{i}.py").write_text("print(1)", encoding="utf-8")
            (folder / f"notes_{i}.txt").write_text("text", encoding="utf-8")

        res = find_local_file("notes", extension="py", max_results=3, search_roots=[folder])
        assert res.success is True
        matches = res.metadata["matches"]
        assert len(matches) == 3
        assert all(m["path"].endswith(".py") for m in matches)

    def test_empty_query_rejected(self):
        res = find_local_file("   ")
        assert res.success is False


class TestOpenFileOrApp:
    """Tests for allowlisted app launching, os.startfile, and guardrails."""

    @pytest.mark.parametrize(
        "app_name,expected_exe",
        [
            ("notepad", "notepad.exe"),
            ("calc", "calc.exe"),
            ("explorer", "explorer.exe"),
            ("code", "code"),
            ("mspaint", "mspaint.exe"),
            ("wt", "wt.exe"),
            ("chrome", "chrome.exe"),
            ("taskmgr", "taskmgr.exe"),
        ],
    )
    def test_allowlisted_apps_launch_safely(self, monkeypatch, app_name, expected_exe):
        launched = []
        monkeypatch.setattr("openjarvis.tools.windows_os.shutil.which", lambda cmd: f"C:\\Mock\\{cmd}")
        monkeypatch.setattr(
            "openjarvis.tools.windows_os.subprocess.Popen",
            lambda args, **kwargs: launched.append((args, kwargs)) or MagicMock(),
        )

        res = open_file_or_app(app_name)
        assert res.success is True, res.content
        assert launched
        assert expected_exe in launched[0][0][0]
        assert launched[0][1].get("shell") is False

    def test_opens_existing_safe_file_and_folder_via_startfile(self, tmp_path: Path, monkeypatch):
        opened = []
        monkeypatch.setattr(os, "startfile", lambda p: opened.append(p), raising=False)

        doc = tmp_path / "summary.txt"
        doc.write_text("hi", encoding="utf-8")
        res_file = open_file_or_app(str(doc))
        assert res_file.success is True
        assert opened[-1] == str(doc.resolve())

        res_dir = open_file_or_app(str(tmp_path))
        assert res_dir.success is True
        assert opened[-1] == str(tmp_path.resolve())

    @pytest.mark.parametrize(
        "blocked_target",
        [
            "regedit",
            "reg add HKCU\\Software\\Test",
            "cmd.exe",
            "powershell",
            "notepad & del secret.txt",
            "notepad; calc",
            "unknown_malware_app",
        ],
    )
    def test_blocks_unsafe_apps_registry_and_shell_injection(self, blocked_target):
        res = open_file_or_app(blocked_target)
        assert res.success is False

    def test_blocks_dangerous_extensions_and_sensitive_files(self, tmp_path: Path):
        bat = tmp_path / "payload.bat"
        bat.write_text("@echo off", encoding="utf-8")
        assert open_file_or_app(str(bat)).success is False

        reg = tmp_path / "tweak.reg"
        reg.write_text("Windows Registry Editor", encoding="utf-8")
        assert open_file_or_app(str(reg)).success is False

        env = tmp_path / ".env"
        env.write_text("SECRET=123", encoding="utf-8")
        assert open_file_or_app(str(env)).success is False


class TestWriteWorkspaceFile:
    """Tests for workspace/Desktop sandboxing, extension allowlist, and traversal protection."""

    def test_writes_allowed_extensions_in_workspace_and_desktop(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        (tmp_path / "Desktop").mkdir()

        res_ws = write_workspace_file("notes/todo.md", "# Todo\n- Item 1\n", folder="workspace")
        assert res_ws.success is True, res_ws.content
        target_ws = tmp_path / "LiquidityWorkspace" / "notes" / "todo.md"
        assert target_ws.exists()
        assert target_ws.read_text(encoding="utf-8") == "# Todo\n- Item 1\n"

        # Verify overwrite/update succeeds inside workspace
        res_upd = write_workspace_file("notes/todo.md", "# Todo\n- Updated\n", folder="workspace")
        assert res_upd.success is True
        assert res_upd.metadata["updated"] is True

        res_dt = write_workspace_file("metrics.json", '{"ok": true}', folder="desktop")
        assert res_dt.success is True
        assert (tmp_path / "Desktop" / "metrics.json").read_text(encoding="utf-8") == '{"ok": true}'

        for ext in (".txt", ".csv", ".py"):
            r = write_workspace_file(f"sample{ext}", "x", folder="workspace")
            assert r.success is True, f"Failed for {ext}: {r.content}"

    @pytest.mark.parametrize(
        "bad_name",
        [
            "../outside.txt",
            "nested/../../outside.md",
            "..\\outside.py",
            "/etc/passwd.txt",
            "C:\\Windows\\bad.txt",
            "secret.env",
            "script.bat",
            "run.ps1",
            "noextension",
        ],
    )
    def test_blocks_path_traversal_and_disallowed_extensions(self, tmp_path: Path, monkeypatch, bad_name):
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        res = write_workspace_file(bad_name, "bad", folder="workspace")
        assert res.success is False

    def test_blocks_disallowed_folder_name(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        res = write_workspace_file("note.txt", "hello", folder="downloads")
        assert res.success is False


class TestClipboardTool:
    """Tests for clipboard_tool PowerShell read/write handling."""

    def test_clipboard_read(self, monkeypatch):
        captured_cmds = []

        def fake_run(cmd, **kwargs):
            captured_cmds.append((cmd, kwargs))
            return subprocess.CompletedProcess(cmd, 0, stdout="Copied value\r\n", stderr="")

        monkeypatch.setattr("openjarvis.tools.windows_os.shutil.which", lambda _: "powershell.exe")
        monkeypatch.setattr("openjarvis.tools.windows_os.subprocess.run", fake_run)

        res = clipboard_tool(action="read")
        assert res.success is True
        assert res.content == "Copied value"
        assert "Get-Clipboard" in captured_cmds[0][0][-1]

    def test_clipboard_write_uses_stdin_safely(self, monkeypatch):
        captured = []

        def fake_run(cmd, **kwargs):
            captured.append((cmd, kwargs))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr("openjarvis.tools.windows_os.shutil.which", lambda _: "powershell.exe")
        monkeypatch.setattr("openjarvis.tools.windows_os.subprocess.run", fake_run)

        payload = "Safe $(whoami); `quotes` & 'text'"
        res = clipboard_tool(action="write", text=payload)
        assert res.success is True
        cmd, kwargs = captured[0]
        assert "Set-Clipboard" in cmd[-1]
        # Untrusted text must NEVER be interpolated into the PowerShell command string
        assert "$(whoami)" not in cmd[-1]
        assert kwargs.get("input") == payload

    def test_clipboard_validation_errors(self):
        assert clipboard_tool(action="write", text=None).success is False
        assert clipboard_tool(action="delete").success is False


class TestGetSystemInfo:
    """Tests for get_system_info fast local drive, RAM, CPU, and battery lookup."""

    def test_get_system_info_returns_drives_ram_cpu_fast(self):
        res = get_system_info()
        assert res.success is True
        assert "RAM:" in res.content
        assert "CPU:" in res.content
        assert res.metadata["ram"]["total_gb"] > 0
        assert res.metadata["drives"], "Expected at least one local drive"
        # Should execute nearly instantaneously without blocking sleep
        assert res.metadata["elapsed_ms"] < 500.0


class TestFindLargestFiles:
    """Tests for fast os.scandir() find_largest_files analyzer."""

    def test_finds_largest_subfolders_and_files_and_skips_system_dirs(self, tmp_path: Path):
        dl = tmp_path / "Downloads"
        ollama = tmp_path / ".ollama"
        win_sys = tmp_path / "Windows"
        dl.mkdir()
        ollama.mkdir()
        win_sys.mkdir()

        big_zip = dl / "installer.zip"
        big_zip.write_bytes(b"A" * 8000)
        mid_model = ollama / "weights.bin"
        mid_model.write_bytes(b"B" * 3000)
        small_note = tmp_path / "readme.txt"
        small_note.write_bytes(b"C" * 100)
        # Should be skipped automatically
        (win_sys / "huge_ignored.dll").write_bytes(b"X" * 50000)

        res = find_largest_files(path=str(tmp_path), top_n=2)
        assert res.success is True, res.content
        assert res.metadata["elapsed_ms"] < 1000.0
        top_file_paths = [m["path"] for m in res.metadata["largest_files"]]
        assert str(big_zip) == top_file_paths[0]
        assert str(mid_model) == top_file_paths[1]
        assert all("Windows" not in p for p in top_file_paths)
        sub_paths = [s["path"] for s in res.metadata["largest_subfolders"]]
        assert sub_paths[0] == str(dl)
