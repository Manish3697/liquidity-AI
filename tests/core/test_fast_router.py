"""Tests for fast_router module."""

import pytest
from openjarvis.core.fast_router import (
    AGENTIC_DEEP,
    FAST_DIRECT,
    FAST_MODEL,
    _format_messages_for_ollama,
    classify_route,
    get_ollama_host,
    is_simple_question,
)


def test_is_simple_question_short_queries():
    assert is_simple_question("Hi there?") is True
    assert is_simple_question("explain newton's 1st law") is True
    assert is_simple_question("What is 2+2?") is True
    assert is_simple_question("Who are you?") is True
    assert is_simple_question("Explain photosynthesis in one sentence.") is True
    assert is_simple_question("Hello there!") is True
    assert is_simple_question("hi") is True
    assert is_simple_question("hey!") is True
    assert is_simple_question("What is the capital of France?") is True
    assert classify_route("Hi there?") == FAST_DIRECT
    assert classify_route("explain newton's 1st law") == FAST_DIRECT


def test_resolve_target_engine_unwraps_instrumented_multi_engine():
    from unittest.mock import MagicMock

    from openjarvis.core.events import EventBus
    from openjarvis.engine.multi import MultiEngine
    from openjarvis.engine.ollama import OllamaEngine
    from openjarvis.server.routes import _resolve_target_engine
    from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

    ollama = OllamaEngine.__new__(OllamaEngine)
    ollama.list_models = lambda: ["qwen3:8b", "qwen3.5:2b"]
    wrapped = InstrumentedEngine(ollama, EventBus(record_history=False))
    multi = MultiEngine([("ollama", wrapped), ("other", MagicMock())])

    resolved = _resolve_target_engine(multi, "qwen3:8b")
    assert resolved is ollama
    assert type(resolved).__module__ == "openjarvis.engine.ollama"


def test_is_simple_question_rejects_complex_queries():
    # Long queries (>20 words)
    long_msg = "Can you please tell me all the details about the history of mathematics starting from ancient times until today with lots of elaboration and examples?"
    assert is_simple_question(long_msg) is False

    # File operations
    assert is_simple_question("open the file notes.txt") is False
    assert is_simple_question("read file config.json") is False
    assert is_simple_question("show contents of src/main.py") is False
    assert is_simple_question("list files in this directory") is False

    # Code execution
    assert is_simple_question("run the code print('hello')") is False
    assert is_simple_question("execute this python script") is False

    # Web search
    assert is_simple_question("search the web for latest news") is False
    assert is_simple_question("google recent tech news") is False

    # Terminal / shell
    assert is_simple_question("run command Get-ChildItem in powershell") is False
    assert is_simple_question("execute command in terminal") is False

    # Multi-step workflows
    assert is_simple_question("plan and execute step by step") is False

    # Phase 3A & 3B: Windows OS, drives/system, and browser tools -> route to AGENTIC_DEEP
    assert classify_route("What is 15 * 4?") == FAST_DIRECT
    for deep_prompt in (
        "Read my clipboard",
        "Copy hello to clipboard",
        "Write a test note in workspace",
        "Open notepad",
        "Launch calculator",
        "Open file explorer",
        "Find pyproject.toml on my computer",
        "Open local file summary.md",
        "Launch vscode",
        "Open ~/LiquidityWorkspace",
        "see my C drive storage and say",
        "check my desktop",
        "how much free disk space on D:",
        "check my RAM and CPU usage",
        "what is my battery level",
        "open website https://python.org",
        "check www.example.com in chrome",
        "browse github.com",
        "what is the major file name that fills the storage in c drive?",
        "yes",
        "yeah",
        "yep",
        "ok",
        "okay",
        "proceed",
        "continue",
        "go ahead",
        "do it",
        "sure",
        "confirm",
    ):
        assert is_simple_question(deep_prompt) is False, deep_prompt
        assert classify_route(deep_prompt) == AGENTIC_DEEP, deep_prompt


