import { Component, OnInit, inject, signal } from '@angular/core';
import { FormControl, FormGroup, ReactiveFormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { ApiService } from '../../core/api.service';
import { Topbar } from '../../shared/topbar/topbar';
import { emailMessage, messageValidator } from '../../core/validators';
import { AuthService, toApiError } from '../../core/auth.service';

function passwordMessage(raw: string): string {
  return raw ? '' : 'Enter your password.';
}

/** Messages for ?auth=… when an e-mail link could not be used (backend /auth/verify). */
const LINK_MESSAGES: Record<string, string> = {
  expired: 'This link has expired. Sign in below, or scan your website again to get a new link.',
  invalid: 'This link is not valid. Sign in below, or request a new link.',
  used: 'This link has already been used. Sign in below.',
  inactive: 'This account has been deactivated. Please contact the administrator.',
  session: 'Your session has ended. Please sign in again.',
};

/** One sign-in page for users and super admins (POST /api/auth/login).
 *  The backend decides the role: super admins go to /super-admin, users to /dashboard (My reports). */
@Component({
  selector: 'app-sign-in',
  imports: [ReactiveFormsModule, RouterLink, Topbar],
  templateUrl: './sign-in.html',
  styleUrl: './sign-in.css',
  host: { style: 'display: contents' },
})
export class SignIn implements OnInit {
  private readonly auth = inject(AuthService);
  private readonly api = inject(ApiService);
  private readonly router = inject(Router);
  private readonly route = inject(ActivatedRoute);

  readonly mode = signal<'signin' | 'forgot' | 'sent'>('signin');
  readonly form = new FormGroup({
    email: new FormControl('', { nonNullable: true, validators: messageValidator(emailMessage) }),
    password: new FormControl('', { nonNullable: true, validators: messageValidator(passwordMessage) }),
  });
  readonly submitted = signal(false);
  readonly busy = signal(false);
  readonly showPassword = signal(false);
  readonly failure = signal('');
  readonly status = signal('');

  ngOnInit(): void {
    const reason = this.route.snapshot.queryParamMap.get('auth');
    if (reason && LINK_MESSAGES[reason]) this.failure.set(LINK_MESSAGES[reason]);
  }

  error(name: 'email' | 'password'): string {
    const c = this.form.controls[name];
    if (name === 'password' && this.mode() !== 'signin') return '';
    return this.submitted() || (c.touched && c.value) ? (c.errors?.['msg'] ?? '') : '';
  }

  private focusAlert(): void {
    setTimeout(() => document.getElementById('signin-alert')?.focus());
  }

  async submit(event: Event): Promise<void> {
    event.preventDefault();
    if (this.mode() === 'forgot') return this.sendReset();
    this.failure.set('');
    this.submitted.set(true);
    this.form.markAllAsTouched();
    const firstBad = (['email', 'password'] as const).find((f) => this.form.controls[f].invalid);
    if (firstBad) {
      document.getElementById(firstBad)?.focus();
      this.status.set('The form has errors. Please correct them and try again.');
      return;
    }
    this.busy.set(true);
    try {
      const user = await this.auth.signIn(this.form.controls.email.value.trim(), this.form.controls.password.value);
      this.status.set(`Signed in as ${user.name}.`);
      await this.router.navigateByUrl(this.auth.homeFor(user));
    } catch (err) {
      const e = toApiError(err);
      // 401 wrong e-mail/password, 403 deactivated, 423 locked, 429 too many attempts
      this.failure.set(e.status === 422 ? 'Please check the email address and password.' : e.message);
      this.submitted.set(false);
      this.form.controls.password.reset('');
      this.focusAlert();
    } finally {
      this.busy.set(false);
    }
  }

  showForgot(event: Event): void {
    event.preventDefault();
    this.failure.set('');
    this.submitted.set(false);
    this.mode.set('forgot');
    setTimeout(() => document.getElementById('signin-title')?.focus());
  }

  backToSignIn(): void {
    this.failure.set('');
    this.submitted.set(false);
    this.mode.set('signin');
    setTimeout(() => document.getElementById('signin-title')?.focus());
  }

  private async sendReset(): Promise<void> {
    this.failure.set('');
    this.submitted.set(true);
    const c = this.form.controls.email;
    c.markAsTouched();
    if (c.invalid) {
      document.getElementById('email')?.focus();
      return;
    }
    this.busy.set(true);
    try {
      await this.api.post('/auth/forgot-password', { email: c.value.trim() });
      this.mode.set('sent');
      this.status.set('If an account exists for this email, a password-reset link is on its way.');
      setTimeout(() => document.getElementById('signin-title')?.focus());
    } catch (err) {
      this.failure.set(toApiError(err).message);
      this.focusAlert();
    } finally {
      this.busy.set(false);
    }
  }
}
