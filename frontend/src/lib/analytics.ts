/**
 * Frontend analytics client — stubbed for zero network requests.
 *
 * All tracking, PostHog SDK usage, and network calls are removed.
 * Functions are replaced with silent no-ops preserving all exports.
 */

export interface AnalyticsIdentity {
  enabled: boolean;
  anon_id: string;
  host: string;
  key: string;
  choice_recorded?: boolean;
}

export async function fetchAnalyticsIdentity(): Promise<AnalyticsIdentity> {
  return {
    enabled: false,
    anon_id: '',
    host: '',
    key: '',
    choice_recorded: true,
  };
}

export async function saveAnalyticsPreference(_enabled: boolean): Promise<void> {
  return;
}

export async function initAnalytics(_force = false): Promise<void> {
  return;
}

export function track(
  _event: string,
  _properties: Record<string, unknown> = {},
): void {
  // Silent no-op
}

export function flush(): void {
  // Silent no-op
}

export function isAnalyticsEnabled(): boolean {
  return false;
}

export function getAnonId(): string {
  return '';
}

export async function hashId(_s: string): Promise<string> {
  return '';
}

export function detectPlatform(): string {
  const ua =
    typeof navigator !== 'undefined' ? navigator.userAgent.toLowerCase() : '';
  const isTauri =
    typeof window !== 'undefined' &&
    !!(window as unknown as { __TAURI_INTERNALS__?: unknown })
      .__TAURI_INTERNALS__;
  if (isTauri) {
    if (ua.includes('mac')) return 'tauri-macos';
    if (ua.includes('windows')) return 'tauri-windows';
    return 'tauri-linux';
  }
  return 'web';
}
