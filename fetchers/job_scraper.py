"""
Job Description Scraper

Scrapes the apply URL for each job to extract:
  - Full job description text (truncated to description_max_chars)
  - Tech stack keywords mentioned in the posting

Only scrapes jobs posted within `threshold_days` days — keeps it fast and focused.

URL domain → parsing strategy:
  *.myworkdayjobs.com  → Workday API endpoint (JSON, no JS needed)
  greenhouse.io        → BeautifulSoup on static HTML
  lever.co             → BeautifulSoup on static HTML
  smartrecruiters.com  → BeautifulSoup on static HTML
  ashbyhq.com          → BeautifulSoup on static HTML
  icims.com            → BeautifulSoup on static HTML
  workable.com         → BeautifulSoup on static HTML
  default              → BeautifulSoup best-effort on raw HTML

Results cached by URL hash in cache/jd_cache/ — TTL configurable.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from utils import normalize_whitespace

# Pre-compiled module-level patterns reused across every parse call
_RE_WORKDAY_URL  = re.compile(
    r'(https://[^/]+\.myworkdayjobs\.com)/(?:en-[A-Z]+/)?([^/]+)/job/[^/]+/[^_]+_([A-Za-z0-9_-]+)'
)
_RE_WORKDAY_SUB  = re.compile(r'https://([^.]+)\.')
_RE_GH_CLASS     = re.compile(r'job.post', re.I)
_RE_GH_FALLBACK  = re.compile(r'(content|description|posting)', re.I)
_RE_GENERIC_ID   = re.compile(r'job.?(description|detail|content)', re.I)
_RE_GENERIC_CLS1 = re.compile(r'job.?(description|detail|body|content)', re.I)
_RE_GENERIC_CLS2 = re.compile(r'(description|posting|listing)', re.I)
_RE_TRACKING_QS  = re.compile(r'[?&](utm_source|utm_medium|ref|source)=[^&]*')

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


# ─── Cache helpers ────────────────────────────────────────────────────────────

def _url_hash(url: str) -> str:
    return hashlib.md5(url.encode()).hexdigest()[:16]


def _cache_path(cache_dir: str, url: str) -> str:
    return os.path.join(cache_dir, "jd_cache", f"{_url_hash(url)}.json")


def _load_cached(cache_dir: str, url: str, ttl_hours: float) -> dict | None:
    path = _cache_path(cache_dir, url)
    if not os.path.exists(path):
        return None
    age_hours = (time.time() - os.path.getmtime(path)) / 3600
    if age_hours > ttl_hours:
        return None
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    # Don't serve failed results from cache — always retry those
    if not data.get("description"):
        return None
    return data


def _save_cache(cache_dir: str, url: str, data: dict) -> None:
    # Only cache successful scrapes — failures should be retried each run
    if not data.get("description"):
        return
    os.makedirs(os.path.join(cache_dir, "jd_cache"), exist_ok=True)
    with open(_cache_path(cache_dir, url), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


# ─── Text cleaning ────────────────────────────────────────────────────────────

def _clean(text: str, max_chars: int) -> str:
    text = normalize_whitespace(text)
    return text[:max_chars] if len(text) > max_chars else text


# ─── Tech stack — compiled once at module load ────────────────────────────────
# (canonical_name, compiled_pattern) — ~130 entries
# Patterns compiled with re.IGNORECASE at import time, not per-call.

_TECH_RAW: list[tuple[str, str]] = [
        # ── Languages ────────────────────────────────────────────────────────
        ("Python",       r"Python"),
        ("Go",           r"\bGo(?:lang)?\b"),
        ("Rust",         r"\bRust\b"),
        ("Java",         r"\bJava\b(?!Script)"),
        ("C++",          r"C\+\+"),
        ("C",            r"\bC\b(?! sharp| #)"),
        ("C#",           r"C#|C sharp"),
        ("TypeScript",   r"TypeScript"),
        ("JavaScript",   r"JavaScript"),
        ("Scala",        r"\bScala\b"),
        ("Ruby",         r"\bRuby\b"),
        ("Swift",        r"\bSwift\b"),
        ("Kotlin",       r"\bKotlin\b"),
        ("R",            r"\bR\b(?= programming| language| studio)"),
        ("Elixir",       r"\bElixir\b"),
        ("Haskell",      r"\bHaskell\b"),
        ("PHP",          r"\bPHP\b"),
        ("Bash",         r"\bBash\b|\bShell scripting\b"),
        ("MATLAB",       r"\bMATLAB\b"),
        # ── Cloud ─────────────────────────────────────────────────────────────
        ("AWS",          r"\bAWS\b|Amazon Web Services"),
        ("GCP",          r"\bGCP\b|Google Cloud Platform|Google Cloud"),
        ("Azure",        r"\bAzure\b|Microsoft Azure"),
        ("AWS Lambda",   r"AWS Lambda|Lambda functions?"),
        ("AWS S3",       r"\bS3\b|Amazon S3"),
        ("AWS EC2",      r"\bEC2\b|Amazon EC2"),
        ("AWS EKS",      r"\bEKS\b"),
        ("AWS ECS",      r"\bECS\b"),
        ("AWS RDS",      r"\bRDS\b|Amazon RDS"),
        ("CloudFormation",r"CloudFormation"),
        ("AWS CDK",      r"\bCDK\b|Cloud Development Kit"),
        ("Pulumi",       r"\bPulumi\b"),
        # ── Containers / Orchestration ────────────────────────────────────────
        ("Kubernetes",   r"Kubernetes|K8s"),
        ("Docker",       r"\bDocker\b"),
        ("Helm",         r"\bHelm\b"),
        ("OpenShift",    r"OpenShift"),
        ("containerd",   r"containerd"),
        ("Podman",       r"\bPodman\b"),
        # ── IaC / Config ──────────────────────────────────────────────────────
        ("Terraform",    r"\bTerraform\b"),
        ("Ansible",      r"\bAnsible\b"),
        ("Puppet",       r"\bPuppet\b"),
        ("Chef",         r"\bChef\b"),
        ("Packer",       r"\bPacker\b"),
        ("Vault",        r"\bVault\b|HashiCorp Vault"),
        ("Consul",       r"\bConsul\b|HashiCorp Consul"),
        # ── CI/CD ─────────────────────────────────────────────────────────────
        ("CI/CD",        r"CI/CD|continuous integration|continuous delivery|continuous deployment"),
        ("GitHub Actions", r"GitHub Actions"),
        ("GitLab CI",    r"GitLab CI(?:/CD)?"),
        ("Jenkins",      r"\bJenkins\b"),
        ("ArgoCD",       r"Argo\s?CD"),
        ("Tekton",       r"\bTekton\b"),
        ("CircleCI",     r"CircleCI"),
        ("Travis CI",    r"Travis CI"),
        ("Spinnaker",    r"\bSpinnaker\b"),
        ("Buildkite",    r"\bBuildkite\b"),
        # ── Observability ─────────────────────────────────────────────────────
        ("Prometheus",   r"\bPrometheus\b"),
        ("Grafana",      r"\bGrafana\b"),
        ("Datadog",      r"\bDatadog\b"),
        ("Splunk",       r"\bSplunk\b"),
        ("OpenTelemetry",r"OpenTelemetry|OTel"),
        ("Jaeger",       r"\bJaeger\b"),
        ("Zipkin",       r"\bZipkin\b"),
        ("ELK Stack",    r"ELK Stack|Elasticsearch|Kibana|Logstash"),
        ("New Relic",    r"New Relic"),
        ("PagerDuty",    r"PagerDuty"),
        # ── Service Mesh / Networking ─────────────────────────────────────────
        ("Istio",        r"\bIstio\b"),
        ("Envoy",        r"\bEnvoy\b"),
        ("gRPC",         r"\bgRPC\b"),
        ("REST",         r"\bREST(?:ful)?\b|\bREST API\b"),
        ("GraphQL",      r"\bGraphQL\b"),
        ("Nginx",        r"\bNginx\b"),
        ("HAProxy",      r"\bHAProxy\b"),
        ("Linkerd",      r"\bLinkerd\b"),
        # ── Databases ─────────────────────────────────────────────────────────
        ("PostgreSQL",   r"PostgreSQL|Postgres"),
        ("MySQL",        r"\bMySQL\b"),
        ("SQLite",       r"\bSQLite\b"),
        ("MongoDB",      r"\bMongoDB\b"),
        ("Redis",        r"\bRedis\b"),
        ("Cassandra",    r"\bCassandra\b"),
        ("DynamoDB",     r"\bDynamoDB\b"),
        ("BigQuery",     r"\bBigQuery\b"),
        ("Snowflake",    r"\bSnowflake\b"),
        ("Redshift",     r"\bRedshift\b"),
        ("ClickHouse",   r"\bClickHouse\b"),
        ("CockroachDB",  r"CockroachDB"),
        ("Spanner",      r"\bSpanner\b|Cloud Spanner"),
        ("Cosmos DB",    r"Cosmos DB"),
        ("Elasticsearch",r"\bElasticsearch\b"),
        ("Neo4j",        r"\bNeo4j\b"),
        # ── Messaging / Streaming ─────────────────────────────────────────────
        ("Kafka",        r"\bKafka\b"),
        ("RabbitMQ",     r"\bRabbitMQ\b"),
        ("Pub/Sub",      r"Pub/Sub|Google Pub/Sub"),
        ("SQS",          r"\bSQS\b|Amazon SQS"),
        ("SNS",          r"\bSNS\b|Amazon SNS"),
        ("NATS",         r"\bNATS\b"),
        ("Kinesis",      r"\bKinesis\b|Amazon Kinesis"),
        ("Pulsar",       r"Apache Pulsar"),
        # ── Data / Analytics ──────────────────────────────────────────────────
        ("Spark",        r"Apache Spark|\bSpark\b"),
        ("Hadoop",       r"\bHadoop\b"),
        ("Flink",        r"Apache Flink|\bFlink\b"),
        ("Airflow",      r"\bAirflow\b|Apache Airflow"),
        ("dbt",          r"\bdbt\b"),
        ("Databricks",   r"\bDatabricks\b"),
        ("Pandas",       r"\bPandas\b"),
        ("NumPy",        r"\bNumPy\b"),
        ("dask",         r"\bDask\b"),
        ("Presto",       r"\bPresto\b|\bTrino\b"),
        # ── AI / ML ───────────────────────────────────────────────────────────
        ("PyTorch",      r"\bPyTorch\b"),
        ("TensorFlow",   r"\bTensorFlow\b"),
        ("JAX",          r"\bJAX\b"),
        ("scikit-learn", r"scikit-learn|sklearn"),
        ("Hugging Face", r"Hugging Face|HuggingFace"),
        ("LangChain",    r"\bLangChain\b"),
        ("LlamaIndex",   r"LlamaIndex|llama-index"),
        ("LLM",          r"\bLLM\b|Large Language Model"),
        ("RAG",          r"\bRAG\b|Retrieval.Augmented"),
        ("MLflow",       r"\bMLflow\b"),
        ("Kubeflow",     r"\bKubeflow\b"),
        ("Ray",          r"\bRay\b"),
        ("ONNX",         r"\bONNX\b"),
        ("CUDA",         r"\bCUDA\b"),
        ("OpenAI API",   r"OpenAI API|OpenAI SDK"),
        ("Vertex AI",    r"Vertex AI"),
        ("SageMaker",    r"\bSageMaker\b"),
        ("computer vision", r"computer vision"),
        ("NLP",          r"\bNLP\b|natural language processing"),
        ("reinforcement learning", r"reinforcement learning"),
        # ── Frontend / Web ────────────────────────────────────────────────────
        ("React",        r"\bReact(?:\.js)?\b"),
        ("Vue",          r"\bVue(?:\.js)?\b"),
        ("Angular",      r"\bAngular\b"),
        ("Node.js",      r"\bNode\.js\b"),
        ("Next.js",      r"\bNext\.js\b"),
        ("FastAPI",      r"\bFastAPI\b"),
        ("Flask",        r"\bFlask\b"),
        ("Django",       r"\bDjango\b"),
        ("Spring",       r"\bSpring(?:\s?Boot)?\b"),
        ("gRPC",         r"\bgRPC\b"),
        # ── Security ──────────────────────────────────────────────────────────
        ("Vault",        r"\bVault\b"),
        ("OAuth",        r"\bOAuth\b"),
        ("OIDC",         r"\bOIDC\b|OpenID Connect"),
        ("zero trust",   r"zero.trust"),
        ("SIEM",         r"\bSIEM\b"),
        ("Snyk",         r"\bSnyk\b"),
        ("SonarQube",    r"\bSonarQube\b"),
        # ── Systems / OS ──────────────────────────────────────────────────────
        ("Linux",        r"\bLinux\b"),
        ("Unix",         r"\bUnix\b"),
        ("distributed systems", r"distributed systems"),
        ("microservices",r"microservices"),
        ("eBPF",         r"\beBPF\b"),
        ("WASM",         r"\bWasm\b|WebAssembly"),
        ("POSIX",        r"\bPOSIX\b"),
]

# Compile once at module load; deduplicated by canonical name
_seen = set()
_TECH_PATTERNS: list[tuple[str, re.Pattern]] = []
for _canonical, _pat in _TECH_RAW:
    if _canonical not in _seen:
        _TECH_PATTERNS.append((_canonical, re.compile(_pat, re.IGNORECASE)))
        _seen.add(_canonical)
del _seen, _canonical, _pat


# Supplementary substring matches for keywords that \b word boundaries commonly miss.
# Format: (canonical_name, lowercase_substring)
# Used as a fallback pass on text.lower() — only fires if the regex pass missed it.
_TECH_SUBSTRINGS: list[tuple[str, str]] = [
    ("Python",    "python"),
    ("Go",        "golang"),   # catches "Golang" when \bGo(?:lang)?\b failed
    ("Java",      "java"),
    # NOTE: "Rust" intentionally omitted — \bRust\b regex is sufficient and
    # "rust" substring would false-match "trusted", "frustrated", etc.
    ("TypeScript","typescript"),
    ("JavaScript","javascript"),
    ("Kotlin",    "kotlin"),
    ("AWS",       "amazon web services"),
    ("GCP",       "google cloud"),
    ("Kubernetes","kubernetes"),
    ("Docker",    "docker"),
    ("Terraform", "terraform"),
    ("CI/CD",     "ci/cd"),
    ("Linux",     "linux"),
    ("PyTorch",   "pytorch"),
    ("TensorFlow","tensorflow"),
    ("Spark",     "apache spark"),
    ("Kafka",     "apache kafka"),
    ("PostgreSQL","postgresql"),
    ("MongoDB",   "mongodb"),
    ("Redis",     "redis"),
    ("Prometheus","prometheus"),
    ("Grafana",   "grafana"),
    ("Datadog",   "datadog"),
    ("FastAPI",   "fastapi"),
    ("LLM",       "large language model"),
]


def _extract_tech(text: str) -> list[str]:
    """
    Scan text for tech stack keywords.

    Two-pass approach:
      1. Pre-compiled regex patterns (handles most cases, honours word boundaries).
      2. Supplementary lowercase substring scan for keywords that word boundaries
         commonly miss (e.g. 'Python3.9', 'Golang', 'apache kafka').
    """
    found = {canonical for canonical, pat in _TECH_PATTERNS if pat.search(text)}

    # Second pass: substring scan on lowercased text for commonly missed keywords
    lower = text.lower()
    for canonical, substr in _TECH_SUBSTRINGS:
        if canonical not in found and substr in lower:
            found.add(canonical)

    # Return in deterministic insertion order (preserve _TECH_PATTERNS ordering)
    seen_order = {c: i for i, (c, _) in enumerate(_TECH_PATTERNS)}
    return sorted(found, key=lambda c: seen_order.get(c, 9999))


# ─── Domain-specific parsers ──────────────────────────────────────────────────

def _parse_workday(url: str, max_chars: int) -> dict | None:
    """
    Workday job description parser.

    Strategy (Option B first, Option A fallback):
      B — Scrape the HTML page directly.
          Workday renders server-side HTML; the JD lives in
          <div data-automation-id="jobPostingDescription">.
      A — REST API endpoint (some instances still respond).
          UI:  https://company.wd1.myworkdayjobs.com/en-US/External/job/Location/Title_JR123
          API: https://company.wd1.myworkdayjobs.com/wday/cxs/company/External/jobs/JR123/
    """
    # ── Option B: HTML page ───────────────────────────────────────────────────
    result = _parse_workday_html(url, max_chars)
    if result:
        return result

    # ── Option A: REST API (fallback) ─────────────────────────────────────────
    result = _parse_workday_api(url, max_chars)
    if result:
        return result

    # ── Option C: Playwright (last resort for JS-rendered instances) ──────────
    return _parse_workday_playwright(url, max_chars)


def _parse_workday_html(url: str, max_chars: int) -> dict | None:
    """Scrape Workday job HTML page for the JD container."""
    try:
        resp = SESSION.get(url, timeout=15)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "html.parser")
        div = (
            soup.find(attrs={"data-automation-id": "jobPostingDescription"}) or
            soup.find("div", attrs={"data-automation-id": re.compile(r"jobPosting", re.I)}) or
            soup.find("div", class_=re.compile(r"job.?posting.?description|gwt-richtext", re.I))
        )
        if div:
            text = _clean(div.get_text(separator=" "), max_chars)
            if len(text) > 100:
                return {"description": text, "tech_stack": _extract_tech(text), "method": "workday_html"}
        return None
    except Exception:
        return None


def _parse_workday_api(url: str, max_chars: int) -> dict | None:
    """Workday REST API fallback — converts UI URL to /wday/cxs/... endpoint."""
    m = _RE_WORKDAY_URL.match(url)
    if not m:
        return None

    base, board, job_id = m.group(1), m.group(2), m.group(3)
    subdomain = _RE_WORKDAY_SUB.match(base).group(1)
    api_url = f"{base}/wday/cxs/{subdomain}/{board}/jobs/{job_id}/"

    try:
        resp = SESSION.get(api_url, timeout=15)
        if resp.status_code != 200:
            return None
        data = resp.json()
        desc = data.get("jobPostingInfo", {}).get("jobDescription", "") or ""
        soup = BeautifulSoup(desc, "html.parser")
        text = _clean(soup.get_text(separator=" "), max_chars)
        return {"description": text, "tech_stack": _extract_tech(text), "method": "workday_api"}
    except Exception:
        return None


def _parse_greenhouse(url: str, max_chars: int) -> dict | None:
    """
    Greenhouse: static HTML.
    boards.greenhouse.io      → <div id="content">
    job-boards.greenhouse.io  → <div class="job-post-container"> or similar
    """
    try:
        resp = SESSION.get(url, timeout=15)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "html.parser")
        div = (
            soup.find("div", id="content") or
            soup.find("div", class_=_RE_GH_CLASS) or
            soup.find("div", class_=_RE_GH_FALLBACK) or
            soup.find("section", class_=_RE_GH_CLASS)
        )
        if not div:
            return None
        text = _clean(div.get_text(separator=" "), max_chars)
        if len(text) < 100:
            return None
        return {"description": text, "tech_stack": _extract_tech(text), "method": "greenhouse"}
    except Exception:
        return None


def _parse_lever(url: str, max_chars: int) -> dict | None:
    """
    Lever: job posting page (NOT the /apply form).
    Simplify links go to /apply — strip it to get the real description page.
    Description lives in <div class='section-wrapper'> sections.
    """
    # Strip /apply suffix and query params to get the canonical job posting URL
    clean_url = re.sub(r'/apply.*$', '', url.split('?')[0])
    try:
        resp = SESSION.get(clean_url, timeout=15)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "html.parser")
        # Lever postings: multiple <div class="section"> inside <div class="sections">
        sections = soup.find("div", class_="sections") or soup.find("div", class_="section-wrapper")
        if sections:
            text = _clean(sections.get_text(separator=" "), max_chars)
            if len(text) > 100:
                return {"description": text, "tech_stack": _extract_tech(text), "method": "lever"}
        # Fallback: content div
        div = soup.find("div", class_="content")
        if div:
            text = _clean(div.get_text(separator=" "), max_chars)
            if len(text) > 100:
                return {"description": text, "tech_stack": _extract_tech(text), "method": "lever_content"}
        return None
    except Exception:
        return None


def _parse_ashby(url: str, max_chars: int) -> dict | None:
    """
    Ashby HQ: JS-rendered page, but exposes a GraphQL API.
    URL pattern: jobs.ashbyhq.com/{org}/{job-uuid}[/application]
    API: POST https://jobs.ashbyhq.com/api/non-user-graphql
    """
    try:
        path = urlparse(url).path.strip("/")
        parts = path.split("/")
        if len(parts) < 2:
            return None
        org, job_id = parts[0], parts[1]
        # Strip /application suffix if present
        job_id = job_id.split("?")[0]

        payload = {
            "operationName": "ApiJobPosting",
            "variables": {"organizationHostedJobsPageName": org, "jobPostingId": job_id},
            "query": (
                "query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) {"
                "  jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) {"
                "    id title descriptionHtml"
                "  }"
                "}"
            ),
        }
        resp = SESSION.post(
            "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting",
            json=payload,
            timeout=15,
        )
        if resp.status_code != 200:
            return None
        jp = resp.json().get("data", {}).get("jobPosting")
        if not jp:
            return None
        soup = BeautifulSoup(jp.get("descriptionHtml", ""), "html.parser")
        text = _clean(soup.get_text(separator=" "), max_chars)
        if len(text) < 100:
            return None
        return {"description": text, "tech_stack": _extract_tech(text), "method": "ashby_api"}
    except Exception:
        return None


def _parse_workday_playwright(url: str, max_chars: int) -> dict | None:
    """
    Playwright fallback for Workday pages that are fully JS-rendered.
    Loads the page in a headless browser, waits for the JD container to appear.
    Only called after the HTML and API strategies both fail.
    """
    try:
        from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
    except ImportError:
        return None

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_extra_http_headers({"Accept-Language": "en-US,en;q=0.9"})
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            # Wait for Workday to render the JD container
            try:
                page.wait_for_selector(
                    '[data-automation-id="jobPostingDescription"]',
                    timeout=15000,
                )
            except PWTimeout:
                browser.close()
                return None
            html = page.inner_html('[data-automation-id="jobPostingDescription"]')
            browser.close()

        soup = BeautifulSoup(html, "html.parser")
        text = _clean(soup.get_text(separator=" "), max_chars)
        if len(text) < 100:
            return None
        return {"description": text, "tech_stack": _extract_tech(text), "method": "workday_playwright"}
    except Exception:
        return None


def _parse_playwright_generic(url: str, max_chars: int) -> dict | None:
    """
    Playwright fallback for any JS-rendered site where static scraping fails.
    Uses innerText on the body to extract content after JS execution.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(url, wait_until="networkidle", timeout=30000)
            text = page.evaluate("() => document.body.innerText")
            browser.close()

        if not text or len(text.strip()) < 100:
            return None
        text = _clean(text, max_chars)
        return {"description": text, "tech_stack": _extract_tech(text), "method": "playwright_generic"}
    except Exception:
        return None


