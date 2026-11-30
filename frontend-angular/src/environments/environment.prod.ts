/**
 * Production settings (replaces environment.ts in `ng build`, see fileReplacements in angular.json).
 * Every API URL in the app is built from `apiBaseUrl` – change backend paths only here.
 *
 * FOR NOW the local backend (http://localhost:8000). Before deploying, change it to the live API, e.g.
 * '/api' when the backend serves the frontend on the same domain (see DEPLOY.md), or
 * 'https://api.your-domain.com/api' (then add the frontend's origin to CORS_ORIGINS on the backend).
 */
export const environment = {
  production: true,
  //apiBaseUrl: 'http://localhost:8000/api',
  apiBaseUrl: `https://aoda.itsac.in/backend/api`,
  /** Google reCAPTCHA v2 ("I'm not a robot") site key – public, same as RECAPTCHA_SITE_KEY in .env_server.
   *  The secret key stays on the backend only. The key must list this site's domain in the reCAPTCHA admin
   *  console: "localhost" is accepted for local testing, "127.0.0.1" is not. Empty = no captcha widget. */
  recaptchaSiteKey: '6LcEwykuAAAAAIuy0c8V7v04xQ7W4t65ZXq3oY6g',
};
