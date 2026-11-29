"""Route handlers for the OpenAI-compatible API server."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import uuid
import weakref
from dataclasses import replace
from typing import Any

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse

from openjarvis.core.paths import get_config_dir
from openjarvis.core.types import Message, Role, ToolCall
from openjarvis.server.model_capabilities import is_embed_only_model
from openjarvis.server.models import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    Choice,
    ChoiceMessage,
    ComplexityInfo,
    DeltaMessage,
    FileAnalyzeResponse,
    ModelListResponse,
    ModelObject,
    StreamChoice,
    UsageInfo,
)

router = APIRouter()


def _to_messages(chat_messages) -> list[Message]:
    """Convert Pydantic ChatMessage objects to core Message objects."""
    messages = []
    for m in chat_messages:
        role = Role(m.role) if m.role in {r.value for r in Role} else Role.USER
        messages.append(
            Message(
                role=role,
                content=m.content or "",
                name=m.name,
                tool_calls=[
                    ToolCall(
                        id=tool_call.get("id", ""),
                        name=tool_call.get("function", {}).get("name", ""),
                        arguments=tool_call.get("function", {}).get("arguments", "{}"),
                    )
                    for tool_call in (m.tool_calls or [])
                ]
                or None,
                tool_call_id=m.tool_call_id,
            )
        )
    return messages


def _ensure_identity_prompt(messages: list[Message], app_config) -> list[Message]:
    """Return one leading system message, adding identity when needed.

    The desktop UI's chat backend posts only user/assistant turns to
    ``/v1/chat/completions`` (see ``frontend/.../Chat/InputArea.tsx``), so
    nothing grounds the model's identity. Without a system prompt the model
    answers from its training identity (e.g. "I'm Claude", "I am Qwen"),
    which is what #540 reported. The CLI paths inject this via
    ``SystemPromptBuilder`` / ``BaseAgent``; the engine-direct server paths
    did not. This mirrors the agent fallback in ``agents/_stubs.py``.

    If any caller-supplied message already carries a system role, the caller
    has supplied their own grounding and we do not add the server identity.
    All system messages are still folded into one leading entry because some
    chat templates reject multiple or mid-history system roles. Internally
    tagged memory context does not count as caller grounding.

    Resolution of the identity text: the config comes from ``app.state`` when
    wired, otherwise ``load_config()``; the prompt itself is assembled by
    ``SystemPromptBuilder`` from ``agent.default_system_prompt`` plus the
    persona files (SOUL.md/MEMORY.md/USER.md), matching
    ``_build_managed_system_prompt`` in ``agent_manager_routes.py``. Config
    resolution is wrapped so a broken/missing config degrades to "no
    injection" rather than crashing the endpoint, but the failure is logged
    (per REVIEW.md — never silently swallow).
    """

    def _is_caller_system_prompt(m: Message) -> bool:
        return m.role == Role.SYSTEM and not m.metadata.get("memory_context")

    system_messages = [message for message in messages if message.role == Role.SYSTEM]
    caller_supplied_system = any(
        _is_caller_system_prompt(message) for message in system_messages
    )
    identity_already_applied = any(
        message.metadata.get("openjarvis_identity_prompt")
        for message in system_messages
    )

    prompt = ""
    if not caller_supplied_system and not identity_already_applied:
        try:
            cfg = app_config
            if cfg is None:
                from openjarvis.core.config import load_config

                cfg = load_config()

            from openjarvis.prompt.builder import SystemPromptBuilder

            builder = SystemPromptBuilder(
                agent_template=cfg.agent.default_system_prompt or "",
                memory_files_config=getattr(cfg, "memory_files", None),
                system_prompt_config=getattr(cfg, "system_prompt", None),
            )
            prompt = builder.build()
        except Exception:
            logging.getLogger("openjarvis.server").debug(
                "Identity system prompt resolution failed; "
                "serving request without identity grounding",
                exc_info=True,
            )

    system_parts = []
    if prompt:
        system_parts.append(prompt)
    system_parts.extend(message.text for message in system_messages if message.text)
    non_system_messages = [
        message for message in messages if message.role != Role.SYSTEM
    ]

    if not system_parts:
        return non_system_messages

    if system_messages:
        first_system = system_messages[0]
        metadata = dict(first_system.metadata)
        if prompt:
            # Preserve the first system message's metadata while tagging the
            # server-built identity so BaseAgent does not build it a second
            # time if this normalized conversation later reaches agent code.
            metadata["openjarvis_identity_prompt"] = True
        combined_system = replace(
            first_system,
            content="\n\n".join(system_parts),
            metadata=metadata,
        )
    else:
        combined_system = Message(
            role=Role.SYSTEM,
            content=prompt,
            metadata={"openjarvis_identity_prompt": True},
        )

    return [combined_system, *non_system_messages]


def _resolve_target_engine(engine: Any, model: str) -> Any:
    """Unwrap MultiEngine / telemetry / guardrail wrappers to the leaf engine."""
    target = engine
    for _ in range(10):
        if target is None:
            return None
        if type(target).__module__ == "openjarvis.engine.ollama":
            return target
        if hasattr(target, "_engine_for") and type(target).__module__ == "openjarvis.engine.multi":
            try:
                target = target._engine_for(model)
                continue
            except Exception:
                return None
        inst_dict = getattr(target, "__dict__", {})
        inner = inst_dict.get("_inner") or inst_dict.get("_engine")
        if inner is not None and inner is not target:
            target = inner
            continue
        break
    return target


@router.post("/v1/chat/completions")
async def chat_completions(request_body: ChatCompletionRequest, request: Request):
    """Handle chat completion requests (streaming and non-streaming)."""
    # Fast (<2ms) pre-thinking spelling, missing-space, and phonetic typo cleanup
    if request_body.messages:
        from openjarvis.core.query_normalizer import normalize_user_query

        for m in reversed(request_body.messages):
            if m.role == "user" and m.content:
                m.content = normalize_user_query(m.content)
                break

    engine = request.app.state.engine
    agent = getattr(request.app.state, "agent", None)
    model = request_body.model
    is_personal_mode = (request_body.mode or "").strip().lower() == "personal"
    if is_personal_mode:
        request_body.agentic_mode = False
        request_body.web_search = False
        request_body.deep_search = False
    agentic_enabled = bool(request_body.agentic_mode or request_body.deep_search) and not is_personal_mode
    use_server_agent = (
        agent is not None
        and agentic_enabled
        and not request_body.tools
        and (not request_body.stream or bool(getattr(agent, "_tools", None)))
    )

    # Inject memory context into messages before dispatching (skip work memory in personal mode)
    config = getattr(request.app.state, "config", None)
    memory_backend = getattr(request.app.state, "memory_backend", None)
    if (
        config is not None
        and config.agent.context_from_memory
        and request_body.messages
        and not is_personal_mode
    ):
        try:
            from openjarvis.tools.storage.context import ContextConfig, inject_context

            memory_service = getattr(request.app.state, "memory_service", None)
            facts = memory_service.list_facts() if memory_service is not None else []

            # Extract query from the last user message
            query_text = ""
            for m in reversed(request_body.messages):
                if m.role == "user" and m.content:
                    query_text = m.content
                    break

            if query_text:
                messages = _to_messages(request_body.messages)
                # Direct engine paths need the server identity folded into
                # memory here so adapters receive one leading system message.
                # Agent paths build that same identity in BaseAgent; injecting
                # it at both layers duplicates the prompt around memory.
                if not use_server_agent:
                    messages = _ensure_identity_prompt(messages, config)
                ctx_cfg = ContextConfig(
                    top_k=config.memory.context_top_k,
                    min_score=config.memory.context_min_score,
                    max_context_tokens=config.memory.context_max_tokens,
                )
                enriched = inject_context(
                    query_text,
                    messages,
                    memory_backend,
                    config=ctx_cfg,
                    facts=facts,
                )
                # Rebuild after identity/context merging so downstream engine
                # adapters always receive exactly one system message.
                from openjarvis.server.models import ChatMessage

                new_msgs = []
                for idx, msg in enumerate(enriched):
                    orig_msg = request_body.messages[idx] if idx < len(request_body.messages) else None
                    new_msgs.append(
                        ChatMessage(
                            role=msg.role.value,
                            content=msg.content,
                            name=msg.name,
                            tool_calls=[
                                {
                                    "id": tool_call.id,
                                    "type": "function",
                                    "function": {
                                        "name": tool_call.name,
                                        "arguments": tool_call.arguments,
                                    },
                                }
                                for tool_call in (msg.tool_calls or [])
                            ]
                            or None,
                            tool_call_id=getattr(msg, "tool_call_id", None),
                            images=getattr(orig_msg, "images", None) if orig_msg and orig_msg.role == msg.role.value else None,
                            attachments=getattr(orig_msg, "attachments", None) if orig_msg and orig_msg.role == msg.role.value else None,
                        )
                    )
                request_body.messages = new_msgs
        except Exception:
            logging.getLogger("openjarvis.server").debug(
                "Memory context injection failed",
                exc_info=True,
            )

    # Query persistent cross-chat long-term memory (<= 1,100 chars for num_ctx=4096 safety)
    # and apply optional Text Language instructions across FAST_DIRECT, Personal, and AGENTIC_DEEP.
    cross_chat_memory = ""
    raw_query_for_memory = ""
    for m in reversed(request_body.messages):
        if m.role == "user" and m.content:
            raw_query_for_memory = m.content
            break
    if raw_query_for_memory:
        try:
            from openjarvis.core.personal_memory import recall_relevant_memories

            cross_chat_memory = recall_relevant_memories(
                raw_query_for_memory,
                max_chars=1100,
            )
        except Exception:
            logging.getLogger("openjarvis.server").debug(
                "Cross-chat memory recall failed",
                exc_info=True,
            )

    try:
        from openjarvis.core.fast_router import build_language_instruction

        lang_rule = build_language_instruction(
            getattr(request_body, "text_language", "auto"),
            is_personal=is_personal_mode,
        )
    except Exception:
        lang_rule = ""

    supplemental_parts = [p for p in (cross_chat_memory, lang_rule) if p]
    if supplemental_parts and request_body.messages:
        from openjarvis.server.models import ChatMessage

        supplemental_block = "\n\n".join(supplemental_parts)
        if request_body.messages[0].role == "system":
            existing_sys = (request_body.messages[0].content or "").strip()
            missing = [p for p in supplemental_parts if p not in existing_sys]
            if missing:
                add_block = "\n\n".join(missing)
                request_body.messages[0].content = (
                    f"{existing_sys}\n\n{add_block}".strip()
                    if existing_sys
                    else add_block
                )
        else:
            request_body.messages.insert(
                0, ChatMessage(role="system", content=supplemental_block)
            )

    # Run complexity analysis on the last user message
    complexity_info = None
    query_text_for_complexity = ""
    for m in reversed(request_body.messages):
        if m.role == "user" and m.content:
            query_text_for_complexity = m.content
            break
    if query_text_for_complexity:
        try:
            from openjarvis.learning.routing.complexity import (
                adjust_tokens_for_model,
                score_complexity,
            )

            cr = score_complexity(query_text_for_complexity)
            suggested = adjust_tokens_for_model(
                cr.suggested_max_tokens,
                model,
            )
            complexity_info = ComplexityInfo(
                score=cr.score,
                tier=cr.tier,
                suggested_max_tokens=suggested,
            )
            # Bump max_tokens when complexity suggests more than what
            # the client requested — never reduce below the request value.
            if suggested > request_body.max_tokens:
                request_body.max_tokens = suggested
        except Exception:
            logging.getLogger("openjarvis.server").debug(
                "Complexity analysis failed",
                exc_info=True,
            )

    # Multimodal attachment extraction: fold CPU-extracted document context into
    # the last user turn (capped for num_ctx=4096) and detect attached images.
    from openjarvis.core.fast_router import (
        FAST_MODEL,
        get_ollama_host,
        is_simple_question,
        resolve_power_aware_model,
    )
    from openjarvis.core.file_analyzer import (
        is_vision_model,
        prepare_attachment_payload,
        select_vision_model,
    )

    ollama_host = get_ollama_host(config)
    attached_images, attached_doc_context = prepare_attachment_payload(
        attachments=request_body.attachments,
        messages=request_body.messages,
    )
    has_doc_attachments = bool(attached_doc_context)
    has_any_attachments = bool(
        attached_images
        or has_doc_attachments
        or request_body.attachments
        or any(
            getattr(m, "images", None) or getattr(m, "attachments", None)
            for m in request_body.messages
        )
    )
    if attached_doc_context:
        last_user_msg = None
        for m in reversed(request_body.messages):
            if m.role == "user":
                last_user_msg = m
                break
        if last_user_msg is not None:
            existing_text = (last_user_msg.content or "").strip()
            prefix = (
                f"{existing_text}\n\n"
                if existing_text
                else "Analyze the attached file(s) concisely and accurately.\n\n"
            )
            last_user_msg.content = (
                f"{prefix}[Attached File Context — Answer based on this extracted content]\n"
                f"{attached_doc_context}"
            )

    route_mode = (request_body.route_mode or "auto").strip().lower()
    _target_engine = _resolve_target_engine(engine, model)
    _is_real_engine = (
        _target_engine is not None
        and type(_target_engine).__module__ == "openjarvis.engine.ollama"
    )
    if _is_real_engine and not attached_images:
        model, _battery_saver_active = resolve_power_aware_model(model, route_mode=route_mode)
        request_body.model = model
    else:
        _battery_saver_active = False

    # Vision routing: any attached/pasted image routes cleanly through local Ollama
    # vision (gemma3:4b by default) while preserving the user's text model for later turns.
    if attached_images and _is_real_engine and not request_body.tools:
        try:
            vision_model = (
                model if is_vision_model(model) else await select_vision_model(ollama_host, preferred=model)
            )
            if request_body.stream:
                return await _handle_vision_stream(
                    request_body,
                    attached_images,
                    vision_model=vision_model,
                    ollama_host=ollama_host,
                    bus=getattr(request.app.state, "bus", None),
                    memory_service=getattr(request.app.state, "memory_service", None),
                    complexity_info=complexity_info,
                )
            return await _handle_vision_direct(
                request_body,
                attached_images,
                vision_model=vision_model,
                ollama_host=ollama_host,
                bus=getattr(request.app.state, "bus", None),
                memory_service=getattr(request.app.state, "memory_service", None),
                complexity_info=complexity_info,
            )
        except Exception:
            logging.getLogger("openjarvis.server").warning(
                "Local vision routing failed, falling back",
                exc_info=True,
            )

    route_mode = (request_body.route_mode or "auto").strip().lower()
    raw_user_query = query_text_for_complexity

    from openjarvis.core.fast_router import should_use_architect_pipeline

    if (
        _is_real_engine
        and not request_body.tools
        and not attached_images
        and should_use_architect_pipeline(
            raw_user_query,
            route_mode=route_mode,
            deep_search=request_body.deep_search,
            agentic_mode=request_body.agentic_mode,
            is_personal=is_personal_mode,
        )
    ):
        if request_body.stream:
            return await _handle_architect_stream(
                request_body,
                ollama_host,
                model=model,
                bus=getattr(request.app.state, "bus", None),
                memory_service=getattr(request.app.state, "memory_service", None),
                complexity_info=complexity_info,
            )
        return await _handle_architect_direct(
            request_body,
            ollama_host,
            model=model,
            bus=getattr(request.app.state, "bus", None),
            memory_service=getattr(request.app.state, "memory_service", None),
            complexity_info=complexity_info,
        )

    if is_personal_mode:
        is_simple = bool(_is_real_engine and not request_body.tools and not attached_images)
    elif request_body.deep_search:
        is_simple = False
    elif not request_body.agentic_mode:
        is_simple = bool(_is_real_engine and not request_body.tools and not attached_images)
    elif route_mode in ("deep", "architect", "code", "architect_code"):
        is_simple = False
    elif route_mode == "fast":
        is_simple = bool(_is_real_engine and not request_body.tools and not attached_images)
    else:
        is_simple = (
            _is_real_engine
            and not request_body.tools
            and is_simple_question(
                raw_user_query,
                messages=request_body.messages,
                has_attachments=has_any_attachments,
                agentic_mode=request_body.agentic_mode,
                web_search=request_body.web_search,
                deep_search=request_body.deep_search,
            )
        )

    # Document-only analysis without explicit tool actions also uses direct
    # no-tool inference so 4,200 chars + answer fit cleanly inside num_ctx=4096.
    use_direct_doc_analysis = (
        has_doc_attachments
        and not attached_images
        and not request_body.deep_search
        and route_mode != "deep"
        and _is_real_engine
        and not request_body.tools
        and not _prompt_needs_tools(raw_user_query)
    )

    if is_simple or use_direct_doc_analysis:
        try:
            if request_body.stream:
                return await _handle_fast_stream(
                    request_body,
                    ollama_host,
                    app_config=config,
                    bus=getattr(request.app.state, "bus", None),
                    memory_service=getattr(request.app.state, "memory_service", None),
                    complexity_info=complexity_info,
                )
            else:
                return await _handle_fast_direct(
                    request_body,
                    ollama_host,
                    app_config=config,
                    bus=getattr(request.app.state, "bus", None),
                    memory_service=getattr(request.app.state, "memory_service", None),
                    complexity_info=complexity_info,
                )
        except Exception:
            logging.getLogger("openjarvis.server").warning(
                "Fast query routing to Ollama failed, falling back to agent",
                exc_info=True,
            )

    if request_body.stream:
        # When the client passes `tools`, stream the model's raw
        # OpenAI-compat function-calling decision directly from the engine
        # (bypassing the agent) — the streaming mirror of the non-streaming
        # #454 fix. Routing client-supplied tools through a server-side agent
        # would execute the agent's different tool set and drop the raw tool
        # call the caller expects (#414).
        #
        # Without client-supplied tools, keep streaming requests on the
        # configured server agent so its server-side tool loop is available
        # to the desktop UI and other stream:true clients (#735). Fall back to
        # direct token streaming when no tool-bearing agent is configured.
        if request_body.tools:
            return await _handle_stream_tools(
                engine,
                model,
                request_body,
                complexity_info,
                app_config=config,
                bus=getattr(request.app.state, "bus", None),
                memory_service=getattr(request.app.state, "memory_service", None),
            )
        if use_server_agent:
            return await _handle_agent_stream(
                agent,
                model,
                request_body,
                complexity_info,
                trace_store=getattr(request.app.state, "trace_store", None),
                bus=getattr(request.app.state, "bus", None),
                memory_service=getattr(request.app.state, "memory_service", None),
            )
        return await _handle_stream(
            engine,
            model,
            request_body,
            complexity_info,
            trace_store=getattr(request.app.state, "trace_store", None),
            app_config=config,
            bus=getattr(request.app.state, "bus", None),
            memory_service=getattr(request.app.state, "memory_service", None),
        )

    # Non-streaming: use agent if available, otherwise direct engine call.
    #
    # EXCEPTION: when the client explicitly passed `tools`, they're asking
    # for raw OpenAI-compat function-calling — return the model's
    # tool_call decision verbatim. Routing through `_handle_agent` would
    # call `agent.run(input_text)`, which IGNORES `request_body.tools`,
    # runs the agent's own internal tool loop with its own (different)
    # tool spec, and returns only `result.content` — so the model's
    # tool_calls vanish and the user sees a generic acknowledgement
    # (e.g. "Understood. If you have another request...") that the
    # agent's re-prompted LLM produced. See #414.
    #
    # If a future caller needs agent orchestration WITH client-supplied
    # tools (e.g. injecting MCP tools through this endpoint and wanting
    # the agent to execute them), add an explicit opt-in header rather
    # than removing this guard — silent re-routing is what produced #414.
    # ``_handle_agent`` (sync ``agent.run()``) and ``_handle_direct`` (sync
    # ``engine.generate()``) both make blocking upstream calls; run them in a
    # worker thread so a slow/wedged non-streaming request can't stall the
    # event loop and every other concurrent request with it.
    if use_server_agent:
        response = await asyncio.to_thread(
            _handle_agent,
            agent,
            model,
            request_body,
            complexity_info,
            trace_store=getattr(request.app.state, "trace_store", None),
            bus=getattr(request.app.state, "bus", None),
        )
    else:
        bus = getattr(request.app.state, "bus", None)
        response = await asyncio.to_thread(
            _handle_direct,
            engine,
            model,
            request_body,
            bus=bus,
            complexity_info=complexity_info,
            app_config=config,
        )

    # Hand the completed exchange to the background memory services.
    _remember_exchange(
        getattr(request.app.state, "memory_service", None),
        query_text_for_complexity,
        response,
        bus=getattr(request.app.state, "bus", None),
        source="server.chat",
        chat_id=getattr(request_body, "chat_id", None),
        mode=getattr(request_body, "mode", None) or "work",
    )
    return response


def _response_content(response) -> str:
    """Extract assistant text from an OpenAI-compatible response object."""
    content = ""
    choices = getattr(response, "choices", None)
    if choices:
        content = getattr(choices[0].message, "content", "") or ""
    return content


def _record_completed_exchange(
    memory_service,
    user_text: str,
    assistant_text: str,
    *,
    bus=None,
    source: str = "server.chat",
    chat_id: str | None = None,
    mode: str = "work",
) -> None:
    """Publish or submit a completed exchange without blocking a reply."""
    if not user_text:
        return
    try:
        from openjarvis.core.personal_memory import record_exchange_async

        record_exchange_async(
            user_text,
            assistant_text,
            chat_id=chat_id,
            mode=mode or "work",
        )
    except Exception:
        logging.getLogger("openjarvis.server").debug(
            "Cross-chat personal_memory submit failed",
            exc_info=True,
        )
    try:
        if bus is not None:
            from openjarvis.memory import publish_completed_exchange

            publish_completed_exchange(
                bus,
                user_text,
                assistant_text,
                source=source,
            )
        elif memory_service is not None:
            memory_service.submit(user_text, assistant_text)
    except Exception:  # noqa: BLE001 — memory is best-effort, never fail a reply
        logging.getLogger("openjarvis.server").debug(
            "Memory submit failed",
            exc_info=True,
        )


def _remember_exchange(
    memory_service,
    user_text: str,
    response,
    *,
    bus=None,
    source: str = "server.chat",
    chat_id: str | None = None,
    mode: str = "work",
) -> None:
    """Record a completed non-streaming exchange."""
    _record_completed_exchange(
        memory_service,
        user_text,
        _response_content(response),
        bus=bus,
        source=source,
        chat_id=chat_id,
        mode=mode,
    )


def _engine_key_for_model(engine: Any, model: str) -> str | None:
    """Resolve the engine that advertised *model* through wrapper layers."""
    from openjarvis.engine.multi import MultiEngine
    from openjarvis.security.guardrails import GuardrailsEngine
    from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

    current = engine
    while current is not None:
        if isinstance(current, MultiEngine):
            return current.engine_key_for(model)
        if isinstance(current, InstrumentedEngine):
            current = current._inner
            continue
        if isinstance(current, GuardrailsEngine):
            current = current._engine
            continue
        engine_id = getattr(current, "engine_id", None)
        return engine_id if isinstance(engine_id, str) else None
    return None


def _local_engine_advertises(
    engine: Any, model: str, *, known_models: set[str] | None = None
) -> bool:
    """Whether a non-cloud engine behind *engine* lists *model* verbatim.

    Local OpenAI-compatible servers such as LM Studio advertise
    ``publisher/model`` IDs (e.g. ``qwen/qwen3-4b-2507``) that look like
    OpenRouter IDs to :func:`~openjarvis.server.cloud_router.is_cloud_model`.
    When a local engine lists the exact ID, it owns the model.
    """
    from openjarvis.engine.multi import MultiEngine
    from openjarvis.security.guardrails import GuardrailsEngine
    from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

    current = engine
    mapped_owner = False
    while True:
        if isinstance(current, InstrumentedEngine):
            current = current._inner
        elif isinstance(current, GuardrailsEngine):
            current = current._engine
        elif isinstance(current, MultiEngine):
            key = current.engine_key_for(model)
            current = next((eng for k, eng in current._engines if k == key), None)
            if current is None:
                return False
            mapped_owner = True
        else:
            break
    if getattr(current, "is_cloud", False) is True:
        return False
    if mapped_owner:
        return True
    if known_models is not None:
        return model in known_models
    try:
        return model in current.list_models()
    except Exception:
        logging.getLogger("openjarvis.server").debug(
            "Local model discovery failed; keeping ambiguous provider IDs local"
        )
        return "/" in model


def _uses_direct_cloud_router(engine: Any, model: str) -> bool:
    """Whether *model* should bypass the configured engine for direct cloud."""
    from openjarvis.server.cloud_router import get_provider, is_cloud_model

    if not is_cloud_model(model):
        return False
    engine_key = _engine_key_for_model(engine, model)
    if engine_key == "litellm":
        return False
    if engine_key == "nim":
        # Bare org/model IDs belong to the configured NIM backend. Explicit
        # cloud-provider namespaces and native cloud IDs retain their route.
        # Do not make a blocking model-list HTTP request on every chat turn.
        provider = get_provider(model)
        return "/" not in model or model.startswith(f"{provider}/")
    provider = get_provider(model)
    if model.startswith(f"{provider}/"):
        return True
    return not _local_engine_advertises(engine, model)


def _handle_direct(
    engine,
    model: str,
    req: ChatCompletionRequest,
    bus=None,
    complexity_info=None,
    app_config=None,
) -> ChatCompletionResponse:
    """Direct engine call without agent."""
    messages = _to_messages(req.messages)
    messages = _ensure_identity_prompt(messages, app_config)
    kwargs: dict[str, Any] = {}
    if req.tools:
        kwargs["tools"] = req.tools
    if bus:
        from openjarvis.telemetry.instrumented_engine import InstrumentedEngine
        from openjarvis.telemetry.wrapper import instrumented_generate

        # `app.state.engine` may already be an InstrumentedEngine (the
        # common case when telemetry is wired in). If we then wrap it
        # with `instrumented_generate`, BOTH layers fire a
        # TELEMETRY_RECORD per call:
        #
        #   - InstrumentedEngine.generate() publishes a FULL record
        #     (energy_joules, GPU stats, token_counting_version, ...).
        #   - instrumented_generate() publishes a BARE record (timing +
        #     tokens only; no energy meter, no version stamp).
        #
        # The doubled count was the dominant driver of the bimodal
        # Wh/token distribution on the public leaderboard.
        #
        # The fix below is NOT "unwrap and call instrumented_generate":
        # that would have replaced "doubled records" with "every
        # request emits only a bare record with no energy / no version",
        # which the leaderboard's `current_methodology_only=True` filter
        # would then drop entirely. Instead, when the engine is already
        # an InstrumentedEngine, skip the wrapper and call `generate`
        # directly — InstrumentedEngine publishes the full per-record
        # event itself with energy + version intact. Only fall back to
        # the lightweight wrapper for engines that aren't already
        # instrumented.
        if isinstance(engine, InstrumentedEngine):
            result = engine.generate(
                messages,
                model=model,
                temperature=req.temperature,
                max_tokens=req.max_tokens,
                **kwargs,
            )
        else:
            result = instrumented_generate(
                engine,
                messages,
                model=model,
                bus=bus,
                temperature=req.temperature,
                max_tokens=req.max_tokens,
                **kwargs,
            )
    else:
        result = engine.generate(
            messages,
            model=model,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
            **kwargs,
        )
    content = result.get("content", "")
    usage = result.get("usage", {})

    choice_msg = ChoiceMessage(role="assistant", content=content)
    # Include tool calls if present
    tool_calls = result.get("tool_calls")
    if tool_calls:
        choice_msg.tool_calls = [
            {
                "id": tc.get("id", ""),
                "type": "function",
                "function": {
                    "name": tc.get("name", ""),
                    "arguments": tc.get("arguments", "{}"),
                },
            }
            for tc in tool_calls
        ]

    return ChatCompletionResponse(
        model=model,
        choices=[
            Choice(
                message=choice_msg,
                finish_reason=result.get("finish_reason", "stop"),
            )
        ],
        usage=UsageInfo(
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
        ),
        complexity=complexity_info,
    )


# _handle_agent runs on a worker thread (via asyncio.to_thread) for both
# the streaming and non-streaming routes, so concurrent requests against
# the same shared agent execute on real OS threads and can genuinely
# interleave. A lock per agent *instance* serializes the
# override-run-restore critical section below so one request's temporary
# `model` override can never be read as another's "original" value (#759).
# Key by object identity rather than by the agent itself: custom agents may be
# unhashable or may not support weak references.  The values are weak so this
# registry retains neither the agent nor an idle lock.  A caller keeps the lock
# alive from lookup through the full override/run/restore critical section.
_agent_model_locks: "weakref.WeakValueDictionary[int, threading.Lock]" = (
    weakref.WeakValueDictionary()
)
_agent_model_locks_guard = threading.Lock()


def _get_agent_model_lock(agent: Any) -> threading.Lock:
    """Return the lock serializing model overrides for *agent*, creating it
    on first use. One lock per agent instance, not global, so unrelated
    agents don't serialize against each other."""
    agent_id = id(agent)
    with _agent_model_locks_guard:
        lock = _agent_model_locks.get(agent_id)
        if lock is None:
            lock = threading.Lock()
            _agent_model_locks[agent_id] = lock
        return lock


