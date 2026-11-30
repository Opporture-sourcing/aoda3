import { Component } from '@angular/core';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { AccountMenu, MenuLink } from '../../shared/account-menu/account-menu';

/** Layout of every super-admin page: top bar (logo, section links, account menu) + the routed page. */
@Component({
  selector: 'app-admin-shell',
  imports: [RouterOutlet, RouterLink, RouterLinkActive, AccountMenu],
  host: { style: 'display: contents' },
  styleUrl: './admin-shell.css',
  template: `
    <header class="topbar admin-bar">
      <a class="skip-link" href="#main">Skip to main content</a>
      <a class="brand" routerLink="/super-admin">
        <img class="brand-logo" src="assets/invinci-logo.png" alt="Invinci" width="176" height="45">
        <span class="brand-product">AODA Shield</span>
      </a>

      <nav class="admin-nav" aria-label="Admin">
        @for (l of links; track l.path) {
          <a [routerLink]="l.path" routerLinkActive="is-active" ariaCurrentWhenActive="page"
             [routerLinkActiveOptions]="{ exact: l.exact }">
            <span class="nav-icon" aria-hidden="true">
              @switch (l.icon) {
                @case ('dashboard') { <svg viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/></svg> }
                @case ('users') { <svg viewBox="0 0 24 24"><circle cx="9" cy="8" r="4"/><path d="M2 21c0-3.9 3.1-7 7-7s7 3.1 7 7"/><path d="M16 4.1a4 4 0 0 1 0 7.8M22 21c0-3-1.8-5.6-4.5-6.6"/></svg> }
                @default { <svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg> }
              }
            </span><span class="label-long">{{ l.label }}</span><span class="label-short" aria-hidden="true">{{ l.short }}</span>
          </a>
        }
      </nav>

      <app-account-menu [links]="menuLinks" />
    </header>
    <router-outlet />
  `,
})
export class AdminShell {
  readonly menuLinks: MenuLink[] = [{ label: 'My profile', path: '/super-admin/profile', icon: 'profile' }];

  readonly links = [
    { path: '/super-admin', label: 'Dashboard', short: 'Dashboard', exact: true, icon: 'dashboard' },
    { path: '/super-admin/users', label: 'User management', short: 'Users', exact: false, icon: 'users' },
    { path: '/super-admin/scans', label: 'Scan management', short: 'Scans', exact: false, icon: 'scans' },
  ];
}
