/* Small display helpers shared by the pages. */

/** "Nov 26, 2026" (local time) or "—". */
export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  return isNaN(d.getTime()) ? '—' : d.toLocaleDateString('en-CA', { month: 'short', day: 'numeric', year: 'numeric' });
}

/** "Nov 26, 2026, 3:05 p.m." (local time) or "—". */
export function fmtDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  return isNaN(d.getTime()) ? '—'
    : d.toLocaleString('en-CA', { month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit' });
}

/** "Just now", "4 min ago", "3 h ago", "Yesterday", "5 days ago", then the date. */
export function timeAgo(iso: string | null | undefined, never = 'Never'): string {
  if (!iso) return never;
  const t = new Date(iso).getTime();
  if (isNaN(t)) return never;
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return 'Just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  if (s < 172800) return 'Yesterday';
  if (s < 7 * 86400) return `${Math.floor(s / 86400)} days ago`;
  return fmtDate(iso);
}

/** Scan status from the admin API (queued/running/…) → label + CSS class (st-*). */
export const SCAN_STATUS: Record<string, { label: string; css: string }> = {
  queued: { label: 'Queued', css: 'st-queued' },
  running: { label: 'Running', css: 'st-running' },
  completed: { label: 'Completed', css: 'st-completed' },
  failed: { label: 'Failed', css: 'st-failed' },
  cancelled: { label: 'Cancelled', css: 'st-idle' },
};

/** Download name for a report file, e.g. example_com_consolidated_report.pdf */
export function reportFileName(websiteUrl: string, fileId: string, type: string): string {
  let host = websiteUrl;
  try { host = new URL(websiteUrl).hostname; } catch { /* keep as is */ }
  const slug = host.replace(/^www\./, '').replace(/[^a-z0-9]+/gi, '_');
  const name = fileId === 'consolidated_pdf' || fileId === 'consolidated_md' ? 'consolidated_report' : `${fileId}_report`;
  return `${slug}_${name}.${type === 'pdf' ? 'pdf' : 'md'}`;
}

/** Host without scheme: https://www.example.com/ → www.example.com */
export function hostOf(url: string): string {
  try { return new URL(url).hostname; } catch { return url.replace(/^https?:\/\//, '').replace(/\/.*$/, ''); }
}

export function initialsOf(name: string | null | undefined): string {
  return (name || '?').trim().split(/\s+/).map((w) => w[0]).slice(0, 2).join('').toUpperCase() || '?';
}
