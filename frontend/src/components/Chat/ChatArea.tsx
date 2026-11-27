import { useRef, useEffect, useState, useCallback } from 'react';
import { useNavigate } from 'react-router';
import { MessageBubble } from './MessageBubble';
import { InputArea } from './InputArea';
import { StreamingDots } from './StreamingDots';
import { LiveHud } from '../Hud/LiveHud';
import { useAppStore } from '../../lib/store';
import { shouldAutoplayFinishedReply, useTtsStore } from '../../lib/tts';
import { stripThinkTags } from '../../lib/message-text';
import {
  Sparkles,
  PanelRightOpen,
  PanelRightClose,
  Database,
  MessageSquare,
  Orbit,
  X,
  Briefcase,
  Heart,
  Brain,
  Share2,
  FileText,
  FileSpreadsheet,
  Image as ImageIcon,
} from 'lucide-react';
import { toast } from 'sonner';
import { listConnectors } from '../../lib/connectors-api';
import { downloadChatExport, downloadChatScreenshotPng } from '../../lib/export-chat';

function getGreeting(): string {
  const hour = new Date().getHours();
  if (hour < 12) return 'Good morning';
  if (hour < 18) return 'Good afternoon';
  return 'Good evening';
}

export function ChatArea() {
  const activeId = useAppStore((s) => s.activeId);
  const messages = useAppStore((s) => s.messages);
  const streamState = useAppStore((s) => s.streamState);
  const systemPanelOpen = useAppStore((s) => s.systemPanelOpen);
  const toggleSystemPanel = useAppStore((s) => s.toggleSystemPanel);
  const viewMode = useAppStore((s) => s.viewMode);
  const setViewMode = useAppStore((s) => s.setViewMode);
  const sessionMode = useAppStore((s) => s.sessionMode);
  const setSessionMode = useAppStore((s) => s.setSessionMode);
  const conversations = useAppStore((s) => s.conversations);
  const setMemoryModalOpen = useAppStore((s) => s.setMemoryModalOpen);
  const [shareMenuOpen, setShareMenuOpen] = useState(false);
  const chatViewportRef = useRef<HTMLDivElement>(null);
  const shareMenuRef = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();
  const listRef = useRef<HTMLDivElement>(null);
  const shouldAutoScroll = useRef(true);
  const wasStreaming = useRef(false);
  const lastScrollTop = useRef(0);
  const isCurrentChatStreaming = streamState.isStreaming && streamState.conversationId === activeId;

  // Autoplay: speak a reply once it is finished, never while it streams -- a
  // partial sentence would be synthesized and then cut off by the next chunk.
  // autoSpokenId fences the message so re-renders cannot repeat it.
  const voiceOutputEnabled = useAppStore((s) => s.settings.voiceOutputEnabled);
  const voiceAutoplay = useAppStore((s) => s.settings.voiceAutoplay);
  // Probe the backend as soon as voice output is switched on. Without this the
  // first reply could never autoplay: `available` is only set by ensureHealth,
  // which until now ran solely from the per-message read-aloud button -- and
  // that button does not exist until a reply is already on screen.
  useEffect(() => {
    if (!voiceOutputEnabled) return;
    useTtsStore.getState().ensureHealth();
  }, [voiceOutputEnabled]);

  // Speak on the falling edge of a stream -- the moment a reply finishes -- and
  // never merely because a finished reply happens to be on screen. Opening the
  // app or switching conversations would otherwise read stale history aloud,
  // and browsers block that anyway: playback with no preceding user gesture is
  // rejected outright, so the failure would be silent in both senses.
  const streamingConversationRef = useRef<string | null>(null);
  useEffect(() => {
    const last = messages[messages.length - 1];
    const tts = useTtsStore.getState();
    const justFinished = shouldAutoplayFinishedReply(
      streamingConversationRef.current,
      activeId,
      streamState.isStreaming,
      last,
      tts.autoSpokenId,
    );
    streamingConversationRef.current = isCurrentChatStreaming ? activeId : null;

    if (!justFinished) return;
    if (!voiceOutputEnabled || !voiceAutoplay) return;

    if (!last || last.role !== 'assistant' || activeId === null) return;

    // Model loading may still be in flight when a fast reply completes. Wait
    // for the probe, then confirm that this is still the active finished reply.
    const completedConversationId = activeId;
    const completedMessageId = last.id;
    void tts.ensureHealth().then(() => {
      const app = useAppStore.getState();
      const currentTts = useTtsStore.getState();
      const currentLast = app.messages[app.messages.length - 1];
      if (app.activeId !== completedConversationId || app.streamState.isStreaming) return;
      if (!app.settings.voiceOutputEnabled || !app.settings.voiceAutoplay) return;
      if (currentLast?.id !== completedMessageId || currentTts.available !== true) return;
      if (currentTts.autoSpokenId === completedMessageId) return;

      const text = stripThinkTags(currentLast.content);
      if (!text) return;
      currentTts.markAutoSpoken(completedMessageId);
      void currentTts.speak(completedMessageId, text);
    });
  }, [activeId, messages, streamState.isStreaming, isCurrentChatStreaming, voiceOutputEnabled, voiceAutoplay]);
  const currentStreamContent = isCurrentChatStreaming ? streamState.content : '';

  // Check if any data sources are connected
  const [hasConnectedSources, setHasConnectedSources] = useState<boolean | null>(null);
  const [bannerDismissed, setBannerDismissed] = useState(false);

  useEffect(() => {
    listConnectors()
      .then((list) => setHasConnectedSources(list.some((c) => c.connected)))
      .catch(() => setHasConnectedSources(null));
  }, []);

  useEffect(() => {
    // Sending a message always pins the view to the bottom, even if the
    // user had scrolled up to read earlier messages.
    if (isCurrentChatStreaming && !wasStreaming.current) {
      shouldAutoScroll.current = true;
    }
    wasStreaming.current = isCurrentChatStreaming;
    if (shouldAutoScroll.current && listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [messages, currentStreamContent, isCurrentChatStreaming]);

  const handleScroll = () => {
    if (!listRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = listRef.current;
    const distance = scrollHeight - scrollTop - clientHeight;
    const scrolledUp = scrollTop < lastScrollTop.current;
    lastScrollTop.current = scrollTop;
    if (scrolledUp && distance >= 1) {
      // Any upward scroll away from the bottom stops autoscroll immediately,
      // so streaming content never fights the user (no jitter). Sub-1px
      // upward movement (elastic bounce settling at the bottom) is ignored.
      shouldAutoScroll.current = false;
    } else if (!scrolledUp) {
      // Re-engage when scrolled back to the bottom. < 2 rather than < 1:
      // at fractional zoom levels the at-bottom residual can reach 1px,
      // which would otherwise leave autoscroll permanently disengaged.
      shouldAutoScroll.current = distance < 2;
    }
  };

  useEffect(() => {
    if (!shareMenuOpen) return;
    const onDocClick = (e: MouseEvent) => {
      if (shareMenuRef.current && !shareMenuRef.current.contains(e.target as Node)) {
        setShareMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onDocClick);
    return () => document.removeEventListener('mousedown', onDocClick);
  }, [shareMenuOpen]);

  const activeConv = conversations.find((c) => c.id === activeId);
  const exportTitle = activeConv?.title || (sessionMode === 'personal' ? 'Liquidity Companion Chat' : 'Liquidity AI Chat');

  const handleShareExport = async (kind: 'txt' | 'pdf' | 'docx' | 'png') => {
    setShareMenuOpen(false);
    if (messages.length === 0) {
      toast.info('Start a conversation before exporting');
      return;
    }
    try {
      if (kind === 'png') {
        await downloadChatScreenshotPng({
          title: exportTitle,
          mode: sessionMode,
          messages,
          containerEl: chatViewportRef.current,
        });
        toast.success('Saved PNG snapshot');
      } else {
        await downloadChatExport(kind, {
          title: exportTitle,
          mode: sessionMode,
          messages,
        });
        toast.success(`Exported chat as .${kind}`);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : `Failed to export .${kind}`);
    }
  };

  const isEmpty = messages.length === 0 && !isCurrentChatStreaming;

  const PanelIcon = systemPanelOpen ? PanelRightClose : PanelRightOpen;

  return (
    <div ref={chatViewportRef} className="flex flex-col h-full overflow-hidden">
      {/* Top Toggle Bar */}
      <div
        className={`flex flex-wrap items-center justify-between gap-2 py-1.5 shrink-0 border-b border-[var(--color-border-subtle)] ${
          systemPanelOpen ? 'px-3' : 'pl-3 pr-12'
        }`}
      >
        <div className="flex flex-wrap items-center gap-2">
          {/* Mode Toggle: 3D Live HUD vs Classic Chat */}
          <div className="flex items-center p-0.5 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-secondary)]">
            <button
              onClick={() => setViewMode('hud')}
              className={`flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-all cursor-pointer ${
                viewMode === 'hud'
                  ? 'bg-[var(--color-surface)] text-[var(--color-accent)] shadow-sm'
                  : 'text-[var(--color-text-tertiary)] hover:text-[var(--color-text-secondary)]'
              }`}
              title="Switch to 3D Live HUD"
            >
              <Orbit size={13} />
              <span>3D Live HUD</span>
            </button>
            <button
              onClick={() => setViewMode('classic')}
              className={`flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-all cursor-pointer ${
                viewMode === 'classic'
                  ? 'bg-[var(--color-surface)] text-[var(--color-accent)] shadow-sm'
                  : 'text-[var(--color-text-tertiary)] hover:text-[var(--color-text-secondary)]'
              }`}
              title="Switch to Classic Chat"
            >
              <MessageSquare size={13} />
              <span>Classic Chat</span>
            </button>
          </div>

          {/* Session Mode Switcher: Work / Agent vs Personal Companion */}
          <div
            data-testid="session-mode-switcher"
            className="flex items-center p-0.5 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-secondary)]"
          >
            <button
              type="button"
              data-testid="mode-work-btn"
              aria-pressed={sessionMode === 'work'}
              onClick={() => setSessionMode('work')}
              className={`flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-all cursor-pointer ${
                sessionMode === 'work'
                  ? 'bg-[var(--color-surface)] text-[var(--color-accent)] shadow-sm'
                  : 'text-[var(--color-text-tertiary)] hover:text-[var(--color-text-secondary)]'
              }`}
              title="Work & Agent Mode (Tools, Office, Browser, Golden HUD)"
            >
              <Briefcase size={13} />
              <span>Work / Agent</span>
            </button>
            <button
              type="button"
              data-testid="mode-personal-btn"
              aria-pressed={sessionMode === 'personal'}
              onClick={() => setSessionMode('personal')}
              className={`flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-all cursor-pointer ${
                sessionMode === 'personal'
                  ? 'shadow-sm'
                  : 'text-[var(--color-text-tertiary)] hover:text-[var(--color-text-secondary)]'
              }`}
              style={
                sessionMode === 'personal'
                  ? { background: '#0f1d3a', color: '#38bdf8', border: '1px solid rgba(56,189,248,0.35)' }
                  : undefined
              }
              title="Personal Companion Mode (Blue/Black Theme, Casual Tamil, Soft Female Voice)"
            >
              <Heart size={13} />
              <span>Personal Companion</span>
            </button>
          </div>
        </div>

        {/* Right header actions: Memory viewer + Share export + System panel */}
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            data-testid="open-memory-btn"
            onClick={() => setMemoryModalOpen(true)}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-colors cursor-pointer"
            style={{
              background: 'var(--color-bg-secondary)',
              border: '1px solid var(--color-border)',
              color: 'var(--color-text-secondary)',
            }}
            title="View and manage saved cross-chat memories"
          >
            <Brain size={13} />
            <span>Memory</span>
          </button>

          <div ref={shareMenuRef} className="relative">
            <button
              type="button"
              data-testid="share-chat-btn"
              onClick={() => setShareMenuOpen((o) => !o)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-colors cursor-pointer"
              style={{
                background: shareMenuOpen ? 'var(--color-accent-subtle)' : 'var(--color-bg-secondary)',
                border: shareMenuOpen ? '1px solid var(--color-accent)' : '1px solid var(--color-border)',
                color: shareMenuOpen ? 'var(--color-accent)' : 'var(--color-text-secondary)',
              }}
              title="Share / Export conversation (.txt, .pdf, .docx, .png)"
            >
              <Share2 size={13} />
              <span>Share</span>
            </button>
            {shareMenuOpen && (
              <div
                data-testid="share-export-menu"
                className="absolute right-0 top-full mt-1.5 w-48 rounded-xl p-1.5 shadow-2xl z-50"
                style={{
                  background: 'var(--color-bg)',
                  border: '1px solid var(--color-border)',
                  color: 'var(--color-text)',
                }}
              >
                <button
                  type="button"
                  data-testid="export-txt-btn"
                  onClick={() => void handleShareExport('txt')}
                  className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-xs hover:bg-[var(--color-bg-secondary)] cursor-pointer text-left"
                >
                  <FileText size={13} />
                  <span>Export .txt</span>
                </button>
                <button
                  type="button"
                  data-testid="export-pdf-btn"
                  onClick={() => void handleShareExport('pdf')}
                  className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-xs hover:bg-[var(--color-bg-secondary)] cursor-pointer text-left"
                >
                  <FileText size={13} />
                  <span>Export .pdf</span>
                </button>
                <button
                  type="button"
                  data-testid="export-docx-btn"
                  onClick={() => void handleShareExport('docx')}
                  className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-xs hover:bg-[var(--color-bg-secondary)] cursor-pointer text-left"
                >
                  <FileSpreadsheet size={13} />
                  <span>Export .docx (Word)</span>
                </button>
                <button
                  type="button"
                  data-testid="export-png-btn"
                  onClick={() => void handleShareExport('png')}
                  className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-xs hover:bg-[var(--color-bg-secondary)] cursor-pointer text-left"
                >
                  <ImageIcon size={13} />
                  <span>Save PNG Screenshot</span>
                </button>
              </div>
            )}
          </div>

          <button
            onClick={toggleSystemPanel}
            className="p-1.5 rounded-md transition-colors cursor-pointer"
            style={{ color: 'var(--color-text-tertiary)' }}
            title={`${systemPanelOpen ? 'Hide' : 'Show'} system panel (${navigator.platform.includes('Mac') ? '⌘' : 'Ctrl'}+I)`}
          >
            <PanelIcon size={16} />
          </button>
        </div>
      </div>

      {viewMode === 'hud' ? (
        <div className="flex-1 min-h-0 overflow-hidden">
          <LiveHud />
        </div>
      ) : (
        <>
          {/* Data sources banner */}
          {hasConnectedSources === false && !bannerDismissed && (
            <div
              className="mx-4 mb-2 flex items-center gap-3 px-4 py-3 rounded-lg text-sm shrink-0"
              style={{
                background: 'var(--color-accent-subtle)',
                border: '1px solid var(--color-border)',
              }}
            >
              <Database size={16} style={{ color: 'var(--color-accent)', flexShrink: 0 }} />
              <span style={{ color: 'var(--color-text-secondary)', flex: 1 }}>
                Connect your data sources (Gmail, iMessage, Slack, etc.) to get personalized answers.
              </span>
              <button
                onClick={() => navigate('/data-sources')}
                className="px-3 py-1 rounded text-xs font-medium cursor-pointer"
                style={{ background: 'var(--color-accent)', color: 'var(--color-on-accent)', border: 'none' }}
              >
                Connect
              </button>
              <button
                onClick={() => setBannerDismissed(true)}
                className="p-1 rounded cursor-pointer"
                style={{ color: 'var(--color-text-tertiary)', background: 'transparent', border: 'none' }}
              >
                <X size={14} />
              </button>
            </div>
          )}
          <div
            ref={listRef}
            onScroll={handleScroll}
            className="flex-1 overflow-y-auto"
          >
            {isEmpty ? (
              <div className="flex flex-col items-center justify-center h-full px-4">
                <div
                  className="w-12 h-12 rounded-2xl flex items-center justify-center mb-4"
                  style={{ background: 'var(--color-accent-subtle)', color: 'var(--color-accent)' }}
                >
                  <Sparkles size={24} />
                </div>
                <h2 className="text-xl font-semibold mb-2" style={{ color: 'var(--color-text)' }}>
                  {getGreeting()}
                </h2>
                <p className="text-sm text-center max-w-sm mb-6" style={{ color: 'var(--color-text-secondary)' }}>
                  Ask anything. Your AI runs locally — private, fast, and always available.
                </p>

                {/* Quick action hints */}
                <div className="flex gap-3">
                  <button
                    onClick={() => navigate('/data-sources')}
                    className="flex items-center gap-2 px-4 py-2.5 rounded-lg text-xs cursor-pointer transition-colors"
                    style={{
                      background: 'var(--color-bg-secondary)',
                      border: '1px solid var(--color-border)',
                      color: 'var(--color-text-secondary)',
                    }}
                    onMouseEnter={(e) => (e.currentTarget.style.borderColor = 'var(--color-accent)')}
                    onMouseLeave={(e) => (e.currentTarget.style.borderColor = 'var(--color-border)')}
                  >
                    <Database size={14} style={{ color: 'var(--color-accent)' }} />
                    Connect Data Sources
                  </button>
                  <button
                    onClick={() => { navigate('/data-sources'); setTimeout(() => window.dispatchEvent(new CustomEvent('switch-tab', { detail: 'messaging' })), 100); }}
                    className="flex items-center gap-2 px-4 py-2.5 rounded-lg text-xs cursor-pointer transition-colors"
                    style={{
                      background: 'var(--color-bg-secondary)',
                      border: '1px solid var(--color-border)',
                      color: 'var(--color-text-secondary)',
                    }}
                    onMouseEnter={(e) => (e.currentTarget.style.borderColor = 'var(--color-accent)')}
                    onMouseLeave={(e) => (e.currentTarget.style.borderColor = 'var(--color-border)')}
                  >
                    <MessageSquare size={14} style={{ color: 'var(--color-accent)' }} />
                    Set Up Messaging Channels
                  </button>
                </div>
              </div>
            ) : (
              <div className="max-w-[var(--chat-max-width)] mx-auto px-4 py-6">
                {messages.map((msg, i) => {
                  const isLastAssistant =
                    i === messages.length - 1 && msg.role === 'assistant';
                  return (
                    <MessageBubble
                      key={msg.id}
                      message={msg}
                      isLive={isLastAssistant && isCurrentChatStreaming}
                    />
                  );
                })}
                {(() => {
                  if (!isCurrentChatStreaming || streamState.content !== '') return null;
                  // For research messages the ResearchTimeline handles its own
                  // pre-content loading state — suppress the generic dots.
                  const last = messages[messages.length - 1];
                  if (last?.role === 'assistant' && last.isResearch) return null;
                  return (
                    <div className="flex justify-start mb-4">
                      <StreamingDots phase={streamState.phase} />
                    </div>
                  );
                })()}
              </div>
            )}
          </div>
          <InputArea />
        </>
      )}
    </div>
  );
}
