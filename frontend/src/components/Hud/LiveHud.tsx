import { useState, useRef, useEffect, useCallback } from 'react';
import { Mic, MicOff, Square, ArrowUp, Plus, Volume2, Loader2, Radio, Copy, Check, GitBranch } from 'lucide-react';
import { toast } from 'sonner';
import { HologramCore, type HologramState } from '../HologramCore';
import { useSpeech } from '../../hooks/useSpeech';
import { useAudioVisualizer } from '../../hooks/useAudioVisualizer';
import { useAppStore } from '../../lib/store';
import { useTtsStore } from '../../lib/tts';
import { sendChatMessage, stopChatStream } from '../../lib/chat-sender';
import { stripStreamingThinkTags, stripThinkTags } from '../../lib/message-text';
import {
  ACCEPTED_FILE_TYPES,
  extractClipboardOrDropFiles,
  inferAttachmentKind,
  processPickedFile,
} from '../../lib/attachments';
import { AttachmentChipList, ControlToggles, LanguageSelectors, ModelModeSwitcher } from '../PromptControls';
import type { AttachedFile } from '../../types';

export function LiveHud() {
  const [inputText, setInputText] = useState('');
  const [attachments, setAttachments] = useState<AttachedFile[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const [sttNotice, setSttNotice] = useState<string | null>(null);
  const [isHandsFree, setIsHandsFree] = useState<boolean>(() => {
    try {
      return localStorage.getItem('liquidity-hands-free') === 'true';
    } catch {
      return false;
    }
  });
  const inputRef = useRef<HTMLInputElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const resumeTimerRef = useRef<number | null>(null);
  const sttNoticeTimerRef = useRef<number | null>(null);
  const isHandsFreeRef = useRef(isHandsFree);
  isHandsFreeRef.current = isHandsFree;

  const messages = useAppStore((s) => s.messages);
  const streamState = useAppStore((s) => s.streamState);
  const activeId = useAppStore((s) => s.activeId);
  const models = useAppStore((s) => s.models);
  const selectedModel = useAppStore((s) => s.selectedModel);
  const setSelectedModel = useAppStore((s) => s.setSelectedModel);
  const sessionMode = useAppStore((s) => s.sessionMode);
  const isPersonal = sessionMode === 'personal';
  const routeMode = useAppStore((s) => s.routeMode);
  const setRouteMode = useAppStore((s) => s.setRouteMode);
  const webSearch = useAppStore((s) => s.webSearch);
  const setWebSearch = useAppStore((s) => s.setWebSearch);
  const agenticMode = useAppStore((s) => s.agenticMode);
  const setAgenticMode = useAppStore((s) => s.setAgenticMode);
  const deepSearch = useAppStore((s) => s.deepSearch);
  const setDeepSearch = useAppStore((s) => s.setDeepSearch);
  const textLanguage = useAppStore((s) => s.textLanguage);
  const setTextLanguage = useAppStore((s) => s.setTextLanguage);
  const speechLanguage = useAppStore((s) => s.speechLanguage);
  const setSpeechLanguage = useAppStore((s) => s.setSpeechLanguage);
  const branchConversation = useAppStore((s) => s.branchConversation);
  const modelLoading = useAppStore((s) => s.modelLoading);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const ttsState = useTtsStore((s) => s.state);
  const isTtsSpeaking = ttsState === 'speaking';
  const isStreaming = streamState.isStreaming && streamState.conversationId === activeId;
  const cleanStreamContent = isStreaming ? stripStreamingThinkTags(streamState.content) : '';

  const clearResumeTimer = useCallback(() => {
    if (resumeTimerRef.current !== null) {
      window.clearTimeout(resumeTimerRef.current);
      resumeTimerRef.current = null;
    }
  }, []);

  const toggleHandsFree = useCallback(() => {
    setIsHandsFree((prev) => {
      const next = !prev;
      if (!next) {
        clearResumeTimer();
      }
      try {
        localStorage.setItem('liquidity-hands-free', String(next));
      } catch {}
      return next;
    });
  }, [clearResumeTimer]);

  const clearSttNotice = useCallback(() => {
    if (sttNoticeTimerRef.current !== null) {
      window.clearTimeout(sttNoticeTimerRef.current);
      sttNoticeTimerRef.current = null;
    }
    setSttNotice(null);
  }, []);

  const showSttNotice = useCallback((msg: string) => {
    if (sttNoticeTimerRef.current !== null) {
      window.clearTimeout(sttNoticeTimerRef.current);
    }
    setSttNotice(msg);
    sttNoticeTimerRef.current = window.setTimeout(() => {
      sttNoticeTimerRef.current = null;
      setSttNotice(null);
    }, 4500);
  }, []);

  useEffect(() => {
    return () => {
      if (sttNoticeTimerRef.current !== null) {
        window.clearTimeout(sttNoticeTimerRef.current);
      }
    };
  }, []);

  const handleAutoTranscript = useCallback(
    (text: string) => {
      const cleaned = text.trim();
      if (cleaned) {
        clearSttNotice();
        if (useAppStore.getState().sessionMode === 'personal') {
          useTtsStore.getState().setVoiceProfile('personal_female');
        }
        void sendChatMessage(cleaned);
      }
    },
    [clearSttNotice],
  );

  const handleSpeechEmptyOrError = useCallback(
    (message: string, isError: boolean) => {
      const display = isError
        ? `Voice transcription error: ${message}`
        : message || "Couldn't catch that — try speaking again";
      showSttNotice(display);
      if (isHandsFreeRef.current) {
        clearResumeTimer();
        resumeTimerRef.current = window.setTimeout(() => {
          resumeTimerRef.current = null;
          if (!isHandsFreeRef.current) return;
          const curStream = useAppStore.getState().streamState;
          const curTts = useTtsStore.getState().state;
          if (!curStream.isStreaming && curTts === 'idle' && !isRecordingRef.current) {
            void startRecordingRef.current?.();
          }
        }, 650);
      }
    },
    [clearResumeTimer, showSttNotice],
  );

  const {
    stream: micStream,
    startRecording,
    stopRecording,
    cancelRecording,
    isRecording,
    isTranscribing,
  } = useSpeech({
    onAutoTranscript: handleAutoTranscript,
    onEmptyOrError: handleSpeechEmptyOrError,
  });

  const startRecordingRef = useRef(startRecording);
  startRecordingRef.current = startRecording;
  const isRecordingRef = useRef(isRecording);
  isRecordingRef.current = isRecording;

  // Hands-Free conversation loop: resume listening 500ms after Liquidity AI finishes speaking
  useEffect(() => {
    if (!isHandsFree) {
      clearResumeTimer();
      useTtsStore.getState().setOnPlaybackFinished(null);
      return;
    }

    const handlePlaybackFinished = () => {
      clearResumeTimer();
      resumeTimerRef.current = window.setTimeout(() => {
        resumeTimerRef.current = null;
        if (!isHandsFreeRef.current) return;
        const curStream = useAppStore.getState().streamState;
        const curTts = useTtsStore.getState().state;
        if (!curStream.isStreaming && curTts === 'idle' && !isRecordingRef.current) {
          void startRecording();
        }
      }, 500);
    };

    useTtsStore.getState().setOnPlaybackFinished(handlePlaybackFinished);

    return () => {
      clearResumeTimer();
      useTtsStore.getState().setOnPlaybackFinished(null);
    };
  }, [isHandsFree, startRecording, clearResumeTimer]);

  // Determine current orb state (keep THINKING while <think> blocks stream without final text)
  let hologramState: HologramState = 'idle';
  if (isRecording) {
    hologramState = 'listening';
  } else if (
    isStreaming &&
    (!cleanStreamContent ||
      streamState.phase.toLowerCase().includes('thinking') ||
      streamState.phase.toLowerCase().includes('agent'))
  ) {
    hologramState = 'thinking';
  } else if (isTtsSpeaking || (isStreaming && !!cleanStreamContent)) {
    hologramState = 'speaking';
  }

  // Audio reactivity via Web Audio API
  const { audioLevel, frequencyData } = useAudioVisualizer(
    micStream,
    isTtsSpeaking || (isStreaming && !!cleanStreamContent),
  );

  // Single-click mic starts listening immediately; clicking while active stops & sends
  const toggleMic = useCallback(async () => {
    clearResumeTimer();
    if (isRecording) {
      try {
        const text = await stopRecording();
        if (text && text.trim()) {
          clearSttNotice();
          if (useAppStore.getState().sessionMode === 'personal') {
            useTtsStore.getState().setVoiceProfile('personal_female');
          }
          void sendChatMessage(text.trim());
        }
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Transcription failed';
        handleSpeechEmptyOrError(msg, true);
      }
    } else {
      clearSttNotice();
      if (isStreaming) {
        stopChatStream();
      }
      if (isTtsSpeaking) {
        useTtsStore.getState().stop();
      }
      await startRecording();
    }
  }, [
    isRecording,
    isStreaming,
    isTtsSpeaking,
    startRecording,
    stopRecording,
    clearResumeTimer,
    clearSttNotice,
    handleSpeechEmptyOrError,
  ]);

  const stopAll = useCallback(() => {
    clearResumeTimer();
    if (isRecordingRef.current) {
      cancelRecording();
    }
    if (useAppStore.getState().streamState.isStreaming) {
      stopChatStream();
    }
    if (useTtsStore.getState().state !== 'idle') {
      useTtsStore.getState().stop();
    }
  }, [cancelRecording, clearResumeTimer]);

  const toggleMicRef = useRef(toggleMic);
  toggleMicRef.current = toggleMic;
  const stopAllRef = useRef(stopAll);
  stopAllRef.current = stopAll;

  const handleFiles = useCallback(async (fileList: File[]) => {
    if (!fileList.length) return;
    const placeholders: AttachedFile[] = fileList.map((f, idx) => ({
      id: `hud-pending-${Date.now()}-${idx}-${Math.random().toString(36).slice(2, 6)}`,
      name: f.name || `pasted-image-${Date.now()}.png`,
      mimeType: f.type || 'application/octet-stream',
      kind: inferAttachmentKind(f.name || 'clipboard-image.png', f.type || ''),
      size: f.size,
      status: 'processing',
    }));
    setAttachments((prev) => [...prev, ...placeholders]);

    await Promise.all(
      fileList.map(async (file, idx) => {
        const placeholderId = placeholders[idx].id;
        const processed = await processPickedFile(file);
        if (processed.status === 'error' && processed.error) {
          toast.error(`${file.name}: ${processed.error}`);
        }
        setAttachments((prev) =>
          prev.map((item) => (item.id === placeholderId ? { ...processed, id: placeholderId } : item)),
        );
      }),
    );
  }, []);

  const handleFileInputChange = useCallback(
    (e: React.ChangeEvent<HTMLInputElement>) => {
      const files = e.target.files ? Array.from(e.target.files) : [];
      e.target.value = '';
      if (files.length) void handleFiles(files);
    },
    [handleFiles],
  );

  const handlePaste = useCallback(
    (e: React.ClipboardEvent<HTMLInputElement>) => {
      const files = extractClipboardOrDropFiles(e.clipboardData);
      if (files.length > 0) {
        e.preventDefault();
        void handleFiles(files);
      }
    },
    [handleFiles],
  );

  const handleDrop = useCallback(
    (e: React.DragEvent<HTMLDivElement>) => {
      e.preventDefault();
      setIsDragging(false);
      const files = extractClipboardOrDropFiles(e.dataTransfer);
      if (files.length > 0) void handleFiles(files);
    },
    [handleFiles],
  );

  const removeAttachment = useCallback((id: string) => {
    setAttachments((prev) => prev.filter((item) => item.id !== id));
  }, []);

  // Handle sending text + attached files
  const handleSend = useCallback(() => {
    const text = inputText.trim();
    const readyAttachments = attachments.filter((f) => f.status === 'ready');
    const isProcessing = attachments.some((f) => f.status === 'processing');
    if (isProcessing) {
      toast.info('Reading attached file...');
      return;
    }
    if ((!text && readyAttachments.length === 0) || isStreaming) return;
    clearResumeTimer();
    setInputText('');
    setAttachments([]);
    void sendChatMessage(text, { attachments: readyAttachments });
  }, [inputText, attachments, isStreaming, clearResumeTimer]);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      handleSend();
    }
  };

  // Global capture-phase shortcuts: Space (toggle mic when not typing), Esc (always stop/cancel)
  useEffect(() => {
    const handleGlobalKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        stopAllRef.current();
        return;
      }

      if (e.code === 'Space') {
        const target = e.target as HTMLElement | null;
        const isInput =
          target &&
          (target.tagName === 'INPUT' ||
            target.tagName === 'TEXTAREA' ||
            target.isContentEditable);
        if (!isInput) {
          e.preventDefault();
          void toggleMicRef.current();
        }
      }
    };

    window.addEventListener('keydown', handleGlobalKeyDown, { capture: true });
    return () => window.removeEventListener('keydown', handleGlobalKeyDown, { capture: true });
  }, []);

  // Latest user & assistant messages for floating monochrome subtitles
  const lastUserMsg = [...messages].reverse().find((m) => m.role === 'user');
  const lastAssistantMsg = [...messages].reverse().find((m) => m.role === 'assistant');

  const subtitleUserText = isRecording
    ? 'Listening — auto-sends after 2.5s of silence...'
    : isTranscribing
      ? 'Transcribing speech...'
      : lastUserMsg?.content || '';

  const assistantText = isStreaming
    ? cleanStreamContent || streamState.phase || 'Thinking...'
    : lastAssistantMsg?.content
      ? stripThinkTags(lastAssistantMsg.content)
      : '';

  return (
    <div
      className="relative flex flex-col items-center justify-between h-full w-full overflow-hidden px-4 py-4 select-none"
      style={{ background: isPersonal ? '#05070D' : '#000000' }}
    >
      {/* Ambient halo behind the 3D HologramCore canvas */}
      <div className="absolute inset-0 pointer-events-none flex items-center justify-center">
        <div
          className="w-[480px] h-[480px] rounded-full transition-all duration-1000 pointer-events-none"
          style={{
            background: isPersonal
              ? hologramState === 'idle'
                ? 'radial-gradient(circle, rgba(37,99,235,0.12) 0%, transparent 68%)'
                : 'radial-gradient(circle, rgba(56,189,248,0.20) 0%, transparent 70%)'
              : hologramState === 'idle'
                ? 'radial-gradient(circle, rgba(255,157,28,0.06) 0%, transparent 68%)'
                : 'radial-gradient(circle, rgba(255,184,77,0.12) 0%, transparent 70%)',
          }}
        />
      </div>

      {/* Top Status Pill & Ribbon */}
      <div className="z-10 flex flex-col items-center gap-1.5 mt-1">
        <div
          data-testid="live-state-badge"
          className="inline-flex items-center gap-2 px-3.5 py-1.5 rounded-full text-[11px] font-mono tracking-wider uppercase transition-all duration-500"
          style={{
            background: isPersonal ? '#0A101F' : '#141417',
            border:
              hologramState === 'listening' || hologramState === 'speaking'
                ? isPersonal
                  ? '1px solid rgba(56, 189, 248, 0.48)'
                  : '1px solid rgba(255, 184, 77, 0.35)'
                : isPersonal
                  ? '1px solid rgba(56, 189, 248, 0.22)'
                  : '1px solid rgba(255, 255, 255, 0.08)',
            color:
              hologramState === 'idle'
                ? isPersonal
                  ? '#93C5FD'
                  : '#A1A1AA'
                : isPersonal
                  ? '#38BDF8'
                  : '#FFD166',
          }}
        >
          {hologramState === 'listening' ? (
            <span className="relative flex h-2 w-2">
              <span
                className="animate-ping absolute inline-flex h-full w-full rounded-full opacity-70"
                style={{ background: isPersonal ? '#38BDF8' : '#FFB84D' }}
              />
              <span
                className="relative inline-flex rounded-full h-2 w-2"
                style={{ background: isPersonal ? '#60A5FA' : '#FFD166' }}
              />
            </span>
          ) : hologramState === 'thinking' ? (
            <Loader2 size={12} className="animate-spin" style={{ color: isPersonal ? '#38BDF8' : '#FFB84D' }} />
          ) : hologramState === 'speaking' ? (
            <Volume2 size={12} style={{ color: isPersonal ? '#38BDF8' : '#FFD166' }} />
          ) : (
            <span
              className="w-2 h-2 rounded-full"
              style={{ background: isPersonal ? '#2563EB' : '#FF9D1C', opacity: 0.85 }}
            />
          )}

          <span className="font-medium">
            {hologramState === 'listening'
              ? 'LISTENING'
              : hologramState === 'thinking'
                ? 'THINKING'
                : hologramState === 'speaking'
                  ? 'SPEAKING'
                  : isPersonal
                    ? 'COMPANION'
                    : 'STANDBY'}
          </span>
        </div>

        {/* Active Model / Auto-Conversation Ribbon */}
        <div className="flex items-center gap-3 text-[11px] font-mono" style={{ color: isPersonal ? '#93C5FD' : '#A1A1AA' }}>
          <span>{selectedModel || 'Offline'}</span>
          <span className="opacity-40">&middot;</span>
          <span>Audio {(audioLevel * 100).toFixed(0)}%</span>
          {isHandsFree && (
            <>
              <span className="opacity-40">&middot;</span>
              <span style={{ color: isPersonal ? '#38BDF8' : '#FFFFFF' }}>Hands-Free</span>
            </>
          )}
        </div>
      </div>

      {/* Center 3D HologramCore Orb */}
      <div className="relative flex-1 w-full max-w-[620px] flex items-center justify-center my-auto min-h-[300px]">
        <HologramCore
          state={hologramState}
          palette={isPersonal ? 'blue' : 'amber'}
          audioLevel={audioLevel}
          frequencyData={frequencyData}
          onClick={toggleMic}
        />
      </div>

      {/* Floating Subtitles & Minimal Monochrome Controls */}
      <div className="z-10 w-full max-w-[700px] flex flex-col gap-2.5 mb-2">
        {subtitleUserText || assistantText || sttNotice ? (
          <div
            className="w-full rounded-2xl p-4 transition-all duration-300 backdrop-blur-md"
            style={{
              background: '#141417',
              border: '1px solid rgba(255, 255, 255, 0.08)',
            }}
          >
            {sttNotice && !isRecording && !isTranscribing && (
              <div
                data-testid="hud-stt-notice"
                className="flex items-center gap-2 text-xs font-mono mb-2 px-2.5 py-1.5 rounded-lg"
                style={{
                  background: isPersonal ? 'rgba(56, 189, 248, 0.14)' : 'rgba(255, 184, 77, 0.14)',
                  border: isPersonal
                    ? '1px solid rgba(56, 189, 248, 0.35)'
                    : '1px solid rgba(255, 184, 77, 0.35)',
                  color: isPersonal ? '#BAE6FD' : '#FDE68A',
                }}
              >
                <MicOff size={12} className="shrink-0" />
                <span>{sttNotice}</span>
              </div>
            )}
            {subtitleUserText && (
              <div
                className="flex items-start gap-2.5 text-xs mb-2 font-mono"
                style={{ color: '#A1A1AA' }}
              >
                <span
                  className="px-1.5 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wider shrink-0"
                  style={{
                    background: 'rgba(255, 255, 255, 0.08)',
                    color: '#FFFFFF',
                  }}
                >
                  You
                </span>
                <span className="flex-1">{subtitleUserText}</span>
                {!isRecording && !isTranscribing && lastUserMsg && (
                  <button
                    type="button"
                    data-testid="hud-copy-prompt-btn"
                    onClick={() => {
                      void navigator.clipboard.writeText(lastUserMsg.content);
                      setCopiedId(lastUserMsg.id);
                      window.setTimeout(() => setCopiedId(null), 1600);
                    }}
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] hover:text-white cursor-pointer shrink-0"
                    title="Copy prompt"
                  >
                    {copiedId === lastUserMsg.id ? <Check size={11} /> : <Copy size={11} />}
                    <span>{copiedId === lastUserMsg.id ? 'Copied' : 'Copy'}</span>
                  </button>
                )}
              </div>
            )}

            {assistantText && (
              <div className="flex flex-col gap-1.5">
                <div
                  className="flex items-start gap-2.5 text-sm leading-relaxed"
                  style={{ color: '#FFFFFF' }}
                >
                  <span
                    className="px-1.5 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wider font-mono shrink-0 mt-0.5"
                    style={{
                      background: '#FFFFFF',
                      color: '#09090B',
                    }}
                  >
                    AI
                  </span>
                  <p className="flex-1 max-h-[140px] overflow-y-auto pr-1">{assistantText}</p>
                </div>
                {!isStreaming && lastAssistantMsg && (
                  <div className="flex items-center gap-2 pl-8 text-[11px]" style={{ color: '#94A3B8' }}>
                    <button
                      type="button"
                      data-testid="hud-copy-response-btn"
                      onClick={() => {
                        void navigator.clipboard.writeText(assistantText);
                        setCopiedId(lastAssistantMsg.id);
                        window.setTimeout(() => setCopiedId(null), 1600);
                      }}
                      className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded hover:text-white cursor-pointer"
                    >
                      {copiedId === lastAssistantMsg.id ? <Check size={11} /> : <Copy size={11} />}
                      <span>{copiedId === lastAssistantMsg.id ? 'Copied' : 'Copy'}</span>
                    </button>
                    <button
                      type="button"
                      data-testid="hud-speak-loud-btn"
                      onClick={() => {
                        const tts = useTtsStore.getState();
                        const busy =
                          tts.speakingId === lastAssistantMsg.id &&
                          (tts.state === 'loading' || tts.state === 'speaking');
                        if (busy) tts.stop();
                        else void tts.speak(lastAssistantMsg.id, assistantText);
                      }}
                      className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded hover:text-white cursor-pointer"
                    >
                      <Volume2 size={11} />
                      <span>
                        {ttsState !== 'idle' && useTtsStore.getState().speakingId === lastAssistantMsg.id
                          ? 'Stop'
                          : 'Speak'}
                      </span>
                    </button>
                    <button
                      type="button"
                      data-testid="hud-branch-chat-btn"
                      onClick={() => {
                        const newId = branchConversation(activeId, lastAssistantMsg.id);
                        if (newId) toast.success('Branched into a new chat session');
                      }}
                      className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded hover:text-white cursor-pointer"
                    >
                      <GitBranch size={11} />
                      <span>Branch</span>
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        ) : (
          <div
            className="text-center text-xs font-mono py-2"
            style={{ color: '#A1A1AA' }}
          >
            Click the orb or press{' '}
            <kbd
              className="px-1.5 py-0.5 rounded"
              style={{
                background: '#141417',
                border: '1px solid rgba(255, 255, 255, 0.08)',
                color: '#FFFFFF',
              }}
            >
              Space
            </kbd>{' '}
            to speak &middot; Auto-sends after 2.5s silence
          </div>
        )}

        <div
          className="w-full"
          onDragOver={(e) => {
            e.preventDefault();
            setIsDragging(true);
          }}
          onDragLeave={() => setIsDragging(false)}
          onDrop={handleDrop}
        >
          <AttachmentChipList attachments={attachments} onRemove={removeAttachment} variant="hud" />
          <div className="mb-2 flex flex-wrap items-center justify-center gap-2">
            {!isPersonal && (
              <ControlToggles
                webSearch={webSearch}
                agenticMode={agenticMode}
                deepSearch={deepSearch}
                onToggleWebSearch={() => setWebSearch(!webSearch)}
                onToggleAgenticMode={() => setAgenticMode(!agenticMode)}
                onToggleDeepSearch={() => setDeepSearch(!deepSearch)}
                disabled={isStreaming}
                variant="hud"
              />
            )}
            <LanguageSelectors
              textLanguage={textLanguage}
              speechLanguage={speechLanguage}
              onChangeTextLanguage={setTextLanguage}
              onChangeSpeechLanguage={setSpeechLanguage}
              disabled={isStreaming}
              variant="hud"
            />
          </div>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept={ACCEPTED_FILE_TYPES}
            onChange={handleFileInputChange}
            className="hidden"
            data-testid="hud-file-picker-input"
          />

          {/* Monochrome Control Bar */}
          <div
            className="flex flex-wrap items-center gap-1.5 rounded-2xl px-2.5 py-2 backdrop-blur-md transition-all duration-300"
            style={{
              background: '#141417',
              border: isDragging
                ? '1px dashed rgba(255, 184, 77, 0.7)'
                : '1px solid rgba(255, 255, 255, 0.08)',
            }}
          >
            {/* Left + Attach Button */}
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              disabled={isStreaming || modelLoading}
              data-testid="attach-file-btn"
              aria-label="Attach files or images"
              title="Attach image, PDF, Word, Excel, CSV, or code file (or Ctrl+V screenshot)"
              className="w-8 h-8 rounded-full transition-colors cursor-pointer flex items-center justify-center shrink-0 disabled:opacity-40"
              style={{
                background: 'rgba(255, 255, 255, 0.08)',
                color: '#FFD166',
                border: '1px solid rgba(255, 184, 77, 0.25)',
              }}
            >
              <Plus size={16} />
            </button>

            {/* Single-click Mic Button */}
            <button
              onClick={toggleMic}
              disabled={isTranscribing}
              aria-label={isRecording ? 'Stop and send recording' : 'Start voice input'}
              className="relative p-2 rounded-xl transition-all cursor-pointer flex items-center justify-center shrink-0"
              style={{
                background: isRecording ? '#FFFFFF' : 'rgba(255, 255, 255, 0.08)',
                color: isRecording ? '#09090B' : '#FFFFFF',
                border: '1px solid rgba(255, 255, 255, 0.12)',
              }}
              title={isRecording ? 'Stop & send (Space)' : 'Tap once to speak (auto-sends on 2.5s silence)'}
            >
              {isTranscribing ? (
                <Loader2 size={17} className="animate-spin" />
              ) : isRecording ? (
                <MicOff size={17} />
              ) : (
                <Mic size={17} />
              )}
            </button>

            {/* Hands-Free Continuous Conversation Toggle */}
            <button
              onClick={toggleHandsFree}
              aria-pressed={isHandsFree}
              aria-label="HANDS-FREE"
              className="relative px-2 py-1.5 rounded-xl transition-all cursor-pointer flex items-center gap-1.5 shrink-0 text-[11px] font-mono tracking-wider"
              style={{
                background: isHandsFree ? '#FFFFFF' : 'transparent',
                border: '1px solid rgba(255, 255, 255, 0.08)',
                color: isHandsFree ? '#09090B' : '#A1A1AA',
              }}
              title={
                isHandsFree
                  ? 'Hands-Free: ON (resumes listening 500ms after AI finishes speaking)'
                  : 'Hands-Free: OFF (click to enable continuous voice loop)'
              }
            >
              <Radio size={13} className={isHandsFree ? 'animate-pulse' : ''} />
              <span className="hidden xl:inline">HANDS-FREE</span>
            </button>

            {/* Monochrome Text Input */}
            <input
              ref={inputRef}
              type="text"
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              onKeyDown={handleKeyDown}
              onPaste={handlePaste}
              disabled={isStreaming || modelLoading}
              placeholder={
                isRecording
                  ? 'Listening — pause 2.5s to send...'
                  : selectedModel
                    ? 'Message Liquidity AI or Ctrl+V screenshot...'
                    : 'Select model first (⌘K)...'
              }
              className="flex-1 min-w-[140px] bg-transparent outline-none text-sm font-sans placeholder:text-[#71717A]"
              style={{ color: '#FFFFFF' }}
            />

            {/* Right Inline Model/Mode Switcher & Circular Stop/Send */}
            <div className="flex items-center gap-1.5 shrink-0 ml-auto">
              <ModelModeSwitcher
                selectedModel={selectedModel}
                models={models}
                routeMode={routeMode}
                onSelectModel={setSelectedModel}
                onSelectRouteMode={setRouteMode}
                disabled={isStreaming || modelLoading}
                variant="hud"
              />

            {isStreaming || isTtsSpeaking || isRecording ? (
              <button
                onClick={stopAll}
                aria-label="Stop / Cancel"
                className="w-8 h-8 rounded-full flex items-center justify-center transition-colors shrink-0 cursor-pointer"
                style={{
                  background: 'rgba(255, 255, 255, 0.16)',
                  color: '#FFFFFF',
                  border: '1px solid rgba(255, 255, 255, 0.14)',
                }}
                title="Stop / Cancel (Esc)"
              >
                <Square size={14} />
              </button>
            ) : (
              <button
                onClick={handleSend}
                disabled={
                  (!inputText.trim() && !attachments.some((f) => f.status === 'ready')) ||
                  attachments.some((f) => f.status === 'processing') ||
                  isStreaming ||
                  modelLoading
                }
                aria-label="Send"
                className="w-8 h-8 rounded-full flex items-center justify-center transition-colors shrink-0 cursor-pointer disabled:opacity-30 disabled:cursor-default"
                style={{
                  background:
                    inputText.trim() || attachments.some((f) => f.status === 'ready')
                      ? isPersonal
                        ? '#38BDF8'
                        : '#FFB84D'
                      : 'rgba(255, 255, 255, 0.08)',
                  color:
                    inputText.trim() || attachments.some((f) => f.status === 'ready')
                      ? '#05070D'
                      : '#A1A1AA',
                }}
                title="Send (Enter)"
              >
                <ArrowUp size={16} />
              </button>
            )}
            </div>
          </div>
        </div>

        {/* Keyboard shortcut hints */}
        <div
          className="flex items-center justify-center gap-4 text-[10px] font-mono mt-0.5"
          style={{ color: '#71717A' }}
        >
          <span>
            <kbd
              className="px-1 rounded"
              style={{
                background: '#141417',
                border: '1px solid rgba(255,255,255,0.08)',
                color: '#A1A1AA',
              }}
            >
              Space
            </kbd>{' '}
            Mic
          </span>
          <span>&middot;</span>
          <span>
            <kbd
              className="px-1 rounded"
              style={{
                background: '#141417',
                border: '1px solid rgba(255,255,255,0.08)',
                color: '#A1A1AA',
              }}
            >
              Esc
            </kbd>{' '}
            Interrupt
          </span>
          <span>&middot;</span>
          <span>
            <kbd
              className="px-1 rounded"
              style={{
                background: '#141417',
                border: '1px solid rgba(255,255,255,0.08)',
                color: '#A1A1AA',
              }}
            >
              Enter
            </kbd>{' '}
            Send
          </span>
        </div>
      </div>
    </div>
  );
}
