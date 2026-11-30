import { Component, computed, inject, signal } from '@angular/core';
import { AbstractControl, FormControl, FormGroup, ReactiveFormsModule, ValidationErrors } from '@angular/forms';
import { ApiService, toApiError } from '../../core/api.service';
import { ApiUser, AuthService } from '../../core/auth.service';
import { fmtDate, initialsOf, timeAgo } from '../../core/format';
import { emailMessage, formatPhone, messageValidator, nameMessage, newPasswordMessage, phoneMessage } from '../../core/validators';

const optionalPhone = (raw: string) => (raw.trim() ? phoneMessage(raw) : '');

/** My profile for users (/dashboard/profile) and super admins (/super-admin/profile):
 *  account details (PATCH /me) and password (POST /me/password; no current password before one is set). */
@Component({
  selector: 'app-my-profile',
  imports: [ReactiveFormsModule],
  templateUrl: './my-profile.html',
  styleUrl: './my-profile.css',
  host: { style: 'display: contents' },
})
export class MyProfile {
  private readonly api = inject(ApiService);
  private readonly auth = inject(AuthService);

  readonly user = this.auth.user;
  readonly isAdmin = computed(() => this.user()?.role === 'super_admin');
  readonly initials = computed(() => initialsOf(this.user()?.name || this.user()?.email));
  readonly joined = computed(() => fmtDate(this.user()?.createdAt));
  readonly lastSignIn = computed(() => timeAgo(this.user()?.lastLoginAt));

  /* ---------------------------------------------------------------- details */
  readonly details = new FormGroup({
    name: new FormControl(this.user()?.name ?? '', { nonNullable: true, validators: messageValidator(nameMessage) }),
    email: new FormControl(this.user()?.email ?? '', { nonNullable: true, validators: messageValidator(emailMessage) }),
    phone: new FormControl(this.user()?.phone ? formatPhone(this.user()!.phone!) : '', { nonNullable: true, validators: messageValidator(optionalPhone) }),
  });
  readonly detailsSubmitted = signal(false);
  readonly detailsSaving = signal(false);
  readonly detailsSaved = signal('');
  readonly detailsFailed = signal('');
  readonly detailsServer = signal<Record<string, string>>({});

  detailError(name: 'name' | 'email' | 'phone'): string {
    const c = this.details.controls[name];
    const server = this.detailsServer()[name === 'name' ? 'full_name' : name] ?? '';
    return this.detailsSubmitted() || (c.touched && c.value.trim()) ? (c.errors?.['msg'] ?? server) : server;
  }
  onPhoneInput(): void {
    const c = this.details.controls.phone;
    const f = formatPhone(c.value.replace(/[^\d+\s().-]/g, ''));
    if (f !== c.value) c.setValue(f);
  }
  async saveDetails(event: Event): Promise<void> {
    event.preventDefault();
    this.detailsSaved.set('');
    this.detailsFailed.set('');
    this.detailsServer.set({});
    this.detailsSubmitted.set(true);
    this.details.markAllAsTouched();
    const bad = (['name', 'email', 'phone'] as const).find((f) => this.details.controls[f].invalid);
    if (bad) { document.getElementById('p-' + bad)?.focus(); return; }
    const v = this.details.getRawValue();
    this.detailsSaving.set(true);
    try {
      const res = await this.api.patch<{ user: ApiUser; message: string }>('/me', {
        full_name: v.name.trim(), email: v.email.trim().toLowerCase(), phone: v.phone.trim(),
      });
      this.auth.setUser(res.user);
      this.detailsSubmitted.set(false);
      this.detailsSaved.set(res.message);
    } catch (err) {
      const e = toApiError(err);
      if (e.errors.length) this.detailsServer.set(Object.fromEntries(e.errors.map((x) => [x.field, x.message])));
      else this.detailsFailed.set(e.message);
    } finally {
      this.detailsSaving.set(false);
    }
  }

  /* ---------------------------------------------------------------- password */
  readonly showPw = signal(false);
  readonly pwSubmitted = signal(false);
  readonly pwSaving = signal(false);
  readonly pwSaved = signal('');
  readonly pwServer = signal<Record<string, string>>({});
  readonly password = new FormGroup({
    current: new FormControl('', { nonNullable: true }),
    next: new FormControl('', { nonNullable: true, validators: messageValidator(newPasswordMessage) }),
    confirm: new FormControl('', { nonNullable: true }),
  }, { validators: (g: AbstractControl): ValidationErrors | null =>
    g.get('confirm')!.value === g.get('next')!.value ? null : { mismatch: true } });

  pwError(name: 'current' | 'next' | 'confirm'): string {
    const c = this.password.controls[name];
    const server = this.pwServer()[name === 'current' ? 'current_password' : name === 'next' ? 'new_password' : ''] ?? '';
    if (!(this.pwSubmitted() || (c.touched && c.value))) return server;
    if (name === 'current') return this.user()?.hasPassword && !c.value ? 'Enter your current password.' : server;
    if (name === 'confirm') {
      if (!c.value) return 'Enter the new password again.';
      return this.password.errors?.['mismatch'] ? "The passwords don't match." : '';
    }
    if (!c.errors && c.value && c.value === this.password.controls.current.value) return 'Choose a password different from the current one.';
    return c.errors?.['msg'] ?? server;
  }
  async savePassword(event: Event): Promise<void> {
    event.preventDefault();
    this.pwSaved.set('');
    this.pwServer.set({});
    this.pwSubmitted.set(true);
    this.password.markAllAsTouched();
    const bad = (['current', 'next', 'confirm'] as const).find((f) => this.pwError(f));
    if (bad) { document.getElementById('pw-' + bad)?.focus(); return; }
    this.pwSaving.set(true);
    try {
      const v = this.password.getRawValue();
      const hadPassword = !!this.user()?.hasPassword;
      const res = await this.api.post<{ message: string }>('/me/password', { current_password: v.current, new_password: v.next });
      await this.auth.refresh();
      this.password.reset();
      this.pwSubmitted.set(false);
      this.pwSaved.set(hadPassword ? res.message + ' Other devices have been signed out.'
        : 'Your password has been set. Next time you can sign in with your email and password.');
    } catch (err) {
      const e = toApiError(err);
      if (e.errors.length) this.pwServer.set(Object.fromEntries(e.errors.map((x) => [x.field, x.message])));
      else this.pwServer.set({ new_password: e.message });
    } finally {
      this.pwSaving.set(false);
    }
  }
}