def _build_fast_system_prompt(req: ChatCompletionRequest, is_personal: bool) -> str | None:
    """Assemble base persona + cross-chat memory + Text language instruction cleanly."""
    from openjarvis.core.fast_router import DEFAULT_FAST_SYSTEM_PROMPT, get_personal_system_prompt

    extra_sys = ""
    if req.messages and req.messages[0].role == "system":
        extra_sys = (req.messages[0].content or "").strip()

    if is_personal:
        base = get_personal_system_prompt()
        if extra_sys and extra_sys != base:
            return f"{base}\n\n{extra_sys}"
        return base

    if extra_sys:
        return f"{DEFAULT_FAST_SYSTEM_PROMPT}\n\n{extra_sys}"
    return None


async def _handle_fast_direct(
    req: ChatCompletionRequest,
    ollama_host: str,
    *,
    app_config=None,
    bus=None,
    memory_service=None,
    complexity_info=None,
) -> ChatCompletionResponse:
    """Handle a simple question directly through Ollama with think: false."""
    from openjarvis.core.fast_router import FAST_MODEL, generate_fast_reply
    from openjarvis.server.models import (
        ChatCompletionResponse,
        Choice,
        ChoiceMessage,
        UsageInfo,
    )

    model = req.model if req.model and not req.model.startswith("cloud/") else FAST_MODEL
    is_personal = (req.mode or "").strip().lower() == "personal"

    query_text = ""
    for m in reversed(req.messages):
        if m.role == "user" and m.content:
            query_text = m.content
            break

    content = await generate_fast_reply(
        req.messages,
        model=model,
        host=ollama_host,
        temperature=req.temperature if req.temperature is not None else 0.7,
        max_tokens=req.max_tokens if req.max_tokens is not None else 1024,
        think=bool(req.deep_search) and not is_personal,
        system_prompt=_build_fast_system_prompt(req, is_personal),
    )

    if content:
        _record_completed_exchange(
            memory_service,
            query_text,
            content,
            bus=bus,
            source="server.chat.fast_direct",
            chat_id=getattr(req, "chat_id", None),
            mode=req.mode or "work",
        )

    choice_msg = ChoiceMessage(role="assistant", content=content)
    return ChatCompletionResponse(
        model=model,
        choices=[Choice(message=choice_msg, finish_reason="stop")],
        usage=UsageInfo(
            prompt_tokens=len(query_text.split()),
            completion_tokens=len(content.split()),
            total_tokens=len(query_text.split()) + len(content.split()),
        ),
        complexity=complexity_info,
    )


