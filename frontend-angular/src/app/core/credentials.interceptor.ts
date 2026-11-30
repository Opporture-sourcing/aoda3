import { HttpInterceptorFn } from '@angular/common/http';
import { environment } from '../../environments/environment';

/** Send the session cookie with every API request (also when the API runs on another host in production). */
export const credentialsInterceptor: HttpInterceptorFn = (req, next) =>
  next(req.url.startsWith(environment.apiBaseUrl + '/') ? req.clone({ withCredentials: true }) : req);
