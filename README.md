# AODA Shield – AI-Powered Website Accessibility Auditing Platform

AODA Shield crawls a website, tests it with **seven open-source accessibility engines**, writes one
Markdown report per engine, consolidates the results (deterministic de-duplication plus a **local
LLM via Ollama**), produces a professional **PDF**, and e-mails it to the requester (with CC).

```
Dashboard ─▶ POST /api/scan ─▶ crawl (Playwright) ─▶ 7 engines ─▶ engine_reports/*.md
        ─▶ locator pass + de-duplication ─▶ Ollama (titles, explanations, merges, summary)
        ─▶ consolidated_report.md ─▶ consolidated_report.pdf (WeasyPrint) ─▶ e-mail (SMTP/SendGrid)
```

## Engine integration status

Every engine below was executed successfully on this machine against a real page
(W3C "BAD" inaccessible demo site), both on its own and as part of a complete end-to-end scan.

| Engine | How it runs | Notes / limitations |
|---|---|---|
| **axe-core** 4.14 (MPL-2.0) | `axe.min.js` injected via Python Playwright, `axe.run()` all rules | `incomplete` → needs review |
| **IBM Equal Access** 4.0 (Apache-2.0) | `accessibility-checker-engine` (`ace.js`) injected via Playwright, policy `IBM_Accessibility` | No impact levels: severity derived from WCAG level. POTENTIAL/MANUAL → needs review |
| **Siteimprove Alfa** 0.120 (MIT) | Node runner `run_alfa.mjs`: Playwright + `@siteimprove/alfa-playwright` + all `alfa-rules` | `cantTell` → needs review; severity derived |
| **Pa11y** 10 (LGPL-3.0) | Node runner `run_pa11y.mjs`, HTML_CodeSniffer runner, WCAG2AA | Independent of axe; warnings → needs review |
| **Sa11y** 5.1 (GPL-2.0+) | UMD bundle injected via Playwright with Sa11y's documented `headless: true` option | Designed as an interactive authoring tool; content-focused, not a full WCAG suite. WCAG mapping comes from the ACT mapping in the Sa11y package (partial) |
| **Lighthouse** 13.6 (Apache-2.0) | Node runner `run_lighthouse.mjs`, accessibility category | Uses axe-core internally (overlap expected). Lighthouse score reported per page, attributed to Lighthouse |
| **Accessibility Insights** (MIT) | Microsoft's official headless CLI `accessibility-insights-scan` (`ai-scan`) per page; its axe JSON output is parsed | The Accessibility Insights *web extension* is interactive; only its automated checks can run headlessly. Assessment/Tab-stops need a human. `ai-scan --inputFile` is broken in v3.5.0 so pages run one at a time. Uses axe-core with Microsoft's rule set |

No engine result is ever fabricated. A failed engine gets a report saying it failed, with the error, and the scan carries on with the others.

## Requirements

