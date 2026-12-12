# Assignment #1: Web Scraping

## 📋 Task Overview
Build a Python-based web scraper for the **SearchIQS Ashford, CT** portal to extract public land records over a dynamic date range and export the structured data directly to a Google Sheet.

* **Target Website:** [https://www.searchiqs.com/CTASH/](https://www.searchiqs.com/CTASH/)

---

## ⚙️ Functional Requirements

1. **Guest Access:** Navigate to the portal and initiate a session via **"Search Records as Guest"**.
2. **Document Filtering:** Select **"Land Records"** under the *Document Group* filter.
3. **Dynamic Date Range:** 
   * **From Date:** Dynamically calculate and set to **80 days prior** to the current execution date.
   * **To Date:** Dynamically set to the **current execution date**.
4. **Data Extraction:** Handle pagination to iterate through **all** available result pages and extract the following fields for every record:
   * `Party 1`
   * `Party 2`
   * `Type`
   * `Book-Page`
   * `Date`
   * `Description`
   * `Additional Description`
   * `Related`
5. **Data Export:** Export all scraped records to a **Google Sheet** and provide a shareable URL with **read access** enabled.

---

## 🚫 Rules & Constraints

* **Language:** Must be written in **Python**.
* **No Browser Automation:** Do **not** use Selenium, Playwright, Puppeteer, or any headless/real-browser automation tools. Rely on HTTP request libraries (e.g., `requests`, `httpx`, `aiohttp`) and HTML parsers (e.g., `BeautifulSoup`, `lxml`).
* **Network Routing:** The scraper must be executed through a **US-based VPN** (to ensure proper access/routing to the municipal portal).
* **Dynamic Dates:** Dates must be computed programmatically at runtime—no hard-coded date strings.
* **Complete Pagination:** The script must handle multi-page results and scrape every record returned by the query.

---

## 📦 Deliverables

1. **Google Sheet Link:** A publicly accessible (view-only/read access) Google Sheet containing the sample scraped output.
2. **GitHub Repository:** A repository containing:
   * Python source code (clean, modular, and well-commented)
   * `requirements.txt` (listing all necessary dependencies)
   * `README.md` (with clear setup, environment configuration, and execution instructions)