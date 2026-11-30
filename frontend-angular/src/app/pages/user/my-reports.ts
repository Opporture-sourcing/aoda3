import { Component, OnInit, computed, inject, signal } from '@angular/core';
import { DecimalPipe } from '@angular/common';
import { RouterLink } from '@angular/router';
import { ApiService, toApiError } from '../../core/api.service';
import { fmtDate, fmtDateTime, hostOf, reportFileName } from '../../core/format';
import { DateRange, isoDay, presetRange, rangePhrase } from '../../core/date-range';
import { DateRangeFilter } from '../../shared/date-range-filter/date-range-filter';

export interface ReportFile { id: string; label: string; type: string; group: string; primary?: boolean; }
export interface Report {
  scan_id: string; website_url: string; scan_level: string; subdomains: string[]; completed_at: string | null;
  summary: {
    pages_scanned: number; engines_completed: number; engines_total: number; issue_types: number; wcag_criteria: number;
    issues: { total: number; critical: number; serious: number; moderate: number; minor: number; needs_review: number };
  };
  files: ReportFile[];
}

/** /dashboard/reports – My reports (GET /me/reports): every completed scan this user verified, with summary and downloads. */
@Component({
  selector: 'app-my-reports',
  imports: [RouterLink, DecimalPipe, DateRangeFilter],
  templateUrl: './my-reports.html',
  styleUrl: './my-reports.css',
  host: { style: 'display: contents' },
})
export class MyReports implements OnInit {
  private readonly api = inject(ApiService);
  readonly loading = signal(true);
  readonly loadError = signal('');
  private readonly allReports = signal<Report[]>([]);
  readonly range = signal<DateRange>(presetRange('all'));
  readonly rangePhrase = computed(() => rangePhrase(this.range()));
  /** Reports completed in the chosen range (local calendar days). */
  readonly reports = computed(() => {
    const { from, to } = this.range();
    if (!from || !to) return this.allReports();
    return this.allReports().filter((r) => {
      if (!r.completed_at) return false;
      const day = isoDay(new Date(r.completed_at));
      return day >= from && day <= to;
    });
  });
  readonly expanded = signal<string | null>(null);
  readonly notice = signal<{ type: 'success' | 'error'; text: string } | null>(null);
  readonly downloading = signal<string | null>(null);
  readonly fmtDate = fmtDate;
  readonly fmtDateTime = fmtDateTime;
  readonly hostOf = hostOf;

  readonly totals = computed(() => {
    const r = this.reports();
    const sum = (f: (x: Report) => number) => r.reduce((a, x) => a + f(x), 0);
    return {
      reports: r.length,
      websites: new Set(r.map((x) => hostOf(x.website_url).replace(/^www\./, ''))).size,
      pages: sum((x) => x.summary.pages_scanned),
      issues: sum((x) => x.summary.issues.total),
      critical: sum((x) => x.summary.issues.critical),
    };
  });

  ngOnInit(): void {
    void this.load();
  }

  async load(): Promise<void> {
    this.loading.set(true);
    this.loadError.set('');
    try {
      const res = await this.api.get<{ reports: Report[] }>('/me/reports');
      this.allReports.set(res.reports);
    } catch (err) {
      this.loadError.set(toApiError(err).message);
    } finally {
      this.loading.set(false);
    }
  }

  onRange(r: DateRange): void { this.range.set(r); this.expanded.set(null); }

  toggle(id: string): void { this.expanded.set(this.expanded() === id ? null : id); }

  primaryFile(r: Report): ReportFile | undefined {
    return r.files.find((f) => f.primary) ?? r.files[0];
  }

  async download(r: Report, f: ReportFile): Promise<void> {
    const key = r.scan_id + '/' + f.id;
    this.downloading.set(key);
    try {
      await this.api.download(`/me/reports/${encodeURIComponent(r.scan_id)}/files/${encodeURIComponent(f.id)}`,
                              reportFileName(r.website_url, f.id, f.type));
    } catch (err) {
      this.notice.set({ type: 'error', text: toApiError(err).message });
    } finally {
      this.downloading.set(null);
    }
  }
}
