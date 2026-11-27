import { create } from 'zustand';
import { synthesizeSpeech, fetchTtsHealth } from './api';
import { toSpeakableText } from './message-text';

export type TtsState = 'idle' | 'loading' | 'speaking';

export type VoiceProfile = 'default' | 'personal_female';
export type SpeechLanguagePref = 'auto' | 'ta' | 'en';

export interface TtsStore {
  state: TtsState;
  /** id of the message currently loading or speaking, if any. */
  speakingId: string | null;
  error: string | null;
  /** Message whose read-aloud attempt failed, if any. */
  errorId: string | null;
  /** null until the health probe has answered. */
  available: boolean | null;
  /** Last message spoken by autoplay, so a re-render never repeats it. */
  autoSpokenId: string | null;
  voiceProfile: VoiceProfile;
  speechLanguage: SpeechLanguagePref;
  setVoiceProfile: (profile: VoiceProfile) => void;
  setSpeechLanguage: (lang: SpeechLanguagePref) => void;
  speak: (id: string, text: string) => Promise<void>;
  stop: () => void;
  ensureHealth: () => Promise<void>;
  markAutoSpoken: (id: string) => void;

  // Sentence-chunked streaming API
  startStream: (id?: string) => void;
  pushStreamDelta: (delta: string) => void;
  finishStream: () => void;
  setOnPlaybackFinished: (cb: (() => void) | null) => void;
}

// ---------------------------------------------------------------------------
// Web Audio API & Frequency Analyser Node
// ---------------------------------------------------------------------------

let audioContext: AudioContext | null = null;
let ttsAnalyser: AnalyserNode | null = null;

export function getTtsAnalyser(): AnalyserNode | null {
  return ttsAnalyser;
}

function connectAudioToVisualizer(el: HTMLAudioElement): void {
  if (typeof window === 'undefined') return;
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    if (typeof HTMLMediaElement === 'undefined' || !(el instanceof HTMLMediaElement)) return;

    if (!audioContext) {
      audioContext = new AudioCtx();
    }
    if (audioContext.state === 'suspended') {
      void audioContext.resume();
    }
    if (!ttsAnalyser && audioContext) {
      ttsAnalyser = audioContext.createAnalyser();
      ttsAnalyser.fftSize = 64;
      ttsAnalyser.smoothingTimeConstant = 0.8;
      ttsAnalyser.connect(audioContext.destination);
    }
    if (ttsAnalyser && audioContext) {
      const source = audioContext.createMediaElementSource(el);
      source.connect(ttsAnalyser);
    }
  } catch {
    // If Web Audio routing fails, el will play directly through default device
  }
}

// ---------------------------------------------------------------------------
// Playback and Queue State
// ---------------------------------------------------------------------------

let audio: HTMLAudioElement | null = null;
let objectUrl: string | null = null;
const activeObjectUrls = new Set<string>();
let controller: AbortController | null = null;
let token = 0;
let healthProbe: Promise<void> | null = null;
let onPlaybackFinishedCallback: (() => void) | null = null;

// Streaming queue state
interface QueuedSentence {
  text: string;
  blobPromise: Promise<Blob | null>;
  abortController: AbortController;
}

let streamActive = false;
let streamSpeakingId: string | null = null;
let streamBuffer = '';
let insideThink = false;
let sentenceQueue: QueuedSentence[] = [];
let queuePlaying = false;
let streamEnded = false;

/** Only a stream ending in the active conversation may trigger autoplay. */
export function shouldAutoplayFinishedReply(
  previousStreamingConversationId: string | null,
  activeId: string | null,
  streamIsActive: boolean,
  lastMessage: { id: string; role: string } | undefined,
  autoSpokenId: string | null,
): boolean {
  return (
    previousStreamingConversationId !== null &&
    previousStreamingConversationId === activeId &&
    !streamIsActive &&
    lastMessage !== undefined &&
    lastMessage.role === 'assistant' &&
    lastMessage.id !== autoSpokenId
  );
}

