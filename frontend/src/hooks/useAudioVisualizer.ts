import { useEffect, useRef, useState } from 'react';
import { getTtsAnalyser } from '../lib/tts';

export interface AudioVisualizerData {
  audioLevel: number; // 0.0 to 1.0
  frequencyData: number[]; // Array of 32 normalized levels 0.0 to 1.0
}

export function useAudioVisualizer(
  micStream: MediaStream | null,
  isSpeaking: boolean,
): AudioVisualizerData {
  const [data, setData] = useState<AudioVisualizerData>({
    audioLevel: 0,
    frequencyData: new Array(32).fill(0),
  });

  const audioCtxRef = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const sourceRef = useRef<MediaStreamAudioSourceNode | null>(null);
  const frameRef = useRef<number | null>(null);
  const smoothLevelRef = useRef(0);

  // Microphone stream analyser setup
  useEffect(() => {
    if (!micStream) {
      if (sourceRef.current) {
        sourceRef.current.disconnect();
        sourceRef.current = null;
      }
      return;
    }

    try {
      const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      if (!audioCtxRef.current) {
        audioCtxRef.current = new AudioCtx();
      }
      const ctx = audioCtxRef.current;
      if (ctx.state === 'suspended') {
        void ctx.resume();
      }

      const analyser = ctx.createAnalyser();
      analyser.fftSize = 64;
      analyser.smoothingTimeConstant = 0.8;
      analyserRef.current = analyser;

      const source = ctx.createMediaStreamSource(micStream);
      source.connect(analyser);
      sourceRef.current = source;
    } catch {
      // AudioContext unavailable or error
    }

    return () => {
      if (sourceRef.current) {
        sourceRef.current.disconnect();
        sourceRef.current = null;
      }
    };
  }, [micStream]);

  // Animation frame analysis loop
  useEffect(() => {
    let active = true;
    const buffer = new Uint8Array(32);

    const tick = (time: number) => {
      if (!active) return;

      if (micStream && analyserRef.current) {
        analyserRef.current.getByteFrequencyData(buffer);
        let sum = 0;
        const freqs: number[] = [];
        for (let i = 0; i < buffer.length; i++) {
          const val = buffer[i] / 255;
          freqs.push(val);
          sum += val;
        }
        const rawAvg = sum / buffer.length;
        // Boost raw average for subtle microphone sensitivity
        const targetLevel = Math.min(1.0, rawAvg * 2.5);
        smoothLevelRef.current += (targetLevel - smoothLevelRef.current) * 0.35;

        setData({
          audioLevel: smoothLevelRef.current,
          frequencyData: freqs,
        });
      } else if (isSpeaking) {
        const ttsAnalyser = getTtsAnalyser();
        let handledByRealAudio = false;

        if (ttsAnalyser) {
          try {
            ttsAnalyser.getByteFrequencyData(buffer);
            let sum = 0;
            const freqs: number[] = [];
            for (let i = 0; i < buffer.length; i++) {
              const val = buffer[i] / 255;
              freqs.push(val);
              sum += val;
            }
            const rawAvg = sum / buffer.length;
            if (rawAvg > 0.005) {
              handledByRealAudio = true;
              const targetLevel = Math.min(1.0, rawAvg * 3.0);
              smoothLevelRef.current += (targetLevel - smoothLevelRef.current) * 0.45;
              setData({
                audioLevel: Math.max(0.08, smoothLevelRef.current),
                frequencyData: freqs,
              });
            }
          } catch {
            handledByRealAudio = false;
          }
        }

        if (!handledByRealAudio) {
          // Dynamic speech ripple synthesis simulating real-time voice frequencies
          const t = time * 0.005;
          const speechEnvelope = Math.max(
            0.15,
            (Math.sin(t * 3.5) * 0.5 + 0.5) * (Math.sin(t * 1.8) * 0.3 + 0.7),
          );
          smoothLevelRef.current += (speechEnvelope * 0.75 - smoothLevelRef.current) * 0.25;

          const freqs: number[] = [];
          for (let i = 0; i < 32; i++) {
            const harmonic =
              Math.sin(t * 6 + i * 0.4) * 0.3 + Math.cos(t * 4 + i * 0.2) * 0.3 + 0.4;
            freqs.push(Math.min(1.0, Math.max(0.05, harmonic * smoothLevelRef.current)));
          }

          setData({
            audioLevel: smoothLevelRef.current,
            frequencyData: freqs,
          });
        }
      } else {
        // Idle decay
        if (smoothLevelRef.current > 0.005) {
          smoothLevelRef.current *= 0.85;
          setData((prev) => ({
            audioLevel: smoothLevelRef.current,
            frequencyData: prev.frequencyData.map((f) => f * 0.85),
          }));
        } else if (smoothLevelRef.current !== 0) {
          smoothLevelRef.current = 0;
          setData({
            audioLevel: 0,
            frequencyData: new Array(32).fill(0),
          });
        }
      }

      frameRef.current = requestAnimationFrame(tick);
    };

    frameRef.current = requestAnimationFrame(tick);

    return () => {
      active = false;
      if (frameRef.current !== null) {
        cancelAnimationFrame(frameRef.current);
      }
    };
  }, [micStream, isSpeaking]);

  return data;
}
