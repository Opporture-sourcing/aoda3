import { Component, computed, inject } from '@angular/core';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { AuthService } from '../../core/auth.service';
import { AccountMenu, MenuLink } from '../../shared/account-menu/account-menu';

/** Layout of the signed-in user pages: top bar (logo, Dashboard / My reports / My profile, account menu)
 *  + the routed page. Same look as the super-admin bar. */
@Component({
  selector: 'app-user-shell',
  imports: [RouterOutlet, RouterLink, RouterLinkActive, AccountMenu],
  host: { style: 'display: contents' },
  styleUrl: '../super-admin/admin-shell.css',
  template: `
    <header class="topbar admin-bar">
      <a class="skip-link" href="#main">Skip to main content</a>
      <a class="brand" routerLink="/dashboard">
        <img class="brand-logo" src="assets/invinci-logo.png" alt="Invinci" width="176" height="45">
        <span class="brand-product">AODA Shield</span>
      </a>

      <nav class="admin-nav" aria-label="My account">
        @for (l of links; track l.path) {
          <a [routerLink]="l.path" routerLinkActive="is-active" ariaCurrentWhenActive="page"
             [routerLinkActiveOptions]="{ exact: l.exact }">
            <span class="nav-icon" aria-hidden="true">
              @switch (l.icon) {
                @case ('dashboard') { <svg viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/></svg> }
                @case ('reports') { <svg viewBox="0 0 24 24"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h6"/></svg> }
                @default { <svg viewBox="0 0 24 24"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4.4 3.6-8 8-8s8 3.6 8 8"/></svg> }
              }
            </span><span class="label-long">{{ l.label }}</span><span class="label-short" aria-hidden="true">{{ l.short }}</span>
          </a>
        }
      </nav>

      <app-account-menu [links]="menuLinks()" />
    </header>
    <router-outlet />
  `,
})
export class UserShell {
  private readonly auth = inject(AuthService);

  readonly links = [
    { path: '/dashboard', label: 'Dashboard', short: 'Dashboard', exact: true, icon: 'dashboard' },
    { path: '/dashboard/reports', label: 'My reports', short: 'Reports', exact: false, icon: 'reports' },
    { path: '/dashboard/profile', label: 'My profile', short: 'Profile', exact: false, icon: 'profile' },
  ];

  readonly menuLinks = computed<MenuLink[]>(() => [
    ...(this.auth.user()?.role === 'super_admin' ? [{ label: 'Admin dashboard', path: '/super-admin', icon: 'admin' as const }] : []),
    { label: 'My profile', path: '/dashboard/profile', icon: 'profile' },
    { label: 'New scan', path: '/generate-report', icon: 'scan' },
  ]);
}
