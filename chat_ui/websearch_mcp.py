#!/usr/bin/env python3
"""
PolyStudio Web Search & Internet Toolkit MCP Server (stdio, JSON-RPC 2.0, MCP 2025-06-18).

Provides full, API-key-free internet capabilities for Qwen4-35B-A3B:
  - web_search       : Multi-backend web search (Yahoo, Brave, auto fallback) with clean direct URLs
  - web_image_search : Image reference search via Bing + Pillow resize -> native MCP image blocks for Vision
  - web_fetch        : Clean webpage/docs reader (primp Chrome TLS + BS4/lxml) with optional link/file extraction
  - web_news         : Recent news, releases, and announcements
  - web_download     : Download files (.stl, .3mf, .obj, .glb, .zip, .pdf, textures, code) to disk + optional unzip
  - web_view_image   : Fetch any specific image URL and attach it directly to Vision (mmproj)
  - web_api_request  : Full HTTP GET/POST/HEAD client for REST/JSON/GraphQL APIs (GitHub, HuggingFace, etc.)

Stdout is strictly reserved for newline-delimited JSON-RPC messages.
"""
from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import html as _html_mod
import io
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup
from ddgs import DDGS
from PIL import Image, ImageDraw, ImageFont

try:
    import primp as _primp
except ImportError:
    _primp = None

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import doc_vision  # noqa: E402

# Ensure third-party loggers never pollute stdout
logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="[web-mcp] %(levelname)s %(message)s")
for _noisy in ("ddgs", "primp", "urllib3", "requests", "pypdf", "pypdf._cmap"):
    logging.getLogger(_noisy).setLevel(logging.ERROR)

SERVER_INFO = {"name": "polystudio-web-toolkit", "version": "1.0.0"}
PROTOCOL_VERSION = "2025-06-18"

_POLY_ROOT = Path(__file__).resolve().parent.parent
_PROJECTS_FILE = _POLY_ROOT / "chats" / "projects.json"
DEFAULT_DOWNLOAD_DIR = Path.home() / "Downloads" / "PolyStudio"
REFS_DIR = DEFAULT_DOWNLOAD_DIR / "refs"
MAX_DOWNLOAD_BYTES = 150 * 1024 * 1024  # 150 MB safety cap for SSD hygiene
_BLOCKED_DOWNLOAD_ROOTS = [
    Path(r"C:\Windows").resolve(),
    Path(r"C:\Program Files").resolve(),
    Path(r"C:\Program Files (x86)").resolve(),
]


def _allowed_download_roots(extra_roots: list[Path] | None = None) -> list[Path]:
    home = Path.home()
    cands: list[Path] = [
        _POLY_ROOT,
        DEFAULT_DOWNLOAD_DIR,
        home / "Downloads",
        home / "Desktop",
        home / "Documents",
    ]
    if extra_roots:
        cands.extend(extra_roots)
    if _PROJECTS_FILE.is_file():
        try:
            for proj in json.loads(_PROJECTS_FILE.read_text(encoding="utf-8")):
                if isinstance(proj, dict) and proj.get("path"):
                    cands.append(Path(str(proj["path"])))
        except Exception:
            pass
    out: list[Path] = []
    seen: set[str] = set()
    for c in cands:
        try:
            rp = c.resolve()
            k = str(rp).lower()
            if k not in seen:
                seen.add(k)
                out.append(rp)
        except Exception:
            continue
    return out


def _check_download_dir(save_dir: Path, extra_roots: list[Path] | None = None, policy_approved: bool = False) -> Path:
    resolved = save_dir.resolve()
    for blk in _BLOCKED_DOWNLOAD_ROOTS:
        try:
            resolved.relative_to(blk)
            raise PermissionError(f"Downloading inside protected system directory is blocked: {blk}")
        except ValueError:
            pass
    if policy_approved:
        return resolved
    roots = _allowed_download_roots(extra_roots)
    for root in roots:
        try:
            resolved.relative_to(root)
            return resolved
        except ValueError:
            continue
    allowed = ", ".join(str(r) for r in roots)
    raise PermissionError(f"Download target must be inside allowed workspace directories ({allowed}). Refused: {resolved}")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
)

TOOLS = [
    {
        "name": "web_search",
        "description": "Search the live internet for facts, docs, releases, news, or benchmarks. Returns titles, URLs, and snippets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query."},
                "topic": {
                    "type": "string",
                    "description": "Search mode: 'web' (default) or 'news' for recent news/releases.",
                    "enum": ["web", "news"],
                },
                "max_results": {"type": "integer", "description": "Results count (1-10, default 6)."},
                "timelimit": {
                    "type": "string",
                    "description": "Optional freshness: 'd' (day), 'w' (week), 'm' (month), 'y' (year).",
                    "enum": ["d", "w", "m", "y"],
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "web_image_search",
        "description": "Search the internet for reference photos, diagrams, or blueprints and return them directly to Vision.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Visual search query."},
                "count": {"type": "integer", "description": "Number of images to attach (1-4, default 3)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "web_fetch",
        "description": (
            "Fetch a webpage URL (extracting clean text, page image URLs, and optional links), "
            "or directly view an online image or PDF URL in Vision."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Full http:// or https:// URL (webpage, image, or PDF)."},
                "max_chars": {"type": "integer", "description": "Max characters (500-20000, default 10000)."},
                "include_links": {"type": "boolean", "description": "Also list notable links/download URLs (default false)."},
            },
            "required": ["url"],
        },
    },
    {
        "name": "web_download",
        "description": "Download a file from an http(s) URL into an allowed workspace/downloads directory, with optional safe ZIP extraction.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Direct http:// or https:// download URL."},
                "filename": {"type": "string", "description": "Optional target filename."},
                "save_dir": {"type": "string", "description": "Optional allowed target directory (defaults to chat uploads or Downloads/PolyStudio)."},
                "extract_zip": {"type": "boolean", "description": "Safely unpack .zip archive into subfolder (default false)."},
            },
            "required": ["url"],
        },
    },
    {
        "name": "web_view_image",
        "description": "Fetch a direct image (or PDF page) URL and attach it directly to Vision, with optional region zoom.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Direct http:// or https:// image or PDF URL."},
                "max_size": {"type": "integer", "description": "Max longest side in px (256-1024, default 1024)."},
                "region": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Optional normalized crop [x1,y1,x2,y2] (0..1) to zoom into details.",
                },
            },
            "required": ["url"],
        },
    },
    {
        "name": "web_api_request",
        "description": "Make a direct HTTP GET/POST/HEAD request to a public REST/JSON/GraphQL API.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Full http:// or https:// API endpoint URL."},
                "method": {"type": "string", "enum": ["GET", "POST", "HEAD"], "description": "HTTP method (default GET)."},
                "headers": {"type": "object", "description": "Optional HTTP headers."},
                "params": {"type": "object", "description": "Optional URL query parameters."},
                "json_body": {"type": "object", "description": "Optional JSON request body (for POST)."},
                "max_chars": {"type": "integer", "description": "Max response chars (500-20000, default 12000)."},
            },
            "required": ["url"],
        },
    },
]


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(val)))
    except (TypeError, ValueError):
        return default


