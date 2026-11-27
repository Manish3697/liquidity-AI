"""Chat export routes (.txt, .pdf via fpdf2, .docx via python-docx)."""

from __future__ import annotations

import io
import os
import re
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

export_router = APIRouter(prefix="/v1/export", tags=["export"])


class ExportMessage(BaseModel):
    role: str = "user"
    content: str = ""
    timestamp: Optional[int] = None


class ChatExportRequest(BaseModel):
    title: str = "Liquidity AI Chat"
    mode: str = "work"
    format: str = "txt"
    messages: List[ExportMessage] = Field(default_factory=list)


def _safe_filename(title: str, ext: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", (title or "liquidity-chat").strip()).strip("-")
    if not slug:
        slug = "liquidity-chat"
    return f"{slug[:48]}.{ext}"


def _find_unicode_font_path() -> Optional[str]:
    candidates = [
        r"C:\Windows\Fonts\Nirmala.ttc",
        r"C:\Windows\Fonts\NirmalaUI.ttf",
        r"C:\Windows\Fonts\arialuni.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansTamil-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _build_txt_bytes(req: ChatExportRequest) -> bytes:
    exported_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        f"Title: {req.title}",
        f"Mode: {req.mode.title()}",
        f"Exported: {exported_at}",
        "=" * 60,
        "",
    ]
    for msg in req.messages:
        speaker = "You" if msg.role == "user" else "Liquidity AI"
        lines.append(f"[{speaker}]")
        lines.append((msg.content or "").strip())
        lines.append("")
    return "\n".join(lines).encode("utf-8")


def _build_pdf_bytes(req: ChatExportRequest) -> bytes:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    font_family = "Helvetica"
    unicode_font = _find_unicode_font_path()
    if unicode_font:
        try:
            pdf.add_font("NirmalaUI", "", unicode_font)
            pdf.add_font("NirmalaUI", "B", unicode_font)
            font_family = "NirmalaUI"
        except Exception:
            font_family = "Helvetica"

    def _safe_text(val: str) -> str:
        clean = (val or "").replace("\r\n", "\n")
        if font_family == "Helvetica":
            return clean.encode("latin-1", "replace").decode("latin-1")
        return clean

    pdf.set_font(font_family, "B", 15)
    pdf.multi_cell(0, 8, _safe_text(req.title or "Liquidity AI Chat"))
    pdf.set_font(font_family, "", 9)
    pdf.set_text_color(100, 116, 139)
    pdf.cell(
        0,
        6,
        _safe_text(f"Mode: {req.mode.title()}  |  Exported {datetime.now().strftime('%Y-%m-%d %H:%M')}"),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(3)

    for msg in req.messages:
        is_user = msg.role == "user"
        pdf.set_font(font_family, "B", 10)
        pdf.set_text_color(37, 99, 235) if is_user else pdf.set_text_color(15, 23, 42)
        pdf.cell(0, 6, "You" if is_user else "Liquidity AI", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(font_family, "", 10)
        pdf.set_text_color(30, 41, 59)
        pdf.multi_cell(0, 5.5, _safe_text((msg.content or "").strip() or "(empty)"))
        pdf.ln(3)

    out = pdf.output()
    return bytes(out) if isinstance(out, (bytes, bytearray)) else str(out).encode("latin-1")


def _build_docx_bytes(req: ChatExportRequest) -> bytes:
    from docx import Document
    from docx.shared import Pt, RGBColor

    doc = Document()
    heading = doc.add_heading(req.title or "Liquidity AI Chat", level=1)
    if heading.runs:
        heading.runs[0].font.size = Pt(16)

    meta = doc.add_paragraph(
        f"Mode: {req.mode.title()} | Exported {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    )
    if meta.runs:
        meta.runs[0].font.size = Pt(9)
        meta.runs[0].font.color.rgb = RGBColor(100, 116, 139)

    for msg in req.messages:
        is_user = msg.role == "user"
        speaker_p = doc.add_paragraph()
        speaker_run = speaker_p.add_run("You" if is_user else "Liquidity AI")
        speaker_run.bold = True
        speaker_run.font.size = Pt(10.5)
        speaker_run.font.color.rgb = RGBColor(37, 99, 235) if is_user else RGBColor(15, 23, 42)

        body_p = doc.add_paragraph((msg.content or "").strip() or "(empty)")
        for run in body_p.runs:
            run.font.size = Pt(10)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@export_router.post("/chat")
def export_chat(req: ChatExportRequest):
    """Export chat transcript as downloadable .txt, .pdf, or .docx."""
    fmt = (req.format or "txt").strip().lower().lstrip(".")
    if fmt == "txt":
        data = _build_txt_bytes(req)
        media_type = "text/plain; charset=utf-8"
    elif fmt == "pdf":
        data = _build_pdf_bytes(req)
        media_type = "application/pdf"
    elif fmt in ("docx", "word"):
        fmt = "docx"
        data = _build_docx_bytes(req)
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    else:
        raise HTTPException(status_code=400, detail=f"Unsupported export format: {req.format}")

    filename = _safe_filename(req.title, fmt)
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
