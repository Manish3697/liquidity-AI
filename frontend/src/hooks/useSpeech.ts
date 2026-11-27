import { useState, useCallback, useRef, useEffect } from 'react';
import { transcribeAudio, fetchSpeechHealth } from '../lib/api';
import { useAppStore } from '../lib/store';

export type SpeechState = 'idle' | 'recording' | 'transcribing';

export interface UseSpeechOptions {
  /** Called automatically when 2.5s post-speech silence triggers stop + transcription. */
  onAutoTranscript?: (text: string) => void;
  /** Called when transcription returns an empty string or fails with an HTTP/network error. */
  onEmptyOrError?: (message: string, isError: boolean) => void;
}

const SPEECH_RMS_THRESHOLD = 0.018;
const SILENCE_AUTO_STOP_MS = 2500;
const VAD_POLL_MS = 50;

export function useSpeech(options?: UseSpeechOptions) {
  const [state, setState] = useState<SpeechState>('idle');
  const [error, setError] = useState<string | null>(null);
  const [available, setAvailable] = useState(false);
  const [stream, setStream] = useState<MediaStream | null>(null);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);
  const cancelledRef = useRef(false);

  // Real-time RMS silence detection refs
  const vadIntervalRef = useRef<number | null>(null);
  const vadAudioCtxRef = useRef<AudioContext | null>(null);
  const vadSourceRef = useRef<MediaStreamAudioSourceNode | null>(null);
  const hasSpokenRef = useRef(false);
  const lastSpeechTimeRef = useRef(0);
  const onAutoTranscriptRef = useRef<((text: string) => void) | undefined>(
    options?.onAutoTranscript,
  );
  onAutoTranscriptRef.current = options?.onAutoTranscript;
  const onEmptyOrErrorRef = useRef<((message: string, isError: boolean) => void) | undefined>(
    options?.onEmptyOrError,
  );
  onEmptyOrErrorRef.current = options?.onEmptyOrError;

  // Check if speech backend is available on mount
  useEffect(() => {
    fetchSpeechHealth()
      .then((health) => setAvailable(health.available))
      .catch(() => setAvailable(false));
  }, []);

  const cleanupVad = useCallback(() => {
    if (vadIntervalRef.current !== null) {
      window.clearInterval(vadIntervalRef.current);
      vadIntervalRef.current = null;
    }
    if (vadSourceRef.current) {
      try {
        vadSourceRef.current.disconnect();
      } catch {}
      vadSourceRef.current = null;
    }
    if (vadAudioCtxRef.current) {
      try {
        void vadAudioCtxRef.current.close();
      } catch {}
      vadAudioCtxRef.current = null;
    }
    hasSpokenRef.current = false;
  }, []);

  const stopRecording = useCallback(async (): Promise<string> => {
    cleanupVad();

    return new Promise((resolve) => {
      const recorder = mediaRecorderRef.current;
      if (!recorder || recorder.state !== 'recording') {
        resolve('');
        return;
      }

      recorder.onstop = async () => {
        // Stop all audio tracks immediately
        streamRef.current?.getTracks().forEach((track) => track.stop());
        streamRef.current = null;
        setStream(null);
        mediaRecorderRef.current = null;

        if (cancelledRef.current) {
          cancelledRef.current = false;
          chunksRef.current = [];
          setState('idle');
          resolve('');
          return;
        }

        setState('transcribing');
        const blob = new Blob(chunksRef.current, { type: recorder.mimeType || 'audio/webm' });
        chunksRef.current = [];

        if (blob.size === 0) {
          setState('idle');
          onEmptyOrErrorRef.current?.("Couldn't catch that — try speaking again", false);
          resolve('');
          return;
        }

        try {
          const mode = useAppStore.getState().sessionMode;
          const result = await transcribeAudio(blob, 'recording.webm', {
            language: mode === 'personal' ? 'ta' : 'auto',
            mode,
          });
          setState('idle');
          const cleaned = (result.text || '').trim();
          if (!cleaned) {
            onEmptyOrErrorRef.current?.("Couldn't catch that — try speaking again", false);
            resolve('');
            return;
          }
          resolve(cleaned);
        } catch (err) {
          setState('idle');
          const msg = err instanceof Error ? err.message : 'Transcription failed';
          setError(msg);
          onEmptyOrErrorRef.current?.(msg, true);
          resolve('');
        }
      };

      recorder.stop();
    });
  }, [cleanupVad]);

  const cancelRecording = useCallback(() => {
    cancelledRef.current = true;
    cleanupVad();

    const recorder = mediaRecorderRef.current;
    mediaRecorderRef.current = null;
    if (recorder && recorder.state === 'recording') {
      recorder.onstop = null;
      try {
        recorder.stop();
      } catch {}
    }
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    setStream(null);
    chunksRef.current = [];
    setState('idle');
  }, [cleanupVad]);

  const startRecording = useCallback(async (): Promise<void> => {
    setError(null);
    cancelledRef.current = false;

    if (mediaRecorderRef.current && mediaRecorderRef.current.state === 'recording') {
      return;
    }

    if (!navigator.mediaDevices?.getUserMedia) {
      setError('Microphone not supported in this browser');
      return;
    }

    try {
      const audioStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = audioStream;
      setStream(audioStream);

      const recorder = new MediaRecorder(audioStream);
      chunksRef.current = [];

      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunksRef.current.push(e.data);
      };

      recorder.start();
      mediaRecorderRef.current = recorder;
      setState('recording');

      // Monitor real-time RMS volume via Web Audio AnalyserNode every 50ms
      try {
        const AudioCtx =
          window.AudioContext ||
          (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
        if (AudioCtx) {
          const ctx = new AudioCtx();
          if (ctx.state === 'suspended') {
            void ctx.resume();
          }
          const analyser = ctx.createAnalyser();
          analyser.fftSize = 256;
          const source = ctx.createMediaStreamSource(audioStream);
          source.connect(analyser);

          vadAudioCtxRef.current = ctx;
          vadSourceRef.current = source;
          hasSpokenRef.current = false;
          lastSpeechTimeRef.current = performance.now();

          const sampleBuffer = new Uint8Array(analyser.fftSize);
          let autoStopTriggered = false;

          vadIntervalRef.current = window.setInterval(() => {
            if (autoStopTriggered) return;
            analyser.getByteTimeDomainData(sampleBuffer);

            let sumSquares = 0;
            for (let i = 0; i < sampleBuffer.length; i++) {
              const normalized = (sampleBuffer[i] - 128) / 128;
              sumSquares += normalized * normalized;
            }
            const rms = Math.sqrt(sumSquares / sampleBuffer.length);
            const now = performance.now();

            if (rms > SPEECH_RMS_THRESHOLD) {
              hasSpokenRef.current = true;
              lastSpeechTimeRef.current = now;
            } else if (
              hasSpokenRef.current &&
              now - lastSpeechTimeRef.current >= SILENCE_AUTO_STOP_MS
            ) {
              autoStopTriggered = true;
              void stopRecording().then((text) => {
                const cleaned = text?.trim();
                if (cleaned && onAutoTranscriptRef.current) {
                  onAutoTranscriptRef.current(cleaned);
                }
              });
            }
          }, VAD_POLL_MS);
        }
      } catch {
        // If Web Audio VAD setup fails, manual mic toggle remains functional
      }
    } catch {
      cleanupVad();
      setError('Microphone access denied');
      setState('idle');
      setStream(null);
    }
  }, [cleanupVad, stopRecording]);

  // Clean up on unmount
  useEffect(() => {
    return () => {
      cleanupVad();
      streamRef.current?.getTracks().forEach((track) => track.stop());
    };
  }, [cleanupVad]);

  return {
    state,
    error,
    available,
    stream,
    startRecording,
    stopRecording,
    cancelRecording,
    isRecording: state === 'recording',
    isTranscribing: state === 'transcribing',
  };
}
