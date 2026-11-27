"""Unit tests for pre-thinking typo correction and protected span preservation."""

from __future__ import annotations

import time

from openjarvis.core.query_normalizer import normalize_query_with_info, normalize_user_query


def test_fixes_domain_typos_and_missing_spaces():
    assert normalize_user_query("opne coinglas websit and check eth") == "open coinglass website and check eth"
    assert normalize_user_query("creat excell sprdsheet on desktp") == "create excel spreadsheet on desktop"
    assert normalize_user_query("run pyton script on ardweeno and esp 32") == "run python script on arduino and esp32"
    assert normalize_user_query("openchrome and check youtub and watsapp") == "open chrome and check youtube and whatsapp"
    assert normalize_user_query("open solidwork in donwloads or documnts") == "open solidworks in downloads or documents"
    assert normalize_user_query("check cdrive stroage plz") == "check c drive storage please"


def test_fixes_common_english_and_tanglish_typos():
    text, changed = normalize_query_with_info("teh latst report epdi iruku panu")
    assert changed is True
    assert text == "the latest report eppadi irukku pannu"


def test_preserves_urls_paths_and_code_blocks():
    prompt = (
        "opne https://www.coinglass.com/pro/i/exel?tab=pyton "
        "and read `C:\\Users\\itzma\\Downloads\\pyton_notes.xlsx` "
        "```\nopne teh pyton code\nexcell = 1\n```"
    )
    normalized = normalize_user_query(prompt)
    assert "open https://www.coinglass.com/pro/i/exel?tab=pyton" in normalized
    assert "`C:\\Users\\itzma\\Downloads\\pyton_notes.xlsx`" in normalized
    assert "```\nopne teh pyton code\nexcell = 1\n```" in normalized


def test_normalizer_runs_under_10ms():
    sample = "plz opne coinglas and creat excell sprdsheet with pyton on desktp"
    start = time.perf_counter()
    for _ in range(10):
        normalize_user_query(sample)
    elapsed_ms = ((time.perf_counter() - start) / 10.0) * 1000.0
    assert elapsed_ms < 10.0
