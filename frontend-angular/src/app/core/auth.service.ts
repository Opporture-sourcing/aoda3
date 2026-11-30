import { Injectable, computed, inject, signal } from '@angular/core';
import { ApiService } from './api.service';

export { ApiError, toApiError } from './api.service';

export type Role = 'super_admin' | 'user';
export interface SessionUser {
  id: string; name: string; email: string; phone: string | null; role: Role;
  status: string; hasPassword: boolean; lastLoginAt: string | null; createdAt: string | null;
}

/** User as returned by the backend (user_view in backend/routes/deps.py). */
export interface ApiUser {
  id: string; full_name: string; email: string; phone: string | null; role: Role; status: string;
  has_password: boolean; email_verified: boolean; last_login_at: string | null; created_at: string | null;
}

export function toSessionUser(u: ApiUser): SessionUser {
  return { id: u.id, name: u.full_name, email: u.email, phone: u.phone, role: u.role, status: u.status,
           hasPassword: u.has_password, lastLoginAt: u.last_login_at, createdAt: u.created_at };
}

/**
 * Sign-in state. The session itself is an HttpOnly cookie set by the backend (POST /auth/login or the
 * e-mail verification link); the browser never sees the token. On start-up GET /me tells us who is signed in.
 */
@Injectable({ providedIn: 'root' })
export class AuthService {
  private readonly api = inject(ApiService);
  private readonly _user = signal<SessionUser | null>(null);
  private loaded: Promise<SessionUser | null> | null = null;

  readonly user = this._user.asReadonly();
  readonly isSignedIn = computed(() => this._user() !== null);
  readonly isSuperAdmin = computed(() => this._user()?.role === 'super_admin');

  /** Resolves once the current session has been checked (used by the route guards). */
  ready(): Promise<SessionUser | null> {
    this.loaded ??= this.refresh();
    return this.loaded;
  }

  /** Reload the signed-in user from GET /me. */
  async refresh(): Promise<SessionUser | null> {
    try {
      return this.set(await this.api.get<ApiUser>('/me'));
    } catch {
      return this.set(null);
    }
  }

  /** POST /auth/login – throws ApiError (401 wrong password, 403 deactivated, 423 locked, 429 too many). */
  async signIn(email: string, password: string): Promise<SessionUser> {
    const res = await this.api.post<{ user: ApiUser }>('/auth/login', { email, password });
    const user = this.set(res.user)!;
    this.loaded = Promise.resolve(user);
    return user;
  }

  async signOut(): Promise<void> {
    try { await this.api.post('/auth/logout'); } catch { /* the session is forgotten locally either way */ }
    this.set(null);
    this.loaded = Promise.resolve(null);
  }

  /** The backend no longer accepts the session (see sessionExpiryInterceptor): forget the user locally. */
  sessionEnded(): void {
    this.set(null);
    this.loaded = Promise.resolve(null);
  }

  /** Keep the shown user in sync after the profile was saved. */
  setUser(u: ApiUser): void {
    this.set(u);
    this.loaded = Promise.resolve(this._user());
  }

  /** Page the user lands on after signing in. */
  homeFor(user: SessionUser): string {
    return user.role === 'super_admin' ? '/super-admin' : '/dashboard';
  }

  private set(u: ApiUser | null): SessionUser | null {
    const user = u ? toSessionUser(u) : null;
    this._user.set(user);
    return user;
  }
}
