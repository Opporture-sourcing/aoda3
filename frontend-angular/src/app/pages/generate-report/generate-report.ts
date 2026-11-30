import { Component, DestroyRef, ElementRef, OnInit, computed, inject, signal, viewChild } from '@angular/core';
import { FormArray, FormControl, FormGroup, ReactiveFormsModule } from '@angular/forms';
import { DecimalPipe } from '@angular/common';
import { Router } from '@angular/router';
import { Topbar } from '../../shared/topbar/topbar';
import { ApiService, toApiError } from '../../core/api.service';
import { AuthService } from '../../core/auth.service';
import { loadRecaptcha } from '../../core/recaptcha';
import { environment } from '../../../environments/environment';
import {
  emailMessage, formatPhone, messageValidator, nameMessage, parseWebsite, phoneMessage, subdomainMessage, websiteMessage,
} from '../../core/validators';

/* Client-approved flow (reference: multisubdomaincode/frontend/js/scan.js):
   Step 1 Website details (main URL, scanning level, subdomains) → Step 2 Human verification (Google reCAPTCHA)
   → POST /scans → Step 3 Scan & report: progress (GET /scans/{id}) → summary → contact details
   (POST /scans/{id}/unlock) → verification e-mail sent → the report is in My reports after verifying. */

type View = 'details' | 'verify' | 'scan' | 'summary' | 'sent' | 'failed';
type RunState = 'pending' | 'running' | 'completed' | 'failed';

interface UiConfig {
  max_pages_per_site: number; max_subdomains: number;
  scan_levels: { id: string; label: string; description: string; recommended: boolean }[];
  default_level: string; engines: { id: string; name: string }[];
  recaptcha: { enabled: boolean; site_key: string; provider: string };
}
interface Issues { total: number; critical: number; serious: number; moderate: number; minor: number; needs_review: number; }
interface ScanStatusView {
  scan_id: string; website_url: string; scan_level: string; subdomains: string[];
  status: 'Started' | 'In Progress' | 'Completed' | 'Failed' | 'Cancelled';
  progress: number; current_stage: string; engines: { id: string; name: string; status: string }[];
  summary?: { pages_scanned: number; engines_completed: number; engines_total: number; issues: Issues; issue_types: number; wcag_criteria: number };
  error_message?: string;
}
interface ActiveScan { scan_id: string; token: string; website_url: string; scan_level: string; subdomains: string[];
  /** true: an existing report of the same website and options was re-used (no new scan) */
  reused?: boolean; }

const DEFAULT_LEVELS = [
  { id: 'A', label: 'Level A', description: 'Essential barriers only', recommended: false },
  { id: 'AA', label: 'Level AA', description: 'AODA / WCAG 2.2 AA standard', recommended: true },
  { id: 'AAA', label: 'Level AAA', description: 'Highest, most thorough', recommended: false },
];
const DEFAULT_ENGINES = ['Sentinel', 'Bastion', 'Polaris', 'Pathfinder', 'Beacon', 'Atlas', 'Insight'];
const POLL_MS = 2500;
const STORAGE_KEY = 'aoda-active-scan';

/** Backend pipeline stages with the progress % at which each one ends (backend/services/scan_manager.py). */
const STAGES = [
  { key: 'queued', label: 'Scan queued', end: 2 },
  { key: 'crawl', label: 'Crawling website pages', end: 10 },
  { key: 'engines', label: 'Testing with every engine', end: 75 },
  { key: 'merge', label: 'Merging duplicates & mapping to WCAG', end: 90 },
  { key: 'report', label: 'Generating the report', end: 100 },
] as const;

const TITLES: Record<View, string> = {
  details: 'Start a website scan', verify: "Verify you're human", scan: 'Scanning your website',
  summary: 'Scan summary', sent: 'Check your inbox', failed: 'The scan could not be completed',
};
const KICKERS: Record<View, string> = {
  details: 'Step 1 of 3 · Website details', verify: 'Step 2 of 3 · Human verification', scan: 'Step 3 of 3 · Scan & report',
  summary: 'Step 3 of 3 · Scan & report', sent: 'Report requested', failed: 'Step 3 of 3 · Scan & report',
};

