import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanMessagesForExport } from './export-chat';

class MemoryStorage {
  private map = new Map<string, string>();
  getItem(k: string): string | null {
    return this.map.get(k) ?? null;
  }
  setItem(k: string, v: string): void {
    this.map.set(k, String(v));
  }
  clear(): void {
    this.map.clear();
  }
}

describe('language controls and conversation branching', () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubGlobal('localStorage', new MemoryStorage());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('persists independent text and speech language selectors and branches chats cleanly', async () => {
    const { useAppStore } = await import('./store');
    const store = useAppStore.getState();
    store.setTextLanguage('en');
    store.setSpeechLanguage('ta');

    expect(useAppStore.getState().textLanguage).toBe('en');
    expect(useAppStore.getState().speechLanguage).toBe('ta');
    expect(localStorage.getItem('liquidity-text-language')).toBe('en');
    expect(localStorage.getItem('liquidity-speech-language')).toBe('ta');

    const convId = store.createConversation('qwen3:8b');
    store.addMessage(convId, { id: 'm1', role: 'user', content: 'First question', timestamp: 1 });
    store.addMessage(convId, { id: 'm2', role: 'assistant', content: '<think>plan</think>First answer', timestamp: 2 });
    store.addMessage(convId, { id: 'm3', role: 'user', content: 'Second question', timestamp: 3 });

    const branchedId = useAppStore.getState().branchConversation(convId, 'm2');
    expect(branchedId).toBeTruthy();
    expect(branchedId).not.toBe(convId);

    const branchedMsgs = useAppStore.getState().messages;
    expect(branchedMsgs).toHaveLength(2);
    expect(branchedMsgs[0].content).toBe('First question');
    expect(cleanMessagesForExport(branchedMsgs)[1].content).toBe('First answer');
  });
});
