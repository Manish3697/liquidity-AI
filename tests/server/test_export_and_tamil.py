"""Tests for colloquial spoken Tamil normalizer, voice prosody, and /v1/export/chat."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import api_routes, export_routes, offline_audio


def test_spoken_tamil_normalizer_and_voice_prosody():
    stiff = "நான் நல்லபடி இருக்கிறேன். நீங்கள் எப்படி இருக்கிறீர்கள்? நான் உங்களுக்கு உதவ விரும்புகிறேன். பேசலாம்! 😊"
    cleaned = offline_audio._strip_for_tts(stiff)
    assert "😊" not in cleaned
    spoken = offline_audio.to_colloquial_tamil(cleaned)
    assert "நல்லா இருக்கேன்" in spoken
    assert "நீங்க எப்படி இருக்கீங்க?" in spoken
    assert "உதவ தயாரா இருக்கேன்" in spoken
    assert "பேசலாம்!" in spoken
    assert "ஹே" not in spoken

    voice, rate, pitch = offline_audio._select_personal_female_edge_voice("நல்லா இருக்கேன்!")
    assert (voice, rate, pitch) == ("ta-IN-PallaviNeural", "-6%", "-1Hz")
    en_voice, en_rate, en_pitch = offline_audio._select_personal_female_edge_voice("Hello there!")
    assert (en_voice, en_rate, en_pitch) == ("en-IN-NeerjaNeural", "-4%", "-1Hz")


def test_export_chat_txt_pdf_docx():
    app = FastAPI()
    app.include_router(export_routes.export_router)
    client = TestClient(app)

    payload = {
        "title": "Health Followup",
        "mode": "personal",
        "messages": [
            {"role": "user", "content": "I have back pain today."},
            {"role": "assistant", "content": "நல்லா ரெஸ்ட் எடுங்க, சீக்கிரம் சரியாகும்."},
        ],
    }

    txt_resp = client.post("/v1/export/chat", json={**payload, "format": "txt"})
    assert txt_resp.status_code == 200
    assert "Health Followup" in txt_resp.text
    assert "I have back pain today." in txt_resp.text

    pdf_resp = client.post("/v1/export/chat", json={**payload, "format": "pdf"})
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"].startswith("application/pdf")
    assert pdf_resp.content.startswith(b"%PDF")

    docx_resp = client.post("/v1/export/chat", json={**payload, "format": "docx"})
    assert docx_resp.status_code == 200
    assert "wordprocessingml.document" in docx_resp.headers["content-type"]
    assert docx_resp.content.startswith(b"PK")


def test_memory_api_list_and_delete(tmp_path, monkeypatch):
    from openjarvis.core import personal_memory

    mem_file = tmp_path / "long_term_memory.json"
    monkeypatch.setattr(personal_memory, "get_long_term_memory_path", lambda *a, **kw: mem_file)
    personal_memory.record_exchange("My neck hurts slightly", "Get some rest!", mode="personal")

    app = FastAPI()
    app.include_router(api_routes.memory_router)
    client = TestClient(app)

    listed = client.get("/v1/memory")
    assert listed.status_code == 200
    body = listed.json()
    assert len(body["facts"]) >= 1

    fid = body["facts"][0]["id"]
    deleted = client.delete(f"/v1/memory/{fid}")
    assert deleted.status_code == 200
    assert deleted.json()["removed"] is True
