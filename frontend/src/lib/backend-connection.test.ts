import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const checkHealthMock = vi.fn<() => Promise<boolean>>();
const fetchModelsMock = vi.fn<() => Promise<Array<{ id: string }>>>();
const fetchServerInfoMock = vi.fn<() => Promise<null>>();
const setModelsMock = vi.fn();
const setModelsLoadingMock = vi.fn();

vi.mock('./api', () => ({
  checkHealth: () => checkHealthMock(),
  fetchModels: () => fetchModelsMock(),
  fetchServerInfo: () => fetchServerInfoMock(),
}));

vi.mock('./store', () => ({
  useAppStore: {
    getState: () => ({
      serverInfo: { model: 'qwen3:8b' },
      setModels: setModelsMock,
      setModelsLoading: setModelsLoadingMock,
      setServerInfo: vi.fn(),
    }),
  },
}));

describe('backend-connection auto-retry', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    fetchServerInfoMock.mockResolvedValue(null);
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it('uses a 2-second retry interval and populates models once /v1/models succeeds', async () => {
    const {
      BACKEND_RETRY_MS,
      BACKEND_STEADY_POLL_MS,
      probeBackendAndSyncModels,
    } = await import('./backend-connection');

    expect(BACKEND_RETRY_MS).toBe(2000);
    expect(BACKEND_STEADY_POLL_MS).toBe(30000);

    // Cold boot: /health fails first, then succeeds but /v1/models rejects once
    checkHealthMock.mockResolvedValueOnce(false);
    expect(await probeBackendAndSyncModels()).toBe(false);

    checkHealthMock.mockResolvedValueOnce(true);
    fetchModelsMock.mockRejectedValueOnce(new Error('Failed to fetch'));
    expect(await probeBackendAndSyncModels()).toBe(false);

    // Next retry 2s later: backend responds 200 OK
    checkHealthMock.mockResolvedValueOnce(true);
    fetchModelsMock.mockResolvedValueOnce([{ id: 'qwen3:8b' }]);
    expect(await probeBackendAndSyncModels()).toBe(true);
    expect(setModelsMock).toHaveBeenCalledWith([{ id: 'qwen3:8b' }]);
    expect(setModelsLoadingMock).toHaveBeenCalledWith(false);
  });
});