async def _handle_fast_stream(
    req: ChatCompletionRequest,
    ollama_host: str,
    *,
    app_config=None,
    bus=None,
    memory_service=None,
    complexity_info=None,
):
    """Stream a simple question directly from Ollama with think: false."""
    import json as _json

    from openjarvis.core.fast_router import FAST_MODEL, stream_fast_reply
    from openjarvis.server.models import (
        ChatCompletionChunk,
        DeltaMessage,
        StreamChoice,
    )

    model = req.model if req.model and not req.model.startswith("cloud/") else FAST_MODEL
    is_personal = (req.mode or "").strip().lower() == "personal"
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    query_text = ""
    for m in reversed(req.messages):
        if m.role == "user" and m.content:
            query_text = m.content
            break

    fast_system_prompt = _build_fast_system_prompt(req, is_personal)

    async def generate():
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(role="assistant"))],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        full_content = ""
        try:
            async for token in stream_fast_reply(
                req.messages,
                model=model,
                host=ollama_host,
                temperature=req.temperature if req.temperature is not None else 0.7,
                max_tokens=req.max_tokens if req.max_tokens is not None else 1024,
                think=bool(req.deep_search) and not is_personal,
                system_prompt=fast_system_prompt,
            ):
                full_content += token
                chunk = ChatCompletionChunk(
                    id=chunk_id,
                    model=model,
                    choices=[StreamChoice(delta=DeltaMessage(content=token))],
                )
                yield f"data: {chunk.model_dump_json()}\n\n"
        except Exception as exc:
            logging.getLogger("openjarvis.server").error(
                "Fast stream error: %s",
                exc,
                exc_info=True,
            )
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(content=f"\n\nError: {exc}"),
                        finish_reason="stop",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        finish_data = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(), finish_reason="stop")],
        )
        finish_dict = _json.loads(finish_data.model_dump_json())
        finish_dict.setdefault("telemetry", {})
        finish_dict["telemetry"]["engine"] = "ollama"
        finish_dict["telemetry"]["fast_path"] = True
        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()
        yield f"data: {_json.dumps(finish_dict)}\n\n"

        if full_content:
            _record_completed_exchange(
                memory_service,
                query_text,
                full_content,
                bus=bus,
                source="server.chat.fast_stream",
                chat_id=getattr(req, "chat_id", None),
                mode=req.mode or "work",
            )
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


