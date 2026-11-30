# AODA Shield – Angular frontend

Angular 21 frontend of AODA Shield, connected to the backend API. (`../frontend-angular-design` is the same app
with dummy data only, for design work.)

## Pages

| Route | Page | API |
|---|---|---|
| `/sign-in` | Email + password sign-in and "Forgot password". Super admin → `/super-admin`, users → `/dashboard` | `POST /auth/login`, `/auth/forgot-password` |
| `/reset-password?token=…` | Choose a password from the e-mailed link | `POST /auth/reset-password` |
| `/generate-report` | 3-step scan wizard (below) | `GET /config`, `POST /scans`, `GET /scans/{id}`, `POST /scans/{id}/unlock` |
| `/dashboard` | **User dashboard** (signed-in users): total scans (completed / running / failed), websites scanned, reports ready, issues; scanned websites with their latest result and Download; recent scans (refreshes while a scan runs) | `GET /me/dashboard`, `/me/reports/{id}/files/consolidated_pdf` |
| `/dashboard/reports` | **My reports**: every unlocked report with details and all report files to download | `GET /me/reports`, `/me/reports/{id}/files/{file}` |
| `/dashboard/profile` | **My profile** (users): name, email, phone, and change password – or set the first one after an email-link sign-in | `PATCH /me`, `POST /me/password` |
| `/super-admin` | Dashboard: 7 / 30 / 90 days, KPIs, scans per day, status, severity, recent scans, users, engine health | `GET /admin/dashboard` |
| `/super-admin/users` | User management (normal users only – super admins are never listed, no "Add user"): search, filter, edit, reset link, activate/deactivate, delete | `/admin/users…` |
| `/super-admin/scans` | Scan management: search, filters, details, PDF / report files, rescan, cancel, delete (refreshes while scans run) | `/admin/scans…` |
| `/super-admin/profile` | My profile and change password | `PATCH /me`, `POST /me/password` |

`/dashboard.html` (used in the verification e-mail link) redirects to `/dashboard`.

**Generate report:** 1. website URL, scanning level, up to 5 subdomains → 2. Google reCAPTCHA ("I'm not a robot")
→ 3. live progress with the 7 engines → summary → name / email / phone → verification e-mail. After clicking the
link the user is signed in, lands on the dashboard and the report appears in **My reports**. A running scan continues after a page reload.

**Users from the e-mail link** have no password yet: the dashboard links to "Set a password" in My profile, or they
can use "Forgot password?" on the sign-in page.

**Which scans are a user's:** scans started while signed in, and scans whose report they unlocked by verifying their
email. A scan someone else started with the user's email address only counts after that address is verified.

## Configuration (`src/environments/`)

| Setting | Dev (`environment.ts`) | Production (`environment.prod.ts`) |
|---|---|---|
| `apiBaseUrl` | `http://localhost:8000/api` | `http://localhost:8000/api` – **change before deploying** (e.g. `/api` or `https://…/api`) |
| `recaptchaSiteKey` | live key from `.env_server` | same |

Only the reCAPTCHA **site** key is here (it is public); the secret key stays in the backend `.env`.

Backend `.env` for local use:

```
CORS_ORIGINS=…,http://localhost:4200
FRONTEND_BASE_URL=http://localhost:4200      # e-mail links open the Angular app
RECAPTCHA_ENABLED=true                        # with the live RECAPTCHA_SITE_KEY / RECAPTCHA_SECRET_KEY
```

**Open the app at http://localhost:4200, not 127.0.0.1.** The live reCAPTCHA key accepts `localhost` but not
`127.0.0.1`, and the sign-in cookie only works when the page and the API use the same host name.

## Run

Requires Node 20.19+ (tested with Node 22).

```bash
npm install
npm start          # http://localhost:4200
npm run build      # output in dist/frontend-angular/browser
npm test
```
