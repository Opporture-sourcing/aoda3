import { Component, OnInit, computed, inject, input } from '@angular/core';
import { RouterLink } from '@angular/router';
import { AuthService } from '../../core/auth.service';
import { AccountMenu, MenuLink } from '../account-menu/account-menu';

/** Header used on the public and user pages: logo + product name, page links, and the sign-in button or
 *  the account menu. One sign-in for everyone: users go to their dashboard, super admins to the admin dashboard. */
@Component({
  selector: 'app-topbar',
  imports: [RouterLink, AccountMenu],
  host: { style: 'display: contents' },
  styles: [`
    .topnav { gap: 10px; }
    .btn-signin { color: #1a0e00; border: 0; background: linear-gradient(120deg, var(--orange), var(--orange-soft));
      box-shadow: 0 8px 18px -10px rgba(246,139,31,.8); }
    .btn-signin svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
  `],
  template: `
    <header class="topbar">
      <a class="skip-link" href="#main">{{ skipLabel() }}</a>
      <a class="brand" [routerLink]="homeLink()">
        <img class="brand-logo" src="assets/invinci-logo.png" alt="Invinci" width="176" height="45">
        <span class="brand-product">AODA Shield</span>
      </a>
      <nav class="topnav" aria-label="Main">
        <ng-content />
        @if (showAccount()) {
          @if (user()) {
            <app-account-menu [links]="menuLinks()" />
          } @else {
            <a class="btn btn-small btn-signin" routerLink="/sign-in">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4"/><path d="m10 17 5-5-5-5M15 12H3"/></svg>
              Sign in
            </a>
          }
        }
      </nav>
    </header>
  `,
})
export class Topbar implements OnInit {
  private readonly auth = inject(AuthService);

  readonly skipLabel = input('Skip to main content');
  /** false on the sign-in page itself */
  readonly showAccount = input(true);
  readonly user = this.auth.user;
  readonly homeLink = computed(() => (this.user() ? this.auth.homeFor(this.user()!) : '/generate-report'));
  readonly menuLinks = computed<MenuLink[]>(() => this.user()?.role === 'super_admin'
    ? [{ label: 'Admin dashboard', path: '/super-admin', icon: 'admin' },
       { label: 'My reports', path: '/dashboard/reports', icon: 'reports' },
       { label: 'New scan', path: '/generate-report', icon: 'scan' }]
    : [{ label: 'Dashboard', path: '/dashboard', icon: 'admin' },
       { label: 'My reports', path: '/dashboard/reports', icon: 'reports' },
       { label: 'My profile', path: '/dashboard/profile', icon: 'profile' },
       { label: 'New scan', path: '/generate-report', icon: 'scan' }]);

  ngOnInit(): void {
    void this.auth.ready();
  }
}