async def _handle_architect_direct(
    req: ChatCompletionRequest,
    ollama_host: str,
    *,
    model: str = "qwen3:8b",
    bus=None,
    memory_service=None,
    complexity_info=None,
) -> ChatCompletionResponse:
    """Run Elephant-Goldfish two-stage coding pipeline synchronously for stream=False."""
    from openjarvis.agents.elephant_goldfish import run_elephant_goldfish_pipeline
    from openjarvis.server.models import (
        ChatCompletionResponse,
        Choice,
        ChoiceMessage,
        UsageInfo,
    )

    query_text = ""
    for m in reversed(req.messages):
        if m.role == "user" and m.content:
            query_text = m.content
            break

    res = await run_elephant_goldfish_pipeline(
        query_text,
        model=model or "qwen3:8b",
        ollama_host=ollama_host,
    )
    _record_completed_exchange(
        memory_service,
        query_text,
        res.summary_markdown,
        bus=bus,
        source="server.chat.architect",
        chat_id=getattr(req, "chat_id", None),
        mode=req.mode or "work",
    )
    return ChatCompletionResponse(
        model=model,
        choices=[Choice(message=ChoiceMessage(role="assistant", content=res.summary_markdown), finish_reason="stop")],
        usage=UsageInfo(
            prompt_tokens=len(query_text.split()),
            completion_tokens=len(res.summary_markdown.split()),
            total_tokens=len(query_text.split()) + len(res.summary_markdown.split()),
        ),
        complexity=complexity_info,
    )


async def _handle_architect_stream(
    req: ChatCompletionRequest,
    ollama_host: str,
    *,
    model: str = "qwen3:8b",
    bus=None,
    memory_service=None,
    complexity_info=None,
):
    """Run Elephant -> Goldfish -> Harness pipeline while streaming live SSE progress."""
    import json as _json

    from openjarvis.agents.elephant_goldfish import run_elephant_goldfish_pipeline
    from openjarvis.server.models import (
        ChatCompletionChunk,
        DeltaMessage,
        StreamChoice,
    )

    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    query_text = ""
    for m in reversed(req.messages):
        if m.role == "user" and m.content:
            query_text = m.content
            break

    async def generate():
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(role="assistant"))],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"
        yield f"event: agent_turn_start\ndata: {_json.dumps({'agent': 'elephant_goldfish', 'input': query_text[:200]})}\n\n"

        queue: asyncio.Queue[dict | None] = asyncio.Queue()

        def _on_progress(evt: dict) -> None:
            queue.put_nowait(evt)

        async def _runner():
            try:
                return await run_elephant_goldfish_pipeline(
                    query_text,
                    model=model or "qwen3:8b",
                    ollama_host=ollama_host,
                    progress_cb=_on_progress,
                )
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(_runner())

        try:
            while True:
                evt = await queue.get()
                if evt is None:
                    break
                stage = evt.get("stage", "")
                if stage == "elephant_start":
                    payload_ev = {"tool": "elephant_architect", "arguments": {"task": query_text[:120]}}
                    yield f"event: tool_call_start\ndata: {_json.dumps(payload_ev)}\n\n"
                elif stage == "elephant_done":
                    spec_path_str = evt.get("spec_path", ".egm_spec.md")
                    payload_ev = {
                        "tool": "elephant_architect",
                        "success": True,
                        "latency": 0.1,
                        "result": f"Spec saved: {spec_path_str}",
                    }
                    yield f"event: tool_call_end\ndata: {_json.dumps(payload_ev)}\n\n"
                elif stage == "goldfish_step_start":
                    fp_str = evt.get("file_path", "file")
                    payload_ev = {
                        "tool": f"goldfish:{fp_str}",
                        "arguments": {"step": evt.get("step_id"), "title": evt.get("title")},
                    }
                    yield f"event: tool_call_start\ndata: {_json.dumps(payload_ev)}\n\n"
                elif stage == "goldfish_step_done":
                    fp_str = evt.get("file_path", "file")
                    retries = evt.get("retries", 0)
                    toks = evt.get("input_tokens_est", 0)
                    payload_ev = {
                        "tool": f"goldfish:{fp_str}",
                        "success": bool(evt.get("success")),
                        "latency": 0.1,
                        "result": f"retries={retries}, tokens~{toks}",
                    }
                    yield f"event: tool_call_end\ndata: {_json.dumps(payload_ev)}\n\n"
                elif stage == "harness_verify":
                    payload_ev = {"tool": "code_harness_verify", "arguments": {"workspace": evt.get("workspace", "")}}
                    yield f"event: tool_call_start\ndata: {_json.dumps(payload_ev)}\n\n"
                elif stage == "pipeline_done":
                    payload_ev = {
                        "tool": "code_harness_verify",
                        "success": bool(evt.get("passed")),
                        "latency": 0.1,
                        "result": "Verified syntax and tests",
                    }
                    yield f"event: tool_call_end\ndata: {_json.dumps(payload_ev)}\n\n"

            res = await task
            content = res.summary_markdown
        except Exception as exc:
            logging.getLogger("openjarvis.server").error("Architect pipeline error: %s", exc, exc_info=True)
            content = f"Elephant–Goldfish pipeline encountered an error: {exc}"

        content_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(content=content))],
        )
        yield f"data: {content_chunk.model_dump_json()}\n\n"

        finish_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(), finish_reason="stop")],
        )
        finish_dict = _json.loads(finish_chunk.model_dump_json())
        finish_dict["telemetry"] = {"engine": "elephant_goldfish", "architect_mode": True}
        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()
        yield f"data: {_json.dumps(finish_dict)}\n\n"

        if content:
            _record_completed_exchange(
                memory_service,
                query_text,
                content,
                bus=bus,
                source="server.chat.architect_stream",
                chat_id=getattr(req, "chat_id", None),
                mode=req.mode or "work",
            )
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


