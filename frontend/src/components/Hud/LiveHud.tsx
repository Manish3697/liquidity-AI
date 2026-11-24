import { useState, useRef, useEffect, useCallback } from 'react';
import { Mic, MicOff, Square, Send, Sparkles, Volume2, Loader2, Radio } from 'lucide-react';
import { HologramCore, type HologramState } from '../HologramCore';
import { useSpeech } from '../../hooks/useSpeech';
import { useAudioVisualizer } from '../../hooks/useAudioVisualizer';
import { useAppStore } from '../../lib/store';
import { useTtsStore } from '../../lib/tts';
import { sendChatMessage, stopChatStream } from '../../lib/chat-sender';
import { stripThinkTags } from '../../lib/message-text';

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

  const messages = useAppStore((s) => s.messages);
  const streamState = useAppStore((s) => s.streamState);
  const activeId = useAppStore((s) => s.activeId);
  const selectedModel = useAppStore((s) => s.selectedModel);
  const modelLoading = useAppStore((s) => s.modelLoading);
  const speechEnabled = useAppStore((s) => s.settings.speechEnabled);

  const ttsState = useTtsStore((s) => s.state);
  const isTtsSpeaking = ttsState === 'speaking';
  const isStreaming = streamState.isStreaming && streamState.conversationId === activeId;

  const toggleHandsFree = useCallback(() => {
    setIsHandsFree((prev) => {
      const next = !prev;
      try {
        localStorage.setItem('liquidity-hands-free', String(next));
      } catch {}
      return next;
    });
  }, []);

  const {
    state: speechState,
    stream: micStream,
    startRecording,
    stopRecording,
    isRecording,
    isTranscribing,
  } = useSpeech();

  // Hands-Free conversation loop: when Liquidity AI finishes speaking, auto-resume listening
  useEffect(() => {
    if (!isHandsFree) {
      useTtsStore.getState().setOnPlaybackFinished(null);
      return;
    }

    const handlePlaybackFinished = () => {
      const curStream = useAppStore.getState().streamState;
      if (!curStream.isStreaming && !isRecording) {
        void startRecording();
      }
    };

    useTtsStore.getState().setOnPlaybackFinished(handlePlaybackFinished);

    return () => {
      useTtsStore.getState().setOnPlaybackFinished(null);
    };
  }, [isHandsFree, isRecording, startRecording]);

  // Determine current hologram state:
  // - listening: recording mic input
  // - thinking: waiting for tokens / reasoning
  // - speaking: TTS playing or streaming text with audio
  // - idle: waiting
  let hologramState: HologramState = 'idle';
  if (isRecording) {
    hologramState = 'listening';
  } else if (isStreaming && (!streamState.content || streamState.phase.toLowerCase().includes('thinking') || streamState.phase.toLowerCase().includes('agent'))) {
    hologramState = 'thinking';
  } else if (isTtsSpeaking || (isStreaming && !!streamState.content)) {
    hologramState = 'speaking';
  }

  // Audio reactivity via Web Audio API
  const { audioLevel, frequencyData } = useAudioVisualizer(
    micStream,
    isTtsSpeaking || (isStreaming && !!streamState.content),
  );

  // Handle mic toggle (via click or Space key)
  const toggleMic = useCallback(async () => {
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
  }, [isRecording, isStreaming, isTtsSpeaking, startRecording, stopRecording]);

  // Handle sending text input
  const handleSend = useCallback(() => {
    const text = inputText.trim();
    if (!text || isStreaming) return;
    setInputText('');
    void sendChatMessage(text);
  }, [inputText, isStreaming]);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      handleSend();
    }
  };

  // Keyboard shortcuts: Space (toggle mic when not typing), Esc (stop)
  useEffect(() => {
    const handleGlobalKeyDown = (e: KeyboardEvent) => {
      // Esc stops everything immediately
      if (e.key === 'Escape') {
        if (isRecording) {
          void stopRecording();
        }
        if (isStreaming) {
          stopChatStream();
        }
        if (isTtsSpeaking) {
          useTtsStore.getState().stop();
        }
        return;
      }

      // Space toggles mic when user is not typing in an input or textarea
      if (e.code === 'Space') {
        const target = e.target as HTMLElement | null;
        const isInput =
          target &&
          (target.tagName === 'INPUT' ||
            target.tagName === 'TEXTAREA' ||
            target.isContentEditable);
        if (!isInput) {
          e.preventDefault();
          void toggleMic();
        }
      }
    };

    window.addEventListener('keydown', handleGlobalKeyDown);
    return () => window.removeEventListener('keydown', handleGlobalKeyDown);
  }, [toggleMic, isRecording, isStreaming, isTtsSpeaking, stopRecording]);

  // Find latest user and assistant messages for floating subtitles
  const lastUserMsg = [...messages].reverse().find((m) => m.role === 'user');
  const lastAssistantMsg = [...messages].reverse().find((m) => m.role === 'assistant');

  const subtitleUserText = isRecording
    ? 'Listening to microphone...'
    : isTranscribing
      ? 'Transcribing voice input...'
      : lastUserMsg?.content || '';

  const assistantText = isStreaming
    ? streamState.content || streamState.phase || 'Analyzing request...'
    : lastAssistantMsg?.content
      ? stripThinkTags(lastAssistantMsg.content)
      : '';

  return (
    <div className="relative flex flex-col items-center justify-between h-full w-full overflow-hidden px-4 py-3 select-none">
      {/* Sci-Fi HUD Radar / Grid Overlays */}
      <div className="absolute inset-0 pointer-events-none flex items-center justify-center">
        {/* Subtle circular radar ring */}
        <div
          className="w-[500px] h-[500px] rounded-full border transition-all duration-1000 opacity-20 pointer-events-none"
          style={{
            borderColor:
              hologramState === 'thinking'
                ? 'var(--color-accent-amber)'
                : 'var(--color-accent)',
            boxShadow:
              hologramState === 'thinking'
                ? '0 0 60px rgba(245, 158, 11, 0.15)'
                : '0 0 60px rgba(0, 240, 255, 0.15)',
          }}
        />
        {/* Concentric subtle outer ring */}
        <div
          className="w-[660px] h-[660px] rounded-full border border-dashed border-[var(--color-border)] opacity-15 pointer-events-none"
        />
      </div>

      {/* Top Status Bar & Live State Badge */}
      <div className="z-10 flex flex-col items-center gap-1.5 mt-1">
        <div
          className="inline-flex items-center gap-2 px-3.5 py-1.5 rounded-full text-xs font-mono tracking-wider uppercase transition-all duration-300 border"
          style={{
            background:
              hologramState === 'listening'
                ? 'rgba(239, 68, 68, 0.12)'
                : hologramState === 'thinking'
                  ? 'rgba(245, 158, 11, 0.12)'
                  : hologramState === 'speaking'
                    ? 'rgba(56, 189, 248, 0.12)'
                    : 'rgba(0, 240, 255, 0.08)',
            borderColor:
              hologramState === 'listening'
                ? 'rgba(239, 68, 68, 0.5)'
                : hologramState === 'thinking'
                  ? 'rgba(245, 158, 11, 0.5)'
                  : hologramState === 'speaking'
                    ? 'rgba(56, 189, 248, 0.5)'
                    : 'rgba(0, 240, 255, 0.3)',
            color:
              hologramState === 'listening'
                ? '#f87171'
                : hologramState === 'thinking'
                  ? 'var(--color-accent-amber)'
                  : hologramState === 'speaking'
                    ? '#38bdf8'
                    : 'var(--color-accent)',
            boxShadow:
              hologramState === 'listening'
                ? '0 0 20px rgba(239, 68, 68, 0.25)'
                : hologramState === 'thinking'
                  ? '0 0 20px rgba(245, 158, 11, 0.25)'
                  : hologramState === 'speaking'
                    ? '0 0 20px rgba(56, 189, 248, 0.25)'
                    : '0 0 15px rgba(0, 240, 255, 0.15)',
          }}
        >
          {/* Status Indicator Icon */}
          {hologramState === 'listening' ? (
            <span className="relative flex h-2 w-2">
              <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-red-400 opacity-75" />
              <span className="relative inline-flex rounded-full h-2 w-2 bg-red-500" />
            </span>
          ) : hologramState === 'thinking' ? (
            <Loader2 size={12} className="animate-spin text-amber-400" />
          ) : hologramState === 'speaking' ? (
            <Volume2 size={12} className="animate-pulse text-sky-400" />
          ) : (
            <span className="w-2 h-2 rounded-full bg-cyan-400 animate-pulse" />
          )}

          <span className="font-semibold">
            {hologramState === 'listening'
              ? 'LISTENING // AUDIO INPUT'
              : hologramState === 'thinking'
                ? 'THINKING // REASONING'
                : hologramState === 'speaking'
                  ? 'SPEAKING // TRANSMITTING'
                  : 'LIQUIDITY AI // STANDBY'}
          </span>
        </div>

        {/* Active Model / Frequency Ribbon */}
        <div className="flex items-center gap-3 text-[11px] font-mono opacity-60 text-[var(--color-text-secondary)]">
          <span>MODEL: {selectedModel || 'OFFLINE'}</span>
          <span>&middot;</span>
          <span>AUDIO RX: {(audioLevel * 100).toFixed(0)}%</span>
          {isHandsFree && (
            <>
              <span>&middot;</span>
              <span className="text-cyan-400 font-semibold tracking-wide">AUTO-CONVERSATION</span>
            </>
          )}
        </div>
      </div>

      {/* Center 3D Holographic Energy Core */}
      <div className="relative flex-1 w-full max-w-[620px] flex items-center justify-center my-auto min-h-[300px]">
        <HologramCore
          state={hologramState}
          audioLevel={audioLevel}
          frequencyData={frequencyData}
          onClick={toggleMic}
        />
      </div>

      {/* Floating Subtitles & Live Dialogue Panel */}
      <div className="z-10 w-full max-w-[700px] flex flex-col gap-2 mb-3">
        {subtitleUserText || assistantText ? (
          <div
            className="w-full rounded-2xl p-4 transition-all duration-300 backdrop-blur-md border shadow-lg"
            style={{
              background: 'color-mix(in srgb, var(--color-surface) 75%, transparent)',
              borderColor:
                hologramState === 'listening'
                  ? 'rgba(239, 68, 68, 0.3)'
                  : hologramState === 'thinking'
                    ? 'rgba(245, 158, 11, 0.3)'
                    : 'var(--color-border)',
            }}
          >
            {/* User Prompt / Audio query */}
            {subtitleUserText && (
              <div className="flex items-start gap-2.5 text-xs text-[var(--color-text-secondary)] mb-1.5 font-mono">
                <span
                  className="px-1.5 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wider"
                  style={{
                    background: 'var(--color-bg-tertiary)',
                    color: 'var(--color-text)',
                  }}
                >
                  YOU
                </span>
                <span className="flex-1 italic">{subtitleUserText}</span>
              </div>
            )}

            {/* Assistant Response Subtitle */}
            {assistantText && (
              <div className="flex items-start gap-2.5 text-sm leading-relaxed text-[var(--color-text)]">
                <span
                  className="px-1.5 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wider font-mono shrink-0 mt-0.5"
                  style={{
                    background: 'var(--color-accent-subtle)',
                    color: 'var(--color-accent)',
                  }}
                >
                  AI
                </span>
                <p className="flex-1 max-h-[140px] overflow-y-auto pr-1">
                  {assistantText}
                </p>
              </div>
            )}
          </div>
        ) : (
          <div className="text-center text-xs font-mono text-[var(--color-text-tertiary)] py-2">
            PRESS <kbd className="px-1.5 py-0.5 rounded bg-[var(--color-bg-secondary)] border border-[var(--color-border)] text-[var(--color-text-secondary)]">SPACE</kbd> TO SPEAK &middot; CLICK SPHERE OR ENTER PROMPT BELOW
          </div>
        )}

        {/* HUD Control Bar & Input */}
        <div
          className="flex items-center gap-2 rounded-2xl px-3 py-2 backdrop-blur-md border transition-all duration-300 shadow-md"
          style={{
            background: 'color-mix(in srgb, var(--color-surface) 85%, transparent)',
            borderColor: 'var(--color-border)',
          }}
        >
          {/* Main Futuristic Hologram Mic Button */}
          <button
            onClick={toggleMic}
            disabled={isTranscribing}
            className="relative p-2.5 rounded-xl transition-all cursor-pointer flex items-center justify-center shrink-0"
            style={{
              background: isRecording
                ? 'var(--color-error)'
                : 'var(--color-accent-subtle)',
              color: isRecording ? '#ffffff' : 'var(--color-accent)',
              boxShadow: isRecording
                ? '0 0 25px rgba(239, 68, 68, 0.5)'
                : '0 0 15px rgba(0, 240, 255, 0.2)',
            }}
            title={isRecording ? 'Stop recording (Space)' : 'Start voice input (Space)'}
          >
            {isTranscribing ? (
              <Loader2 size={18} className="animate-spin" />
            ) : isRecording ? (
              <MicOff size={18} className="animate-pulse" />
            ) : (
              <Mic size={18} />
            )}
          </button>

          {/* Hands-Free Auto-Conversation Toggle */}
          <button
            onClick={toggleHandsFree}
            className="relative px-2.5 py-2 rounded-xl transition-all cursor-pointer flex items-center gap-1.5 shrink-0 border text-[11px] font-mono tracking-wider"
            style={{
              background: isHandsFree
                ? 'rgba(0, 240, 255, 0.15)'
                : 'var(--color-bg-secondary)',
              borderColor: isHandsFree ? 'var(--color-accent)' : 'var(--color-border)',
              color: isHandsFree ? 'var(--color-accent)' : 'var(--color-text-secondary)',
              boxShadow: isHandsFree ? '0 0 15px rgba(0, 240, 255, 0.2)' : 'none',
            }}
            title={
              isHandsFree
                ? 'Hands-Free Mode: ACTIVE (listens automatically after AI finishes speaking)'
                : 'Hands-Free Mode: OFF (click to enable continuous conversation)'
            }
          >
            <Radio size={14} className={isHandsFree ? 'animate-pulse text-cyan-400' : ''} />
            <span className="hidden sm:inline">HANDS-FREE</span>
          </button>

          {/* Quick HUD Text Input */}
          <input
            ref={inputRef}
            type="text"
            value={inputText}
            onChange={(e) => setInputText(e.target.value)}
            onKeyDown={handleKeyDown}
            disabled={isStreaming || modelLoading}
            placeholder={
              isRecording
                ? 'Listening to microphone...'
                : selectedModel
                  ? 'Command Liquidity AI...'
                  : 'Select model first (⌘K)...'
            }
            className="flex-1 bg-transparent outline-none text-sm text-[var(--color-text)] placeholder:text-[var(--color-text-tertiary)] font-sans"
          />

          {/* Stop / Cancel Action */}
          {(isStreaming || isTtsSpeaking || isRecording) ? (
            <button
              onClick={() => {
                if (isRecording) void stopRecording();
                if (isStreaming) stopChatStream();
                if (isTtsSpeaking) useTtsStore.getState().stop();
              }}
              className="p-2 rounded-xl transition-colors shrink-0 cursor-pointer text-white"
              style={{ background: 'var(--color-error)' }}
              title="Stop (Esc)"
            >
              <Square size={16} />
            </button>
          ) : (
            <button
              onClick={handleSend}
              disabled={!inputText.trim() || isStreaming || modelLoading}
              className="p-2 rounded-xl transition-colors shrink-0 cursor-pointer disabled:opacity-30 disabled:cursor-default"
              style={{
                background: inputText.trim() ? 'var(--color-accent)' : 'var(--color-bg-tertiary)',
                color: inputText.trim() ? 'white' : 'var(--color-text-tertiary)',
              }}
              title="Send (Enter)"
            >
              <Send size={16} />
            </button>
          )}
        </div>

        {/* Keyboard shortcut hints */}
        <div className="flex items-center justify-center gap-4 text-[10px] font-mono text-[var(--color-text-tertiary)] mt-0.5">
          <span><kbd className="px-1 py-0.2 bg-[var(--color-bg-secondary)] border border-[var(--color-border)] rounded">Space</kbd> Mic</span>
          <span>&middot;</span>
          <span><kbd className="px-1 py-0.2 bg-[var(--color-bg-secondary)] border border-[var(--color-border)] rounded">Esc</kbd> Stop</span>
          <span>&middot;</span>
          <span><kbd className="px-1 py-0.2 bg-[var(--color-bg-secondary)] border border-[var(--color-border)] rounded">Enter</kbd> Send</span>
        </div>
      </div>
    </div>
  );
}
