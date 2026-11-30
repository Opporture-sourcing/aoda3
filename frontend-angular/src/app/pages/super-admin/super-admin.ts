import { Component, ElementRef, OnInit, computed, effect, inject, signal, viewChild } from '@angular/core';
import { DecimalPipe } from '@angular/common';
import { RouterLink } from '@angular/router';
import { ApiService, toApiError } from '../../core/api.service';
import { ApiUser } from '../../core/auth.service';
import { SCAN_STATUS, timeAgo } from '../../core/format';
import { DASHBOARD_PRESETS, DateRange, presetRange, rangeDays, rangeLabel, rangeParams, rangePhrase } from '../../core/date-range';
import { DateRangeFilter } from '../../shared/date-range-filter/date-range-filter';

/** The current API only knows 7 / 30 / 90 days; the closest one is sent next to date_from / date_to until the
 *  backend supports any range. */
const LEGACY_DAYS = [7, 30, 90];
const CHART_H = 240;
const M = { top: 16, right: 8, bottom: 28, left: 40 };

/** One scan row as returned by the admin API (_scan_row in backend/routes/admin_routes.py). */
export interface AdminScanRow {
  scan_id: string; website: string; website_url: string; subdomains: string[]; scan_level: string; scan_level_label: string;
  requested_by: string | null; requester_name: string | null; status: string; progress: number; current_stage: string | null;
  pages_scanned: number; issues_total: number | null; reused: boolean; error_message: string | null;
  created_at: string | null; completed_at: string | null;
}
interface Kpi { key: string; label: string; value: number; previous: number; change_pct: number | null; up_is_good: boolean;
  new_in_period?: number; failure_rate_pct?: number; }
interface DashboardData {
  days: number; kpis: Kpi[]; scans_per_day: { date: string; scans: number; failed: number }[];
  status_split: Record<string, number>; issues_by_severity: Record<string, number>;
  engine_health: { engine: string; runs: number; completed: number; success_rate_pct: number | null; avg_duration_s: number | null }[];
  recent_scans: AdminScanRow[]; recent_users: (ApiUser & { scans: number })[];
}


const sum = (xs: number[]) => xs.reduce((a, b) => a + b, 0);
const fmtDay = (iso: string) => new Date(iso + 'T00:00:00').toLocaleDateString('en-CA', { month: 'short', day: 'numeric' });
/** 1,284 / 12.9K – full under 10,000, compact above. */
export const compact = (n: number) => (n < 10000 ? n.toLocaleString('en-CA') : `${(n / 1000).toFixed(1).replace(/\.0$/, '')}K`);
function niceStep(raw: number): number {
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
}
function duration(s: number | null): string {
  if (s === null) return '—';
  if (s < 60) return `${Math.round(s)} s`;
  return `${Math.floor(s / 60)} m ${String(Math.round(s % 60)).padStart(2, '0')} s`;
}

/** Super-admin dashboard (GET /admin/dashboard with the chosen date range). */
@Component({
  selector: 'app-super-admin',
  imports: [DateRangeFilter, RouterLink, DecimalPipe],
  templateUrl: './super-admin.html',
  styleUrl: './super-admin.css',
  host: { style: 'display: contents' },
})
export class SuperAdmin implements OnInit {
  private readonly api = inject(ApiService);
  private readonly chartBox = viewChild<ElementRef<HTMLElement>>('chartBox');

  readonly presets = DASHBOARD_PRESETS;
  readonly range = signal<DateRange>(presetRange('30d'));
  readonly rangeText = computed(() => rangeLabel(this.range()));
  readonly rangePhrase = computed(() => rangePhrase(this.range()));
  readonly showTable = signal(false);
  readonly hovered = signal<number | null>(null);
  readonly chartW = signal(640);
  readonly chartH = CHART_H;
  readonly loading = signal(true);
  readonly loadError = signal('');
  readonly data = signal<DashboardData | null>(null);

  /** Key figures in three groups: scans (with the status split), reports & e-mails, users. */
  readonly groups = computed(() => {
    const d = this.data();
    if (!d) return null;
    const k = (key: string) => d.kpis.find((x) => x.key === key);
    const v = (key: string) => compact(k(key)?.value ?? 0);
    const ch = (key: string) => k(key)?.change_pct ?? null;
    return {
      scans: { total: v('total_scans'), delta: ch('total_scans'),
               failureRate: (k('failed_scans')?.failure_rate_pct ?? 0).toFixed(1) },
      reports: [
        { label: 'Reports generated', value: v('reports_generated'), delta: ch('reports_generated') },
        { label: 'Emails sent', value: v('emails_sent'), delta: ch('emails_sent') },
      ],
      users: { registered: v('registered_users'), newInPeriod: k('registered_users')?.new_in_period ?? 0,
               signedIn: v('users_signed_in'), signedInDelta: ch('users_signed_in') },
    };
  });

  readonly statusSplit = computed(() => {
    const s = this.data()?.status_split ?? {};
    const rows = [
      { key: 'completed', label: 'Completed', n: s['completed'] ?? 0 },
      { key: 'running', label: 'Running', n: (s['running'] ?? 0) + (s['queued'] ?? 0) },
      { key: 'failed', label: 'Failed', n: (s['failed'] ?? 0) + (s['cancelled'] ?? 0) },
    ];
    const total = Math.max(1, sum(rows.map((r) => r.n)));
    return rows.map((r) => ({ ...r, pct: (r.n / total) * 100 }));
  });

