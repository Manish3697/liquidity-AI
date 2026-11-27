import { toast } from 'sonner';
import { useAppStore, generateId } from './store';
import { streamChat, streamResearch } from './sse';
import { fetchSavings, getBase, authHeaders } from './api';
import { serializeToolCallArguments } from './tool-call';
import { engineFromCompletionChunk, resolveChatEngine } from './chat-telemetry';
import { useTtsStore } from './tts';
import type {
  AttachedFile,
  ChatMessage,
  MessageTelemetry,
  ResearchSearchTrace,
  ResearchSource,
  TokenUsage,
  ToolCallInfo,
} from '../types';
import { collectImageBase64, toAttachmentPayloads } from './attachments';

let activeController: AbortController | null = null;
let activeTimer: ReturnType<typeof setInterval> | null = null;

export function stopChatStream(): void {
  if (activeController) {
    activeController.abort();
    activeController = null;
  }
  if (activeTimer) {
    clearInterval(activeTimer);
    activeTimer = null;
  }
  useAppStore.getState().resetStream();
  useTtsStore.getState().stop();
}

export async function sendChatMessage(
  content: string,
  options?: { attachments?: AttachedFile[] },
): Promise<void> {
  const text = content.trim();
  const state = useAppStore.getState();
  const readyAttachments = (options?.attachments ?? []).filter((f) => f.status === 'ready');

  if ((!text && readyAttachments.length === 0) || state.streamState.isStreaming) return;
  if (!state.selectedModel) {
    toast.error('Pick a model first (⌘K)');
    return;
  }

  let convId = state.activeId;
  if (!convId) {
    convId = state.createConversation(state.selectedModel);
  }

  const displayText =
    text ||
    `Analyze attached file${readyAttachments.length > 1 ? 's' : ''}: ${readyAttachments.map((f) => f.name).join(', ')}`;
  const attachedImages = collectImageBase64(readyAttachments);
  const attachmentPayloads = toAttachmentPayloads(readyAttachments);

  const userMsg: ChatMessage = {
    id: generateId(),
    role: 'user',
    content: displayText,
    timestamp: Date.now(),
    ...(readyAttachments.length > 0
      ? {
          attachments: readyAttachments.map((f) => ({
            name: f.name,
            kind: f.kind,
            previewUrl: f.previewUrl,
            size: f.size,
          })),
        }
      : {}),
  };
  state.addMessage(convId, userMsg);

  // Build API messages
  const currentMessages = useAppStore.getState().messages;
  const apiMessages = currentMessages.map((m, idx) => {
    const isLast = idx === currentMessages.length - 1;
    return {
      role: m.role,
      content: m.content,
      ...(isLast && attachedImages.length > 0 ? { images: attachedImages } : {}),
    };
  });

  const assistantMsg: ChatMessage = {
    id: generateId(),
    role: 'assistant',
    content: '',
    timestamp: Date.now(),
    isResearch: state.deepResearch || undefined,
  };
  state.addMessage(convId, assistantMsg);

  // Start streaming timer
  const startTime = Date.now();
  if (activeTimer) clearInterval(activeTimer);
  activeTimer = setInterval(() => {
    useAppStore.getState().setStreamState({ elapsedMs: Date.now() - startTime });
  }, 100);

  const controller = new AbortController();
  activeController = controller;

  let accumulatedContent = '';
  let usage: TokenUsage | undefined;
  let complexity: { score: number; tier: string; suggested_max_tokens: number } | undefined;
  let routedEngine: string | undefined;
  const toolCalls: ToolCallInfo[] = [];
  const researchTraces: ResearchSearchTrace[] = [];
  const researchSourcesByRef = new Map<number, ResearchSource>();
  const flushSources = () =>
    Array.from(researchSourcesByRef.values()).sort((a, b) => a.ref - b.ref);
  let lastFlush = 0;
  let ttftMs: number | undefined;

  state.setStreamState({
    conversationId: convId,
    isStreaming: true,
    phase: state.deepResearch ? 'Researching...' : 'Generating...',
    elapsedMs: 0,
    activeToolCalls: [],
    content: '',
  });

  state.addLogEntry({
    timestamp: Date.now(),
    level: 'info',
    category: 'chat',
    message: state.deepResearch
      ? `Research: "${text.slice(0, 80)}${text.length > 80 ? '...' : ''}"`
      : `Request: "${text.slice(0, 80)}${text.length > 80 ? '...' : ''}" → ${state.selectedModel}`,
  });

  const handsFreeActive =
    typeof localStorage !== 'undefined' &&
    localStorage.getItem('liquidity-hands-free') === 'true';
  const shouldStreamTts =
    state.viewMode === 'hud' || state.settings.speechEnabled || handsFreeActive;

  if (shouldStreamTts) {
    useTtsStore.getState().startStream(assistantMsg.id);
  }

  try {
    if (state.deepResearch) {
      for await (const ev of streamResearch(
        text,
        state.selectedModel,
        controller.signal,
      )) {
        if (ev.type === 'search_call') {
          const trace: ResearchSearchTrace = {
            id: generateId(),
            query: ev.arguments?.query ?? '',
            person: ev.arguments?.person,
            timeRange: ev.arguments?.time_range,
            status: 'pending',
          };
          researchTraces.push(trace);
          state.setStreamState({ phase: `Searching: ${trace.query}` });
          state.updateLastAssistant(
            convId,
            accumulatedContent,
            undefined,
            undefined,
            undefined,
            undefined,
            [...researchTraces],
            flushSources(),
          );
        } else if (ev.type === 'search_result') {
          const pending = [...researchTraces].reverse().find((t) => t.status === 'pending');
          if (pending) {
            pending.status = 'complete';
            pending.numHits = ev.num_hits;
            pending.topTitles = ev.top_titles;
          }
          if (ev.sources) {
            for (const src of ev.sources) {
              if (src && typeof src.ref === 'number' && !researchSourcesByRef.has(src.ref)) {
                researchSourcesByRef.set(src.ref, src);
              }
            }
          }
          state.updateLastAssistant(
            convId,
            accumulatedContent,
            undefined,
            undefined,
            undefined,
            undefined,
            [...researchTraces],
            flushSources(),
          );
        } else if (ev.type === 'synthesis') {
          if (!ttftMs) ttftMs = Date.now() - startTime;
          accumulatedContent += ev.text;
          if (shouldStreamTts) {
            useTtsStore.getState().pushStreamDelta(ev.text);
          }
          state.setStreamState({ content: accumulatedContent, phase: '' });
          const now = Date.now();
          if (now - lastFlush >= 80) {
            state.updateLastAssistant(
              convId,
              accumulatedContent,
              undefined,
              undefined,
              undefined,
              undefined,
              researchTraces.length > 0 ? [...researchTraces] : undefined,
              researchSourcesByRef.size > 0 ? flushSources() : undefined,
            );
            lastFlush = now;
          }
        } else if (ev.type === 'system_metrics') {
          state.setLiveEnergy({
            power_w: ev.power_w,
            energy_j: ev.energy_j,
            duration_s: ev.duration_s,
          });
        } else if (ev.type === 'done') {
          if (ev.usage) {
            usage = {
              prompt_tokens: ev.usage.prompt_tokens ?? 0,
              completion_tokens: ev.usage.completion_tokens ?? 0,
              total_tokens:
                ev.usage.total_tokens ??
                (ev.usage.prompt_tokens ?? 0) + (ev.usage.completion_tokens ?? 0),
            };
            state.incrementSavings(usage);
          }
          break;
        }
      }
    } else {
      for await (const sseEvent of streamChat(
        {
          model: state.selectedModel,
          messages: apiMessages,
          stream: true,
          temperature: state.settings.temperature,
          max_tokens: state.settings.maxTokens,
          ...(attachmentPayloads.length > 0 ? { attachments: attachmentPayloads } : {}),
          route_mode: state.routeMode,
          mode: state.sessionMode,
          chat_id: convId,
          text_language: state.textLanguage,
          speech_language: state.speechLanguage,
          web_search: state.sessionMode === 'personal' ? false : state.webSearch,
          agentic_mode: state.sessionMode === 'personal' ? false : state.agenticMode,
          deep_search: state.sessionMode === 'personal' ? false : state.deepSearch,
        },
        controller.signal,
      )) {
        const eventName = sseEvent.event;

        if (eventName === 'agent_turn_start') {
          state.setStreamState({ phase: 'Agent thinking...' });
        } else if (eventName === 'inference_start') {
          state.setStreamState({ phase: 'Generating...' });
        } else if (eventName === 'tool_call_start') {
          try {
            const data = JSON.parse(sseEvent.data);
            const tc: ToolCallInfo = {
              id: generateId(),
              tool: data.tool,
              arguments: serializeToolCallArguments(data.arguments),
              status: 'running',
            };
            toolCalls.push(tc);
            state.setStreamState({
              phase: `Calling ${data.tool}...`,
              activeToolCalls: [...toolCalls],
            });
            state.updateLastAssistant(convId, accumulatedContent, [...toolCalls]);
          } catch {}
        } else if (eventName === 'tool_call_end') {
          try {
            const data = JSON.parse(sseEvent.data);
            const tc = toolCalls.find((t) => t.tool === data.tool && t.status === 'running');
            if (tc) {
              tc.status = data.success ? 'success' : 'error';
              tc.latency = data.latency;
              tc.result = data.result;
            }
            state.setStreamState({
              phase: 'Generating...',
              activeToolCalls: [...toolCalls],
            });
            state.updateLastAssistant(convId, accumulatedContent, [...toolCalls]);
          } catch {}
        } else {
          try {
            const data = JSON.parse(sseEvent.data);
            const delta = data.choices?.[0]?.delta;
            if (data.usage) usage = data.usage;
            if (data.complexity) complexity = data.complexity;
            routedEngine = engineFromCompletionChunk(data) ?? routedEngine;
            if (delta?.content) {
              if (!ttftMs) ttftMs = Date.now() - startTime;
              accumulatedContent += delta.content;
              if (shouldStreamTts) {
                useTtsStore.getState().pushStreamDelta(delta.content);
              }
              state.setStreamState({ content: accumulatedContent, phase: '' });

              const now = Date.now();
              if (now - lastFlush >= 80) {
                state.updateLastAssistant(
                  convId,
                  accumulatedContent,
                  toolCalls.length > 0 ? [...toolCalls] : undefined,
                );
                lastFlush = now;
              }
            }
            if (data.choices?.[0]?.finish_reason === 'stop') break;
          } catch {}
        }
      }
    }
  } catch (err: any) {
    if (err.name === 'AbortError') {
      if (!accumulatedContent) accumulatedContent = '(Generation stopped)';
    } else {
      const errMsg = err?.message || String(err);
      accumulatedContent = accumulatedContent || `Error: ${errMsg}`;
      state.addLogEntry({
        timestamp: Date.now(),
        level: 'error',
        category: 'chat',
        message: `Stream error: ${errMsg}`,
      });
    }
  } finally {
    if (shouldStreamTts) {
      useTtsStore.getState().finishStream();
    }
    if (!accumulatedContent) {
      accumulatedContent = 'No response was generated. Please try again.';
    }
    const totalMs = Date.now() - startTime;
    const curState = useAppStore.getState();
    const selectedOwner = curState.models.find((m) => m.id === curState.selectedModel)?.owned_by;
    const engineLabel = resolveChatEngine({
      routedEngine,
      serverEngine: curState.serverInfo?.engine,
      selectedModel: curState.selectedModel,
      selectedOwner,
    });
    const telemetry: MessageTelemetry = {
      engine: engineLabel,
      model_id: curState.selectedModel,
      total_ms: totalMs,
      ttft_ms: ttftMs,
      tokens_per_sec: usage?.completion_tokens
        ? usage.completion_tokens / (totalMs / 1000)
        : undefined,
      complexity_score: complexity?.score,
      complexity_tier: complexity?.tier,
      suggested_max_tokens: complexity?.suggested_max_tokens,
    };

    let audioMeta: { url: string } | undefined;
    if (/\bdigest\b/i.test(text)) {
      try {
        const digestRes = await fetch(`${getBase()}/api/digest`, { headers: authHeaders() });
        if (digestRes.ok) {
          const digest = await digestRes.json();
          if (digest.audio_available) {
            audioMeta = { url: `${getBase()}/api/digest/audio` };
          }
        }
      } catch {}
    }

    curState.updateLastAssistant(
      convId,
      accumulatedContent,
      toolCalls.length > 0 ? toolCalls : undefined,
      usage,
      telemetry,
      audioMeta,
      researchTraces.length > 0 ? researchTraces : undefined,
      researchSourcesByRef.size > 0 ? flushSources() : undefined,
    );

    if (activeTimer) {
      clearInterval(activeTimer);
      activeTimer = null;
    }
    curState.resetStream();
    curState.addLogEntry({
      timestamp: Date.now(),
      level: 'info',
      category: 'chat',
      message: `Response: ${accumulatedContent.length} chars`,
    });
    activeController = null;

    if (!curState.deepResearch) {
      fetchSavings()
        .then((data) => useAppStore.getState().setSavings(data))
        .catch(() => {});
    }
  }
}
