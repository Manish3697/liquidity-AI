import { exportChatFile } from './api';
import { stripThinkTags } from './message-text';
import type { ChatMessage } from '../types';

function triggerDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function sanitizeSlug(title: string): string {
  const slug = (title || 'liquidity-chat')
    .trim()
    .replace(/[^a-zA-Z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return (slug || 'liquidity-chat').slice(0, 48);
}

export function cleanMessagesForExport(messages: ChatMessage[]) {
  return messages.map((m) => ({
    role: m.role,
    content: stripThinkTags(m.content || '').trim(),
    timestamp: m.timestamp,
  }));
}

export async function downloadChatExport(
  format: 'txt' | 'pdf' | 'docx',
  opts: { title: string; mode: 'work' | 'personal'; messages: ChatMessage[] },
): Promise<void> {
  const payload = {
    title: opts.title || 'Liquidity AI Chat',
    mode: opts.mode,
    format,
    messages: cleanMessagesForExport(opts.messages),
  };
  const blob = await exportChatFile(payload);
  triggerDownload(blob, `${sanitizeSlug(opts.title)}.${format}`);
}

function wrapCanvasLines(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
): string[] {
  const lines: string[] = [];
  for (const rawPara of (text || '').split('\n')) {
    if (!rawPara.trim()) {
      lines.push('');
      continue;
    }
    const words = rawPara.split(/\s+/);
    let current = '';
    for (const w of words) {
      const candidate = current ? `${current} ${w}` : w;
      if (ctx.measureText(candidate).width <= maxWidth) {
        current = candidate;
      } else {
        if (current) lines.push(current);
        current = w;
      }
    }
    if (current) lines.push(current);
  }
  return lines.length > 0 ? lines : [''];
}

export async function downloadChatScreenshotPng(opts: {
  title: string;
  mode: 'work' | 'personal';
  messages: ChatMessage[];
  containerEl?: HTMLElement | null;
}): Promise<void> {
  const isPersonal = opts.mode === 'personal';
  const cleaned = cleanMessagesForExport(opts.messages).slice(-8);

  const width = 1080;
  const paddingX = 48;
  const contentWidth = width - paddingX * 2;
  const probeCanvas = document.createElement('canvas');
  const probeCtx = probeCanvas.getContext('2d');
  if (!probeCtx) {
    throw new Error('Canvas 2D context unavailable');
  }

  // Optional live 3D orb snapshot when HUD canvas is mounted
  const hudCanvas = opts.containerEl?.querySelector('canvas');
  let orbHeight = 0;
  if (hudCanvas && hudCanvas.width > 0 && hudCanvas.height > 0) {
    orbHeight = 200;
  }

  probeCtx.font = '18px "Segoe UI", "Nirmala UI", system-ui, sans-serif';
  const blocks = cleaned.map((msg) => ({
    role: msg.role,
    lines: wrapCanvasLines(probeCtx, msg.content || '(empty)', contentWidth - 40),
  }));

  let totalHeight = 140 + orbHeight;
  for (const b of blocks) {
    totalHeight += 36 + b.lines.length * 26 + 24;
  }
  totalHeight = Math.max(420, Math.min(totalHeight + 36, 3200));

  const scale = 2;
  const canvas = document.createElement('canvas');
  canvas.width = width * scale;
  canvas.height = totalHeight * scale;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('Canvas context unavailable');
  ctx.scale(scale, scale);

  // Background
  ctx.fillStyle = isPersonal ? '#05070D' : '#09090B';
  ctx.fillRect(0, 0, width, totalHeight);

  // Accent header strip
  ctx.fillStyle = isPersonal ? '#0B1325' : '#141417';
  ctx.fillRect(0, 0, width, 96);
  ctx.strokeStyle = isPersonal ? 'rgba(56,189,248,0.28)' : 'rgba(255,184,77,0.24)';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, 96);
  ctx.lineTo(width, 96);
  ctx.stroke();

  ctx.fillStyle = isPersonal ? '#38BDF8' : '#FFB84D';
  ctx.font = 'bold 22px "Segoe UI", "Nirmala UI", system-ui, sans-serif';
  ctx.fillText(opts.title || 'Liquidity AI Snapshot', paddingX, 42);

  ctx.fillStyle = '#94A3B8';
  ctx.font = '14px "Segoe UI", "Nirmala UI", system-ui, sans-serif';
  ctx.fillText(
    `${isPersonal ? 'Personal Companion' : 'Work / Agent'} · ${new Date().toLocaleString()}`,
    paddingX,
    70,
  );

  let y = 122;
  if (hudCanvas && orbHeight > 0) {
    try {
      const drawW = 240;
      const drawH = 180;
      ctx.drawImage(hudCanvas, (width - drawW) / 2, y, drawW, drawH);
      y += orbHeight;
    } catch {
      // Ignore tainted WebGL canvas if preserveDrawingBuffer disabled
    }
  }

  for (const b of blocks) {
    const isUser = b.role === 'user';
    const boxHeight = 32 + b.lines.length * 26 + 14;
    ctx.fillStyle = isUser
      ? isPersonal
        ? 'rgba(37, 99, 235, 0.22)'
        : 'rgba(255, 184, 77, 0.14)'
      : '#121622';
    ctx.strokeStyle = isUser
      ? isPersonal
        ? 'rgba(56, 189, 248, 0.45)'
        : 'rgba(255, 184, 77, 0.35)'
      : 'rgba(255, 255, 255, 0.09)';

    ctx.beginPath();
    ctx.roundRect(paddingX, y, contentWidth, boxHeight, 14);
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = isUser
      ? isPersonal
        ? '#7DD3FC'
        : '#FFD166'
      : '#E2E8F0';
    ctx.font = 'bold 13px "Segoe UI", "Nirmala UI", system-ui, sans-serif';
    ctx.fillText(isUser ? 'YOU' : 'LIQUIDITY AI', paddingX + 18, y + 22);

    ctx.fillStyle = '#F8FAFC';
    ctx.font = '18px "Segoe UI", "Nirmala UI", system-ui, sans-serif';
    let textY = y + 48;
    for (const line of b.lines) {
      ctx.fillText(line, paddingX + 18, textY);
      textY += 26;
    }
    y += boxHeight + 16;
  }

  const blob = await new Promise<Blob | null>((resolve) =>
    canvas.toBlob((b) => resolve(b), 'image/png'),
  );
  if (!blob) throw new Error('Failed to encode PNG screenshot');
  triggerDownload(blob, `${sanitizeSlug(opts.title)}-snapshot.png`);
}