def _text_result(text: str, is_error: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if is_error:
        out["isError"] = True
    return out


def _safe_filename(name: str, fallback: str = "downloaded_file.bin") -> str:
    name = unquote(name).strip()
    name = Path(name).name  # strip any directory traversal
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(". ")
    if not name:
        return fallback
    return name[:180]


# ---------------------------------------------------------------------------
# WebSearch v3: Persistent keep-alive pool, non-blocking race, circuit breaker & TTL cache
# ---------------------------------------------------------------------------
_SEARCH_GLOBAL_BUDGET_S = 12.0
_SEARCH_WAVE1_BUDGET_S = 6.5
_SEARCH_GRACE_WINDOW_S = 1.2
_SEARCH_ENGINE_TIMEOUT_S = 5.5
_SEARCH_CACHE_TTL_S = 300.0
_SEARCH_CACHE_MAX = 64

_POOL_LOCK = threading.Lock()
_SHARED_POOL: concurrent.futures.ThreadPoolExecutor | None = None
_TLS_LOCAL = threading.local()

_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE: OrderedDict[tuple[Any, ...], tuple[float, dict[str, Any]]] = OrderedDict()

_HEALTH_LOCK = threading.Lock()
_PROVIDER_HEALTH: dict[str, dict[str, Any]] = {}

_TRACKING_QUERY_KEYS = frozenset({
    "fbclid", "gclid", "yclid", "mc_cid", "mc_eid", "msclkid",
    "ref_src", "ref_url", "spm", "ved", "usg", "ei", "sxsrf",
})
_AD_OR_BAD_HOSTS = (
    "r.search.yahoo.com",
    "search.yahoo.com",
    "yabs.yandex.",
    "an.yandex.",
)


def _get_shared_pool() -> concurrent.futures.ThreadPoolExecutor:
    global _SHARED_POOL
    with _POOL_LOCK:
        if _SHARED_POOL is None:
            _SHARED_POOL = concurrent.futures.ThreadPoolExecutor(
                max_workers=6, thread_name_prefix="webmcp"
            )
        return _SHARED_POOL


def _detect_proxy() -> str | None:
    for var in ("DDGS_PROXY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        val = (os.environ.get(var) or "").strip()
        if val:
            return val
    return None


def _get_primp_client(timeout: float = _SEARCH_ENGINE_TIMEOUT_S) -> Any:
    if _primp is None:
        return None
    proxy = _detect_proxy()
    key = (round(float(timeout), 1), proxy)
    cached = getattr(_TLS_LOCAL, "primp_clients", None)
    if cached is None:
        cached = {}
        _TLS_LOCAL.primp_clients = cached
    cli = cached.get(key)
    if cli is not None:
        return cli
    # Keep at most 2 client configs per worker thread to bound RSS strictly
    if len(cached) >= 2:
        cached.clear()
    try:
        cli = _primp.Client(
            proxy=proxy,
            timeout=timeout,
            impersonate="chrome",
            impersonate_os="windows",
        )
    except Exception:
        cli = _primp.Client(proxy=proxy, timeout=timeout, impersonate="chrome")
    cached[key] = cli
    return cli


def _clean_search_url(raw_url: str) -> str:
    u = str(raw_url or "").strip()
    if not u:
        return ""
    if "/RU=" in u:
        m = re.search(r"/RU=([^/]+)/(?:RK=|RS=|R|$)", u)
        if m:
            u = unquote(m.group(1))
    if not u.startswith(("http://", "https://")):
        return ""
    low = u.lower()
    if (
        "bing.com/aclick" in low
        or "duckduckgo.com/y.js" in low
        or "google.com/aclk" in low
    ):
        return ""
    try:
        p = urlparse(u)
        host = (p.hostname or "").lower()
        if not host or any(bad in host for bad in _AD_OR_BAD_HOSTS):
            return ""
        if p.query:
            kept = [
                (k, v)
                for k, v in parse_qsl(p.query, keep_blank_values=True)
                if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_QUERY_KEYS
            ]
            new_q = urlencode(kept, doseq=True)
            if new_q != p.query:
                u = urlunparse((p.scheme, p.netloc, p.path, p.params, new_q, ""))
    except Exception:
        return ""
    return u


def _url_dedup_key(url: str) -> str:
    try:
        p = urlparse(url)
        host = (p.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        path = (p.path or "").rstrip("/")
        return f"{host}{path}?{p.query}" if p.query else f"{host}{path}"
    except Exception:
        return url.lower().rstrip("/")


def _health_can_run(provider: str, now: float, force: bool = False) -> bool:
    with _HEALTH_LOCK:
        st = _PROVIDER_HEALTH.get(provider)
        if not st:
            return True
        if force:
            return True
        if now < st.get("cooldown_until", 0.0):
            return False
        if st.get("probing"):
            return False
        if st.get("cooldown_until", 0.0) > 0.0:
            st["probing"] = True
        return True


def _health_status_tag(provider: str, now: float) -> str:
    with _HEALTH_LOCK:
        st = _PROVIDER_HEALTH.get(provider)
        if not st:
            return "ok"
        rem = st.get("cooldown_until", 0.0) - now
        if rem > 0:
            return f"cooldown({int(rem)}s:{st.get('last_reason', 'err')})"
        return st.get("last_reason") or "ok"


def _health_record_ok(provider: str, elapsed_ms: float) -> None:
    with _HEALTH_LOCK:
        st = _PROVIDER_HEALTH.setdefault(
            provider, {"fail_streak": 0, "empty_streak": 0, "cooldown_until": 0.0, "ema_ms": 1500.0}
        )
        st["fail_streak"] = 0
        st["empty_streak"] = 0
        st["cooldown_until"] = 0.0
        st["probing"] = False
        st["last_reason"] = "ok"
        st["ema_ms"] = 0.7 * float(st.get("ema_ms", 1500.0)) + 0.3 * float(elapsed_ms)


def _health_record_fail(provider: str, kind: str, reason: str) -> None:
    now = time.monotonic()
    with _HEALTH_LOCK:
        st = _PROVIDER_HEALTH.setdefault(
            provider, {"fail_streak": 0, "empty_streak": 0, "cooldown_until": 0.0, "ema_ms": 1500.0}
        )
        st["probing"] = False
        st["last_reason"] = reason[:60]
        if kind == "empty":
            st["empty_streak"] = int(st.get("empty_streak", 0)) + 1
            if st["empty_streak"] >= 3:
                st["cooldown_until"] = now + 180.0
            return
        st["fail_streak"] = int(st.get("fail_streak", 0)) + 1
        streak = st["fail_streak"]
        if kind == "captcha":
            if provider == "yandex":
                cd = 600.0 if streak == 1 else 1200.0
            else:
                cd = min(900.0, 120.0 * (2.5 ** (streak - 1)))
            st["cooldown_until"] = now + cd
        elif kind == "timeout":
            if streak >= 2:
                st["cooldown_until"] = now + min(240.0, 90.0 * (streak - 1))
        else:
            if streak >= 2:
                st["cooldown_until"] = now + 60.0


def _cache_get(key: tuple[Any, ...]) -> dict[str, Any] | None:
    now = time.monotonic()
    with _CACHE_LOCK:
        item = _SEARCH_CACHE.get(key)
        if not item:
            return None
        ts, payload = item
        if now - ts > _SEARCH_CACHE_TTL_S:
            _SEARCH_CACHE.pop(key, None)
            return None
        _SEARCH_CACHE.move_to_end(key)
        return payload


def _cache_put(key: tuple[Any, ...], payload: dict[str, Any]) -> None:
    now = time.monotonic()
    with _CACHE_LOCK:
        _SEARCH_CACHE[key] = (now, payload)
        _SEARCH_CACHE.move_to_end(key)
        while len(_SEARCH_CACHE) > _SEARCH_CACHE_MAX:
            _SEARCH_CACHE.popitem(last=False)


def _search_yahoo_direct(
    query: str, max_results: int, timelimit: str | None, timeout: float = _SEARCH_ENGINE_TIMEOUT_S
) -> tuple[list[dict[str, Any]], str | None, str]:
    """Direct Yahoo Search via persistent Chrome/Windows TLS (fast, clean direct URLs)."""
    cli = _get_primp_client(timeout=timeout)
    if cli is None:
        return [], "primp_missing", "error"
    params: dict[str, str] = {"p": query}
    if timelimit in ("d", "w", "m", "y"):
        params["btf"] = timelimit
    has_cyr = bool(re.search(r"[А-Яа-яЁё]", query))
    hdrs = {
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7" if has_cyr else "en-US,en;q=0.9,ru;q=0.5"
    }
    try:
        r = cli.get("https://search.yahoo.com/search", params=params, headers=hdrs)
    except Exception as exc:
        msg = str(exc)
        is_to = "timed out" in msg.lower() or "timeout" in type(exc).__name__.lower()
        return [], ("timeout" if is_to else msg[:90]), ("timeout" if is_to else "error")

    status = getattr(r, "status_code", 0)
    final_url = str(getattr(r, "url", "") or "").lower()
    if status in (403, 429, 503) or "consent.yahoo" in final_url or "guce.yahoo" in final_url:
        return [], f"http_{status}_blocked", "captcha"
    if status != 200:
        return [], f"http_{status}", "error"

    soup = BeautifulSoup(r.text, "lxml")
    out: list[dict[str, Any]] = []
    seen_local: set[str] = set()
    for blk in soup.select("div.algo, div.dd.algo, div.relsrch"):
        a = blk.select_one("h3 a[href], div.compTitle a[href], a[href]")
        if not a:
            continue
        href = _clean_search_url(str(a.get("href") or ""))
        if not href:
            continue
        dk = _url_dedup_key(href)
        if dk in seen_local:
            continue
        seen_local.add(dk)
        h3 = blk.select_one("h3")
        if h3:
            # Strip Yahoo's muted domain/breadcrumb label if nested inside h3
            title = h3.get_text(" ", strip=True)
        else:
            title = a.get_text(" ", strip=True)
        body_el = blk.select_one("div.compText, p")
        body = body_el.get_text(" ", strip=True) if body_el else ""
        if title:
            out.append({"title": title, "href": href, "body": body})
        if len(out) >= max_results + 2:
            break

    if not out:
        txt_low = (r.text or "")[:4000].lower()
        if "captcha" in txt_low or "unusual traffic" in txt_low:
            return [], "captcha", "captcha"
        return [], "empty", "empty"
    return out, None, "ok"


def _search_yandex_direct(
    query: str, max_results: int, timeout: float = _SEARCH_ENGINE_TIMEOUT_S
) -> tuple[list[dict[str, Any]], str | None, str]:
    """Direct Yandex HTML co-racer (instant on RU networks; auto-cools down for 10m on SmartCaptcha)."""
    cli = _get_primp_client(timeout=timeout)
    if cli is None:
        return [], "primp_missing", "error"
    try:
        r = cli.get(
            "https://yandex.ru/search/",
            params={"text": query},
            headers={"Accept-Language": "ru-RU,ru;q=0.9,en;q=0.6"},
        )
    except Exception as exc:
        msg = str(exc)
        is_to = "timed out" in msg.lower() or "timeout" in type(exc).__name__.lower()
        return [], ("timeout" if is_to else msg[:90]), ("timeout" if is_to else "error")

    status = getattr(r, "status_code", 0)
    final_url = str(getattr(r, "url", "") or "").lower()
    if status in (403, 429) or "showcaptcha" in final_url:
        return [], "smartcaptcha", "captcha"
    if status != 200:
        return [], f"http_{status}", "error"

    soup = BeautifulSoup(r.text, "lxml")
    out: list[dict[str, Any]] = []
    seen_local: set[str] = set()
    for li in soup.select("li.serp-item"):
        a = li.select_one("a.OrganicTitle-Link[href], h2 a[href]")
        if not a:
            continue
        href = _clean_search_url(str(a.get("href") or ""))
        if not href or "yandex." in (urlparse(href).hostname or "").lower():
            continue
        dk = _url_dedup_key(href)
        if dk in seen_local:
            continue
        seen_local.add(dk)
        title = a.get_text(" ", strip=True)
        body_el = li.select_one("div.OrganicTextContentSpan, span.OrganicTextContentSpan, div.TextContainer")
        body = body_el.get_text(" ", strip=True) if body_el else ""
        if title:
            out.append({"title": title, "href": href, "body": body})
        if len(out) >= max_results + 2:
            break

    if not out:
        head = (r.text or "")[:6000].lower()
        if "smartcaptcha" in head or "showcaptcha" in head or "вы не робот" in head:
            return [], "smartcaptcha", "captcha"
        return [], "empty", "empty"
    return out, None, "ok"


def _search_ddgs_single(
    backend: str, query: str, max_results: int, timelimit: str | None, timeout: float = _SEARCH_ENGINE_TIMEOUT_S
) -> tuple[list[dict[str, Any]], str | None, str]:
    """Run a single REAL ddgs text engine (never 'auto', never disabled names)."""
    try:
        kwargs: dict[str, Any] = {"max_results": max_results + 2, "backend": backend}
        if timelimit in ("d", "w", "m", "y"):
            kwargs["timelimit"] = timelimit
        rows = DDGS(timeout=max(3, int(timeout))).text(query, **kwargs) or []
    except Exception as exc:
        msg = str(exc)
        low = msg.lower()
        if "timed out" in low or "timeout" in type(exc).__name__.lower():
            return [], "timeout", "timeout"
        if any(k in low for k in ("429", "403", "202", "ratelimit", "captcha", "blocked")):
            return [], msg[:80], "captcha"
        if "no results" in low:
            return [], "empty", "empty"
        return [], msg[:80], "error"

    out: list[dict[str, Any]] = []
    seen_local: set[str] = set()
    raw_count = len(rows)
    for r in rows:
        href = _clean_search_url(str(r.get("href") or r.get("url") or ""))
        if not href:
            continue
        dk = _url_dedup_key(href)
        if dk in seen_local:
            continue
        seen_local.add(dk)
        out.append({
            "title": str(r.get("title") or "(no title)").strip(),
            "href": href,
            "body": str(r.get("body") or r.get("snippet") or "").strip(),
        })
        if len(out) >= max_results + 2:
            break

    if not out:
        # e.g. Brave returned only relative /go/v1/... redirects -> cool it down
        if raw_count > 0:
            return [], "invalid_relative_urls", "captcha"
        return [], "empty", "empty"
    return out, None, "ok"


def _wiki_search_fallback(query: str, max_results: int = 5, timeout: float = 4.5) -> list[dict[str, Any]]:
    has_cyr = bool(re.search(r"[А-Яа-яЁё]", query))
    langs = ("ru", "en") if has_cyr else ("en",)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    hdrs = {"User-Agent": "PolyStudio/1.0 (local-research-client)"}
    for lang in langs:
        if len(out) >= max_results:
            break
        try:
            r = requests.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": query,
                    "srlimit": max_results,
                    "format": "json",
                },
                headers=hdrs,
                timeout=timeout,
            )
            if r.status_code != 200:
                continue
            for item in (r.json().get("query", {}).get("search") or []):
                title = str(item.get("title") or "").strip()
                if not title:
                    continue
                href = f"https://{lang}.wikipedia.org/wiki/{title.replace(' ', '_')}"
                if href in seen:
                    continue
                seen.add(href)
                snip = re.sub(r"<[^>]+>", "", str(item.get("snippet") or "")).strip()
                out.append({"title": f"{title} - Wikipedia ({lang})", "href": href, "body": snip})
                if len(out) >= max_results:
                    break
        except Exception:
            continue
    return out


def _looks_technical_query(query: str) -> bool:
    if re.search(r"[a-z][A-Z]|[A-Z]{2,}[a-z]|_|::|->|\.(py|js|ts|cpp|hpp|rs|cs|ps1|json|dll)\b", query):
        return True
    low = query.lower()
    tech_hints = (
        "api", "sdk", "iid", "guid", "win32", "error", "exception", "traceback",
        "python", "powershell", "cuda", "cmake", "git", "http", "sql", "regex",
        "linux", "windows", "docker", "async", "struct", "interface", "compiler",
    )
    return any(tok in low for tok in tech_hints)


def _stackexchange_fallback(query: str, max_results: int = 5, timeout: float = 4.5) -> list[dict[str, Any]]:
    """Captcha-free official StackExchange API fallback for programming/API queries."""
    def _fetch(q_str: str, t_lim: float) -> list[dict[str, Any]]:
        r = requests.get(
            "https://api.stackexchange.com/2.3/search/advanced",
            params={
                "q": q_str,
                "site": "stackoverflow",
                "pagesize": min(max_results, 6),
                "sort": "relevance",
            },
            headers={"User-Agent": "PolyStudio/1.0 (local-research-client)"},
            timeout=t_lim,
        )
        if r.status_code != 200:
            return []
        return r.json().get("items") or []

    try:
        t0 = time.monotonic()
        items = _fetch(query, min(timeout, 2.2))
        words = [w for w in re.findall(r"[A-Za-z0-9_.:-]+", query) if len(w) >= 2]
        if not items and words:
            # Prioritize CamelCase / uppercase symbols / longest identifiers (SO search uses strict AND)
            ranked = sorted(
                dict.fromkeys(words),
                key=lambda w: (
                    bool(re.search(r"[a-z][A-Z]|[A-Z]{2,}|_", w)),
                    len(w),
                ),
                reverse=True,
            )
            for k in (2, 1):
                if len(ranked) >= k:
                    cand_q = " ".join(ranked[:k])
                    if cand_q.lower() == query.lower():
                        continue
                    rem = timeout - (time.monotonic() - t0)
                    if rem < 1.0:
                        break
                    items = _fetch(cand_q, min(rem, 2.0))
                    if items:
                        break
        out: list[dict[str, Any]] = []
        for item in items:
            link = str(item.get("link") or "").strip()
            title = str(item.get("title") or "").strip()
            if not link or not title:
                continue
            tags = ", ".join(item.get("tags") or [])
            score = item.get("score", 0)
            ans = item.get("answer_count", 0)
            body = f"Stack Overflow (score: {score}, answers: {ans}" + (f", tags: {tags})" if tags else ")")
            out.append({"title": title, "href": link, "body": body})
            if len(out) >= max_results:
                break
        return out
    except Exception:
        return []


def _relax_query(query: str) -> str:
    unquoted = re.sub(r'[«»"\']+', " ", query)
    unquoted = re.sub(r"\s+", " ", unquoted).strip()
    if unquoted and unquoted != query:
        return unquoted
    words = unquoted.split()
    if len(words) > 6:
        return " ".join(words[:5])
    return unquoted


def _do_web_search(args: dict[str, Any]) -> dict[str, Any]:
    if str(args.get("topic") or "web").strip().lower() == "news":
        return _do_web_news(args)
    query = str(args.get("query") or "").strip()
    if not query:
        return _text_result("Error: query must not be empty.", is_error=True)
    max_results = _clamp_int(args.get("max_results"), 1, 10, 6)
    timelimit = args.get("timelimit")
    if timelimit not in ("d", "w", "m", "y"):
        timelimit = None

    cache_key = ("web", re.sub(r"\s+", " ", query.lower()), timelimit, max_results)
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    t_start = time.monotonic()
    global_deadline = t_start + _SEARCH_GLOBAL_BUDGET_S
    pool = _get_shared_pool()

    seen_keys: set[str] = set()
    collected: list[dict[str, Any]] = []
    diag: list[str] = []

    def _merge(rows: list[dict[str, Any]]) -> int:
        added = 0
        for r in rows:
            href = _clean_search_url(str(r.get("href") or r.get("url") or ""))
            if not href:
                continue
            dk = _url_dedup_key(href)
            if dk in seen_keys:
                continue
            seen_keys.add(dk)
            collected.append({
                "title": str(r.get("title") or "(no title)").strip(),
                "href": href,
                "body": re.sub(r"\s+", " ", str(r.get("body") or r.get("snippet") or "")).strip(),
            })
            added += 1
            if len(collected) >= max_results:
                break
        return added

    def _run_provider(name: str, fn: Any) -> tuple[str, list[dict[str, Any]], str | None, str, float]:
        t0 = time.monotonic()
        try:
            rows, err, kind = fn()
        except Exception as exc:
            rows, err, kind = [], str(exc)[:80], "error"
        ms = (time.monotonic() - t0) * 1000.0
        if rows:
            _health_record_ok(name, ms)
        else:
            _health_record_fail(name, kind, err or kind)
        return name, rows, err, kind, ms

    # --- Wave 1: Parallel non-blocking race across active real providers ---
    now = time.monotonic()
    wave1_tasks: list[tuple[str, Any]] = []
    if _health_can_run("yahoo", now):
        wave1_tasks.append(("yahoo", lambda: _search_yahoo_direct(query, max_results, timelimit, _SEARCH_ENGINE_TIMEOUT_S)))
    if not timelimit and _health_can_run("yandex", now):
        wave1_tasks.append(("yandex", lambda: _search_yandex_direct(query, max_results, _SEARCH_ENGINE_TIMEOUT_S)))
    if _health_can_run("duckduckgo", now):
        wave1_tasks.append(("duckduckgo", lambda: _search_ddgs_single("duckduckgo", query, max_results, timelimit, _SEARCH_ENGINE_TIMEOUT_S)))
    if _health_can_run("brave", now):
        wave1_tasks.append(("brave", lambda: _search_ddgs_single("brave", query, max_results, timelimit, _SEARCH_ENGINE_TIMEOUT_S)))
    if not wave1_tasks:
        # Never return without trying at least primary Yahoo even if everything cooled down
        wave1_tasks.append(("yahoo", lambda: _search_yahoo_direct(query, max_results, timelimit, _SEARCH_ENGINE_TIMEOUT_S)))

    pending: dict[concurrent.futures.Future[Any], str] = {
        pool.submit(_run_provider, pname, pfn): pname for pname, pfn in wave1_tasks
    }
    wave1_deadline = min(global_deadline, time.monotonic() + _SEARCH_WAVE1_BUDGET_S)
    got_any = False

    while pending:
        rem = wave1_deadline - time.monotonic()
        if rem <= 0:
            for pname in pending.values():
                diag.append(f"{pname}=timeout")
            break
        done, _ = concurrent.futures.wait(
            pending.keys(), timeout=rem, return_when=concurrent.futures.FIRST_COMPLETED
        )
        if not done:
            for pname in pending.values():
                diag.append(f"{pname}=timeout")
            break
        for fut in done:
            pname = pending.pop(fut)
            try:
                _, rows, err, kind, _ = fut.result()
            except Exception as exc:
                rows, err, kind = [], str(exc)[:60], "error"
            if rows:
                _merge(rows)
                if not got_any and collected:
                    got_any = True
                    # Early exit if we already have plenty of clean results; otherwise short 1.2s grace top-up
                    if len(collected) >= min(max_results, 4):
                        pending.clear()
                        break
                    wave1_deadline = min(wave1_deadline, time.monotonic() + _SEARCH_GRACE_WINDOW_S)
                elif len(collected) >= max_results:
                    pending.clear()
                    break
            else:
                diag.append(f"{pname}={err or kind}")

    # --- Wave 2: Smart relaxed retry + captcha-free JSON APIs (ONLY if Wave 1 returned 0) ---
    if not collected:
        rem_budget = global_deadline - time.monotonic()
        if rem_budget > 1.0:
            w2_timeout = min(4.5, max(2.0, rem_budget - 0.3))
            relaxed = _relax_query(query)
            w2_pending: dict[concurrent.futures.Future[Any], str] = {}
            if relaxed and relaxed != query:
                w2_pending[pool.submit(_search_yahoo_direct, relaxed, max_results, timelimit, w2_timeout)] = "yahoo_relaxed"
            w2_pending[pool.submit(_wiki_search_fallback, relaxed or query, max_results, w2_timeout)] = "wikipedia"
            if _looks_technical_query(query):
                w2_pending[pool.submit(_stackexchange_fallback, relaxed or query, max_results, w2_timeout)] = "stackoverflow"

            w2_deadline = min(global_deadline, time.monotonic() + w2_timeout + 0.3)
            while w2_pending:
                rem = w2_deadline - time.monotonic()
                if rem <= 0:
                    break
                done, _ = concurrent.futures.wait(
                    w2_pending.keys(), timeout=rem, return_when=concurrent.futures.FIRST_COMPLETED
                )
                if not done:
                    break
                for fut in done:
                    w2_name = w2_pending.pop(fut)
                    try:
                        res = fut.result()
                    except Exception:
                        continue
                    rows = res[0] if (w2_name == "yahoo_relaxed" and isinstance(res, tuple)) else res
                    if rows:
                        _merge(rows)
                        if len(collected) >= min(max_results, 4):
                            w2_pending.clear()
                            break

    if not collected:
        elapsed = time.monotonic() - t_start
        now_end = time.monotonic()
        skipped = [
            f"{p}={_health_status_tag(p, now_end)}"
            for p in ("yahoo", "yandex", "duckduckgo", "brave")
            if not any(d.startswith(f"{p}=") for d in diag)
        ]
        summary = ", ".join((diag + skipped)[:5]) or "empty response"
        return _text_result(
            f"No web results found for {query!r} in {elapsed:.1f}s ({summary}).",
            is_error=True,
        )

    lines = [f"Web search results for: {query}\n"]
    for idx, r in enumerate(collected[:max_results], 1):
        lines.append(f"{idx}. **{r['title']}**\n   URL: {r['href']}\n   {r['body']}")
    payload = _text_result("\n\n".join(lines))
    _cache_put(cache_key, payload)
    return payload


def _encode_image_bytes(
    raw: bytes,
    max_side: int = 1024,
    min_side: int = 80,
    region: tuple[float, float, float, float] | None = None,
    prefer_png: bool = False,
) -> tuple[str, str, str, tuple[int, int]] | None:
    enc = doc_vision.encode_image_bytes(
        raw,
        max_side=max_side,
        min_side=min_side,
        region=region,
        prefer_png=prefer_png,
        jpeg_quality=88,
    )
    if enc is None:
        return None
    out_bytes, mime, out_sz, orig_sz = enc
    if len(out_bytes) > 1_800_000:
        return None
    return base64.b64encode(out_bytes).decode("ascii"), mime, f"{out_sz[0]}x{out_sz[1]}", orig_sz


def _http_get_binary(
    url: str,
    *,
    referer: str = "",
    timeout: float = 10.0,
    max_bytes: int = 15_000_000,
) -> tuple[bytes, str, int]:
    """Fetch binary bytes with smart User-Agent/Referer and automatic primp Chrome TLS fallback on 403/406/429."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    ua = "PolyStudio/1.0 (local-research-client)" if ("wikimedia.org" in host or "wikipedia.org" in host) else UA
    origin_ref = referer or (f"{parsed.scheme}://{parsed.netloc}/" if parsed.netloc else "")
    headers = {
        "User-Agent": ua,
        "Accept": "image/avif,image/webp,image/apng,image/*,application/pdf,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    if origin_ref and "wikimedia.org" not in host:
        headers["Referer"] = origin_ref

    last_exc: Exception | None = None
    status = 0
    try:
        resp = requests.get(url, headers=headers, timeout=timeout, stream=True, allow_redirects=True)
        status = resp.status_code
        if status == 200:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            raw = bytearray()
            for chunk in resp.iter_content(chunk_size=32768):
                raw.extend(chunk)
                if len(raw) > max_bytes:
                    resp.close()
                    raise ValueError(f"Resource exceeds {max_bytes // (1024 * 1024)} MB limit.")
            resp.close()
            return bytes(raw), ctype, 200
        resp.close()
    except ValueError:
        raise
    except Exception as exc:
        last_exc = exc

    # Fallback: Chrome TLS impersonation via primp when site blocks standard requests (403/406/429 or TLS fingerprint)
    if _primp is not None and status in (0, 403, 406, 429):
        try:
            client = _primp.Client(impersonate="random", timeout=timeout)
            pr = client.get(url, headers={"Accept": headers["Accept"], **({"Referer": origin_ref} if origin_ref else {})})
            if pr.status_code == 200:
                content = bytes(pr.content)
                if len(content) > max_bytes:
                    raise ValueError(f"Resource exceeds {max_bytes // (1024 * 1024)} MB limit.")
                ctype = str((pr.headers or {}).get("content-type") or "").lower()
                return content, ctype, 200
            status = pr.status_code
        except ValueError:
            raise
        except Exception as exc:
            last_exc = exc

    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"HTTP {status}")


def _search_images_bing_direct(query: str, limit: int = 20, timeout: float = 7.0) -> list[dict[str, Any]]:
    """Fast (~0.7s) direct Bing Images async HTML search with primp fallback."""
    url = "https://www.bing.com/images/async"
    params = {"q": query, "first": 1, "count": max(15, limit), "adlt": "moderate"}
    html_txt = ""
    try:
        r = requests.get(
            url,
            params=params,
            headers={"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7"},
            timeout=timeout,
        )
        if r.status_code == 200:
            html_txt = r.text
    except Exception:
        pass
    if not html_txt and _primp is not None:
        try:
            r = _primp.Client(impersonate="random", timeout=timeout).get(f"{url}?{urlencode(params)}")
            if r.status_code == 200:
                html_txt = r.text
        except Exception:
            pass
    if not html_txt:
        return []
    out: list[dict[str, Any]] = []
    for raw_m in re.findall(r'm="(\{[^"]*?murl[^"]*?\})"', html_txt):
        try:
            j = json.loads(_html_mod.unescape(raw_m))
        except Exception:
            continue
        murl = str(j.get("murl") or "").strip()
        turl = str(j.get("turl") or "").strip()
        if not murl and not turl:
            continue
        out.append({
            "title": str(j.get("t") or j.get("desc") or "").strip(),
            "image": murl or turl,
            "thumbnail": turl or murl,
            "url": str(j.get("purl") or "").strip(),
        })
        if len(out) >= limit:
            break
    return out


def _search_images_wikimedia_commons(query: str, limit: int = 8, timeout: float = 6.0) -> list[dict[str, Any]]:
    """Captcha-free Wikimedia Commons fallback (auto-renders SVG diagrams to 1024px PNG via iiurlwidth)."""
    try:
        r = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrnamespace": 6,
                "gsrsearch": query,
                "gsrlimit": limit,
                "prop": "imageinfo",
                "iiprop": "url|size|mime",
                "iiurlwidth": 1024,
                "format": "json",
            },
            headers={"User-Agent": "PolyStudio/1.0 (local-research-client)"},
            timeout=timeout,
        )
        if r.status_code != 200:
            return []
        pages = (r.json().get("query") or {}).get("pages") or {}
        out: list[dict[str, Any]] = []
        for p in pages.values():
            ii = (p.get("imageinfo") or [{}])[0]
            mime = str(ii.get("mime") or "").lower()
            if not mime.startswith("image/"):
                continue
            img_url = str(ii.get("thumburl") or ii.get("url") or "").strip()
            if not img_url:
                continue
            title = str(p.get("title") or "").replace("File:", "").strip()
            out.append({
                "title": title,
                "image": img_url,
                "thumbnail": img_url,
                "url": str(ii.get("descriptionurl") or img_url),
            })
        return out
    except Exception:
        return []


def _download_and_encode_image(item: dict[str, Any], max_side: int = 1024) -> tuple[str, str, dict[str, Any]] | None:
    """Download an image (prefer full URL, fallback to thumbnail), resize to <=max_side."""
    urls = []
    for key in ("image", "thumbnail"):
        u = str(item.get(key) or "").strip()
        if u.startswith(("http://", "https://")) and u not in urls:
            urls.append(u)

    ref_url = str(item.get("url") or "").strip()
    for u in urls:
        try:
            raw, ctype, _ = _http_get_binary(u, referer=ref_url, timeout=7.0, max_bytes=10_000_000)
            if "svg" in ctype or "html" in ctype or "text/" in ctype:
                continue
            if len(raw) < 1024:
                continue
            enc = _encode_image_bytes(raw, max_side=max_side, min_side=80)
            if enc is None:
                continue
            b64, mime, size_str, orig_sz = enc
            meta = {
                "title": str(item.get("title") or "").strip()[:140],
                "source": str(item.get("url") or item.get("source") or "").strip(),
                "image_url": u,
                "size": size_str,
                "orig_size": f"{orig_sz[0]}x{orig_sz[1]}",
            }
            return b64, mime, meta
        except Exception:
            continue
    return None


def _do_web_image_search(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return _text_result("Error: query must not be empty.", is_error=True)
    count = _clamp_int(args.get("count"), 1, 4, 3)

    candidates: list[dict[str, Any]] = []
    err_msg = ""

    # 1. Fast direct Bing Images async (~0.7s, works reliably with Russian & English queries)
    candidates = _search_images_bing_direct(query, limit=max(16, count * 5), timeout=7.0)

    # 2. Fallback to DDGS backends if direct Bing yielded too few
    if len(candidates) < count:
        for backend in ("bing", "duckduckgo"):
            try:
                d = DDGS(timeout=8)
                rows = d.images(query, max_results=max(12, count * 4), backend=backend) or []
                if rows:
                    candidates.extend(rows)
                    if len(candidates) >= count * 2:
                        break
            except Exception as exc:
                err_msg = str(exc)

    # 3. Captcha-free Wikimedia Commons fallback for diagrams/photos/technical references
    if len(candidates) < count:
        commons_rows = _search_images_wikimedia_commons(query, limit=max(6, count * 2), timeout=6.0)
        if commons_rows:
            candidates.extend(commons_rows)

    if not candidates:
        return _text_result(f"No reference images found for {query!r}. ({err_msg})", is_error=True)

    diverse: list[dict[str, Any]] = []
    seen_sources: set[str] = set()
    seen_imgs: set[str] = set()
    for item in candidates:
        src = str(item.get("url") or "").strip()
        img = str(item.get("image") or item.get("thumbnail") or "").strip()
        if img and img in seen_imgs:
            continue
        if src and src in seen_sources:
            continue
        if img:
            seen_imgs.add(img)
        if src:
            seen_sources.add(src)
        diverse.append(item)
    if len(diverse) < count:
        diverse = candidates

    fetched: list[tuple[str, str, dict[str, Any]]] = []
    pool = _get_shared_pool()
    img_pending = {pool.submit(_download_and_encode_image, item, 1024) for item in diverse[:12]}
    img_deadline = time.monotonic() + 14.0
    while img_pending and len(fetched) < count:
        rem = img_deadline - time.monotonic()
        if rem <= 0:
            break
        done, img_pending = concurrent.futures.wait(
            img_pending, timeout=rem, return_when=concurrent.futures.FIRST_COMPLETED
        )
        if not done:
            break
        for fut in done:
            try:
                res = fut.result()
            except Exception:
                res = None
            if res is not None:
                fetched.append(res)
                if len(fetched) >= count:
                    break

    if not fetched:
        fallback_lines = [f"Image search found URLs for {query!r}, but image downloads were blocked:"]
        for i, item in enumerate(candidates[:count], 1):
            fallback_lines.append(f"{i}. {item.get('title', '')} — {item.get('image') or item.get('url')}")
        return _text_result("\n".join(fallback_lines), is_error=True)

    chat_dir_raw = str(args.get("_chat_dir") or "").strip()
    save_dir = (Path(chat_dir_raw) / "uploads") if chat_dir_raw else REFS_DIR
    try:
        save_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        save_dir = REFS_DIR
        save_dir.mkdir(parents=True, exist_ok=True)

    desc_lines = [f"Found and attached {len(fetched)} reference image(s) for: {query}"]
    content: list[dict[str, Any]] = []
    for idx, (b64, mime, meta) in enumerate(fetched, 1):
        img_bytes = base64.b64decode(b64)
        h = hashlib.sha256(img_bytes).hexdigest()[:10]
        ext = ".png" if mime == "image/png" else ".jpg"
        local_ref = save_dir / f"web_ref_{h}{ext}"
        try:
            if not local_ref.exists():
                local_ref.write_bytes(img_bytes)
        except OSError:
            pass
        desc_lines.append(
            f"{idx}. {meta['title'] or 'Reference image'} ({meta['size']}) — saved on disk: {local_ref} — source: {meta['source'] or meta['image_url']}"
        )
        content.append({"type": "image", "mimeType": mime, "data": b64})
    content.insert(0, {"type": "text", "text": "\n".join(desc_lines)})
    return {"content": content}


def _extract_images_from_html(html: str, base_url: str, limit: int = 8) -> list[str]:
    """Extract significant content image URLs (og:image, figure/article/main <img>) for web_view_image."""
    soup = BeautifulSoup(html, "lxml")
    found: list[str] = []
    seen: set[str] = set()
    skip_pat = re.compile(
        r"(?:sprite|icon|logo|favicon|avatar|emoji|badge|pixel|spacer|1x1|blank\.gif|tracking|analytics|adservice)",
        re.I,
    )

    def _add(raw_u: str, alt: str = "") -> None:
        if len(found) >= limit:
            return
        u = (raw_u or "").strip()
        if not u or u.startswith(("data:", "javascript:", "blob:")):
            return
        full = urljoin(base_url, u)
        if not full.startswith(("http://", "https://")) or full in seen:
            return
        low_path = urlparse(full).path.lower()
        if low_path.endswith((".svg", ".ico")) or skip_pat.search(full):
            return
        seen.add(full)
        lbl = re.sub(r"\s+", " ", (alt or "").strip())[:90]
        found.append(f"- {lbl + ': ' if lbl else ''}{full}")

    # 1. OpenGraph / Twitter hero image
    for prop in ("og:image", "twitter:image"):
        m = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        if m and m.get("content"):
            _add(str(m["content"]), "Hero image")

    # 2. Content images from main/article/body
    root = soup.find("main") or soup.find("article") or soup.body or soup
    for img in root.find_all("img"):
        # Skip tiny icons declared via width/height attributes
        try:
            w_attr = int(re.sub(r"\D", "", str(img.get("width") or "")) or 0)
            h_attr = int(re.sub(r"\D", "", str(img.get("height") or "")) or 0)
            if (0 < w_attr < 80) or (0 < h_attr < 80):
                continue
        except ValueError:
            pass
        # Prefer largest candidate in srcset if present, else data-src / src
        cand_url = ""
        srcset = str(img.get("srcset") or img.get("data-srcset") or "").strip()
        if srcset:
            parts = [p.strip().split()[0] for p in srcset.split(",") if p.strip()]
            if parts:
                cand_url = parts[-1]
        if not cand_url:
            for attr in ("data-original", "data-src", "data-lazy-src", "src"):
                v = str(img.get(attr) or "").strip()
                if v and not v.startswith("data:"):
                    cand_url = v
                    break
        if cand_url:
            alt = str(img.get("alt") or img.get("title") or "").strip()
            _add(cand_url, alt)
        if len(found) >= limit:
            break
    return found


def _extract_images_from_markdown(text: str, base_url: str, limit: int = 8) -> list[str]:
    """Extract ![alt](url) image URLs from markdown returned by ddgs.extract / r.jina.ai."""
    found: list[str] = []
    seen: set[str] = set()
    for alt, raw_u in re.findall(r"!\[([^\]]*)\]\(([^)\s]+)", text or ""):
        full = urljoin(base_url, raw_u.strip())
        if not full.startswith(("http://", "https://")) or full in seen:
            continue
        low_path = urlparse(full).path.lower()
        if low_path.endswith((".svg", ".ico")):
            continue
        seen.add(full)
        lbl = re.sub(r"\s+", " ", alt.strip())[:90]
        found.append(f"- {lbl + ': ' if lbl else ''}{full}")
        if len(found) >= limit:
            break
    return found


def _extract_links_from_html(html: str, base_url: str, limit: int = 35) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    file_exts = (
        ".stl", ".3mf", ".obj", ".glb", ".gltf", ".fbx", ".blend", ".step", ".stp",
        ".zip", ".tar.gz", ".7z", ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".hdr", ".exr", ".py", ".json",
    )
    priority: list[str] = []
    regular: list[str] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, str(a["href"]).strip())
        if not href.startswith(("http://", "https://")) or href in seen:
            continue
        seen.add(href)
        label = re.sub(r"\s+", " ", a.get_text(" ", strip=True))[:80]
        entry = f"- [{label or 'link'}]({href})"
        low = href.lower().split("?", 1)[0]
        if any(low.endswith(ext) for ext in file_exts) or "/download" in low or "/releases" in low:
            priority.append(entry)
        else:
            regular.append(entry)
    return (priority + regular)[:limit]


def _html_to_clean_text(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "aside", "iframe", "form", "button"]):
        tag.decompose()
    root = soup.find("main") or soup.find("article") or soup.body or soup
    chunks: list[str] = []
    if title:
        chunks.append(f"# {title}\n")
    for el in root.find_all(["h1", "h2", "h3", "h4", "p", "li", "pre", "blockquote", "tr"]):
        if el.name == "p" and el.find_parent(["li", "blockquote", "pre"]):
            continue
        if el.name == "pre":
            code = el.get_text("\n", strip=False).strip("\n")
            if code:
                chunks.append(f"```\n{code}\n```")
            continue
        txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
        if not txt or len(txt) < 2:
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            lvl = int(el.name[1])
            chunks.append(f"\n{'#' * lvl} {txt}")
        elif el.name == "li":
            chunks.append(f"- {txt}")
        elif el.name == "blockquote":
            chunks.append(f"> {txt}")
        else:
            chunks.append(txt)
    out = "\n".join(chunks)
    if len(out.strip()) < 200:
        out = re.sub(r"\n{3,}", "\n\n", root.get_text("\n", strip=True))
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def _fetch_wikipedia_api(url: str) -> tuple[str, list[str]]:
    """Fast, clean, 403-proof MediaWiki API extractor for *.wikipedia.org/wiki/<Title>."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    m = re.match(r"^([a-z]{2,3}(?:-[a-z]+)?)\.wikipedia\.org$", host)
    if not m or not parsed.path.startswith("/wiki/"):
        return "", []
    lang = m.group(1)
    title = unquote(parsed.path[len("/wiki/"):]).split("#", 1)[0].strip()
    if not title or ":" in title.split("/", 1)[0]:
        return "", []
    try:
        r = requests.get(
            f"https://{lang}.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "prop": "extracts|pageimages",
                "explaintext": 1,
                "pithumbsize": 1024,
                "redirects": 1,
                "titles": title,
                "format": "json",
            },
            headers={"User-Agent": "PolyStudio/1.0 (local-research-client)"},
            timeout=10,
        )
        if r.status_code != 200:
            return "", []
        pages = r.json().get("query", {}).get("pages", {})
        for pid, p in pages.items():
            if str(pid) == "-1":
                continue
            extract = str(p.get("extract") or "").strip()
            ptitle = str(p.get("title") or title).strip()
            thumb = (p.get("thumbnail") or {}).get("source") or ""
            imgs = [f"- {ptitle}: {thumb}"] if thumb else []
            if extract:
                return f"# {ptitle}\n\n{extract}", imgs
    except Exception:
        return "", []
    return "", []


