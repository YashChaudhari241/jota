"""
Fetches and parses the SimplifyJobs Summer2026 Internships repo.
Source: https://github.com/SimplifyJobs/Summer2026-Internships

The README uses HTML <table> blocks (not markdown tables).

Row format:
  <tr>
    <td><strong><a href="simplify_company_url">Company</a></strong></td>
    <td>Role Title [emoji flags]</td>
    <td>City, ST<br>City2, ST2</td>
    <td><div ...><a href="apply_url"><img ...></a></div></td>
    <td>5d</td>   ← age in days (relative to today)
  </tr>

Continuation row: first <td> contains only "↳" (same company as above)

Emoji legend embedded in the README:
  🔒  Application closed (skip)
  🔥  FAANG+ company
  🎓  Advanced degree required
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta

import requests
from bs4 import BeautifulSoup

README_URLS = [
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/dev/README.md",
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/main/README.md",
]

SOURCE_NAME = "SimplifyJobs GitHub"


# ─── README fetch with cache ─────────────────────────────────────────────────

def _fetch_readme(cache_dir: str, max_age_hours: float) -> str:
    os.makedirs(cache_dir, exist_ok=True)
    cache_file = os.path.join(cache_dir, "github_readme.md")

    if os.path.exists(cache_file):
        age_hours = (time.time() - os.path.getmtime(cache_file)) / 3600
        if age_hours < max_age_hours:
            print(f"  [GitHub] Using cached README ({age_hours:.1f}h old)")
            with open(cache_file, encoding="utf-8") as f:
                return f.read()

    headers = {"User-Agent": "jobfinder-script/1.0"}
    for url in README_URLS:
        try:
            resp = requests.get(url, headers=headers, timeout=30)
            if resp.status_code == 200:
                with open(cache_file, "w", encoding="utf-8") as f:
                    f.write(resp.text)
                print(f"  [GitHub] Fetched README from {url}")
                return resp.text
        except requests.RequestException as e:
            print(f"  [GitHub] Failed {url}: {e}")

    raise RuntimeError("[GitHub] Could not fetch SimplifyJobs README.")


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _parse_age(age_str: str) -> tuple[datetime | None, int | None]:
    """
    Parse age strings like '0d', '5d', '14d' into (date_posted, days_since).
    Returns (None, None) if unparseable.
    """
    m = re.match(r'^(\d+)d$', age_str.strip())
    if m:
        days = int(m.group(1))
        date_posted = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days)
        return date_posted, days
    return None, None


def _get_apply_url(td) -> str | None:
    """Extract the direct application URL from the Application <td> cell."""
    if td is None:
        return None
    # Find all <a> tags; prefer non-simplify URLs (direct company links)
    links = td.find_all("a", href=True)
    direct = [a["href"] for a in links if "simplify.jobs" not in a["href"]]
    if direct:
        return direct[0]
    if links:
        return links[0]["href"]
    return None


def _clean_role(role_text: str) -> str:
    """Strip emoji flags from role title."""
    clean = re.sub(r'[🛂🇺🇸🎓🔒🔥⭐]', '', role_text)
    return re.sub(r'\s+', ' ', clean).strip()


def _is_closed(td) -> bool:
    """Check if the application cell indicates a closed posting."""
    if td is None:
        return True
    text = td.get_text(strip=True)
    return "🔒" in text or not td.find("a", href=True)


# ─── Table parser ─────────────────────────────────────────────────────────────

def _parse_tables(content: str) -> list[dict]:
    """Parse all HTML job tables from the README content."""
    soup = BeautifulSoup(content, "html.parser")
    jobs: list[dict] = []
    current_company = ""
    is_faang = False

    for table in soup.find_all("table"):
        for row in table.find_all("tr"):
            cells = row.find_all("td")
            if len(cells) < 4:
                continue  # skip header rows (<th>) or malformed rows

            company_td  = cells[0]
            role_td     = cells[1]
            location_td = cells[2]
            app_td      = cells[3]
            age_td      = cells[4] if len(cells) > 4 else None

            # ── Skip closed listings ─────────────────────────────────────────
            if _is_closed(app_td):
                continue

            # ── Company cell ─────────────────────────────────────────────────
            company_text = company_td.get_text(separator=" ", strip=True)
            is_continuation = company_text.strip() in ("↳", "")

            if is_continuation:
                company = current_company
                # is_faang inherits from parent row
            else:
                is_faang = "🔥" in company_text
                # Extract company name from <a> tag if present
                link_tag = company_td.find("a")
                if link_tag:
                    company = link_tag.get_text(strip=True)
                else:
                    company = re.sub(r'[🔥⭐✅]', '', company_text).strip()
                current_company = company
                is_faang = is_faang  # already set above

            if not company:
                continue

            # ── Role ─────────────────────────────────────────────────────────
            role_raw = role_td.get_text(separator=" ", strip=True)
            role = _clean_role(role_raw)

            if not role:
                continue

            # ── Location ─────────────────────────────────────────────────────
            # Multiple locations separated by <br> — join with " / "
            locs = [t.strip() for t in location_td.get_text(separator="\n").split("\n") if t.strip()]
            location = " / ".join(locs) if locs else ""

            # ── Apply URL ────────────────────────────────────────────────────
            apply_url = _get_apply_url(app_td)
            if not apply_url:
                continue

            # ── Age → date ───────────────────────────────────────────────────
            age_raw = age_td.get_text(strip=True) if age_td else ""
            date_posted, days_since = _parse_age(age_raw)

            jobs.append({
                "company":          company,
                "role":             role,
                "location":         location,
                "apply_url":        apply_url,
                "date_posted":      date_posted,
                "date_str":         age_raw,          # e.g. "5d"
                "days_since_posted": days_since,
                "source":           SOURCE_NAME,
                "is_faang":         is_faang,
                "pay_range":        None,
                "tech_stack":       [],
                "description":      None,
            })

    return jobs


# ─── Public entry point ───────────────────────────────────────────────────────

def fetch_jobs(cache_dir: str = "cache", max_age_hours: float = 6) -> list[dict]:
    """
    Fetch and parse all open Summer 2026 internships from SimplifyJobs GitHub.
    Returns a list of job dicts. Caches raw README and parsed JSON.
    """
    print("[GitHub] Starting fetch...")
    readme = _fetch_readme(cache_dir, max_age_hours)
    jobs = _parse_tables(readme)
    print(f"[GitHub] Parsed {len(jobs)} open positions.")

    # Persist for debugging
    cache_file = os.path.join(cache_dir, "github_jobs.json")
    with open(cache_file, "w", encoding="utf-8") as f:
        serializable = []
        for job in jobs:
            j = dict(job)
            j["date_posted"] = j["date_posted"].isoformat() if j["date_posted"] else None
            serializable.append(j)
        json.dump(serializable, f, indent=2, ensure_ascii=False)

    return jobs
