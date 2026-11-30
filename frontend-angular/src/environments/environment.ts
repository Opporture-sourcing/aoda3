/**
 * Development settings (used by `ng serve` / `ng build --configuration development`).
 * Every API URL in the app is built from `apiBaseUrl` – change backend paths only here.
 *
 * The backend runs on port 8000 on the same host name as the page (localhost → localhost:8000,
 * 127.0.0.1 → 127.0.0.1:8000): the sign-in cookie is only sent when the page and the API use the same host
 * name. Both http://localhost:4200 and http://127.0.0.1:4200 must be in CORS_ORIGINS (.env).
 * Prefer http://localhost:4200 – the live reCAPTCHA key accepts "localhost" but not "127.0.0.1".
 */
const devHost = typeof location !== 'undefined' && location.hostname === '127.0.0.1' ? '127.0.0.1' : 'localhost';

export const environment = {
  production: false,
  //apiBaseUrl: `http://${devHost}:8000/api`,
  apiBaseUrl: `https://aoda.itsac.in/backend/api`,
  /** Google reCAPTCHA v2 ("I'm not a robot") site key – public, same as RECAPTCHA_SITE_KEY in .env_server.
   *  The secret key stays on the backend only. The key must list this site's domain in the reCAPTCHA admin
   *  console: "localhost" is accepted for local testing, "127.0.0.1" is not. Empty = no captcha widget. */
  recaptchaSiteKey: '6LcEwykuAAAAAIuy0c8V7v04xQ7W4t65ZXq3oY6g',
};
