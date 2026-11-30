# AODA Shield – Server Deployment Guide

This guide installs AODA Shield on a fresh Linux server, step by step. Every command can be copied as it is;
only the values in **CAPITALS / marked "change"** depend on your server.

**What gets installed**

| Part | What it is | Where it runs |
|---|---|---|
| Frontend | Angular web app (scan wizard, dashboards, admin) – static files | Web server (Nginx) at `https://aoda.example.com` |
| Backend | Python API (FastAPI + Gunicorn), runs the scans and writes the reports | `127.0.0.1:8000`, reached through Nginx at `https://aoda.example.com/backend` |
| Engines | Seven accessibility engines (Node.js) driving Google Chrome | Started by the backend |
| Database | MySQL 8 or MariaDB 10.4+ | Same server (or a database server) |
| AI report | OpenAI API writes the final report | Internet (needs an OpenAI API key) |

Throughout the guide replace:

| Placeholder | Meaning | Example |
|---|---|---|
| `aoda.example.com` | your domain | `aoda.yourcompany.ca` |
| `aoda` | the Linux user that runs the app (not root) | `aoda` |
| `/home/aoda/aoda-shield` | folder of the backend code | |
| `/var/www/aoda-frontend` | folder of the Angular files | |

---

## 1. Server requirements

* Ubuntu 22.04 / 24.04 or Debian 12, 64-bit
* At least **4 GB RAM** (8 GB recommended), 2+ CPU cores, 20 GB free disk
* A domain name pointing to the server (DNS **A record**)
* Ports 80 and 443 open. **Do not open port 8000** – the backend listens on 127.0.0.1 only.
* Accounts / keys you will need: OpenAI API key, Google reCAPTCHA v2 keys for your domain, an SMTP mailbox

---

## 2. Install the system packages (as root / sudo)

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip \
     libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 fonts-dejavu \
     nginx curl unzip

# Google Chrome – used by the crawler and all seven engines
wget -q https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
sudo apt install -y ./google-chrome-stable_current_amd64.deb && rm google-chrome-stable_current_amd64.deb
google-chrome --version          # e.g. "Google Chrome 1xx..."

# Database (skip if you use an existing MySQL / MariaDB server)
sudo apt install -y mariadb-server
sudo systemctl enable --now mariadb

# A normal user for the app (Chrome must not run as root)
sudo adduser --disabled-password --gecos "" aoda
```

Check Python: `python3 --version` must be **3.10 or newer**.

*Why these packages:* `libpango…`, `libharfbuzz…` and `fonts-dejavu` are needed to create the PDF reports;
Chrome is the browser the engines test with.

---

## 3. Install Node.js 22 (as the app user)

```bash
sudo -iu aoda                         # switch to the app user; the next steps run as this user
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.1/install.sh | bash
source ~/.nvm/nvm.sh
nvm install 22
which node                            # copy this path – it goes into NODE_BINARY in .env (step 6)
```

---

## 4. Upload the code

**Option A – from Git (recommended).** The repository contains everything needed and no secrets, logs or
installed packages:

```bash
sudo -iu aoda
git clone <REPOSITORY-URL> /home/aoda/aoda-shield      # change: your repository address
cd /home/aoda/aoda-shield && chmod +x start.sh stop.sh restart.sh && mkdir -p output data
```

Later updates: `git pull` (see step 10). The Angular source is in `frontend-angular/` and is built in step 7.

**Option B – upload a package** (zip / SFTP), as described below.

You receive (or create) two packages:

**a) Backend package** → unpack to `/home/aoda/aoda-shield`. It must contain:

| Folder / file | Purpose |
|---|---|
| `backend/` | API code (includes `backend/database/aoda_shield.sql`) |
| `node_engines/` | engine runners – **without** `node_modules/` (installed in step 6) |
| `frontend/` | logo and assets used on the PDF report cover – required |
| `tools/` | admin tools (create the super admin, rebuild a report) |
| `start.sh`, `stop.sh`, `restart.sh` | start / stop the backend |
| `.env.production.example` | settings template (step 6) |

Do **not** upload: `.venv/`, any `node_modules/`, `output/`, `data/`, logs, `*.zip`, test or design folders,
and never a developer's `.env` file.

**b) Frontend** → the Angular app is built in step 7 and its files go to `/var/www/aoda-frontend`.

Example upload from your computer:

```bash
scp aoda-shield-deploy.zip aoda@SERVER_IP:/home/aoda/
ssh aoda@SERVER_IP
cd /home/aoda && unzip -q aoda-shield-deploy.zip && rm aoda-shield-deploy.zip
cd aoda-shield && chmod +x start.sh stop.sh restart.sh
mkdir -p output data
```

---

## 5. Create the database (as root / sudo)

```bash
cd /home/aoda/aoda-shield
sudo mysql < backend/database/aoda_shield.sql          # creates the database "aodaShield" and all tables
sudo mysql -e "CREATE USER 'aoda'@'localhost' IDENTIFIED BY 'CHANGE-THIS-PASSWORD';
               GRANT ALL PRIVILEGES ON aodaShield.* TO 'aoda'@'localhost'; FLUSH PRIVILEGES;"