@Component({
  selector: 'app-generate-report',
  imports: [ReactiveFormsModule, DecimalPipe, Topbar],
  templateUrl: './generate-report.html',
  styleUrl: './generate-report.css',
  host: { style: 'display: contents' },
})
export class GenerateReport implements OnInit {
  private readonly api = inject(ApiService);
  private readonly auth = inject(AuthService);
  private readonly router = inject(Router);
  private readonly destroyRef = inject(DestroyRef);
  private readonly captchaBox = viewChild<ElementRef<HTMLElement>>('captchaBox');
  private pollTimer: ReturnType<typeof setTimeout> | null = null;
  private widgetId: number | null = null;
  private subSeq = 0;
  private destroyed = false;

  /* ---------------------------------------------------------------- configuration (GET /config) */
  readonly config = signal<UiConfig | null>(null);
  readonly levels = computed(() => this.config()?.scan_levels ?? DEFAULT_LEVELS);
  readonly engines = computed(() => this.config()?.engines.map((e) => e.name) ?? DEFAULT_ENGINES);
  readonly maxSubs = computed(() => this.config()?.max_subdomains ?? 5);
  readonly maxPages = computed(() => this.config()?.max_pages_per_site ?? 20);
  /** Site key from environment.ts (falls back to the backend's). No widget when the backend has CAPTCHA turned off. */
  readonly siteKey = computed(() => environment.recaptchaSiteKey || this.config()?.recaptcha.site_key || '');
  readonly captchaRequired = computed(() => !!this.siteKey() && (this.config()?.recaptcha.enabled ?? true));
  readonly steps = [
    { n: 1, label: 'Website details' }, { n: 2, label: 'Verification' }, { n: 3, label: 'Scan & report' },
  ];

  /* ---------------------------------------------------------------- Step 1 form */
  readonly details = new FormGroup({
    website_url: new FormControl('', { nonNullable: true, validators: messageValidator(websiteMessage) }),
    scan_level: new FormControl('AA', { nonNullable: true }),
    subdomains: new FormArray<FormControl<string>>([]),
  });
  /** Stable ids for the subdomain inputs (index i ↔ subIds[i]). */
  readonly subIds: string[] = [];
  /** Errors returned by the backend for Step 1 fields ("website_url", "subdomains.0" …). */
  readonly serverErrors = signal<Record<string, string>>({});

  /* ---------------------------------------------------------------- Step 3 contact form */
  readonly contact = new FormGroup({
    user_name: new FormControl('', { nonNullable: true, validators: messageValidator(nameMessage) }),
    email: new FormControl('', { nonNullable: true, validators: messageValidator(emailMessage) }),
    phone: new FormControl('', { nonNullable: true, validators: messageValidator(phoneMessage) }),
  });

  readonly view = signal<View>('details');
  readonly detailsSubmitted = signal(false);
  readonly contactSubmitted = signal(false);
  readonly captchaToken = signal('');
  readonly captchaError = signal('');
  readonly captchaLoading = signal(false);
  readonly starting = signal(false);
  /** "Always run a fresh scan": otherwise the latest report of the same website and options is re-sent. */
  readonly forceRescan = signal(false);
  readonly sending = signal(false);
  readonly status = signal('');
  readonly alert = signal<{ type: 'success' | 'error'; text: string } | null>(null);
  readonly scanData = signal<{ website_url: string; scan_level: string; subdomains: string[] } | null>(null);
  readonly active = signal<ActiveScan | null>(null);
  readonly scanStatus = signal<ScanStatusView | null>(null);
  readonly sentTo = signal('');
  readonly sentMessage = signal('');
  readonly expiresHours = signal(24);

