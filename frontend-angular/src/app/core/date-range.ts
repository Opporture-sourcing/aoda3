/* Date ranges for the dashboard and list filters (Today, Yesterday, Last 7 days, …, Custom). */

export type RangePreset =
  | 'today' | 'yesterday' | '7d' | '30d' | '90d' | 'this_month' | 'last_month' | 'this_year' | 'all' | 'custom';

/** from / to are local calendar days (YYYY-MM-DD), both included; null = open end ("All time"). */
export interface DateRange { preset: RangePreset; from: string | null; to: string | null; }

export const PRESET_LABEL: Record<RangePreset, string> = {
  today: 'Today', yesterday: 'Yesterday', '7d': 'Last 7 days', '30d': 'Last 30 days', '90d': 'Last 90 days',
  this_month: 'This month', last_month: 'Last month', this_year: 'This year', all: 'All time', custom: 'Custom range',
};

/** Presets offered on the dashboards (a period is needed for the charts) and on the lists. */
export const DASHBOARD_PRESETS: RangePreset[] = ['today', 'yesterday', '7d', '30d', '90d', 'this_month', 'last_month', 'this_year'];
export const LIST_PRESETS: RangePreset[] = ['all', 'today', 'yesterday', '7d', '30d', '90d', 'this_month', 'last_month'];

const pad = (n: number) => String(n).padStart(2, '0');
export function isoDay(d: Date): string { return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }
function parseDay(s: string): Date { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); }
function addDays(d: Date, n: number): Date { const x = new Date(d); x.setDate(x.getDate() + n); return x; }

/** The range of a preset, relative to `now`. "Last 7 days" = today and the 6 days before. */
export function presetRange(preset: RangePreset, now = new Date()): DateRange {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const r = (from: Date | null, to: Date | null): DateRange =>
    ({ preset, from: from ? isoDay(from) : null, to: to ? isoDay(to) : null });
  switch (preset) {
    case 'today': return r(today, today);
    case 'yesterday': return r(addDays(today, -1), addDays(today, -1));
    case '7d': return r(addDays(today, -6), today);
    case '30d': return r(addDays(today, -29), today);
    case '90d': return r(addDays(today, -89), today);
    case 'this_month': return r(new Date(today.getFullYear(), today.getMonth(), 1), today);
    case 'last_month': return r(new Date(today.getFullYear(), today.getMonth() - 1, 1), new Date(today.getFullYear(), today.getMonth(), 0));
    case 'this_year': return r(new Date(today.getFullYear(), 0, 1), today);
    default: return r(null, null);
  }
}

export function customRange(from: string, to: string): DateRange {
  return from <= to ? { preset: 'custom', from, to } : { preset: 'custom', from: to, to: from };
}

/** Number of calendar days in the range (0 for an open range). */
export function rangeDays(r: DateRange): number {
  if (!r.from || !r.to) return 0;
  return Math.round((parseDay(r.to).getTime() - parseDay(r.from).getTime()) / 86_400_000) + 1;
}

/** "Nov 27, 2026" / "Nov 1 – 27, 2026" / "Oct 29 – Nov 27, 2026" / "Dec 1, 2025 – Jan 5, 2026". */
export function rangeSpan(r: DateRange): string {
  if (!r.from || !r.to) return 'Every scan';
  const a = parseDay(r.from), b = parseDay(r.to);
  const md = (d: Date) => d.toLocaleDateString('en-CA', { month: 'short', day: 'numeric' });
  if (r.from === r.to) return `${md(a)}, ${a.getFullYear()}`;
  if (a.getFullYear() !== b.getFullYear()) return `${md(a)}, ${a.getFullYear()} – ${md(b)}, ${b.getFullYear()}`;
  if (a.getMonth() === b.getMonth()) return `${md(a)} – ${b.getDate()}, ${b.getFullYear()}`;
  return `${md(a)} – ${md(b)}, ${b.getFullYear()}`;
}

export function rangeLabel(r: DateRange): string {
  return r.preset === 'custom' ? rangeSpan(r) : PRESET_LABEL[r.preset];
}

/** Lower-case phrase for sentences: "in the last 7 days", "today", "between Nov 1 – 5, 2026", "in total". */
export function rangePhrase(r: DateRange): string {
  switch (r.preset) {
    case 'today': return 'today';
    case 'yesterday': return 'yesterday';
    case 'all': return 'in total';
    case 'custom': return `between ${rangeSpan(r)}`;
    default: return `in ${PRESET_LABEL[r.preset].toLowerCase().replace(/^last/, 'the last')}`;
  }
}

/** Query parameters for the API: date_from / date_to (local days, inclusive) and the browser's UTC offset
 *  in minutes so the server can turn them into exact times. Nothing for an open range. */
export function rangeParams(r: DateRange): Record<string, string | number> {
  if (!r.from || !r.to) return {};
  return { date_from: r.from, date_to: r.to, tz_offset: -new Date().getTimezoneOffset() };
}
