import { useState, useRef, useEffect } from 'react';
import {
  X,
  FileText,
  FileSpreadsheet,
  FileCode2,
  Loader2,
  AlertCircle,
  ChevronUp,
  Zap,
  Sparkles,
  Wrench,
  Eye,
  Check,
  Globe,
  Bot,
  Brain,
  Languages,
  Volume2,
  Code2,
} from 'lucide-react';
import type { AttachedFile, ModelInfo, RouteMode } from '../types';
import { formatFileSize } from '../lib/attachments';

interface AttachmentChipListProps {
  attachments: AttachedFile[];
  onRemove: (id: string) => void;
  variant?: 'hud' | 'classic';
}

export function AttachmentChipList({
  attachments,
  onRemove,
  variant = 'classic',
}: AttachmentChipListProps) {
  if (attachments.length === 0) return null;

  const isHud = variant === 'hud';

  return (
    <div
      data-testid="attachment-preview-strip"
      className="flex flex-wrap items-center gap-2 mb-2 px-1"
    >
      {attachments.map((att) => {
        const isImage = att.kind === 'image';
        const isError = att.status === 'error';
        const isProcessing = att.status === 'processing';

        return (
          <div
            key={att.id}
            data-testid="attachment-chip"
            className="group relative flex items-center gap-2 rounded-xl px-2.5 py-1.5 text-xs transition-all max-w-[230px]"
            style={{
              background: isError
                ? 'rgba(239, 68, 68, 0.12)'
                : isHud
                  ? 'rgba(255, 255, 255, 0.06)'
                  : 'var(--color-bg-secondary)',
              border: isError
                ? '1px solid rgba(239, 68, 68, 0.4)'
                : isHud
                  ? '1px solid rgba(255, 184, 77, 0.28)'
                  : '1px solid var(--color-border)',
              color: isHud ? '#F4F4F5' : 'var(--color-text)',
            }}
            title={att.error || `${att.name} (${formatFileSize(att.size)})`}
          >
            {isImage && att.previewUrl ? (
              <img
                src={att.previewUrl}
                alt={att.name}
                className="w-8 h-8 rounded-lg object-cover shrink-0 border border-white/10"
              />
            ) : (
              <span
                className="w-7 h-7 rounded-lg flex items-center justify-center shrink-0"
                style={{
                  background: isHud ? 'rgba(255, 184, 77, 0.14)' : 'var(--color-accent-subtle)',
                  color: isHud ? '#FFD166' : 'var(--color-accent)',
                }}
              >
                {att.kind === 'xlsx' || att.kind === 'csv' ? (
                  <FileSpreadsheet size={14} />
                ) : att.kind === 'code' || att.kind === 'json' ? (
                  <FileCode2 size={14} />
                ) : (
                  <FileText size={14} />
                )}
              </span>
            )}

            <div className="min-w-0 flex-1">
              <div className="truncate font-medium leading-tight">{att.name}</div>
              <div
                className="flex items-center gap-1 text-[10px] leading-tight mt-0.5"
                style={{ color: isError ? '#FCA5A5' : isHud ? '#A1A1AA' : 'var(--color-text-tertiary)' }}
              >
                {isProcessing ? (
                  <>
                    <Loader2 size={10} className="animate-spin" />
                    <span>Reading...</span>
                  </>
                ) : isError ? (
                  <>
                    <AlertCircle size={10} />
                    <span className="truncate">{att.error || 'Error'}</span>
                  </>
                ) : (
                  <>
                    <span className="uppercase">{att.kind}</span>
                    <span>&middot;</span>
                    <span>{formatFileSize(att.size)}</span>
                    {att.truncated && <span>&middot; capped</span>}
                  </>
                )}
              </div>
            </div>

            <button
              type="button"
              onClick={() => onRemove(att.id)}
              aria-label={`Remove ${att.name}`}
              data-testid="remove-attachment-btn"
              className="p-1 rounded-full transition-colors cursor-pointer shrink-0 opacity-80 hover:opacity-100"
              style={{
                background: isHud ? 'rgba(255, 255, 255, 0.1)' : 'var(--color-bg-tertiary)',
                color: isHud ? '#E4E4E7' : 'var(--color-text-secondary)',
              }}
              title="Remove attachment"
            >
              <X size={11} />
            </button>
          </div>
        );
      })}
    </div>
  );
}

const ROUTE_MODES: Array<{
  id: RouteMode;
  label: string;
  description: string;
  icon: typeof Sparkles;
}> = [
  { id: 'auto', label: 'Auto', description: 'Fast lane for chat, tools when needed', icon: Sparkles },
  { id: 'fast', label: 'Fast', description: 'Direct low-latency reply (no tools)', icon: Zap },
  { id: 'deep', label: 'Deep', description: 'Full local OS & browser agent tools', icon: Wrench },
  { id: 'architect', label: 'Architect', description: 'Elephant-Goldfish coding spec + test loop', icon: Code2 },
];

