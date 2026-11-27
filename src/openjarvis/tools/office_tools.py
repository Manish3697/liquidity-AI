"""Local Microsoft Excel (.xlsx), Word (.docx), and PDF (.pdf) tools for Liquidity AI.

Runs purely on CPU using openpyxl, python-docx, and fpdf2 with 0 GPU VRAM usage.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.security.file_policy import is_sensitive_file
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

MAX_OFFICE_READ_CHARS = 2600
_BACKUP_STAMP_FMT = "%Y%m%d_%H%M%S"

_BLOCKED_SYSTEM_PREFIXES: tuple[str, ...] = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
    "/windows",
    "/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/system",
)


def _get_workspace_dir() -> Path:
    path = Path.home() / "LiquidityWorkspace"
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def _get_desktop_dir() -> Path:
    return (Path.home() / "Desktop").resolve()


def _is_blocked_system_path(resolved: Path) -> bool:
    raw = str(resolved).lower()
    if raw.startswith("\\\\"):
        return True
    for prefix in _BLOCKED_SYSTEM_PREFIXES:
        if raw == prefix or raw.startswith(prefix + "\\") or raw.startswith(prefix + "/"):
            return True
    return False


def _resolve_safe_existing_path(file_path: str) -> Path:
    if not file_path or not str(file_path).strip():
        raise ValueError("file_path is required")
    raw = str(file_path).strip().strip('"').strip("'")
    if raw.startswith("\\\\"):
        raise ValueError("Network UNC paths are blocked")
    candidate = Path(os.path.expanduser(raw))
    if not candidate.is_absolute():
        # Resolve relative names cleanly against LiquidityWorkspace first, then Desktop
        ws_candidate = (_get_workspace_dir() / candidate).resolve()
        if ws_candidate.exists():
            candidate = ws_candidate
        else:
            candidate = (_get_desktop_dir() / candidate).resolve()
    resolved = candidate.resolve()
    if _is_blocked_system_path(resolved):
        raise ValueError(f"Access denied: '{resolved}' is inside a protected system directory")
    if is_sensitive_file(str(resolved)):
        raise ValueError(f"Access denied: '{resolved.name}' matches sensitive credential policy")
    return resolved


def _resolve_safe_output_path(filename: str, folder: str, default_ext: str) -> Path:
    clean_name = (filename or "").strip().strip('"').strip("'")
    if not clean_name:
        raise ValueError("filename is required")
    if ".." in clean_name or "/" in clean_name or "\\" in clean_name or ":" in clean_name:
        raise ValueError("Path traversal or subdirectories are not allowed; provide a plain filename")
    if not clean_name.lower().endswith(default_ext.lower()):
        clean_name = f"{clean_name}{default_ext}"

    folder_key = (folder or "workspace").strip().lower()
    if folder_key == "desktop":
        target_dir = _get_desktop_dir()
    elif folder_key == "workspace":
        target_dir = _get_workspace_dir()
    else:
        raise ValueError("folder must be 'workspace' or 'desktop'")

    target_dir.mkdir(parents=True, exist_ok=True)
    resolved = (target_dir / clean_name).resolve()
    if resolved.parent != target_dir:
        raise ValueError("Target path escaped allowed sandbox directory")
    return resolved


def _timestamped_backup(path: Path, backup_ext: str) -> Path:
    stamp = time.strftime(_BACKUP_STAMP_FMT)
    stem = path.stem
    backup_path = path.with_name(f"{stem}.{stamp}{backup_ext}")
    counter = 1
    while backup_path.exists():
        backup_path = path.with_name(f"{stem}.{stamp}_{counter}{backup_ext}")
        counter += 1
    shutil.copy2(path, backup_path)
    return backup_path


def _autofit_worksheet_columns(ws: Any) -> None:
    from openpyxl.utils import get_column_letter

    for col_idx, col_cells in enumerate(ws.columns, start=1):
        max_len = 8
        for cell in col_cells:
            val = "" if cell.value is None else str(cell.value)
            # Reserve extra width for formula cells or long headers
            est_len = max(len(line) for line in val.splitlines()) if val else 0
            if est_len > max_len:
                max_len = est_len
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len + 4, 48)


def _maybe_open_file(path: Path, open_after: bool) -> bool:
    if not open_after or os.name != "nt" or not path.exists():
        return False
    try:
        os.startfile(str(path))  # type: ignore[attr-defined]
        return True
    except Exception as exc:
        logger.debug("Could not auto-open %s: %s", path, exc)
        return False


def _latin1_safe(text: str) -> str:
    """Transliterate smart punctuation so fpdf2 core fonts never fail on Windows text."""
    replacements = {
        "\u2014": "-",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "*",
        "\u2026": "...",
        "\u00a0": " ",
    }
    out = text or ""
    for src, dst in replacements.items():
        out = out.replace(src, dst)
    return out.encode("latin-1", errors="replace").decode("latin-1")


def read_office_file(
    file_path: str,
    sheet_name: Optional[str] = None,
    max_chars: int = MAX_OFFICE_READ_CHARS,
) -> ToolResult:
    """Read local .xlsx, .docx, or .pdf content on CPU, capped for 4096 context."""
    try:
        resolved = _resolve_safe_existing_path(file_path)
        if not resolved.exists() or not resolved.is_file():
            return ToolResult(tool_name="read_office_file", content=f"File not found: {resolved}", success=False)

        cap = max(200, min(int(max_chars or MAX_OFFICE_READ_CHARS), MAX_OFFICE_READ_CHARS))
        ext = resolved.suffix.lower()
        parts: list[str] = []
        total_len = 0

        if ext in (".xlsx", ".xlsm"):
            from openpyxl import load_workbook
            from openpyxl.utils import get_column_letter

            wb = load_workbook(resolved, read_only=True, data_only=True)
            try:
                target_sheets = [sheet_name] if (sheet_name and sheet_name in wb.sheetnames) else list(wb.sheetnames)
                if sheet_name and sheet_name not in wb.sheetnames:
                    return ToolResult(
                        tool_name="read_office_file",
                        content=f"Sheet '{sheet_name}' not found. Available sheets: {wb.sheetnames}",
                        success=False,
                    )
                for sname in target_sheets:
                    ws = wb[sname]
                    parts.append(f"=== Sheet: {sname} ===")
                    for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                        vals = [
                            f"{get_column_letter(c_idx)}{r_idx}={'' if v is None else v}"
                            for c_idx, v in enumerate(row, start=1)
                            if v is not None
                        ]
                        if not vals:
                            continue
                        line = f"Row {r_idx}: " + " | ".join(vals)
                        parts.append(line)
                        total_len += len(line) + 1
                        if total_len >= cap + 200:
                            break
                    if total_len >= cap + 200:
                        break
            finally:
                wb.close()

        elif ext == ".docx":
            from docx import Document

            doc = Document(resolved)
            for p in doc.paragraphs:
                txt = p.text.strip()
                if txt:
                    parts.append(txt)
                    total_len += len(txt) + 1
                    if total_len >= cap + 200:
                        break
            if total_len < cap:
                for table in doc.tables:
                    for row in table.rows:
                        row_txt = " | ".join(c.text.strip().replace("\n", " ") for c in row.cells)
                        if row_txt.strip(" |"):
                            parts.append(row_txt)
                            total_len += len(row_txt) + 1
                            if total_len >= cap + 200:
                                break
                    if total_len >= cap + 200:
                        break

        elif ext == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(str(resolved))
            n_pages = len(reader.pages)
            for idx, page in enumerate(reader.pages, start=1):
                page_txt = (page.extract_text() or "").strip()
                if page_txt:
                    block = f"--- Page {idx}/{n_pages} ---\n{page_txt}"
                    parts.append(block)
                    total_len += len(block) + 2
                    if total_len >= cap + 200:
                        break
        else:
            return ToolResult(
                tool_name="read_office_file",
                content=f"Unsupported extension '{ext}'. Supported: .xlsx, .xlsm, .docx, .pdf",
                success=False,
            )

        body = "\n".join(parts).strip()
        if not body:
            body = f"(No readable text/cell values found in {resolved.name})"
        truncated = len(body) > cap
        if truncated:
            body = body[: cap - 45].rstrip() + "\n...[truncated at 2600 chars for 4096 ctx]"
        return ToolResult(
            tool_name="read_office_file",
            content=body,
            success=True,
            metadata={"path": str(resolved), "truncated": truncated},
        )
    except Exception as exc:
        return ToolResult(tool_name="read_office_file", content=f"Failed reading office file: {exc}", success=False)


def edit_excel_file(
    file_path: str,
    updates: Optional[Dict[str, Any]] = None,
    sheet_name: Optional[str] = None,
    append_rows: Optional[List[List[Any]]] = None,
) -> ToolResult:
    """Create a timestamped .bak.xlsx backup, update cells/formulas or append rows, and save."""
    try:
        from openpyxl import load_workbook

        resolved = _resolve_safe_existing_path(file_path)
        if resolved.suffix.lower() not in (".xlsx", ".xlsm"):
            return ToolResult(tool_name="edit_excel_file", content="Only .xlsx/.xlsm files can be edited", success=False)
        if not resolved.exists() or not resolved.is_file():
            return ToolResult(tool_name="edit_excel_file", content=f"Workbook not found: {resolved}", success=False)
        if not updates and not append_rows:
            return ToolResult(tool_name="edit_excel_file", content="Provide updates and/or append_rows", success=False)

        backup_path = _timestamped_backup(resolved, ".bak.xlsx")
        wb = load_workbook(resolved)
        try:
            if sheet_name:
                if sheet_name in wb.sheetnames:
                    ws = wb[sheet_name]
                else:
                    ws = wb.create_sheet(title=sheet_name)
            else:
                ws = wb.active

            updated_cells = []
            if updates:
                for coord, val in updates.items():
                    cell_ref = str(coord).strip().upper()
                    if not re.match(r"^[A-Z]{1,3}[1-9][0-9]*$", cell_ref):
                        raise ValueError(f"Invalid Excel cell reference: {coord}")
                    ws[cell_ref] = val
                    updated_cells.append(f"{cell_ref}={val!r}")

            appended_count = 0
            if append_rows:
                for row in append_rows:
                    if isinstance(row, (list, tuple)):
                        ws.append(list(row))
                        appended_count += 1

            _autofit_worksheet_columns(ws)
            wb.save(resolved)
        finally:
            wb.close()

        summary = [
            f"Updated Excel workbook: {resolved}",
            f"Sheet: {ws.title}",
            f"Backup saved: {backup_path}",
        ]
        if updated_cells:
            summary.append(f"Cells updated ({len(updated_cells)}): {', '.join(updated_cells[:20])}")
        if appended_count:
            summary.append(f"Rows appended: {appended_count}")
        return ToolResult(
            tool_name="edit_excel_file",
            content="\n".join(summary),
            success=True,
            metadata={"path": str(resolved), "backup_path": str(backup_path)},
        )
    except Exception as exc:
        return ToolResult(tool_name="edit_excel_file", content=f"Failed editing Excel file: {exc}", success=False)


def _normalize_excel_sheets(sheets: Any) -> list[dict[str, Any]]:
    """Normalize sheet definitions from list or dict shapes into canonical dicts."""
    normalized: list[dict[str, Any]] = []
    if isinstance(sheets, dict):
        for sname, spec in sheets.items():
            if isinstance(spec, dict):
                normalized.append(
                    {
                        "name": str(sname)[:31] or "Sheet1",
                        "headers": list(spec.get("headers") or []),
                        "rows": list(spec.get("rows") or []),
                    }
                )
            elif isinstance(spec, list):
                headers = list(spec[0]) if spec else []
                rows = [list(r) for r in spec[1:]] if len(spec) > 1 else []
                normalized.append({"name": str(sname)[:31] or "Sheet1", "headers": headers, "rows": rows})
    elif isinstance(sheets, list):
        for idx, item in enumerate(sheets, start=1):
            if isinstance(item, dict):
                normalized.append(
                    {
                        "name": str(item.get("name") or f"Sheet{idx}")[:31],
                        "headers": list(item.get("headers") or []),
                        "rows": list(item.get("rows") or []),
                    }
                )
    return normalized


def create_excel_file(
    filename: str,
    sheets: Any,
    folder: str = "workspace",
    open_after: bool = True,
) -> ToolResult:
    """Create a styled .xlsx workbook in ~/LiquidityWorkspace or Desktop with formulas."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

        out_path = _resolve_safe_output_path(filename, folder=folder, default_ext=".xlsx")
        norm_sheets = _normalize_excel_sheets(sheets)
        if not norm_sheets:
            return ToolResult(tool_name="create_excel_file", content="At least one sheet definition is required", success=False)

        wb = Workbook()
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(fill_type="solid", fgColor="1E293B")
        thin_side = Side(style="thin", color="CBD5E1")
        cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        for idx, sheet in enumerate(norm_sheets):
            ws = wb.active if idx == 0 else wb.create_sheet(title=sheet["name"])
            if idx == 0:
                ws.title = sheet["name"]

            headers = sheet["headers"]
            if headers:
                ws.append(headers)
                for col_idx in range(1, len(headers) + 1):
                    c = ws.cell(row=1, column=col_idx)
                    c.font = header_font
                    c.fill = header_fill
                    c.alignment = Alignment(horizontal="center", vertical="center")
                    c.border = cell_border
                ws.freeze_panes = "A2"

            for row in sheet["rows"]:
                ws.append(list(row) if isinstance(row, (list, tuple)) else [row])
                r_num = ws.max_row
                for col_idx in range(1, max(len(headers), len(row) if isinstance(row, (list, tuple)) else 1) + 1):
                    ws.cell(row=r_num, column=col_idx).border = cell_border

            _autofit_worksheet_columns(ws)

        wb.save(out_path)
        wb.close()
        opened = _maybe_open_file(out_path, open_after=bool(open_after))
        return ToolResult(
            tool_name="create_excel_file",
            content=f"Created Excel workbook: {out_path} ({len(norm_sheets)} sheet(s), opened={opened})",
            success=True,
            metadata={"path": str(out_path), "sheets": [s["name"] for s in norm_sheets], "opened": opened},
        )
    except Exception as exc:
        return ToolResult(tool_name="create_excel_file", content=f"Failed creating Excel file: {exc}", success=False)


