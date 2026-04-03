"""
Job Finder — main entry point

Usage:
  python main.py                    # full run (fetch → normalize → AI → score → export)
  python main.py --no-cache         # force re-fetch even if cache is fresh
  python main.py --skip-ai          # skip AI analysis (uses cached AI scores for existing jobs)
  python main.py --config alt.yaml  # use a different config file
"""

from __future__ import annotations

import argparse
import os
import sys
import time

import yaml

from fetchers.github_fetcher import fetch_jobs as fetch_github
from fetchers.job_scraper import scrape_descriptions
from normalizer import normalize
from analyzer import analyze
from scoring import compute_scores, merge_into_db
from exporter import export


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def main():
    parser = argparse.ArgumentParser(description="Job Finder — Summer 2026 Internships")
    parser.add_argument("--config",       default="config.yaml", help="Path to config file")
    parser.add_argument("--no-cache",     action="store_true",   help="Re-fetch all sources")
    parser.add_argument("--skip-ai",      action="store_true",   help="Skip AI analysis (reuse cached scores)")
    parser.add_argument("--skip-scrape",  action="store_true",   help="Skip job description scraping")
    parser.add_argument("--scrape-days",  type=int, default=None, help="Override scraping threshold (days)")
    parser.add_argument("--ai",           default=None,
                        choices=["claude_cli", "gemini", "local_llm", "openrouter"],
                        help="Override AI backend (claude_cli / gemini / local_llm / openrouter)")
    parser.add_argument("--max-batches",  type=int, default=None,
                        help="Limit AI to N batches (e.g. --max-batches 1 for quick testing)")
    args = parser.parse_args()

    if not os.path.exists(args.config):
        print(f"[Error] Config file not found: {args.config}")
        sys.exit(1)

    config    = load_config(args.config)

    # --ai flag overrides config.ai.primary
    if args.ai:
        config.setdefault("ai", {})["primary"] = args.ai
    cache_dir = config.get("output", {}).get("cache_directory", "cache")
    out_dir   = config.get("output", {}).get("directory", "output")
    max_age   = 0.0 if args.no_cache else float(
        config.get("output", {}).get("cache_max_age_hours", 6)
    )

    os.makedirs(cache_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)

    role_names = [r["name"] for r in config.get("roles", [])]
    print("=" * 62)
    print("  Job Finder — Summer 2026 Internships")
    print(f"  Roles (in priority order): {role_names}")
    print("=" * 62)
    start = time.time()

    # ── Phase 1: Collect ──────────────────────────────────────────────────────
    print("\n[1/5] Collecting jobs...")
    all_jobs: list[dict] = []

    github_jobs = fetch_github(cache_dir=cache_dir, max_age_hours=max_age)
    all_jobs.extend(github_jobs)

    # Future scrapers plug in here — each returns the same job dict schema:
    # all_jobs.extend(fetch_simplify(cache_dir=cache_dir, max_age_hours=max_age))
    # all_jobs.extend(fetch_builtin(cache_dir=cache_dir, max_age_hours=max_age))
    # all_jobs.extend(fetch_indeed(cache_dir=cache_dir, max_age_hours=max_age))

    print(f"      Collected: {len(all_jobs)} total")

    # ── Phase 2: Normalize & filter ───────────────────────────────────────────
    print("\n[2/6] Normalizing, deduplicating, filtering stale jobs...")
    jobs = normalize(all_jobs, config)

    # ── Phase 3: Scrape job descriptions ─────────────────────────────────────
    if args.skip_scrape:
        print("\n[3/6] Skipping scraping (--skip-scrape).")
    else:
        threshold = args.scrape_days  # None = use config default
        print(f"\n[3/6] Scraping job descriptions "
              f"(threshold: {threshold or config.get('scraping',{}).get('threshold_days',15)}d)...")
        jobs = scrape_descriptions(jobs, config, cache_dir=cache_dir, threshold_days=threshold)

    # ── Phase 4: AI Analysis ──────────────────────────────────────────────────
    if args.skip_ai:
        print("\n[4/6] Skipping AI analysis (--skip-ai). "
              "Existing DB scores will be preserved via merge.")
        for job in jobs:
            job.setdefault("role_match_score", 3)
            job.setdefault("profile_match_score", 3)
            job.setdefault("company_quality", "unknown")
            job.setdefault("note", "AI skipped")
    else:
        print("\n[4/6] Running AI analysis...")
        jobs = analyze(
            jobs,
            config,
            max_batches=args.max_batches,
            ai_max_days=args.scrape_days,
        )

    # ── Phase 5: Score + DB merge ─────────────────────────────────────────────
    print("\n[5/6] Scoring and merging into persistent DB...")
    jobs = compute_scores(jobs, config)
    all_db_jobs = compute_scores(merge_into_db(jobs, cache_dir, config), config)

    # ── Phase 6: Export ───────────────────────────────────────────────────────
    print("\n[6/6] Exporting to Excel...")
    out_path = export(all_db_jobs, config)

    elapsed = time.time() - start
    print(f"\nDone in {elapsed:.1f}s  →  {out_path}")
    print("=" * 62)


if __name__ == "__main__":
    main()