const SUGGESTED_LOCAL_MODELS = [
  { id: 'qwen3:8b', label: 'qwen3:8b', tag: 'Default' },
  { id: 'qwen3.5:2b', label: 'qwen3.5:2b', tag: 'Ultra-fast' },
  { id: 'gemma3:4b', label: 'gemma3:4b', tag: 'Vision' },
];

interface ModelModeSwitcherProps {
  selectedModel: string;
  models: ModelInfo[];
  routeMode: RouteMode;
  onSelectModel: (model: string) => void;
  onSelectRouteMode: (mode: RouteMode) => void;
  disabled?: boolean;
  variant?: 'hud' | 'classic';
}

export function ModelModeSwitcher({
  selectedModel,
  models,
  routeMode,
  onSelectModel,
  onSelectRouteMode,
  disabled = false,
  variant = 'classic',
}: ModelModeSwitcherProps) {
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const isHud = variant === 'hud';

  useEffect(() => {
    if (!open) return;
    const handleOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    window.addEventListener('mousedown', handleOutside);
    return () => window.removeEventListener('mousedown', handleOutside);
  }, [open]);

  const installedIds = new Set(models.map((m) => m.id));
  const modelOptions: Array<{ id: string; label: string; tag?: string; isVision?: boolean }> = [];
  const added = new Set<string>();

  for (const preset of SUGGESTED_LOCAL_MODELS) {
    if (installedIds.size === 0 || installedIds.has(preset.id)) {
      modelOptions.push({
        ...preset,
        isVision: preset.id.includes('gemma3') || preset.id.includes('vl'),
      });
      added.add(preset.id);
    }
  }
  for (const m of models) {
    if (!added.has(m.id)) {
      const isVision = /gemma3|vl|vision|llava|moondream/i.test(m.id);
      modelOptions.push({
        id: m.id,
        label: m.id,
        tag: isVision ? 'Vision' : undefined,
        isVision,
      });
      added.add(m.id);
    }
  }

  const activeModelShort = selectedModel || 'qwen3:8b';
  const activeModeMeta = ROUTE_MODES.find((m) => m.id === routeMode) || ROUTE_MODES[0];

  return (
    <div ref={containerRef} className="relative shrink-0">
      <button
        type="button"
        onClick={() => !disabled && setOpen((v) => !v)}
        disabled={disabled}
        data-testid="model-mode-switcher"
        aria-expanded={open}
        aria-label={`Model ${activeModelShort}, Mode ${activeModeMeta.label}`}
        className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-full text-[11px] font-mono transition-colors cursor-pointer disabled:opacity-45 disabled:cursor-default"
        style={{
          background: isHud ? 'rgba(255, 255, 255, 0.06)' : 'var(--color-bg-secondary)',
          border: isHud
            ? '1px solid rgba(255, 184, 77, 0.22)'
            : '1px solid var(--color-border)',
          color: isHud ? '#E4E4E7' : 'var(--color-text-secondary)',
        }}
        title="Switch local model or routing mode"
      >
        <span className="max-w-[92px] truncate font-medium" style={{ color: isHud ? '#FFD166' : 'var(--color-text)' }}>
          {activeModelShort}
        </span>
        <span style={{ opacity: 0.45 }}>&middot;</span>
        <span className="capitalize">{activeModeMeta.label}</span>
        <ChevronUp
          size={12}
          className={`transition-transform duration-150 ${open ? '' : 'rotate-180'}`}
          style={{ opacity: 0.7 }}
        />
      </button>

      {open && (
        <div
          data-testid="model-mode-popover"
          className="absolute bottom-full right-0 mb-2 w-64 rounded-2xl p-2 z-50 shadow-2xl"
          style={{
            background: isHud ? '#141417' : 'var(--color-bg)',
            border: isHud ? '1px solid rgba(255, 184, 77, 0.25)' : '1px solid var(--color-border)',
            color: isHud ? '#FFFFFF' : 'var(--color-text)',
          }}
        >
          <div className="px-2 py-1 text-[10px] font-mono uppercase tracking-wider opacity-60">
            Local Model
          </div>
          <div className="space-y-0.5 mb-2 max-h-40 overflow-y-auto">
            {modelOptions.map((opt) => {
              const active = opt.id === activeModelShort;
              return (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => {
                    onSelectModel(opt.id);
                    setOpen(false);
                  }}
                  className="w-full flex items-center justify-between px-2.5 py-1.5 rounded-xl text-xs transition-colors cursor-pointer text-left"
                  style={{
                    background: active
                      ? isHud
                        ? 'rgba(255, 184, 77, 0.16)'
                        : 'var(--color-accent-subtle)'
                      : 'transparent',
                    color: active
                      ? isHud
                        ? '#FFD166'
                        : 'var(--color-accent)'
                      : 'inherit',
                  }}
                >
                  <span className="flex items-center gap-1.5 min-w-0">
                    {opt.isVision && <Eye size={12} className="shrink-0 opacity-80" />}
                    <span className="truncate font-mono">{opt.label}</span>
                  </span>
                  <span className="flex items-center gap-1 shrink-0 ml-2">
                    {opt.tag && (
                      <span className="text-[10px] opacity-65 font-sans">{opt.tag}</span>
                    )}
                    {active && <Check size={12} />}
                  </span>
                </button>
              );
            })}
          </div>

          <div
            className="px-2 pt-2 pb-1 text-[10px] font-mono uppercase tracking-wider opacity-60 border-t"
            style={{ borderColor: isHud ? 'rgba(255,255,255,0.08)' : 'var(--color-border)' }}
          >
            Routing Mode
          </div>
          <div className="grid grid-cols-2 gap-1 pt-0.5">
            {ROUTE_MODES.map((mode) => {
              const Icon = mode.icon;
              const active = routeMode === mode.id;
              return (
                <button
                  key={mode.id}
                  type="button"
                  onClick={() => {
                    onSelectRouteMode(mode.id);
                    setOpen(false);
                  }}
                  title={mode.description}
                  className="flex flex-col items-center justify-center gap-0.5 px-2 py-1.5 rounded-xl text-[11px] font-medium transition-colors cursor-pointer"
                  style={{
                    background: active
                      ? isHud
                        ? 'rgba(255, 184, 77, 0.18)'
                        : 'var(--color-accent-subtle)'
                      : isHud
                        ? 'rgba(255, 255, 255, 0.04)'
                        : 'var(--color-bg-secondary)',
                    border: active
                      ? isHud
                        ? '1px solid rgba(255, 184, 77, 0.45)'
                        : '1px solid var(--color-accent)'
                      : '1px solid transparent',
                    color: active
                      ? isHud
                        ? '#FFD166'
                        : 'var(--color-accent)'
                      : 'inherit',
                  }}
                >
                  <Icon size={12} />
                  <span>{mode.label}</span>
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

interface ControlTogglesProps {
  webSearch: boolean;
  agenticMode: boolean;
  deepSearch: boolean;
  onToggleWebSearch: () => void;
  onToggleAgenticMode: () => void;
  onToggleDeepSearch: () => void;
  disabled?: boolean;
  variant?: 'hud' | 'classic';
}

export function ControlToggles({
  webSearch,
  agenticMode,
  deepSearch,
  onToggleWebSearch,
  onToggleAgenticMode,
  onToggleDeepSearch,
  disabled = false,
  variant = 'classic',
}: ControlTogglesProps) {
  const isHud = variant === 'hud';
  const items = [
    {
      id: 'web-search',
      testId: 'toggle-web-search',
      label: 'Web Search',
      active: webSearch,
      onClick: onToggleWebSearch,
      icon: Globe,
      title: webSearch
        ? 'Web Search: ON (nex_browse_task, browser_action, web_search enabled)'
        : 'Web Search: OFF (local tools & offline knowledge only)',
    },
    {
      id: 'agentic-mode',
      testId: 'toggle-agentic-mode',
      label: 'Agentic',
      active: agenticMode,
      onClick: onToggleAgenticMode,
      icon: Bot,
      title: agenticMode
        ? 'Agentic Mode: ON (Windows, Office, and agent tools enabled)'
        : 'Agentic Mode: OFF (FAST_DIRECT chat with zero tools)',
    },
    {
      id: 'deep-search',
      testId: 'toggle-deep-search',
      label: 'Deep Search',
      active: deepSearch,
      onClick: onToggleDeepSearch,
      icon: Brain,
      title: deepSearch
        ? 'Deep Search: ON (multi-step planning + think: true reasoning)'
        : 'Deep Search: OFF (low-latency direct execution)',
    },
  ];

  return (
    <div data-testid="control-toggles" className="flex flex-wrap items-center gap-1.5">
      {items.map((item) => {
        const Icon = item.icon;
        return (
          <button
            key={item.id}
            type="button"
            data-testid={item.testId}
            aria-pressed={item.active}
            disabled={disabled}
            onClick={item.onClick}
            title={item.title}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium transition-colors cursor-pointer disabled:cursor-default disabled:opacity-50"
            style={{
              background: item.active
                ? isHud
                  ? 'rgba(255, 184, 77, 0.16)'
                  : 'var(--color-accent-subtle)'
                : isHud
                  ? 'rgba(255, 255, 255, 0.04)'
                  : 'transparent',
              border: item.active
                ? isHud
                  ? '1px solid rgba(255, 184, 77, 0.45)'
                  : '1px solid var(--color-accent)'
                : isHud
                  ? '1px solid rgba(255, 255, 255, 0.1)'
                  : '1px solid var(--color-border)',
              color: item.active
                ? isHud
                  ? '#FFD166'
                  : 'var(--color-accent)'
                : isHud
                  ? '#A1A1AA'
                  : 'var(--color-text-tertiary)',
            }}
          >
            <Icon size={12} />
            <span>{item.label}</span>
          </button>
        );
      })}
    </div>
  );
}

interface LanguageSelectorsProps {
  textLanguage: 'auto' | 'en' | 'ta';
  speechLanguage: 'auto' | 'ta' | 'en';
  onChangeTextLanguage: (lang: 'auto' | 'en' | 'ta') => void;
  onChangeSpeechLanguage: (lang: 'auto' | 'ta' | 'en') => void;
  disabled?: boolean;
  variant?: 'hud' | 'classic';
}

const TEXT_LANG_OPTIONS: Array<{ id: 'auto' | 'en' | 'ta'; label: string }> = [
  { id: 'auto', label: 'Auto' },
  { id: 'en', label: 'English' },
  { id: 'ta', label: 'தமிழ்' },
];

const SPEECH_LANG_OPTIONS: Array<{ id: 'auto' | 'ta' | 'en'; label: string }> = [
  { id: 'auto', label: 'Auto' },
  { id: 'ta', label: 'தமிழ்' },
  { id: 'en', label: 'English' },
];

export function LanguageSelectors({
  textLanguage,
  speechLanguage,
  onChangeTextLanguage,
  onChangeSpeechLanguage,
  disabled = false,
  variant = 'classic',
}: LanguageSelectorsProps) {
  const isHud = variant === 'hud';
  const pillContainerStyle = {
    background: isHud ? 'rgba(255, 255, 255, 0.04)' : 'var(--color-bg-secondary)',
    border: isHud ? '1px solid rgba(255, 255, 255, 0.1)' : '1px solid var(--color-border)',
  };

  const renderBtnStyle = (active: boolean) => ({
    background: active
      ? isHud
        ? 'rgba(56, 189, 248, 0.2)'
        : 'var(--color-accent-subtle)'
      : 'transparent',
    color: active
      ? isHud
        ? '#7DD3FC'
        : 'var(--color-accent)'
      : isHud
        ? '#A1A1AA'
        : 'var(--color-text-tertiary)',
  });

  return (
    <div
      data-testid="language-selectors"
      className="flex flex-wrap items-center gap-2 text-[11px]"
    >
      <div
        data-testid="text-language-selector"
        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full"
        style={pillContainerStyle}
        title="Written response language"
      >
        <Languages size={11} className="ml-1 opacity-75 shrink-0" />
        <span className="font-mono text-[10px] opacity-75 mr-0.5">Text:</span>
        {TEXT_LANG_OPTIONS.map((opt) => (
          <button
            key={opt.id}
            type="button"
            disabled={disabled}
            aria-pressed={textLanguage === opt.id}
            data-testid={`text-lang-${opt.id}`}
            onClick={() => onChangeTextLanguage(opt.id)}
            className="px-2 py-0.5 rounded-full font-medium transition-colors cursor-pointer disabled:opacity-50"
            style={renderBtnStyle(textLanguage === opt.id)}
          >
            {opt.label}
          </button>
        ))}
      </div>

      <div
        data-testid="speech-language-selector"
        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full"
        style={pillContainerStyle}
        title="Spoken voice TTS language"
      >
        <Volume2 size={11} className="ml-1 opacity-75 shrink-0" />
        <span className="font-mono text-[10px] opacity-75 mr-0.5">Voice:</span>
        {SPEECH_LANG_OPTIONS.map((opt) => (
          <button
            key={opt.id}
            type="button"
            disabled={disabled}
            aria-pressed={speechLanguage === opt.id}
            data-testid={`speech-lang-${opt.id}`}
            onClick={() => onChangeSpeechLanguage(opt.id)}
            className="px-2 py-0.5 rounded-full font-medium transition-colors cursor-pointer disabled:opacity-50"
            style={renderBtnStyle(speechLanguage === opt.id)}
          >
            {opt.label}
          </button>
        ))}
      </div>
    </div>
  );
}