def _normalize_sections(sections: Sequence[Any]) -> list[dict[str, Any]]:
    norm: list[dict[str, Any]] = []
    for item in sections or []:
        if isinstance(item, dict):
            norm.append(
                {
                    "heading": str(item.get("heading") or "").strip(),
                    "body": str(item.get("body") or item.get("content") or "").strip(),
                    "bullets": [str(b).strip() for b in (item.get("bullets") or []) if str(b).strip()],
                }
            )
        elif isinstance(item, str) and item.strip():
            norm.append({"heading": "", "body": item.strip(), "bullets": []})
    return norm


def create_document_file(
    filename: str,
    title: str,
    sections: List[Any],
    file_type: str = "docx",
    folder: str = "workspace",
    open_after: bool = True,
    append: bool = False,
) -> ToolResult:
    """Generate formatted .docx or .pdf files inside ~/LiquidityWorkspace or Desktop."""
    try:
        kind = (file_type or "docx").strip().lower().lstrip(".")
        if kind not in ("docx", "pdf"):
            return ToolResult(tool_name="create_document_file", content="file_type must be 'docx' or 'pdf'", success=False)

        norm_sections = _normalize_sections(sections)
        out_path = _resolve_safe_output_path(filename, folder=folder, default_ext=f".{kind}")
        backup_path: Optional[Path] = None

        if kind == "docx":
            from docx import Document

            if append and out_path.exists():
                backup_path = _timestamped_backup(out_path, ".bak.docx")
                doc = Document(out_path)
                if title:
                    doc.add_heading(title, level=1)
            else:
                doc = Document()
                if title:
                    doc.add_heading(title, level=0)

            for sec in norm_sections:
                if sec["heading"]:
                    doc.add_heading(sec["heading"], level=2)
                if sec["body"]:
                    for para in sec["body"].split("\n\n"):
                        if para.strip():
                            doc.add_paragraph(para.strip())
                for bullet in sec["bullets"]:
                    doc.add_paragraph(bullet, style="List Bullet")

            doc.save(out_path)

        else:
            from fpdf import FPDF

            pdf = FPDF()
            pdf.set_auto_page_break(auto=True, margin=15)
            pdf.add_page()
            if title:
                pdf.set_font("Helvetica", style="B", size=16)
                pdf.multi_cell(0, 9, _latin1_safe(title))
                pdf.ln(3)

            for sec in norm_sections:
                if sec["heading"]:
                    pdf.set_font("Helvetica", style="B", size=12)
                    pdf.multi_cell(0, 7, _latin1_safe(sec["heading"]))
                    pdf.ln(1)
                if sec["body"]:
                    pdf.set_font("Helvetica", size=10)
                    pdf.multi_cell(0, 6, _latin1_safe(sec["body"]))
                    pdf.ln(2)
                for bullet in sec["bullets"]:
                    pdf.set_font("Helvetica", size=10)
                    pdf.multi_cell(0, 6, _latin1_safe(f"* {bullet}"))
                pdf.ln(1)

            pdf.output(str(out_path))

        opened = _maybe_open_file(out_path, open_after=bool(open_after))
        msg = f"Created {kind.upper()} document: {out_path} ({len(norm_sections)} section(s), opened={opened})"
        if backup_path is not None:
            msg += f"\nBackup saved: {backup_path}"
        return ToolResult(
            tool_name="create_document_file",
            content=msg,
            success=True,
            metadata={"path": str(out_path), "file_type": kind, "opened": opened},
        )
    except Exception as exc:
        return ToolResult(tool_name="create_document_file", content=f"Failed creating document: {exc}", success=False)


