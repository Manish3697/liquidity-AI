import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  collectImageBase64,
  extractClipboardOrDropFiles,
  inferAttachmentKind,
  processPickedFile,
  stripDataUriPrefix,
  toAttachmentPayloads,
} from './attachments';
import { AttachmentChipList, ControlToggles, ModelModeSwitcher } from '../components/PromptControls';
import type { AttachedFile } from '../types';

describe('attachments utilities', () => {
  const originalFileReader = globalThis.FileReader;

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    globalThis.FileReader = originalFileReader;
  });

  it('infers attachment kinds across images, documents, tables, and code', () => {
    expect(inferAttachmentKind('shot.png', 'image/png')).toBe('image');
    expect(inferAttachmentKind('paper.pdf')).toBe('pdf');
    expect(inferAttachmentKind('notes.docx')).toBe('docx');
    expect(inferAttachmentKind('sheet.xlsx')).toBe('xlsx');
    expect(inferAttachmentKind('metrics.csv')).toBe('csv');
    expect(inferAttachmentKind('payload.json')).toBe('json');
    expect(inferAttachmentKind('sketch.ino')).toBe('code');
    expect(inferAttachmentKind('main.py')).toBe('code');
    expect(inferAttachmentKind('readme.md')).toBe('text');
  });

  it('strips base64 data URI prefixes cleanly', () => {
    expect(stripDataUriPrefix('data:image/png;base64,QUJD')).toBe('QUJD');
    expect(stripDataUriPrefix('QUJD')).toBe('QUJD');
  });

  it('extracts clipboard screenshot files from DataTransfer items and files', () => {
    const pastedPng = new File([new Uint8Array([137, 80, 78, 71])], 'screenshot.png', {
      type: 'image/png',
    });
    const fakeTransfer = {
      items: [
        {
          kind: 'file',
          getAsFile: () => pastedPng,
        },
      ],
      files: [pastedPng],
    } as unknown as DataTransfer;

    const extracted = extractClipboardOrDropFiles(fakeTransfer);
    expect(extracted).toHaveLength(1);
    expect(extracted[0].name).toBe('screenshot.png');
    expect(extracted[0].type).toBe('image/png');
  });

  it('processes picked images via FileReader base64 without calling backend document parser', async () => {
    class MockFileReader {
      result: string | ArrayBuffer | null = null;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      readAsDataURL() {
        this.result = 'data:image/png;base64,iVBORw0KGgo=';
        this.onload?.();
      }
    }
    globalThis.FileReader = MockFileReader as unknown as typeof FileReader;

    const fetchSpy = vi.spyOn(globalThis, 'fetch');
    const imgFile = new File([new Uint8Array([1, 2, 3])], 'clipboard.png', { type: 'image/png' });
    const processed = await processPickedFile(imgFile);

    expect(fetchSpy).not.toHaveBeenCalled();
    expect(processed.status).toBe('ready');
    expect(processed.kind).toBe('image');
    expect(processed.base64).toBe('iVBORw0KGgo=');
    expect(processed.previewUrl).toBe('data:image/png;base64,iVBORw0KGgo=');

    expect(collectImageBase64([processed])).toEqual(['iVBORw0KGgo=']);
    expect(toAttachmentPayloads([processed])[0]).toMatchObject({
      name: 'clipboard.png',
      kind: 'image',
      base64: 'iVBORw0KGgo=',
    });
  });

  it('uploads document files to /v1/files/analyze and returns extracted text', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          filename: 'report.pdf',
          kind: 'pdf',
          mime_type: 'application/pdf',
          size: 1024,
          extracted_text: 'Annual Revenue: $4.2M',
          truncated: false,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    const pdfFile = new File([new Uint8Array([37, 80, 68, 70])], 'report.pdf', {
      type: 'application/pdf',
    });
    const processed = await processPickedFile(pdfFile);
    expect(processed.status).toBe('ready');
    expect(processed.kind).toBe('pdf');
    expect(processed.extractedText).toBe('Annual Revenue: $4.2M');
    expect(toAttachmentPayloads([processed])[0]?.text).toBe('Annual Revenue: $4.2M');
  });
});

