"""Tests for CPU-only file extraction, image handling, and multimodal routing."""

from __future__ import annotations

import base64
import io

from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.core.fast_router import (
    AGENTIC_DEEP,
    _format_messages_for_ollama,
    classify_route,
    is_simple_question,
)
from openjarvis.core.file_analyzer import (
    MAX_EXTRACTED_CHARS,
    analyze_uploaded_bytes,
    extract_document_text,
    prepare_attachment_payload,
    strip_data_uri_prefix,
)
from openjarvis.server.routes import router


def test_strip_data_uri_prefix():
    raw = "iVBORw0KGgo="
    assert strip_data_uri_prefix(f"data:image/png;base64,{raw}") == raw
    assert strip_data_uri_prefix(raw) == raw


def test_extract_csv_json_and_code():
    csv_res = extract_document_text("metrics.csv", b"name,score\nalpha,98\nbeta,91\n")
    assert csv_res["kind"] == "csv"
    assert "alpha | 98" in csv_res["text"]
    assert csv_res["truncated"] is False

    json_res = extract_document_text("config.json", b'{"model":"qwen3:8b","ctx":4096}')
    assert json_res["kind"] == "json"
    assert '"model": "qwen3:8b"' in json_res["text"]

    py_res = extract_document_text("hello.py", b"def greet():\n    return 'hi'\n")
    assert py_res["kind"] == "code"
    assert "def greet():" in py_res["text"]


def test_extract_pdf_docx_xlsx_and_char_cap():
    from docx import Document
    from openpyxl import Workbook
    from pypdf import PdfWriter

    # PDF generation (blank page + metadata test) & empty-safe handling
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    pdf_buf = io.BytesIO()
    writer.write(pdf_buf)
    pdf_res = extract_document_text("report.pdf", pdf_buf.getvalue())
    assert pdf_res["kind"] == "pdf"
    assert pdf_res["metadata"]["pages"] == 1

    # DOCX generation
    doc = Document()
    doc.add_paragraph("Quarterly Revenue Overview")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Region"
    table.cell(0, 1).text = "Growth"
    table.cell(1, 0).text = "APAC"
    table.cell(1, 1).text = "+18%"
    docx_buf = io.BytesIO()
    doc.save(docx_buf)
    docx_res = extract_document_text("summary.docx", docx_buf.getvalue())
    assert docx_res["kind"] == "docx"
    assert "Quarterly Revenue Overview" in docx_res["text"]
    assert "APAC | +18%" in docx_res["text"]

    # XLSX generation
    wb = Workbook()
    ws = wb.active
    ws.title = "Balances"
    ws.append(["Asset", "Amount"])
    ws.append(["ETH", 12.5])
    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)
    xlsx_res = extract_document_text("balances.xlsx", xlsx_buf.getvalue())
    assert xlsx_res["kind"] == "xlsx"
    assert "Balances" in xlsx_res["text"]
    assert "ETH | 12.5" in xlsx_res["text"]

    # Truncation cap guard for num_ctx=4096 safety
    huge_text = ("Liquidity AI local analysis line.\n" * 400).encode("utf-8")
    capped = extract_document_text("huge.txt", huge_text)
    assert capped["truncated"] is True
    assert len(capped["text"]) <= MAX_EXTRACTED_CHARS


def test_analyze_uploaded_bytes_for_image():
    png_header = b"\x89PNG\r\n\x1a\nfakeimagebytes"
    res = analyze_uploaded_bytes("clip.png", png_header, "image/png")
    assert res["kind"] == "image"
    assert res["image_base64"] == base64.b64encode(png_header).decode("ascii")
    assert res["extracted_text"] is None


def test_prepare_attachment_payload_and_fast_router_guard():
    images, docs = prepare_attachment_payload(
        attachments=[
            {"name": "shot.png", "kind": "image", "base64": "data:image/png;base64,QUJD"},
            {"name": "data.csv", "kind": "csv", "text": "col1 | col2\n1 | 2"},
        ]
    )
    assert images == ["QUJD"]
    assert "[File: data.csv]" in docs
    assert "col1 | col2" in docs

    # Attachments must bypass text-only fast_router bypass
    assert is_simple_question("Summarize this", has_attachments=True) is False
    assert classify_route("hi", has_attachments=True) == AGENTIC_DEEP
    assert (
        is_simple_question(
            "What is in this screenshot?",
            messages=[{"role": "user", "content": "What is in this screenshot?", "images": ["QUJD"]}],
        )
        is False
    )

    formatted = _format_messages_for_ollama(
        [{"role": "user", "content": "Look", "images": ["data:image/jpeg;base64,WFlZ"]}]
    )
    user_msg = next(m for m in formatted if m["role"] == "user")
    assert user_msg["images"] == ["WFlZ"]


def test_files_analyze_endpoint():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    resp = client.post(
        "/v1/files/analyze",
        files={"file": ("sample.csv", b"ticker,price\nETH,3200\n", "text/csv")},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["filename"] == "sample.csv"
    assert body["kind"] == "csv"
    assert "ETH | 3200" in body["extracted_text"]

    img_resp = client.post(
        "/v1/files/analyze",
        files={"file": ("chart.png", b"\x89PNG\r\n\x1a\n1234", "image/png")},
    )
    assert img_resp.status_code == 200
    img_body = img_resp.json()
    assert img_body["kind"] == "image"
    assert img_body["image_base64"] == base64.b64encode(b"\x89PNG\r\n\x1a\n1234").decode("ascii")