def _fetch_online_pdf_for_vision(url: str, args: dict[str, Any], max_chars: int = 10000) -> dict[str, Any]:
    """Download an online PDF, save into chat uploads/refs, extract text+metadata, and render pages 1-3 to Vision."""
    raw, ctype, _ = _http_get_binary(url, timeout=20.0, max_bytes=25_000_000)
    if not raw.startswith(b"%PDF") and "pdf" not in ctype:
        return _text_result(f"URL did not return a PDF document (Content-Type: {ctype or 'unknown'}).", is_error=True)
    chat_dir_raw = str(args.get("_chat_dir") or "").strip()
    save_dir = (Path(chat_dir_raw) / "uploads") if chat_dir_raw else REFS_DIR
    try:
        save_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        save_dir = REFS_DIR
        save_dir.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256(raw).hexdigest()[:10]
    stem = _safe_filename(Path(urlparse(url).path).stem or "online_doc")
    local_pdf = save_dir / f"{stem}_{h}.pdf"
    if not local_pdf.exists():
        local_pdf.write_bytes(raw)

    info = doc_vision.extract_pdf_text_and_meta(local_pdf, max_chars=max_chars)
    total_pages = int(info["pages"] or 0)
    region = doc_vision.parse_region(args.get("region"))
    n_render = 1 if region is not None else min(max(1, total_pages), 3)
    total_r, rendered = doc_vision.render_pdf_pages(
        local_pdf,
        list(range(1, n_render + 1)),
        max_side=1024,
        region=region,
        prefer_png=True,
        max_pages=3,
    )
    if total_r > 0 and total_pages <= 0:
        total_pages = total_r

    hdr_lines = [f"Online PDF: {url} ({total_pages} page(s), {len(raw) / 1024:.1f} KB) — saved on disk: {local_pdf}"]
    if info["meta_line"]:
        hdr_lines.append(info["meta_line"])
    if rendered:
        labels = ", ".join(f"Page {r['page']}/{total_pages} ({r['size'][0]}x{r['size'][1]})" for r in rendered)
        hdr_lines.append(f"Attached Vision render(s): {labels}")
        hdr_lines.append(
            f"Call read_file(path=\"{local_pdf}\", page=N, region=[x1,y1,x2,y2]) for more pages or high-DPI zoom."
        )
    if info["garbled"]:
        hdr_lines.append(f"[WARNING: PDF text layer is unreliable ({info['garbled_reason']}) — trust the rendered page images!]")
    txt = str(info["text"] or "")
    if txt and region is None:
        cap = 1500 if (info["garbled"] and rendered) else max(500, max_chars - 600)
        hdr_lines.append(txt[:cap] + ("\n…[truncated]" if len(txt) > cap else ""))

    content: list[dict[str, Any]] = [{"type": "text", "text": "\n\n".join(hdr_lines)}]
    for r in rendered:
        content.append({
            "type": "image",
            "mimeType": r["mime"],
            "data": base64.b64encode(r["bytes"]).decode("ascii"),
        })
    return {"content": content}