@ToolRegistry.register("read_office_file")
class ReadOfficeFileTool(BaseTool):
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="read_office_file",
            description="Read local .xlsx, .docx, or .pdf content cleanly on CPU (capped at 2600 chars).",
            parameters={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Path or workspace/Desktop filename"},
                    "sheet_name": {"type": "string", "description": "Optional Excel sheet name"},
                    "max_chars": {"type": "integer", "default": 2600},
                },
                "required": ["file_path"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        return read_office_file(
            file_path=str(kwargs.get("file_path", "")),
            sheet_name=kwargs.get("sheet_name"),
            max_chars=int(kwargs.get("max_chars", MAX_OFFICE_READ_CHARS) or MAX_OFFICE_READ_CHARS),
        )


@ToolRegistry.register("edit_excel_file")
class EditExcelFileTool(BaseTool):
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="edit_excel_file",
            description="Edit local .xlsx cells/formulas or append rows after creating a timestamped .bak.xlsx backup.",
            parameters={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Path or filename of existing .xlsx file"},
                    "updates": {"type": "object", "description": "Cell mapping e.g. {'B2': 4500, 'C2': '=B2*1.18'}"},
                    "sheet_name": {"type": "string", "description": "Optional sheet name"},
                    "append_rows": {"type": "array", "items": {"type": "array"}, "description": "Optional rows to append"},
                },
                "required": ["file_path"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        return edit_excel_file(
            file_path=str(kwargs.get("file_path", "")),
            updates=kwargs.get("updates"),
            sheet_name=kwargs.get("sheet_name"),
            append_rows=kwargs.get("append_rows"),
        )


@ToolRegistry.register("create_excel_file")
class CreateExcelFileTool(BaseTool):
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="create_excel_file",
            description="Create a formatted .xlsx workbook with styled headers, auto-fit widths, and formulas in ~/LiquidityWorkspace or Desktop.",
            parameters={
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Output filename (e.g. report.xlsx)"},
                    "sheets": {"type": "array", "description": "List of {name, headers, rows} sheets"},
                    "folder": {"type": "string", "enum": ["workspace", "desktop"], "default": "workspace"},
                    "open_after": {"type": "boolean", "default": True},
                },
                "required": ["filename", "sheets"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        return create_excel_file(
            filename=str(kwargs.get("filename", "")),
            sheets=kwargs.get("sheets"),
            folder=str(kwargs.get("folder", "workspace") or "workspace"),
            open_after=bool(kwargs.get("open_after", True)),
        )


@ToolRegistry.register("create_document_file")
class CreateDocumentFileTool(BaseTool):
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="create_document_file",
            description="Create a formatted .docx Word document or .pdf report in ~/LiquidityWorkspace or Desktop (supports append for docx).",
            parameters={
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Output filename (e.g. brief.docx or summary.pdf)"},
                    "title": {"type": "string", "description": "Document title"},
                    "sections": {"type": "array", "description": "List of {heading, body, bullets} sections"},
                    "file_type": {"type": "string", "enum": ["docx", "pdf"], "default": "docx"},
                    "folder": {"type": "string", "enum": ["workspace", "desktop"], "default": "workspace"},
                    "open_after": {"type": "boolean", "default": True},
                    "append": {"type": "boolean", "default": False},
                },
                "required": ["filename", "title", "sections"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        return create_document_file(
            filename=str(kwargs.get("filename", "")),
            title=str(kwargs.get("title", "")),
            sections=list(kwargs.get("sections") or []),
            file_type=str(kwargs.get("file_type", "docx") or "docx"),
            folder=str(kwargs.get("folder", "workspace") or "workspace"),
            open_after=bool(kwargs.get("open_after", True)),
            append=bool(kwargs.get("append", False)),
        )


__all__ = [
    "CreateDocumentFileTool",
    "CreateExcelFileTool",
    "EditExcelFileTool",
    "MAX_OFFICE_READ_CHARS",
    "ReadOfficeFileTool",
    "create_document_file",
    "create_excel_file",
    "edit_excel_file",
    "read_office_file",
]