function teardown(): void {
  streamActive = false;
  streamEnded = false;
  queuePlaying = false;
  streamBuffer = '';
  insideThink = false;

  for (const item of sentenceQueue) {
    try {
      item.abortController.abort();
    } catch {}
  }
  sentenceQueue = [];

  if (audio) {
    audio.onended = null;
    audio.onerror = null;
    try {
      audio.pause();
    } catch {}
    audio.src = '';
    audio = null;
  }

  for (const u of activeObjectUrls) {
    try {
      URL.revokeObjectURL(u);
    } catch {}
  }
  activeObjectUrls.clear();
  objectUrl = null;

  if (controller) {
    controller.abort();
    controller = null;
  }
}

function filterThinkTagsFromDelta(delta: string): string {
  let output = '';
  let i = 0;
  while (i < delta.length) {
    if (insideThink) {
      const closeIdx = delta.indexOf('</think>', i);
      if (closeIdx !== -1) {
        insideThink = false;
        i = closeIdx + 8; // skip '</think>'
      } else {
        break; // remaining characters all inside <think>
      }
    } else {
      const openIdx = delta.indexOf('<think>', i);
      if (openIdx !== -1) {
        output += delta.slice(i, openIdx);
        insideThink = true;
        i = openIdx + 7; // skip '<think>'
      } else {
        output += delta.slice(i);
        break;
      }
    }
  }
  return output;
}

function resolveSpokenLanguage(
  text: string,
  profile: VoiceProfile,
  pref: SpeechLanguagePref,
): 'en' | 'ta' {
  if (pref === 'ta') return 'ta';
  if (pref === 'en') return 'en';
  if (profile === 'personal_female' || /[\u0B80-\u0BFF]/.test(text)) {
    return 'ta';
  }
  return 'en';
}

function enqueueSentence(text: string, currentToken: number): void {
  const clean = toSpeakableText(text);
  if (!clean || clean.length < 2) return;

  const ac = new AbortController();
  const { voiceProfile: profile, speechLanguage: langPref } = useTtsStore.getState();
  const spokenLanguage = resolveSpokenLanguage(clean, profile, langPref);
  const usePersonalVoice = profile === 'personal_female' || spokenLanguage === 'ta';
  const blobPromise = synthesizeSpeech(
    clean,
    usePersonalVoice
      ? { signal: ac.signal, voiceProfile: 'personal_female', spokenLanguage }
      : { signal: ac.signal, spokenLanguage },
  ).catch((err) => {
    if (err instanceof DOMException && err.name === 'AbortError') return null;
    if (err instanceof Error && err.name === 'AbortError') return null;
    throw err;
  });
  sentenceQueue.push({ text: clean, blobPromise, abortController: ac });

  void processQueue(currentToken);
}

async function processQueue(expectedToken: number): Promise<void> {
  if (queuePlaying) return;
  if (expectedToken !== token) return;

  if (sentenceQueue.length === 0) {
    if (streamEnded) {
      teardown();
      useTtsStore.setState({ state: 'idle', speakingId: null });
      if (onPlaybackFinishedCallback) {
        onPlaybackFinishedCallback();
      }
    }
    return;
  }

  queuePlaying = true;
  const item = sentenceQueue.shift()!;

  try {
    const blob = await item.blobPromise;
    if (expectedToken !== token || !blob) {
      queuePlaying = false;
      if (expectedToken === token) {
        void processQueue(expectedToken);
      }
      return;
    }

    const url = URL.createObjectURL(blob);
    activeObjectUrls.add(url);
    objectUrl = url;

    const el = new Audio(url);
    audio = el;
    connectAudioToVisualizer(el);

    el.onended = () => {
      if (expectedToken !== token) return;
      queuePlaying = false;
      void processQueue(expectedToken);
    };

    el.onerror = () => {
      if (expectedToken !== token) return;
      queuePlaying = false;
      void processQueue(expectedToken);
    };

    await el.play();
    if (expectedToken === token) {
      useTtsStore.setState({ state: 'speaking', speakingId: streamSpeakingId });
    }
  } catch {
    if (expectedToken !== token) {
      queuePlaying = false;
      return;
    }
    queuePlaying = false;
    void processQueue(expectedToken);
  }
}