def _do_web_fetch(args: dict[str, Any]) -> dict[str, Any]:
    url = str(args.get("url") or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return _text_result(f"Error: invalid URL {url!r}.", is_error=True)
    max_chars = _clamp_int(args.get("max_chars"), 500, 20000, 10000)
    include_links = bool(args.get("include_links", False))

    # Direct image or PDF URL shortcut -> handle natively in Vision!
    url_ext = Path(parsed.path).suffix.lower()
    if url_ext in doc_vision.RASTER_IMAGE_EXTS:
        return _do_web_view_image({**args, "url": url})
    if url_ext == ".pdf":
        try:
            return _fetch_online_pdf_for_vision(url, args, max_chars=max_chars)
        except Exception as exc:
            return _text_result(f"Failed to fetch PDF {url}: {exc}", is_error=True)

    text = ""
    wiki_imgs: list[str] = []
    raw_html = ""
    last_err = ""
    http_status = 0

    # 0. Dedicated fast & clean extractor for Wikipedia articles (never 403s, zero nav boilerplate, includes hero image)
    if not include_links and "wikipedia.org/wiki/" in url.lower():
        text, wiki_imgs = _fetch_wikipedia_api(url)

    # 1. Try ddgs.extract (primp Chrome TLS impersonation)
    if len(text) < 200 and not include_links:
        try:
            ext = DDGS(timeout=12).extract(url, fmt="text_markdown")
            if isinstance(ext, dict):
                cand = ext.get("content") or ext.get("text") or ""
                if isinstance(cand, bytes):
                    cand = cand.decode("utf-8", "replace")
                text = str(cand).strip()
            elif isinstance(ext, str):
                text = ext.strip()
        except Exception as exc:
            last_err = f"extract: {exc}"

    # 2. Fetch raw HTML via requests if needed (or when include_links is requested)
    if len(text) < 200 or include_links:
        try:
            r = requests.get(
                url,
                headers={
                    "User-Agent": UA,
                    "Accept": "text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.8",
                    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
                },
                timeout=12,
            )
            http_status = r.status_code
            r.raise_for_status()
            ctype = (r.headers.get("Content-Type") or "").lower()
            if ctype.startswith("image/") and "svg" not in ctype:
                return _do_web_view_image({**args, "url": url})
            if "application/pdf" in ctype:
                return _fetch_online_pdf_for_vision(url, args, max_chars=max_chars)
            if "json" in ctype or "text/plain" in ctype or "markdown" in ctype:
                text = r.text.strip()
            else:
                raw_html = r.text
                if len(text) < 200:
                    text = _html_to_clean_text(raw_html)
        except Exception as exc:
            last_err = f"{last_err}; requests: {exc}".strip("; ")

    # 3. Last-resort ddgs.extract if include_links was True and requests got blocked
    if len(text) < 200 and include_links:
        try:
            ext = DDGS(timeout=12).extract(url, fmt="text_markdown")
            if isinstance(ext, dict):
                cand = ext.get("content") or ext.get("text") or ""
                if isinstance(cand, bytes):
                    cand = cand.decode("utf-8", "replace")
                text = str(cand).strip()
        except Exception as exc:
            last_err = f"{last_err}; extract: {exc}".strip("; ")

    # 4. Fallback via r.jina.ai reader for JS-rendered / SPA pages when direct fetch returned empty or 403
    if len(text) < 200:
        try:
            rj = requests.get(
                f"https://r.jina.ai/{url}",
                headers={"Accept": "text/plain", "User-Agent": "PolyStudio/1.0"},
                timeout=12,
            )
            if rj.status_code == 200:
                jtxt = rj.text.strip()
                low_head = jtxt[:500].lower()
                is_jina_stub = (
                    "warning: target url returned error" in low_head
                    or "warning: this page maybe" in low_head
                    or "requiring captcha" in low_head
                )
                if len(jtxt) >= 400 and not is_jina_stub:
                    text = jtxt
        except Exception as exc:
            last_err = f"{last_err}; reader: {exc}".strip("; ")

    if not text:
        if http_status in (401, 403, 429):
            return _text_result(
                f"Blocked by site anti-bot/WAF (HTTP {http_status}) for {url} — try another URL from search results.",
                is_error=True,
            )
        return _text_result(f"Failed to fetch {url}: {last_err or 'empty content'}", is_error=True)

    # Surface notable page images so the model can inspect diagrams/photos with web_view_image(url=...)
    images_block = ""
    page_imgs = list(wiki_imgs)
    if not page_imgs:
        page_imgs = _extract_images_from_html(raw_html, url, limit=8) if raw_html else _extract_images_from_markdown(text, url, limit=8)
    if page_imgs:
        images_block = "\n\n## Page Images (call web_view_image to inspect)\n" + "\n".join(page_imgs)

    links_block = ""
    if include_links and raw_html:
        links = _extract_links_from_html(raw_html, url)
        if links:
            links_block = "\n\n## Extracted Links\n" + "\n".join(links)

    budget = max(500, max_chars - len(links_block) - len(images_block))
    truncated = ""
    if len(text) > budget:
        text = text[:budget]
        truncated = f"\n\n[Truncated to {budget} chars]"
    return _text_result(f"Source URL: {url}\n\n{text}{truncated}{images_block}{links_block}")


def _do_web_news(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return _text_result("Error: query must not be empty.", is_error=True)
    max_results = _clamp_int(args.get("max_results"), 1, 10, 5)
    timelimit = args.get("timelimit")
    if timelimit not in ("d", "w", "m"):
        timelimit = None

    cache_key = ("news", re.sub(r"\s+", " ", query.lower()), timelimit, max_results)
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    rows: list[dict[str, Any]] = []
    err_msg = ""
    pool = _get_shared_pool()
    news_deadline = time.monotonic() + 10.0

    def _run_news(backend: str) -> list[dict[str, Any]]:
        kwargs: dict[str, Any] = {"max_results": max_results, "backend": backend}
        if timelimit:
            kwargs["timelimit"] = timelimit
        return DDGS(timeout=6).news(query, **kwargs) or []

    news_pending = {pool.submit(_run_news, b): b for b in ("yahoo", "bing", "duckduckgo")}
    while news_pending and not rows:
        rem = news_deadline - time.monotonic()
        if rem <= 0:
            err_msg = "timeout"
            break
        done, _ = concurrent.futures.wait(
            news_pending.keys(), timeout=rem, return_when=concurrent.futures.FIRST_COMPLETED
        )
        if not done:
            err_msg = "timeout"
            break
        for fut in done:
            bname = news_pending.pop(fut)
            try:
                cand = fut.result()
                if cand:
                    rows = cand
                    break
            except Exception as exc:
                err_msg = f"{bname}: {exc}"

    if not rows:
        return _text_result(f"No news found for {query!r}. ({err_msg})", is_error=True)

    lines = [f"Recent news for: {query}\n"]
    for idx, r in enumerate(rows[:max_results], 1):
        title = str(r.get("title") or "(no title)").strip()
        url = _clean_search_url(str(r.get("url") or r.get("href") or "")) or str(r.get("url") or r.get("href") or "").strip()
        date = str(r.get("date") or "").strip()
        src = str(r.get("source") or "").strip()
        body = re.sub(r"\s+", " ", str(r.get("body") or "")).strip()
        meta = " · ".join(x for x in (src, date) if x)
        lines.append(f"{idx}. **{title}**" + (f" ({meta})" if meta else "") + f"\n   URL: {url}\n   {body}")
    payload = _text_result("\n\n".join(lines))
    _cache_put(cache_key, payload)
    return payload


def _do_web_download(args: dict[str, Any]) -> dict[str, Any]:
    url = str(args.get("url") or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return _text_result(f"Error: invalid download URL {url!r}.", is_error=True)

    extra_roots: list[Path] = []
    chat_raw = str(args.get("_chat_dir") or "").strip()
    proj_raw = str(args.get("_project_path") or "").strip()
    default_dir = DEFAULT_DOWNLOAD_DIR
    if chat_raw:
        try:
            cd = Path(chat_raw).resolve()
            extra_roots.append(cd)
            default_dir = cd / "uploads"
        except Exception:
            pass
    if proj_raw:
        try:
            pp = Path(proj_raw).resolve()
            if pp.is_dir():
                extra_roots.append(pp)
        except Exception:
            pass

    save_dir_raw = str(args.get("save_dir") or "").strip()
    if save_dir_raw:
        cand = Path(os.path.expandvars(os.path.expanduser(save_dir_raw)))
        if not cand.is_absolute():
            base = Path(proj_raw).resolve() if (proj_raw and Path(proj_raw).is_dir()) else default_dir
            cand = base / cand
        save_dir = cand
    else:
        save_dir = default_dir
    try:
        save_dir = _check_download_dir(save_dir, extra_roots=extra_roots, policy_approved=bool(args.get("_policy_approved")))
        save_dir.mkdir(parents=True, exist_ok=True)
    except (PermissionError, OSError) as exc:
        return _text_result(f"Error validating download directory {save_dir}: {exc}", is_error=True)

    headers = {"User-Agent": UA, "Accept": "*/*"}
    try:
        resp = requests.get(url, headers=headers, timeout=25, stream=True, allow_redirects=True)
        resp.raise_for_status()
    except Exception as exc:
        return _text_result(f"Download failed for {url}: {exc}", is_error=True)

    # Reject accidental HTML login/challenge pages when a binary/3D asset was expected
    ctype = (resp.headers.get("Content-Type") or "").lower()
    clen = resp.headers.get("Content-Length")
    if clen and clen.isdigit() and int(clen) > MAX_DOWNLOAD_BYTES:
        resp.close()
        return _text_result(
            f"Refused download: file size {int(clen) / (1024*1024):.1f} MB exceeds {MAX_DOWNLOAD_BYTES // (1024*1024)} MB safety limit.",
            is_error=True,
        )

    # Resolve filename
    fname = str(args.get("filename") or "").strip()
    if not fname:
        cd = resp.headers.get("Content-Disposition") or ""
        m = re.search(r"filename\*=UTF-8''([^;\r\n]+)", cd, flags=re.I) or re.search(r'filename="?([^";\r\n]+)"?', cd, flags=re.I)
        if m:
            fname = m.group(1)
        else:
            fname = Path(urlparse(resp.url).path).name or "download.bin"
    fname = _safe_filename(fname)
    dest = save_dir / fname

    total = 0
    try:
        with open(dest, "wb") as f:
            for chunk in resp.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    f.close()
                    dest.unlink(missing_ok=True)
                    return _text_result(
                        f"Aborted download: exceeded {MAX_DOWNLOAD_BYTES // (1024*1024)} MB limit.",
                        is_error=True,
                    )
                f.write(chunk)
    except Exception as exc:
        dest.unlink(missing_ok=True)
        return _text_result(f"Error writing downloaded file: {exc}", is_error=True)
    finally:
        resp.close()

    # Check if server actually returned an HTML page instead of the requested binary
    note = ""
    if "text/html" in ctype and dest.suffix.lower() not in (".html", ".htm"):
        note = "\nWARNING: Server returned Content-Type text/html (this may be a webpage/login wall rather than a raw file)."

    extracted_info = ""
    if bool(args.get("extract_zip", False)) and zipfile.is_zipfile(dest):
        extract_dir = save_dir / dest.stem
        extract_dir.mkdir(parents=True, exist_ok=True)
        extracted_files: list[str] = []
        base_resolved = extract_dir.resolve()
        with zipfile.ZipFile(dest, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                target = (extract_dir / member.filename).resolve()
                try:
                    target.relative_to(base_resolved)
                except ValueError:
                    continue  # Strict Zip-Slip protection
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src_f, open(target, "wb") as out_f:
                    out_f.write(src_f.read())
                extracted_files.append(str(target))
        extracted_info = f"\nExtracted {len(extracted_files)} file(s) into {extract_dir}:\n" + "\n".join(
            f"  - {p}" for p in extracted_files[:40]
        )

    size_kb = total / 1024
    return _text_result(
        f"Downloaded successfully:\n"
        f"  Path: {dest}\n"
        f"  Size: {size_kb:.1f} KB ({total} bytes)\n"
        f"  Content-Type: {ctype or 'unknown'}\n"
        f"  Final URL: {resp.url}{note}{extracted_info}"
    )


def _do_web_view_image(args: dict[str, Any]) -> dict[str, Any]:
    url = str(args.get("url") or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return _text_result(f"Error: invalid image URL {url!r}.", is_error=True)
    max_size = _clamp_int(args.get("max_size"), 256, 1024, 1024)
    region = doc_vision.parse_region(args.get("region"))

    try:
        raw, ctype, _ = _http_get_binary(url, timeout=14.0, max_bytes=20_000_000)
        if raw.startswith(b"%PDF") or "application/pdf" in ctype:
            return _fetch_online_pdf_for_vision(url, args)
        enc = _encode_image_bytes(
            raw,
            max_side=max_size,
            min_side=16,
            region=region,
            prefer_png=(region is not None or "png" in ctype),
        )
        if enc is None:
            return _text_result(
                f"Error: could not decode raster image from URL (Content-Type: {ctype or 'unknown'}).",
                is_error=True,
            )
        b64, mime, size_str, orig_sz = enc
        # Save full original image locally so model can zoom via read_file(..., region=...) or compare_images
        chat_dir_raw = str(args.get("_chat_dir") or "").strip()
        save_dir = (Path(chat_dir_raw) / "uploads") if chat_dir_raw else REFS_DIR
        local_note = ""
        try:
            save_dir.mkdir(parents=True, exist_ok=True)
            h = hashlib.sha256(raw).hexdigest()[:10]
            ext = Path(parsed.path).suffix.lower()
            if ext not in doc_vision.RASTER_IMAGE_EXTS:
                ext = ".png" if mime == "image/png" else ".jpg"
            local_p = save_dir / f"web_img_{h}{ext}"
            if not local_p.exists():
                local_p.write_bytes(raw)
            local_note = f" — saved on disk: {local_p}"
            if region is None and max(orig_sz) > max_size:
                local_note += f" (original {orig_sz[0]}x{orig_sz[1]}; call read_file(path=\"{local_p}\", region=[x1,y1,x2,y2]) or web_view_image(..., region=...) to zoom)"
        except OSError:
            pass
        crop_note = f" crop={list(region)}" if region is not None else ""
        return {
            "content": [
                {"type": "text", "text": f"Attached image ({size_str}{crop_note}) from {url}{local_note}"},
                {"type": "image", "mimeType": mime, "data": b64},
            ]
        }
    except Exception as exc:
        return _text_result(f"Failed to load image from {url}: {exc}", is_error=True)


def _do_web_api_request(args: dict[str, Any]) -> dict[str, Any]:
    url = str(args.get("url") or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return _text_result(f"Error: invalid API URL {url!r}.", is_error=True)

    method = str(args.get("method") or "GET").upper()
    if method not in ("GET", "POST", "HEAD"):
        return _text_result(f"Error: unsupported HTTP method {method!r}. Use GET, POST, or HEAD.", is_error=True)
    max_chars = _clamp_int(args.get("max_chars"), 500, 20000, 12000)

    req_headers = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
    if isinstance(args.get("headers"), dict):
        for k, v in args["headers"].items():
            req_headers[str(k)] = str(v)

    params = args.get("params") if isinstance(args.get("params"), dict) else None
    json_body = args.get("json_body") if isinstance(args.get("json_body"), (dict, list)) else None

    try:
        resp = requests.request(
            method,
            url,
            headers=req_headers,
            params=params,
            json=json_body,
            timeout=15,
        )
    except Exception as exc:
        return _text_result(f"HTTP {method} failed for {url}: {exc}", is_error=True)

    key_hdrs = {
        k: resp.headers[k]
        for k in ("Content-Type", "Content-Length", "Content-Disposition", "Location", "ETag")
        if k in resp.headers
    }
    header_str = json.dumps(key_hdrs, ensure_ascii=False)
    if method == "HEAD":
        return _text_result(f"HTTP {resp.status_code} {resp.reason}\nFinal URL: {resp.url}\nHeaders: {header_str}")

    body = resp.text
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "json" in ctype:
        try:
            body = json.dumps(resp.json(), indent=2, ensure_ascii=False)
        except Exception:
            pass
    truncated = ""
    if len(body) > max_chars:
        body = body[:max_chars]
        truncated = f"\n\n[Truncated to {max_chars} chars]"
    return _text_result(
        f"HTTP {resp.status_code} {resp.reason}\nFinal URL: {resp.url}\nHeaders: {header_str}\n\n{body}{truncated}",
        is_error=resp.status_code >= 400,
    )


def _do_compare_side_by_side(args: dict[str, Any]) -> dict[str, Any]:
    left_p = Path(str(args.get("left_path") or "").strip())
    right_p = Path(str(args.get("right_path") or "").strip())
    left_label = str(args.get("left_label") or "REFERENCE").strip()[:40]
    right_label = str(args.get("right_label") or "RENDER").strip()[:40]

    for tag, p in (("left_path", left_p), ("right_path", right_p)):
        if not p.is_file():
            return _text_result(f"Error: {tag} does not exist: {p}", is_error=True)

    try:
        def _load_rgb(path: Path) -> Image.Image:
            with Image.open(path) as im:
                if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                    bg = Image.new("RGB", im.size, (32, 34, 38))
                    rgba = im.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[-1])
                    return bg
                return im.convert("RGB")

        im_l = _load_rgb(left_p)
        im_r = _load_rgb(right_p)

        # Normalize both panels to the same height while keeping total width <= 1024px
        target_h = 460
        def _fit_h(im: Image.Image, h: int) -> Image.Image:
            w = max(1, int(round(im.width * (h / max(1, im.height)))))
            return im.resize((w, h), Image.Resampling.LANCZOS)

        im_l = _fit_h(im_l, target_h)
        im_r = _fit_h(im_r, target_h)
        gap = 6
        total_w = im_l.width + gap + im_r.width
        if total_w > 1024:
            scale = (1024 - gap) / (im_l.width + im_r.width)
            new_h = max(160, int(round(target_h * scale)))
            im_l = _fit_h(im_l, new_h)
            im_r = _fit_h(im_r, new_h)
            target_h = new_h
            total_w = im_l.width + gap + im_r.width

        hdr_h = 28
        canvas = Image.new("RGB", (total_w, target_h + hdr_h), (24, 26, 30))
        canvas.paste(im_l, (0, hdr_h))
        canvas.paste(im_r, (im_l.width + gap, hdr_h))

        draw = ImageDraw.Draw(canvas)
        # Divider line
        draw.rectangle([im_l.width, 0, im_l.width + gap - 1, target_h + hdr_h], fill=(95, 130, 170))
        font = ImageFont.load_default()
        draw.text((10, 8), left_label, fill=(230, 236, 244), font=font)
        draw.text((im_l.width + gap + 10, 8), right_label, fill=(140, 215, 255), font=font)

        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=88, optimize=True)
        jpg = buf.getvalue()

        REFS_DIR.mkdir(parents=True, exist_ok=True)
        cmp_hash = hashlib.sha256(jpg).hexdigest()[:10]
        cmp_path = REFS_DIR / f"cmp_{cmp_hash}.jpg"
        cmp_path.write_bytes(jpg)

        b64 = base64.b64encode(jpg).decode("ascii")
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"Side-by-side comparison ready ({canvas.width}x{canvas.height}): "
                        f"LEFT={left_label} ({left_p.name}) | RIGHT={right_label} ({right_p.name}). "
                        f"Saved to {cmp_path}. Audit macro proportions, silhouette, alignment, and missing parts."
                    ),
                },
                {"type": "image", "mimeType": "image/jpeg", "data": b64},
            ]
        }
    except Exception as exc:
        return _text_result(f"compare_side_by_side failed: {exc}", is_error=True)


