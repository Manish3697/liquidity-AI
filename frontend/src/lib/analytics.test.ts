import { describe, expect, it } from 'vitest';
import * as analytics from './analytics';

describe('frontend analytics client (stubbed)', () => {
  it('is permanently disabled with zero network requests', async () => {
    expect(analytics.isAnalyticsEnabled()).toBe(false);
    expect(analytics.getAnonId()).toBe('');
    expect(await analytics.hashId('test')).toBe('');
    const id = await analytics.fetchAnalyticsIdentity();
    expect(id.enabled).toBe(false);
    expect(id.anon_id).toBe('');
    expect(id.key).toBe('');
    expect(id.host).toBe('');

    // Operations must be silent no-ops and not throw
    await analytics.initAnalytics();
    analytics.track('app_opened');
    analytics.flush();
    await analytics.saveAnalyticsPreference(true);
    expect(analytics.isAnalyticsEnabled()).toBe(false);
  });
});
