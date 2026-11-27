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
    assert is_simple_question("What is 2+2?") is True
    assert is_simple_question("Who are you?") is True
    assert is_simple_question("Explain photosynthesis in one sentence.") is True
    assert is_simple_question("Hello there!") is True
    assert is_simple_question("What is the capital of France?") is True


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

    # Phase 3A: Windows OS tools -> route to AGENTIC_DEEP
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
    ):
        assert is_simple_question(deep_prompt) is False, deep_prompt
        assert classify_route(deep_prompt) == AGENTIC_DEEP, deep_prompt


def test_format_messages_for_ollama():
    msgs = [{"role": "user", "content": "Hello"}]
    formatted = _format_messages_for_ollama(msgs)
    assert len(formatted) == 2
    assert formatted[0]["role"] == "system"
    assert "Liquidity AI" in formatted[0]["content"]
    assert formatted[1] == {"role": "user", "content": "Hello"}
