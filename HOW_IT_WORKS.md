# How This Project Works (Architecture & Stack Guide)

This guide explains every file, library, and step in the **SearchIQS Ashford, CT Land Records Scraper** so you can understand, maintain, and demo it confidently.

---

## 1. Tech Stack & Why Each Library Was Used

| Tool / Library | Purpose | Why Used |
|---|---|---|
| **Python + `requests`** | HTTP client (`Session`) | Plain HTTP requests without browser automation (required by assignment). `Session` automatically keeps `ASP.NET_SessionId` cookies across steps. |
| **`beautifulsoup4` + `lxml`** | HTML parser | Extracts hidden ASP.NET form fields (`__VIEWSTATE`, `__EVENTVALIDATION`), dropdown values, and results table rows. |
| **`gspread` + `google-auth`** | Google Sheets API | Authenticates via a Google Service Account and appends non-duplicate rows, applies table styling, and sets public read-only (`Viewer`) sharing. |
| **`python-dotenv`** | Environment config | Loads secrets (`CF_CLEARANCE`, `SHEET_ID`, `PROXY_URL`, etc.) from `.env` without hardcoding them in source code. |
| **`FastAPI` + `uvicorn`** | Web Control UI & API | Serves the dashboard (`templates/index.html`) and JSON endpoints (`/api/status`, `/api/run`, `/api/schedules`, `/api/preview`, `/api/csv`). |
| **`APScheduler`** | Cron & one-time scheduler | Python equivalent of `node-cron` (`CronTrigger.from_crontab("* * * * *")`) plus `DateTrigger` for one-off runs. |
| **`PM2` + `ngrok`** | Background runner & tunnel | Keeps `uvicorn` and `ngrok` running together in one command (`pm2 start ecosystem.config.cjs`) and exposes `localhost:8000` publicly. |

---

## 2. File-by-File Breakdown

* **[searchiqs.py](file:///c:/Users/sujal/OneDrive/Desktop/searchiqs-ashford-scraper/searchiqs.py)** — The core scraper (`SearchIQSClient`):
  1. `start_guest_session()`: `GET /CTASH/` → parses `<form id="form1">` → `POST` with `__EVENTTARGET=btnGuestLogin` ("Search Records as Guest").
  2. `select_document_group()`: Finds `"LAND RECORDS"` in `cboDocGroup` → `POST` auto-postback so Land-Records-specific fields load.
  3. `run_search()`: Fills `txtFromDate` (`today - N days`) and `txtThruDate` (`today`) in `MM/DD/YYYY` format → `POST` `cmdSearch`.
  4. `scrape()`: Loops through every page using `find_next_page_action()` (`__EVENTARGUMENT=Page$N`), parses the 8 columns via `parse_results()`, and stops when no next page exists (with a duplicate-page loop guard).
* **[main.py](file:///c:/Users/sujal/OneDrive/Desktop/searchiqs-ashford-scraper/main.py)** — CLI entrypoint (`python main.py`):
  * Computes dynamic dates at runtime (`date.today()` and `date.today() - timedelta(days=args.days)`).
  * Calls `SearchIQSClient.scrape()`, saves CSV backup to `output/`, and calls `sheets.export_to_sheet()`.
* **[sheets.py](file:///c:/Users/sujal/OneDrive/Desktop/searchiqs-ashford-scraper/sheets.py)** — Google Sheets exporter (`export_to_sheet`):
  * Authorizes via `GOOGLE_SERVICE_ACCOUNT_JSON` (env var) or `service_account.json` (local file).
  * Reads existing rows in **`Land Records`** and **appends only new (non-duplicate) rows**.
  * Applies header styling, zebra striping, frozen header row, column filter dropdowns, and minimum column widths.
  * Updates **`Run Info`** tab with run metadata and ensures public **Anyone with the link → Viewer** read access.
* **[app.py](file:///c:/Users/sujal/OneDrive/Desktop/searchiqs-ashford-scraper/app.py)** — Web Control UI backend:
  * Runs scrapes in a background thread (`_run_lock` prevents overlapping runs).
  * Captures live logs into an in-memory ring buffer (`_log_buffer`).
  * Persists user-created cron/one-time schedules in `schedules.json` and restores them on startup.
* **[templates/index.html](file:///c:/Users/sujal/OneDrive/Desktop/searchiqs-ashford-scraper/templates/index.html)** — Single-page dashboard:
  * Dark/Light mode toggle, live-calculated date window, Quick Test & Run Now, 5-field Cron builder with presets, Active Schedules table, Live Logs, CSV Download, and searchable Records Preview.
* **[ecosystem.config.cjs](file:///c:/Users/sujal/OneDrive/Desktop/searchiqs-ashford-scraper/ecosystem.config.cjs)** — PM2 config that runs both `uvicorn` (`searchiqs-ui`) and `ngrok` (`searchiqs-ngrok`) in the background.

---

## 3. End-to-End Data Flow

```text
User / Cron Schedule
        │
        ▼
  app.py / main.py  ──(computes today - N days -> today)──▶  SearchIQSClient (searchiqs.py)
                                                                    │
                                              (US VPN + cf_clearance + ASP.NET __VIEWSTATE POSTs)
                                                                    │
                                                                    ▼
                                                            164+ Land Records
                                                           /                 \
                                                          ▼                   ▼
                                              output/*.csv        sheets.py (Google Sheets API)
                                                                  - Deduplicated append
                                                                  - Dark-green table styling
                                                                  - Public Viewer link
```

---

## 4. Network / Cloudflare Note

* SearchIQS requires a **US IP** and protects the portal with **Cloudflare**.
* Datacenter IPs (Render, AWS, free Webshare proxies) are challenged by Cloudflare (`HTTP 403`) even with `cf_clearance`, because Cloudflare checks the TLS fingerprint on datacenter IPs.
* Running locally behind a **US VPN** (e.g. Windscribe) with a matching `CF_CLEARANCE` in `.env` and exposing the dashboard via **PM2 + ngrok** lets anyone access the live control panel remotely while keeping the scraper working reliably.