```

> ⚠️ `aoda_shield.sql` deletes and recreates every table. Run it **only once on an empty database** – never on a
> database that already holds data.

Use the same user name and password in `DB_USERNAME` / `DB_PASSWORD` (step 6).

---

## 6. Install the backend (as the app user)

```bash
sudo -iu aoda
cd /home/aoda/aoda-shield

# Python packages
python3 -m venv venv
venv/bin/pip install --upgrade pip
venv/bin/pip install -r backend/requirements.txt

# Engine packages (uses the system Chrome, so no browser download)
cd node_engines
source ~/.nvm/nvm.sh
PUPPETEER_SKIP_DOWNLOAD=1 PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci
cd ..

# Settings
cp .env.production.example .env
nano .env                  # replace every value marked "<-- CHANGE ME"
chmod 600 .env
```

The values you **must** set in `.env` (each one is explained in the file):

| Setting | What to put |
|---|---|
| `CORS_ORIGINS` | `https://aoda.example.com` (address of the Angular app) |
| `PUBLIC_BASE_URL` | `https://aoda.example.com/backend` |
| `FRONTEND_BASE_URL` | `https://aoda.example.com` |
| `DB_USERNAME`, `DB_PASSWORD` | the database user from step 5 |
| `SECRET_KEY` | output of `python3 -c "import secrets; print(secrets.token_urlsafe(48))"` – never change it later |
| `RECAPTCHA_SITE_KEY`, `RECAPTCHA_SECRET_KEY` | keys of a reCAPTCHA **v2 checkbox**; add your domain to the key |
| `OPENAI_API_KEY` | your OpenAI key |
| `NODE_BINARY` | the path printed by `which node` in step 3 |
| `EMAIL_FROM`, `SMTP_HOST`, `SMTP_USERNAME`, `SMTP_PASSWORD` | your mailbox (Gmail: use an App Password) |

### First sign-in (super admin)

The database comes with one super-admin account and a **temporary password** for the first sign-in:

| | |
|---|---|
| Sign-in page | `https://aoda.example.com/sign-in` |
| E-mail | `admin@aodashield.com` |
| Temporary password | `Abacus@123` |

> ⚠️ **Change this password right after the first sign-in** – it is written in this guide and in the SQL file,
> so everyone with access to them knows it. In the app: avatar (top right) → **My profile** → **Change password**
> (current password `Abacus@123`, then the new one).

Alternatively, set a new password on the server without signing in (the tool asks for it twice, so it does
not appear in the shell history):

```bash
venv/bin/python tools/create_admin.py admin@aodashield.com "Super Admin"
```

The same command with another e-mail creates an additional super admin.

You can create a super admin with a different e-mail the same way.

---

## 7. Angular frontend – set-up and build

The Angular app is built once into static files (HTML / JS / CSS) and those files are put on the web server.
The build can run on your computer or on the server.

### 7.1 Requirements

* **Node.js 20.19+ or 22** (22 recommended) and npm. Check: `node --version` and `npm --version`.
  On the server you already installed it in step 3; on a computer use https://nodejs.org or nvm.
