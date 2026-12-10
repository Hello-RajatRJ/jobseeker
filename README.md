# Unified Location-Segmented Job & HR Contact Scraper

A production-ready, asynchronous Python 3.10+ web scraping pipeline that extracts live job openings from both **Company Career Pages** and **Public (Logged-Out) LinkedIn Jobs**, performs **Two-Stage Full Job Description (JD) Analysis**, discovers **public HR/career emails**, and exports a unified **State → City → Area** dataset to CSV and a 4-sheet Excel workbook.

## Features

- **Async Playwright + Headless Chromium** for JavaScript-rendered portals (React, Angular, Workday, Greenhouse, Zoho Recruit), including automatic **iframe inspection**, **auto-scroll**, **Load More**, and **pagination** handling.
- **Lightweight `httpx` + `BeautifulSoup4` fallback** for static HTML career pages, plus automatic **JSON-LD (`JobPosting`)** extraction when available.
- **Polite Anti-Blocking**: Rotating desktop `User-Agent` headers, randomized viewports, 2–5s randomized delays, and concurrency capped via `asyncio.Semaphore(3)`.
- **Resilient Error Isolation**: Every company runs inside an isolated `try/except` block with structured console + file logging (`output/scraper.log`), so one failing site never aborts the rest of the pipeline.
- **Smart Location & Role Filtering**: Filters for **Mohali, Chandigarh, Panchkula, Tricity, Hybrid, Remote-India** (defaulting to the company's Mohali hub when no explicit location is shown) AND targets **MERN, MEAN, Fullstack, Agentic AI, and Workflow Automation** roles (`n8n`, `LangChain`, `LangGraph`, `CrewAI`, `AutoGen`, `Zapier`, `Make.com`), recording matched keywords in `matched_keywords`. Use `--all-roles` to disable role filtering.
- **Clean Data Export**: Uses `pandas` + `openpyxl` to deduplicate and export `output/mohali_it_jobs.csv` and a formatted `output/mohali_it_jobs.xlsx` (with a `Job Openings` sheet and a `Summary` sheet).

---

## Project Structure

```text
d:\SCRAPPER
├── config/
│   ├── companies.json          # Company portals mapped to State, City, Area & selectors
│   ├── locations.json          # State -> City -> Area IT hub hierarchy
│   └── skills.json             # Target tech/role skills for JD matching
├── output/
│   ├── master_jobs_data.csv    # Unified CSV dataset
│   ├── master_jobs_data.xlsx   # 4-sheet workbook (All_Jobs, Area_City_Summary, HR_Contact_Directory, JD_Skill_Match)
│   └── scraper.log
├── scrapers/
│   ├── __init__.py             # Scraper registry & factory
│   ├── ats.py                  # Modular ATS scrapers (Zoho Recruit, Greenhouse, Workday)
│   ├── base.py                 # BaseScraper (Playwright, httpx, Stage 2 JD fetch, contact fallback)
│   ├── companies.py            # Company-specific scraper classes
│   ├── generic.py              # Config-driven two-stage scraper
│   ├── linkedin.py             # Logged-out public LinkedIn Jobs scraper
│   └── models.py               # Unified JobListing, CompanyConfig, ScrapeResult dataclasses
├── utils/
│   ├── email_extractor.py      # Regex + mailto + domain-verified HR/career email extractor
│   └── jd_analyzer.py          # JD summary, skill matching, work mode, experience & area tagging
├── tests/
│   └── test_pipeline.py        # Unit tests
├── main.py                     # Async CLI orchestrator (--state, --city, --area, --skill)
├── processor.py                # pandas cleaning, deduplication, and 4-sheet Excel exporter
├── requirements.txt
└── README.md
```

---

## Pre-Configured Mohali IT Employers

1. **Net Solutions** — Phase 8B, Mohali
2. **SmartData Enterprises** — IT City / Phase 8B, Mohali
3. **Signity Solutions** — Phase 8B, Mohali
4. **Zapbuild** — Phase 8B, Mohali
5. **Bebo Technologies** — Quark City, Mohali
6. **Seasia Infotech** — Phase 8B, Mohali

---

## Setup & Installation (Windows PowerShell)

1. **Create and activate a virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. **Install Python dependencies:**
   ```powershell
   pip install --upgrade pip
   pip install -r requirements.txt
   ```

3. **Install Chromium for Playwright:**
   ```powershell
   playwright install chromium
   ```

---

## Running the Web Dashboard (Recommended)

Launch the interactive **IT Career & HR Contact Explorer** web page to view jobs across every State, City, and Area, browse HR emails, and trigger fresh scrapes from career pages:

```powershell
python -m uvicorn app:app --reload
```

Then open **http://127.0.0.1:8000** in your browser.

---

## Deploying to Vercel

This project is pre-configured for **Vercel** (`@vercel/python`) via [vercel.json](file:///d:/SCRAPPER/vercel.json), [api/index.py](file:///d:/SCRAPPER/api/index.py), and [.vercelignore](file:///d:/SCRAPPER/.vercelignore):

- **Serverless Storage:** On Vercel (`VERCEL=1`), writable runtime files (`career_suite.db`, `master_jobs_data.csv`, `master_jobs_data.xlsx`, `scraper.log`) automatically use `/tmp/output`.
- **Headless Fallback:** When Chromium is unavailable in serverless environments, the scraper automatically falls back to `httpx` + `BeautifulSoup4` static mode.
- **Optional AI Keys:** Set `GEMINI_API_KEY` or `OPENAI_API_KEY` in Vercel Project Environment Variables for LLM-powered JD parsing and resume bullet tailoring (otherwise the deterministic zero-hallucination engine is used).

Deploy with the Vercel CLI:
```powershell
npm i -g vercel
vercel --prod
```
Or import the GitHub repository (`Hello-RajatRJ/jobseeker`) directly in the Vercel Dashboard.

---

## Running the Scraper (CLI)

**Run all enabled companies:**
```powershell
python main.py
```

**Filter by State, City, Area, or Skill:**
```powershell
python main.py --state "Punjab" --city "Mohali" --area "Phase 8B" --skill "React"
```

**Useful CLI options:**
```powershell
# Run only Company Career pages (skip LinkedIn)
python main.py --skip-linkedin

# Run only Public LinkedIn Jobs
python main.py --linkedin-only --city "Mohali"

# Run a single company (substring match on id or name)
python main.py --company net_solutions --no-headless --verbose

# Run with visible Chromium browser to debug selectors
python main.py --company signity --no-headless --verbose

# Disable role filtering and export all Mohali IT openings
python main.py --all-roles

# Override role keywords on the fly
python main.py --role-keywords "mern,agentic ai,n8n,workflow automation"

# Adjust concurrency (default: 3)
python main.py --concurrency 2
```

**Run unit tests:**
```powershell
pytest -v
```

Outputs are written to:
- `output/master_jobs_data.csv`
- `output/master_jobs_data.xlsx` (`All_Jobs`, `Area_City_Summary`, `HR_Contact_Directory`, `JD_Skill_Match`)
- `output/scraper.log`

---

## Guide: How to Add a New Mohali Company to `config/companies.json`

Because `GenericConfigScraper` (and all `BaseScraper` subclasses) read selectors dynamically from `config/companies.json`, you can add a new company without writing Python code:

1. **Open the company's career page in Chrome/Edge** and press `F12` (DevTools) → **Elements** tab.
2. **Check if jobs are inside an `<iframe>`:**
   - Search (`Ctrl+F`) for `<iframe` in Elements. Note that `GenericConfigScraper` automatically inspects child iframes if the main document has no matching cards!
   - If the iframe points to **Zoho Recruit**, **Greenhouse**, or **Workday**, set `"scraper_type"` to `"zoho_recruit"`, `"greenhouse"`, or `"workday"`.
3. **Find the repeating job card selector (`job_card`):**
   - Hover over one job listing in the list and find the smallest parent container (`div`, `article`, `li`, or `tr`) that wraps a single job (title + location + apply link).
   - Example: `.job-card` or `xpath=//div[contains(@class, 'opening')]`.
4. **Find the child selectors relative to `job_card`:**
   - `title`: Selector for the job title (`h3`, `.job-title`, etc.).
   - `department`: Selector for department/category (optional).
   - `experience`: Selector for experience required (optional — if omitted, the scraper also regex-scans card text for patterns like `2-4 years`).
   - `location`: Selector for location (optional — defaults to `default_location`).
   - `apply_url`: Selector for the link (`a[href]`). Relative URLs are automatically resolved to absolute URLs.
5. **Check for dynamic loading:**
   - If jobs appear only after scrolling, keep `"scroll": true`.
   - If there is a **Load More** button, set `"load_more_selector"`.
   - If there are numbered pages, set `"next_page_selector"` and `"max_pages"`.
6. **Add the entry to `config/companies.json`:**
   ```json
   {
     "id": "new_mohali_company",
     "name": "New Mohali Tech Pvt Ltd",
     "location_hub": "Sector 82 IT City, Mohali",
     "career_url": "https://example.com/careers",
     "scraper_type": "generic",
     "engine": "playwright",
     "enabled": true,
     "default_location": "Mohali (IT City)",
     "wait_for_selector": ".job-card",
     "scroll": true,
     "load_more_selector": "button.load-more",
     "next_page_selector": "a.next",
     "max_pages": 5,
     "selectors": {
       "job_card": ".job-card",
       "title": "h3.title",
       "department": ".dept",
       "experience": ".exp",
       "location": ".loc",
       "apply_url": "a.apply-btn"
     }
   }
   ```
7. **Test your new entry in isolation:**
   ```powershell
   python main.py --company new_mohali_company --no-headless --verbose
   ```
