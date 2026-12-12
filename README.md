# SearchIQS Ashford, CT – Land Records Scraper

Scrapes the last **80 days** of *Land Records* from <https://www.searchiqs.com/CTASH/> and exports them to a Google Sheet (anyone with the link can view).

Pure HTTP (`requests` + `BeautifulSoup`) – **no Selenium / Playwright / Puppeteer / real browser**.

Extracted columns: `Party 1, Party 2, Type, Book-Page, Date, Description, Additional Description, Related`

## How it works

The site is ASP.NET WebForms, so each "click" is a form POST carrying the hidden `__VIEWSTATE` fields of the previous response:

1. `GET /CTASH/` → `POST` with `__EVENTTARGET=btnGuestLogin` (Search Records as Guest)
2. `POST` Document Group = **LAND RECORDS** (the dropdown auto-posts back)
3. `POST` From Date = `today - 80 days`, Thru Date = `today` (`mm/dd/yyyy`, computed at runtime) + Search
4. Follow the pager (`Page$N` postbacks) until there is no next page; parse every page

The site only accepts US traffic, so **run it behind a US VPN** (or pass a US proxy with `--proxy`).

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then fill in the values
```

### Google Sheets (one-time)

1. Google Cloud Console → create a project → enable **Google Sheets API** and **Google Drive API**.
2. IAM & Admin → Service Accounts → create one → Keys → *Add key → JSON* → save as `service_account.json` in this folder (it is git-ignored).
3. *(Recommended)* Create an empty Google Sheet yourself, share it with the service account's e-mail (Editor), and put its ID in `.env` as `SHEET_ID`. Without `SHEET_ID` the script creates a new sheet.
4. The script sets *Anyone with the link → Viewer* automatically (if that fails, set it manually).

## Run

Turn on a **US VPN**, then:

```bash
python main.py                  # scrape + CSV backup + Google Sheet
python main.py --no-sheet       # scrape + CSV only
python main.py --debug          # also save every HTML response in ./debug (for troubleshooting)
python main.py --days 30 --proxy http://user:pass@us-proxy:8080
```

Output: the Google Sheet URL is printed at the end; a CSV copy is saved in `output/`.

### Web Control UI & Scheduler

```bash
uvicorn app:app --host 0.0.0.0 --port 8000
```

Open <http://localhost:8000> to:
- Trigger manual test runs (`Look-back Days`, `Max Pages`, optional `CF_CLEARANCE` override) and view live logs.
- Create customizable schedules (once, periodic interval, daily, twice daily, weekly, monthly, or custom cron) with pause/resume/delete controls.

### Deploying (Render / Railway / US VPS)

1. Push the repo to GitHub (`.env` and `service_account.json` are git-ignored—never commit them).
2. On your host, set these **Environment Variables**:
   - `GOOGLE_SERVICE_ACCOUNT_JSON` = full JSON contents of `service_account.json`
   - `SHEET_ID` = your Google Sheet ID
   - `PROXY_URL` = US proxy URL (if the host's IP is non-US or blocked)
   - `CF_CLEARANCE` & `USER_AGENT` = only if Cloudflare challenges that host's exit IP
3. Start command (also in `Procfile`): `uvicorn app:app --host 0.0.0.0 --port $PORT`

| Option / env | Meaning |
|---|---|
| `--days` | look-back window, default 80 (`From Date = today - days`) |
| `--proxy` / `PROXY_URL` | optional US proxy (not needed if the machine is on a US VPN) |
| `--cf-clearance` / `CF_CLEARANCE` | Cloudflare `cf_clearance` cookie copied from a browser session on the same IP |
| `--user-agent` / `USER_AGENT` | `User-Agent` header matching the browser that obtained `CF_CLEARANCE` |
| `--sheet-id` / `SHEET_ID` | write into an existing sheet |
| `--delay` | seconds between requests (default 1.0) |
| `GOOGLE_SERVICE_ACCOUNT_FILE` / `GOOGLE_SERVICE_ACCOUNT_JSON` | credentials (file path or the whole JSON) |

## Troubleshooting

- **"blocked or challenged (HTTP 403)"** – the exit IP or session is challenged by Cloudflare: check the VPN (the script logs the exit IP/country at start), or open the site in a browser on the same IP, copy the `cf_clearance` cookie and `User-Agent` into `.env` (`CF_CLEARANCE` / `USER_AGENT`), and retry.
- **"Results table not found"** – run with `--debug` and check `debug/*.html`; the parser is in `searchiqs.py → parse_results()`.
- **Google errors** – make sure both APIs are enabled and the sheet is shared with the service account.