* The project folder `frontend-angular/` (source code, without `node_modules/` and `dist/`).

### 7.2 Set the backend address (the only files with server paths)

Every API call of the app is built from `apiBaseUrl`. It exists in two files:

| File | Used by | Set `apiBaseUrl` to |
|---|---|---|
| `frontend-angular/src/environments/environment.prod.ts` | `npx ng build` – **the files for the server** | `https://aoda.example.com/backend/api` (your domain + `/backend/api`) |
| `frontend-angular/src/environments/environment.ts` | `npm start` – local development only | `http://localhost:8000/api` (a backend running on the same computer) |

Edit `environment.prod.ts`:

```ts
export const environment = {
  production: true,
  apiBaseUrl: 'https://aoda.example.com/backend/api',   // change: your domain + /backend/api
  recaptchaSiteKey: 'your-recaptcha-site-key',          // change: the reCAPTCHA SITE key (public)
};
```

Rules:

* Use **https** and the **same domain** as the website (`aoda.example.com` → `aoda.example.com/backend/api`).
  The sign-in cookie only works when the app and the API share the domain.
* No slash at the end of `apiBaseUrl`.
* `recaptchaSiteKey` = the same **site** key as `RECAPTCHA_SITE_KEY` in the backend `.env`. Never put the
  secret key here – everything in these files is visible in the browser.
* The domain must be in `CORS_ORIGINS` of the backend `.env` (step 6).