  readonly severity = computed(() => {
    const s = this.data()?.issues_by_severity ?? {};
    const rows = [['critical', 'Critical'], ['serious', 'Serious'], ['moderate', 'Moderate'], ['minor', 'Minor']] as const;
    const max = Math.max(1, ...rows.map(([k]) => s[k] ?? 0));
    return rows.map(([key, label]) => ({ key, label, n: s[key] ?? 0, w: Math.round(((s[key] ?? 0) / max) * 100) }));
  });

  readonly scans = computed(() => (this.data()?.recent_scans ?? []).map((s) => ({
    id: s.scan_id, site: s.website, subdomains: s.subdomains, level: s.scan_level, user: s.requested_by || '—',
    status: SCAN_STATUS[s.status]?.label ?? s.status, statusCss: SCAN_STATUS[s.status]?.css ?? 'st-idle',
    issues: s.issues_total, when: timeAgo(s.created_at, '—'),
  })));

  readonly users = computed(() => (this.data()?.recent_users ?? []).map((u) => ({
    id: u.id, name: u.full_name || u.email, email: u.email, scans: u.scans,
    lastSignIn: timeAgo(u.last_login_at), active: u.status !== 'inactive', pending: u.status === 'pending',
  })));

  readonly engines = computed(() => (this.data()?.engine_health ?? []).map((e) => ({
    name: e.engine, success: e.success_rate_pct, avg: duration(e.avg_duration_s), runs: e.runs,
  })));

  /* ---------------------------------------------------------------- scans-per-day column chart */
  private readonly daily = computed(() => this.data()?.scans_per_day ?? []);
  readonly periodTotal = computed(() => sum(this.daily().map((d) => d.scans)));

  readonly chart = computed(() => {
    const data = this.daily();
    const innerW = Math.max(120, this.chartW() - M.left - M.right);
    const innerH = CHART_H - M.top - M.bottom;
    const step = niceStep(Math.max(4, ...data.map((d) => d.scans)) / 4);
    const max = step * 4;
    const band = innerW / Math.max(1, data.length);
    const barW = Math.min(24, Math.max(2, band - 2));          // 2px surface gap when bars touch
    const base = M.top + innerH;
    const labelEvery = Math.ceil(64 / band);
    const bars = data.map((d, i) => {
      const h = (d.scans / max) * innerH;
      const x = M.left + i * band + (band - barW) / 2;
      const y = base - h;
      const r = Math.min(4, barW / 2, h);
      return {
        i, x, y, w: barW, cx: x + barW / 2, band, bandX: M.left + i * band,
        path: h > 0 ? `M${x},${base}V${y + r}Q${x},${y} ${x + r},${y}H${x + barW - r}Q${x + barW},${y} ${x + barW},${y + r}V${base}Z` : '',
        label: fmtDay(d.date), scans: d.scans, failed: d.failed,
        showTick: (data.length - 1 - i) % labelEvery === 0,
      };
    });
    const ticks = [0, 1, 2, 3, 4].map((k) => ({ v: k * step, y: base - (k * step / max) * innerH }));
    return { bars, ticks, base, innerH, left: M.left, right: M.left + innerW, top: M.top };
  });

  readonly tip = computed(() => {
    const i = this.hovered();
    if (i === null) return null;
    const b = this.chart().bars[i];
    if (!b) return null;
    const left = Math.min(Math.max(b.cx, 70), this.chartW() - 70);
    return { ...b, left, top: Math.max(0, b.y - 12) };
  });

  ngOnInit(): void { void this.load(); }

  constructor() {
    // The chart box appears once the data has loaded: follow its width from then on.
    effect((onCleanup) => {
      const el = this.chartBox()?.nativeElement;
      if (!el || typeof ResizeObserver === 'undefined') return;
      const ro = new ResizeObserver(([entry]) => this.chartW.set(Math.round(entry.contentRect.width)));
      ro.observe(el);
      onCleanup(() => ro.disconnect());
    });
  }

  async load(): Promise<void> {
    this.loading.set(true);
    this.loadError.set('');
    try {
      const r = this.range();
      const days = LEGACY_DAYS.find((d) => d >= rangeDays(r)) ?? 90;
      this.data.set(await this.api.get<DashboardData>('/admin/dashboard', { days, ...rangeParams(r) }));
    } catch (err) {
      this.loadError.set(toApiError(err).message);
    } finally {
      this.loading.set(false);
    }
  }

  setRange(r: DateRange): void {
    const cur = this.range();
    if (r.preset === cur.preset && r.from === cur.from && r.to === cur.to) return;
    this.range.set(r);
    this.hovered.set(null);
    void this.load();
  }

  /** Arrow keys move the highlighted day when the chart has focus. */
  onChartKey(e: KeyboardEvent): void {
    const n = this.chart().bars.length;
    const cur = this.hovered() ?? n - 1;
    const next = e.key === 'ArrowLeft' ? cur - 1 : e.key === 'ArrowRight' ? cur + 1
      : e.key === 'Home' ? 0 : e.key === 'End' ? n - 1 : null;
    if (next === null) return;
    e.preventDefault();
    this.hovered.set(Math.max(0, Math.min(n - 1, next)));
  }
}