  readonly title = computed(() => TITLES[this.view()]);
  readonly kicker = computed(() => KICKERS[this.view()]);
  readonly currentStep = computed(() => (this.view() === 'details' ? 1 : this.view() === 'verify' ? 2 : 3));
  readonly levelLabel = computed(() => this.levels().find((l) => l.id === this.scanData()?.scan_level)?.label ?? '');
  readonly target = computed(() => {
    const d = this.scanData();
    if (!d) return '';
    const n = d.subdomains.length;
    return `${d.website_url}${n ? ` + ${n} subdomain${n > 1 ? 's' : ''}` : ''} · ${this.levelLabel()}`;
  });

  /* ---------------------------------------------------------------- live progress */
  readonly progress = computed(() => Math.max(0, Math.min(100, this.scanStatus()?.progress ?? 0)));
  readonly pct = computed(() => Math.round(this.progress()));
  readonly stageIndex = computed(() => {
    if (this.scanStatus()?.status === 'Completed') return STAGES.length;
    const i = STAGES.findIndex((s) => this.progress() < s.end);
    return i === -1 ? STAGES.length - 1 : i;
  });
  readonly stages = computed(() => STAGES.map((s, i) => ({
    ...s, state: (i < this.stageIndex() ? 'completed' : i === this.stageIndex() ? 'running' : 'pending') as RunState,
  })));
  readonly currentStage = computed(() => this.scanStatus()?.current_stage || 'Starting the scan');
  readonly engineStates = computed(() => (this.scanStatus()?.engines ?? this.engines().map((name) => ({ id: name, name, status: 'pending' })))
    .map((e) => {
      const state: RunState = e.status === 'completed' ? 'completed' : e.status === 'running' ? 'running'
        : e.status === 'failed' || e.status === 'skipped' ? 'failed' : 'pending';
      const label = { completed: 'Completed', running: 'Running…', failed: e.status === 'skipped' ? 'Skipped' : 'Failed', pending: 'Waiting' }[state];
      return { name: e.name, state, label };
    }));

  /* ---------------------------------------------------------------- summary */
  readonly summary = computed(() => this.scanStatus()?.summary ?? null);
  readonly severities = computed(() => {
    const i = this.summary()?.issues;
    if (!i) return [];
    const rows = [['critical', 'Critical', i.critical], ['serious', 'Serious', i.serious],
                  ['moderate', 'Moderate', i.moderate], ['minor', 'Minor', i.minor]] as const;
    const max = Math.max(1, ...rows.map((r) => r[2]));
    return rows.map(([key, label, n]) => ({ key, label, n, w: Math.round((n / max) * 100) }));
  });

  constructor() {
    this.destroyRef.onDestroy(() => { this.destroyed = true; this.stopPolling(); });
  }

  ngOnInit(): void {
    void this.loadConfig();
    void this.auth.ready().then((u) => {                 // signed in: the contact form is pre-filled
      if (u) this.contact.patchValue({ user_name: u.name || '', email: u.email, phone: u.phone ? formatPhone(u.phone) : '' });
    });
    this.resumeActiveScan();
  }

  private async loadConfig(): Promise<void> {
    try {
      const cfg = await this.api.get<UiConfig>('/config');
      this.config.set(cfg);
      if (!this.details.controls.website_url.value && cfg.default_level) this.details.controls.scan_level.setValue(cfg.default_level);
    } catch { /* defaults are used; the scan request itself reports any server problem */ }
  }

  /* ================================================================ Step 1: website details */
  get subs(): FormArray<FormControl<string>> { return this.details.controls.subdomains; }

  urlError(): string {
    const c = this.details.controls.website_url;
    const local = this.detailsSubmitted() || (c.touched && c.value.trim()) ? (c.errors?.['msg'] ?? '') : '';
    return local || this.serverErrors()['website_url'] || '';
  }

