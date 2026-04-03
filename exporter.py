"""
Excel Exporter

Outputs a color-coded, sortable .xlsx sorted by overall_score (descending).
Shows top N jobs (configured via scoring.top_n in config.yaml).

Columns:
  Rank | Score | Company | Role | Role Match | Date Posted | Days Old |
  Location | Tech Stack | Pay | Source | Apply | Notes |
  [Score breakdown: Recency / Role / Company / Profile / Location]
"""

from __future__ import annotations

import heapq
import math
import os
from datetime import datetime

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


# ─── Score tier thresholds ────────────────────────────────────────────────────
SCORE_TOP    = 75
SCORE_GOOD   = 55
SCORE_LOW    = 35
FRESH_DAYS   = 7   # bold date when posted within this many days

def _score_fill(score: float) -> PatternFill:
    if score >= SCORE_TOP:
        return PatternFill("solid", fgColor="C6EFCE")   # green
    if score >= SCORE_GOOD:
        return PatternFill("solid", fgColor="FFEB9C")   # yellow
    if score >= 35:
        return PatternFill("solid", fgColor="FFCCBA")   # orange — lower
    return PatternFill("solid", fgColor="F2F2F2")       # grey — low priority

HEADER_FILL   = PatternFill("solid", fgColor="2E4057")
HEADER_FONT   = Font(bold=True, color="FFFFFF", size=11)
FRESH_FONT    = Font(bold=True)
HYPERLINK_FONT = Font(color="0563C1", underline="single")
THIN = Side(style="thin", color="CCCCCC")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

# ─── Columns ─────────────────────────────────────────────────────────────────
# (header, field_key, width, center?)
COLUMNS = [
    ("Rank",         "_rank",             5,  True),
    ("Score",        "overall_score",     7,  True),
    ("Company",      "company",          26,  False),
    ("Role",         "role",             34,  False),
    ("Role Match",   "_role_match",      22,  False),
    ("Days Old",     "days_since_posted",  8,  True),
    ("Date Posted",  "date_str",         10,  True),
    ("Location",     "location",         26,  False),
    ("Tech Stack",   "_tech_display",    30,  False),
    ("Pay Range",    "pay_range",        14,  False),
    ("Source",       "source",           18,  False),
    ("Apply",        "_apply_link",       7,  True),
    ("Notes",        "note",             38,  False),
    # Score breakdown (collapsible sub-columns)
    ("↻ Recency",    "recency_component",  9,  True),
    ("↻ Role",       "role_match_component", 7, True),
    ("↻ Company",    "company_component",   9, True),
    ("↻ Profile",    "profile_component",   9, True),
    ("↻ Location",   "location_component",  9, True),
]

WRAP_FIELDS = {"role", "note", "_tech_display"}

# ─── Display helpers ──────────────────────────────────────────────────────────

def _role_match_display(job: dict) -> str:
    name = job.get("role_match_name", "No Match")
    pri  = job.get("role_priority", "?")
    rs   = job.get("role_match_score", "?")
    return f"{name} (P{pri}) [{rs}/10]"


# ─── Sort key ─────────────────────────────────────────────────────────────────

def _rank_score(job: dict) -> float:
    return job.get("overall_score", 0)


def _estimate_wrapped_line_count(value: object, col_width: float) -> int:
    """Approximate wrapped lines for a cell from value length and column width."""
    text = str(value or "")
    if not text:
        return 1
    # Width in Excel is close to visible character count; keep a safety margin.
    chars_per_line = max(10, int(col_width) - 2)
    total_lines = 0
    for raw_line in text.splitlines() or [text]:
        line = raw_line.strip("\r")
        total_lines += max(1, math.ceil(len(line) / chars_per_line))
    return max(1, total_lines)


# ─── Public entry point ───────────────────────────────────────────────────────

