"""Web control panel and customizable scheduler for the SearchIQS Ashford CT scraper."""
from __future__ import annotations

import csv
import json
import logging
import os
import threading
import uuid
from collections import deque
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from main import write_csv
from searchiqs import BASE_URL, COLUMNS, ScraperError, SearchIQSClient
from sheets import export_to_sheet, utc_now_str

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
TEMPLATE_PATH = BASE_DIR / "templates" / "index.html"
SCHEDULES_FILE = BASE_DIR / "schedules.json"

log = logging.getLogger("app")
_log_buffer: Deque[str] = deque(maxlen=400)
_log_lock = threading.Lock()
_run_lock = threading.Lock()


class _BufferHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        with _log_lock:
            _log_buffer.append(msg)


def _setup_logging() -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s [%(name)s] %(message)s", datefmt="%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(isinstance(h, _BufferHandler) for h in root.handlers):
        bh = _BufferHandler()
        bh.setFormatter(fmt)
        root.addHandler(bh)
    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, _BufferHandler) for h in root.handlers):
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


_setup_logging()

run_state: Dict[str, Any] = {
    "running": False,
    "status": "idle",
    "last_started_at": None,
    "last_finished_at": None,
    "last_rows": None,
    "last_csv": None,
    "last_sheet_url": (
        f"https://docs.google.com/spreadsheets/d/{os.getenv('SHEET_ID')}" if os.getenv("SHEET_ID") else None
    ),
    "last_error": None,
    "last_trigger": None,
}

scheduler = BackgroundScheduler()


# --------------------------------------------------------------------------------------
# Scraper execution
# --------------------------------------------------------------------------------------
def execute_scrape(
    days: int = 80,
    max_pages: int = 500,
    no_sheet: bool = False,
    cf_clearance: Optional[str] = None,
    trigger: str = "manual",
) -> None:
    if not _run_lock.acquire(blocking=False):
        log.warning("Skipped %s run because another scrape is already running.", trigger)
        return

    run_state.update(
        running=True,
        status="running",
        last_started_at=utc_now_str(),
        last_error=None,
        last_trigger=trigger,
    )
    try:
        load_dotenv(override=False)
        date_to = date.today()
        date_from = date_to - timedelta(days=days)
        log.info("[%s] Date range: %s -> %s (%d days)", trigger, date_from.strftime("%m/%d/%Y"), date_to.strftime("%m/%d/%Y"), days)

        extra_cookies = {}
        if os.getenv("ASP_NET_SESSION_ID"):
            extra_cookies["ASP.NET_SessionId"] = os.getenv("ASP_NET_SESSION_ID", "")

        client = SearchIQSClient(
            base_url=BASE_URL,
            proxy=os.getenv("PROXY_URL") or None,
            delay=1.0,
            cf_clearance=cf_clearance or os.getenv("CF_CLEARANCE") or None,
            cookies=extra_cookies or None,
            user_agent=os.getenv("USER_AGENT") or None,
        )
        client.check_exit_ip()
        records = client.scrape(date_from, date_to, max_pages=max_pages)

        csv_path = BASE_DIR / "output" / f"land_records_{date_from}_{date_to}.csv"
        write_csv(records, csv_path)
        log.info("CSV saved: %s (%d rows)", csv_path.relative_to(BASE_DIR), len(records))
        run_state["last_rows"] = len(records)
        run_state["last_csv"] = str(csv_path.relative_to(BASE_DIR))

        if not no_sheet:
            run_info = {
                "Source": BASE_URL,
                "Document Group": "LAND RECORDS",
                "From date": date_from.strftime("%m/%d/%Y"),
                "To date": date_to.strftime("%m/%d/%Y"),
                "Rows": str(len(records)),
                "Scraped at": utc_now_str(),
            }
            url = export_to_sheet(records, COLUMNS, run_info, sheet_id=os.getenv("SHEET_ID") or None)
            run_state["last_sheet_url"] = url

        run_state["status"] = "success"
    except ScraperError as exc:
        log.error("Scraper error: %s", exc)
        run_state["status"] = "error"
        run_state["last_error"] = str(exc)
    except Exception as exc:  # noqa: BLE001
        msg = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        log.error("Run failed: %s", msg)
        run_state["status"] = "error"
        run_state["last_error"] = msg
    finally:
        run_state["running"] = False
        run_state["last_finished_at"] = utc_now_str()
        _run_lock.release()


# --------------------------------------------------------------------------------------
# Schedule persistence & triggers
# --------------------------------------------------------------------------------------
class RunRequest(BaseModel):
    days: int = Field(default=80, ge=1, le=3650)
    max_pages: int = Field(default=500, ge=1, le=2000)
    no_sheet: bool = False
    cf_clearance: Optional[str] = None


