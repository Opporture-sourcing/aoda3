import { Component, DestroyRef, OnInit, computed, inject, signal } from '@angular/core';
import { DecimalPipe } from '@angular/common';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { ApiService, toApiError } from '../../core/api.service';
import { AuthService } from '../../core/auth.service';
import { SCAN_STATUS, fmtDate, fmtDateTime, hostOf, reportFileName, timeAgo } from '../../core/format';
import { DateRange, LIST_PRESETS, presetRange, rangeParams, rangePhrase } from '../../core/date-range';
import { DateRangeFilter } from '../../shared/date-range-filter/date-range-filter';

export interface Issues { total: number; critical: number; serious: number; moderate: number; minor: number; needs_review: number; }
export interface DashboardTotals {
  scans: number; completed: number; in_progress: number; failed: number; reused: number; websites: number; reports: number;
  pages: number; issues: number; critical: number;
}
export interface DashboardWebsite {
  website_url: string; host: string; scans: number; completed: number; fresh: number; reused: number;
  /** newest scan of this website whose report the user can download */
  report_scan_id: string | null;
  last_scan_at: string | null; last_status: string;
  latest: { scan_id: string; completed_at: string | null; scan_level: string; pages_scanned: number; issues: Issues; has_report: boolean } | null;
}
export interface DashboardScan {
  scan_id: string; website_url: string; host: string; scan_level: string; status: string; progress: number;
  started_at: string | null; completed_at: string | null; pages_scanned: number | null; issues: Issues | null; has_report: boolean;
  /** true: an existing report of the website was re-sent instead of a new scan */
  reused: boolean;
}
export interface UserDashboardData { totals: DashboardTotals; websites: DashboardWebsite[]; recent_scans: DashboardScan[]; }

const AUTH_MESSAGES: Record<string, { type: 'success' | 'error'; text: string }> = {
  verified: { type: 'success', text: 'Your email address is verified. Your report is ready in My reports.' },
};
const REFRESH_MS = 5000;
const PDF = 'consolidated_pdf';

/** /dashboard – the signed-in user's overview (GET /me/dashboard): scan totals, the websites they scanned
 *  with the latest result, and their recent scans. Refreshes while a scan is running. */
@Component({
  selector: 'app-user-dashboard',
  imports: [RouterLink, DecimalPipe, DateRangeFilter],
  templateUrl: './user-dashboard.html',
  styleUrl: './user-dashboard.css',
  host: { style: 'display: contents' },
})
export class UserDashboard implements OnInit {
  private readonly api = inject(ApiService);
  private readonly auth = inject(AuthService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private timer: ReturnType<typeof setTimeout> | undefined;

  readonly user = this.auth.user;
  readonly firstName = computed(() => (this.user()?.name || '').trim().split(/\s+/)[0] || '');
  readonly loading = signal(true);
  readonly loadError = signal('');
  readonly data = signal<UserDashboardData | null>(null);
  readonly notice = signal<{ type: 'success' | 'error'; text: string } | null>(null);
  readonly downloading = signal<string | null>(null);
  readonly presets = LIST_PRESETS;
  readonly range = signal<DateRange>(presetRange('all'));
  readonly rangePhrase = computed(() => rangePhrase(this.range()));
  readonly status = SCAN_STATUS;
  readonly fmtDate = fmtDate;
  readonly fmtDateTime = fmtDateTime;
  readonly timeAgo = timeAgo;
  readonly hostOf = hostOf;

  constructor() {
    inject(DestroyRef).onDestroy(() => clearTimeout(this.timer));
  }

  ngOnInit(): void {
    const reason = this.route.snapshot.queryParamMap.get('auth');
    if (reason && AUTH_MESSAGES[reason]) {
      this.notice.set(AUTH_MESSAGES[reason]);
      void this.router.navigate([], { queryParams: {}, replaceUrl: true });   // don't show it again on reload
    }
    void this.load();
  }

  async load(quiet = false): Promise<void> {
    clearTimeout(this.timer);
    if (!quiet) { this.loading.set(true); this.loadError.set(''); }
    try {
      const res = await this.api.get<UserDashboardData>('/me/dashboard', rangeParams(this.range()));
      this.data.set(res);
      this.loadError.set('');
      if (res.totals.in_progress > 0) this.timer = setTimeout(() => void this.load(true), REFRESH_MS);
    } catch (err) {
      if (!quiet) this.loadError.set(toApiError(err).message);
    } finally {
      this.loading.set(false);
    }
  }

  onRange(r: DateRange): void { this.range.set(r); void this.load(); }

  statusOf(s: string): { label: string; css: string } {
    return this.status[s] ?? { label: s, css: 'st-idle' };
  }

  async download(scanId: string, websiteUrl: string): Promise<void> {
    this.downloading.set(scanId);
    try {
      await this.api.download(`/me/reports/${encodeURIComponent(scanId)}/files/${PDF}`, reportFileName(websiteUrl, PDF, 'pdf'));
    } catch (err) {
      this.notice.set({ type: 'error', text: toApiError(err).message });
    } finally {
      this.downloading.set(null);
    }
  }
}