def export(jobs: list[dict], config: dict) -> str:
    """
    Select top N by score, write color-coded Excel file.
    Returns the output file path.
    """
    out_cfg = config.get("output", {})
    out_dir = out_cfg.get("directory", "output")
    top_n   = int(config.get("scoring", {}).get("top_n", 150))
    os.makedirs(out_dir, exist_ok=True)

    # heapq.nlargest is O(n log k) vs sorted O(n log n) — faster for large n, small k
    sorted_jobs = heapq.nlargest(top_n, jobs, key=_rank_score)

    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
    out_path  = os.path.join(out_dir, f"jobs_{timestamp}.xlsx")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Internships"

    # ── Header ────────────────────────────────────────────────────────────────
    for col_idx, (header, _, width, center) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = BORDER
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    ws.row_dimensions[1].height = 20
    ws.freeze_panes = "A2"

    # ── Data rows ─────────────────────────────────────────────────────────────
    for row_idx, job in enumerate(sorted_jobs, start=2):
        score     = job.get("overall_score", 0)
        days_old  = job.get("days_since_posted")
        is_fresh  = days_old is not None and days_old <= FRESH_DAYS

        fill = _score_fill(score)

        display_vals: dict[str, object] = {
            "_rank":        row_idx - 1,
            "_role_match":  _role_match_display(job),
            "_tech_display": ", ".join(job.get("tech_stack", [])) or "—",
            "_apply_link":  "Apply →",
        }

        max_wrapped_lines = 1

        for col_idx, (_, field, _, center) in enumerate(COLUMNS, start=1):
            if field == "_apply_link":
                url  = job.get("apply_url", "")
                cell = ws.cell(row=row_idx, column=col_idx, value="Apply →")
                if url:
                    cell.hyperlink = url
                    cell.font = HYPERLINK_FONT
                cell.alignment = Alignment(horizontal="center", vertical="center")
                cell.fill   = fill
                cell.border = BORDER
                continue

            value = display_vals.get(field, job.get(field))
            if value is None:
                value = "—"
            elif isinstance(value, list):
                value = ", ".join(str(v) for v in value) or "—"
            elif isinstance(value, float):
                value = round(value, 1)

            cell = ws.cell(row=row_idx, column=col_idx, value=value)
            cell.fill   = fill
            cell.border = BORDER
            cell.alignment = Alignment(
                horizontal="center" if center else "left",
                vertical="center",
                wrap_text=(field in WRAP_FIELDS),
            )

            if field in WRAP_FIELDS:
                col_letter = get_column_letter(col_idx)
                col_width = ws.column_dimensions[col_letter].width or 10
                max_wrapped_lines = max(
                    max_wrapped_lines,
                    _estimate_wrapped_line_count(value, col_width),
                )

            if field == "date_str" and is_fresh:
                cell.font = FRESH_FONT

        # Base row height ~18; scale with wrapped content and clamp to avoid huge rows.
        ws.row_dimensions[row_idx].height = max(18, min(140, 18 * max_wrapped_lines))

    # ── Score legend band ─────────────────────────────────────────────────────
    legend_row = len(sorted_jobs) + 3
    legend = [
        ("≥ 75", "C6EFCE", "Top picks"),
        ("≥ 55", "FFEB9C", "Good options"),
        ("≥ 35", "FFCCBA", "Lower priority"),
        ("< 35",  "F2F2F2", "Low priority"),
    ]
    ws.cell(row=legend_row, column=1, value="Score legend:").font = Font(bold=True)
    for i, (label, colour, meaning) in enumerate(legend):
        c1 = ws.cell(row=legend_row, column=2 + i * 2, value=label)
        c1.fill = PatternFill("solid", fgColor=colour)
        c1.border = BORDER
        ws.cell(row=legend_row, column=3 + i * 2, value=meaning)

    # ── Summary tab ───────────────────────────────────────────────────────────
    ws_sum = wb.create_sheet("Summary")
    all_scores = [j.get("overall_score", 0) for j in jobs]

    score_bands = {
        f"≥ {SCORE_TOP} (Top)":          sum(1 for s in all_scores if s >= SCORE_TOP),
        f"{SCORE_GOOD}–{SCORE_TOP-1} (Good)": sum(1 for s in all_scores if SCORE_GOOD <= s < SCORE_TOP),
        f"{SCORE_LOW}–{SCORE_GOOD-1} (Lower)": sum(1 for s in all_scores if SCORE_LOW <= s < SCORE_GOOD),
        f"< {SCORE_LOW} (Deprioritized)": sum(1 for s in all_scores if s < SCORE_LOW),
    }
    fresh = sum(1 for j in jobs if (j.get("days_since_posted") or 999) <= FRESH_DAYS)
    avg_score = round(sum(all_scores) / len(all_scores), 1) if all_scores else 0

    summary_data = [
        ("Metric", "Value"),
        ("Total jobs in DB", len(jobs)),
        ("Shown in sheet (top N)", len(sorted_jobs)),
        ("", ""),
        *[(f"Score {k}", v) for k, v in score_bands.items()],
        ("", ""),
        (f"Fresh (≤ {FRESH_DAYS} days)", fresh),
        ("Avg overall score",       avg_score),
        ("", ""),
        ("Weights used", ""),
        ("  Recency",      "30%"),
        ("  Role match",   "25%"),
        ("  Company",      "20%"),
        ("  Profile match","15%"),
        ("  Location",     "10%"),
        ("", ""),
        ("Last updated", datetime.now().strftime("%Y-%m-%d %H:%M")),
    ]
    for r, (label, val) in enumerate(summary_data, start=1):
        ws_sum.cell(row=r, column=1, value=label).font = Font(bold=(r == 1 or label.startswith("  ") is False and label))
        ws_sum.cell(row=r, column=2, value=val)
    ws_sum.column_dimensions["A"].width = 30
    ws_sum.column_dimensions["B"].width = 18

    wb.save(out_path)
    top_score = sorted_jobs[0].get("overall_score", 0) if sorted_jobs else 0
    print(f"[Exporter] Saved → {out_path}")
    print(f"           Showing {len(sorted_jobs)}/{len(jobs)} jobs | "
          f"Top score: {top_score:.1f} | Fresh(≤7d): {fresh}")
    return out_path
