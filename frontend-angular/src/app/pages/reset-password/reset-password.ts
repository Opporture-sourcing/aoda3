import { Component, inject, signal } from '@angular/core';
import { AbstractControl, FormControl, FormGroup, ReactiveFormsModule, ValidationErrors } from '@angular/forms';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { Topbar } from '../../shared/topbar/topbar';
import { ApiService, toApiError } from '../../core/api.service';
import { messageValidator, newPasswordMessage } from '../../core/validators';

/** Choose a new password from the e-mailed link (POST /auth/reset-password with the token from the URL). */
@Component({
  selector: 'app-reset-password',
  imports: [ReactiveFormsModule, RouterLink, Topbar],
  host: { style: 'display: contents' },
  styleUrl: '../sign-in/sign-in.css',
  template: `
    <app-topbar skipLabel="Skip to the password form" [showAccount]="false" />
    <div class="layout">
      <section class="hero" aria-labelledby="hero-title">
        <p class="pill"><span class="pill-dot" aria-hidden="true"></span>AODA Shield · Accessibility Auditing</p>
        <h1 id="hero-title">Choose a <span class="grad">new password</span>.</h1>
        <p class="lead">After saving it, sign in with your email address and the new password.</p>
      </section>
      <main id="main" class="card-zone" tabindex="-1">
        <div class="card">
          <div class="card-head">
            <span class="card-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/></svg></span>
            <div><p class="kicker">{{ invite ? 'Welcome' : 'Password reset' }}</p><h2 id="reset-title" tabindex="-1">{{ done() ? 'Password saved' : 'Set your password' }}</h2></div>
          </div>

          @if (!token) {
            <div class="alert alert-error" role="alert">This link is not valid. Please request a new password-reset link.</div>
            <a class="btn btn-primary" routerLink="/sign-in"><span class="btn-label">Back to sign in</span></a>
          } @else if (done()) {
            <div class="alert alert-success" role="status">{{ done() }}</div>
            <a class="btn btn-primary" routerLink="/sign-in"><span class="btn-label">Sign in</span></a>
          } @else {
            @if (failure()) { <div class="alert alert-error" id="reset-alert" tabindex="-1" role="alert">{{ failure() }}</div> }
            <form novalidate aria-labelledby="reset-title" [formGroup]="form" (submit)="submit($event)">
              <div class="field">
                <label for="new-password">New password <span class="req" aria-hidden="true">*</span></label>
                <div class="input-wrap">
                  <svg class="input-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/></svg>
                  <input id="new-password" [type]="show() ? 'text' : 'password'" formControlName="next" autocomplete="new-password" class="has-toggle"
                         aria-describedby="new-password-hint new-password-error" [attr.aria-invalid]="error('next') ? 'true' : null">
                  <button type="button" class="pw-toggle" [attr.aria-pressed]="show()" aria-label="Show passwords" (click)="show.set(!show())">
                    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12s4-6 9-6 9 6 9 6-4 6-9 6-9-6-9-6Z"/><circle cx="12" cy="12" r="3"/></svg>
                  </button>
                </div>
                <p class="hint" id="new-password-hint">At least 8 characters, with a letter and a number.</p>
                <p class="field-error" id="new-password-error">{{ error('next') }}</p>
              </div>
              <div class="field">
                <label for="confirm-password">Confirm new password <span class="req" aria-hidden="true">*</span></label>
                <div class="input-wrap">
                  <svg class="input-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/></svg>
                  <input id="confirm-password" [type]="show() ? 'text' : 'password'" formControlName="confirm" autocomplete="new-password"
                         aria-describedby="confirm-password-error" [attr.aria-invalid]="error('confirm') ? 'true' : null">
                </div>
                <p class="field-error" id="confirm-password-error">{{ error('confirm') }}</p>
              </div>
              <button type="submit" class="btn btn-primary" [class.is-busy]="busy()" [disabled]="busy()">
                @if (busy()) { <span class="spinner" aria-hidden="true"></span><span>Saving…</span> } @else { <span class="btn-label">Save password</span> }
              </button>
            </form>
            <p class="fine-print"><a routerLink="/sign-in">Back to sign in</a></p>
          }
        </div>
      </main>
    </div>
  `,
})
export class ResetPassword {
  private readonly api = inject(ApiService);
  private readonly route = inject(ActivatedRoute);

  readonly token = this.route.snapshot.queryParamMap.get('token') ?? '';
  readonly invite = this.route.snapshot.queryParamMap.get('invite') === '1';
  readonly show = signal(false);
  readonly busy = signal(false);
  readonly submitted = signal(false);
  readonly failure = signal('');
  readonly done = signal('');
  readonly form = new FormGroup({
    next: new FormControl('', { nonNullable: true, validators: messageValidator(newPasswordMessage) }),
    confirm: new FormControl('', { nonNullable: true }),
  }, { validators: (g: AbstractControl): ValidationErrors | null =>
    g.get('confirm')!.value === g.get('next')!.value ? null : { mismatch: true } });

  error(name: 'next' | 'confirm'): string {
    const c = this.form.controls[name];
    if (!(this.submitted() || (c.touched && c.value))) return '';
    if (name === 'confirm') return !c.value ? 'Enter the new password again.' : this.form.errors?.['mismatch'] ? "The passwords don't match." : '';
    return c.errors?.['msg'] ?? '';
  }

  async submit(event: Event): Promise<void> {
    event.preventDefault();
    this.failure.set('');
    this.submitted.set(true);
    this.form.markAllAsTouched();
    const bad = (['next', 'confirm'] as const).find((f) => this.error(f));
    if (bad) { document.getElementById(bad === 'next' ? 'new-password' : 'confirm-password')?.focus(); return; }
    this.busy.set(true);
    try {
      const res = await this.api.post<{ message: string }>('/auth/reset-password', { token: this.token, new_password: this.form.controls.next.value });
      this.done.set(res.message);
      setTimeout(() => document.getElementById('reset-title')?.focus());
    } catch (err) {
      const e = toApiError(err);
      this.failure.set(e.field('new_password') || e.message);
      setTimeout(() => document.getElementById('reset-alert')?.focus());
    } finally {
      this.busy.set(false);
    }
  }
}
