import { HttpErrorResponse, HttpInterceptorFn } from '@angular/common/http';
import { inject } from '@angular/core';
import { Router } from '@angular/router';
import { catchError, throwError } from 'rxjs';
import { environment } from '../../environments/environment';
import { AuthService } from './auth.service';

/** The session can end while a page is open (signed out in another tab, expired, account deactivated or
 *  password changed elsewhere). The first API answer 401 then sends the user to the sign-in page with a
 *  message instead of leaving them on a page that can no longer load anything.
 *  Not for /auth/* (a wrong password is also 401) or the start-up check GET /me. */
export const sessionExpiryInterceptor: HttpInterceptorFn = (req, next) => {
  const auth = inject(AuthService);
  const router = inject(Router);
  const path = req.url.startsWith(environment.apiBaseUrl) ? req.url.slice(environment.apiBaseUrl.length) : null;
  return next(req).pipe(catchError((err: unknown) => {
    if (err instanceof HttpErrorResponse && err.status === 401 && path !== null
        && !path.startsWith('/auth/') && path !== '/me' && auth.user()) {
      auth.sessionEnded();
      void router.navigate(['/sign-in'], { queryParams: { auth: 'session' } });
    }
    return throwError(() => err);
  }));
};
