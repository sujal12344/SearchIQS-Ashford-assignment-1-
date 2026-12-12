#!/usr/bin/env python3
"""Scrape Ashford, CT land records (last N days) from SearchIQS and export them to a Google Sheet."""
from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
from datetime import date, timedelta
from pathlib import Path

from dotenv import load_dotenv

from searchiqs import BASE_URL, COLUMNS, ScraperError, SearchIQSClient


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--days", type=int, default=80, help="look-back window: From Date = today - DAYS (default 80)")
    p.add_argument("--proxy", default=os.getenv("PROXY_URL") or None,
                   help="optional US proxy, e.g. http://user:pass@host:port (not needed when a US VPN is on)")
    p.add_argument("--cf-clearance", default=os.getenv("CF_CLEARANCE") or None,
                   help="Cloudflare cf_clearance cookie value (or set CF_CLEARANCE in .env)")
    p.add_argument("--user-agent", default=os.getenv("USER_AGENT") or None,
                   help="User-Agent header matching the browser that obtained CF_CLEARANCE")
    p.add_argument("--delay", type=float, default=1.0, help="seconds between requests (default 1.0)")
    p.add_argument("--max-pages", type=int, default=500, help="safety cap on result pages")
    p.add_argument("--csv", help="CSV backup path (default: output/land_records_<from>_<to>.csv)")
    p.add_argument("--no-sheet", action="store_true", help="skip the Google Sheets export")
    p.add_argument("--sheet-id", default=os.getenv("SHEET_ID") or None,
                   help="existing Google Sheet ID to write into (default: create a new sheet)")
    p.add_argument("--debug", action="store_true", help="save every HTML response into ./debug")
    p.add_argument("--skip-ip-check", action="store_true", help="do not print the exit IP/country")
    p.add_argument("--base-url", default=BASE_URL, help=argparse.SUPPRESS)
    return p.parse_args(argv)


def write_csv(records, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(records)


def main(argv=None) -> int:
    load_dotenv()
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    log = logging.getLogger("main")

    # Dynamic dates: never hard-coded.
    date_to = date.today()
    date_from = date_to - timedelta(days=args.days)
    log.info("Date range: %s -> %s (%d days)", date_from.strftime("%m/%d/%Y"), date_to.strftime("%m/%d/%Y"), args.days)

    extra_cookies = {}
    if os.getenv("ASP_NET_SESSION_ID"):
        extra_cookies["ASP.NET_SessionId"] = os.getenv("ASP_NET_SESSION_ID")

    client = SearchIQSClient(
        base_url=args.base_url,
        proxy=args.proxy,
        delay=args.delay,
        debug_dir="debug" if args.debug else None,
        cf_clearance=args.cf_clearance,
        cookies=extra_cookies or None,
        user_agent=args.user_agent,
    )
    if not args.skip_ip_check:
        client.check_exit_ip()

    try:
        records = client.scrape(date_from, date_to, max_pages=args.max_pages)
    except ScraperError as exc:
        log.error("%s", exc)
        return 1

    dupes = len(records) - len({tuple(r.values()) for r in records})
    if dupes:
        log.warning("%d duplicate rows in the result (kept as-is)", dupes)

    csv_path = Path(args.csv) if args.csv else Path("output") / f"land_records_{date_from}_{date_to}.csv"
    write_csv(records, csv_path)
    log.info("CSV saved: %s (%d rows)", csv_path, len(records))

    if args.no_sheet:
        return 0

    from sheets import export_to_sheet, utc_now_str  # imported lazily so --no-sheet needs no Google libs

    run_info = {
        "Source": args.base_url,
        "Document Group": "LAND RECORDS",
        "From date": date_from.strftime("%m/%d/%Y"),
        "To date": date_to.strftime("%m/%d/%Y"),
        "Rows": str(len(records)),
        "Scraped at": utc_now_str(),
    }
    try:
        url = export_to_sheet(records, COLUMNS, run_info, sheet_id=args.sheet_id)
    except PermissionError:
        log.error(
            "Google Sheets export failed: PermissionError (share the sheet with your service account email as Editor). "
            "CSV backup is at %s",
            csv_path,
        )
        return 2
    except Exception as exc:  # noqa: BLE001
        log.error("Google Sheets export failed: %s: %s (CSV backup is at %s)", type(exc).__name__, exc, csv_path)
        return 2
    print(f"\nGoogle Sheet: {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
