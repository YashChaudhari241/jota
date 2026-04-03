"""Shared constants and tiny helpers used across multiple modules."""

from __future__ import annotations

import re
from datetime import datetime

# ─── AI backend name constants ────────────────────────────────────────────────

AI_CLAUDE_CLI = "claude_cli"
AI_GEMINI     = "gemini"

# ─── Company quality constants ────────────────────────────────────────────────

CQ_FAANG          = "faang"
CQ_BIG_TECH       = "big_tech"
CQ_PUBLIC         = "public"
CQ_FUNDED_STARTUP = "funded_startup"
CQ_UNKNOWN        = "unknown"

# ─── Shared text helpers ──────────────────────────────────────────────────────

def normalize_whitespace(text: str) -> str:
    return re.sub(r'\s+', ' ', text).strip()


def days_since(dt: datetime | str | None) -> int | None:
    """Return days since dt (datetime or ISO string). Returns None if dt is None/unparseable."""
    if dt is None:
        return None
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt)
        except Exception:
            return None
    return max(0, (datetime.now() - dt).days)


def dedup_key(job: dict) -> str:
    company = normalize_whitespace(job.get("company", "")).lower()
    role    = normalize_whitespace(job.get("role", "")).lower()
    return f"{company}||{role}"


def ensure_date_str(job: dict) -> None:
    """Convert date_posted datetime → ISO string in-place (for JSON serialisation)."""
    dp = job.get("date_posted")
    if isinstance(dp, datetime):
        job["date_posted"] = dp.isoformat()