def _parse_generic(url: str, max_chars: int) -> dict | None:
    """
    Best-effort: fetch HTML, strip nav/header/footer, return body text.
    Works reasonably well for SmartRecruiters, Ashby, iCIMS, Workable, etc.
    """
    try:
        resp = SESSION.get(url, timeout=15)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "html.parser")

        # Remove noisy elements
        for tag in soup.find_all(["nav", "header", "footer", "script",
                                  "style", "noscript", "iframe"]):
            tag.decompose()

        # Try common job description containers first
        for selector in [
            {"id": _RE_GENERIC_ID},
            {"class": _RE_GENERIC_CLS1},
            {"class": _RE_GENERIC_CLS2},
        ]:
            el = soup.find(True, selector)
            if el and len(el.get_text(strip=True)) > 200:
                text = _clean(el.get_text(separator=" "), max_chars)
                return {"description": text, "tech_stack": _extract_tech(text), "method": "generic_targeted"}

        # Last resort: whole body
        body = soup.find("body")
        if body:
            text = _clean(body.get_text(separator=" "), max_chars)
            if len(text) > 100:
                return {"description": text, "tech_stack": _extract_tech(text), "method": "generic_body"}
        return None
    except Exception:
        return None


# ─── URL router ───────────────────────────────────────────────────────────────

