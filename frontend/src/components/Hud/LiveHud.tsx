import { useState, useRef, useEffect, useCallback } from 'react';
import { Mic, MicOff, Square, Send, Volume2, Loader2, Radio } from 'lucide-react';
import { HologramCore, type HologramState } from '../HologramCore';
import { useSpeech } from '../../hooks/useSpeech';
import { useAudioVisualizer } from '../../hooks/useAudioVisualizer';
import { useAppStore } from '../../lib/store';
import { useTtsStore } from '../../lib/tts';
import { sendChatMessage, stopChatStream } from '../../lib/chat-sender';
import { stripStreamingThinkTags, stripThinkTags } from '../../lib/message-text';

export function LiveHud() {
  const [inputText, setInputText] = useState('');
  const [isHandsFree, setIsHandsFree] = useState<boolean>(() => {
    try {
      return localStorage.getItem('liquidity-hands-free') === 'true';
    } catch {
      return false;
    }
  });
  const inputRef = useRef<HTMLInputElement>(null);
  const resumeTimerRef = useRef<number | null>(null);
  const isHandsFreeRef = useRef(isHandsFree);
  isHandsFreeRef.current = isHandsFree;

  const messages = useAppStore((s) => s.messages);
  const streamState = useAppStore((s) => s.streamState);
  const activeId = useAppStore((s) => s.activeId);
  const selectedModel = useAppStore((s) => s.selectedModel);
  const modelLoading = useAppStore((s) => s.modelLoading);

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

  const handleAutoTranscript = useCallback((text: string) => {
    const cleaned = text.trim();
    if (cleaned) {
      void sendChatMessage(cleaned);
    }
  }, []);

  const {
    stream: micStream,
    startRecording,
    stopRecording,
    cancelRecording,
    isRecording,
    isTranscribing,
  } = useSpeech({ onAutoTranscript: handleAutoTranscript });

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
          void sendChatMessage(text.trim());
        }
      } catch {}
    } else {
      if (isStreaming) {
        stopChatStream();
      }
      if (isTtsSpeaking) {
        useTtsStore.getState().stop();
      }
      await startRecording();
    }
  }, [isRecording, isStreaming, isTtsSpeaking, startRecording, stopRecording, clearResumeTimer]);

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

  // Handle sending text input
  const handleSend = useCallback(() => {
    const text = inputText.trim();
    if (!text || isStreaming) return;
    clearResumeTimer();
    setInputText('');
    void sendChatMessage(text);
  }, [inputText, isStreaming, clearResumeTimer]);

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
      ? 'Transcribing speech on CPU...'
      : lastUserMsg?.content || '';

  const assistantText = isStreaming
    ? cleanStreamContent || streamState.phase || 'Thinking...'
    : lastAssistantMsg?.content
      ? stripThinkTags(lastAssistantMsg.content)
      : '';

  return (
    <div
      className="relative flex flex-col items-center justify-between h-full w-full overflow-hidden px-4 py-4 select-none"
      style={{ background: '#000000' }}
    >
      {/* Subtle warm golden ambient halo behind the pure #000000 J.A.R.V.I.S. canvas */}
      <div className="absolute inset-0 pointer-events-none flex items-center justify-center">
        <div
          className="w-[480px] h-[480px] rounded-full transition-all duration-1000 pointer-events-none"
          style={{
            background:
              hologramState === 'idle'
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
            background: '#141417',
            border:
              hologramState === 'listening' || hologramState === 'speaking'
                ? '1px solid rgba(255, 184, 77, 0.35)'
                : '1px solid rgba(255, 255, 255, 0.08)',
            color: hologramState === 'idle' ? '#A1A1AA' : '#FFD166',
          }}
        >
          {hologramState === 'listening' ? (
            <span className="relative flex h-2 w-2">
              <span className="animate-ping absolute inline-flex h-full w-full rounded-full opacity-70" style={{ background: '#FFB84D' }} />
              <span className="relative inline-flex rounded-full h-2 w-2" style={{ background: '#FFD166' }} />
            </span>
          ) : hologramState === 'thinking' ? (
            <Loader2 size={12} className="animate-spin" style={{ color: '#FFB84D' }} />
          ) : hologramState === 'speaking' ? (
            <Volume2 size={12} style={{ color: '#FFD166' }} />
          ) : (
            <span className="w-2 h-2 rounded-full" style={{ background: '#FF9D1C', opacity: 0.7 }} />
          )}

          <span className="font-medium">
            {hologramState === 'listening'
              ? 'LISTENING'
              : hologramState === 'thinking'
                ? 'THINKING'
                : hologramState === 'speaking'
                  ? 'SPEAKING'
                  : 'STANDBY'}
          </span>
        </div>

        {/* Active Model / Auto-Conversation Ribbon */}
        <div className="flex items-center gap-3 text-[11px] font-mono" style={{ color: '#A1A1AA' }}>
          <span>{selectedModel || 'Offline'}</span>
          <span className="opacity-40">&middot;</span>
          <span>Audio {(audioLevel * 100).toFixed(0)}%</span>
          {isHandsFree && (
            <>
              <span className="opacity-40">&middot;</span>
              <span style={{ color: '#FFFFFF' }}>Hands-Free</span>
            </>
          )}
        </div>
      </div>

      {/* Center Calm Golden J.A.R.V.I.S. Orb */}
      <div className="relative flex-1 w-full max-w-[620px] flex items-center justify-center my-auto min-h-[300px]">
        <HologramCore
          state={hologramState}
          audioLevel={audioLevel}
          frequencyData={frequencyData}
          onClick={toggleMic}
        />
      </div>

      {/* Floating Subtitles & Minimal Monochrome Controls */}
      <div className="z-10 w-full max-w-[700px] flex flex-col gap-2.5 mb-2">
        {subtitleUserText || assistantText ? (
          <div
            className="w-full rounded-2xl p-4 transition-all duration-300 backdrop-blur-md"
            style={{
              background: '#141417',
              border: '1px solid rgba(255, 255, 255, 0.08)',
            }}
          >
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
              </div>
            )}

            {assistantText && (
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

        {/* Monochrome Control Bar */}
        <div
          className="flex items-center gap-2 rounded-2xl px-3 py-2 backdrop-blur-md transition-all duration-300"
          style={{
            background: '#141417',
            border: '1px solid rgba(255, 255, 255, 0.08)',
          }}
        >
          {/* Single-click Mic Button */}
          <button
            onClick={toggleMic}
            disabled={isTranscribing}
            aria-label={isRecording ? 'Stop and send recording' : 'Start voice input'}
            className="relative p-2.5 rounded-xl transition-all cursor-pointer flex items-center justify-center shrink-0"
            style={{
              background: isRecording ? '#FFFFFF' : 'rgba(255, 255, 255, 0.08)',
              color: isRecording ? '#09090B' : '#FFFFFF',
              border: '1px solid rgba(255, 255, 255, 0.12)',
            }}
            title={isRecording ? 'Stop & send (Space)' : 'Tap once to speak (auto-sends on 2.5s silence)'}
          >
            {isTranscribing ? (
              <Loader2 size={18} className="animate-spin" />
            ) : isRecording ? (
              <MicOff size={18} />
            ) : (
              <Mic size={18} />
            )}
          </button>

          {/* Hands-Free Continuous Conversation Toggle */}
          <button
            onClick={toggleHandsFree}
            aria-pressed={isHandsFree}
            aria-label="HANDS-FREE"
            className="relative px-2.5 py-2 rounded-xl transition-all cursor-pointer flex items-center gap-1.5 shrink-0 text-[11px] font-mono tracking-wider"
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
            <Radio size={14} className={isHandsFree ? 'animate-pulse' : ''} />
            <span className="hidden xl:inline">HANDS-FREE</span>
          </button>

          {/* Monochrome Text Input */}
          <input
            ref={inputRef}
            type="text"
            value={inputText}
            onChange={(e) => setInputText(e.target.value)}
            onKeyDown={handleKeyDown}
            disabled={isStreaming || modelLoading}
            placeholder={
              isRecording
                ? 'Listening — pause 2.5s to send...'
                : selectedModel
                  ? 'Message Liquidity AI...'
                  : 'Select model first (⌘K)...'
            }
            className="flex-1 min-w-0 bg-transparent outline-none text-sm font-sans placeholder:text-[#71717A]"
            style={{ color: '#FFFFFF' }}
          />

          {/* Stop / Send Action */}
          {isStreaming || isTtsSpeaking || isRecording ? (
            <button
              onClick={stopAll}
              aria-label="Stop / Cancel"
              className="p-2 rounded-xl transition-colors shrink-0 cursor-pointer"
              style={{
                background: 'rgba(255, 255, 255, 0.14)',
                color: '#FFFFFF',
                border: '1px solid rgba(255, 255, 255, 0.12)',
              }}
              title="Stop / Cancel (Esc)"
            >
              <Square size={16} />
            </button>
          ) : (
            <button
              onClick={handleSend}
              disabled={!inputText.trim() || isStreaming || modelLoading}
              aria-label="Send"
              className="p-2 rounded-xl transition-colors shrink-0 cursor-pointer disabled:opacity-30 disabled:cursor-default"
              style={{
                background: inputText.trim() ? '#FFFFFF' : 'rgba(255, 255, 255, 0.06)',
                color: inputText.trim() ? '#09090B' : '#A1A1AA',
              }}
              title="Send (Enter)"
            >
              <Send size={16} />
            </button>
          )}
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
