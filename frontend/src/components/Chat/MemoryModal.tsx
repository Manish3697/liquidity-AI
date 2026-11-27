import { useEffect, useState, useCallback } from 'react';
import { Brain, Trash2, X, RefreshCw, MessageSquareText } from 'lucide-react';
import { toast } from 'sonner';
import {
  fetchPersonalMemories,
  deletePersonalMemory,
  type PersonalMemoryFact,
  type PersonalMemoryTranscript,
} from '../../lib/api';
import { useAppStore } from '../../lib/store';

export function MemoryModal() {
  const open = useAppStore((s) => s.memoryModalOpen);
  const setOpen = useAppStore((s) => s.setMemoryModalOpen);
  const sessionMode = useAppStore((s) => s.sessionMode);
  const isPersonal = sessionMode === 'personal';

  const [facts, setFacts] = useState<PersonalMemoryFact[]>([]);
  const [transcripts, setTranscripts] = useState<PersonalMemoryTranscript[]>([]);
  const [loading, setLoading] = useState(false);
  const [filterText, setFilterText] = useState('');
  const [tab, setTab] = useState<'facts' | 'transcripts'>('facts');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await fetchPersonalMemories(100);
      setFacts(data.facts || []);
      setTranscripts(data.transcripts || []);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Failed to load memories');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open) {
      void load();
    }
  }, [open, load]);

  if (!open) return null;

  const q = filterText.trim().toLowerCase();
  const filteredFacts = q
    ? facts.filter(
        (f) =>
          f.fact.toLowerCase().includes(q) ||
          (f.category || '').toLowerCase().includes(q),
      )
    : facts;
  const filteredTranscripts = q
    ? transcripts.filter(
        (t) =>
          (t.user || '').toLowerCase().includes(q) ||
          (t.summary || '').toLowerCase().includes(q),
      )
    : transcripts;

  const handleDelete = async (itemId: string) => {
    try {
      await deletePersonalMemory(itemId);
      if (itemId === 'all') {
        setFacts([]);
        setTranscripts([]);
        toast.success('Cleared all saved cross-chat memories');
      } else {
        setFacts((prev) => prev.filter((f) => f.id !== itemId));
        setTranscripts((prev) => prev.filter((t) => t.id !== itemId));
        toast.success('Memory removed');
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Delete failed');
    }
  };

  return (
    <div
      data-testid="memory-viewer-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 backdrop-blur-sm p-4"
      onClick={() => setOpen(false)}
    >
      <div
        className="w-full max-w-2xl max-h-[80vh] flex flex-col rounded-2xl shadow-2xl overflow-hidden"
        style={{
          background: isPersonal ? '#0A101F' : 'var(--color-bg)',
          border: isPersonal
            ? '1px solid rgba(56, 189, 248, 0.32)'
            : '1px solid var(--color-border)',
          color: isPersonal ? '#F8FAFC' : 'var(--color-text)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div
          className="flex items-center justify-between px-4 py-3 border-b"
          style={{ borderColor: isPersonal ? 'rgba(56,189,248,0.18)' : 'var(--color-border)' }}
        >
          <div className="flex items-center gap-2">
            <Brain size={16} style={{ color: isPersonal ? '#38BDF8' : 'var(--color-accent)' }} />
            <h2 className="text-sm font-semibold">Saved Cross-Chat Memory</h2>
            <span
              className="text-[11px] px-2 py-0.5 rounded-full font-mono"
              style={{
                background: isPersonal ? 'rgba(56,189,248,0.14)' : 'var(--color-accent-subtle)',
                color: isPersonal ? '#7DD3FC' : 'var(--color-accent)',
              }}
            >
              {facts.length} facts &middot; {transcripts.length} chats
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => void load()}
              disabled={loading}
              className="p-1.5 rounded-lg hover:opacity-80 cursor-pointer"
              title="Refresh memories"
            >
              <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
            </button>
            {(facts.length > 0 || transcripts.length > 0) && (
              <button
                type="button"
                onClick={() => void handleDelete('all')}
                className="px-2 py-1 rounded-lg text-[11px] font-medium cursor-pointer"
                style={{
                  background: 'rgba(239,68,68,0.14)',
                  color: '#FCA5A5',
                  border: '1px solid rgba(239,68,68,0.3)',
                }}
              >
                Clear All
              </button>
            )}
            <button
              type="button"
              onClick={() => setOpen(false)}
              aria-label="Close memory viewer"
              className="p-1.5 rounded-lg hover:opacity-80 cursor-pointer"
            >
              <X size={16} />
            </button>
          </div>
        </div>

        {/* Search & Tabs */}
        <div className="px-4 py-2.5 flex flex-wrap items-center gap-2 border-b" style={{ borderColor: 'var(--color-border-subtle)' }}>
          <input
            type="text"
            value={filterText}
            onChange={(e) => setFilterText(e.target.value)}
            placeholder="Filter saved facts, pain notes, projects..."
            className="flex-1 min-w-[180px] px-3 py-1.5 rounded-lg text-xs outline-none"
            style={{
              background: isPersonal ? '#050814' : 'var(--color-bg-secondary)',
              border: '1px solid var(--color-border)',
              color: 'inherit',
            }}
          />
          <div className="flex items-center gap-1 p-0.5 rounded-lg border" style={{ borderColor: 'var(--color-border)' }}>
            <button
              type="button"
              onClick={() => setTab('facts')}
              className="px-2.5 py-1 rounded-md text-xs font-medium cursor-pointer"
              style={{
                background: tab === 'facts' ? 'var(--color-accent-subtle)' : 'transparent',
                color: tab === 'facts' ? 'var(--color-accent)' : 'inherit',
              }}
            >
              Facts ({filteredFacts.length})
            </button>
            <button
              type="button"
              onClick={() => setTab('transcripts')}
              className="px-2.5 py-1 rounded-md text-xs font-medium cursor-pointer"
              style={{
                background: tab === 'transcripts' ? 'var(--color-accent-subtle)' : 'transparent',
                color: tab === 'transcripts' ? 'var(--color-accent)' : 'inherit',
              }}
            >
              Summaries ({filteredTranscripts.length})
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-4 space-y-2">
          {tab === 'facts' ? (
            filteredFacts.length === 0 ? (
              <p className="text-xs text-center py-8 opacity-65">
                No saved personal facts yet. Tell Liquidity AI about your goals, preferences, or notes in any chat.
              </p>
            ) : (
              filteredFacts.map((fact) => (
                <div
                  key={fact.id}
                  data-testid="memory-fact-item"
                  className="flex items-start justify-between gap-3 p-3 rounded-xl border"
                  style={{
                    background: isPersonal ? '#070C18' : 'var(--color-bg-secondary)',
                    borderColor: isPersonal ? 'rgba(56,189,248,0.16)' : 'var(--color-border)',
                  }}
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2 mb-1 text-[10px] font-mono uppercase opacity-70">
                      <span>{fact.category || 'note'}</span>
                      <span>&middot;</span>
                      <span>{(fact.updated_at || fact.created_at || '').slice(0, 10) || 'recent'}</span>
                      {fact.mode && (
                        <>
                          <span>&middot;</span>
                          <span>{fact.mode}</span>
                        </>
                      )}
                    </div>
                    <p className="text-xs leading-relaxed">{fact.fact}</p>
                  </div>
                  <button
                    type="button"
                    onClick={() => void handleDelete(fact.id)}
                    aria-label="Delete memory"
                    className="p-1.5 rounded-lg opacity-65 hover:opacity-100 hover:text-red-400 cursor-pointer shrink-0"
                    title="Delete memory"
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              ))
            )
          ) : filteredTranscripts.length === 0 ? (
            <p className="text-xs text-center py-8 opacity-65">
              No saved chat summaries yet.
            </p>
          ) : (
            filteredTranscripts.map((trn) => (
              <div
                key={trn.id}
                className="flex items-start justify-between gap-3 p-3 rounded-xl border"
                style={{
                  background: isPersonal ? '#070C18' : 'var(--color-bg-secondary)',
                  borderColor: isPersonal ? 'rgba(56,189,248,0.16)' : 'var(--color-border)',
                }}
              >
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5 mb-1 text-[10px] font-mono opacity-70">
                    <MessageSquareText size={11} />
                    <span>{(trn.timestamp || '').slice(0, 16).replace('T', ' ')}</span>
                    {trn.mode && <span>&middot; {trn.mode}</span>}
                  </div>
                  <p className="text-xs leading-relaxed">{trn.summary || trn.user}</p>
                </div>
                <button
                  type="button"
                  onClick={() => void handleDelete(trn.id)}
                  aria-label="Delete chat summary"
                  className="p-1.5 rounded-lg opacity-65 hover:opacity-100 hover:text-red-400 cursor-pointer shrink-0"
                  title="Delete summary"
                >
                  <Trash2 size={14} />
                </button>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