def _prompt_needs_tools(text: str) -> bool:
    """Return True when a user prompt with an attached file explicitly asks for tool actions."""
    from openjarvis.core.fast_router import _COMPILED_COMPLEX

    lowered = (text or "").strip()
    if not lowered:
        return False
    # Ignore bare extension matches in attached filename descriptions; look for action verbs
    action_pat = re.compile(
        r"\b(run\s+command|execute|in\s+powershell|in\s+terminal|browse|open\s+(?:url|website|chrome|notepad)|save\s+to\s+workspace|write_workspace_file|clipboard)\b",
        re.IGNORECASE,
    )
    if action_pat.search(lowered):
        return True
    # Only flag _COMPILED_COMPLEX if explicitly requesting OS/web actions beyond reading attachment
    return any(p.search(lowered) for p in _COMPILED_COMPLEX if "shell" in p.pattern or "browser" in p.pattern or "clipboard" in p.pattern)


async def _handle_vision_direct(
    req: ChatCompletionRequest,
    images: list[str],
    *,
    vision_model: str,
    ollama_host: str,
    bus=None,
    memory_service=None,
    complexity_info=None,
) -> ChatCompletionResponse:
    """Handle a non-streaming vision turn through local Ollama multimodal /api/chat."""
    from openjarvis.core.file_analyzer import generate_vision_reply

    query_text = ""
    for m in reversed(req.messages):
        if m.role == "user" and m.content:
            query_text = m.content
            break

    content = await generate_vision_reply(
        req.messages,
        images,
        model=vision_model,
        host=ollama_host,
        temperature=req.temperature if req.temperature is not None else 0.4,
        max_tokens=req.max_tokens if req.max_tokens is not None else 1024,
    )

    if content:
        _record_completed_exchange(
            memory_service,
            query_text or "[image attachment]",
            content,
            bus=bus,
            source="server.chat.vision_direct",
        )

    choice_msg = ChoiceMessage(role="assistant", content=content)
    return ChatCompletionResponse(
        model=vision_model,
        choices=[Choice(message=choice_msg, finish_reason="stop")],
        usage=UsageInfo(
            prompt_tokens=len(query_text.split()),
            completion_tokens=len(content.split()),
            total_tokens=len(query_text.split()) + len(content.split()),
        ),
        complexity=complexity_info,
    )


async def _handle_vision_stream(
    req: ChatCompletionRequest,
    images: list[str],
    *,
    vision_model: str,
    ollama_host: str,
    bus=None,
    memory_service=None,
    complexity_info=None,
):
    """Stream a multimodal vision response from local Ollama (/api/chat)."""
    import json as _json

    from openjarvis.core.file_analyzer import stream_vision_reply

    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    query_text = ""
    for m in reversed(req.messages):
        if m.role == "user" and m.content:
            query_text = m.content
            break

    async def generate():
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=vision_model,
            choices=[StreamChoice(delta=DeltaMessage(role="assistant"))],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        full_content = ""
        try:
            async for token in stream_vision_reply(
                req.messages,
                images,
                model=vision_model,
                host=ollama_host,
                temperature=req.temperature if req.temperature is not None else 0.4,
                max_tokens=req.max_tokens if req.max_tokens is not None else 1024,
            ):
                full_content += token
                chunk = ChatCompletionChunk(
                    id=chunk_id,
                    model=vision_model,
                    choices=[StreamChoice(delta=DeltaMessage(content=token))],
                )
                yield f"data: {chunk.model_dump_json()}\n\n"
        except Exception as exc:
            logging.getLogger("openjarvis.server").error(
                "Vision stream error: %s",
                exc,
                exc_info=True,
            )
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=vision_model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(content=f"\n\nError: {exc}"),
                        finish_reason="stop",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        finish_data = ChatCompletionChunk(
            id=chunk_id,
            model=vision_model,
            choices=[StreamChoice(delta=DeltaMessage(), finish_reason="stop")],
        )
        finish_dict = _json.loads(finish_data.model_dump_json())
        finish_dict.setdefault("telemetry", {})
        finish_dict["telemetry"]["engine"] = "ollama"
        finish_dict["telemetry"]["vision_model"] = vision_model
        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()
        yield f"data: {_json.dumps(finish_dict)}\n\n"

        if full_content:
            _record_completed_exchange(
                memory_service,
                query_text or "[image attachment]",
                full_content,
                bus=bus,
                source="server.chat.vision_stream",
            )
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


_MAX_AGENT_HISTORY_MESSAGES = 6
_MAX_AGENT_HISTORY_CHARS = 4500


_MAX_AGENT_HISTORY_MESSAGES = 6
_MAX_AGENT_HISTORY_CHARS = 3600
_MAX_COMBINED_AGENT_TOKENS = 3600
_ESTIMATED_SCHEMA_AND_BASE_TOKENS = 1800


