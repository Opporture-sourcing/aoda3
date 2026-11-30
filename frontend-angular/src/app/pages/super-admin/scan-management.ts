import { Component, DestroyRef, ElementRef, OnInit, inject, signal, viewChild } from '@angular/core';
import { DecimalPipe } from '@angular/common';
import { ApiService, toApiError } from '../../core/api.service';
import { SCAN_STATUS, fmtDateTime, reportFileName, timeAgo } from '../../core/format';
import { AdminScanRow } from './super-admin';
import { DateRange, presetRange, rangeParams } from '../../core/date-range';
import { DateRangeFilter } from '../../shared/date-range-filter/date-range-filter';

/** List rows also carry how often the website was scanned (all users, fresh scans and re-sent reports). */
interface ScanListRow extends AdminScanRow { website_scans: number; website_requesters: number; }
interface ScanList { items: ScanListRow[]; page: number; page_size: number; total: number;
  totals: { all: number; completed: number; active: number; failed: number; cancelled: number }; }
interface ScanDetail extends AdminScanRow {
  engines_completed: number; engines_total: number; issue_types: number; wcag_criteria: number; email_status: string | null;
  issues: { total: number; critical: number; serious: number; moderate: number; minor: number; needs_review: number };
  subdomain_details: { host: string; status: string; pages_scanned: number; error_message: string | null }[];
  engines: { name: string; status: string; pages_scanned: number; issue_count: number; duration_s: number | null; error_message: string | null }[];
  files: { id: string; label: string; type: string; primary?: boolean }[];
  contacts: { email: string; name: string | null; phone: string | null; requested_at: string | null; verified_at: string | null }[];
  top_issues: { id: number; title: string; severity: string; wcag: string[]; instances: number; pages: number }[];
  reused_from: string | null; started_at: string | null;
}

const PAGE_SIZE = 25;
const REFRESH_MS = 5000;

/** Super admin › Scan management (GET /admin/scans, details, cancel, rescan, delete, file downloads). */
@Component({
  selector: 'app-scan-management',
  imports: [DecimalPipe, DateRangeFilter],
  templateUrl: './scan-management.html',
  host: { style: 'display: contents' },
})
export class ScanManagement implements OnInit {
  private readonly api = inject(ApiService);
  private readonly deleteDialog = viewChild<ElementRef<HTMLDialogElement>>('deleteDialog');
  private searchTimer: ReturnType<typeof setTimeout> | null = null;
  private refreshTimer: ReturnType<typeof setTimeout> | null = null;