  /** Error of subdomain row i: belongs to the main domain, not the main site itself, no duplicates. */
  subError(i: number): string {
    const c = this.subs.at(i);
    if (!c.value.trim() || !(c.touched || this.detailsSubmitted())) return '';
    if (this.details.controls.website_url.invalid) return '';
    const others = this.subs.controls.slice(0, i).map((o) => parseWebsite(o.value).host).filter((h): h is string => !!h);
    return subdomainMessage(c.value, this.details.controls.website_url.value, others) || this.serverErrors()['subdomains.' + i] || '';
  }

  clearServerError(key: string): void {
    if (this.serverErrors()[key]) { const e = { ...this.serverErrors() }; delete e[key]; this.serverErrors.set(e); }
  }

  addSub(): void {
    if (this.subs.length >= this.maxSubs()) return;
    this.subs.push(new FormControl('', { nonNullable: true }));
    const id = `subdomain-${this.subSeq++}`;
    this.subIds.push(id);
    setTimeout(() => document.getElementById(id)?.focus());
  }

  removeSub(i: number): void {
    this.subs.removeAt(i);
    this.subIds.splice(i, 1);
    this.serverErrors.set({});
    this.status.set(`Subdomain ${i + 1} removed.`);
    setTimeout(() => {
      const next = this.subIds[Math.min(i, this.subIds.length - 1)];
      document.getElementById(next ?? 'add-sub')?.focus();
    });
  }

  submitDetails(event: Event): void {
    event.preventDefault();
    this.alert.set(null);
    this.serverErrors.set({});
    this.detailsSubmitted.set(true);
    this.details.markAllAsTouched();
    for (let i = this.subs.length - 1; i >= 0; i--) {                  // drop empty subdomain rows
      if (!this.subs.at(i).value.trim()) { this.subs.removeAt(i); this.subIds.splice(i, 1); }
    }
    const firstBad = this.details.controls.website_url.invalid ? 'website_url' : this.subIds.find((_, i) => this.subError(i));
    if (firstBad) {
      setTimeout(() => document.getElementById(firstBad)?.focus());
      this.status.set('The form has errors. Please correct them and try again.');
      return;
    }
    const raw = this.details.controls.website_url.value.trim();
    this.scanData.set({
      website_url: /^https?:\/\//i.test(raw) ? raw : 'https://' + raw,
      scan_level: this.details.controls.scan_level.value,
      subdomains: this.subs.controls.map((c) => parseWebsite(c.value).host!),
    });
    this.captchaToken.set('');
    this.captchaError.set('');
    this.show('verify');
    if (this.captchaRequired()) setTimeout(() => void this.renderCaptcha());
  }

  /* ================================================================ Step 2: human verification */
  private async renderCaptcha(): Promise<void> {
    const box = this.captchaBox()?.nativeElement;
    if (!box) return;
    this.captchaLoading.set(true);
    try {
      const grecaptcha = await loadRecaptcha();
      if (this.destroyed || this.view() !== 'verify') return;
      box.innerHTML = '';
      const holder = document.createElement('div');
      box.append(holder);
      this.widgetId = grecaptcha.render(holder, {
        sitekey: this.siteKey(),
        callback: (token: string) => { this.captchaToken.set(token); this.captchaError.set(''); this.status.set('Verified – you can start the scan.'); },
        'expired-callback': () => { this.captchaToken.set(''); this.captchaError.set('The verification expired. Please tick the box again.'); },
        'error-callback': () => { this.captchaToken.set(''); this.captchaError.set('The verification could not be loaded. Please check your connection and try again.'); },
      });
    } catch {
      this.captchaError.set('Google reCAPTCHA could not be loaded. Please check your connection or disable ad blockers, then try again.');
    } finally {
      this.captchaLoading.set(false);
    }
  }

  private resetCaptcha(): void {
    this.captchaToken.set('');
    const g = (window as unknown as { grecaptcha?: { reset(id?: number): void } }).grecaptcha;
    if (g && this.widgetId !== null) { try { g.reset(this.widgetId); } catch { /* widget gone */ } }
  }

  backToDetails(): void { this.show('details'); }

