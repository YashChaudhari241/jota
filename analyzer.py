"""
AI Analysis Layer

Primary:  Claude CLI  — `claude -p "<prompt>"` (free with Claude Code subscription)
Fallback: Gemini API  — google-generativeai (free tier via Google AI Studio)

AI is asked ONLY for:
  - role_match_score   (1–10): how well the role fits the user's configured role preferences
  - profile_match_score (1–10): overall fit against the user's profile/background
  - company_quality    : faang / big_tech / public / funded_startup / unknown
  - tech_stack         : inferred from role title + company
  - note               : ≤15 words

Recency, location, and overall weighted scoring are handled by scoring.py
(rule-based, no AI tokens needed).

Pre-filter: only role-matched jobs and FAANG jobs go to AI.
Everything else gets default scores — keeps token usage minimal.
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
from typing import Any


# ─── Prompt builder ───────────────────────────────────────────────────────────

def _build_prompt(batch: list[dict], profile: dict, roles_config: list[dict]) -> str:
    profile_summary = (
        f"Background: {profile.get('background', '')}\n"
        f"Strengths: {', '.join(profile.get('strengths', []))}\n"
        f"Interests: {', '.join(profile.get('interests', []))}\n"
        f"Avoid: {', '.join(profile.get('avoid', []))}"
    )

    # Build role priority list for the prompt so AI knows the exact preferences
    role_lines = "\n".join(
        f"  P{r['priority']}: {r['name']}"
        for r in sorted(roles_config, key=lambda x: x["priority"])
    )

    slim = []
    for i, job in enumerate(batch):
        # Tech stack already extracted by regex scraper — AI should NOT re-extract it,
        # just use it as additional signal for scoring
        entry = {
            "idx":              i,
            "company":          job.get("company", ""),
            "role":             job.get("role", ""),
            "location":         job.get("location", ""),
            "is_faang":         job.get("is_faang", False),
            "tech_stack":       job.get("tech_stack", []),   # pre-extracted by scraper
        }
        # Include real description if available (from scraper), truncated
        desc = job.get("description") or ""
        if desc:
            entry["description"] = desc[:900]  # keep prompt compact
        slim.append(entry)

    has_descriptions = any("description" in e for e in slim)
    desc_note = (
        "Each job includes a real job description — use it for accurate scoring."
        if has_descriptions else
        "No job descriptions available — score based on role title, company, and tech_stack only."
    )

    return f"""You are a job ranking assistant helping a candidate find the best matching internships.

Student profile:
{profile_summary}

Student's role preferences (lower P number = higher priority):
{role_lines}

{desc_note}

