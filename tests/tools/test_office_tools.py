"""Unit tests for safe local Excel (.xlsx), Word (.docx), and PDF (.pdf) tools."""

from __future__ import annotations

import os
from pathlib import Path

from openpyxl import load_workbook

from openjarvis.tools.office_tools import (
    MAX_OFFICE_READ_CHARS,
    create_document_file,
    create_excel_file,
    edit_excel_file,
    read_office_file,
)


def _patch_dirs(tmp_path: Path, monkeypatch):
    ws = tmp_path / "LiquidityWorkspace"
    dk = tmp_path / "Desktop"
    ws.mkdir(parents=True, exist_ok=True)
    dk.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("openjarvis.tools.office_tools._get_workspace_dir", lambda: ws.resolve())
    monkeypatch.setattr("openjarvis.tools.office_tools._get_desktop_dir", lambda: dk.resolve())
    return ws, dk


def test_create_read_and_edit_excel_with_backup(tmp_path, monkeypatch):
    ws, _ = _patch_dirs(tmp_path, monkeypatch)

    created = create_excel_file(
        filename="budget.xlsx",
        sheets=[
            {
                "name": "Q4",
                "headers": ["Item", "Base", "Total"],
                "rows": [["GPU", 1000, "=B2*1.18"]],
            }
        ],
        folder="workspace",
        open_after=False,
    )
    assert created.success is True
    target = ws / "budget.xlsx"
    assert target.exists()

    # Edit cells + append row -> must emit .bak.xlsx first
    edited = edit_excel_file(
        file_path=str(target),
        updates={"B2": 4500, "C2": "=B2*1.18"},
        append_rows=[["RAM", 200, "=B3*1.18"]],
    )
    assert edited.success is True
    backups = list(ws.glob("budget.*.bak.xlsx"))
    assert len(backups) == 1

    wb = load_workbook(target, data_only=False)
    try:
        ws_q4 = wb["Q4"]
        assert ws_q4["B2"].value == 4500
        assert ws_q4["C2"].value == "=B2*1.18"
        assert ws_q4["A3"].value == "RAM"
    finally:
        wb.close()

    read_res = read_office_file(str(target))
    assert read_res.success is True
    assert "4500" in read_res.content
    assert len(read_res.content) <= MAX_OFFICE_READ_CHARS


def test_create_read_and_append_docx_and_pdf(tmp_path, monkeypatch):
    ws, _ = _patch_dirs(tmp_path, monkeypatch)

    docx_res = create_document_file(
        filename="brief.docx",
        title="Hardware Brief",
        sections=[
            {"heading": "GPU", "body": "RTX 4050 6 GB VRAM", "bullets": ["num_ctx=4096", "num_thread=6"]}
        ],
        file_type="docx",
        folder="workspace",
        open_after=False,
    )
    assert docx_res.success is True
    docx_path = ws / "brief.docx"
    assert docx_path.exists()

    # Append to docx must create timestamped .bak.docx backup
    appended = create_document_file(
        filename="brief.docx",
        title="Addendum",
        sections=[{"heading": "Audio", "body": "CUDA Whisper base.en"}],
        file_type="docx",
        folder="workspace",
        open_after=False,
        append=True,
    )
    assert appended.success is True
    assert len(list(ws.glob("brief.*.bak.docx"))) == 1

    read_docx = read_office_file(str(docx_path))
    assert read_docx.success is True
    assert "RTX 4050 6 GB VRAM" in read_docx.content
    assert "CUDA Whisper base.en" in read_docx.content

    # PDF generation and CPU readback
    pdf_res = create_document_file(
        filename="summary.pdf",
        title="Quarterly Report — Metrics",
        sections=[{"heading": "Results", "body": "Revenue reached 9900 units.", "bullets": ["Clean GPU load"]}],
        file_type="pdf",
        folder="workspace",
        open_after=False,
    )
    assert pdf_res.success is True
    pdf_path = ws / "summary.pdf"
    assert pdf_path.exists()

    read_pdf = read_office_file(str(pdf_path))
    assert read_pdf.success is True
    assert "Revenue reached 9900 units" in read_pdf.content


def test_office_tools_block_traversal_and_system_dirs(tmp_path, monkeypatch):
    _patch_dirs(tmp_path, monkeypatch)

    bad_create = create_excel_file(
        filename="..\\escape.xlsx",
        sheets=[{"name": "S1", "headers": ["A"], "rows": [[1]]}],
        open_after=False,
    )
    assert bad_create.success is False
    assert "traversal" in bad_create.content.lower()

    sys_read = read_office_file("C:\\Windows\\System32\\config.xlsx")
    assert sys_read.success is False
    assert "protected system" in sys_read.content.lower()

    prog_edit = edit_excel_file("C:\\Program Files\\test.xlsx", updates={"A1": 1})
    assert prog_edit.success is False
    assert "protected system" in prog_edit.content.lower()
