import { Component, DestroyRef, ElementRef, OnInit, inject, signal, viewChild } from '@angular/core';
import { FormControl, FormGroup, ReactiveFormsModule } from '@angular/forms';
import { ApiService, toApiError } from '../../core/api.service';
import { ApiUser } from '../../core/auth.service';
import { fmtDate, initialsOf, timeAgo } from '../../core/format';
import { DateRange, presetRange, rangeParams } from '../../core/date-range';
import { DateRangeFilter } from '../../shared/date-range-filter/date-range-filter';
import { emailMessage, formatPhone, messageValidator, nameMessage, phoneMessage } from '../../core/validators';

type UserItem = ApiUser & { scans: number };
interface UserList { items: UserItem[]; page: number; page_size: number; total: number;
  totals: { all: number; active: number; pending: number; inactive: number }; }

const PAGE_SIZE = 25;
const optionalPhone = (raw: string) => (raw.trim() ? phoneMessage(raw) : '');

/** Super admin › User management (GET/PATCH/DELETE /admin/users). Only normal users are listed – super admins
 *  are never shown here – and users can't be added (they sign up through the scan wizard). */
@Component({
  selector: 'app-user-management',
  imports: [ReactiveFormsModule, DateRangeFilter],
  templateUrl: './user-management.html',
  host: { style: 'display: contents' },
})
export class UserManagement implements OnInit {
  private readonly api = inject(ApiService);
  private readonly editDialog = viewChild<ElementRef<HTMLDialogElement>>('editDialog');
  private readonly deleteDialog = viewChild<ElementRef<HTMLDialogElement>>('deleteDialog');
  private searchTimer: ReturnType<typeof setTimeout> | null = null;

  readonly search = signal('');
  readonly statusFilter = signal<'all' | 'active' | 'pending' | 'inactive'>('all');
  readonly range = signal<DateRange>(presetRange('all'));
  readonly page = signal(1);
  readonly notice = signal<{ type: 'success' | 'error'; text: string } | null>(null);
  readonly loading = signal(true);
  readonly loadError = signal('');
  readonly list = signal<UserList | null>(null);
  readonly busyId = signal<string | null>(null);
  readonly fmtDate = fmtDate;
  readonly timeAgo = timeAgo;

  constructor() {
    inject(DestroyRef).onDestroy(() => { if (this.searchTimer) clearTimeout(this.searchTimer); });
  }

  ngOnInit(): void { void this.load(); }

  async load(): Promise<void> {
    this.loading.set(true);
    this.loadError.set('');
    try {
      this.list.set(await this.api.get<UserList>('/admin/users', {
        search: this.search().trim(), status: this.statusFilter() === 'all' ? null : this.statusFilter(),
        ...rangeParams(this.range()), page: this.page(), page_size: PAGE_SIZE,
      }));
    } catch (err) {
      this.loadError.set(toApiError(err).message);
    } finally {
      this.loading.set(false);
    }
  }

  onSearch(value: string): void {
    this.search.set(value);
    if (this.searchTimer) clearTimeout(this.searchTimer);
    this.searchTimer = setTimeout(() => { this.page.set(1); void this.load(); }, 300);
  }
  onStatus(value: string): void {
    this.statusFilter.set(value as 'all');
    this.page.set(1);
    void this.load();
  }
  goTo(page: number): void { this.page.set(page); void this.load(); }
  pages(): number { const l = this.list(); return l ? Math.max(1, Math.ceil(l.total / l.page_size)) : 1; }
  onRange(r: DateRange): void { this.range.set(r); this.page.set(1); void this.load(); }
  clearFilters(): void { this.search.set(''); this.statusFilter.set('all'); this.range.set(presetRange('all')); this.page.set(1); void this.load(); }

  statusOf(u: UserItem): { label: string; css: string } {
    return u.status === 'active' ? { label: 'Active', css: 'st-completed' }
      : u.status === 'pending' ? { label: 'Pending', css: 'st-queued' } : { label: 'Inactive', css: 'st-idle' };
  }

