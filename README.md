# Jota — Personalised Job Recommendations

A Python CLI that fetches internship listings, scores them against your profile, and exports a ranked Excel sheet. Runs locally, multiple times a day.

## How it works

Six-phase pipeline on every run:

```
[1] Collect     → fetch listings from SimplifyJobs GitHub repo
[2] Normalize   → deduplicate, drop stale jobs
[3] Scrape      → fetch job descriptions from apply URLs
[4] AI Analyze  → score role fit + profile fit (Claude CLI, Gemini, or local LLM)
[5] Score + DB  → compute weighted overall score, merge into persistent cache
[6] Export      → write ranked Excel sheet to output/
```

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium   # needed for JS-rendered job pages
```

Edit `config.yaml` to set your profile, roles, and locations before running.

## Usage

```bash
python main.py                      # full run (Claude CLI)
python main.py --ai gemini          # use Gemini (~10x faster)
python main.py --ai local_llm       # use local LLM on port 5000
python main.py --ai openrouter      # use OpenRouter
python main.py --skip-ai            # skip AI, reuse cached scores
python main.py --skip-scrape        # skip job description scraping
python main.py --no-cache           # force re-fetch all sources
python main.py --scrape-days 7      # only scrape jobs ≤ 7 days old
python main.py --max-batches 1      # quick test (1 AI batch only)
```

## Configuration

All settings live in `config.yaml`:

| Section | What it controls |
|---|---|
| `roles` | Role preferences in priority order (keywords matched against job titles) |
| `profile` | Your background, strengths, and what to avoid — fed verbatim to AI |
| `locations` | Location tiers (P1 = CA/Remote, P2 = Seattle/NYC/FL/etc.) |
| `scoring.weights` | Weight of each scoring component (must sum to 1.0) |
| `scoring.top_n` | Number of rows in the output Excel (default 150) |
| `recency` | Freshness boost threshold and stale-drop cutoff |
| `scraping.threshold_days` | Only scrape jobs posted within this many days |
| `ai.primary` | AI backend: `claude_cli` / `gemini` / `local_llm` / `openrouter` |

## Scoring

Each job gets an `overall_score` (0–100) from a weighted sum:

| Component | Default weight | How computed |
|---|---|---|
| Recency | 30% | Days since posted (newer = higher) |
| Role match | 25% | AI score 1–10 against your configured roles |
| Company | 20% | AI category: FAANG=100, big tech=85, public=70, startup=55 |
| Profile match | 15% | AI score 1–10 against your profile strengths |
| Location | 10% | P1=100, P2=60, other=20 |

## AI backends

| Backend | Config value | Notes |
|---|---|---|
| Claude CLI | `claude_cli` | Free with Claude Code subscription. ~180s/batch. |
| Gemini API | `gemini` | Free tier (15 RPM). Set `gemini_api_key` in config or `GEMINI_API_KEY` env var. |
| OpenRouter | `openrouter` | Set `openrouter_api_key` in config or `OPENROUTER_API_KEY` env var. |
| Local LLM | `local_llm` | OpenAI-compatible server at `local_llm_endpoint` (default port 5000). |

## Output

Excel file written to `output/jobs_YYYY-MM-DD_HH-MM.xlsx`:
- Sorted by `overall_score` descending
- Color-coded: green ≥75, yellow ≥55, orange ≥35, grey <35
- Apply column is a hyperlink
- Score breakdown columns (Recency / Role / Company / Profile / Location)
- Summary tab with run stats and weight breakdown

![Sample Excel output](assets/sample_output.png)

---

## Companion Zapier zap

A separate Zapier zap runs alongside this repo for real-time alerts — it is not part of this codebase but works on the same data source:

1. **Trigger** — watches the [SimplifyJobs GitHub repo](https://github.com/SimplifyJobs/Summer2025-Internships) for new commits
2. **Parse** — extracts newly added job listings from the commit diff
3. **Analyze** — sends jobs to an LLM to score role fit and profile match
4. **Notify** — posts high-scoring matches to a Discord channel

![Zapier zap overview](assets/zapier.png)

---

## File structure

```
├── main.py              # Orchestrator
├── config.yaml          # All user preferences and weights
├── requirements.txt
├── normalizer.py        # Dedup and stale filtering
├── analyzer.py          # AI scoring
├── scoring.py           # Weighted score + persistent DB
├── exporter.py          # Excel export
├── fetchers/
│   ├── github_fetcher.py   # SimplifyJobs GitHub repo parser
│   └── job_scraper.py      # Job description scraper (multi-domain)
├── cache/               # Runtime cache (not committed)
│   ├── jobs_db.json        # Persistent job database (survives re-runs)
│   └── jd_cache/           # Per-URL description cache (24h TTL)
└── output/              # Excel output (not committed)
```