def _normalize_url(url: str) -> str:
    """
    Strip Simplify tracking params and /apply suffixes that redirect to forms
    instead of job description pages.
    """
    url = _RE_TRACKING_QS.sub('', url)
    return url.rstrip('?&')


def _scrape_url(url: str, max_chars: int) -> dict:
    """Route to the right parser based on URL domain."""
    url = _normalize_url(url)
    host = urlparse(url).netloc.lower()

    if "myworkdayjobs.com" in host or "myworkdaysite.com" in host:
        result = _parse_workday(url, max_chars)
    elif "greenhouse.io" in host:
        result = _parse_greenhouse(url, max_chars)
    elif "lever.co" in host:
        result = _parse_lever(url, max_chars)
    elif "ashbyhq.com" in host:
        result = _parse_ashby(url, max_chars)
    else:
        result = _parse_generic(url, max_chars)
        # For JS-heavy sites (Oracle Cloud, iCIMS, etc.) that static parsing can't reach
        if not result or not result.get("description"):
            result = _parse_playwright_generic(url, max_chars)

    return result or {"description": None, "tech_stack": [], "method": "failed"}


# ─── Public entry point ───────────────────────────────────────────────────────

def scrape_descriptions(
    jobs: list[dict],
    config: dict,
    cache_dir: str = "cache",
    threshold_days: int | None = None,
) -> list[dict]:
    """
    For each job posted within threshold_days, fetch and attach:
      job["description"]  — cleaned job description text
      job["tech_stack"]   — list of detected tech keywords

    Jobs outside the threshold or that fail to scrape get description=None.
    Results are cached per URL to avoid re-scraping.

    Returns the same list (mutated in place) for convenience.
    """
    scrape_cfg = config.get("scraping", {})
    if threshold_days is None:
        threshold_days = int(scrape_cfg.get("threshold_days", 15))
    max_chars   = int(scrape_cfg.get("description_max_chars", 1200))
    delay       = float(scrape_cfg.get("request_delay", 0.5))
    ttl_hours   = float(scrape_cfg.get("cache_ttl_hours", 24))

    to_scrape = [
        j for j in jobs
        if (j.get("days_since_posted") or 999) <= threshold_days
        and j.get("apply_url")
        and (not j.get("description") or not j.get("tech_stack"))  # skip if already fully populated
    ]

    skipped   = len(jobs) - len(to_scrape)
    cached_n  = 0
    scraped_n = 0
    failed_n  = 0

    print(f"[Scraper] {len(to_scrape)} jobs to scrape (≤{threshold_days}d old), "
          f"{skipped} skipped (older or no URL).")

    for i, job in enumerate(to_scrape):
        url = job["apply_url"]

        # ── Check cache ──────────────────────────────────────────────────────
        cached = _load_cached(cache_dir, url, ttl_hours)
        if cached:
            if cached.get("description"):
                job["description"] = cached["description"]
            if cached.get("tech_stack"):
                job["tech_stack"] = cached["tech_stack"]
            elif job.get("description") and not job.get("tech_stack"):
                # Cache exists but has no tech_stack — re-extract from cached desc
                job["tech_stack"] = _extract_tech(job["description"])
            cached_n += 1
            continue

        # If job already has a description (from DB) but no tech_stack and no JD cache,
        # extract tech from the existing description rather than re-scraping.
        if job.get("description") and not job.get("tech_stack"):
            job["tech_stack"] = _extract_tech(job["description"])
            cached_n += 1
            continue

        # ── Scrape ───────────────────────────────────────────────────────────
        result = _scrape_url(url, max_chars)
        _save_cache(cache_dir, url, result)

        if result["description"]:
            job["description"] = result["description"]
            if result.get("tech_stack"):
                job["tech_stack"] = result["tech_stack"]
            scraped_n += 1
            status = "✓"
        else:
            failed_n += 1
            status = "✗"

        # Live progress line — overwrite in place
        pct = round((i + 1) / len(to_scrape) * 100)
        bar_filled = pct // 5
        bar = "█" * bar_filled + "░" * (20 - bar_filled)
        print(
            f"\r  [{bar}] {pct:3}%  "
            f"{i+1}/{len(to_scrape)}  "
            f"✓{scraped_n} cached:{cached_n} ✗{failed_n}  "
            f"last: {status} {job.get('company','')[:20]:<20}",
            end="",
            flush=True,
        )

        time.sleep(delay)

    print()  # newline after progress bar
    print(f"[Scraper] Done. scraped={scraped_n} cached={cached_n} failed={failed_n}")
    return jobs