  readonly statuses = [
    { id: 'completed', label: 'Completed' }, { id: 'active', label: 'Running or queued' },
    { id: 'failed', label: 'Failed' }, { id: 'cancelled', label: 'Cancelled' },
  ];
  readonly search = signal('');
  readonly statusFilter = signal('all');
  readonly levelFilter = signal<'all' | 'A' | 'AA' | 'AAA'>('all');
  readonly range = signal<DateRange>(presetRange('all'));
  readonly page = signal(1);
  readonly list = signal<ScanList | null>(null);
  readonly loading = signal(true);
  readonly loadError = signal('');
  readonly expanded = signal<string | null>(null);
  readonly detail = signal<ScanDetail | null>(null);
  readonly detailLoading = signal(false);
  readonly notice = signal<{ type: 'success' | 'error'; text: string } | null>(null);
  readonly busyId = signal<string | null>(null);
  readonly STATUS = SCAN_STATUS;
  readonly timeAgo = timeAgo;
  readonly fmtDateTime = fmtDateTime;

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      if (this.searchTimer) clearTimeout(this.searchTimer);
      if (this.refreshTimer) clearTimeout(this.refreshTimer);
    });
  }

  ngOnInit(): void { void this.load(); }

  async load(quiet = false): Promise<void> {
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    if (!quiet) { this.loading.set(true); this.loadError.set(''); }
    try {
      const res = await this.api.get<ScanList>('/admin/scans', {
        search: this.search().trim(), status: this.statusFilter() === 'all' ? null : this.statusFilter(),
        level: this.levelFilter() === 'all' ? null : this.levelFilter(), ...rangeParams(this.range()),
        page: this.page(), page_size: PAGE_SIZE,
      });
      this.list.set(res);
      if (this.expanded() && res.items.some((s) => s.scan_id === this.expanded() && ['queued', 'running'].includes(s.status))) {
        void this.loadDetail(this.expanded()!, true);
      }
      // keep the list fresh while scans are running
      if (res.items.some((s) => s.status === 'queued' || s.status === 'running')) {
        this.refreshTimer = setTimeout(() => void this.load(true), REFRESH_MS);
      }
    } catch (err) {
      if (!quiet) this.loadError.set(toApiError(err).message);
    } finally {
      if (!quiet) this.loading.set(false);
    }
  }

  onSearch(value: string): void {
    this.search.set(value);
    if (this.searchTimer) clearTimeout(this.searchTimer);
    this.searchTimer = setTimeout(() => { this.page.set(1); void this.load(); }, 300);
  }
  onFilter(kind: 'status' | 'level', value: string): void {
    if (kind === 'status') this.statusFilter.set(value); else this.levelFilter.set(value as 'all');
    this.page.set(1);
    void this.load();
  }
  onRange(r: DateRange): void { this.range.set(r); this.page.set(1); void this.load(); }
  goTo(page: number): void { this.page.set(page); void this.load(); }
  pages(): number { const l = this.list(); return l ? Math.max(1, Math.ceil(l.total / l.page_size)) : 1; }
  clearFilters(): void { this.search.set(''); this.statusFilter.set('all'); this.levelFilter.set('all'); this.range.set(presetRange('all')); this.page.set(1); void this.load(); }

  isActive(s: AdminScanRow): boolean { return s.status === 'queued' || s.status === 'running'; }

  async toggle(id: string): Promise<void> {
    if (this.expanded() === id) { this.expanded.set(null); return; }
    this.expanded.set(id);
    this.detail.set(null);
    await this.loadDetail(id);
  }

  private async loadDetail(id: string, quiet = false): Promise<void> {
    if (!quiet) this.detailLoading.set(true);
    try {
      const d = await this.api.get<ScanDetail>(`/admin/scans/${encodeURIComponent(id)}`);
      if (this.expanded() === id) this.detail.set(d);
    } catch (err) {
      if (!quiet) this.notice.set({ type: 'error', text: toApiError(err).message });
    } finally {
      if (!quiet) this.detailLoading.set(false);
    }
  }

  async download(s: AdminScanRow, fileId = 'consolidated_pdf', type = 'pdf'): Promise<void> {
    this.busyId.set(s.scan_id + '/' + fileId);
    try {
      await this.api.download(`/admin/scans/${encodeURIComponent(s.scan_id)}/files/${encodeURIComponent(fileId)}`,
                              reportFileName(s.website_url, fileId, type));
    } catch (err) {
      this.notice.set({ type: 'error', text: toApiError(err).message });
    } finally {
      this.busyId.set(null);
    }
  }

  rescan(s: AdminScanRow): Promise<void> {
    return this.act(s, () => this.api.post<{ message: string }>(`/admin/scans/${encodeURIComponent(s.scan_id)}/rescan`));
  }
  cancel(s: AdminScanRow): Promise<void> {
    return this.act(s, () => this.api.post<{ message: string }>(`/admin/scans/${encodeURIComponent(s.scan_id)}/cancel`));
  }

  readonly deleting = signal<AdminScanRow | null>(null);
  askDelete(s: AdminScanRow): void { this.deleting.set(s); this.deleteDialog()?.nativeElement.showModal(); }
  async confirmDelete(): Promise<void> {
    const s = this.deleting();
    this.deleteDialog()?.nativeElement.close();
    if (s) {
      if (this.expanded() === s.scan_id) this.expanded.set(null);
      await this.act(s, () => this.api.delete<{ message: string }>(`/admin/scans/${encodeURIComponent(s.scan_id)}`));
    }
  }
  cancelDelete(): void { this.deleteDialog()?.nativeElement.close(); }

  private async act(s: AdminScanRow, call: () => Promise<{ message?: string }>): Promise<void> {
    this.busyId.set(s.scan_id);
    try {
      const res = await call();
      this.notice.set({ type: 'success', text: res?.message ?? 'Done.' });
      await this.load();
    } catch (err) {
      this.notice.set({ type: 'error', text: toApiError(err).message });
    } finally {
      this.busyId.set(null);
    }
  }
}
