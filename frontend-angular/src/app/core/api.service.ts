import { HttpClient, HttpErrorResponse, HttpHeaders, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import { environment } from '../../environments/environment';

export interface FieldError { field: string; message: string; }

/** Error from the backend: { detail, errors?: [{ field, message }] } */
export class ApiError extends Error {
  constructor(public status: number, message: string, public errors: FieldError[] = []) {
    super(message);
  }
  /** Message of the first error for this field (e.g. "website_url" or "subdomains.2"). */
  field(name: string): string {
    return this.errors.find((e) => e.field === name)?.message ?? '';
  }
}

export function toApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  if (err instanceof HttpErrorResponse) {
    const body = err.error && typeof err.error === 'object' && !(err.error instanceof Blob) ? err.error : {};
    const detail = typeof body.detail === 'string' && body.detail !== 'Validation failed' ? body.detail
      : Array.isArray(body.errors) && body.errors[0]?.message ? body.errors[0].message
      : err.status === 0 ? 'Cannot reach the AODA Shield server. Please check your connection and try again.'
      : err.status === 429 ? 'Too many requests. Please try again later.'
      : err.status === 401 ? 'Your session has ended. Please sign in again.'
      : err.status === 403 ? "You don't have access to this page."
      : 'Something went wrong. Please try again.';
    return new ApiError(err.status, detail, Array.isArray(body.errors) ? body.errors : []);
  }
  return new ApiError(0, 'Something went wrong. Please try again.');
}

type Params = Record<string, string | number | boolean | null | undefined>;

/**
 * Thin wrapper around HttpClient for the AODA Shield API.
 * Paths are relative to environment.apiBaseUrl ("/me" → http://127.0.0.1:8000/api/me).
 * Every call returns a Promise and throws ApiError on failure.
 */
@Injectable({ providedIn: 'root' })
export class ApiService {
  private readonly http = inject(HttpClient);
  readonly base = environment.apiBaseUrl;

  url(path: string): string { return this.base + path; }

  get<T>(path: string, params?: Params, headers?: Record<string, string>): Promise<T> {
    return this.run(this.http.get<T>(this.url(path), { params: this.params(params), headers: new HttpHeaders(headers ?? {}) }));
  }
  post<T>(path: string, body: unknown = {}, headers?: Record<string, string>): Promise<T> {
    return this.run(this.http.post<T>(this.url(path), body, { headers: new HttpHeaders(headers ?? {}) }));
  }
  patch<T>(path: string, body: unknown): Promise<T> {
    return this.run(this.http.patch<T>(this.url(path), body));
  }
  delete<T>(path: string): Promise<T> {
    return this.run(this.http.delete<T>(this.url(path)));
  }

  /** Download a file (sent with the session cookie) and save it under `filename`. */
  async download(path: string, filename: string): Promise<void> {
    let blob: Blob;
    try {
      blob = await firstValueFrom(this.http.get(this.url(path), { responseType: 'blob' }));
    } catch (err) {
      if (err instanceof HttpErrorResponse && err.error instanceof Blob) {   // error body arrives as a Blob
        try {
          const body = JSON.parse(await err.error.text());
          throw new ApiError(err.status, typeof body.detail === 'string' ? body.detail : 'The file could not be downloaded.');
        } catch (e) { if (e instanceof ApiError) throw e; }
      }
      throw toApiError(err);
    }
    const href = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = href;
    a.download = filename;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(href), 10_000);
  }

  private params(p?: Params): HttpParams {
    let hp = new HttpParams();
    for (const [k, v] of Object.entries(p ?? {})) if (v !== null && v !== undefined && v !== '') hp = hp.set(k, String(v));
    return hp;
  }

  private async run<T>(obs: import('rxjs').Observable<T>): Promise<T> {
    try { return await firstValueFrom(obs); } catch (err) { throw toApiError(err); }
  }
}