def test_confirmation_and_short_followup_with_assistant_context():
    history_with_question = [
        {"role": "user", "content": "Check my C drive"},
        {
            "role": "assistant",
            "content": "Drive C has 40 GB free. Would you like me to scan for the largest files?",
        },
        {"role": "user", "content": "yes"},
    ]
    assert is_simple_question("yes", messages=history_with_question) is False
    assert classify_route("yes", messages=history_with_question) == AGENTIC_DEEP

    short_followup = [
        {"role": "user", "content": "Check my storage"},
        {
            "role": "assistant",
            "content": "Should I scan your Downloads or entire C drive?",
        },
        {"role": "user", "content": "Downloads folder"},
    ]
    assert is_simple_question("Downloads folder", messages=short_followup) is False
    assert classify_route("Downloads folder", messages=short_followup) == AGENTIC_DEEP

    # Greeting on a fresh/normal turn stays FAST_DIRECT
    fresh_greeting = [{"role": "user", "content": "Hi there?"}]
    assert is_simple_question("Hi there?", messages=fresh_greeting) is True
    assert classify_route("Hi there?", messages=fresh_greeting) == FAST_DIRECT


    # Office / Excel / Word / PDF tools -> route to AGENTIC_DEEP
    for office_prompt in (
        "create an excel spreadsheet for expenses",
        "edit xlsx cell B2 to 4500",
        "read my word document report",
        "make a docx summary in workspace",
        "create a pdf report for Q4",
        "open spreadsheet budget",
        "check workbook sheet Sales",
    ):
        assert is_simple_question(office_prompt) is False, office_prompt
        assert classify_route(office_prompt) == AGENTIC_DEEP, office_prompt


def test_resolve_power_aware_model(monkeypatch):
    from types import SimpleNamespace

    from openjarvis.core import fast_router

    monkeypatch.setattr(
        fast_router.psutil,
        "sensors_battery",
        lambda: SimpleNamespace(percent=20, power_plugged=False),
    )
    eff, bat_saver = fast_router.resolve_power_aware_model("qwen3:8b", route_mode="auto")
    assert eff == "qwen3.5:2b"
    assert bat_saver is True

    # Normal unplugged battery (>30%) preserves pinned qwen3:8b without reloading
    monkeypatch.setattr(
        fast_router.psutil,
        "sensors_battery",
        lambda: SimpleNamespace(percent=65, power_plugged=False),
    )
    eff_mid, bat_mid = fast_router.resolve_power_aware_model("qwen3:8b", route_mode="auto")
    assert eff_mid == "qwen3:8b"
    assert bat_mid is False

    # Manual/explicit Fast or Deep still keeps user's chosen model unless Auto
    eff_deep, bat_deep = fast_router.resolve_power_aware_model("qwen3:8b", route_mode="deep")
    assert eff_deep == "qwen3:8b"
    assert bat_deep is False

    monkeypatch.setattr(
        fast_router.psutil,
        "sensors_battery",
        lambda: SimpleNamespace(percent=80, power_plugged=True),
    )
    eff_ac, bat_ac = fast_router.resolve_power_aware_model("qwen3:8b", route_mode="auto")
    assert eff_ac == "qwen3:8b"
    assert bat_ac is False


def test_toggle_routing_web_search_agentic_and_deep_search():
    # Agentic OFF forces FAST_DIRECT (zero tools) even on tool/file queries
    assert is_simple_question("check my desktop files", agentic_mode=False) is True
    assert classify_route("create an excel file", agentic_mode=False) == FAST_DIRECT

    # Deep Search ON forces AGENTIC_DEEP multi-step reasoning even on short questions
    assert is_simple_question("What is 2+2?", deep_search=True) is False
    assert classify_route("Hi", deep_search=True) == AGENTIC_DEEP

    # Web Search OFF stops pure web triggers from spinning up browser tools
    assert is_simple_question("search the web for python news", web_search=False) is True
    assert classify_route("check latest weather", web_search=False) == FAST_DIRECT
    # Local tool queries stay AGENTIC_DEEP even when web_search=False
    assert is_simple_question("check my desktop storage", web_search=False) is False


def test_format_messages_for_ollama():
    msgs = [{"role": "user", "content": "Hello"}]
    formatted = _format_messages_for_ollama(msgs)
    assert len(formatted) == 2
    assert formatted[0]["role"] == "system"
    assert "Liquidity AI" in formatted[0]["content"]
    assert formatted[1] == {"role": "user", "content": "Hello"}
