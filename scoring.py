"""
Scoring Module

Computes a weighted overall_score (0–100) for each job from:
  recency (30%), role_match (25%), company (20%), profile_match (15%), location (10%)

Manages the persistent jobs DB (cache/jobs_db.json):
  - Merge new jobs (insert new, update recency fields for existing)
  - Recalculate days_since_posted for all entries in a single pass
  - Archive entries older than max_db_age_days to jobs_db_archive.json
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from utils import dedup_key, days_since, ensure_date_str

# ─── Component score tables ───────────────────────────────────────────────────

_RECENCY_SCORE: list[tuple[int, int]] = [
    (0,   100), (3, 95), (7, 88), (14, 75),
    (21,   60), (30, 45), (45, 25), (999, 10),
]

_COMPANY_SCORE: dict[str, int] = {
    "faang":         100,
    "big_tech":       85,
    "public":         70,
    "funded_startup": 55,
    "unknown":        30,
}

_LOCATION_SCORE: dict[int, int] = {1: 100, 2: 60, 3: 20}


def _recency_component(d: int | None) -> int:
    if d is None:
        return 15
    for threshold, score in _RECENCY_SCORE:
        if d <= threshold:
            return score
    return 10


def _scale_ai(raw: int | None, default: int = 2) -> int:
    val = max(1, min(10, raw if raw is not None else default))
    return round((val - 1) / 9 * 100)


def compute_scores(jobs: list[dict], config: dict) -> list[dict]:
    """Add score components and overall_score to each job."""
    w = config.get("scoring", {}).get("weights", {})
    w_recency  = float(w.get("recency",       0.30))
    w_role     = float(w.get("role_match",    0.25))
    w_company  = float(w.get("company",       0.20))
    w_profile  = float(w.get("profile_match", 0.15))
    w_location = float(w.get("location",      0.10))

    for job in jobs:
        rc = _recency_component(job.get("days_since_posted"))
        rm = _scale_ai(job.get("role_match_score"))
        cc = _COMPANY_SCORE.get(job.get("company_quality", "unknown"), 30)
        pc = _scale_ai(job.get("profile_match_score"))
        lc = _LOCATION_SCORE.get(job.get("location_priority", 3), 20)

        job["recency_component"]    = rc
        job["role_match_component"] = rm
        job["company_component"]    = cc
        job["profile_component"]    = pc
        job["location_component"]   = lc
        job["overall_score"]        = round(
            rc * w_recency + rm * w_role + cc * w_company +
            pc * w_profile + lc * w_location, 2
        )

    return jobs


# ─── Persistent jobs DB ───────────────────────────────────────────────────────

def _db_path(cache_dir: str) -> str:
    return os.path.join(cache_dir, "jobs_db.json")


def _archive_path(cache_dir: str) -> str:
    return os.path.join(cache_dir, "jobs_db_archive.json")


def load_db(cache_dir: str) -> dict[str, dict]:
    path = _db_path(cache_dir)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        records = json.load(f)
    return {r["_key"]: r for r in records if "_key" in r}


def save_db(db: dict[str, dict], cache_dir: str) -> None:
    with open(_db_path(cache_dir), "w", encoding="utf-8") as f:
        json.dump(list(db.values()), f, indent=2, ensure_ascii=False)


def _archive_old(db: dict[str, dict], cache_dir: str, max_age_days: int) -> int:
    """Move entries older than max_age_days to archive. Returns count archived."""
    to_archive = [k for k, job in db.items()
                  if (days_since(job.get("date_posted")) or 0) > max_age_days]
    if not to_archive:
        return 0

    arch_path = _archive_path(cache_dir)
    existing: list[dict] = []
    if os.path.exists(arch_path):
        with open(arch_path, encoding="utf-8") as f:
            existing = json.load(f)

    archived_keys = {r.get("_key") for r in existing}
    new_archive = [db.pop(k) for k in to_archive if k not in archived_keys]
    existing.extend(new_archive)

    with open(arch_path, "w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2, ensure_ascii=False)

    return len(to_archive)


def merge_into_db(new_jobs: list[dict], cache_dir: str, config: dict) -> list[dict]:
    """
    Merge new_jobs into the persistent DB and return the full updated list.

    Single pass over DB entries:
    - New job: insert with full AI scores.
    - Existing job: update recency fields only (preserve AI scores).
    - All entries: recalculate days_since_posted from stored date_posted.
    After merge, archive entries older than max_db_age_days.
    """
    max_age = int(config.get("output", {}).get("max_db_age_days", 90))
    db = load_db(cache_dir)
    new_count = updated_count = 0

    for job in new_jobs:
        key = dedup_key(job)
        job["_key"] = key
        ensure_date_str(job)

        if key not in db:
            db[key] = job
            new_count += 1
        else:
            existing = db[key]
            # Always refresh recency + source fields
            for field in ("days_since_posted", "date_posted", "date_str",
                          "apply_url", "source", "is_faang",
                          "role_priority", "role_match_name", "location_priority"):
                if field in job:
                    existing[field] = job[field]
            # Update description/tech_stack if this run got them (never overwrite with None)
            if job.get("description"):
                existing["description"] = job["description"]
            if job.get("tech_stack"):
                existing["tech_stack"] = job["tech_stack"]
            # Update AI scores unless --skip-ai was used (note == "AI skipped")
            if job.get("note") != "AI skipped":
                for field in ("role_match_score", "profile_match_score",
                              "company_quality", "note"):
                    if field in job:
                        existing[field] = job[field]
            updated_count += 1

    # Single pass: recalc days_since_posted for every entry
    for job in db.values():
        d = days_since(job.get("date_posted"))
        if d is not None:
            job["days_since_posted"] = d

    archived = _archive_old(db, cache_dir, max_age)
    save_db(db, cache_dir)

    archive_msg = f", {archived} archived" if archived else ""
    print(f"[DB] +{new_count} new, ~{updated_count} updated, "
          f"{len(db)} active{archive_msg}.")

    return list(db.values())
