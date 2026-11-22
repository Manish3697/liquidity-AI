import { describe, expect, it } from 'vitest';
import { offerAnalyticsChoice } from './analytics-invitation';

describe('analytics invitation (disabled stub)', () => {
  it('does nothing and returns undefined', () => {
    expect(offerAnalyticsChoice()).toBeUndefined();
  });
});