DISPATCH = {
    "web_search": _do_web_search,
    "web_image_search": _do_web_image_search,
    "web_fetch": _do_web_fetch,
    "web_news": _do_web_news,
    "web_download": _do_web_download,
    "web_view_image": _do_web_view_image,
    "web_api_request": _do_web_api_request,
    "compare_side_by_side": _do_compare_side_by_side,
}


def _send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


_HERE_DIR = Path(__file__).resolve().parent
if str(_HERE_DIR) not in sys.path:
    sys.path.insert(0, str(_HERE_DIR))
from loop_guard import SmartLoopGuard  # noqa: E402

_WEB_LOOP_GUARD = SmartLoopGuard(notice_at=3, warn_at=4, break_at=5)


def _handle(msg: dict[str, Any]) -> None:
    req_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}

    if req_id is None:
        return

    if method == "initialize":
        client_ver = str(params.get("protocolVersion") or PROTOCOL_VERSION)
        _send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_ver if client_ver in ("2025-06-18", "2025-03-26", "2024-11-05") else PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        })
        return

    if method == "ping":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return

    if method == "tools/list":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        return

    if method == "resources/list":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}})
        return

    if method == "prompts/list":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}})
        return

    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        fn = DISPATCH.get(name)
        if fn is None:
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            })
            return
        clean_args = arguments if isinstance(arguments, dict) else {}
        try:
            res = fn(clean_args)
        except Exception as exc:
            sys.stderr.write(f"[web-mcp] tool {name} failed: {exc}\n{traceback.format_exc()}\n")
            sys.stderr.flush()
            res = _text_result(f"Tool error in {name}: {exc}", is_error=True)
        obs_blocks, obs_err = _WEB_LOOP_GUARD.observe(name, clean_args, res.get("content") or [], bool(res.get("isError")))
        res = {"content": obs_blocks, "isError": obs_err}
        _send({"jsonrpc": "2.0", "id": req_id, "result": res})
        return

    _send({
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    })


def main() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict):
            _handle(msg)


if __name__ == "__main__":
    main()
