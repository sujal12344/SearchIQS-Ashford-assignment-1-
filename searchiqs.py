"""
SearchIQS (Ashford, CT) land-records scraper - plain HTTP, no browser automation.

The site is an ASP.NET WebForms app: every "click" is a form POST that has to carry the hidden
fields (__VIEWSTATE, ...) of the *latest* response. The flow implemented here:

    1. GET  /CTASH/                        login page
    2. POST /CTASH/                        __EVENTTARGET=btnGuestLogin      ("Search Records as Guest")
    3. POST /CTASH/SearchAdvancedMP.aspx   __EVENTTARGET=...cboDocGroup     (Document Group = LAND RECORDS;
                                                                             the dropdown auto-posts back)
    4. POST /CTASH/SearchAdvancedMP.aspx   From/Thru date + cmdSearch        (the search itself)
    5. POST <results page>                 __EVENTARGUMENT=Page$N            (pagination, until no next page)

Only `requests` + `BeautifulSoup` are used.
"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Tag

log = logging.getLogger("searchiqs")

BASE_URL = "https://www.searchiqs.com/CTASH/"
SEARCH_PAGE = "SearchAdvancedMP.aspx"
DOC_GROUP = "LAND RECORDS"
CP = "ctl00$ContentPlaceHolder1$"  # prefix of every control name on the search page

COLUMNS = [
    "Party 1",
    "Party 2",
    "Type",
    "Book-Page",
    "Date",
    "Description",
    "Additional Description",
    "Related",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Upgrade-Insecure-Requests": "1",
}

# A real browser fills these two hidden fields from JavaScript (window size); we send plausible values.
BROWSER_SIZE = {"BrowserWidth": "1900", "BrowserHeight": "900"}


class ScraperError(RuntimeError):
    """Something unexpected happened (page layout changed, login failed, ...)."""


class BlockedError(ScraperError):
    """The request was blocked / challenged (usually: not coming from a US IP)."""


# --------------------------------------------------------------------------------------
# HTML helpers
# --------------------------------------------------------------------------------------
def soup_of(resp: requests.Response) -> BeautifulSoup:
    return BeautifulSoup(resp.text, "lxml")


def form_to_payload(form: Tag) -> Dict[str, str]:
    """Serialise a <form> the way a browser does: hidden fields (__VIEWSTATE...), text inputs,
    selected <option>s and checked boxes. Disabled fields and buttons are not sent."""
    data: Dict[str, str] = {}
    for el in form.find_all(["input", "select", "textarea"]):
        name = el.get("name")
        if not name or el.has_attr("disabled"):
            continue
        if el.name == "input":
            kind = (el.get("type") or "text").lower()
            if kind in ("submit", "button", "image", "reset", "file"):
                continue
            if kind in ("checkbox", "radio"):
                if el.has_attr("checked"):
                    data[name] = el.get("value", "on")
                continue
            data[name] = el.get("value", "")
        elif el.name == "select":
            option = el.find("option", selected=True) or el.find("option")
            data[name] = option.get("value", option.get_text(strip=True)) if option else ""
        else:  # textarea
            data[name] = el.get_text()
    return data


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def _cell_text(cell: Tag) -> str:
    """Text of a table cell. <br>-separated values (e.g. several party names) are joined with '; '."""
    for br in cell.find_all("br"):
        br.replace_with("\n")
    lines = [_clean(part) for part in cell.get_text(" ").split("\n")]
    text = "; ".join(line for line in lines if line)
    if not text:  # icon-only cell (e.g. a "Related" icon/link)
        el = cell.find(["a", "img", "input"])
        if el is not None:
            text = _clean(el.get("title") or el.get("alt") or el.get("value") or "")
    return text


# --------------------------------------------------------------------------------------
# Results table parsing  (<-- if the results layout differs, this is the place to adjust)
# --------------------------------------------------------------------------------------
NO_RESULTS_RE = re.compile(
    r"(no (matching )?(records|results|documents)( were)? found|0 (records|results|documents) found)", re.I
)


def canonical_header(text: str) -> Optional[str]:
    """Map a header cell's text to one of COLUMNS (None if it is not one of ours)."""
    n = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    if not n:
        return None
    if "additional" in n:
        return "Additional Description"
    if n.startswith("party 1") or n == "party1":
        return "Party 1"
    if n.startswith("party 2") or n == "party2":
        return "Party 2"
    if "book" in n:
        return "Book-Page"
    if "related" in n:
        return "Related"
    if n in ("type", "doc type", "document type"):
        return "Type"
    if n in ("description", "doc description", "document description"):
        return "Description"
    if "date" in n:
        return "Date"
    return None


