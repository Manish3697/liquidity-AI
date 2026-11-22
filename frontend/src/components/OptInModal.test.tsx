import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { OptInModal } from './OptInModal';

describe('OptInModal (disabled)', () => {
  it('renders null and produces no DOM elements', () => {
    const html = renderToStaticMarkup(<OptInModal />);
    expect(html).toBe('');
  });
});
