"""
Normalizer: deduplication and preliminary scoring.

Runs before AI analysis to filter/deduplicate cheaply and pre-compute
scores the AI can use as hints.
"""

from __future__ import annotations

import re
from datetime import datetime

from utils import (
    normalize_whitespace, days_since, dedup_key,
)


def normalize(jobs: list[dict], config: dict) -> list[dict]:
    """
    Dedup and enrich jobs with preliminary scores.

    Adds: role_priority, role_match_name, location_priority,
          days_since_posted, recency_score.
    Drops stale jobs (recency_score == 3, i.e. older than deprioritize_after_days).
    """
    recency_cfg       = config.get("recency", {})
    prefer_days       = recency_cfg.get("prefer_within_days", 14)
    deprioritize_days = recency_cfg.get("deprioritize_after_days", 45)
    roles_cfg         = config.get("roles", [])

    # Pre-index keywords → (priority, name) for O(1) lookup per token
    # If no roles have keywords configured, we skip keyword matching entirely
    # and let AI classify all jobs.
    keyword_index: dict[str, tuple[int, str]] = {}
    for role_cfg in sorted(roles_cfg, key=lambda r: r["priority"]):
        for kw in role_cfg.get("keywords", []):
            kl = kw.lower()
            if kl not in keyword_index or role_cfg["priority"] < keyword_index[kl][0]:
                keyword_index[kl] = (role_cfg["priority"], role_cfg["name"])
    keywords_configured = bool(keyword_index)

    # Pre-build ordered location list: [(keyword_lower, priority), ...]
    loc_cfg = config.get("locations", {})
    loc_list: list[tuple[str, int]] = [
        (kw.lower(), 1) for kw in loc_cfg.get("priority_1", [])
    ] + [
        (kw.lower(), 2) for kw in loc_cfg.get("priority_2", [])
    ]

    # ── Dedup ─────────────────────────────────────────────────────────────────
    seen: dict[str, dict] = {}
    skipped_dupe = 0
    for job in jobs:
        key = dedup_key(job)
        if key in seen:
            skipped_dupe += 1
            existing_days = seen[key].get("days_since_posted")
            new_days = days_since(job.get("date_posted"))
            if new_days is not None and (existing_days is None or new_days < existing_days):
                seen[key] = job
            continue
        seen[key] = job

    # ── Enrich ────────────────────────────────────────────────────────────────
    normalized = []
    for job in seen.values():
        j = dict(job)

        # Role match — single pass over keyword index
        # If no keywords configured, all jobs are sent to AI for classification.
        role_lower = j.get("role", "").lower()
        if keywords_configured:
            best_priority, best_name = 99, "No Match"
            for kw, (pri, name) in keyword_index.items():
                if kw in role_lower and pri < best_priority:
                    best_priority, best_name = pri, name
        else:
            best_priority, best_name = 0, "AI-classified"
        j["role_priority"]   = best_priority
        j["role_match_name"] = best_name

        # Location — single pass over merged list
        loc_lower = j.get("location", "").lower()
        j["location_priority"] = next(
            (pri for kw, pri in loc_list if kw in loc_lower), 3
        )

        # Recency
        d = j.get("days_since_posted") or days_since(j.get("date_posted"))
        j["days_since_posted"] = d
        if d is None:
            j["recency_score"] = 4
        elif d <= prefer_days:
            j["recency_score"] = 1
        elif d <= deprioritize_days:
            j["recency_score"] = 2
        else:
            j["recency_score"] = 3

        normalized.append(j)

    # Drop stale jobs entirely
    before = len(normalized)
    normalized = [j for j in normalized if j.get("recency_score", 4) != 3]

    print(f"[Normalizer] {len(normalized)} jobs kept "
          f"({skipped_dupe} dupes removed, {before - len(normalized)} stale dropped)")
    return normalized