* Linux/macOS, Python 3.10+
* **Node.js ≥ 22.19**, which Pa11y 10, Lighthouse 13 and Alfa 0.120 require (e.g. `nvm install 22`)
* Google Chrome or Chromium (`CHROME_PATH`, auto-detected)
* WeasyPrint system libraries (Pango ≥ 1.44): `sudo apt install libpango-1.0-0 libpangoft2-1.0-0`
* [Ollama](https://ollama.com) with a model, e.g. `ollama pull qwen2.5:7b-instruct`

## Installation

```bash
cd aoda-shield
python3 -m venv .venv            # or: python3 -m virtualenv .venv
.venv/bin/pip install -r backend/requirements.txt

cd node_engines
PUPPETEER_SKIP_DOWNLOAD=1 PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm install   # with Node 22
cd ..

cp .env.example .env             # then edit: NODE_BINARY, email settings, Ollama model…
```

`node_engines/package.json` pins the engine packages. Installation skips the browser downloads
and uses the system Chrome instead.

## Running

```bash
ollama serve &                                   # if AI_REQUIRED=true
.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000 --loop asyncio   # dev; production: ./start.sh
# --loop asyncio: safer for Playwright than uvloop (uvicorn's default when installed); start.sh does the same
```

* Scan page: http://127.0.0.1:8000/
* API docs (OpenAPI/Swagger): http://127.0.0.1:8000/docs
* Health check: `GET /api/health` (browser, engines, Ollama, email)

## Frontend and API

Approved design: **Glass, Light Mode** (`frontend/css/app.css`).

The scan page is a single form: **Your name, Phone number, Website URL, Email address** and an optional
"Always run a fresh scan" (Google reCAPTCHA v2 is shown in the form when `RECAPTCHA_ENABLED=true`).
When the scan finishes, the consolidated report (PDF + Markdown) and the seven individual engine reports are
e-mailed to the address entered. If a report for the website already exists it is re-sent instead, unless a fresh
scan is requested. (The step-by-step wizard with e-mail verification and `dashboard.html` is paused; its API
endpoints below are kept.)

Engines are shown only by their product names – Sentinel, Bastion, Polaris, Pathfinder, Beacon, Atlas and Insight (`backend/config.py` `ENGINE_BRANDS`, overridable with `ENGINE_ALIASES`). The UI, API, progress messages, reports, report file names and e-mails never use the underlying engine names (`backend/utils/branding.py` rewrites engine output text before it is written). Reports created earlier can be rebranded with `tools/rebrand_reports.py`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/config` | Branding, limits, engine aliases, reCAPTCHA site key |
| POST | `/api/scans` | `{user_name, phone, website_url, email, force_rescan, captcha_token}` → `{scan_id, access_token, message, …}`; report e-mailed when ready |
| GET | `/api/scans/{id}` | Progress / summary (header `X-Scan-Token: <access_token>`) |
| POST | `/api/scans/{id}/unlock` | `{user_name, email, phone}` → verification e-mail (header `X-Scan-Token`) |
| GET | `/api/auth/verify?token=…` | E-mail link: sets the session cookie, redirects to `/dashboard.html` |
| POST | `/api/auth/login-link` | `{email}` – sign-in link for returning users (same answer for unknown addresses) |
| POST | `/api/auth/logout` | Clear the session |
| GET | `/api/me`, `/api/me/reports` | Signed-in user and their reports |
| GET | `/api/me/reports/{id}/files/{file_id}` | Download `consolidated_pdf`, `consolidated_md` or `engine_1` … `engine_7` |
| GET | `/api/health` | Service status |

The client design package in `design/` is generated from the frontend with `python3 tools/build_design.py`
(same code, demo data instead of the API).

## Output and scan history (no database)

There is no database. Each website gets a folder named after its normalised URL, holding a
`file_history.json` and one `scan_NNN` folder per real scan:

```
output/<site>/                    e.g. example_com/ or example_com_shop/
  file_history.json               history of every request for this website
  scan_001/
    crawl.json                    pages found / skipped / errors
    engine_reports/<engine>.md    one report per engine (7)
    engine_reports/raw/<engine>.json  unmodified engine output (evidence)
    work/                         engine runner inputs/outputs
    consolidated_report.md
    consolidated_report.pdf
```

`file_history.json`:

```json
{
  "name": "Example Website",
  "url": "https://example.com",
  "normalized_url": "https://example.com/",
  "history": [
    {"scan_id": "...", "email": "user@example.com", "cc_email": ["boss@example.com"],
     "timestamp": "2026-11-16T10:30:00+00:00", "status": "Completed",
     "report_path": "scan_001/consolidated_report.pdf", "...": "progress, issue counts, engine status"},
    {"scan_id": "...", "email": "another@example.com", "timestamp": "...", "status": "Completed",
     "report_path": "scan_001/consolidated_report.pdf", "reused_from_scan_id": "..."}
  ]
}
```

Statuses: `Started`, `In Progress`, `Completed`, `Failed`.

Writes are safe under concurrency:
* each update takes a per-site thread lock plus an exclusive `flock` on `.history.lock`;
* the file is written to a temporary file and atomically renamed into place;
* a corrupt file is kept as `file_history.corrupt-*.json`, never overwritten.

Paths in the history file are relative and are never returned by the API. Logs go to `data/logs/`.

## How consolidation works

1. **Locator pass:** every CSS selector is resolved in the live page to a canonical XPath, so that
   axe selectors, IBM/Alfa XPaths and Pa11y selectors all identify elements the same way.
2. **Element-level de-duplication:** findings on the same page and element that share a WCAG
   criterion (or the same rule ID) become one instance. Every original finding and its evidence is kept.
3. **Issue types:** instances are grouped by their most authoritative engine rule.
4. **AI (Ollama):** the model writes plain-language titles, descriptions, remediation steps and the
   executive summary, and proposes duplicate issue types. Guardrails in code:
   * merges are applied only when the issue types share a WCAG criterion and have the same automated/manual status, and instances are never dropped;
   * text for unknown IDs is ignored;
   * summaries containing numbers not in the scan statistics, or any compliance or score claim, are rejected;
   * all model output is HTML-escaped.
5. If Ollama is unavailable:
   * `AI_REQUIRED=true` (the default): the scan **fails with a clear error** and the engine reports are kept.
   * `AI_REQUIRED=false`: a deterministic report labelled "AI analysis unavailable" is produced.

Severity uses each engine's own impact rating where the engine provides one (axe, Lighthouse,
Accessibility Insights). Otherwise it is derived from the WCAG level (A → serious, AA → moderate,
AAA or unmapped → minor). The derivation is stated in every report. No composite score is
calculated; only Lighthouse's own score is shown, attributed to Lighthouse.

## Duplicate submissions

Every submission adds an entry to the website's `file_history.json`. Websites are identified by
normalised URL: lower-case host, no default port, no fragment, no trailing slash. A different path
counts as a different website.

| Situation | What happens | Message shown |
|---|---|---|
| A completed scan with an existing PDF exists | No engines, no Markdown, no PDF; the existing PDF is e-mailed to the **new** To + CC addresses | "An existing accessibility report was found. The previous report will be sent to your email." |
| A scan of the same URL is running | No second scan; the entry waits and receives the PDF when that scan finishes | "A scan of this website is already in progress…" |
| No report, or only failed/incomplete scans | New scan → 7 engine reports → consolidated MD → PDF → e-mail | "Your accessibility scan has started." |

* The check-and-insert happens atomically under the site lock, so simultaneous identical submissions start only one scan.
* The latest completed report is reused until a manual rescan: the "Always run a fresh scan" checkbox, `force_rescan: true`, or `POST /api/scans/{id}/rescan`.

## Security

* Only http/https URLs are accepted, without credentials, and only on allowed ports. Hostnames must
  resolve exclusively to public IPs. Localhost, RFC 1918, link-local, CGNAT, metadata endpoints
  (169.254.169.254, `metadata.google.internal`, …) and `.internal`/`.local` names are blocked.
* **Egress proxy:** every browser process (Playwright, Puppeteer, Lighthouse and ai-scan through a
  Chrome wrapper) is forced through a local filtering proxy (`--proxy-bypass-list=<-loopback>`). The
  proxy checks the destination of every request, including redirects, sub-resources and WebSockets,
  and connects to the exact IP it validated, which defeats DNS rebinding.
* Each page loads in a fresh browser context with service workers and downloads blocked.
* Report Markdown escapes all untrusted text; the UI applies a strict CSP (no inline script).
* PDF downloads are limited to files inside `OUTPUT_DIR`. Scan submission is rate-limited per client.
* Credentials are configured only through `.env`.

## Branding

The UI, PDF and emails use the **Invinci** brand from `frontend/assets/Invinci Brand Book.pdf`:

* `frontend/assets/invinci-logo.png` is the full logo, extracted unmodified from the brand book's vector artwork (transparent background).
* `invinci-mark.png` and `favicon.png` are the swirl mark.
* Colours: primary blue `#015181`; orange `#f68b1f`, used only for decorative accents because orange on white is below WCAG AA contrast for text.
* The logo is always shown on white, never recoloured or stretched, as the brand book requires. That is why the sidebar and PDF cover are white.
* The brand typeface (Researcher) is a display face that isn't freely distributed. The UI and PDF use legible system fonts instead.

Settings: `BRAND_LOGO_PATH`, `BRAND_MARK_PATH`, `BRAND_COMPANY_NAME`, `BRAND_PRIMARY_COLOR`, `BRAND_ACCENT_COLOR`.

## Tests

```bash
.venv/bin/python -m pytest
```

The tests cover:
* URL/SSRF validation and the egress proxy;
* every engine parser;
* consolidation and merge validation;
* Ollama error handling and guardrails;
* Markdown escaping and PDF rendering;
* API validation, report reuse rules and path-traversal protection;
* SMTP delivery with CC and attachment (against a local SMTP server).

## Known limitations

* Automated engines find only part of all accessibility barriers. Reports say so and include
  manual-review guidance.
* Pages behind login, or reachable only through user interaction, are not crawled.
* Lighthouse and Accessibility Insights both run axe-core, so they overlap heavily with axe-core.
