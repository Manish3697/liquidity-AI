"""Unit tests for Phase 3B Nex-N2.5 closed-loop browser grounding agent."""

from __future__ import annotations

import importlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from openjarvis.tools.nex_browser_agent import (
    MAX_DISTILLED_CHARS,
    _CHROME_ARGS,
    BrowserActionTool,
    DistilledSnapshot,
    NexBrowseTaskTool,
    browser_action,
    compute_snapshot_diff,
    denormalize_1000_to_viewport,
    distill_dom_snapshot,
    extract_keyword_prioritized_text,
    extract_query_keywords,
    get_chrome_profile_dir,
    is_sensitive_browser_action,
    nex_browse_task,
    normalize_point_to_1000,
    resolve_named_site_url,
    run_closed_loop_with_retries,
    validate_browser_url,
)


class TestSpatialGroundingNormalization:
    """Tests for 0-1000 spatial coordinate conversion and clamping."""

    def test_normalize_point_to_1000_center_and_bounds(self):
        assert normalize_point_to_1000(640, 360, 1280, 720) == (500, 500)
        assert normalize_point_to_1000(0, 0, 1280, 720) == (0, 0)
        assert normalize_point_to_1000(1280, 720, 1280, 720) == (1000, 1000)
        # Out-of-bounds clamping
        assert normalize_point_to_1000(-50, 9999, 1280, 720) == (0, 1000)

    def test_denormalize_1000_to_viewport(self):
        assert denormalize_1000_to_viewport(500, 500, 1280, 720) == (640.0, 360.0)
        assert denormalize_1000_to_viewport(250, 750, 1280, 720) == (320.0, 540.0)


class TestDomDistillationTokenCap:
    """Tests for token-capped DOM distillation and spatial map formatting."""

    def test_distill_caps_elements_and_tokens_under_1800(self):
        raw_elements = [
            {
                "id": i,
                "tag": "button" if i % 2 == 0 else "a",
                "type": "",
                "role": "button",
                "label": f"Interactive item {i} with descriptive text label",
                "href": f"https://example.com/item/{i}",
                "left": (i * 20) % 1100,
                "top": (i * 15) % 650,
                "width": 120,
                "height": 32,
            }
            for i in range(1, 75)
        ]
        huge_text = "word " * 8000  # ~40k chars
        snap = distill_dom_snapshot(
            raw_elements,
            huge_text,
            url="https://example.com",
            title="Heavy Page",
        )
        assert len(snap.rendered) <= MAX_DISTILLED_CHARS
        assert snap.estimated_tokens <= 1800
        assert len(snap.elements) <= 35
        assert "(0-1000x0-1000)" in snap.rendered or "0-1000" in snap.rendered
        # First element normalized coordinate stays inside 0-1000
        assert 0 <= snap.elements[0].x_1000 <= 1000
        assert 0 <= snap.elements[0].y_1000 <= 1000


class TestClosedLoopRetryLogic:
    """Tests for Act -> Observe -> Verify -> Self-Correct retry strategies."""

    def test_retries_until_state_changes(self):
        before = DistilledSnapshot(
            url="https://example.com",
            title="Start",
            viewport_w=1280,
            viewport_h=720,
            fingerprint="aaa",
        )
        after_same = DistilledSnapshot(
            url="https://example.com",
            title="Start",
            viewport_w=1280,
            viewport_h=720,
            fingerprint="aaa",
        )
        after_changed = DistilledSnapshot(
            url="https://example.com/next",
            title="Next",
            viewport_w=1280,
            viewport_h=720,
            fingerprint="bbb",
        )

        observations = [after_same, after_same, after_changed]
        call_log = []

        def strat_1():
            call_log.append("locator_click")
            raise RuntimeError("intercepted")

        def strat_2():
            call_log.append("js_click")

        def strat_3():
            call_log.append("xy_1000_click")

        # First observation corresponds to strat_2 (unchanged -> retry triggers!),
        # second observation corresponds to strat_3 (changed -> succeeds!)
        def observe():
            return observations.pop(0)

        ok, attempts, detail, snap, diff = run_closed_loop_with_retries(
            before,
            [
                ("locator_click", strat_1),
                ("js_click", strat_2),
                ("xy_1000_click", strat_3),
            ],
            observe,
            expect_change=True,
            max_attempts=3,
        )
        assert ok is True
        assert attempts == 3
        assert detail == "xy_1000_click"
        assert snap.url == "https://example.com/next"
        assert diff["url_changed"] is True
        assert call_log == ["locator_click", "js_click", "xy_1000_click"]

    def test_fails_cleanly_after_max_attempts_exhausted(self):
        snap = DistilledSnapshot(
            url="https://example.com",
            title="Same",
            viewport_w=1280,
            viewport_h=720,
            fingerprint="same",
        )
        ok, attempts, detail, _, diff = run_closed_loop_with_retries(
            snap,
            [("s1", lambda: None), ("s2", lambda: None), ("s3", lambda: None)],
            lambda: snap,
            expect_change=True,
            max_attempts=3,
        )
        assert ok is False
        assert attempts == 3
        assert diff["changed"] is False
        assert "did not change" in detail

    def test_compute_snapshot_diff_detects_scroll_and_dom_changes(self):
        s1 = DistilledSnapshot(url="https://a.com", title="A", viewport_w=1280, viewport_h=720, scroll_y=0, fingerprint="1")
        s2 = DistilledSnapshot(url="https://a.com", title="A", viewport_w=1280, viewport_h=720, scroll_y=400, fingerprint="2")
        diff = compute_snapshot_diff(s1, s2)
        assert diff["changed"] is True
        assert diff["scroll_changed"] is True
        assert diff["dom_changed"] is True