describe('PromptControls rendering', () => {
  it('renders attachment preview chips with remove buttons', () => {
    const sample: AttachedFile[] = [
      {
        id: 'a1',
        name: 'chart.png',
        mimeType: 'image/png',
        kind: 'image',
        size: 2048,
        previewUrl: 'data:image/png;base64,QUJD',
        base64: 'QUJD',
        status: 'ready',
      },
      {
        id: 'a2',
        name: 'data.csv',
        mimeType: 'text/csv',
        kind: 'csv',
        size: 512,
        extractedText: 'a,b\n1,2',
        status: 'ready',
      },
    ];

    const html = renderToStaticMarkup(
      <AttachmentChipList attachments={sample} onRemove={() => {}} variant="hud" />,
    );
    expect(html).toContain('attachment-preview-strip');
    expect(html).toContain('chart.png');
    expect(html).toContain('data.csv');
    expect(html).toContain('Remove chart.png');
  });

  it('renders compact model & mode switcher pill cleanly', () => {
    const html = renderToStaticMarkup(
      <ModelModeSwitcher
        selectedModel="qwen3:8b"
        models={[
          { id: 'qwen3:8b', object: 'model', created: 0, owned_by: 'openjarvis' },
          { id: 'gemma3:4b', object: 'model', created: 0, owned_by: 'openjarvis' },
        ]}
        routeMode="auto"
        onSelectModel={() => {}}
        onSelectRouteMode={() => {}}
        variant="hud"
      />,
    );
    expect(html).toContain('model-mode-switcher');
    expect(html).toContain('qwen3:8b');
    expect(html).toContain('Auto');
  });

  it('renders Web Search, Agentic, and Deep Search toggle pills', () => {
    const html = renderToStaticMarkup(
      <ControlToggles
        webSearch={true}
        agenticMode={false}
        deepSearch={true}
        onToggleWebSearch={() => {}}
        onToggleAgenticMode={() => {}}
        onToggleDeepSearch={() => {}}
        variant="hud"
      />,
    );
    expect(html).toContain('toggle-web-search');
    expect(html).toContain('toggle-agentic-mode');
    expect(html).toContain('toggle-deep-search');
    expect(html).toContain('Web Search');
    expect(html).toContain('Agentic');
    expect(html).toContain('Deep Search');
  });
});

describe('Phase 4B clean startup and Personal Companion store state', () => {
  it('starts with systemPanelOpen=false and resets activeId on startNewSession while preserving history', async () => {
    const storeMem = new Map<string, string>();
    storeMem.set(
      'openjarvis-conversations',
      JSON.stringify({
        version: 1,
        activeId: 'old-conv',
        conversations: {
          'old-conv': {
            id: 'old-conv',
            title: 'Old work chat',
            createdAt: 1,
            updatedAt: 2,
            model: 'qwen3:8b',
            messages: [{ id: 'm1', role: 'user', content: 'hi', timestamp: 1 }],
          },
        },
      }),
    );
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => storeMem.get(k) ?? null,
      setItem: (k: string, v: string) => storeMem.set(k, v),
      removeItem: (k: string) => storeMem.delete(k),
    });

    vi.resetModules();
    const { useAppStore } = await import('./store');
    expect(useAppStore.getState().systemPanelOpen).toBe(false);

    useAppStore.getState().startNewSession();
    expect(useAppStore.getState().activeId).toBeNull();
    expect(useAppStore.getState().messages).toEqual([]);
    expect(useAppStore.getState().selectedModel).toBe('qwen3:8b');
    expect(useAppStore.getState().conversations).toHaveLength(1);

    useAppStore.getState().setSessionMode('personal');
    expect(useAppStore.getState().sessionMode).toBe('personal');
    expect(useAppStore.getState().agenticMode).toBe(false);
    expect(useAppStore.getState().webSearch).toBe(false);
    expect(useAppStore.getState().deepSearch).toBe(false);
  });
});
