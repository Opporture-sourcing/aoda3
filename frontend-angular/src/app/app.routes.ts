import { Routes } from '@angular/router';
import { guestOnlyGuard, signedInGuard, superAdminGuard } from './core/auth.guards';

export const routes: Routes = [
  { path: '', pathMatch: 'full', redirectTo: 'sign-in' },
  {
    path: 'sign-in',
    title: 'Sign in – AODA Shield',
    canActivate: [guestOnlyGuard],
    loadComponent: () => import('./pages/sign-in/sign-in').then((m) => m.SignIn),
  },
  {
    path: 'reset-password',
    title: 'Set your password – AODA Shield',
    loadComponent: () => import('./pages/reset-password/reset-password').then((m) => m.ResetPassword),
  },
  {
    path: 'generate-report',
    title: 'Generate report – AODA Shield',
    loadComponent: () => import('./pages/generate-report/generate-report').then((m) => m.GenerateReport),
  },
  {
    path: 'dashboard',
    canActivate: [signedInGuard],
    loadComponent: () => import('./pages/user/user-shell').then((m) => m.UserShell),
    children: [
      { path: '', title: 'Dashboard – AODA Shield',
        loadComponent: () => import('./pages/user/user-dashboard').then((m) => m.UserDashboard) },
      { path: 'reports', title: 'My reports – AODA Shield',
        loadComponent: () => import('./pages/user/my-reports').then((m) => m.MyReports) },
      { path: 'profile', title: 'My profile – AODA Shield',
        loadComponent: () => import('./pages/profile/my-profile').then((m) => m.MyProfile) },
    ],
  },
  // Links in e-mails (backend settings.frontend_url) use the old page names; query parameters are kept.
  { path: 'dashboard.html', redirectTo: 'dashboard' },
  { path: 'index.html', redirectTo: 'generate-report' },
  {
    path: 'super-admin',
    canActivate: [superAdminGuard],
    loadComponent: () => import('./pages/super-admin/admin-shell').then((m) => m.AdminShell),
    children: [
      { path: '', title: 'Dashboard – AODA Shield super admin',
        loadComponent: () => import('./pages/super-admin/super-admin').then((m) => m.SuperAdmin) },
      { path: 'users', title: 'User management – AODA Shield super admin',
        loadComponent: () => import('./pages/super-admin/user-management').then((m) => m.UserManagement) },
      { path: 'scans', title: 'Scan management – AODA Shield super admin',
        loadComponent: () => import('./pages/super-admin/scan-management').then((m) => m.ScanManagement) },
      { path: 'profile', title: 'My profile – AODA Shield super admin',
        loadComponent: () => import('./pages/profile/my-profile').then((m) => m.MyProfile) },
    ],
  },
  { path: '**', redirectTo: 'sign-in' },
];