  async startScan(): Promise<void> {
    if (this.captchaRequired() && !this.captchaToken()) {
      this.captchaError.set("Please confirm you're not a robot.");
      return;
    }
    const d = this.scanData();
    if (!d) return;
    this.alert.set(null);
    this.starting.set(true);
    try {
      const res = await this.api.post<{ scan_id: string; access_token: string; status: string; message: string; reused?: boolean;
        website_url: string; scan_level: string; subdomains: string[] }>('/scans', {
        website_url: d.website_url, scan_level: d.scan_level, subdomains: d.subdomains, captcha_token: this.captchaToken(),
        force_rescan: this.forceRescan(),
      });
      const active: ActiveScan = { scan_id: res.scan_id, token: res.access_token, website_url: res.website_url || d.website_url,
                                   scan_level: res.scan_level || d.scan_level, subdomains: res.subdomains ?? d.subdomains,
                                   reused: !!res.reused };
      this.startPolling(active);
    } catch (err) {
      const e = toApiError(err);
      this.resetCaptcha();
      if (e.field('captcha')) {
        this.captchaError.set(e.field('captcha'));
      } else if (e.status === 422 && e.errors.length) {               // URL / subdomain refused by the server
        this.serverErrors.set(Object.fromEntries(e.errors.map((x) => [x.field, x.message])));
        this.show('details');
        const first = e.errors[0].field;
        setTimeout(() => document.getElementById(first === 'website_url' ? 'website_url'
          : this.subIds[Number(first.split('.')[1])] ?? 'website_url')?.focus(), 50);
      } else {
        this.alert.set({ type: 'error', text: e.message });
      }
    } finally {
      this.starting.set(false);
    }
  }

  /* ================================================================ Step 3: scan & report */
  private startPolling(active: ActiveScan): void {
    this.active.set(active);
    this.scanData.set({ website_url: active.website_url, scan_level: active.scan_level, subdomains: active.subdomains });
    try { sessionStorage.setItem(STORAGE_KEY, JSON.stringify(active)); } catch { /* storage unavailable */ }
    this.scanStatus.set(null);
    this.show('scan');
    void this.poll();
  }

  /** A scan still running in this tab (e.g. after a page reload) continues where it was. */
  private resumeActiveScan(): void {
    try {
      const raw = sessionStorage.getItem(STORAGE_KEY);
      if (raw) this.startPolling(JSON.parse(raw) as ActiveScan);
    } catch { /* ignore */ }
  }

  private async poll(): Promise<void> {
    const a = this.active();
    if (!a || this.destroyed) return;
    try {
      const s = await this.api.get<ScanStatusView>(`/scans/${encodeURIComponent(a.scan_id)}`, undefined, { 'X-Scan-Token': a.token });
      if (this.active()?.scan_id !== a.scan_id) return;
      const stageChanged = s.current_stage !== this.scanStatus()?.current_stage;
      this.scanStatus.set(s);
      if (stageChanged && this.view() === 'scan') this.status.set(s.current_stage);
      if (s.status === 'Completed') { this.show('summary'); return; }
      if (s.status === 'Failed' || s.status === 'Cancelled') {
        this.forgetActive();
        this.alert.set({ type: 'error', text: s.error_message || 'The scan failed.' });
        this.show('failed');
        return;
      }
    } catch (err) {
      const e = toApiError(err);
      if (e.status === 404) {                                     // scan gone (deleted) or link no longer valid
        this.forgetActive();
        this.alert.set({ type: 'error', text: 'This scan is no longer available. Please start a new scan.' });
        this.show('failed');
        return;
      }
      // network hiccup: keep polling
    }
    this.pollTimer = setTimeout(() => void this.poll(), POLL_MS);
  }

  contactError(name: 'user_name' | 'email' | 'phone'): string {
    const c = this.contact.controls[name];
    return this.contactSubmitted() || (c.touched && c.value.trim()) ? (c.errors?.['msg'] ?? '') : '';
  }