def _estimate_tokens_approx(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _trim_conversation_history(
    messages: list,
    *,
    max_messages: int = _MAX_AGENT_HISTORY_MESSAGES,
    max_chars: int = _MAX_AGENT_HISTORY_CHARS,
    max_total_tokens: int = _MAX_COMBINED_AGENT_TOKENS,
    reserved_tokens: int = _ESTIMATED_SCHEMA_AND_BASE_TOKENS,
) -> list:
    """Keep leading system messages plus recent turns strictly under 3600 total tokens.

    Always preserves the latest message (typically the current user prompt) and
    caps kept non-system history to *max_messages* turns while ensuring
    system prompt + tool schemas + kept messages remain safely below 3,600 tokens
    for num_ctx=4096 without spilling qwen3:8b onto CPU.
    """
    if not messages:
        return []

    system_msgs = [
        m
        for m in messages[:-1]
        if str(getattr(m, "role", "")).lower() in ("system", "role.system")
    ]
    non_system = [
        m
        for m in messages
        if str(getattr(m, "role", "")).lower() not in ("system", "role.system")
    ]
    if not non_system:
        return list(messages)

    system_tokens = sum(_estimate_tokens_approx(getattr(m, "content", None) or "") for m in system_msgs)
    token_room_for_non_system = max(512, int(max_total_tokens) - int(reserved_tokens) - system_tokens)
    char_ceiling = min(int(max_chars), token_room_for_non_system * 4)

    recent_candidates = non_system[-max(1, int(max_messages)) :]
    latest = recent_candidates[-1]
    latest_text = getattr(latest, "content", None) or ""
    budget_left = max(0, char_ceiling - len(latest_text))

    kept_prior = []
    for msg in reversed(recent_candidates[:-1]):
        msg_text = getattr(msg, "content", None) or ""
        msg_len = len(msg_text)
        if msg_len <= budget_left:
            kept_prior.append(msg)
            budget_left -= msg_len
        elif budget_left >= 200 and hasattr(msg, "model_copy"):
            # Trim oversized older reply to fit remaining character headroom cleanly
            truncated = msg_text[: budget_left - 3] + "..."
            kept_prior.append(msg.model_copy(update={"content": truncated}))
            budget_left = 0
        elif budget_left >= 200 and isinstance(msg, dict):
            truncated = msg_text[: budget_left - 3] + "..."
            kept_prior.append({**msg, "content": truncated})
            budget_left = 0
        else:
            break

    kept_prior.reverse()
    return [*system_msgs, *kept_prior, latest]


def _should_recover_browser_refusal(input_text: str, result: Any) -> bool:
    """Detect false website-opening refusals or empty web replies when no browser tool ran."""
    if not input_text or not isinstance(input_text, str):
        return False
    reply = (getattr(result, "content", "") or "").strip()

    browser_tools_used = {
        getattr(tr, "tool_name", "")
        for tr in (getattr(result, "tool_results", None) or [])
    }
    if browser_tools_used & {"nex_browse_task", "browser_action", "open_file_or_app", "web_search"}:
        return False

    from openjarvis.tools.nex_browser_agent import resolve_named_site_url

    looks_like_web_prompt = resolve_named_site_url(input_text) is not None or bool(
        re.search(
            r"\b(?:website|site|webpage|web\s*page|url|https?://|www\.|browse)\b",
            input_text,
            re.IGNORECASE,
        )
    )
    if not looks_like_web_prompt:
        return False

    if not reply:
        # Empty reply on a web prompt (e.g. context saturation / silent fail) recovers too
        return True

    refusal_pat = re.compile(
        r"(cannot\s+(?:directly\s+)?(?:open|access|browse|read|visit)\s+(?:external\s+|public\s+)?(?:websites?|web\s*pages?|urls?|sites?|the\s+web)"
        r"|can't\s+(?:directly\s+)?(?:open|access|browse|read|visit)\s+(?:external\s+)?(?:websites?|web\s*pages?|urls?|sites?)"
        r"|unable\s+to\s+(?:directly\s+)?(?:open|access|browse|read|visit)\s+(?:external\s+)?(?:websites?|web\s*pages?|urls?|sites?|the\s+web)"
        r"|due\s+to\s+security\s+and\s+policy\s+restrictions"
        r"|don't\s+have\s+(?:direct\s+)?access\s+to\s+(?:open\s+)?(?:websites?|the\s+internet|a\s+web\s+browser)"
        r"|do\s+not\s+have\s+(?:the\s+ability\s+to|direct\s+access\s+to)\s+(?:open|browse|access)\s+(?:websites?|external\s+sites?))",
        re.IGNORECASE,
    )
    return bool(refusal_pat.search(reply))


def _recover_from_browser_refusal(agent: Any, model: str, input_text: str, result: Any) -> Any:
    """Execute nex_browse_task and summarize with qwen3:8b when agent falsely refuses web browsing."""
    from openjarvis.core.types import Message, Role, ToolResult
    from openjarvis.tools.nex_browser_agent import nex_browse_task

    browse_res = nex_browse_task(task=input_text)
    if not browse_res.success or not browse_res.content:
        return result

    existing_results = list(getattr(result, "tool_results", None) or [])
    existing_results.append(browse_res)

    summary_messages = [
        Message(
            role=Role.SYSTEM,
            content=(
                "You are Liquidity AI. Using ONLY the live webpage data extracted below from Chrome, "
                "directly answer the user's question accurately and concisely without any refusal."
            ),
        ),
        Message(
            role=Role.USER,
            content=(
                f"User Request: {input_text}\n\n"
                f"Live Extracted Webpage Content:\n{browse_res.content[:2400]}"
            ),
        ),
    ]
    engine = getattr(agent, "_engine", None)
    target_model = model or getattr(agent, "_model", "") or "qwen3:8b"
    if engine is not None:
        try:
            gen = engine.generate(
                summary_messages,
                model=target_model,
                temperature=0.3,
                max_tokens=1024,
                think=False,
                keep_alive=-1,
                num_ctx=4096,
                num_thread=6,
            )
            recovered_text = (gen.get("content") or "").strip()
            if recovered_text:
                result.content = recovered_text
                result.tool_results = existing_results
                return result
        except Exception:
            logging.getLogger("openjarvis.server").debug(
                "Browser refusal recovery engine synthesis failed",
                exc_info=True,
            )

    result.content = browse_res.content
    result.tool_results = existing_results
    return result


def _handle_agent(
    agent,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    trace_store=None,
    bus=None,
) -> ChatCompletionResponse:
    """Run through agent.

    When *trace_store* is set, the agent run is wrapped in a
    ``TraceCollector`` (mirroring ``system/orchestrator.py``) so every
    completion records a ``Trace`` to ``traces.db``. Previously this endpoint
    called ``agent.run()`` raw, so the server never produced traces:
    ``traces.db`` stayed empty and spec_search's cold-start gate
    (``check_readiness``, min 20 traces) could never open.
    """
    from openjarvis.agents._stubs import AgentContext

    # Trim older conversation history before building AgentContext so input_tokens
    # stay well below num_ctx=4096 even in long multi-turn UI threads.
    trimmed_messages = _trim_conversation_history(list(req.messages or []))

    # Build context from prior messages
    ctx = AgentContext()
    if len(trimmed_messages) > 1:
        prior = _to_messages(trimmed_messages[:-1])
        for m in prior:
            ctx.conversation.add(m)

    # Windows PowerShell reminder for shell & tool commands
    import platform
    if platform.system() == "Windows":
        from openjarvis.core.types import Message, Role
        ps_reminder = (
            "Operating System & Browser Reminder: This is Windows 11. You HAVE live local, "
            "Office, and Chrome tools (get_system_info, find_largest_files, find_local_file, "
            "open_file_or_app, write_workspace_file, clipboard_tool, read_office_file, "
            "edit_excel_file, create_excel_file, create_document_file, file_read, shell_exec, "
            "nex_browse_task, browser_action). Execute safe read-only tools immediately — "
            "never claim you cannot access local files, drives, Desktop, or open websites. "
            "Use read_office_file/edit_excel_file/create_excel_file/create_document_file for .xlsx, .docx, and .pdf files. "
            "Use find_largest_files for disk space analysis. Use nex_browse_task or "
            "browser_action to open, search, click, and read public websites autonomously; "
            "for personal authenticated web apps (gemini.google.com, mail.google.com, etc.), "
            "open the URL via open_file_or_app in the user's signed-in Chrome and explain "
            "automated reading stays isolated from private logins for security.\n\n"
            "CRITICAL END-OF-PROMPT RULE: When the user asks to open or read ANY public "
            "website (e.g., 'open coinglass website and say what is the latest ETH data "
            "there visible'), IMMEDIATELY call `nex_browse_task` right now — NEVER output "
            "'I cannot directly open websites' or 'due to security and policy restrictions'."
        )
        if not any(ps_reminder in (m.text or "") for m in ctx.conversation.messages):
            ctx.conversation.add(Message(role=Role.SYSTEM, content=ps_reminder))

        if req.deep_search:
            ctx.conversation.add(
                Message(
                    role=Role.SYSTEM,
                    content=(
                        "Deep Search Mode is ON: perform thorough multi-step planning "
                        "and reasoning before giving your final answer."
                    ),
                )
            )
        if not req.web_search:
            ctx.conversation.add(
                Message(
                    role=Role.SYSTEM,
                    content=(
                        "Web Search toggle is OFF for this turn: do NOT browse or search "
                        "the web; answer strictly from local tools and offline knowledge."
                    ),
                )
            )

    # Last message is the input
    input_text = trimmed_messages[-1].content if trimmed_messages else ""

    # Override agent model, think mode, and web-search tools for this request (#759).
    _web_tool_names = frozenset({"nex_browse_task", "browser_action", "web_search"})
    with _get_agent_model_lock(agent):
        original_model = agent._model
        original_think = getattr(agent, "_think_override", None)
        original_tools = getattr(agent, "_tools", None)
        executor = getattr(agent, "_executor", None)
        original_exec_tools = getattr(executor, "_tools", None) if executor is not None else None

        if model:
            agent._model = model
        if req.deep_search:
            agent._think_override = True
        if not req.web_search:
            if isinstance(original_tools, list):
                agent._tools = [
                    t
                    for t in original_tools
                    if getattr(getattr(t, "spec", None), "name", "") not in _web_tool_names
                ]
            if isinstance(original_exec_tools, dict):
                executor._tools = {
                    k: v for k, v in original_exec_tools.items() if k not in _web_tool_names
                }
        try:
            if trace_store is not None:
                from openjarvis.traces.collector import TraceCollector

                collector = TraceCollector(agent, store=trace_store, bus=bus)
                result = collector.run(input_text, context=ctx)
            else:
                result = agent.run(input_text, context=ctx)
        finally:
            agent._model = original_model
            agent._think_override = original_think
            if original_tools is not None:
                agent._tools = original_tools
            if executor is not None and original_exec_tools is not None:
                executor._tools = original_exec_tools

    if req.web_search and _should_recover_browser_refusal(input_text, result):
        result = _recover_from_browser_refusal(agent, model, input_text, result)

    usage = UsageInfo(
        prompt_tokens=result.metadata.get("prompt_tokens", 0),
        completion_tokens=result.metadata.get("completion_tokens", 0),
        total_tokens=result.metadata.get("total_tokens", 0),
    )

    # Include audio metadata if the agent produced audio (e.g. morning digest)
    audio_meta = None
    audio_path = result.metadata.get("audio_path", "")
    if audio_path:
        from pathlib import Path

        from openjarvis.server.models import AudioMeta

        if Path(audio_path).exists():
            audio_meta = AudioMeta(url="/api/digest/audio")

    return ChatCompletionResponse(
        model=model,
        choices=[
            Choice(
                message=ChoiceMessage(
                    role="assistant",
                    content=result.content,
                    audio=audio_meta,
                ),
                finish_reason="stop",
            )
        ],
        usage=usage,
        complexity=complexity_info,
    )


async def _handle_agent_stream(
    agent,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    trace_store=None,
    bus=None,
    memory_service=None,
):
    """Run the configured agent and return its result as an SSE response.

    Agents own the tool-execution loop, which is synchronous today.  Run that
    loop in a worker thread and stream its final answer once complete.  This
    keeps ``stream:true`` clients (including the desktop UI) on the same agent
    and configured toolkit as non-streaming requests instead of bypassing the
    agent and silently dropping server-side tools.

    Requests that explicitly supply OpenAI ``tools`` continue to use
    ``_handle_stream_tools`` so their raw tool-call deltas are preserved.
    """
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    query_text = ""
    for message in reversed(req.messages):
        if message.role == "user" and message.content:
            query_text = message.content
            break

    async def generate():
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(role="assistant"))],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        try:
            response = await asyncio.to_thread(
                _handle_agent,
                agent,
                model,
                req,
                complexity_info,
                trace_store=trace_store,
                bus=bus,
            )
        except Exception as exc:
            logging.getLogger("openjarvis.server").error(
                "Agent stream error: %s",
                exc,
                exc_info=True,
            )
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content=f"Sorry, an error occurred: {exc}",
                        ),
                        finish_reason="stop",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        content = _response_content(response)
        if req.web_search and query_text:
            from types import SimpleNamespace as _SimpleNamespace

            probe = _SimpleNamespace(content=content, tool_results=[])
            if _should_recover_browser_refusal(query_text, probe):
                recovered = await asyncio.to_thread(
                    _recover_from_browser_refusal,
                    agent,
                    model,
                    query_text,
                    probe,
                )
                content = (getattr(recovered, "content", "") or "").strip() or content

        if content:
            content_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[StreamChoice(delta=DeltaMessage(content=content))],
            )
            yield f"data: {content_chunk.model_dump_json()}\n\n"

        import json as _json

        finish_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[
                StreamChoice(delta=DeltaMessage(), finish_reason="stop"),
            ],
        )
        finish_data = _json.loads(finish_chunk.model_dump_json())
        finish_data["usage"] = response.usage.model_dump()
        if complexity_info is not None:
            finish_data["complexity"] = complexity_info.model_dump()
        yield f"data: {_json.dumps(finish_data)}\n\n"

        _record_completed_exchange(
            memory_service,
            query_text,
            content,
            bus=bus,
            source="server.chat.stream",
            chat_id=getattr(req, "chat_id", None),
            mode=req.mode or "work",
        )
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


