"""Export scraped records to a Google Sheet (service account + gspread) and make it readable via link."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Dict, List, Optional

import gspread
from google.oauth2.service_account import Credentials
from gspread.utils import rowcol_to_a1

log = logging.getLogger("sheets")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


def _authorize() -> gspread.Client:
    """Credentials come from GOOGLE_SERVICE_ACCOUNT_JSON (whole JSON, handy for CI/hosting)
    or from the file named in GOOGLE_SERVICE_ACCOUNT_FILE (default: service_account.json)."""
    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    if raw:
        creds = Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
    else:
        path = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json")
        if not os.path.exists(path):
            raise FileNotFoundError(
                f"Google credentials not found: '{path}'. Create a service-account key (see README) "
                "or set GOOGLE_SERVICE_ACCOUNT_JSON."
            )
        creds = Credentials.from_service_account_file(path, scopes=SCOPES)
    return gspread.authorize(creds)


def export_to_sheet(
    records: List[Dict[str, str]],
    columns: List[str],
    run_info: Dict[str, str],
    sheet_id: Optional[str] = None,
    worksheet_title: str = "Land Records",
) -> str:
    """Write the records (header + rows) to the sheet, make it 'anyone with the link can view',
    and return the sheet URL. Uses `sheet_id` if given, otherwise creates a new spreadsheet."""
    gc = _authorize()

    if sheet_id:
        sh = gc.open_by_key(sheet_id)
        try:
            ws = sh.worksheet(worksheet_title)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=worksheet_title, rows=2, cols=len(columns))
    else:
        sh = gc.create(f"SearchIQS Ashford CT - Land Records ({run_info['To date']})")
        ws = sh.sheet1
        ws.update_title(worksheet_title)

    values = [columns] + [[rec.get(col, "") for col in columns] for rec in records]
    ws.clear()
    ws.resize(rows=max(len(values), 2), cols=len(columns))
    ws.update(values=values, range_name="A1")  # RAW input: "12-45" / "12/01/2026" stay text
    ws.freeze(rows=1)
    ws.format(f"A1:{rowcol_to_a1(1, len(columns))}", {"textFormat": {"bold": True}})

    # small second tab so a reviewer can see which (dynamic) date range this run used
    info_rows = [["Field", "Value"]] + [[k, v] for k, v in run_info.items()]
    try:
        info_ws = sh.worksheet("Run Info")
        info_ws.clear()
    except gspread.WorksheetNotFound:
        info_ws = sh.add_worksheet(title="Run Info", rows=len(info_rows), cols=2)
    info_ws.update(values=info_rows, range_name="A1")

    # read access for anyone with the link (needs permission to change sharing on the sheet)
    try:
        sh.share(None, perm_type="anyone", role="reader")
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not set public read access (%s). Share the sheet manually: Anyone with the link -> Viewer.", exc)

    # optional: give a human account edit access to a sheet the service account created
    email = os.getenv("SHARE_WITH_EMAIL")
    if email and not sheet_id:
        sh.share(email, perm_type="user", role="writer", notify=False)

    log.info("Exported %d rows to %s", len(records), sh.url)
    return sh.url


def utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