  /* ---------------------------------------------------------------- edit dialog */
  readonly editing = signal<UserItem | null>(null);
  readonly submitted = signal(false);
  readonly saving = signal(false);
  readonly formError = signal('');
  readonly serverErrors = signal<Record<string, string>>({});
  readonly form = new FormGroup({
    name: new FormControl('', { nonNullable: true, validators: messageValidator(nameMessage) }),
    email: new FormControl('', { nonNullable: true, validators: messageValidator(emailMessage) }),
    phone: new FormControl('', { nonNullable: true, validators: messageValidator(optionalPhone) }),
    active: new FormControl(true, { nonNullable: true }),
  });

  error(name: 'name' | 'email' | 'phone'): string {
    const c = this.form.controls[name];
    const server = this.serverErrors()[name === 'name' ? 'full_name' : name] ?? '';
    if (!(this.submitted() || (c.touched && c.value.trim()))) return server;
    return c.errors?.['msg'] ?? server;
  }

  onPhoneInput(): void {
    const c = this.form.controls.phone;
    const f = formatPhone(c.value.replace(/[^\d+\s().-]/g, ''));
    if (f !== c.value) c.setValue(f);
  }

  openEdit(u: UserItem): void {
    this.editing.set(u);
    this.submitted.set(false);
    this.formError.set('');
    this.serverErrors.set({});
    this.form.reset({ name: u.full_name, email: u.email, phone: u.phone ? formatPhone(u.phone) : '', active: u.status !== 'inactive' });
    this.editDialog()?.nativeElement.showModal();
  }

  async save(event: Event): Promise<void> {
    event.preventDefault();
    const e = this.editing();
    if (!e) return;
    this.submitted.set(true);
    this.serverErrors.set({});
    this.formError.set('');
    this.form.markAllAsTouched();
    const bad = (['name', 'email', 'phone'] as const).find((f) => this.error(f));
    if (bad) { document.getElementById('u-' + bad)?.focus(); return; }
    const v = this.form.getRawValue();
    // pending users stay pending until they set a password; unticking "Active" deactivates anyone
    const status = !v.active ? 'inactive' : e.status === 'inactive' ? 'active' : undefined;
    this.saving.set(true);
    try {
      const res = await this.api.patch<{ message: string }>(`/admin/users/${e.id}`, {
        full_name: v.name.trim(), email: v.email.trim().toLowerCase(), phone: v.phone.trim(), ...(status ? { status } : {}),
      });
      this.notice.set({ type: 'success', text: res.message });
      this.closeDialog();
      void this.load();
    } catch (err) {
      const x = toApiError(err);
      if (x.errors.length) this.serverErrors.set(Object.fromEntries(x.errors.map((f) => [f.field, f.message])));
      else this.formError.set(x.message);
    } finally {
      this.saving.set(false);
    }
  }

  closeDialog(): void { this.editDialog()?.nativeElement.close(); }

  /* ---------------------------------------------------------------- activate / reset / delete */
  async toggleActive(u: UserItem): Promise<void> {
    const status = u.status === 'inactive' ? 'active' : 'inactive';
    await this.act(u, () => this.api.patch(`/admin/users/${u.id}`, { status }),
      `${u.full_name || u.email} is now ${status === 'active' ? 'active' : 'inactive and can no longer sign in'}.`);
  }

  async sendReset(u: UserItem): Promise<void> {
    await this.act(u, () => this.api.post<{ message: string }>(`/admin/users/${u.id}/send-reset`));
  }

  readonly deleting = signal<UserItem | null>(null);
  readonly initials = initialsOf;
  askDelete(u: UserItem): void {
    this.deleting.set(u);
    this.deleteDialog()?.nativeElement.showModal();
  }
  async confirmDelete(): Promise<void> {
    const u = this.deleting();
    this.deleteDialog()?.nativeElement.close();
    if (u) await this.act(u, () => this.api.delete<{ message: string }>(`/admin/users/${u.id}`));
  }
  cancelDelete(): void { this.deleteDialog()?.nativeElement.close(); }

  /** Run one row action: busy state, success / error notice, reload. */
  private async act(u: UserItem, call: () => Promise<unknown>, message?: string): Promise<void> {
    this.busyId.set(u.id);
    try {
      const res = (await call()) as { message?: string } | null;
      this.notice.set({ type: 'success', text: message ?? res?.message ?? 'Done.' });
      await this.load();
    } catch (err) {
      this.notice.set({ type: 'error', text: toApiError(err).message });
    } finally {
      this.busyId.set(null);
    }
  }
}