For each job below, return a JSON array with one object per job (same idx order).
Each object must have EXACTLY these fields:
  "idx"                 : integer (same as input)
  "role_match_score"    : integer 1-10 (how well this specific role matches the candidate's role preferences above)
  "profile_match_score" : integer 1-10 (overall fit: do the required skills match the candidate's strengths? growth potential? relevant stack?)
  "company_quality"     : one of "faang", "big_tech", "public", "funded_startup", "unknown"
  "note"                : string, max 20 words — cite specific evidence from description/stack for your scores

Scoring rules:
- role_match_score: score against the ROLE PREFERENCES list above (P1=9-10, P2=7-8, P3=6-7, no match=1-3)
  Use the actual job description to verify the role is what the title implies
- profile_match_score: does the required tech stack match the candidate's strengths?
  High (8-10): requires Python/Go/Cloud/K8s/infra work the candidate already knows
  Mid  (5-7): some overlap, some new tech, reasonable stretch
  Low  (1-4): requires skills the candidate lacks or touches areas they want to avoid
- Return ONLY the JSON array. No markdown, no code fences, no commentary.

Jobs:
{json.dumps(slim, indent=2, ensure_ascii=False)}
"""


# ─── Response parsing ─────────────────────────────────────────────────────────

def _extract_json(text: str) -> list[dict]:
    text = re.sub(r'```(?:json)?\s*', '', text).strip()
    start = text.find('[')
    end = text.rfind(']')
    if start == -1 or end == -1:
        raise ValueError(f"No JSON array found in AI response:\n{text[:500]}")
    return json.loads(text[start:end + 1])


# ─── Claude CLI discovery ─────────────────────────────────────────────────────

def _find_claude_binary() -> str:
    import shutil
    path = shutil.which("claude")
    if path:
        return path
    vscode_dir = os.path.expanduser("~/.vscode/extensions")
    pattern = os.path.join(vscode_dir, "anthropic.claude-code-*/resources/native-binary/claude")
    candidates = sorted(glob.glob(pattern), reverse=True)
    if candidates:
        return candidates[0]
    raise RuntimeError(
        "Could not find the 'claude' binary.\n"
        "Install the Claude Code CLI: npm install -g @anthropic-ai/claude-code\n"
        "Or set ai.primary to 'gemini' in config.yaml and add your free API key."
    )


# ─── Claude CLI backend ───────────────────────────────────────────────────────

def _analyze_claude_cli(prompt: str) -> list[dict]:
    binary = _find_claude_binary()
    result = subprocess.run(
        [binary, "-p", prompt],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Claude CLI exited {result.returncode}: {result.stderr.strip()}")
    return _extract_json(result.stdout)


# ─── Local LLM backend (OpenAI-compatible) ───────────────────────────────────

def _analyze_local_llm(prompt: str, endpoint: str, model: str) -> list[dict]:
    """
    Call a locally-hosted OpenAI-compatible endpoint (e.g. Gemma via llama.cpp/Ollama).
    Default endpoint: http://localhost:5000/v1/chat/completions
    """
    import urllib.request
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
    }).encode()
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read())
    text = data["choices"][0]["message"]["content"]
    return _extract_json(text)


# ─── Gemini API backend ───────────────────────────────────────────────────────

def _analyze_gemini(prompt: str, api_key: str, model: str) -> list[dict]:
    """
    Free tier: 1500 req/day on gemini-1.5-flash, 15 RPM.
    Get a free key at: https://aistudio.google.com/
    Uses the current google-genai SDK (not the deprecated google-generativeai).
    """
    import time as _time
    try:
        from google import genai
    except ImportError:
        raise ImportError("Run: pip install google-genai")
    client = genai.Client(api_key=api_key)
    # New SDK requires full model path (e.g. "models/gemini-2.0-flash")
    model_id = model if model.startswith("models/") else f"models/{model}"
    for attempt in range(3):
        try:
            response = client.models.generate_content(model=model_id, contents=prompt)
            return _extract_json(response.text)
        except Exception as e:
            if "429" in str(e) and attempt < 2:
                wait = 60 * (attempt + 1)
                print(f"\n  [Rate limit] Waiting {wait}s before retry...", end=" ", flush=True)
                _time.sleep(wait)
            else:
                raise


# ─── OpenRouter API backend ───────────────────────────────────────────────────

def _analyze_openrouter(prompt: str, api_key: str, model: str) -> list[dict]:
    """
    Call OpenRouter API (OpenAI-compatible endpoint).
    Get an API key from: https://openrouter.ai/
    """
    import requests
    import time as _time

    endpoint = "https://openrouter.ai/api/v1/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        # Optional but recommended by OpenRouter for request attribution.
        "HTTP-Referer": "https://github.com/zen/jobfinder",
        "X-Title": "jobfinder",
    }

    last_err: Exception | None = None
    for attempt in range(3):
        try:
            # (connect timeout, read timeout)
            resp = requests.post(endpoint, json=payload, headers=headers, timeout=(20, 420))
            if resp.status_code >= 400:
                body = resp.text[:500]
                raise RuntimeError(f"OpenRouter HTTP {resp.status_code}: {body}")
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
            return _extract_json(text)
        except Exception as e:
            last_err = e
            if attempt < 2:
                wait = 10 * (attempt + 1)
                print(f"\n  [OpenRouter retry {attempt + 1}/2] {e}. Waiting {wait}s...", end=" ", flush=True)
                _time.sleep(wait)
            else:
                raise RuntimeError(f"OpenRouter failed after 3 attempts: {last_err}")


# ─── Pre-filter ───────────────────────────────────────────────────────────────

def _needs_ai(job: dict, ai_max_days: int | None = None) -> bool:
    """
    Send to AI if:
    - role_priority < 99 (matched a keyword, or no keywords configured → priority=0)
    - OR is_faang
    When no keywords are configured in config.yaml, all jobs get role_priority=0
    and therefore all jobs are sent to AI.
    """
    if ai_max_days is not None:
        days = job.get("days_since_posted")
        if isinstance(days, int) and days > ai_max_days:
            return False
    return job.get("role_priority", 99) < 99 or job.get("is_faang", False)


# ─── Defaults for non-AI jobs ─────────────────────────────────────────────────

def _apply_defaults(job: dict) -> None:
    job.setdefault("role_match_score", 2)
    job.setdefault("profile_match_score", 2)
    job.setdefault("company_quality", "unknown")
    job.setdefault("tech_stack", [])
    job.setdefault("note", "No role match — low priority")


# ─── Public entry point ───────────────────────────────────────────────────────

def analyze(
    jobs: list[dict],
    config: dict,
    max_batches: int | None = None,
    ai_max_days: int | None = None,
) -> list[dict]:
    """
    Enrich each job with AI scores (role_match_score, profile_match_score,
    company_quality, tech_stack, note).

    Only role-matched + FAANG jobs go to AI. Others get default scores.
    Scoring.py handles the weighted overall_score calculation afterward.

    Performance note: Claude CLI subprocess ~180s/batch due to startup overhead.
    For faster runs, set GEMINI_API_KEY env var or add it in config.yaml.
    """
    ai_cfg = config.get("ai", {})
    primary = ai_cfg.get("primary", "claude_cli")
    fallback = ai_cfg.get("fallback", "gemini")
    batch_size = int(ai_cfg.get("batch_size", 50))
    gemini_key = (os.environ.get("GEMINI_API_KEY") or ai_cfg.get("gemini_api_key", "")).strip()
    gemini_model = ai_cfg.get("gemini_model", "gemini-1.5-flash")
    local_endpoint = ai_cfg.get("local_llm_endpoint", "http://localhost:5000/v1/chat/completions")
    local_model = ai_cfg.get("local_llm_model", "gemma")
    openrouter_key = (os.environ.get("OPENROUTER_API_KEY") or ai_cfg.get("openrouter_api_key", "")).strip()
    openrouter_model = ai_cfg.get("openrouter_model", "qwen/qwen3.6-plus:free")
    openrouter_batch_size = int(ai_cfg.get("openrouter_batch_size", 8))
    profile = config.get("profile", {})

    # Free OpenRouter models can be slow on large prompts; use a smaller default batch.
    if primary == "openrouter" or fallback == "openrouter":
        batch_size = min(batch_size, openrouter_batch_size)

    roles_config = config.get("roles", [])
    enriched = list(jobs)

    ai_indices   = [i for i, j in enumerate(enriched) if _needs_ai(j, ai_max_days=ai_max_days)]
    skip_indices = [i for i, j in enumerate(enriched) if not _needs_ai(j, ai_max_days=ai_max_days)]

    for i in skip_indices:
        _apply_defaults(enriched[i])

    ai_jobs = [enriched[i] for i in ai_indices]
    total   = len(ai_jobs)
    skipped = len(skip_indices)

    with_desc = sum(1 for j in ai_jobs if j.get("description"))
    print(f"[Analyzer] {total} jobs → AI ({with_desc} with scraped description), "
          f"{skipped} → default scores.")
    if ai_max_days is not None:
        print(f"  AI age filter: only jobs <= {ai_max_days} day(s) are sent to AI.")

    if total == 0:
        return enriched

    if primary == "claude_cli":
        print(f"  Backend: Claude CLI  |  batch_size={batch_size}  "
              f"|  ~{(total + batch_size - 1) // batch_size} batch(es)")
        print("  Tip: Add a free Gemini API key in config.yaml for ~10x faster runs.")
    elif primary == "openrouter":
        print(f"  Backend: OpenRouter  |  model={openrouter_model}  |  batch_size={batch_size}  "
              f"|  ~{(total + batch_size - 1) // batch_size} batch(es)")

    total_batches = (total + batch_size - 1) // batch_size
    if max_batches is not None:
        print(f"  [--max-batches {max_batches}] limiting to first {max_batches}/{total_batches} batch(es).")
        total_batches = max_batches

    for batch_start in range(0, min(total, total_batches * batch_size), batch_size):
        batch = ai_jobs[batch_start: batch_start + batch_size]
        batch_num = batch_start // batch_size + 1
        print(f"  Batch {batch_num}/{total_batches} ({len(batch)} jobs)...", end=" ", flush=True)

        prompt = _build_prompt(batch, profile, roles_config)
        results: list[dict] | None = None

        if primary == "claude_cli":
            try:
                results = _analyze_claude_cli(prompt)
                print("✓ Claude CLI")
            except Exception as e:
                print(f"\n  [!] Claude CLI failed: {e}")
        elif primary == "gemini" and gemini_key:
            try:
                results = _analyze_gemini(prompt, gemini_key, gemini_model)
                print("✓ Gemini")
            except Exception as e:
                print(f"\n  [!] Gemini failed: {e}")
        elif primary == "openrouter" and openrouter_key:
            try:
                results = _analyze_openrouter(prompt, openrouter_key, openrouter_model)
                print(f"✓ OpenRouter")
            except Exception as e:
                print(f"\n  [!] OpenRouter failed: {e}")
        elif primary == "local_llm":
            try:
                results = _analyze_local_llm(prompt, local_endpoint, local_model)
                print(f"✓ Local LLM ({local_model})")
            except Exception as e:
                print(f"\n  [!] Local LLM failed: {e}")

        if results is None:
            if fallback == "gemini" and gemini_key:
                try:
                    results = _analyze_gemini(prompt, gemini_key, gemini_model)
                    print("✓ Gemini (fallback)")
                except Exception as e:
                    print(f"\n  [!] Gemini fallback failed: {e}")
            elif fallback == "openrouter" and openrouter_key:
                try:
                    results = _analyze_openrouter(prompt, openrouter_key, openrouter_model)
                    print("✓ OpenRouter (fallback)")
                except Exception as e:
                    print(f"\n  [!] OpenRouter fallback failed: {e}")
            elif fallback == "claude_cli":
                try:
                    results = _analyze_claude_cli(prompt)
                    print("✓ Claude CLI (fallback)")
                except Exception as e:
                    print(f"\n  [!] Claude CLI fallback failed: {e}")
            elif fallback == "local_llm":
                try:
                    results = _analyze_local_llm(prompt, local_endpoint, local_model)
                    print(f"✓ Local LLM fallback ({local_model})")
                except Exception as e:
                    print(f"\n  [!] Local LLM fallback failed: {e}")

        if results is None:
            print("  [!] Both backends failed — using defaults for this batch.")
            for job in batch:
                _apply_defaults(job)
            continue

        result_map: dict[int, dict] = {r.get("idx", -1): r for r in results}
        for local_i, job in enumerate(batch):
            ai = result_map.get(local_i, {})
            job["role_match_score"]    = max(1, min(10, int(ai.get("role_match_score", 2))))
            job["profile_match_score"] = max(1, min(10, int(ai.get("profile_match_score", 2))))
            job["company_quality"]     = ai.get("company_quality", "unknown")
            # tech_stack already set by scraper — don't overwrite with AI guess
            # only backfill if scraper found nothing
            if not job.get("tech_stack") and ai.get("tech_stack"):
                job["tech_stack"] = ai["tech_stack"]
            job["note"] = ai.get("note", "")

    print(f"[Analyzer] Done. {total} AI-scored, {skipped} default-scored.")
    return enriched