class ScheduleRequest(BaseModel):
    name: str = Field(default="Scheduled Scrape", min_length=1, max_length=80)
    mode: str = Field(pattern="^(once|interval|daily|twice_daily|weekly|monthly|cron)$")
    timezone: str = "America/New_York"
    run_at: Optional[str] = None          # ISO datetime for "once"
    interval_value: int = Field(default=6, ge=1, le=10080)
    interval_unit: str = Field(default="hours", pattern="^(minutes|hours)$")
    time1: str = "08:00"                  # HH:MM
    time2: str = "20:00"                  # HH:MM (for twice_daily)
    day_of_week: str = "mon"              # mon..sun (for weekly)
    day_of_month: int = Field(default=1, ge=1, le=28)
    cron_expr: Optional[str] = None       # 5-field cron (for cron)
    days: int = Field(default=80, ge=1, le=3650)
    max_pages: int = Field(default=500, ge=1, le=2000)
    no_sheet: bool = False


def _parse_hhmm(val: str) -> tuple[int, int]:
    parts = val.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid time '{val}', expected HH:MM")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"Time out of range: '{val}'")
    return h, m


def _build_triggers(req: ScheduleRequest) -> List[Any]:
    tz = ZoneInfo(req.timezone)
    if req.mode == "once":
        if not req.run_at:
            raise ValueError("run_at is required for 'once' mode")
        dt = datetime.fromisoformat(req.run_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return [DateTrigger(run_date=dt)]
    if req.mode == "interval":
        kw = {req.interval_unit: req.interval_value}
        return [IntervalTrigger(**kw, timezone=tz)]
    if req.mode == "daily":
        h, m = _parse_hhmm(req.time1)
        return [CronTrigger(hour=h, minute=m, timezone=tz)]
    if req.mode == "twice_daily":
        h1, m1 = _parse_hhmm(req.time1)
        h2, m2 = _parse_hhmm(req.time2)
        return [
            CronTrigger(hour=h1, minute=m1, timezone=tz),
            CronTrigger(hour=h2, minute=m2, timezone=tz),
        ]
    if req.mode == "weekly":
        h, m = _parse_hhmm(req.time1)
        return [CronTrigger(day_of_week=req.day_of_week, hour=h, minute=m, timezone=tz)]
    if req.mode == "monthly":
        h, m = _parse_hhmm(req.time1)
        return [CronTrigger(day=req.day_of_month, hour=h, minute=m, timezone=tz)]
    if req.mode == "cron":
        if not req.cron_expr:
            raise ValueError("cron_expr is required for 'cron' mode")
        return [CronTrigger.from_crontab(req.cron_expr.strip(), timezone=tz)]
    raise ValueError(f"Unsupported mode: {req.mode}")


def _load_saved_schedules() -> Dict[str, dict]:
    if not SCHEDULES_FILE.exists():
        return {}
    try:
        return json.loads(SCHEDULES_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_schedules(data: Dict[str, dict]) -> None:
    SCHEDULES_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _register_schedule(sched_id: str, cfg: dict) -> None:
    req = ScheduleRequest(**cfg["params"])
    triggers = _build_triggers(req)
    for idx, trig in enumerate(triggers):
        job_id = f"{sched_id}__{idx}"
        scheduler.add_job(
            execute_scrape,
            trigger=trig,
            id=job_id,
            replace_existing=True,
            kwargs={
                "days": req.days,
                "max_pages": req.max_pages,
                "no_sheet": req.no_sheet,
                "trigger": f"schedule:{req.name}",
            },
        )
        if cfg.get("paused"):
            scheduler.pause_job(job_id)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    scheduler.start()
    saved = _load_saved_schedules()
    for sid, cfg in saved.items():
        try:
            _register_schedule(sid, cfg)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not restore schedule %s: %s", sid, exc)
    log.info("Web control UI ready (%d saved schedule(s))", len(saved))
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)


app = FastAPI(title="SearchIQS Ashford Scraper Control", lifespan=lifespan)


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return TEMPLATE_PATH.read_text(encoding="utf-8")


@app.get("/health")
def health() -> Dict[str, bool]:
    return {"ok": True}


@app.get("/favicon.ico", status_code=204)
def favicon() -> None:
    return None


def _latest_csv() -> Optional[Path]:
    out_dir = BASE_DIR / "output"
    if not out_dir.exists():
        return None
    files = sorted(out_dir.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


@app.get("/api/csv")
def download_latest_csv():
    path = _latest_csv()
    if not path:
        raise HTTPException(status_code=404, detail="No CSV generated yet.")
    return FileResponse(path, media_type="text/csv", filename=path.name)


@app.get("/api/preview")
def preview_latest_csv(limit: int = 10) -> Dict[str, Any]:
    path = _latest_csv()
    if not path:
        return {"filename": None, "total": 0, "columns": COLUMNS, "rows": []}
    with path.open("r", encoding="utf-8", newline="") as fh:
        all_rows = list(csv.DictReader(fh))
    return {
        "filename": path.name,
        "total": len(all_rows),
        "columns": COLUMNS,
        "rows": all_rows[: max(1, min(limit, 50))],
    }


@app.post("/api/logs/clear")
def clear_logs() -> Dict[str, bool]:
    with _log_lock:
        _log_buffer.clear()
    return {"ok": True}


@app.get("/api/status")
def get_status() -> Dict[str, Any]:
    saved = _load_saved_schedules()
    schedules_out = []
    for sid, cfg in saved.items():
        next_times = []
        for job in scheduler.get_jobs():
            if job.id.startswith(f"{sid}__") and job.next_run_time:
                next_times.append(job.next_run_time.isoformat())
        next_run = min(next_times) if next_times else None
        schedules_out.append({
            "id": sid,
            "name": cfg["params"]["name"],
            "mode": cfg["params"]["mode"],
            "timezone": cfg["params"]["timezone"],
            "summary": cfg.get("summary", ""),
            "paused": bool(cfg.get("paused", False)),
            "next_run": next_run,
            "days": cfg["params"]["days"],
            "no_sheet": cfg["params"]["no_sheet"],
        })

    with _log_lock:
        logs = list(_log_buffer)

    return {
        "run": run_state,
        "logs": logs,
        "schedules": schedules_out,
        "env": {
            "proxy_configured": bool(os.getenv("PROXY_URL")),
            "cf_clearance_configured": bool(os.getenv("CF_CLEARANCE")),
            "google_creds_configured": bool(
                os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
                or os.path.exists(os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json"))
            ),
            "sheet_id_configured": bool(os.getenv("SHEET_ID")),
        },
    }


@app.post("/api/run", status_code=202)
def trigger_run(req: RunRequest) -> Dict[str, str]:
    if run_state["running"]:
        raise HTTPException(status_code=409, detail="A scrape is already running.")
    t = threading.Thread(
        target=execute_scrape,
        kwargs={
            "days": req.days,
            "max_pages": req.max_pages,
            "no_sheet": req.no_sheet,
            "cf_clearance": (req.cf_clearance or "").strip() or None,
            "trigger": "manual-ui",
        },
        daemon=True,
    )
    t.start()
    return {"status": "started"}


def _summarize_schedule(req: ScheduleRequest) -> str:
    if req.mode == "once":
        return f"Once at {req.run_at} ({req.timezone})"
    if req.mode == "interval":
        return f"Every {req.interval_value} {req.interval_unit}"
    if req.mode == "daily":
        return f"Daily at {req.time1} ({req.timezone})"
    if req.mode == "twice_daily":
        return f"Twice daily at {req.time1} & {req.time2} ({req.timezone})"
    if req.mode == "weekly":
        return f"Weekly on {req.day_of_week.upper()} at {req.time1} ({req.timezone})"
    if req.mode == "monthly":
        return f"Monthly on day {req.day_of_month} at {req.time1} ({req.timezone})"
    return f"Cron: {req.cron_expr} ({req.timezone})"


@app.post("/api/schedules")
def create_schedule(req: ScheduleRequest) -> Dict[str, Any]:
    try:
        _build_triggers(req)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    sid = uuid.uuid4().hex[:8]
    saved = _load_saved_schedules()
    saved[sid] = {
        "params": req.model_dump(),
        "summary": _summarize_schedule(req),
        "paused": False,
    }
    _register_schedule(sid, saved[sid])
    _save_schedules(saved)
    log.info("Created schedule '%s': %s", req.name, saved[sid]["summary"])
    return {"id": sid, "summary": saved[sid]["summary"]}


@app.post("/api/schedules/{sched_id}/toggle")
def toggle_schedule(sched_id: str) -> Dict[str, Any]:
    saved = _load_saved_schedules()
    if sched_id not in saved:
        raise HTTPException(status_code=404, detail="Schedule not found")
    paused = not bool(saved[sched_id].get("paused", False))
    saved[sched_id]["paused"] = paused
    for job in scheduler.get_jobs():
        if job.id.startswith(f"{sched_id}__"):
            scheduler.pause_job(job.id) if paused else scheduler.resume_job(job.id)
    _save_schedules(saved)
    return {"id": sched_id, "paused": paused}


@app.delete("/api/schedules/{sched_id}")
def delete_schedule(sched_id: str) -> Dict[str, str]:
    saved = _load_saved_schedules()
    if sched_id not in saved:
        raise HTTPException(status_code=404, detail="Schedule not found")
    for job in list(scheduler.get_jobs()):
        if job.id.startswith(f"{sched_id}__"):
            scheduler.remove_job(job.id)
    saved.pop(sched_id)
    _save_schedules(saved)
    return {"deleted": sched_id}
