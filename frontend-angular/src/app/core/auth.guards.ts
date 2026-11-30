import { inject } from '@angular/core';
import { CanActivateFn, Router } from '@angular/router';
import { AuthService } from './auth.service';

/** Only a signed-in super admin may open the page; everyone else goes to their own home page or sign-in.
 *  (The backend checks the role again on every /api/admin request – this guard only hides the page.) */
export const superAdminGuard: CanActivateFn = async () => {
  const auth = inject(AuthService);
  const router = inject(Router);
  const user = await auth.ready();
  if (user?.role === 'super_admin') return true;
  return router.createUrlTree([user ? auth.homeFor(user) : '/sign-in']);
};

/** Any signed-in user. Not signed in → sign-in page; an `auth` message from an e-mail link
 *  (expired / invalid / used / inactive) is passed along so the sign-in page can explain it. */
export const signedInGuard: CanActivateFn = async (route) => {
  const auth = inject(AuthService);
  const router = inject(Router);
  const user = await auth.ready();
  if (user) return true;
  const reason = route.queryParamMap.get('auth');
  return router.createUrlTree(['/sign-in'], reason && reason !== 'verified' ? { queryParams: { auth: reason } } : {});
};

/** A user who is already signed in skips the sign-in page and goes to their home page. */
export const guestOnlyGuard: CanActivateFn = async () => {
  const auth = inject(AuthService);
  const router = inject(Router);          // inject() only works before the first await
  const user = await auth.ready();
  return user ? router.parseUrl(auth.homeFor(user)) : true;
};
