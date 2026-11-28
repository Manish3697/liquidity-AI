"""Tests for Phase 5 Elephant-Goldfish coding engine and code_harness tools."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from openjarvis.agents.elephant_goldfish import (
    MAX_GOLDFISH_INPUT_TOKENS,
    run_elephant_goldfish_pipeline,
)
from openjarvis.core.fast_router import is_coding_task, should_use_architect_pipeline
from openjarvis.engine.ollama import OllamaEngine
from openjarvis.server.app import create_app
from openjarvis.tools.code_harness import (
    CheckCodeSyntaxTool,
    PreviewGitDiffTool,
    RunWorkspaceTestsTool,
    safe_resolve_workspace_path,
)


def test_code_harness_tools_syntax_tests_diff_and_sandbox(tmp_path):
    # Path traversal out of sandbox must fail cleanly
    try:
        safe_resolve_workspace_path("../outside_escape.py", workspace_dir=tmp_path)
        raise AssertionError("Expected ValueError for path traversal")
    except ValueError:
        pass

    good_py = tmp_path / "calc.py"
    good_py.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    test_py = tmp_path / "test_calc.py"
    test_py.write_text("from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8")

    syn_ok = CheckCodeSyntaxTool().execute(file_path="calc.py", workspace_dir=str(tmp_path))
    assert syn_ok.success is True

    bad_py = tmp_path / "broken.py"
    bad_py.write_text("def oops(:\n    pass\n", encoding="utf-8")
    syn_bad = CheckCodeSyntaxTool().execute(file_path="broken.py", workspace_dir=str(tmp_path))
    assert syn_bad.success is False
    assert "syntax" in syn_bad.content.lower()

    pytest_res = RunWorkspaceTestsTool().execute(workspace_dir=str(tmp_path), target="test_calc.py")
    assert pytest_res.success is True, pytest_res.content

    diff_res = PreviewGitDiffTool().execute(repo_dir=str(Path.cwd()))
    assert diff_res.success is True
    assert "Status:" in diff_res.content


def test_elephant_goldfish_pipeline_self_repairs_broken_code(tmp_path):
    events: list[dict] = []
    call_log: list[dict] = []

    def fake_llm(messages: list[dict[str, str]], meta: dict) -> str:
        call_log.append({"messages": messages, "meta": meta})
        stage = meta.get("stage")
        if stage == "elephant":
            # Intentionally include a code fence to verify architect sanitizer strips raw code
            return (
                "# Architecture Spec: String Helper\n\n"
                "### Step 1: Implement helper\n"
                "- File: helper.py\n"
                "- Interfaces: slugify(text: str) -> str\n"
                "- Edge Cases: Strip whitespace and lowercase\n"
                "- Verify: pytest -q test_helper.py\n\n"
                "### Step 2: Unit tests\n"
                "- File: test_helper.py\n"
                "- Interfaces: test_slugify()\n"
                "- Edge Cases: Empty and mixed-case strings\n"
                "- Verify: pytest -q test_helper.py\n\n"
                "```python\n# should be stripped\n```\n\n"
                "## Verification Commands\n"
                "- pytest -q test_helper.py\n"
            )

        fp = meta.get("file_path")
        attempt = meta.get("attempt", 0)
        # Verify clean-context Goldfish isolation: only [system, user] and <= 3600 input tokens
        assert len(messages) == 2
        assert meta.get("input_tokens_est", 0) <= MAX_GOLDFISH_INPUT_TOKENS

        if fp == "helper.py":
            if attempt == 0:
                # Emit syntax error first to exercise DeepSeek-harness repair loop
                return "```python\ndef slugify(text: str) -> str\n    return text.strip().lower()\n```"
            assert "syntax" in messages[1]["content"].lower()
            return "```python\ndef slugify(text: str) -> str:\n    return text.strip().lower().replace(' ', '-')\n```"

        if fp == "test_helper.py":
            if attempt == 0:
                # Failing assertion first -> trigger Goldfish test repair loop
                return (
                    "```python\nfrom helper import slugify\n\n"
                    "def test_slugify():\n    assert slugify('Hi There') == 'WRONG'\n```"
                )
            assert "assert" in messages[1]["content"].lower()
            return (
                "```python\nfrom helper import slugify\n\n"
                "def test_slugify():\n    assert slugify('Hi There') == 'hi-there'\n```"
            )
        return ""

    res = asyncio.run(
        run_elephant_goldfish_pipeline(
            "Build a string slugify helper module and unit tests",
            workspace_dir=tmp_path,
            llm_fn=fake_llm,
            progress_cb=lambda e: events.append(e),
            max_retries=3,
        )
    )

    assert res.passed is True, res.summary_markdown
    assert (tmp_path / ".egm_spec.md").is_file()
    spec_text = (tmp_path / ".egm_spec.md").read_text(encoding="utf-8")
    assert "```" not in spec_text
    assert [r.file_path for r in res.step_results] == ["helper.py", "test_helper.py"]
    assert res.step_results[0].retries == 1
    assert res.step_results[1].retries == 1
    assert any(e.get("stage") == "elephant_done" for e in events)
    assert any(e.get("stage") == "goldfish_retry" for e in events)
    assert any(e.get("stage") == "pipeline_done" and e.get("passed") is True for e in events)


def test_architect_routing_triggers_and_sse_stream(monkeypatch, tmp_path):
    assert is_coding_task("Build a python module for invoice parsing with pytest") is True
    assert should_use_architect_pipeline("hello", route_mode="architect") is True
    assert should_use_architect_pipeline("write a python module with pytest", deep_search=True) is True
    assert should_use_architect_pipeline("write a python module with pytest", route_mode="architect", is_personal=True) is False
    assert should_use_architect_pipeline("write a python module", route_mode="architect", agentic_mode=False) is False

    from openjarvis.agents import elephant_goldfish
    from openjarvis.core.config import JarvisConfig

    async def _fake_pipeline(task, **kwargs):
        cb = kwargs.get("progress_cb")
        if cb:
            cb({"stage": "elephant_start", "workspace": str(tmp_path)})
            cb({"stage": "elephant_done", "spec_path": str(tmp_path / ".egm_spec.md"), "steps": ["app.py"]})
            cb({"stage": "goldfish_step_start", "step_id": 1, "file_path": "app.py", "title": "Implement app"})
            cb({"stage": "goldfish_step_done", "step_id": 1, "file_path": "app.py", "success": True, "retries": 0, "input_tokens_est": 220})
            cb({"stage": "harness_verify", "workspace": str(tmp_path)})
            cb({"stage": "pipeline_done", "passed": True})
        return elephant_goldfish.ElephantGoldfishResult(
            spec=elephant_goldfish.ElephantSpec("Test", tmp_path, tmp_path / ".egm_spec.md", "# Spec"),
            step_results=[],
            final_test_output="1 passed",
            diff_preview="clean",
            passed=True,
            summary_markdown="### Elephant–Goldfish Coding Run: Complete",
        )

    monkeypatch.setattr(elephant_goldfish, "run_elephant_goldfish_pipeline", _fake_pipeline)

    engine = OllamaEngine.__new__(OllamaEngine)
    engine.list_models = lambda: ["qwen3:8b"]
    engine.health = lambda: True

    cfg = JarvisConfig()
    cfg.analytics.enabled = False
    cfg.traces.enabled = False
    app = create_app(engine, "qwen3:8b", config=cfg)

    resp = TestClient(app).post(
        "/v1/chat/completions",
        json={
            "model": "qwen3:8b",
            "route_mode": "architect",
            "messages": [{"role": "user", "content": "Build a tiny utility"}],
            "stream": True,
        },
    )
    assert resp.status_code == 200
    body = resp.text
    assert "elephant_architect" in body
    assert "goldfish:app.py" in body
    assert "code_harness_verify" in body
    assert "Elephant–Goldfish Coding Run: Complete" in body