For local development keep `environment.ts` like this (open the app at http://localhost:4200, not 127.0.0.1):

```ts
apiBaseUrl: 'http://localhost:8000/api',
```

### 7.3 Commands

```bash
cd frontend-angular

npm ci                      # install the packages from package-lock.json (first time and after updates)

# optional checks
npx ng test --watch=false   # unit tests
npm start                   # local development server on http://localhost:4200 (uses environment.ts)

npx ng build                # production build (uses environment.prod.ts)
```

The build ends with `Application bundle generation complete` and writes the files to
`frontend-angular/dist/frontend-angular/browser/` (it contains `index.html`).

### 7.4 Put the files on the web server

Copy the **contents** of `dist/frontend-angular/browser/` to `/var/www/aoda-frontend/`:

```bash
# from your computer
scp -r dist/frontend-angular/browser/* aoda@SERVER_IP:/tmp/aoda-frontend/
# on the server (as root / sudo)
sudo mkdir -p /var/www/aoda-frontend
sudo rm -rf /var/www/aoda-frontend/*  && sudo cp -r /tmp/aoda-frontend/* /var/www/aoda-frontend/
```

(If you built on the server: `sudo cp -r dist/frontend-angular/browser/* /var/www/aoda-frontend/`.)

The app is served from the root of the domain (`https://aoda.example.com/`). To serve it from a sub-folder
instead (e.g. `https://example.com/aoda/`), build with `npx ng build --base-href /aoda/` and adapt the Nginx
`location`.

After every change of `environment.prod.ts` or the Angular code: run `npx ng build` again and replace the files.

## 8. Configure Nginx and HTTPS (as root / sudo)

Create `/etc/nginx/sites-available/aoda`:

```nginx
server {
    listen 80;
    server_name aoda.example.com;                     # change

    root /var/www/aoda-frontend;
    index index.html;

    # Backend API: /backend/... is passed to the app on 127.0.0.1:8000 without the /backend prefix
    location /backend/ {
        proxy_pass http://127.0.0.1:8000/;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
        client_max_body_size 5m;
    }

    # Angular app: every unknown path loads index.html (needed for /dashboard, /super-admin, ...)
    location / {
        try_files $uri $uri/ /index.html;
    }
}
```

Enable it and add a free Let's Encrypt certificate:

```bash
sudo ln -s /etc/nginx/sites-available/aoda /etc/nginx/sites-enabled/aoda
sudo nginx -t && sudo systemctl reload nginx
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d aoda.example.com         # switches the site to https automatically
```

(Using CloudPanel or another panel? Create a static site for the Angular files and a reverse proxy for
`/backend/` → `http://127.0.0.1:8000/` with the same rules as above.)

---

## 9. Start the backend (as the app user)

```bash
sudo -iu aoda
cd /home/aoda/aoda-shield
./start.sh
# → "AODA Shield started on http://127.0.0.1:8000 (PID …)"
```

Check that everything is ready:

```bash
curl -s http://127.0.0.1:8000/api/health
# {"status":"ok","browser":true,"engine_runtime":true,"email":true}
curl -s https://aoda.example.com/backend/api/health      # the same through Nginx
```

Then open `https://aoda.example.com` in a browser:

1. The scan page shows the "I'm not a robot" box.
2. Sign in at `/sign-in` with `admin@aodashield.com` / `Abacus@123` → the admin dashboard opens. Change the password (step 6, "First sign-in").
3. Run one scan of a small website and download the PDF report.

### Daily commands

| Task | Command (in `/home/aoda/aoda-shield`) |
|---|---|
| Start | `./start.sh` |
| Stop | `./stop.sh` (cancels scans that are running) |
| Restart – after changing code or `.env` | `./restart.sh` |
| Server log | `tail -f gunicorn.log` |
| Application log | `tail -f data/logs/aoda_shield.log` |
| Health check | `curl -s http://127.0.0.1:8000/api/health` |

### Start automatically after a server reboot

```bash
crontab -e          # as the app user, add this line:
@reboot cd /home/aoda/aoda-shield && ./start.sh >> cron-start.log 2>&1
```

> Keep **one** Gunicorn worker (as in `start.sh`): the scan queue lives in the app's memory.

---

## 10. Updating to a new version

```bash
sudo -iu aoda
cd /home/aoda/aoda-shield
./stop.sh                                         # wait until no scan is running
git pull                                          # or upload and unpack the new files – keep .env, output/ and data/
venv/bin/pip install -r backend/requirements.txt
(cd node_engines && source ~/.nvm/nvm.sh && PUPPETEER_SKIP_DOWNLOAD=1 PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci)
./start.sh
```

Frontend update: `npm ci` and `npx ng build` again (step 7.3) and replace the files in `/var/www/aoda-frontend/` (step 7.4).
The database is **not** recreated on updates.

---

## 11. Backups

| What | Command / folder |
|---|---|
| Database | `mysqldump -u aoda -p aodaShield > aodaShield_$(date +%F).sql` |
| Reports (PDF / Markdown) | `/home/aoda/aoda-shield/output/` |
| Settings | `/home/aoda/aoda-shield/.env` (store it safely – it holds passwords) |

---

## 12. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| **502 Bad Gateway** | Backend not running or wrong port: `./start.sh`, check `APP_PORT` = port in Nginx, read `gunicorn.log` |
| "did not become healthy within 30 s" | Read `gunicorn.log` – usually a typo in `.env` or a missing Python package |
| Health shows `"browser": false` | Chrome missing – step 2; set `CHROME_PATH=/usr/bin/google-chrome` |
| Health shows `"engine_runtime": false` | `NODE_BINARY` wrong or `node_engines/node_modules` missing – step 6 |
| Reloading `/dashboard` gives **404** | The `try_files ... /index.html` rule is missing in Nginx (step 8) |
| Browser console: **CORS** or "403 origin" error | `CORS_ORIGINS` must be exactly `https://aoda.example.com` (no trailing slash); `./restart.sh` |
| Sign-in works but the next page says "Not signed in" | The Angular app and the API must use the same domain (`aoda.example.com` and `aoda.example.com/backend`); `apiBaseUrl` in step 7 must use https and this domain |
| "I'm not a robot" box missing or "invalid domain" | Add the domain to the reCAPTCHA key; site key in `environment.prod.ts` and `.env` must match |
| E-mails not arriving | Check the SMTP values; Gmail needs an App Password; see `data/logs/aoda_shield.log` |
| PDF error | PDF libraries missing – install the `libpango` / `libharfbuzz` packages (step 2) |
| Report without AI sections | OpenAI key missing or the call failed – see `data/logs/aoda_shield.log`; the standard report is used instead |
| Database connection error | Check `DB_*` in `.env`; test with `mysql -u aoda -p aodaShield`; `DB_NAME` must be exactly `aodaShield` (case-sensitive) |