async def _handle_stream_tools(
    engine,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    app_config=None,
    bus=None,
    memory_service=None,
):
    """Stream a raw OpenAI-compat function-calling response via SSE.

    Used when the client passes `tools` together with `stream:true`.  Sources
    tool_calls from ``engine.stream_full()`` (which forwards the tools to the
    backend and parses tool_calls out of the streamed response) and emits them
    as SSE deltas, bypassing the agent entirely.  This is the streaming mirror
    of the non-streaming ``_handle_direct`` tool path.

    Engines without a tool-aware ``stream_full`` override fall back to the
    base-class default (content tokens + a ``stop`` finish_reason, no
    tool_calls) — identical to the prior plain-stream behaviour, so this never
    regresses non-tool-capable engines.
    """
    messages = _to_messages(req.messages)
    messages = _ensure_identity_prompt(messages, app_config)
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    use_cloud = await asyncio.to_thread(_uses_direct_cloud_router, engine, model)
    telemetry_engine = (
        "cloud" if use_cloud else (_engine_key_for_model(engine, model) or "ollama")
    )
    query_text = ""
    for _m in reversed(req.messages):
        if _m.role == "user" and _m.content:
            query_text = _m.content
            break

    async def generate():
        full_content = ""
        # Send the role chunk first (OpenAI convention).
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(role="assistant"))],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        finish_reason = "stop"
        try:
            async for sc in engine.stream_full(
                messages,
                model=model,
                temperature=req.temperature,
                max_tokens=req.max_tokens,
                tools=req.tools,
            ):
                if sc.content:
                    full_content += sc.content
                    content_chunk = ChatCompletionChunk(
                        id=chunk_id,
                        model=model,
                        choices=[StreamChoice(delta=DeltaMessage(content=sc.content))],
                    )
                    yield f"data: {content_chunk.model_dump_json()}\n\n"
                if sc.tool_calls:
                    tc_chunk = ChatCompletionChunk(
                        id=chunk_id,
                        model=model,
                        choices=[
                            StreamChoice(delta=DeltaMessage(tool_calls=sc.tool_calls))
                        ],
                    )
                    yield f"data: {tc_chunk.model_dump_json()}\n\n"
                if sc.finish_reason:
                    finish_reason = sc.finish_reason
        except Exception as exc:
            import logging

            logging.getLogger("openjarvis.server").error(
                "Tool stream error: %s",
                exc,
                exc_info=True,
            )
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content=f"\n\nError during generation: {exc}",
                        ),
                        finish_reason="stop",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        import json as _json

        finish_data = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(), finish_reason=finish_reason)],
        )
        finish_dict = _json.loads(finish_data.model_dump_json())
        # Tag the finish chunk with the engine label, matching _handle_stream
        # so UI/telemetry consumers see the same field on the tools path.
        finish_dict.setdefault("telemetry", {})
        finish_dict["telemetry"]["engine"] = telemetry_engine
        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()
        yield f"data: {_json.dumps(finish_dict)}\n\n"
        if full_content:
            _record_completed_exchange(
                memory_service,
                query_text,
                full_content,
                bus=bus,
                source="server.chat.stream",
            )
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


async def _handle_stream(
    engine,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    trace_store=None,
    app_config=None,
    bus=None,
    memory_service=None,
):
    """Stream response using SSE format.

    This no-agent fallback streams straight from the engine, bypassing the
    ``TraceCollector``. When *trace_store* is set we accumulate the streamed
    tokens and record a minimal ``Trace`` once the stream completes
    successfully.
    """
    import time

    from openjarvis.server.cloud_router import stream_cloud, stream_local

    messages = _to_messages(req.messages)
    messages = _ensure_identity_prompt(messages, app_config)
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    # Last user message — recorded as the trace query.
    query_text = ""
    for _m in reversed(req.messages):
        if _m.role == "user" and _m.content:
            query_text = _m.content
            break

    # Route directly to the right backend — bypasses engine routing entirely
    # so broken MultiEngine state can never misdirect requests.
    use_cloud = await asyncio.to_thread(_uses_direct_cloud_router, engine, model)
    telemetry_engine = (
        "cloud" if use_cloud else (_engine_key_for_model(engine, model) or "ollama")
    )

    async def generate():
        started_at = time.time()
        full_content = ""
        # Start with the configured route, then correct it below if the
        # MultiEngine safety path deliberately bypasses that route.
        actual_telemetry_engine = telemetry_engine
        # Send role chunk first
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[
                StreamChoice(
                    delta=DeltaMessage(role="assistant"),
                )
            ],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        try:
            # Cloud models → direct cloud API (reads keys from disk).
            # Local models → engine.stream() first so mock engines work in
            # tests.  Fall back to stream_local() only when the engine would
            # mis-route the request to a cloud backend (MultiEngine routing
            # confusion), which is detected by checking the routed engine's
            # is_cloud attribute.
            if use_cloud:
                token_iter = stream_cloud(
                    model, messages, req.temperature, req.max_tokens
                )
            else:
                # Use engine.stream() by default (preserves mock-engine
                # compatibility in tests).  Only fall back to stream_local()
                # when a real MultiEngine would mis-route the local model to a
                # cloud backend — detected via isinstance so mocks are not
                # accidentally matched.
                _use_local_fallback = False
                try:
                    from openjarvis.engine.multi import MultiEngine

                    _inner = getattr(engine, "_inner", engine)
                    if isinstance(_inner, MultiEngine):
                        _routed = _inner._engine_for(model)
                        if _routed is not None and getattr(_routed, "is_cloud", False):
                            _use_local_fallback = True
                except Exception:
                    pass
                if _use_local_fallback:
                    actual_telemetry_engine = "ollama"
                    token_iter = stream_local(
                        model, messages, req.temperature, req.max_tokens
                    )
                else:
                    token_iter = engine.stream(
                        messages,
                        model=model,
                        temperature=req.temperature,
                        max_tokens=req.max_tokens,
                    )
            async for token in token_iter:
                full_content += token
                chunk = ChatCompletionChunk(
                    id=chunk_id,
                    model=model,
                    choices=[
                        StreamChoice(
                            delta=DeltaMessage(content=token),
                        )
                    ],
                )
                yield f"data: {chunk.model_dump_json()}\n\n"
        except Exception as exc:
            # Surface errors as a content chunk so the frontend can
            # display them instead of silently failing.
            import logging

            logging.getLogger("openjarvis.server").error(
                "Stream error: %s",
                exc,
                exc_info=True,
            )
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content=f"\n\nError during generation: {exc}",
                        ),
                        finish_reason="stop",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        # Record a trace for the completed stream (best-effort; never breaks
        # the response). Mirrors the agent path so streamed chats also
        # populate traces.db.
        if trace_store is not None and full_content:
            from openjarvis.traces.collector import record_response_trace

            record_response_trace(
                trace_store,
                query=query_text,
                result=full_content,
                model=model,
                engine=actual_telemetry_engine,
                started_at=started_at,
                ended_at=time.time(),
            )

        if full_content:
            _record_completed_exchange(
                memory_service,
                query_text,
                full_content,
                bus=bus,
                source="server.chat.stream",
            )

        # Send finish chunk with usage data if available
        import json as _json

        finish_data = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[
                StreamChoice(
                    delta=DeltaMessage(),
                    finish_reason="stop",
                )
            ],
        )
        finish_dict = _json.loads(finish_data.model_dump_json())

        # Tag the finish chunk with the backend that actually yielded tokens,
        # including the explicit local fallback around a stale MultiEngine map.
        finish_dict.setdefault("telemetry", {})
        finish_dict["telemetry"]["engine"] = actual_telemetry_engine

        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()

        yield f"data: {_json.dumps(finish_dict)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


@router.get("/v1/models")
async def list_models(request: Request) -> ModelListResponse:
    """List selectable engine models for the installed-model picker.

    Direct cloud models live in the Cloud Models tab. Models advertised by a
    configured LiteLLM engine remain here because LiteLLM owns their routing
    and may use provider-qualified IDs that resemble OpenRouter IDs.
    """
    from openjarvis.server.cloud_router import is_cloud_model, list_local_models

    # Prefer engine.list_models() so mock engines work in tests.
    # Filter out direct-cloud model IDs that may appear via MultiEngine, but
    # retain provider-qualified IDs owned by configured engines like LiteLLM or NIM.
    # Fall back to direct Ollama query only when the engine returns nothing.
    engine = request.app.state.engine
    all_ids = await asyncio.to_thread(engine.list_models)
    known_models = set(all_ids)
    model_ids = [
        m
        for m in all_ids
        if not is_cloud_model(m)
        or _engine_key_for_model(engine, m) in ("litellm", "nim")
        or _local_engine_advertises(engine, m, known_models=known_models)
    ]
    if not model_ids:
        model_ids = await list_local_models()

    # Keep embed-only models out of the chat model picker. They still work for
    # memory/retrieval via the embedder path; putting them in /v1/models made
    # the UI auto-select nomic-embed-text and fail every generation with 400.
    model_ids = [m for m in model_ids if not is_embed_only_model(m)]

    # Put the server's configured model first. The web UI auto-selects
    # chatModels[0] when it has no stored preference, so without this the
    # picker lands on whatever the engine happens to list first (e.g. a 1B
    # model) instead of [intelligence] default_model.
    active_model = getattr(request.app.state, "model", "")
    if "qwen3:8b" in model_ids and (not active_model or active_model in ("qwen3:8b", "qwen3.5:2b")):
        model_ids = ["qwen3:8b"] + [m for m in model_ids if m != "qwen3:8b"]
    elif active_model and active_model in model_ids:
        model_ids = [active_model] + [m for m in model_ids if m != active_model]

    return ModelListResponse(
        data=[
            ModelObject(
                id=mid,
                owned_by=(
                    _engine_key_for_model(engine, mid)
                    if _engine_key_for_model(engine, mid) in ("litellm", "nim")
                    else "openjarvis"
                ),
            )
            for mid in model_ids
        ],
    )


@router.post("/v1/models/pull")
async def pull_model(request: Request):
    """Pull / download a model from the Ollama registry."""
    body = await request.json()
    model_name = body.get("model", "").strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="'model' field is required")

    engine = request.app.state.engine
    engine_name = getattr(request.app.state, "engine_name", "")
    # Only Ollama supports pulling
    if engine_name != "ollama" and getattr(engine, "engine_id", "") != "ollama":
        raise HTTPException(
            status_code=501,
            detail="Model pulling is only supported with the Ollama engine",
        )

    import httpx as _httpx

    host = getattr(engine, "_host", "http://localhost:11434")
    try:
        async with _httpx.AsyncClient(base_url=host, timeout=600.0) as client:
            resp = await client.post(
                "/api/pull",
                json={"name": model_name, "stream": False},
            )
        resp.raise_for_status()
    except (_httpx.ConnectError, _httpx.TimeoutException) as exc:
        raise HTTPException(status_code=502, detail=f"Ollama unreachable: {exc}")
    except _httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Ollama error: {exc.response.text[:300]}",
        )

    return {"status": "ok", "model": model_name}


