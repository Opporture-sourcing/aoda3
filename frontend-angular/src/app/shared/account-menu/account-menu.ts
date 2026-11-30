import { Component, ElementRef, computed, inject, input, signal, viewChild } from '@angular/core';
import { NavigationStart, Router, RouterLink, RouterLinkActive } from '@angular/router';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { filter } from 'rxjs';
import { AuthService } from '../../core/auth.service';
import { initialsOf } from '../../core/format';

export interface MenuLink { label: string; path: string; icon: 'profile' | 'reports' | 'admin' | 'scan'; }

/** Avatar button that opens a small account panel (name, e-mail, role, links, Sign out).
 *  Disclosure pattern: closes on a link, an outside click, another page or Escape (focus returns to the button). */
@Component({
  selector: 'app-account-menu',
  imports: [RouterLink, RouterLinkActive],
  host: {
    style: 'display: contents',
    '(document:click)': 'onDocumentClick($event)',
    '(document:keydown.escape)': 'closeMenu(true)',
  },
  styleUrl: './account-menu.css',
  template: `
    <div class="account" #account>
      <button type="button" class="avatar-btn" #menuButton [class.is-open]="open()"
              aria-controls="account-menu" [attr.aria-expanded]="open()"
              [attr.aria-label]="'Account menu for ' + (user()?.name || user()?.email || 'you')"
              (click)="open.set(!open())">
        <span class="avatar" aria-hidden="true">{{ initials() }}</span>
        <svg class="caret" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
      </button>

      <div class="account-menu" id="account-menu" [hidden]="!open()">
        <div class="menu-head">
          <span class="avatar avatar-lg" aria-hidden="true">{{ initials() }}</span>
          <div class="menu-who">
            <strong>{{ user()?.name || 'Your account' }}</strong>
            <span class="menu-email">{{ user()?.email }}</span>
            <span class="tag" [class.tag-admin]="user()?.role === 'super_admin'">{{ user()?.role === 'super_admin' ? 'Super admin' : 'User' }}</span>
          </div>
        </div>
        <ul class="menu-list">
          @for (l of links(); track l.path) {
            <li>
              <a class="menu-item" [routerLink]="l.path" routerLinkActive="is-active" ariaCurrentWhenActive="page"
                 [routerLinkActiveOptions]="{ exact: true }" (click)="open.set(false)">
                @switch (l.icon) {
                  @case ('profile') { <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4.4 3.6-8 8-8s8 3.6 8 8"/></svg> }
                  @case ('reports') { <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h6"/></svg> }
                  @case ('admin') { <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/></svg> }
                  @default { <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg> }
                }
                {{ l.label }}
              </a>
            </li>
          }
          <li>
            <button type="button" class="menu-item menu-signout" (click)="signOut()">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="m16 17 5-5-5-5M21 12H9"/></svg>
              Sign out
            </button>
          </li>
        </ul>
      </div>
    </div>
  `,
})
export class AccountMenu {
  private readonly auth = inject(AuthService);
  private readonly router = inject(Router);
  private readonly account = viewChild<ElementRef<HTMLElement>>('account');
  private readonly menuButton = viewChild<ElementRef<HTMLButtonElement>>('menuButton');

  readonly links = input<MenuLink[]>([]);
  readonly user = this.auth.user;
  readonly open = signal(false);
  readonly initials = computed(() => initialsOf(this.user()?.name || this.user()?.email));

  constructor() {
    this.router.events.pipe(filter((e) => e instanceof NavigationStart), takeUntilDestroyed())
      .subscribe(() => this.open.set(false));
  }

  closeMenu(returnFocus = false): void {
    if (!this.open()) return;
    this.open.set(false);
    if (returnFocus) this.menuButton()?.nativeElement.focus();
  }

  onDocumentClick(event: MouseEvent): void {
    if (this.open() && !this.account()?.nativeElement.contains(event.target as Node)) this.open.set(false);
  }

  async signOut(): Promise<void> {
    this.open.set(false);
    await this.auth.signOut();
    await this.router.navigateByUrl('/sign-in');
  }
}
