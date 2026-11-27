import type { AttachedFile, AttachmentKind, AttachmentPayload } from '../types';
import { getBase, authHeaders } from './api';

export const ACCEPTED_FILE_TYPES =
  '.png,.jpg,.jpeg,.webp,.bmp,.pdf,.docx,.xlsx,.csv,.txt,.md,.json,.py,.c,.cpp,.ino,.ts,.js,.html';

const IMAGE_EXTS = new Set(['.png', '.jpg', '.jpeg', '.webp', '.bmp']);
const CODE_EXTS = new Set(['.py', '.c', '.cpp', '.h', '.hpp', '.ino', '.ts', '.tsx', '.js', '.jsx', '.html', '.css']);

function makeAttachmentId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
}

export function getExtension(filename: string): string {
  const idx = filename.lastIndexOf('.');
  return idx >= 0 ? filename.slice(idx).toLowerCase() : '';
}

export function inferAttachmentKind(filename: string, mimeType = ''): AttachmentKind {
  const ext = getExtension(filename);
  if (IMAGE_EXTS.has(ext) || mimeType.startsWith('image/')) return 'image';
  if (ext === '.pdf') return 'pdf';
  if (ext === '.docx') return 'docx';
  if (ext === '.xlsx') return 'xlsx';
  if (ext === '.csv') return 'csv';
  if (ext === '.json') return 'json';
  if (CODE_EXTS.has(ext)) return 'code';
  return 'text';
}

export function isImageAttachment(file: { name?: string; type?: string }): boolean {
  const name = file.name || '';
  const type = file.type || '';
  return inferAttachmentKind(name, type) === 'image';
}

export function stripDataUriPrefix(dataUrl: string): string {
  const idx = dataUrl.indexOf(',');
  return dataUrl.startsWith('data:') && idx >= 0 ? dataUrl.slice(idx + 1).trim() : dataUrl.trim();
}

export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function readFileAsDataUrl(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
    reader.onerror = () => reject(reader.error || new Error('Failed to read file'));
    reader.readAsDataURL(file);
  });
}

export interface FileAnalyzeResponse {
  filename: string;
  kind: AttachmentKind;
  mime_type: string;
  size: number;
  extracted_text?: string | null;
  image_base64?: string | null;
  truncated?: boolean;
  metadata?: Record<string, unknown>;
}

export async function analyzeFileOnBackend(file: File): Promise<FileAnalyzeResponse> {
  const formData = new FormData();
  formData.append('file', file, file.name || 'attachment');

  const response = await fetch(`${getBase()}/v1/files/analyze`, {
    method: 'POST',
    headers: authHeaders(),
    body: formData,
  });

  if (!response.ok) {
    let detail = `Upload failed (${response.status})`;
    try {
      const errJson = await response.json();
      if (errJson?.detail) detail = String(errJson.detail);
    } catch {}
    throw new Error(detail);
  }

  return (await response.json()) as FileAnalyzeResponse;
}

export async function processPickedFile(file: File): Promise<AttachedFile> {
  const id = makeAttachmentId();
  const kind = inferAttachmentKind(file.name || 'clipboard-image.png', file.type || '');
  const mimeType = file.type || (kind === 'image' ? 'image/png' : 'application/octet-stream');

  if (kind === 'image') {
    const dataUrl = await readFileAsDataUrl(file);
    return {
      id,
      name: file.name && file.name !== 'image.png' ? file.name : `screenshot-${Date.now()}.png`,
      mimeType,
      kind: 'image',
      size: file.size,
      previewUrl: dataUrl,
      base64: stripDataUriPrefix(dataUrl),
      status: 'ready',
    };
  }

  try {
    const analyzed = await analyzeFileOnBackend(file);
    return {
      id,
      name: analyzed.filename || file.name,
      mimeType: analyzed.mime_type || mimeType,
      kind: analyzed.kind || kind,
      size: analyzed.size ?? file.size,
      extractedText: analyzed.extracted_text ?? undefined,
      truncated: Boolean(analyzed.truncated),
      status: 'ready',
    };
  } catch (err) {
    // Plain-text/code fallback if server is temporarily unavailable
    if (kind === 'text' || kind === 'code' || kind === 'csv' || kind === 'json') {
      try {
        const rawText = await file.text();
        return {
          id,
          name: file.name,
          mimeType,
          kind,
          size: file.size,
          extractedText: rawText.slice(0, 4200),
          truncated: rawText.length > 4200,
          status: 'ready',
        };
      } catch {}
    }
    return {
      id,
      name: file.name,
      mimeType,
      kind,
      size: file.size,
      status: 'error',
      error: err instanceof Error ? err.message : 'Failed to parse file',
    };
  }
}

export function extractClipboardOrDropFiles(dataTransfer: DataTransfer | null | undefined): File[] {
  if (!dataTransfer) return [];
  const collected: File[] = [];
  const seenKeys = new Set<string>();

  const pushUnique = (f: File | null | undefined) => {
    if (!f) return;
    const key = `${f.name}:${f.size}:${f.type}:${f.lastModified}`;
    if (seenKeys.has(key)) return;
    seenKeys.add(key);
    collected.push(f);
  };

  if (dataTransfer.items && dataTransfer.items.length > 0) {
    for (let i = 0; i < dataTransfer.items.length; i++) {
      const item = dataTransfer.items[i];
      if (item.kind === 'file') {
        const f = item.getAsFile();
        if (f) {
          // Ensure pasted screenshots without a meaningful filename keep a clean PNG name
          if (!f.name && f.type.startsWith('image/')) {
            const ext = f.type.split('/')[1] || 'png';
            pushUnique(new File([f], `pasted-image-${Date.now()}.${ext}`, { type: f.type }));
          } else {
            pushUnique(f);
          }
        }
      }
    }
  }

  if (dataTransfer.files && dataTransfer.files.length > 0) {
    for (let i = 0; i < dataTransfer.files.length; i++) {
      pushUnique(dataTransfer.files[i]);
    }
  }

  return collected;
}

export function toAttachmentPayloads(files: AttachedFile[]): AttachmentPayload[] {
  return files
    .filter((f) => f.status === 'ready')
    .map((f) => ({
      name: f.name,
      mime_type: f.mimeType,
      kind: f.kind,
      ...(f.extractedText ? { text: f.extractedText } : {}),
      ...(f.base64 ? { base64: f.base64 } : {}),
      size: f.size,
    }));
}

export function collectImageBase64(files: AttachedFile[]): string[] {
  return files
    .filter((f) => f.status === 'ready' && f.kind === 'image' && Boolean(f.base64))
    .map((f) => stripDataUriPrefix(f.base64!));
}