class TestSafetyGuardrailsAndRegistration:
    """Tests for file:// blocking, sensitive submission guards, Chrome args, and registry."""

    @pytest.mark.parametrize(
        "bad_url",
        [
            "file:///C:/Windows/System32/drivers/etc/hosts",
            "FILE://localhost/c$/secret.txt",
            "chrome://settings/passwords",
            "javascript:alert(1)",
            "C:\\Users\\itzma\\secret.txt",
        ],
    )
    def test_blocks_file_and_unsafe_urls(self, bad_url):
        with pytest.raises(ValueError):
            validate_browser_url(bad_url)

    def test_normalizes_https_urls(self):
        assert validate_browser_url("example.com/docs") == "https://example.com/docs"
        assert validate_browser_url("https://python.org") == "https://python.org"

    def test_blocks_credential_or_payment_submission_without_confirm(self):
        assert is_sensitive_browser_action("Enter password", input_type="password") is True
        assert is_sensitive_browser_action("Place Order") is True
        assert is_sensitive_browser_action("Search documentation") is False

        res = nex_browse_task("Sign in and submit payment for checkout")
        assert res.success is False
        assert "Safety guardrail" in res.content

    def test_chrome_isolated_profile_and_uhd_flags(self):
        profile = get_chrome_profile_dir()
        assert profile.name == "chrome_agent_profile"
        assert profile.parent.name == ".openjarvis"
        assert "--use-angle=d3d11" in _CHROME_ARGS

    def test_tools_registered_and_specs_concise(self):
        import openjarvis.tools.nex_browser_agent as nba_mod
        from openjarvis.core.registry import ToolRegistry

        if not ToolRegistry.contains("nex_browse_task"):
            importlib.reload(nba_mod)

        assert ToolRegistry.contains("nex_browse_task")
        assert ToolRegistry.contains("browser_action")
        assert len(NexBrowseTaskTool().spec.description) < 140
        assert len(BrowserActionTool().spec.description) < 140
        assert browser_action("invalid_action").success is False


class TestNamedSiteResolutionAndKeywordExtraction:
    """Tests for <sitename> website resolution and keyword-prioritized extraction."""

    def test_resolve_named_site_url_maps_coinglass_and_domains(self):
        assert (
            resolve_named_site_url("open coinglass website and say what is the latest ETH data there visible")
            == "https://www.coinglass.com"
        )
        assert resolve_named_site_url("check the tradingview dashboard") == "https://www.tradingview.com"
        assert resolve_named_site_url("visit github.com/openjarvis") == "https://github.com/openjarvis"
        # Generic web search without named site should return None (uses search)
        assert (
            resolve_named_site_url(
                "Search the web using Chrome for the latest Python 3.13 release highlights"
            )
            is None
        )

    def test_extract_keyword_prioritized_text_surfaces_eth_metrics_within_budget(self):
        noise_lines = "\n".join(f"Navigation Menu Item {i} Cookie Consent Banner" for i in range(120))
        page_text = (
            f"{noise_lines}\n"
            "BTC Bitcoin\n$92,450.00\n+2.14%\n"
            "ETH Ethereum\n$3,412.50\n+4.85% 24h Volume $18.2B\n"
            "SOL Solana\n$238.10\n-0.90%\n"
        )
        keywords = extract_query_keywords("open coinglass website and say what is the latest ETH data there visible")
        assert "eth" in keywords and "ethereum" in keywords

        extracted = extract_keyword_prioritized_text(page_text, keywords, max_chars=900)
        assert len(extracted) <= 900
        assert "ETH Ethereum" in extracted
        assert "$3,412.50" in extracted
        assert "+4.85%" in extracted

        snap = distill_dom_snapshot(
            [],
            page_text,
            url="https://www.coinglass.com",
            title="CoinGlass",
            keywords=keywords,
        )
        assert len(snap.rendered) <= MAX_DISTILLED_CHARS
        assert "$3,412.50" in snap.rendered

    def test_refusal_recovery_helper_detects_and_recovers(self, monkeypatch):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from openjarvis.core.types import ToolResult
        from openjarvis.server.routes import (
            _recover_from_browser_refusal,
            _should_recover_browser_refusal,
        )

        refused = SimpleNamespace(
            content="I cannot directly open websites due to security and policy restrictions.",
            tool_results=[],
        )
        assert (
            _should_recover_browser_refusal(
                "open coinglass website and say what is the latest ETH data there visible",
                refused,
            )
            is True
        )

        # Already used nex_browse_task -> no recovery needed
        already_used = SimpleNamespace(
            content="I cannot directly open websites",
            tool_results=[ToolResult(tool_name="nex_browse_task", content="data", success=True)],
        )
        assert _should_recover_browser_refusal("open coinglass website", already_used) is False

        monkeypatch.setattr(
            "openjarvis.tools.nex_browser_agent.nex_browse_task",
            lambda task: ToolResult(
                tool_name="nex_browse_task",
                content="ETH Ethereum $3,420.00 (+5.1%)",
                success=True,
            ),
        )
        fake_engine = MagicMock()
        fake_engine.generate.return_value = {"content": "ETH is currently $3,420.00 (+5.1%) on CoinGlass."}
        fake_agent = SimpleNamespace(_engine=fake_engine, _model="qwen3:8b")

        recovered = _recover_from_browser_refusal(
            fake_agent,
            "qwen3:8b",
            "open coinglass website and say what is the latest ETH data there visible",
            refused,
        )
        assert "$3,420.00" in recovered.content
        assert len(recovered.tool_results) == 1