export const useTtsStore = create<TtsStore>((set, get) => ({
  state: 'idle',
  speakingId: null,
  error: null,
  errorId: null,
  available: null,
  autoSpokenId: null,
  voiceProfile: 'default',
  speechLanguage: 'auto',

  setVoiceProfile: (voiceProfile: VoiceProfile) => set({ voiceProfile }),
  setSpeechLanguage: (speechLanguage: SpeechLanguagePref) => set({ speechLanguage }),

  ensureHealth: () => {
    if (healthProbe) return healthProbe;
    healthProbe = fetchTtsHealth()
      .then((health) => {
        set({ available: health.available });
        if (!health.available) healthProbe = null;
      })
      .catch(() => {
        set({ available: false });
        healthProbe = null;
      });
    return healthProbe;
  },

  markAutoSpoken: (id: string) => set({ autoSpokenId: id }),

  startStream: (id?: string) => {
    token += 1;
    teardown();

    streamActive = true;
    streamEnded = false;
    streamSpeakingId = id || null;
    streamBuffer = '';
    insideThink = false;
    sentenceQueue = [];
    queuePlaying = false;

    set({ state: 'loading', speakingId: streamSpeakingId, error: null, errorId: null });
  },

  pushStreamDelta: (delta: string) => {
    if (!streamActive) return;
    const currentToken = token;
    const filtered = filterThinkTagsFromDelta(delta);
    if (!filtered) return;

    streamBuffer += filtered;

    // Boundary match for sentences ending in . ! or ? followed by whitespace or line break
    while (true) {
      const match = streamBuffer.match(
        /^([\s\S]*?[a-zA-Z0-9)\]"'][.!?]+)(?:\s+|\n+)([\s\S]*)$/,
      );
      if (!match) break;
      const sentence = match[1];
      streamBuffer = match[2];
      enqueueSentence(sentence, currentToken);
    }
  },

  finishStream: () => {
    if (!streamActive) return;
    const currentToken = token;
    streamEnded = true;

    const remaining = streamBuffer.trim();
    streamBuffer = '';
    if (remaining) {
      enqueueSentence(remaining, currentToken);
    } else {
      void processQueue(currentToken);
    }
  },

  setOnPlaybackFinished: (cb: (() => void) | null) => {
    onPlaybackFinishedCallback = cb;
  },

  speak: async (id: string, text: string) => {
    const trimmed = toSpeakableText(text);
    if (!trimmed) return;

    token += 1;
    const mine = token;
    teardown();
    set({ state: 'loading', speakingId: id, error: null, errorId: null });

    const ac = new AbortController();
    controller = ac;

    try {
      const { voiceProfile: profile, speechLanguage: langPref } = get();
      const spokenLanguage = resolveSpokenLanguage(trimmed, profile, langPref);
      const usePersonalVoice = profile === 'personal_female' || spokenLanguage === 'ta';
      const blob = await synthesizeSpeech(
        trimmed,
        usePersonalVoice
          ? { signal: ac.signal, voiceProfile: 'personal_female', spokenLanguage }
          : { signal: ac.signal, spokenLanguage },
      );
      if (mine !== token) return;

      const url = URL.createObjectURL(blob);
      objectUrl = url;
      activeObjectUrls.add(url);
      const el = new Audio(url);
      audio = el;
      connectAudioToVisualizer(el);

      el.onended = () => {
        if (mine !== token) return;
        teardown();
        set({ state: 'idle', speakingId: null });
        if (onPlaybackFinishedCallback) {
          onPlaybackFinishedCallback();
        }
      };
      el.onerror = () => {
        if (mine !== token) return;
        teardown();
        set({ state: 'idle', speakingId: null, error: 'Playback failed', errorId: id });
        if (onPlaybackFinishedCallback) {
          onPlaybackFinishedCallback();
        }
      };

      await el.play();
      if (mine === token) set({ state: 'speaking', speakingId: id });
    } catch (err) {
      if (mine !== token) return;
      if (err instanceof DOMException && err.name === 'AbortError') return;
      teardown();
      set({
        state: 'idle',
        speakingId: null,
        error: err instanceof Error ? err.message : 'Speech synthesis failed',
        errorId: id,
      });
    }
  },

  stop: () => {
    token += 1;
    teardown();
    set({ state: 'idle', speakingId: null, error: null, errorId: null });
  },
}));

/** Test seam: reset module-level playback handles between cases. */
export function __resetTtsForTests(): void {
  teardown();
  token = 0;
  healthProbe = null;
  onPlaybackFinishedCallback = null;
  useTtsStore.setState({
    state: 'idle',
    speakingId: null,
    error: null,
    errorId: null,
    available: null,
    autoSpokenId: null,
  });
}