@router.delete("/v1/models/{model_name:path}")
async def delete_model(model_name: str, request: Request):
    """Delete a model from Ollama."""
    engine = request.app.state.engine
    engine_name = getattr(request.app.state, "engine_name", "")
    if engine_name != "ollama" and getattr(engine, "engine_id", "") != "ollama":
        raise HTTPException(status_code=501, detail="Only supported with Ollama engine")

    import httpx as _httpx

    host = getattr(engine, "_host", "http://localhost:11434")
    try:
        async with _httpx.AsyncClient(base_url=host, timeout=30.0) as client:
            resp = await client.request(
                "DELETE",
                "/api/delete",
                json={"name": model_name},
            )
        resp.raise_for_status()
    except (_httpx.ConnectError, _httpx.TimeoutException) as exc:
        raise HTTPException(status_code=502, detail=f"Ollama unreachable: {exc}")
    except _httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Ollama error: {exc.response.text[:300]}",
        )

    return {"status": "deleted", "model": model_name}


@router.post("/v1/cloud/reload")
async def reload_cloud_engine(request: Request):
    """Hot-reload cloud API keys and (re-)initialize the cloud engine.

    Called by the desktop app immediately after the user saves a cloud API
    key so that cloud models become available without a full app restart.
    """
    import os

    submitted_keys: dict[str, str] | None = None
    try:
        body = await request.json()
        raw_keys = body.get("keys") if isinstance(body, dict) else None
        if isinstance(raw_keys, dict):
            submitted_keys = {
                str(k): str(v)
                for k, v in raw_keys.items()
                if str(k).endswith("_API_KEY")
            }
    except Exception:
        submitted_keys = None

    if submitted_keys is not None:
        for key, value in submitted_keys.items():
            if value:
                os.environ[key] = value
            else:
                os.environ.pop(key, None)
    else:
        # Compatibility fallback for non-desktop/manual configurations.
        keys_path = get_config_dir() / "cloud-keys.env"
        if keys_path.exists():
            for raw_line in keys_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    val = v.strip()
                    if (val.startswith('"') and val.endswith('"')) or (
                        val.startswith("'") and val.endswith("'")
                    ):
                        if len(val) >= 2:
                            val = val[1:-1]
                    os.environ[k.strip()] = val

    # Try to build a fresh CloudEngine.
    try:
        from openjarvis.engine.cloud import CloudEngine
        from openjarvis.engine.multi import MultiEngine

        cloud = CloudEngine()
        if not cloud.health():
            return {
                "status": "no_cloud",
                "message": "No cloud models available (check API keys)",
            }
    except Exception as exc:
        return {"status": "error", "message": str(exc)}

    # Locate the innermost engine, working through InstrumentedEngine layers.
    outer = request.app.state.engine
    inner = getattr(outer, "_inner", outer)

    if isinstance(inner, MultiEngine):
        # Replace or insert the cloud entry in the existing MultiEngine.
        new_engines = [(k, e) for k, e in inner._engines if k != "cloud"]
        new_engines.append(("cloud", cloud))
        inner._engines = new_engines
        inner._refresh_map()
    else:
        # Wrap the existing engine (which may be security-wrapped) with a new
        # MultiEngine that includes the cloud engine.
        engine_name = getattr(request.app.state, "engine_name", "local")
        new_multi = MultiEngine([(engine_name, inner), ("cloud", cloud)])
        if hasattr(outer, "_inner"):
            outer._inner = new_multi
        else:
            request.app.state.engine = new_multi
        request.app.state.engine_name = "multi"

    return {"status": "ok", "message": "Cloud engine reloaded"}


@router.get("/v1/savings")
async def savings(request: Request):
    """Return savings summary compared to cloud providers.

    Only includes telemetry from the current server session so that
    counters start at zero each time a new model + agent is launched.
    """
    from openjarvis.core.config import DEFAULT_CONFIG_DIR
    from openjarvis.server.savings import compute_savings, savings_to_dict
    from openjarvis.telemetry.aggregator import TelemetryAggregator

    db_path = DEFAULT_CONFIG_DIR / "telemetry.db"
    if not db_path.exists():
        empty = compute_savings(0, 0, 0)
        return savings_to_dict(empty)

    session_start = getattr(request.app.state, "session_start", None)

    agg = TelemetryAggregator(db_path)
    try:
        # current_methodology_only excludes pre-fix legacy rows from
        # the leaderboard's per-token efficiency numerator/denominator
        # — see the comment on _time_filter for the bimodal-Wh/token
        # background.
        summary = agg.summary(since=session_start, current_methodology_only=True)
        # Exclude cloud model tokens from savings — only local
        # inference counts toward cost savings.
        _cloud_prefixes = (
            "gpt-",
            "o1-",
            "o3-",
            "o4-",
            "claude-",
            "gemini-",
            "openrouter/",
        )
        local_models = [
            m
            for m in summary.per_model
            if not any(m.model_id.startswith(p) for p in _cloud_prefixes)
        ]
        result = compute_savings(
            prompt_tokens=sum(m.prompt_tokens for m in local_models),
            completion_tokens=sum(m.completion_tokens for m in local_models),
            total_calls=sum(m.call_count for m in local_models),
            session_start=session_start if session_start else 0.0,
            prompt_tokens_evaluated=sum(
                m.prompt_tokens_evaluated for m in local_models
            ),
        )
        return savings_to_dict(result)
    finally:
        agg.close()


@router.post("/v1/telemetry/reset")
async def reset_telemetry():
    """Clear all stored telemetry records.

    Useful after updating token-counting methodology — clears
    historical records that were computed under the old rules so
    that the savings dashboard and leaderboard submissions start
    fresh with corrected values.
    """
    from openjarvis.core.config import DEFAULT_CONFIG_DIR
    from openjarvis.telemetry.aggregator import TelemetryAggregator

    db_path = DEFAULT_CONFIG_DIR / "telemetry.db"
    if not db_path.exists():
        return {"status": "ok", "records_cleared": 0}

    agg = TelemetryAggregator(db_path)
    try:
        count = agg.clear()
    finally:
        agg.close()
    return {"status": "ok", "records_cleared": count}


@router.get("/v1/info")
async def server_info(request: Request):
    """Return server configuration: model, agent, engine."""
    agent = getattr(request.app.state, "agent", None)
    agent_id = getattr(agent, "agent_id", None) if agent else None
    # Fall back to configured agent name if agent didn't instantiate
    if agent_id is None:
        agent_id = getattr(request.app.state, "agent_name", None)
    return {
        "model": getattr(request.app.state, "model", ""),
        "agent": agent_id,
        "engine": getattr(request.app.state, "engine_name", ""),
    }


@router.get("/health")
async def health(request: Request):
    """Health check endpoint."""
    engine = request.app.state.engine
    healthy = engine.health()
    if not healthy:
        raise HTTPException(status_code=503, detail="Engine unhealthy")
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Channel endpoints
# ---------------------------------------------------------------------------


@router.get("/v1/channels")
async def list_channels(request: Request):
    """List available messaging channels."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        return {"channels": [], "message": "Channel bridge not configured"}
    channels = bridge.list_channels()
    return {"channels": channels, "status": bridge.status().value}


@router.post("/v1/channels/send")
async def channel_send(request: Request):
    """Send a message to a channel."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        raise HTTPException(status_code=503, detail="Channel bridge not configured")

    body = await request.json()
    channel_name = body.get("channel", "")
    content = body.get("content", "")
    conversation_id = body.get("conversation_id", "")

    if not channel_name or not content:
        raise HTTPException(
            status_code=400,
            detail="'channel' and 'content' are required",
        )

    ok = bridge.send(channel_name, content, conversation_id=conversation_id)
    if not ok:
        raise HTTPException(status_code=502, detail="Failed to send message")
    return {"status": "sent", "channel": channel_name}


@router.get("/v1/channels/status")
async def channel_status(request: Request):
    """Return channel bridge connection status."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        return {"status": "not_configured"}
    return {"status": bridge.status().value}


# ---------------------------------------------------------------------------
# Security scan endpoint
# ---------------------------------------------------------------------------


@router.get("/v1/security/scan")
async def security_scan():
    """Run a read-only security environment audit and return findings."""
    from openjarvis.cli.scan_cmd import PrivacyScanner

    scanner = PrivacyScanner()
    results = await asyncio.to_thread(scanner.run_all)
    return {
        "has_warnings": any(r.status == "warn" for r in results),
        "has_failures": any(r.status == "fail" for r in results),
        "findings": [
            {
                "name": r.name,
                "status": r.status,
                "message": r.message,
                "platform": r.platform,
            }
            for r in results
        ],
    }


@router.post("/v1/files/analyze", response_model=FileAnalyzeResponse)
async def analyze_uploaded_file(file: UploadFile = File(...)):
    """Extract text/tables from documents on CPU or base64-encode images for local vision."""
    from openjarvis.core.file_analyzer import MAX_UPLOAD_BYTES, analyze_uploaded_bytes

    filename = (file.filename or "upload.txt").strip() or "upload.txt"
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload limit",
        )

    try:
        result = await asyncio.to_thread(
            analyze_uploaded_bytes,
            filename,
            raw_bytes,
            file.content_type,
        )
    except Exception as exc:
        logging.getLogger("openjarvis.server").warning(
            "Failed to analyze uploaded file %s: %s",
            filename,
            exc,
            exc_info=True,
        )
        raise HTTPException(status_code=422, detail=f"Could not parse file '{filename}': {exc}") from exc

    return FileAnalyzeResponse(**result)


__all__ = ["router"]