def _direct_cells(tr: Tag) -> List[Tag]:
    return tr.find_all(["th", "td"], recursive=False)


def _own_rows(table: Tag) -> List[Tag]:
    """Rows that belong to this table itself (not to a table nested inside it)."""
    return [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]


def _find_results_table(soup: BeautifulSoup) -> Optional[Tuple[List[Tag], Dict[int, str]]]:
    """Find the table whose header row contains >= 4 of our column names.
    Returns (data rows, {cell index: column name})."""
    for table in soup.find_all("table"):
        rows = _own_rows(table)
        for i, tr in enumerate(rows[:6]):  # header can sit below a top pager row
            columns: Dict[int, str] = {}
            for idx, cell in enumerate(_direct_cells(tr)):
                name = canonical_header(cell.get_text(" "))
                if name and name not in columns.values():
                    columns[idx] = name
            if len(columns) >= 4:
                return rows[i + 1 :], columns
    return None


def parse_results(soup: BeautifulSoup) -> List[Dict[str, str]]:
    """Results page -> list of {column: value}. Empty list = the search genuinely found nothing."""
    found = _find_results_table(soup)
    if found is None:
        if NO_RESULTS_RE.search(soup.get_text(" ", strip=True)):
            return []
        raise ScraperError(
            "Results table not found (expected a header row with Party 1 / Party 2 / Type / Book-Page ...). "
            "Run with --debug and look at the saved HTML in ./debug"
        )
    rows, columns = found
    needed = max(columns) + 1
    records: List[Dict[str, str]] = []
    for tr in rows:
        cells = _direct_cells(tr)
        if len(cells) < needed or tr.find("table"):  # pager / footer rows
            continue
        record = {name: "" for name in COLUMNS}
        for idx, name in columns.items():
            record[name] = _cell_text(cells[idx])
        if any(record.values()):
            records.append(record)
    return records


# --------------------------------------------------------------------------------------
# Pagination
# --------------------------------------------------------------------------------------
POSTBACK_RE = re.compile(r"__doPostBack\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]*)['\"]\s*\)")
NEXT_LABELS = {"next", "next >", "next »", "next page", ">", ">>", "›", "»"}


def find_next_page_action(soup: BeautifulSoup, current_page: int) -> Optional[Dict[str, str]]:
    """Form fields that 'click' the next-page control, or None on the last page.

    Handles the usual ASP.NET pagers:
      * numbered GridView pager  -> __doPostBack('<grid>', 'Page$<n+1>')   (also the '...' block link)
      * Next link                -> __doPostBack('<grid>', 'Page$Next')  /  link text 'Next', '>'
      * Next *button*            -> <input type=submit value='Next >'>
    """
    postbacks: List[Tuple[str, str, str]] = []
    for el in soup.find_all(["a", "input", "button"]):
        for attr in ("href", "onclick"):
            m = POSTBACK_RE.search(el.get(attr) or "")
            if m:
                label = (el.get_text(" ", strip=True) or el.get("value") or el.get("title") or "").strip().lower()
                postbacks.append((m.group(1), m.group(2), label))
                break

    wanted = f"Page${current_page + 1}"
    for target, arg, _ in postbacks:
        if arg == wanted:
            return {"__EVENTTARGET": target, "__EVENTARGUMENT": arg}
    for target, arg, label in postbacks:
        if arg == "Page$Next" or label in NEXT_LABELS:
            return {"__EVENTTARGET": target, "__EVENTARGUMENT": arg}

    for el in soup.find_all(["input", "button"]):
        name, kind = el.get("name"), (el.get("type") or "").lower()
        if not name or el.has_attr("disabled") or kind not in ("submit", "image", "button"):
            continue
        label = " ".join(filter(None, [el.get("value"), el.get("title"), el.get("alt"), el.get("id")])).lower()
        if "next" in label or label.strip() in NEXT_LABELS:
            if kind == "image":  # browsers send the click coordinates for image buttons
                return {f"{name}.x": "5", f"{name}.y": "5"}
            return {name: el.get("value", "")}
    return None


