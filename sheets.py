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

HEADER_BG = {"red": 0.118, "green": 0.302, "blue": 0.231}  # dark forest green
BAND_EVEN_BG = {"red": 1.0, "green": 1.0, "blue": 1.0}
BAND_ODD_BG = {"red": 0.961, "green": 0.976, "blue": 0.969}
WHITE = {"red": 1.0, "green": 1.0, "blue": 1.0}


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


def _is_empty_sheet(ws: gspread.Worksheet) -> bool:
    return not any(any(c.strip() for c in r) for r in ws.get_all_values())


def _style_worksheet(
    sh: gspread.Spreadsheet,
    ws: gspread.Worksheet,
    num_rows: int,
    num_cols: int,
    add_filter: bool = True,
) -> None:
    """Apply header styling, alternating row shading, filter, freeze, and auto-resized columns."""
    sheet_id = ws.id
    last_col_a1 = rowcol_to_a1(1, num_cols)

    ws.freeze(rows=1)
    ws.format(
        f"A1:{last_col_a1}",
        {
            "backgroundColor": HEADER_BG,
            "textFormat": {"foregroundColor": WHITE, "bold": True, "fontFamily": "Roboto", "fontSize": 10},
            "verticalAlignment": "MIDDLE",
        },
    )
    if num_rows > 1:
        ws.format(
            f"A2:{rowcol_to_a1(num_rows, num_cols)}",
            {
                "textFormat": {"fontFamily": "Roboto", "fontSize": 10},
                "verticalAlignment": "MIDDLE",
                "wrapStrategy": "WRAP",
            },
        )

    # Remove any existing banded ranges on this tab so re-runs stay idempotent
    meta = sh.fetch_sheet_metadata()
    requests: List[dict] = []
    for sheet_meta in meta.get("sheets", []):
        if sheet_meta.get("properties", {}).get("sheetId") == sheet_id:
            for br in sheet_meta.get("bandedRanges", []):
                requests.append({"deleteBanding": {"bandedRangeId": br["bandedRangeId"]}})

    requests.extend([
        {
            "updateDimensionProperties": {
                "range": {"sheetId": sheet_id, "dimension": "ROWS", "startIndex": 0, "endIndex": 1},
                "properties": {"pixelSize": 34},
                "fields": "pixelSize",
            }
        },
        {
            "addBanding": {
                "bandedRange": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": 0,
                        "endRowIndex": max(num_rows, 2),
                        "startColumnIndex": 0,
                        "endColumnIndex": num_cols,
                    },
                    "rowProperties": {
                        "headerColor": HEADER_BG,
                        "firstBandColor": BAND_EVEN_BG,
                        "secondBandColor": BAND_ODD_BG,
                    },
                }
            }
        },
        {
            "autoResizeDimensions": {
                "dimensions": {
                    "sheetId": sheet_id,
                    "dimension": "COLUMNS",
                    "startIndex": 0,
                    "endIndex": num_cols,
                }
            }
        },
    ])

    # Ensure key columns (especially Date / Book-Page) never wrap mid-value after auto-resize
    if num_cols == 8:
        min_widths = [220, 220, 150, 110, 110, 260, 190, 140]
        for idx, px in enumerate(min_widths):
            requests.append({
                "updateDimensionProperties": {
                    "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": idx, "endIndex": idx + 1},
                    "properties": {"pixelSize": px},
                    "fields": "pixelSize",
                }
            })

    if add_filter:
        requests.append({
            "setBasicFilter": {
                "filter": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": 0,
                        "endRowIndex": max(num_rows, 2),
                        "startColumnIndex": 0,
                        "endColumnIndex": num_cols,
                    }
                }
            }
        })

    sh.batch_update({"requests": requests})


def export_to_sheet(
    records: List[Dict[str, str]],
    columns: List[str],
    run_info: Dict[str, str],
    sheet_id: Optional[str] = None,
    worksheet_title: str = "Land Records",
) -> str:
    """Append new (non-duplicate) records to the sheet, style it cleanly, make it
    'anyone with the link can view', and return the sheet URL."""
    gc = _authorize()

    if sheet_id:
        sh = gc.open_by_key(sheet_id)
        try:
            ws = sh.worksheet(worksheet_title)
        except gspread.WorksheetNotFound:
            first = sh.sheet1
            if first.title == "Sheet1" and _is_empty_sheet(first):
                ws = first
                ws.update_title(worksheet_title)
            else:
                ws = sh.add_worksheet(title=worksheet_title, rows=2, cols=len(columns))
    else:
        sh = gc.create(f"SearchIQS Ashford CT - Land Records ({run_info['To date']})")
        ws = sh.sheet1
        ws.update_title(worksheet_title)

    existing = ws.get_all_values()
    if not existing or existing[0] != columns:
        rows_to_write = [columns] + [[rec.get(col, "") for col in columns] for rec in records]
        ws.clear()
        ws.resize(rows=max(len(rows_to_write), 2), cols=len(columns))
        ws.update(values=rows_to_write, range_name="A1")
        total_rows = len(rows_to_write)
        added = len(records)
    else:
        seen = {tuple(row[: len(columns)]) for row in existing[1:]}
        new_rows = []
        for rec in records:
            row = [rec.get(col, "") for col in columns]
            key = tuple(row)
            if key not in seen:
                seen.add(key)
                new_rows.append(row)
        if new_rows:
            ws.append_rows(new_rows, value_input_option="RAW")
        total_rows = len(existing) + len(new_rows)
        added = len(new_rows)

    _style_worksheet(sh, ws, total_rows, len(columns), add_filter=True)

    # small second tab so a reviewer can see which (dynamic) date range this run used
    info = dict(run_info)
    info["New rows appended"] = str(added)
    info["Total rows in sheet"] = str(max(total_rows - 1, 0))
    info_rows = [["Field", "Value"]] + [[k, v] for k, v in info.items()]
    try:
        info_ws = sh.worksheet("Run Info")
        info_ws.clear()
    except gspread.WorksheetNotFound:
        info_ws = sh.add_worksheet(title="Run Info", rows=len(info_rows), cols=2)
    info_ws.update(values=info_rows, range_name="A1")
    _style_worksheet(sh, info_ws, len(info_rows), 2, add_filter=False)

    # remove default blank "Sheet1" if it's still sitting empty in front of our data tab
    if sheet_id:
        try:
            blank = sh.worksheet("Sheet1")
            if blank.id != ws.id and _is_empty_sheet(blank):
                sh.del_worksheet(blank)
        except gspread.WorksheetNotFound:
            pass

    # read access for anyone with the link (needs permission to change sharing on the sheet)
    try:
        sh.share(None, perm_type="anyone", role="reader")
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not set public read access (%s). Share the sheet manually: Anyone with the link -> Viewer.", exc)

    # optional: give a human account edit access to a sheet the service account created
    email = os.getenv("SHARE_WITH_EMAIL")
    if email and not sheet_id:
        sh.share(email, perm_type="user", role="writer", notify=False)

    log.info("Exported %d new row(s) (%d total) to %s", added, max(total_rows - 1, 0), sh.url)
    return sh.url


def utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
