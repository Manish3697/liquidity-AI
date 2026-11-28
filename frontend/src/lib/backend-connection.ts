import { useEffect, useState } from 'react';
import { checkHealth, fetchModels, fetchServerInfo } from './api';
import { useAppStore } from './store';

export const BACKEND_RETRY_MS = 2000;
export const BACKEND_STEADY_POLL_MS = 30000;

/**
 * Probe backend health and `/v1/models`. Returns `true` when port 8000 is ready
 * so cold-boot callers clear the unreachable banner without a manual refresh.
 */
export async function probeBackendAndSyncModels(): Promise<boolean> {
  const healthy = await checkHealth();
  if (!healthy) return false;

  try {
    const models = await fetchModels();
    const store = useAppStore.getState();
    store.setModels(models);
    store.setModelsLoading(false);
    if (!store.serverInfo) {
      void fetchServerInfo().then((info) => useAppStore.getState().setServerInfo(info)).catch(() => {});
    }
    return true;
  } catch {
    return false;
  }
}

/**
 * Monitor backend availability with fast 2-second automatic retries whenever the
 * server is unreachable or starting up, backing off to 30-second checks once ready.
 */
export function useBackendConnection(enabled: boolean = true): boolean | null {
  const [apiReachable, setApiReachable] = useState<boolean | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    let timerId: ReturnType<typeof setTimeout> | null = null;
    let inFlight = false;

    const scheduleNext = (reachable: boolean) => {
      if (cancelled) return;
      if (timerId !== null) clearTimeout(timerId);
      const delay = reachable ? BACKEND_STEADY_POLL_MS : BACKEND_RETRY_MS;
      timerId = setTimeout(() => {
        void runProbe();
      }, delay);
    };

    const runProbe = async () => {
      if (cancelled || inFlight) return;
      inFlight = true;
      try {
        const ok = await probeBackendAndSyncModels();
        if (cancelled) return;
        setApiReachable(ok);
        scheduleNext(ok);
      } finally {
        inFlight = false;
      }
    };

    void runProbe();

    const onFocus = () => {
      void runProbe();
    };
    window.addEventListener('focus', onFocus);

    return () => {
      cancelled = true;
      if (timerId !== null) clearTimeout(timerId);
      window.removeEventListener('focus', onFocus);
    };
  }, [enabled]);

  return apiReachable;
}