# --------------------------------------------------------------------------------------
# HTTP client
# --------------------------------------------------------------------------------------
class SearchIQSClient:
    def __init__(
        self,
        base_url: str = BASE_URL,
        proxy: Optional[str] = None,
        delay: float = 1.0,
        retries: int = 3,
        timeout: Tuple[int, int] = (10, 60),
        debug_dir: Optional[str] = None,
        cf_clearance: Optional[str] = None,
        cookies: Optional[Dict[str, str]] = None,
        user_agent: Optional[str] = None,
    ):
        self.base_url = base_url
        self.delay = delay
        self.retries = retries
        self.timeout = timeout
        self.debug_dir = Path(debug_dir) if debug_dir else None
        self._dump_no = 0
        self._last_request = 0.0
        self.session = requests.Session()  # keeps the ASP.NET_SessionId cookie between calls
        self.session.headers.update(HEADERS)
        if user_agent:
            self.session.headers["User-Agent"] = user_agent
        cookie_domain = urlparse(base_url).hostname or "www.searchiqs.com"
        if cf_clearance:
            self.session.cookies.set("cf_clearance", cf_clearance, domain=cookie_domain)
        if cookies:
            for k, v in cookies.items():
                if v:
                    self.session.cookies.set(k, v, domain=cookie_domain)
        if proxy:
            self.session.proxies.update({"http": proxy, "https": proxy})

    # ---- plumbing -------------------------------------------------------------------
    def _dump(self, label: str, resp: requests.Response, force: bool = False) -> None:
        if not (self.debug_dir or force):
            return
        folder = self.debug_dir or Path("debug")
        folder.mkdir(parents=True, exist_ok=True)
        self._dump_no += 1
        (folder / f"{self._dump_no:02d}_{label}.html").write_text(resp.text, encoding="utf-8")

    def _raise_if_blocked(self, label: str, resp: requests.Response) -> None:
        head = resp.text[:4000].lower() if resp.status_code in (403, 429, 503) else ""
        challenged = (
            resp.headers.get("cf-mitigated", "").lower() == "challenge"
            or "just a moment" in head
            or "attention required" in head
        )
        if challenged or resp.status_code in (401, 403, 429):
            self._dump(label, resp, force=True)
            raise BlockedError(
                f"{label}: blocked or challenged by the site (HTTP {resp.status_code}). "
                "Check that a US VPN / US proxy (--proxy or PROXY_URL) is active and that "
                "CF_CLEARANCE in .env is fresh and matches your current IP and USER_AGENT."
            )

    def _request(self, method: str, url: str, label: str, **kwargs) -> requests.Response:
        last_error: object = None
        for attempt in range(1, self.retries + 1):
            wait = self.delay - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)  # be polite: one request at a time with a small pause
            try:
                resp = self.session.request(method, url, timeout=self.timeout, **kwargs)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_error = exc
                log.warning("%s: %s (attempt %d/%d)", label, type(exc).__name__, attempt, self.retries)
                self._last_request = time.monotonic()
                time.sleep(2**attempt)
                continue
            self._last_request = time.monotonic()
            self._dump(label, resp)
            self._raise_if_blocked(label, resp)
            if resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}"
                log.warning("%s: HTTP %s (attempt %d/%d)", label, resp.status_code, attempt, self.retries)
                time.sleep(2**attempt)
                continue
            resp.raise_for_status()
            return resp
        raise ScraperError(f"{label}: failed after {self.retries} attempts ({last_error})")

    def _submit(
        self,
        resp: requests.Response,
        soup: BeautifulSoup,
        label: str,
        overrides: Optional[Dict[str, str]] = None,
        button: Optional[Tuple[str, str]] = None,
        form_id: str = "aspnetForm",
    ) -> Tuple[requests.Response, BeautifulSoup]:
        """POST the page's form back (all hidden fields included) with some fields overridden,
        optionally 'clicking' a submit button. Redirects are followed."""
        form = soup.find("form", id=form_id) or soup.find("form")
        if form is None:
            self._dump(label, resp, force=True)
            raise ScraperError(f"{label}: no <form> on {resp.url}")
        payload = form_to_payload(form)
        payload.update(BROWSER_SIZE)
        payload.update(overrides or {})
        if button:
            payload[button[0]] = button[1]
        url = urljoin(resp.url, form.get("action") or "")
        origin = "{0.scheme}://{0.netloc}".format(urlparse(resp.url))
        new = self._request("POST", url, label, data=payload, headers={"Referer": resp.url, "Origin": origin})
        return new, soup_of(new)

    # ---- helpers for the caller -----------------------------------------------------------
    def check_exit_ip(self) -> None:
        """Log the public IP / country the requests leave from (sanity check for the US-VPN rule)."""
        try:
            info = self.session.get("https://ipinfo.io/json", timeout=10, headers={"Accept": "application/json"}).json()
            log.info("Exit IP: %s (%s, %s)", info.get("ip"), info.get("city"), info.get("country"))
            if info.get("country") != "US":
                log.warning("Exit country is not US - the site will most likely block this. Turn on a US VPN / proxy.")
        except Exception as exc:  # noqa: BLE001 - purely informational
            log.warning("IP check skipped (%s)", exc)

    # ---- the actual flow ---------------------------------------------------------------
    def start_guest_session(self) -> Tuple[requests.Response, BeautifulSoup]:
        """Login page -> click 'Search Records as Guest' -> search form."""
        resp = self._request("GET", self.base_url, "login_page")
        soup = soup_of(resp)
        if soup.find(id="btnGuestLogin") is None:
            self._dump("login_page", resp, force=True)
            raise ScraperError("'Search Records as Guest' button not found - blocked, or the page changed.")

        # the button is: onclick="__doPostBack('btnGuestLogin','')"  -> form1 is posted with that event target
        resp, soup = self._submit(
            resp, soup, "guest_login", {"__EVENTTARGET": "btnGuestLogin", "__EVENTARGUMENT": ""}, form_id="form1"
        )
        if soup.find("select", {"name": CP + "cboDocGroup"}) is None:  # not redirected to the search form yet
            resp = self._request("GET", urljoin(resp.url, SEARCH_PAGE), "search_page")
            soup = soup_of(resp)
        if soup.find("select", {"name": CP + "cboDocGroup"}) is None:
            self._dump("search_page", resp, force=True)
            raise ScraperError("Guest login did not lead to the search form.")
        log.info("Guest session started")
        return resp, soup

    def select_document_group(self, resp, soup, label: str = DOC_GROUP):
        """Document Group dropdown -> LAND RECORDS. The dropdown auto-posts back, which reloads the page
        with the Land-Records-specific fields (Description, Case#, ...)."""
        select = soup.find("select", {"name": CP + "cboDocGroup"})
        value = next((o.get("value") for o in select.find_all("option") if o.get_text(strip=True).upper() == label), None)
        if value is None:
            raise ScraperError(f"Document Group '{label}' not found in the dropdown")
        resp, soup = self._submit(
            resp, soup, "doc_group",
            {"__EVENTTARGET": CP + "cboDocGroup", "__EVENTARGUMENT": "", CP + "cboDocGroup": value},
        )
        chosen = soup.find("select", {"name": CP + "cboDocGroup"}).find("option", selected=True)
        if chosen is None or chosen.get("value") != value:
            self._dump("doc_group", resp, force=True)
            raise ScraperError("Document Group selection did not stick")
        log.info("Document Group = %s", label)
        return resp, soup

    def run_search(self, resp, soup, date_from, date_thru):
        """Fill From/Thru date (mm/dd/yyyy) and press Search."""
        button = soup.find("input", {"name": CP + "cmdSearch"})
        if button is None:
            raise ScraperError("Search button not found")
        overrides = {
            CP + "txtFromDate": date_from.strftime("%m/%d/%Y"),
            CP + "txtThruDate": date_thru.strftime("%m/%d/%Y"),
            "__EVENTTARGET": "",
            "__EVENTARGUMENT": "",
        }
        resp, soup = self._submit(resp, soup, "results_p001", overrides, button=(button["name"], button.get("value", "Search")))
        error = soup.find(id="ctl00_ContentPlaceHolder1_lblGeneralError")
        if error is not None and error.get_text(strip=True):
            raise ScraperError(f"Site rejected the search: {error.get_text(strip=True)}")
        log.info("Search submitted: %s -> %s", overrides[CP + "txtFromDate"], overrides[CP + "txtThruDate"])
        return resp, soup

    def scrape(self, date_from, date_thru, max_pages: int = 500) -> List[Dict[str, str]]:
        """Run the whole flow and return every record from every results page."""
        resp, soup = self.start_guest_session()
        resp, soup = self.select_document_group(resp, soup)
        resp, soup = self.run_search(resp, soup, date_from, date_thru)

        records: List[Dict[str, str]] = []
        seen_pages = set()
        page = 1
        while True:
            rows = parse_results(soup)
            log.info("Page %d: %d rows", page, len(rows))
            signature = tuple(tuple(r.values()) for r in rows)
            if not rows or signature in seen_pages:  # empty or repeated page -> stop (loop guard)
                break
            seen_pages.add(signature)
            records.extend(rows)

            action = find_next_page_action(soup, page)
            if action is None or page >= max_pages:
                break
            page += 1
            resp, soup = self._submit(resp, soup, f"results_p{page:03d}", action)
        log.info("Scraped %d records from %d page(s)", len(records), page)
        return records