  onPhoneInput(): void {
    const c = this.contact.controls.phone;
    const formatted = formatPhone(c.value.replace(/[^\d+\s().-]/g, ''));
    if (formatted !== c.value) c.setValue(formatted);
  }

  async submitContact(event?: Event): Promise<void> {
    event?.preventDefault();
    const a = this.active();
    if (!a) return;
    this.contactSubmitted.set(true);
    this.contact.markAllAsTouched();
    const firstBad = (['user_name', 'email', 'phone'] as const).find((f) => this.contact.controls[f].invalid);
    if (firstBad) {
      document.getElementById(firstBad)?.focus();
      this.status.set('The form has errors. Please correct them and try again.');
      return;
    }
    this.alert.set(null);
    this.sending.set(true);
    const v = this.contact.getRawValue();
    try {
      const res = await this.api.post<{ verified?: boolean; message?: string; expires_in_hours?: number }>(
        `/scans/${encodeURIComponent(a.scan_id)}/unlock`,
        { user_name: v.user_name.trim(), email: v.email.trim(), phone: v.phone.trim() }, { 'X-Scan-Token': a.token });
      if (res.verified) {                                        // already signed in with this e-mail
        this.forgetActive();
        await this.router.navigate(['/dashboard'], { queryParams: { auth: 'verified' } });
        return;
      }
      this.sentTo.set(v.email.trim());
      this.sentMessage.set(res.message ?? '');
      this.expiresHours.set(res.expires_in_hours ?? 24);
      if (this.view() === 'sent') {
        this.alert.set({ type: 'success', text: 'The verification email has been sent again.' });
        this.status.set('The verification email has been sent again.');
      } else {
        this.show('sent');
      }
    } catch (err) {
      const e = toApiError(err);
      const fieldErr = e.errors.find((x) => ['user_name', 'email', 'phone'].includes(x.field));
      this.alert.set({ type: 'error', text: fieldErr ? fieldErr.message : e.message });
    } finally {
      this.sending.set(false);
    }
  }

  resend(): void { void this.submitContact(); }

  newScan(): void {
    this.stopPolling();
    this.forgetActive();
    this.details.reset({ website_url: '', scan_level: this.config()?.default_level || 'AA' });
    this.subs.clear();
    this.subIds.length = 0;
    this.serverErrors.set({});
    this.forceRescan.set(false);
    this.detailsSubmitted.set(false);
    this.contactSubmitted.set(false);
    this.scanData.set(null);
    this.scanStatus.set(null);
    this.active.set(null);
    this.alert.set(null);
    this.captchaToken.set('');
    this.captchaError.set('');
    this.show('details');
  }

  /** An existing report was re-used: back to Step 2 with "Always run a fresh scan" ticked. */
  runFreshScan(): void {
    this.stopPolling();
    this.forgetActive();
    this.forceRescan.set(true);
    this.retry();
  }

  /** Back to Step 2 with the same details (after a failed scan). */
  retry(): void {
    if (!this.scanData()) { this.newScan(); return; }
    this.captchaToken.set('');
    this.captchaError.set('');
    this.show('verify');
    if (this.captchaRequired()) setTimeout(() => void this.renderCaptcha());
  }

  /* ---------------------------------------------------------------- helpers */
  stepState(n: number): 'done' | 'current' | 'todo' {
    const cur = this.currentStep();
    const allDone = this.view() === 'summary' || this.view() === 'sent';
    if (n < cur || (allDone && n === 3)) return 'done';
    return n === cur ? 'current' : 'todo';
  }

  private show(view: View): void {
    if (view !== 'sent' && view !== 'failed') this.alert.set(null);
    this.view.set(view);
    this.status.set(TITLES[view]);
    setTimeout(() => document.getElementById('wizard-title')?.focus());
  }

  private forgetActive(): void {
    this.stopPolling();
    try { sessionStorage.removeItem(STORAGE_KEY); } catch { /* ignore */ }
  }

  private stopPolling(): void {
    if (this.pollTimer) clearTimeout(this.pollTimer);
    this.pollTimer = null;
  }
}
