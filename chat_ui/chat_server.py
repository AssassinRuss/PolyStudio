#!/usr/bin/env python3
"""Lightweight local web-chat server + zero-CORS reverse proxy for PolyStrata.

Serves chat_ui/index.html on http://127.0.0.1:8081 and transparently proxies
PolyStrata API/telemetry/MCP/config/media endpoints to http://127.0.0.1:8080
with chunk-by-chunk SSE streaming and zero modifications to PolyStrata itself.
"""
from __future__ import annotations

import argparse
import base64
import csv
import ctypes
import difflib
import hashlib
import html as _html
import http.client
import io
import json
import logging
import mimetypes
from logging.handlers import RotatingFileHandler
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from PIL import Image as _PILImage  # type: ignore
    _HAS_PIL = True
except Exception:
    _HAS_PIL = False

try:
    from pypdf import PdfReader as _PdfReader  # type: ignore
    _HAS_PYPDF = True
except Exception:
    _HAS_PYPDF = False

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import builtin_tools  # noqa: E402
import customizations  # noqa: E402
import doc_vision  # noqa: E402
import pc_config  # noqa: E402

POLY_ROOT = HERE.parent
TERM_DIR = POLY_ROOT / "terminal"
VENV_PY = pc_config.get_python_exe()
POLY_SERVER = TERM_DIR / "serve" / "server.py"
INDEX_HTML = HERE / "index.html"
ASSETS_DIR = HERE / "assets"
DIFFS_DIR = HERE / ".diffs"
CHATS_ROOT = POLY_ROOT / "chats"
DEFAULT_MODEL_BUCKET = "Qwen4-35B-A3B"
PROJECTS_FILE = CHATS_ROOT / "projects.json"
LEGACY_PROJECTS_FILE = HERE / "projects.json"
LOG_FILE = HERE / "webchat.log"
LEGACY_CHATS_FILE = HERE / "chats.json"
LEGACY_UPLOADS_DIR = (POLY_ROOT.parent / "Downloads" / "qwen4" / "uploads") if (POLY_ROOT.parent / "Downloads" / "qwen4" / "uploads").is_dir() else (CHATS_ROOT / "_legacy_uploads")
TOOL_MEDIA_GLOB = "*.tool-media"
_SHA_MEDIA_RE = re.compile(r"[0-9a-f]{64}\.(?:png|jpg|webp)", re.I)
_DIFF_ID_RE = re.compile(r"\[diff:([a-zA-Z0-9_-]{4,32})\]")
_CHATS_LOCK = threading.Lock()
_CHAT_DIGESTS: dict[str, str] = {}

def _build_default_projects() -> list[dict]:
    items: list[dict] = []
    home = Path.home()
    ws = home / "Documents" / "PolyStudio Projects"
    legacy_ws = home / "Documents" / "PolyStrata Projects"
    if not ws.is_dir() and legacy_ws.is_dir():
        ws = legacy_ws
    else:
        ws.mkdir(parents=True, exist_ok=True)
    items.append({"id": "proj_workspace", "name": "Workspace", "path": str(ws), "color": "#7fa3b8"})
    for pid, name, p, col in (
        ("proj_documents", "Documents", home / "Documents", "#6eb08a"),
        ("proj_desktop", "Desktop", home / "Desktop", "#d4a162"),
        ("proj_downloads", "Downloads", home / "Downloads", "#9a86b8"),
    ):
        if p.is_dir():
            items.append({"id": pid, "name": name, "path": str(p), "color": col})
    return items

DEFAULT_PROJECTS = _build_default_projects()

def _get_workspace_read_roots() -> list[Path]:
    roots: list[Path] = []
    home = Path.home()
    cands = [
        POLY_ROOT,
        CHATS_ROOT,
        home,
        home / "Downloads",
        home / "Desktop",
        home / "Documents",
    ]
    try:
        for proj in _load_projects():
            pp = proj.get("path")
            if pp:
                cands.append(Path(str(pp)))
    except Exception:
        pass
    seen: set[str] = set()
    for c in cands:
        try:
            rp = c.resolve()
            key = str(rp).lower()
            if key not in seen and rp.exists():
                seen.add(key)
                roots.append(rp)
        except Exception:
            continue
    return roots

BLOCKED_SYS_ROOTS = [
    Path(r"C:\Windows").resolve(),
    Path(r"C:\Program Files").resolve(),
    Path(r"C:\Program Files (x86)").resolve(),
]
FS_SKIP_DIRS = {".git", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".webview_profile", ".diffs"}


def _resolve_safe_ws_path(raw: str) -> Path:
    if not raw or not str(raw).strip():
        raise ValueError("path is required")
    p = Path(os.path.expandvars(os.path.expanduser(str(raw).strip()))).resolve()
    for blk in BLOCKED_SYS_ROOTS:
        try:
            p.relative_to(blk)
            raise PermissionError(f"Access blocked inside {blk}")
        except ValueError:
            pass
    for root in _get_workspace_read_roots():
        try:
            p.relative_to(root)
            return p
        except ValueError:
            continue
    raise PermissionError(f"Path outside workspace roots: {p}")


def _load_projects() -> list[dict]:
    CHATS_ROOT.mkdir(parents=True, exist_ok=True)
    if not PROJECTS_FILE.is_file() and LEGACY_PROJECTS_FILE.is_file():
        try:
            shutil.move(str(LEGACY_PROJECTS_FILE), str(PROJECTS_FILE))
        except Exception:
            pass
    if PROJECTS_FILE.is_file():
        try:
            data = json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return list(DEFAULT_PROJECTS)


def _save_projects(items: list[dict]) -> None:
    CHATS_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = PROJECTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(PROJECTS_FILE)


def _safe_bucket(name: str | None) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "").strip()).strip("._-")
    return s[:64] if s else DEFAULT_MODEL_BUCKET


def _safe_chat_id(cid: str | None) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(cid or "").strip()).strip("._-")
    return s[:80] if s else f"chat_{int(time.time() * 1000)}"


def _model_root(model: str | None = None) -> Path:
    d = CHATS_ROOT / _safe_bucket(model)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _chat_dir(cid: str, model: str | None = None, create: bool = False) -> Path:
    d = _model_root(model) / _safe_chat_id(cid)
    if create:
        (d / "uploads").mkdir(parents=True, exist_ok=True)
        (d / "scratch").mkdir(parents=True, exist_ok=True)
    return d


def _chat_media_url(model: str, cid: str, subdir: str, filename: str) -> str:
    return (
        f"/local-chat-media/{urllib.parse.quote(_safe_bucket(model))}/"
        f"{urllib.parse.quote(_safe_chat_id(cid))}/{subdir}/{urllib.parse.quote(filename)}"
    )


def _resolve_local_media_url(url: str) -> Path | None:
    if not isinstance(url, str):
        return None
    clean = url.split("?", 1)[0]
    if clean.startswith("/local-chat-media/"):
        parts = [urllib.parse.unquote(p) for p in clean[len("/local-chat-media/"):].split("/")]
        if len(parts) != 4:
            return None
        model, cid, subdir, fname = parts
        if subdir not in ("uploads", "scratch") or not fname or "/" in fname or "\\" in fname or fname in (".", ".."):
            return None
        base = (CHATS_ROOT / _safe_bucket(model) / _safe_chat_id(cid) / subdir).resolve()
        fp = (base / fname).resolve()
        try:
            fp.relative_to(base)
        except ValueError:
            return None
        return fp if fp.is_file() else None
    if clean.startswith("/local-upload/"):
        rel = urllib.parse.unquote(clean[len("/local-upload/"):])
        if not rel or "/" in rel or "\\" in rel or rel in (".", ".."):
            return None
        fp = (LEGACY_UPLOADS_DIR / rel).resolve()
        try:
            fp.relative_to(LEGACY_UPLOADS_DIR.resolve())
        except ValueError:
            return None
        return fp if fp.is_file() else None
    return None


def _save_data_image_to_dir(data_url: str, target_dir: Path, url_prefix: str, prefix: str = "img") -> tuple[str, Path] | None:
    m = _DATA_IMG_RE.match(data_url or "")
    if not m:
        return None
    sub = m.group(1).lower()
    ext = "jpg" if sub in ("jpeg", "jpg") else ("ico" if "icon" in sub else ("tiff" if sub == "tif" else sub))
    try:
        raw = base64.b64decode(m.group(2))
    except Exception:
        return None
    if len(raw) < 64 or len(raw) > 25_000_000:
        return None
    h = hashlib.sha256(raw).hexdigest()[:12]
    fname = f"{prefix}_{h}.{ext}"
    target_dir.mkdir(parents=True, exist_ok=True)
    fpath = target_dir / fname
    if not fpath.exists():
        try:
            fpath.write_bytes(raw)
        except OSError:
            return None
    return f"{url_prefix}/{urllib.parse.quote(fname)}", fpath


def _externalize_chat_media(chat_obj: dict, model: str = DEFAULT_MODEL_BUCKET) -> dict:
    """Move inline base64 images/keyframes out of chat.json into <chat_dir>/uploads/ and pin chat diffs into <chat_dir>/diffs/."""
    cid = _safe_chat_id(chat_obj.get("id"))
    cdir = _chat_dir(cid, model, create=True)
    up_dir = cdir / "uploads"
    url_prefix = f"/local-chat-media/{urllib.parse.quote(_safe_bucket(model))}/{urllib.parse.quote(cid)}/uploads"
    diffs_found: set[str] = set()

    for msg in (chat_obj.get("messages") or []):
        if not isinstance(msg, dict):
            continue
        # 1. Legacy msg.images[]
        imgs = msg.get("images")
        if isinstance(imgs, list) and imgs:
            new_imgs: list[str] = []
            for item in imgs:
                if isinstance(item, str) and item.startswith("data:image/"):
                    saved = _save_data_image_to_dir(item, up_dir, url_prefix, prefix="img")
                    new_imgs.append(saved[0] if saved else item)
                elif isinstance(item, str):
                    new_imgs.append(item)
            msg["images"] = new_imgs
        # 2. Universal msg.attachments[]
        atts = msg.get("attachments")
        if isinstance(atts, list):
            for a in atts:
                if not isinstance(a, dict):
                    continue
                cur_url = str(a.get("url") or "")
                durl = a.get("dataUrl") or a.get("data_url") or ""
                if isinstance(durl, str) and durl.startswith("data:image/"):
                    if cur_url.startswith("/local-chat-media/"):
                        # File is already stored cleanly in chat uploads/
                        a.pop("dataUrl", None)
                        a.pop("data_url", None)
                    else:
                        saved = _save_data_image_to_dir(durl, up_dir, url_prefix, prefix="att")
                        if saved:
                            a["url"] = saved[0]
                            a["path"] = str(saved[1])
                            a.pop("dataUrl", None)
                            a.pop("data_url", None)
                # Externalize video keyframes from base64 into uploads/
                kfs = a.get("keyframes")
                if isinstance(kfs, list) and kfs:
                    new_kfs: list[str] = []
                    for idx, kf in enumerate(kfs):
                        if isinstance(kf, str) and kf.startswith("data:image/"):
                            saved = _save_data_image_to_dir(kf, up_dir, url_prefix, prefix=f"kf{idx}")
                            new_kfs.append(saved[0] if saved else kf)
                        elif isinstance(kf, str):
                            new_kfs.append(kf)
                    a["keyframes"] = new_kfs
        # 3. Collect diff IDs referenced in blocks/content so each chat owns its diff snapshots
        for txt_src in (msg.get("content") or "",):
            if isinstance(txt_src, str) and "[diff:" in txt_src:
                diffs_found.update(_DIFF_ID_RE.findall(txt_src))
        for blk in (msg.get("blocks") or []):
            if not isinstance(blk, dict):
                continue
            ev = blk.get("ev") if isinstance(blk.get("ev"), dict) else {}
            for s in (blk.get("text"), ev.get("text"), ev.get("summary")):
                if isinstance(s, str) and "[diff:" in s:
                    diffs_found.update(_DIFF_ID_RE.findall(s))

    if diffs_found and DIFFS_DIR.is_dir():
        cdiffs = cdir / "diffs"
        for did in diffs_found:
            src_d = DIFFS_DIR / f"{did}.json"
            dst_d = cdiffs / f"{did}.json"
            if src_d.is_file() and not dst_d.is_file():
                try:
                    cdiffs.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(src_d), str(dst_d))
                except OSError:
                    pass
    return chat_obj


def _write_index(chats_list: list[dict], model: str = DEFAULT_MODEL_BUCKET) -> None:
    mroot = _model_root(model)
    entries = []
    for c in chats_list:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        entries.append({
            "id": str(c["id"]),
            "dir": _safe_chat_id(c["id"]),
            "title": str(c.get("title") or "New chat")[:140],
            "projectId": c.get("projectId") or None,
            "createdAt": c.get("createdAt") or 0,
            "updatedAt": c.get("updatedAt") or c.get("createdAt") or 0,
            "msgCount": len(c.get("messages") or []),
            "lastPromptTokens": c.get("lastPromptTokens") or 0,
        })
    idx_path = mroot / "index.json"
    tmp = idx_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "model": _safe_bucket(model), "chats": entries}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(idx_path)


def _migrate_legacy_chats_if_needed(model: str = DEFAULT_MODEL_BUCKET) -> int:
    """One-time safe migration from monolithic chat_ui/chats.json into chats/<model>/<chat_id>/."""
    mroot = _model_root(model)
    idx_path = mroot / "index.json"
    if idx_path.is_file() or not LEGACY_CHATS_FILE.is_file():
        return 0
    try:
        raw_list = json.loads(LEGACY_CHATS_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw_list, list):
            return 0
    except Exception as exc:
        log.warning("LEGACY_MIGRATE_READ_ERR: %s", exc)
        return 0

    migrated: list[dict] = []
    for c in raw_list:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        cid = _safe_chat_id(c["id"])
        _externalize_chat_media(c, model)
        cdir = _chat_dir(cid, model, create=True)
        cfile = cdir / "chat.json"
        payload = json.dumps(c, ensure_ascii=False, indent=1)
        tmp = cfile.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(cfile)
        _CHAT_DIGESTS[f"{_safe_bucket(model)}/{cid}"] = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        migrated.append(c)

    _write_index(migrated, model)
    # Remove monolithic legacy chats.json once all chats are verified on disk
    if all((_chat_dir(c["id"], model) / "chat.json").is_file() for c in migrated):
        try:
            LEGACY_CHATS_FILE.unlink()
            log.info("MIGRATED %d chats -> %s (removed legacy chats.json)", len(migrated), mroot)
        except OSError:
            pass
    return len(migrated)


def _load_all_chats(model: str = DEFAULT_MODEL_BUCKET) -> list[dict]:
    with _CHATS_LOCK:
        _migrate_legacy_chats_if_needed(model)
        mroot = _model_root(model)
        idx_path = mroot / "index.json"
        order_ids: list[str] = []
        if idx_path.is_file():
            try:
                idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
                order_ids = [str(e.get("dir") or _safe_chat_id(e.get("id"))) for e in (idx_data.get("chats") or []) if e.get("id")]
            except Exception:
                order_ids = []
        # Discover any chat folders present on disk not yet in index.json (self-healing)
        disk_dirs = [d.name for d in mroot.iterdir() if d.is_dir() and d.name not in ("_unscoped", "unscoped") and not d.name.startswith("_") and (d / "chat.json").is_file()]
        seen: set[str] = set()
        ordered: list[str] = []
        for dn in order_ids:
            if dn not in seen and (mroot / dn / "chat.json").is_file():
                seen.add(dn)
                ordered.append(dn)
        for dn in sorted(disk_dirs, key=lambda n: (mroot / n / "chat.json").stat().st_mtime, reverse=True):
            if dn not in seen:
                seen.add(dn)
                ordered.append(dn)

        out: list[dict] = []
        for dn in ordered:
            cf = mroot / dn / "chat.json"
            try:
                txt = cf.read_text(encoding="utf-8")
                obj = json.loads(txt)
                if isinstance(obj, dict) and obj.get("id"):
                    _CHAT_DIGESTS[f"{_safe_bucket(model)}/{dn}"] = hashlib.sha256(txt.encode("utf-8")).hexdigest()
                    out.append(obj)
            except Exception as exc:
                log.warning("CHAT_LOAD_ERR %s: %s", cf, exc)
        return out


def _save_chats_list(chats_list: list[dict], model: str = DEFAULT_MODEL_BUCKET) -> int:
    with _CHATS_LOCK:
        written = 0
        bucket = _safe_bucket(model)
        non_empty: list[dict] = []
        for c in chats_list:
            if not isinstance(c, dict) or not c.get("id"):
                continue
            # Never create empty chat folders on disk for blank "New chat" drafts
            if not c.get("messages"):
                continue
            non_empty.append(c)
            cid = _safe_chat_id(c["id"])
            _externalize_chat_media(c, bucket)
            payload = json.dumps(c, ensure_ascii=False, indent=1)
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            key = f"{bucket}/{cid}"
            cdir = _chat_dir(cid, bucket, create=True)
            cfile = cdir / "chat.json"
            if _CHAT_DIGESTS.get(key) != digest or not cfile.is_file():
                tmp = cfile.with_suffix(".tmp")
                tmp.write_text(payload, encoding="utf-8")
                tmp.replace(cfile)
                _CHAT_DIGESTS[key] = digest
                written += 1
        _write_index(non_empty, bucket)
        return written


_DRAFT_STATE_DIGESTS: dict[str, str] = {}
_RUNTIME_MCP_LOCK = threading.Lock()
_RUNTIME_EXTRA_MCPS: dict[str, dict] = {}


def _load_draft_state(model: str = DEFAULT_MODEL_BUCKET) -> dict:
    with _CHATS_LOCK:
        fp = _model_root(model) / "_draft_state.json"
        if not fp.is_file():
            return {}
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def _save_draft_state(data: dict, model: str = DEFAULT_MODEL_BUCKET) -> bool:
    if not isinstance(data, dict):
        return False
    with _CHATS_LOCK:
        bucket = _safe_bucket(model)
        root = _model_root(model)
        root.mkdir(parents=True, exist_ok=True)
        fp = root / "_draft_state.json"
        clean = {
            "draftText": str(data.get("draftText") or ""),
            "effort": str(data.get("effort") or "high"),
            "budget": str(data.get("budget") or "12288"),
            "compactPolicy": str(data.get("compactPolicy") or "auto"),
            "compactCustomLimit": int(data["compactCustomLimit"]) if isinstance(data.get("compactCustomLimit"), (int, float)) and data["compactCustomLimit"] > 0 else None,
            "systemPreset": str(data.get("systemPreset") or "auto"),
            "chatAddendum": str(data.get("chatAddendum") or ""),
            "projectId": data.get("projectId") or None,
            "toolsOverride": data.get("toolsOverride") if isinstance(data.get("toolsOverride"), dict) else None,
            "accessMode": str(data.get("accessMode") or "").strip().lower(),
            "accessScope": str(data.get("accessScope") or "").strip().lower(),
            "updatedAt": int(data.get("updatedAt") or int(time.time() * 1000)),
        }
        payload = json.dumps(clean, ensure_ascii=False, indent=1)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        if _DRAFT_STATE_DIGESTS.get(bucket) == digest and fp.is_file():
            return False
        tmp = fp.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(fp)
        _DRAFT_STATE_DIGESTS[bucket] = digest
        return True


_PATCHABLE_CHAT_META_KEYS = frozenset({
    "draftText", "effort", "budget", "compactPolicy", "compactCustomLimit",
    "systemPreset", "chatAddendum", "toolsOverride", "accessMode", "accessScope",
})


def _patch_chat_meta(chat_id: str, patch: dict, model: str = DEFAULT_MODEL_BUCKET) -> bool:
    """Atomically patch lightweight per-chat settings/draft fields inside chat.json without resending all chats."""
    if not chat_id or not isinstance(patch, dict):
        return False
    with _CHATS_LOCK:
        bucket = _safe_bucket(model)
        cid = _safe_chat_id(chat_id)
        cfile = _chat_dir(cid, bucket, create=False) / "chat.json"
        if not cfile.is_file():
            return False
        try:
            obj = json.loads(cfile.read_text(encoding="utf-8"))
        except Exception:
            return False
        if not isinstance(obj, dict):
            return False
        changed = False
        for k, v in patch.items():
            if k not in _PATCHABLE_CHAT_META_KEYS:
                continue
            if obj.get(k) != v:
                obj[k] = v
                changed = True
        if not changed:
            return False
        payload = json.dumps(obj, ensure_ascii=False, indent=1)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        key = f"{bucket}/{cid}"
        if _CHAT_DIGESTS.get(key) == digest:
            return False
        tmp = cfile.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(cfile)
        _CHAT_DIGESTS[key] = digest
        return True


def _collect_all_known_mcp_specs(active_mode: str = "coding") -> tuple[dict[str, dict], dict[str, dict], dict]:
    """Return (active_enabled_ext, all_known_ext_specs, mcp_settings) across both coding & blender3d configs."""
    order = [active_mode] + [m for m in ENGINE_CONFIGS.keys() if m != active_mode]
    active_enabled: dict[str, dict] = {}
    all_specs: dict[str, dict] = {}
    mcp_settings: dict = {"image_results": True, "timeout_s": 90, "max_result_chars": 24000, "max_rounds": 200}
    for idx, m_name in enumerate(order):
        cfg_path = ENGINE_CONFIGS.get(m_name)
        if not cfg_path or not cfg_path.is_file():
            continue
        try:
            d = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if idx == 0 and isinstance(d.get("mcp"), dict):
            mcp_settings = dict(d["mcp"])
        for bucket_key, is_en in (("mcp_servers", True), ("mcp_servers_disabled", False)):
            raw = d.get(bucket_key) or {}
            if not isinstance(raw, dict):
                continue
            for nm, spec in raw.items():
                if not isinstance(spec, dict) or builtin_tools.is_legacy_builtin_mcp(nm, spec):
                    continue
                if idx == 0 and is_en:
                    active_enabled[nm] = spec
                if nm not in all_specs:
                    all_specs[nm] = spec
    return active_enabled, all_specs, mcp_settings


def _ensure_runtime_mcps(names: list[str], upstream_host: str, upstream_port: int) -> dict:
    """Hot-attach external MCP server(s) into the live upstream server WITHOUT modifying default config JSONs."""
    want = [str(n or "").strip() for n in (names or []) if str(n or "").strip()]
    if not want:
        return {"ok": True, "already_running": True, "added": []}
    if not ENGINE_MGR.is_upstream_ready(upstream_host, upstream_port):
        return {"ok": False, "offline": True, "error": "Engine is offline"}

    active_mode = ENGINE_MGR.mode or ("blender3d" if ENGINE_MGR.is_blender_running() else "coding")
    active_enabled, all_specs, mcp_settings = _collect_all_known_mcp_specs(active_mode)

    # Check currently live servers on upstream so we don't trigger redundant reloads
    live_names: set[str] = set()
    try:
        with urllib.request.urlopen(f"http://{upstream_host}:{upstream_port}/mcp", timeout=3) as r:
            st = json.loads(r.read().decode("utf-8", "replace"))
            for s in (st.get("servers") or []):
                if isinstance(s, dict) and s.get("name") and not s.get("builtin"):
                    if s.get("status") in ("ready", "starting"):
                        live_names.add(str(s["name"]))
    except Exception:
        pass

    missing = [n for n in want if n not in live_names]
    if not missing:
        return {"ok": True, "already_running": True, "added": []}

    resolved: dict[str, dict] = {}
    unknown: list[str] = []
    for nm in missing:
        if nm in all_specs:
            resolved[nm] = all_specs[nm]
        else:
            unknown.append(nm)
    if not resolved:
        return {"ok": False, "error": f"Unknown MCP server(s): {', '.join(unknown)}", "unknown": unknown}

    with _RUNTIME_MCP_LOCK:
        for nm, spec in resolved.items():
            if nm not in active_enabled:
                _RUNTIME_EXTRA_MCPS[nm] = spec
        combined = dict(active_enabled)
        combined.update(_RUNTIME_EXTRA_MCPS)

    try:
        payload_b = json.dumps({"mcp_servers": combined, "mcp": mcp_settings}, ensure_ascii=False).encode("utf-8")
        hreq = urllib.request.Request(
            f"http://{upstream_host}:{upstream_port}/mcp/reload",
            data=payload_b,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(hreq, timeout=12) as hr:
            res_j = json.loads(hr.read().decode("utf-8", "replace"))
            log.info("MCP_RUNTIME_ATTACH added=%s mode=%s ok=%s", sorted(resolved.keys()), active_mode, res_j.get("ok"))
            return {"ok": bool(res_j.get("ok", True)), "reloaded": True, "added": sorted(resolved.keys()), "unknown": unknown, "status": res_j.get("status")}
    except Exception as exc:
        log.warning("MCP_RUNTIME_ATTACH_ERR %s: %s", sorted(resolved.keys()), exc)
        return {"ok": False, "error": str(exc), "added": []}


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return total


def _load_diff_json(did: str, chat_id: str = "") -> dict | None:
    clean_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(did or ""))
    if not clean_id:
        return None
    candidates: list[Path] = []
    if chat_id:
        candidates.append(_chat_dir(chat_id, create=False) / "diffs" / f"{clean_id}.json")
    candidates.append(DIFFS_DIR / f"{clean_id}.json")
    for cand in candidates:
        if cand.is_file():
            try:
                return json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                return None
    found = next(CHATS_ROOT.glob(f"*/*/diffs/{clean_id}.json"), None)
    if found and found.is_file():
        try:
            return json.loads(found.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def _reconstruct_before_from_rows(rec: dict) -> str | None:
    """Fallback for pre-snapshot diff JSONs: reconstruct exact pre-edit text if diff wasn't truncated or gapped."""
    if rec.get("truncated"):
        return None
    rows = rec.get("rows")
    if not isinstance(rows, list):
        return None
    if any(isinstance(r, dict) and r.get("t") == "sep" for r in rows):
        return None
    lines: list[str] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if r.get("t") in ("ctx", "del"):
            lines.append(str(r.get("s", "")))
    return ("\n".join(lines) + "\n") if lines else ""


def _compute_inverse_diff(cur_text: str, target_text: str) -> tuple[int, int, list[dict]]:
    cur_lines = cur_text.splitlines() if cur_text else []
    tgt_lines = target_text.splitlines() if target_text else []
    sm = difflib.SequenceMatcher(None, cur_lines, tgt_lines, autojunk=False)
    added = 0
    removed = 0
    rows: list[dict] = []
    max_rows = 900
    prev_end_b = 0
    for grp in sm.get_grouped_opcodes(3):
        first_j1 = grp[0][3]
        skipped = first_j1 - prev_end_b
        if skipped > 0 and len(rows) < max_rows:
            rows.append({"t": "sep", "n": skipped})
        for tag, i1, i2, j1, j2 in grp:
            if tag == "equal":
                for off in range(i2 - i1):
                    if len(rows) < max_rows:
                        rows.append({"t": "ctx", "o": i1 + off + 1, "n": j1 + off + 1, "s": tgt_lines[j1 + off]})
            elif tag in ("replace", "delete"):
                removed += (i2 - i1)
                for off in range(i2 - i1):
                    if len(rows) < max_rows:
                        rows.append({"t": "del", "o": i1 + off + 1, "n": None, "s": cur_lines[i1 + off]})
                if tag == "replace":
                    added += (j2 - j1)
                    for off in range(j2 - j1):
                        if len(rows) < max_rows:
                            rows.append({"t": "add", "o": None, "n": j1 + off + 1, "s": tgt_lines[j1 + off]})
            elif tag == "insert":
                added += (j2 - j1)
                for off in range(j2 - j1):
                    if len(rows) < max_rows:
                        rows.append({"t": "add", "o": None, "n": j1 + off + 1, "s": tgt_lines[j1 + off]})
        prev_end_b = grp[-1][4]
    if prev_end_b < len(tgt_lines) and len(rows) < max_rows:
        rows.append({"t": "sep", "n": len(tgt_lines) - prev_end_b})
    return added, removed, rows


def _reverse_apply_single_diff(cur_lines: list[str], rec: dict) -> list[str] | None:
    """Apply a single legacy diff's hunks in reverse (after -> before) with exact context verification."""
    if rec.get("truncated"):
        return None
    rows = rec.get("rows")
    if not isinstance(rows, list):
        return None
    # Split rows into contiguous hunks separated by `sep`
    hunks: list[list[dict]] = []
    cur_h: list[dict] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if r.get("t") == "sep":
            if cur_h:
                hunks.append(cur_h)
                cur_h = []
        else:
            cur_h.append(r)
    if cur_h:
        hunks.append(cur_h)
    if not hunks:
        return list(cur_lines)

    out = list(cur_lines)
    # Apply hunks from bottom to top so earlier line indices don't shift!
    for h in reversed(hunks):
        after_rows = [r for r in h if r.get("t") in ("ctx", "add")]
        before_rows = [r for r in h if r.get("t") in ("ctx", "del")]
        expected_after = [str(r.get("s", "")) for r in after_rows]
        replacement_before = [str(r.get("s", "")) for r in before_rows]

        # Locate exact 0-based start line in `out`
        if after_rows and after_rows[0].get("n") is not None:
            start_idx = int(after_rows[0]["n"]) - 1
        elif before_rows and before_rows[0].get("o") is not None:
            # Pure deletion hunk (0 lines in after_rows): compute insertion point from nearest line
            start_idx = max(0, min(len(out), int(before_rows[0]["o"]) - 1))
        else:
            return None

        end_idx = start_idx + len(expected_after)
        if start_idx < 0 or end_idx > len(out):
            return None
        if out[start_idx:end_idx] != expected_after:
            return None
        out[start_idx:end_idx] = replacement_before
    return out


def _reverse_patch_legacy_chain(cur_text: str, recs: list[dict]) -> str | None:
    """Fallback for pre-snapshot chats: reverse-patch current file through chronological diff records."""
    if not recs:
        return None
    had_trailing_nl = cur_text.endswith("\n") or cur_text.endswith("\r\n")
    eol = "\r\n" if "\r\n" in cur_text else "\n"
    lines = cur_text.splitlines()
    for rec in reversed(recs):
        nxt = _reverse_apply_single_diff(lines, rec)
        if nxt is None:
            return None
        lines = nxt
    if not lines:
        return ""
    return eol.join(lines) + (eol if had_trailing_nl else "")


def _build_revert_plan(diff_ids: list[str], chat_id: str = "", *, include_rows: bool = True) -> list[dict]:
    """Build per-file revert plan from chronological diff_ids starting at the rewind point."""
    recs_by_path: dict[str, list[dict]] = {}
    order: list[str] = []
    for did in diff_ids or []:
        rec = _load_diff_json(did, chat_id=chat_id)
        if not rec or not rec.get("path"):
            continue
        raw_p = str(rec["path"]).strip()
        try:
            key = str(Path(raw_p).resolve()).lower()
        except Exception:
            key = raw_p.replace("/", "\\").lower()
        if key not in recs_by_path:
            recs_by_path[key] = []
            order.append(key)
        recs_by_path[key].append(rec)

    plan: list[dict] = []
    for key in order:
        recs = recs_by_path[key]
        rec = recs[0]
        raw_p = str(rec["path"]).strip()
        p = Path(raw_p)
        name = str(rec.get("name") or p.name or raw_p)
        existed = bool(rec["existed"]) if "existed" in rec else (str(rec.get("action") or "").lower() != "created")

        if not existed:
            if not p.exists():
                continue
            cur_text = ""
            try:
                cur_text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                cur_text = ""
            added, removed, rows = _compute_inverse_diff(cur_text, "")
            item = {
                "path": str(p),
                "name": name,
                "action": "delete",
                "added": 0,
                "removed": removed,
                "diff_id": str(rec.get("id") or ""),
            }
            if include_rows:
                item["preview_rec"] = {"path": str(p), "name": name, "rows": rows}
            plan.append(item)
            continue

        cur_text = ""
        cur_exists = p.is_file()
        if cur_exists:
            try:
                cur_text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                cur_text = ""

        if "before_text" in rec and isinstance(rec.get("before_text"), str):
            before_text: str | None = rec["before_text"]
        else:
            before_text = _reconstruct_before_from_rows(rec)
            if before_text is None and cur_exists:
                before_text = _reverse_patch_legacy_chain(cur_text, recs)

        if before_text is None:
            plan.append({
                "path": str(p),
                "name": name,
                "action": "unavailable",
                "added": 0,
                "removed": 0,
                "diff_id": str(rec.get("id") or ""),
            })
            continue

        if cur_exists and cur_text == before_text:
            continue

        added, removed, rows = _compute_inverse_diff(cur_text, before_text)
        item = {
            "path": str(p),
            "name": name,
            "action": "restore",
            "added": added,
            "removed": removed,
            "diff_id": str(rec.get("id") or ""),
            "_before_text": before_text,
        }
        if include_rows:
            item["preview_rec"] = {"path": str(p), "name": name, "rows": rows}
        plan.append(item)
    return plan


def _apply_revert_plan(diff_ids: list[str], chat_id: str = "") -> dict:
    plan = _build_revert_plan(diff_ids, chat_id=chat_id, include_rows=False)
    try:
        import access_policy as _ap_rev  # type: ignore
    except Exception:
        _ap_rev = None
    reverted: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = []
    for item in plan:
        p = Path(item["path"])
        act = item["action"]
        if act == "unavailable":
            skipped.append({"path": item["path"], "name": item["name"], "reason": "no_snapshot"})
            continue
        if _ap_rev is not None and _ap_rev._is_suicide_write_path(p):
            errors.append({"path": item["path"], "error": "Protected system path"})
            continue
        try:
            if act == "delete":
                if p.is_file():
                    p.unlink(missing_ok=True)
                reverted.append({"path": item["path"], "name": item["name"], "action": "delete", "deleted": True})
            elif act == "restore":
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(item.get("_before_text") or ""), encoding="utf-8")
                reverted.append({"path": item["path"], "name": item["name"], "action": "restore", "deleted": False})
        except Exception as exc:
            errors.append({"path": item["path"], "error": str(exc)})
    return {"ok": len(errors) == 0, "reverted": reverted, "skipped": skipped, "errors": errors}


def _gc_orphaned_media() -> dict:
    """Delete unreferenced SHA-256 files in terminal/*.tool-media and orphaned JSONs in chat_ui/.diffs."""
    live_media: set[str] = set()
    live_diffs: set[str] = set()
    if CHATS_ROOT.is_dir():
        for cf in CHATS_ROOT.rglob("chat.json"):
            try:
                txt = cf.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "tool-media" in txt:
                live_media.update(m.lower() for m in _SHA_MEDIA_RE.findall(txt))
            if "[diff:" in txt:
                live_diffs.update(_DIFF_ID_RE.findall(txt))

    media_removed = 0
    freed_bytes = 0
    for md in TERM_DIR.glob(TOOL_MEDIA_GLOB):
        if not md.is_dir():
            continue
        for f in md.iterdir():
            if not f.is_file():
                continue
            if not _SHA_MEDIA_RE.fullmatch(f.name):
                continue
            if f.name.lower() not in live_media:
                try:
                    sz = f.stat().st_size
                    f.unlink()
                    media_removed += 1
                    freed_bytes += sz
                except OSError:
                    pass

    diffs_removed = 0
    if DIFFS_DIR.is_dir():
        for f in DIFFS_DIR.iterdir():
            if not f.is_file() or f.suffix.lower() != ".json":
                continue
            if f.stem not in live_diffs:
                try:
                    # Only remove diffs older than 10 minutes so in-flight turns aren't raced
                    if time.time() - f.stat().st_mtime > 600:
                        sz = f.stat().st_size
                        f.unlink()
                        diffs_removed += 1
                        freed_bytes += sz
                except OSError:
                    pass
    return {"media_removed": media_removed, "diffs_removed": diffs_removed, "freed_bytes": freed_bytes}


def _delete_chat_dir(cid: str, model: str = DEFAULT_MODEL_BUCKET) -> dict:
    with _CHATS_LOCK:
        bucket = _safe_bucket(model)
        safe_id = _safe_chat_id(cid)
        cdir = _model_root(bucket) / safe_id
        freed = 0
        existed = cdir.is_dir()
        if existed:
            freed = _dir_size_bytes(cdir)
            shutil.rmtree(cdir, ignore_errors=True)
        _CHAT_DIGESTS.pop(f"{bucket}/{safe_id}", None)
        # Update index.json by removing deleted chat
        idx_path = _model_root(bucket) / "index.json"
        if idx_path.is_file():
            try:
                idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
                entries = [e for e in (idx_data.get("chats") or []) if str(e.get("id")) != str(cid) and str(e.get("dir")) != safe_id]
                idx_data["chats"] = entries
                tmp = idx_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(idx_data, ensure_ascii=False, indent=1), encoding="utf-8")
                tmp.replace(idx_path)
            except Exception:
                pass
        gc_res = _gc_orphaned_media()
        total_freed = freed + gc_res["freed_bytes"]
        log.info("CHAT_DELETED id=%s existed=%s freed=%s gc_media=%d", safe_id, existed, _fmt_size(total_freed), gc_res["media_removed"])
        return {"ok": True, "deleted": safe_id, "existed": existed, "freed_bytes": total_freed, "freed_fmt": _fmt_size(total_freed), **gc_res}


def _clear_chat_dir(cid: str, model: str = DEFAULT_MODEL_BUCKET) -> dict:
    with _CHATS_LOCK:
        bucket = _safe_bucket(model)
        safe_id = _safe_chat_id(cid)
        cdir = _chat_dir(safe_id, bucket, create=True)
        freed = 0
        for sub in ("uploads", "scratch", "diffs", "tool_spills"):
            sd = cdir / sub
            if sd.is_dir():
                freed += _dir_size_bytes(sd)
                shutil.rmtree(sd, ignore_errors=True)
                if sub in ("uploads", "scratch"):
                    sd.mkdir(parents=True, exist_ok=True)
        for tf_name in ("transcript.jsonl", "transcript_full.jsonl"):
            tf = cdir / tf_name
            if tf.is_file():
                try:
                    freed += tf.stat().st_size
                    tf.unlink()
                except OSError:
                    pass
        gc_res = _gc_orphaned_media()
        total_freed = freed + gc_res["freed_bytes"]
        log.info("CHAT_CLEARED id=%s freed=%s gc_media=%d", safe_id, _fmt_size(total_freed), gc_res["media_removed"])
        return {"ok": True, "cleared": safe_id, "freed_bytes": total_freed, "freed_fmt": _fmt_size(total_freed), **gc_res}


def _storage_info(model: str = DEFAULT_MODEL_BUCKET) -> dict:
    mroot = _model_root(model)
    chat_dirs = [d for d in mroot.iterdir() if d.is_dir() and d.name not in ("_unscoped", "unscoped") and not d.name.startswith("_")]
    tm_bytes = sum(_dir_size_bytes(md) for md in TERM_DIR.glob(TOOL_MEDIA_GLOB) if md.is_dir())
    tm_files = sum(sum(1 for f in md.iterdir() if f.is_file()) for md in TERM_DIR.glob(TOOL_MEDIA_GLOB) if md.is_dir())
    chats_bytes = _dir_size_bytes(mroot)
    return {
        "ok": True,
        "chats_root": str(mroot),
        "model_bucket": _safe_bucket(model),
        "packs_dir": str(POLY_ROOT / "packs"),
        "chat_count": len(chat_dirs),
        "chats_bytes": chats_bytes,
        "chats_fmt": _fmt_size(chats_bytes),
        "tool_media_files": tm_files,
        "tool_media_bytes": tm_bytes,
        "tool_media_fmt": _fmt_size(tm_bytes),
    }


def _classify_ext_kind(ext: str) -> str:
    ext = ext.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in PDF_EXTS:
        return "pdf"
    if ext in OFFICE_EXTS:
        return "office"
    if ext in MODEL3D_EXTS:
        return "model3d"
    if ext in ARCHIVE_EXTS:
        return "archive"
    if ext in TEXT_EXTS:
        return "text"
    return "file"
_DATA_IMG_RE = re.compile(
    r"^data:image/(png|jpeg|jpg|webp|gif|bmp|avif|tiff|tif|x-icon|vnd\.microsoft\.icon);base64,(.+)$",
    re.I | re.S,
)
MAX_UPLOAD_BYTES = 150 * 1024 * 1024  # 150 MB

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".tiff", ".tif", ".ico", ".svg"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v", ".ogv"}
AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac", ".opus", ".wma"}
PDF_EXTS = {".pdf"}
OFFICE_EXTS = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub", ".fb2"}
MODEL3D_EXTS = {".blend", ".stl", ".obj", ".fbx", ".glb", ".gltf", ".3mf", ".ply", ".dae", ".step", ".stp"}
ARCHIVE_EXTS = {".zip", ".tar", ".gz", ".tgz", ".7z", ".rar", ".bz2", ".xz"}
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".rst", ".rtf", ".log", ".csv", ".tsv",
    ".json", ".jsonl", ".ndjson", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env", ".xml", ".xsd", ".xsl",
    ".html", ".htm", ".css", ".scss", ".sass", ".less", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".vue", ".svelte",
    ".py", ".pyw", ".pyi", ".ipynb", ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".cs", ".java", ".kt", ".kts",
    ".go", ".rs", ".rb", ".php", ".lua", ".pl", ".pm", ".r", ".swift", ".dart", ".scala", ".zig", ".nim",
    ".asm", ".s", ".nasm", ".inc", ".glsl", ".vert", ".frag", ".hlsl", ".wgsl", ".cu", ".cuh", ".cl",
    ".sh", ".bash", ".zsh", ".fish", ".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".sql", ".graphql", ".gql",
    ".dockerfile", ".makefile", ".cmake", ".gradle", ".properties", ".gitignore", ".gitattributes", ".editorconfig",
    ".diff", ".patch", ".tex", ".bib", ".srt", ".vtt", ".ass", ".reg", ".inf",
}
TEXT_NAMES = {"makefile", "dockerfile", "cmakelists.txt", "license", "readme", "procfile", "gemfile", "rakefile"}


def _serve_file_with_range(handler: BaseHTTPRequestHandler, fpath: Path, cache_control: str = "no-cache") -> None:
    ctype = mimetypes.guess_type(fpath.name)[0] or "application/octet-stream"
    if fpath.suffix.lower() in (".html", ".htm"):
        ctype = "text/html; charset=utf-8"
    fsize = fpath.stat().st_size
    rng = handler.headers.get("Range")
    if rng and rng.startswith("bytes="):
        try:
            spec = rng[6:].split(",", 1)[0].strip()
            s_str, e_str = spec.split("-", 1)
            start = max(0, min(int(s_str) if s_str else 0, fsize - 1))
            end = max(start, min(int(e_str) if e_str else fsize - 1, fsize - 1))
            with fpath.open("rb") as fh:
                fh.seek(start)
                data = fh.read(end - start + 1)
            handler.send_response(206)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Range", f"bytes {start}-{end}/{fsize}")
            handler.send_header("Content-Length", str(len(data)))
            handler.send_header("Cache-Control", cache_control)
            handler.end_headers()
            handler.wfile.write(data)
            return
        except Exception:
            pass
    data = fpath.read_bytes()
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", cache_control)
    handler.end_headers()
    handler.wfile.write(data)


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.2f} MB"


def _fmt_duration(sec: float) -> str:
    if not sec or sec <= 0:
        return "0:00"
    m, s = divmod(int(round(sec)), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _safe_stem_ext(filename: str) -> tuple[str, str]:
    base = Path(filename or "attachment").name
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(base).stem).strip("._-") or "file"
    stem = stem[:48]
    ext = re.sub(r"[^A-Za-z0-9.]+", "", Path(base).suffix.lower())[:16]
    return stem, ext


def _is_pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == 259  # STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


_TASKS_STATE_FILE = HERE / ".tasks_state.json"
_ACTIVE_CHAT_FILE = HERE / ".active_chat_id"
_TASKS_LOCK = threading.Lock()
_TERM_PIDS_LOCK = threading.Lock()
_TERM_ACTIVE_PIDS: set[int] = set()


def _set_active_chat_id(chat_id: str | None, model: str | None = None) -> None:
    cid = str(chat_id or "").strip()
    if not cid:
        return
    try:
        cdir = _chat_dir(cid, model)
        tmp = _ACTIVE_CHAT_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"chat_id": cid, "chat_dir": str(cdir), "ts": time.time()}), encoding="utf-8")
        tmp.replace(_ACTIVE_CHAT_FILE)
    except Exception:
        pass


def _ensure_task_summary(it: dict) -> bool:
    if it.get("summary"):
        return False
    try:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import coding_shell_mcp as _csm  # noqa: E402
        it["summary"] = _csm.auto_task_summary(str(it.get("command") or ""))
    except Exception:
        cmd = str(it.get("command") or "").strip().splitlines()[0] if it.get("command") else "Shell command"
        it["summary"] = cmd[:45]
    return True


def _migrate_legacy_tasks_for_chat(cid: str, target_file: Path) -> list[dict]:
    """One-time migration of legacy .tasks_state.json entries belonging to this chat into <chat_dir>/tasks.json."""
    if not cid or not _TASKS_STATE_FILE.is_file():
        return []
    try:
        legacy = json.loads(_TASKS_STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(legacy, list):
            return []
    except Exception:
        return []
    matched: list[dict] = []
    remaining: list[dict] = []
    for it in legacy:
        if isinstance(it, dict) and str(it.get("chat_id") or "") == cid:
            if str(it.get("source") or "agent") != "terminal":
                _ensure_task_summary(it)
                matched.append(it)
        else:
            remaining.append(it)
    if not matched:
        return []
    try:
        existing: list[dict] = []
        if target_file.is_file():
            raw = json.loads(target_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                existing = raw
        seen_ids = {str(x.get("id") or "") for x in existing if isinstance(x, dict)}
        merged = existing + [x for x in matched if str(x.get("id") or "") not in seen_ids]
        merged.sort(key=lambda x: float(x.get("started_at") or 0), reverse=True)
        target_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = target_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged[:200], ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(target_file)
        # Update legacy file so migrated items are not re-imported
        if remaining:
            ltmp = _TASKS_STATE_FILE.with_suffix(".tmp")
            ltmp.write_text(json.dumps(remaining[:200], ensure_ascii=False, indent=1), encoding="utf-8")
            ltmp.replace(_TASKS_STATE_FILE)
        else:
            _TASKS_STATE_FILE.unlink(missing_ok=True)
        return merged[:200]
    except Exception:
        return matched


def _list_bg_tasks(chat_id: str | None = None) -> list[dict]:
    cid = str(chat_id or "").strip()
    if not cid:
        return []
    target_file = _chat_dir(cid) / "tasks.json"
    with _TASKS_LOCK:
        items: list[dict] = []
        if _TASKS_STATE_FILE.is_file():
            _migrate_legacy_tasks_for_chat(cid, target_file)
        if not target_file.is_file():
            return []
        try:
            raw = json.loads(target_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                items = [it for it in raw if isinstance(it, dict) and str(it.get("source") or "agent") != "terminal"]
        except Exception:
            return []
        changed = False
        now = time.time()
        for it in items:
            if _ensure_task_summary(it):
                changed = True
            if it.get("status") == "running":
                pid = int(it.get("pid") or 0)
                if not _is_pid_alive(pid):
                    it["status"] = "done"
                    it["ended_at"] = it.get("ended_at") or now
                    changed = True
                else:
                    it["elapsed_s"] = round(max(0.0, now - float(it.get("started_at") or now)), 1)
        if changed:
            try:
                tmp = target_file.with_suffix(".tmp")
                tmp.write_text(json.dumps(items[:200], ensure_ascii=False, indent=1), encoding="utf-8")
                tmp.replace(target_file)
            except Exception:
                pass
        return items[:200]


def _kill_bg_task(task_id: str | None = None, kill_all: bool = False, chat_id: str | None = None, kill_terminal: bool = False) -> dict:
    killed: list[str] = []
    if kill_terminal:
        with _TERM_PIDS_LOCK:
            pids = list(_TERM_ACTIVE_PIDS)
        for pid in pids:
            if pid > 0:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(pid)],
                        capture_output=True,
                        timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    killed.append(f"term:{pid}")
                except Exception:
                    pass
        if not task_id and not kill_all:
            return {"ok": True, "killed": killed}
    cid = str(chat_id or "").strip()
    if not cid:
        return {"ok": True, "killed": killed}
    target_file = _chat_dir(cid) / "tasks.json"
    with _TASKS_LOCK:
        if not target_file.is_file():
            return {"ok": True, "killed": killed}
        try:
            items = json.loads(target_file.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                items = []
        except Exception:
            items = []
        now = time.time()
        for it in items:
            if not isinstance(it, dict):
                continue
            if it.get("status") != "running":
                continue
            if not kill_all and it.get("id") != task_id:
                continue
            pid = int(it.get("pid") or 0)
            if pid > 0:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(pid)],
                        capture_output=True,
                        timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except Exception:
                    pass
            it["status"] = "killed"
            it["ended_at"] = now
            it["duration_s"] = round(max(0.0, now - float(it.get("started_at") or now)), 2)
            killed.append(str(it.get("id") or ""))
        try:
            tmp = target_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(items[:200], ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(target_file)
        except Exception:
            pass
    return {"ok": True, "killed": killed}


def _clear_bg_tasks(chat_id: str | None = None) -> dict:
    cid = str(chat_id or "").strip()
    if not cid:
        return {"ok": True, "remaining": 0}
    target_file = _chat_dir(cid) / "tasks.json"
    with _TASKS_LOCK:
        if not target_file.is_file():
            return {"ok": True, "remaining": 0}
        try:
            items = json.loads(target_file.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                items = []
        except Exception:
            items = []
        kept = [it for it in items if isinstance(it, dict) and it.get("status") == "running" and _is_pid_alive(int(it.get("pid") or 0))]
        try:
            tmp = target_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(kept[:200], ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(target_file)
        except Exception:
            pass
    return {"ok": True, "remaining": len(kept)}


def _render_docx_html(path: Path) -> str:
    """Render .docx Word document into clean styled HTML pages using stdlib zipfile + ElementTree."""
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    parts: list[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return "<p><em>Empty Word document</em></p>"
        root = ET.fromstring(zf.read("word/document.xml"))
    body = root.find(f"{W}body")
    if body is None:
        return "<p><em>Empty Word document</em></p>"

    def _run_html(r_el: ET.Element) -> str:
        rpr = r_el.find(f"{W}rPr")
        bold = italic = under = False
        if rpr is not None:
            b = rpr.find(f"{W}b")
            i = rpr.find(f"{W}i")
            u = rpr.find(f"{W}u")
            bold = b is not None and b.attrib.get(f"{W}val", "1") not in ("0", "false")
            italic = i is not None and i.attrib.get(f"{W}val", "1") not in ("0", "false")
            under = u is not None and u.attrib.get(f"{W}val", "single") != "none"
        chunks: list[str] = []
        for ch in r_el:
            tag = ch.tag.split("}")[-1]
            if tag == "t" and ch.text:
                chunks.append(_html.escape(ch.text))
            elif tag == "tab":
                chunks.append("&emsp;")
            elif tag == "br":
                chunks.append("<br>")
        txt = "".join(chunks)
        if not txt:
            return ""
        if under:
            txt = f"<u>{txt}</u>"
        if italic:
            txt = f"<em>{txt}</em>"
        if bold:
            txt = f"<strong>{txt}</strong>"
        return txt

    def _para_html(p_el: ET.Element) -> str:
        ppr = p_el.find(f"{W}pPr")
        align = ""
        style_val = ""
        is_list = False
        if ppr is not None:
            jc = ppr.find(f"{W}jc")
            if jc is not None:
                v = (jc.attrib.get(f"{W}val") or "").lower()
                if v in ("center", "right", "left"):
                    align = v
                elif v in ("both", "distribute"):
                    align = "justify"
            pst = ppr.find(f"{W}pStyle")
            if pst is not None:
                style_val = (pst.attrib.get(f"{W}val") or "").lower()
            if ppr.find(f"{W}numPr") is not None:
                is_list = True
        inner = "".join(_run_html(r) for r in p_el.iter(f"{W}r"))
        if not inner.strip():
            return "<p class='docx-empty'>&nbsp;</p>"
        st_attr = f" style='text-align:{align};'" if align else ""
        if "heading1" in style_val or style_val == "title":
            return f"<h1{st_attr}>{inner}</h1>"
        if "heading2" in style_val or style_val == "subtitle":
            return f"<h2{st_attr}>{inner}</h2>"
        if "heading3" in style_val:
            return f"<h3{st_attr}>{inner}</h3>"
        if is_list:
            return f"<p class='docx-li'{st_attr}>• {inner}</p>"
        return f"<p{st_attr}>{inner}</p>"

    for child in body:
        tag = child.tag.split("}")[-1]
        if tag == "p":
            parts.append(_para_html(child))
        elif tag == "tbl":
            rows_html: list[str] = []
            for tr in child.findall(f"{W}tr"):
                cells: list[str] = []
                for tc in tr.findall(f"{W}tc"):
                    c_inner = "".join(_para_html(p) for p in tc.findall(f"{W}p"))
                    cells.append(f"<td>{c_inner}</td>")
                rows_html.append(f"<tr>{''.join(cells)}</tr>")
            parts.append(f"<table class='docx-tbl'><tbody>{''.join(rows_html)}</tbody></table>")
        if len(parts) >= 1200:
            parts.append("<p><em>…(document truncated for preview)…</em></p>")
            break
    return "\n".join(parts)


def _render_xlsx_preview(path: Path) -> dict:
    NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    sheets: list[dict] = []
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.findall(f"{NS}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{NS}t")))
        sheet_titles: list[str] = []
        if "xl/workbook.xml" in names:
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            for sh in wb.iter(f"{NS}sheet"):
                sheet_titles.append(sh.attrib.get("name") or f"Sheet {len(sheet_titles) + 1}")
        ws_files = sorted(
            [n for n in names if re.match(r"^xl/worksheets/sheet\d+\.xml$", n)],
            key=lambda s: int(re.search(r"(\d+)\.xml$", s).group(1)),
        )
        for idx, wf in enumerate(ws_files[:10]):
            wroot = ET.fromstring(zf.read(wf))
            rows: list[list[str]] = []
            for row_el in wroot.iter(f"{NS}row"):
                vals: list[str] = []
                for c in row_el.findall(f"{NS}c"):
                    t = c.attrib.get("t", "")
                    v = c.find(f"{NS}v")
                    val = ""
                    if t == "s" and v is not None and v.text and v.text.isdigit():
                        si = int(v.text)
                        val = shared[si] if si < len(shared) else ""
                    elif t == "inlineStr":
                        val = "".join(x.text or "" for x in c.iter(f"{NS}t"))
                    elif v is not None and v.text is not None:
                        val = v.text
                    vals.append(val)
                if any(x.strip() for x in vals):
                    rows.append(vals[:40])
                if len(rows) >= 250:
                    break
            title = sheet_titles[idx] if idx < len(sheet_titles) else f"Sheet {idx + 1}"
            sheets.append({"name": title, "rows": rows})
    return {"sheets": sheets}


def _render_csv_preview(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8", errors="replace")
    sample = raw[:4096]
    delim = "\t" if path.suffix.lower() == ".tsv" else ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delim = dialect.delimiter
    except Exception:
        if sample.count(";") > sample.count(","):
            delim = ";"
    rows: list[list[str]] = []
    for i, r in enumerate(csv.reader(io.StringIO(raw), delimiter=delim)):
        rows.append(r[:50])
        if i >= 350:
            break
    return {"sheets": [{"name": path.name, "rows": rows}]}


def _render_pptx_preview(path: Path) -> dict:
    A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    slides: list[dict] = []
    with zipfile.ZipFile(path, "r") as zf:
        sfiles = sorted(
            [n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)],
            key=lambda s: int(re.search(r"(\d+)\.xml$", s).group(1)),
        )
        for idx, sf in enumerate(sfiles[:60], 1):
            root = ET.fromstring(zf.read(sf))
            lines = []
            for p in root.iter(f"{A}p"):
                txt = "".join(t.text or "" for t in p.iter(f"{A}t")).strip()
                if txt:
                    lines.append(txt)
            slides.append({"num": idx, "lines": lines})
    return {"slides": slides}


def _render_zip_preview(path: Path) -> dict:
    entries: list[dict] = []
    with zipfile.ZipFile(path, "r") as zf:
        for info in zf.infolist()[:300]:
            entries.append({
                "name": info.filename,
                "is_dir": info.is_dir(),
                "size": info.file_size,
                "size_fmt": "" if info.is_dir() else _fmt_size(info.file_size),
                "comp_fmt": "" if info.is_dir() else _fmt_size(info.compress_size),
            })
    return {"entries": entries}


def _extract_pdf_text(path: Path, max_chars: int = 48_000) -> tuple[int, str, bool]:
    info = doc_vision.extract_pdf_text_and_meta(path, max_chars=max_chars)
    parts: list[str] = []
    if info["meta_line"]:
        parts.append(info["meta_line"])
    if info["text"]:
        parts.append(info["text"])
    return int(info["pages"] or 0), "\n\n".join(parts).strip(), bool(info["truncated"])


def _extract_office_text(path: Path, max_chars: int = 48_000) -> tuple[str, bool]:
    return doc_vision.extract_office_text(path, max_chars=max_chars)


def _inspect_zip(path: Path) -> str:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            lines = [f"ZIP archive ({len(infos)} entries):"]
            for inf in infos[:50]:
                lines.append(f"  {inf.filename} ({_fmt_size(inf.file_size)})")
            if len(infos) > 50:
                lines.append(f"  … and {len(infos) - 50} more entries")
            return "\n".join(lines)
    except Exception:
        return ""


def _inspect_media_ffprobe(path: Path) -> dict:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {}
    kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    try:
        pr = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,codec_name,width,height,sample_rate,channels",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=15, **kw,
        )
        if pr.returncode != 0:
            return {}
        info = json.loads(pr.stdout or "{}")
        dur = float((info.get("format") or {}).get("duration") or 0.0)
        streams = info.get("streams") or []
        v_st = next((s for s in streams if s.get("codec_type") == "video"), None)
        a_st = next((s for s in streams if s.get("codec_type") == "audio"), None)
        out = {"duration": dur}
        if v_st:
            out["width"] = v_st.get("width")
            out["height"] = v_st.get("height")
            out["vcodec"] = v_st.get("codec_name")
        if a_st:
            out["acodec"] = a_st.get("codec_name")
            out["sample_rate"] = a_st.get("sample_rate")
            out["channels"] = a_st.get("channels")
        return out
    except Exception:
        return {}


def _extract_video_frames(
    path: Path, stem_key: str, dur: float, target_dir: Path, url_prefix: str, n_frames: int = 4
) -> tuple[str, list[str], list[str]]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return "", [], []
    kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    start_s = dur * 0.05 if dur > 4 else 0.0
    end_s = dur * 0.92 if dur > 4 else max(dur, 0.1)
    if n_frames <= 1 or end_s <= start_s:
        stamps = [start_s]
    else:
        step = (end_s - start_s) / (n_frames - 1)
        stamps = [start_s + i * step for i in range(n_frames)]

    poster_name = f"{stem_key}_poster.jpg"
    target_dir.mkdir(parents=True, exist_ok=True)
    poster_path = target_dir / poster_name
    poster_url = ""
    frames_urls: list[str] = []
    ts_labels: list[str] = []

    with tempfile.TemporaryDirectory(prefix="qwen4_upvid_", ignore_cleanup_errors=True) as td:
        for idx, ts in enumerate(stamps):
            out_jpg = Path(td) / f"f{idx}.jpg"
            try:
                subprocess.run(
                    [ffmpeg, "-v", "error", "-ss", f"{ts:.2f}", "-i", str(path),
                     "-frames:v", "1", "-vf", "scale='min(768,iw)':'min(768,ih)':force_original_aspect_ratio=decrease",
                     "-q:v", "4", "-y", str(out_jpg)],
                    capture_output=True, timeout=20, **kw,
                )
            except Exception:
                continue
            if out_jpg.is_file() and out_jpg.stat().st_size > 128:
                raw_jpg = out_jpg.read_bytes()
                kf_name = poster_name if idx == 0 else f"{stem_key}_kf{idx}.jpg"
                kf_path = target_dir / kf_name
                try:
                    kf_path.write_bytes(raw_jpg)
                    kf_url = f"{url_prefix}/{urllib.parse.quote(kf_name)}"
                    if idx == 0:
                        poster_url = kf_url
                    frames_urls.append(kf_url)
                except OSError:
                    frames_urls.append("data:image/jpeg;base64," + base64.b64encode(raw_jpg).decode("ascii"))
                ts_labels.append(_fmt_duration(ts))
    return poster_url, frames_urls, ts_labels


def _handle_upload(
    raw: bytes, filename: str, mime_hint: str, chat_id: str | None = None, model: str | None = None
) -> dict:
    if not raw:
        raise ValueError("Empty file upload")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError(f"File too large ({_fmt_size(len(raw))}, max {_fmt_size(MAX_UPLOAD_BYTES)})")

    bucket = _safe_bucket(model)
    cid = _safe_chat_id(chat_id or "_unscoped")
    cdir = _chat_dir(cid, bucket, create=True)
    up_dir = cdir / "uploads"
    url_prefix = f"/local-chat-media/{urllib.parse.quote(bucket)}/{urllib.parse.quote(cid)}/uploads"

    orig_name = Path(filename or "attachment").name
    stem, ext = _safe_stem_ext(orig_name)
    h = hashlib.sha256(raw).hexdigest()[:10]
    saved_name = f"{stem}_{h}{ext}"
    up_dir.mkdir(parents=True, exist_ok=True)
    fpath = up_dir / saved_name
    if not fpath.exists():
        fpath.write_bytes(raw)

    guessed_mime = (mime_hint or "").split(";", 1)[0].strip().lower()
    if not guessed_mime or guessed_mime == "application/octet-stream":
        guessed_mime = (mimetypes.guess_type(orig_name)[0] or "application/octet-stream").lower()

    url = f"{url_prefix}/{urllib.parse.quote(saved_name)}"
    res: dict = {
        "ok": True,
        "id": h,
        "name": orig_name,
        "saved_name": saved_name,
        "path": str(fpath),
        "url": url,
        "mime": guessed_mime,
        "size": len(raw),
        "size_fmt": _fmt_size(len(raw)),
        "ext": ext,
        "kind": "file",
        "summary": f"{_fmt_size(len(raw))}",
    }

    # 1. Images
    if ext in IMAGE_EXTS or guessed_mime.startswith("image/"):
        res["kind"] = "image"
        if ext == ".svg" or guessed_mime == "image/svg+xml":
            svg_txt = raw.decode("utf-8", "replace")
            res["mime"] = "image/svg+xml"
            res["is_svg"] = True
            res["lines"] = len(svg_txt.splitlines())
            res["preview_text"] = svg_txt[:48_000]
            res["inline_text"] = svg_txt[:24_000]
            res["truncated"] = len(svg_txt) > 24_000
            res["summary"] = f"SVG · {res['lines']} lines · {_fmt_size(len(raw))}"
            return res

        # Raster image: normalize non-standard formats (TIFF/BMP/ICO) to PNG/JPEG for browser & Vision
        out_raw = raw
        out_mime = guessed_mime if guessed_mime.startswith("image/") else "image/png"
        if _HAS_PIL:
            try:
                im = _PILImage.open(io.BytesIO(raw))
                res["width"], res["height"] = im.size
                if ext in (".tiff", ".tif", ".bmp", ".ico") or max(im.size) > 2048:
                    work = im.convert("RGBA" if "A" in im.getbands() else "RGB")
                    if max(work.size) > 2048:
                        work.thumbnail((2048, 2048), _PILImage.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    if work.mode == "RGBA":
                        work.save(buf, format="PNG")
                        out_mime = "image/png"
                    else:
                        work.save(buf, format="JPEG", quality=90)
                        out_mime = "image/jpeg"
                    out_raw = buf.getvalue()
            except Exception:
                pass
        res["data_url"] = f"data:{out_mime};base64," + base64.b64encode(out_raw).decode("ascii")
        dim = f"{res['width']}×{res['height']} · " if res.get("width") else ""
        res["summary"] = f"{dim}{_fmt_size(len(raw))}"
        return res

    # 2. Video
    if ext in VIDEO_EXTS or guessed_mime.startswith("video/"):
        res["kind"] = "video"
        meta = _inspect_media_ffprobe(fpath)
        dur = float(meta.get("duration") or 0.0)
        res["duration"] = dur
        res["duration_fmt"] = _fmt_duration(dur)
        if meta.get("width"):
            res["width"] = meta["width"]
            res["height"] = meta["height"]
        if meta.get("vcodec"):
            res["codec"] = meta["vcodec"]
        poster_url, frames_urls, ts_labels = _extract_video_frames(fpath, f"{stem}_{h}", dur, up_dir, url_prefix, n_frames=4)
        res["poster_url"] = poster_url
        res["keyframes"] = frames_urls
        res["keyframe_ts"] = ts_labels
        dim = f"{res['width']}×{res['height']} · " if res.get("width") else ""
        res["summary"] = f"{dim}{res['duration_fmt']} · {_fmt_size(len(raw))}"
        return res

    # 3. Audio
    if ext in AUDIO_EXTS or guessed_mime.startswith("audio/"):
        res["kind"] = "audio"
        meta = _inspect_media_ffprobe(fpath)
        dur = float(meta.get("duration") or 0.0)
        res["duration"] = dur
        res["duration_fmt"] = _fmt_duration(dur)
        if meta.get("acodec"):
            res["codec"] = meta["acodec"]
        if meta.get("sample_rate"):
            res["sample_rate"] = meta["sample_rate"]
        res["summary"] = f"{res['duration_fmt']} · {_fmt_size(len(raw))}"
        return res

    # 4. PDF (text + metadata + pypdfium2 visual page renders for Vision)
    if ext in PDF_EXTS or guessed_mime == "application/pdf":
        res["kind"] = "pdf"
        info = doc_vision.extract_pdf_text_and_meta(fpath, max_chars=48_000)
        pages = int(info["pages"] or 0)
        garbled = bool(info["garbled"])
        garbled_reason = str(info["garbled_reason"] or "")

        # Render pages for Vision: all pages for 1-4 page PDFs, first 3 pages for 5+ page docs
        visual_pages: list[str] = []
        visual_labels: list[str] = []
        render_cap = pages if (0 < pages <= 4) else 3
        try:
            total_r, rendered = doc_vision.render_pdf_pages(
                fpath,
                list(range(1, render_cap + 1)),
                max_side=1024,
                prefer_png=True,
                max_pages=4,
            )
            if total_r > 0 and pages <= 0:
                pages = total_r
            for item in rendered:
                pno = item["page"]
                out_name = f"{stem}_{h}_p{pno}{item['ext']}"
                out_path = up_dir / out_name
                try:
                    if not out_path.exists():
                        out_path.write_bytes(item["bytes"])
                    visual_pages.append(f"{url_prefix}/{urllib.parse.quote(out_name)}")
                except OSError:
                    visual_pages.append(
                        f"data:{item['mime']};base64," + base64.b64encode(item["bytes"]).decode("ascii")
                    )
                sw, sh = item["size"]
                visual_labels.append(f"Page {pno}/{pages} ({sw}x{sh})")
        except Exception as exc:
            log.warning("PDF_RENDER_ERR %s: %s", fpath.name, exc)

        inline_parts: list[str] = []
        if info["meta_line"]:
            inline_parts.append(info["meta_line"])
        if garbled:
            if visual_pages:
                inline_parts.append(
                    f"[WARNING: PDF text layer is unreliable ({garbled_reason}). "
                    "Rely primarily on the rendered page image(s) attached above! "
                    "For tiny stamps, tolerances, or fine dimensions, call read_file(path=..., page=N, region=[x1,y1,x2,y2]) to zoom in at high DPI.]"
                )
            else:
                inline_parts.append(f"[WARNING: PDF text layer may be unreliable ({garbled_reason}).]")
        raw_txt = str(info["text"] or "")
        if raw_txt:
            # Avoid flooding context with 24KB of mojibake when clean visual page images are attached
            if garbled and visual_pages and len(raw_txt) > 1500:
                inline_parts.append(raw_txt[:1500] + "\n…[garbled text snippet capped; inspect rendered page images]")
            else:
                inline_parts.append(raw_txt)
        full_inline = "\n\n".join(inline_parts).strip()

        res["pages"] = pages
        res["pdf_meta"] = info["metadata"]
        res["garbled_text"] = garbled
        res["garbled_reason"] = garbled_reason
        res["preview_text"] = (
            (info["meta_line"] + "\n\n" if info["meta_line"] else "") + raw_txt
        ).strip()
        res["inline_text"] = full_inline[:24_000]
        res["truncated"] = bool(info["truncated"]) or (len(full_inline) > 24_000)
        if visual_pages:
            res["visual_pages"] = visual_pages
            res["visual_labels"] = visual_labels
            res["visual_total"] = pages
            res["poster_url"] = visual_pages[0]
        pg = f"{pages} p. · " if pages else ""
        vis_tag = f"{len(visual_pages)} img · " if visual_pages else ""
        res["summary"] = f"PDF · {pg}{vis_tag}{_fmt_size(len(raw))}"
        return res

    # 5. Office / eBook documents (zero-dep XML text + embedded raster images for Vision)
    if ext in OFFICE_EXTS:
        res["kind"] = "office"
        txt, trunc = doc_vision.extract_office_text(fpath, max_chars=48_000)
        img_info = doc_vision.extract_office_images(fpath, max_images=4, max_side=1024)
        visual_pages = []
        visual_labels = []
        for item in img_info["images"]:
            idx = item["index"]
            out_name = f"{stem}_{h}_docimg{idx}{item['ext']}"
            out_path = up_dir / out_name
            try:
                if not out_path.exists():
                    out_path.write_bytes(item["bytes"])
                visual_pages.append(f"{url_prefix}/{urllib.parse.quote(out_name)}")
            except OSError:
                visual_pages.append(
                    f"data:{item['mime']};base64," + base64.b64encode(item["bytes"]).decode("ascii")
                )
            ow, oh = item["orig_size"]
            visual_labels.append(f"#{idx} {item['label']} ({ow}x{oh})")

        res["preview_text"] = txt
        res["inline_text"] = txt[:24_000]
        res["truncated"] = trunc or (len(txt) > 24_000)
        if visual_pages:
            res["visual_pages"] = visual_pages
            res["visual_labels"] = visual_labels
            res["visual_total"] = int(img_info["total"] or len(visual_pages))
            res["poster_url"] = visual_pages[0]
        vis_tag = f"{img_info['total']} img · " if img_info["total"] else ""
        res["summary"] = f"{ext.lstrip('.').upper()} · {vis_tag}{_fmt_size(len(raw))}"
        return res

    # 6. 3D Models
    if ext in MODEL3D_EXTS:
        res["kind"] = "model3d"
        res["summary"] = f"3D {ext.lstrip('.').upper()} · {_fmt_size(len(raw))}"
        return res

    # 7. Archives
    if ext in ARCHIVE_EXTS:
        res["kind"] = "archive"
        if ext == ".zip":
            listing = _inspect_zip(fpath)
            res["preview_text"] = listing
            res["inline_text"] = listing
        res["summary"] = f"{ext.lstrip('.').upper()} · {_fmt_size(len(raw))}"
        return res

    # 8. Text / Code (known extension OR heuristic UTF-8 detection without NUL bytes)
    is_text = (
        ext in TEXT_EXTS
        or orig_name.lower() in TEXT_NAMES
        or guessed_mime.startswith("text/")
        or guessed_mime in ("application/json", "application/xml", "application/javascript", "application/x-javascript")
    )
    if not is_text and len(raw) <= 2 * 1024 * 1024 and b"\x00" not in raw[:8192]:
        try:
            raw[:8192].decode("utf-8")
            is_text = True
        except UnicodeDecodeError:
            is_text = False

    if is_text:
        text = raw.decode("utf-8", "replace")
        lines = len(text.splitlines())
        res["kind"] = "text"
        res["lines"] = lines
        res["preview_text"] = text[:48_000]
        res["inline_text"] = text[:24_000] if len(text) <= 24_000 else text[:4_000]
        res["truncated"] = len(text) > 24_000
        res["summary"] = f"{lines} lines · {_fmt_size(len(raw))}"
        return res

    return res


def _encode_image_for_vision(fpath: Path) -> str | None:
    """Read local image file and return a Vision-safe data:image/...;base64 URL (normalizes TIFF/BMP/ICO & oversized)."""
    try:
        raw = fpath.read_bytes()
    except OSError:
        return None
    if not raw or len(raw) > 25_000_000:
        return None
    ext = fpath.suffix.lower()
    mime = (mimetypes.guess_type(fpath.name)[0] or "image/png").lower()
    out_raw = raw
    out_mime = mime if mime.startswith("image/") else "image/png"
    if _HAS_PIL:
        try:
            im = _PILImage.open(io.BytesIO(raw))
            if ext in (".tiff", ".tif", ".bmp", ".ico") or max(im.size) > 2048:
                work = im.convert("RGBA" if "A" in im.getbands() else "RGB")
                if max(work.size) > 2048:
                    work.thumbnail((2048, 2048), _PILImage.Resampling.LANCZOS)
                buf = io.BytesIO()
                if work.mode == "RGBA":
                    work.save(buf, format="PNG")
                    out_mime = "image/png"
                else:
                    work.save(buf, format="JPEG", quality=90)
                    out_mime = "image/jpeg"
                out_raw = buf.getvalue()
        except Exception:
            pass
    return f"data:{out_mime};base64," + base64.b64encode(out_raw).decode("ascii")


def _prepare_upstream_messages(req_j: dict, chat_id: str | None = None, model: str | None = None) -> bool:
    """Resolve /local-chat-media/ image URLs into Vision base64 and ensure any raw base64 images are persisted inside the chat's uploads/ folder."""
    msgs = req_j.get("messages")
    if not isinstance(msgs, list):
        return False
    is_mcp = bool(req_j.get("strata_mcp"))
    bucket = _safe_bucket(model)
    cid = _safe_chat_id(chat_id or "_unscoped")
    modified = False
    for msg in msgs:
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        saved_paths: list[str] = []
        text_part = None
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text" and text_part is None:
                text_part = part
            elif part.get("type") == "image_url":
                img_obj = part.get("image_url")
                if not isinstance(img_obj, dict):
                    continue
                url = str(img_obj.get("url") or "")
                # Case A: Local disk URL (/local-chat-media/... or /local-upload/...) -> inline base64 for PolyStrata Vision
                if url.startswith("/local-chat-media/") or url.startswith("/local-upload/"):
                    fp = _resolve_local_media_url(url)
                    if fp is not None:
                        durl = _encode_image_for_vision(fp)
                        if durl:
                            img_obj["url"] = durl
                            modified = True
                            # Skip adding synthetic PDF/Office render thumbnails as separate disk image hints;
                            # the model already receives the original PDF/Office path for high-DPI region zoom.
                            if is_mcp and not re.search(r"_(?:p|docimg)\d+\.(?:png|jpg|jpeg)$", fp.name, re.I):
                                saved_paths.append(str(fp))
                    continue
                # Case B: Raw data:image/...;base64 -> persist deterministically inside chat's uploads/ folder for MCP tools
                if is_mcp and url.startswith("data:image/"):
                    up_dir = _chat_dir(cid, bucket, create=True) / "uploads"
                    url_prefix = f"/local-chat-media/{urllib.parse.quote(bucket)}/{urllib.parse.quote(cid)}/uploads"
                    saved = _save_data_image_to_dir(url, up_dir, url_prefix, prefix="ref")
                    if saved:
                        saved_paths.append(str(saved[1]))
        if is_mcp and saved_paths:
            note = "[Reference image(s) saved on disk for tools / side-by-side comparison: " + ", ".join(saved_paths) + "]"
            if text_part is not None:
                cur_t = str(text_part.get("text") or "")
                if "[Reference image(s) saved on disk" not in cur_t and "[Attached image file path(s) on disk:" not in cur_t:
                    text_part["text"] = (cur_t + "\n" + note).strip()
                    modified = True
            else:
                content.append({"type": "text", "text": note})
                modified = True
    return modified

ENGINE_CONFIGS = {
    "blender3d": TERM_DIR / "strata-qwen4-blender3d.json",
    "coding": TERM_DIR / "strata-qwen4-coding.json",
}


class _WinProcessJob:
    """Win32 Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE.

    Ensures that if PolyStudio (polystrata_app.py / chat_server.py) is forcefully killed
    via Windows 11 taskbar 'End task' or Task Manager (TerminateProcess), the OS kernel immediately
    terminates the entire managed engine process tree (server.py -> strata-poly.exe, strata-vision.exe,
    and child MCP servers), releasing all VRAM and RAM.
    """

    def __init__(self) -> None:
        self._handle: int = 0
        if sys.platform != "win32":
            return
        try:
            from ctypes import wintypes as wt

            class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wt.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wt.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wt.DWORD),
                    ("SchedulingClass", wt.DWORD),
                ]

            class _IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
            k32.CreateJobObjectW.restype = wt.HANDLE
            k32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
            k32.SetInformationJobObject.restype = wt.BOOL
            k32.CloseHandle.argtypes = [wt.HANDLE]
            k32.CloseHandle.restype = wt.BOOL

            h_job = k32.CreateJobObjectW(None, None)
            if not h_job:
                log.warning("ENGINE_JOB_CREATE_FAIL err=%s", ctypes.get_last_error())
                return

            JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
            JobObjectExtendedLimitInformation = 9

            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = (
                JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK
            )
            ok = k32.SetInformationJobObject(
                h_job,
                JobObjectExtendedLimitInformation,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                err = ctypes.get_last_error()
                k32.CloseHandle(h_job)
                log.warning("ENGINE_JOB_CONFIG_FAIL err=%s", err)
                return
            self._handle = int(h_job)
        except Exception as exc:
            log.warning("ENGINE_JOB_INIT_ERR: %s", exc)
            self._handle = 0

    def assign(self, proc: subprocess.Popen) -> bool:
        if not self._handle or sys.platform != "win32":
            return False
        try:
            from ctypes import wintypes as wt

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
            k32.AssignProcessToJobObject.restype = wt.BOOL
            k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
            k32.OpenProcess.restype = wt.HANDLE
            k32.CloseHandle.argtypes = [wt.HANDLE]
            k32.CloseHandle.restype = wt.BOOL

            raw_h = getattr(proc, "_handle", None)
            h_proc = int(raw_h) if raw_h is not None else 0
            owned_h = False
            if not h_proc:
                PROCESS_SET_QUOTA = 0x0100
                PROCESS_TERMINATE = 0x0001
                h_proc = int(k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, int(proc.pid)) or 0)
                owned_h = bool(h_proc)
            if not h_proc:
                return False
            try:
                ok = bool(k32.AssignProcessToJobObject(wt.HANDLE(self._handle), wt.HANDLE(h_proc)))
                if not ok:
                    log.warning("ENGINE_JOB_ASSIGN_FAIL pid=%s err=%s", proc.pid, ctypes.get_last_error())
                return ok
            finally:
                if owned_h:
                    k32.CloseHandle(wt.HANDLE(h_proc))
        except Exception as exc:
            log.warning("ENGINE_JOB_ASSIGN_ERR pid=%s: %s", getattr(proc, "pid", None), exc)
            return False

    def close(self) -> None:
        h = self._handle
        self._handle = 0
        if not h or sys.platform != "win32":
            return
        try:
            from ctypes import wintypes as wt

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CloseHandle.argtypes = [wt.HANDLE]
            k32.CloseHandle.restype = wt.BOOL
            k32.CloseHandle(wt.HANDLE(h))
        except Exception:
            pass


class EngineManager:
    """Manages auto-starting, switching, and cleanly stopping PolyStrata from the UI."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self._job: _WinProcessJob | None = None
        self.mode: str | None = None
        self.starting: bool = False
        self.last_error: str = ""

    @staticmethod
    def is_blender_running() -> bool:
        try:
            out = subprocess.check_output(
                ["tasklist", "/FI", "IMAGENAME eq blender.exe", "/NH"],
                text=True, encoding="utf-8", errors="replace", timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return "blender.exe" in out.lower()
        except Exception:
            return False

    def is_upstream_ready(self, host: str = "127.0.0.1", port: int = 8080) -> bool:
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=1.5) as r:
                d = json.loads(r.read().decode("utf-8"))
                return bool(d.get("status") in ("ok", "ready") or d.get("ready") or d.get("model_loaded"))
        except Exception:
            return False

    def start(self, mode: str = "auto", host: str = "127.0.0.1", port: int = 8080) -> dict:
        with self._lock:
            setup_st = pc_config.validate_setup_state()
            if not setup_st.get("ready"):
                return {
                    "ok": False,
                    "status": "setup_required",
                    "error": "Требуется настройка ПК и путей к 3 файлам модели Qwen4.",
                    "error_en": "PC setup and 3 Qwen4 model file paths are required.",
                    "setup": setup_st,
                }
            if mode == "auto":
                mode = "blender3d" if self.is_blender_running() else "coding"
            if mode not in ENGINE_CONFIGS:
                return {"ok": False, "error": f"Unknown mode: {mode}"}

            if self.is_upstream_ready(host, port):
                if self.proc is None or self.mode == mode:
                    self.mode = self.mode or mode
                    return {"ok": True, "status": "ready", "mode": self.mode}
                self._stop_locked(host, port)

            if self.proc is not None and self.proc.poll() is None:
                if self.mode == mode:
                    return {"ok": True, "status": "starting", "mode": mode}
                self._stop_locked(host, port)

            cfg = ENGINE_CONFIGS[mode]
            if not cfg.is_file():
                return {"ok": False, "error": f"Config not found: {cfg}"}

            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            self.last_error = ""
            self.starting = True
            self.mode = mode
            log.info("ENGINE_AUTOSTART mode=%s cfg=%s", mode, cfg.name)
            job = _WinProcessJob()
            try:
                self.proc = subprocess.Popen(
                    [str(VENV_PY), str(POLY_SERVER), "--engine", "strata", "--config", str(cfg), "--port", str(port)],
                    cwd=str(TERM_DIR),
                    env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception as exc:
                job.close()
                self.starting = False
                self.last_error = str(exc)
                log.error("ENGINE_START_FAIL: %s", exc)
                return {"ok": False, "error": str(exc)}
            if job.assign(self.proc):
                self._job = job
                log.info("ENGINE_JOB_BOUND mode=%s pid=%s", mode, self.proc.pid)
            else:
                job.close()
                self._job = None
            return {"ok": True, "status": "starting", "mode": mode}

    def restart(self, mode: str | None = None, host: str = "127.0.0.1", port: int = 8080) -> dict:
        with self._lock:
            target_mode = mode or self.mode or "auto"
            self._stop_locked(host, port)
        time.sleep(0.35)
        return self.start(target_mode, host, port)

    def _stop_locked(self, host: str = "127.0.0.1", port: int = 8080) -> None:
        if self.proc is None and self._job is None:
            return
        if self.proc is not None:
            log.info("ENGINE_STOP mode=%s pid=%s", self.mode, self.proc.pid)
            try:
                req = urllib.request.Request(
                    f"http://{host}:{port}/unload",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=6).read()
            except Exception:
                pass
            if self.proc.poll() is None:
                try:
                    self.proc.terminate()
                    self.proc.wait(timeout=8)
                except Exception:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
            self.proc = None
        if self._job is not None:
            # Closing the KILL_ON_JOB_CLOSE handle guarantees zero orphaned strata-poly.exe / vision / MCP procs.
            self._job.close()
            self._job = None
        self.starting = False

    def stop(self, host: str = "127.0.0.1", port: int = 8080) -> dict:
        with self._lock:
            self._stop_locked(host, port)
            return {"ok": True, "status": "stopped"}

    def status(self, host: str = "127.0.0.1", port: int = 8080) -> dict:
        ready = self.is_upstream_ready(host, port)
        alive = self.proc is not None and self.proc.poll() is None
        if ready:
            self.starting = False
        elif not alive and self.starting:
            self.starting = False
            self.last_error = "PolyStrata exited before becoming ready (check terminal/strata-qwen4-*.log)."
        return {
            "ready": ready,
            "starting": self.starting and alive,
            "managed": alive,
            "mode": self.mode or ("blender3d" if self.is_blender_running() else "coding"),
            "blender_open": self.is_blender_running(),
            "error": self.last_error,
        }


_POLL_UPSTREAM_PATHS = frozenset({"/metrics", "/api/models", "/mcp", "/health"})
_SSE_MAX_LINE_BYTES = 2 * 1024 * 1024  # 2 MiB safety cap per SSE line
_upstream_poll_lock = threading.Lock()
_upstream_offline_since: float = 0.0
_upstream_offline_suppressed: int = 0


def _note_upstream_poll_online() -> None:
    global _upstream_offline_since, _upstream_offline_suppressed
    with _upstream_poll_lock:
        if _upstream_offline_since > 0.0:
            elapsed = time.monotonic() - _upstream_offline_since
            sup = _upstream_offline_suppressed
            _upstream_offline_since = 0.0
            _upstream_offline_suppressed = 0
            if sup > 0:
                log.info("UPSTREAM_ONLINE recovered after %.1fs (%d silent poll retries)", elapsed, sup)


def _log_upstream_error(method: str, full_path: str, exc: Exception) -> None:
    global _upstream_offline_since, _upstream_offline_suppressed
    clean_path = full_path.split("?", 1)[0]
    if method == "GET" and clean_path in _POLL_UPSTREAM_PATHS:
        with _upstream_poll_lock:
            if _upstream_offline_since == 0.0:
                _upstream_offline_since = time.monotonic()
                _upstream_offline_suppressed = 0
                state_lbl = (
                    "starting"
                    if ENGINE_MGR.starting
                    else ("managed" if ENGINE_MGR.proc is not None else "offline")
                )
                log.info(
                    "UPSTREAM_WAIT %s (%s): %s (suppressing repeated poll errors until online)",
                    clean_path,
                    state_lbl,
                    exc,
                )
            else:
                _upstream_offline_suppressed += 1
        return
    log.error("UPSTREAM_ERR %s %s: %s", method, full_path, exc)


def _inspect_sse_line(raw_ln: bytes, window_ctrl_handler=None) -> None:
    """Inspect one complete SSE line (without trailing LF) for MCP/usage/error logging and taskbar flash."""
    ln = raw_ln.rstrip(b"\r")
    if not ln.startswith(b"data: "):
        return
    if not any(k in ln for k in (b"strata_mcp", b'"usage"', b'"error"')):
        return
    try:
        ev = json.loads(ln[6:].decode("utf-8", "replace"))
        if not isinstance(ev, dict):
            return
        if "strata_mcp" in ev and isinstance(ev["strata_mcp"], dict):
            m = ev["strata_mcp"]
            if m.get("event") == "approval_required" and callable(window_ctrl_handler):
                try:
                    window_ctrl_handler("flash", {})
                except Exception:
                    pass
            if m.get("event") != "args":
                log.info(
                    "MCP %s id=%s tool=%s ok=%s ms=%s chars=%s",
                    m.get("event"),
                    m.get("id"),
                    m.get("tool") or m.get("name"),
                    m.get("ok"),
                    m.get("ms"),
                    m.get("chars"),
                )
        if "usage" in ev and ev["usage"]:
            log.info("CHAT_USAGE %s", ev["usage"])
        if "error" in ev:
            log.error("SSE_ERROR %s", ev["error"])
    except Exception:
        pass


ENGINE_MGR = EngineManager()

log = logging.getLogger("webchat")
log.setLevel(logging.INFO)
if not log.handlers:
    _fh = RotatingFileHandler(LOG_FILE, maxBytes=2 * 1024 * 1024, backupCount=1, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(_fh)

PROXY_PREFIXES = (
    "/v1/",
    "/api/",
    "/tool-media/",
    "/health",
    "/status",
    "/metrics",
    "/config",
    "/settings",
    "/mcp",
    "/load",
    "/unload",
    "/props",
    "/slots",
)


def is_proxy_path(path: str) -> bool:
    clean = path.split("?", 1)[0]
    for p in PROXY_PREFIXES:
        if p.endswith("/"):
            if clean.startswith(p):
                return True
        elif clean == p or clean.startswith(p + "/"):
            return True
    return False


def _build_pace_compaction_meta(req_j: dict, chat_id: str | None, model: str | None, project_path_hdr: str | None = None) -> dict:
    """Build deterministic PACE v2 metadata for server.py (transcript paths, running tasks, user requests, files)."""
    cid = str(chat_id or "").strip()
    bucket = _safe_bucket(model)
    meta: dict = {
        "chat_id": cid,
        "policy": str(req_j.get("strata_compact_policy") or "auto").strip().lower(),
        "access_mode": str(req_j.get("strata_access_mode") or "").strip().lower(),
        "access_scope": str(req_j.get("strata_access_scope") or "").strip().lower(),
        "engine_mode": ENGINE_MGR.mode or ("blender3d" if ENGINE_MGR.is_blender_running() else "coding"),
        "active_bg_tasks": [],
        "user_requests": [],
        "active_files": [],
        "web_sources": [],
        "project_path": str(project_path_hdr or "").strip(),
    }
    if cid:
        cdir = _chat_dir(cid, bucket, create=True)
        meta["chat_dir"] = str(cdir)
        meta["transcript_path"] = str(cdir / "transcript.jsonl")
        meta["transcript_full_path"] = str(cdir / "transcript_full.jsonl")
        meta["spills_dir"] = str(cdir / "tool_spills")
        meta["uploads_dir"] = str(cdir / "uploads")
        # STRICTLY running background tasks only
        meta["active_bg_tasks"] = [
            {
                "id": t.get("id"),
                "summary": t.get("summary") or str(t.get("command") or "")[:60],
                "pid": t.get("pid"),
                "elapsed_s": t.get("elapsed_s"),
                "status": "running",
            }
            for t in _list_bg_tasks(cid)
            if isinstance(t, dict) and str(t.get("status") or "").strip().lower() == "running"
        ]
        # Pull full user-request history & active files from persisted chat.json so Request #1 stays pinned forever
        cfile = cdir / "chat.json"
        if cfile.is_file():
            try:
                cdata = json.loads(cfile.read_text(encoding="utf-8"))
                if isinstance(cdata, dict):
                    pid = cdata.get("projectId")
                    if pid:
                        for pr in _load_projects():
                            if str(pr.get("id")) == str(pid) and pr.get("path"):
                                meta["project_path"] = str(pr["path"])
                                break
                    ureqs: list[str] = []
                    afiles: list[str] = []
                    wsources: list[str] = []
                    seen_f: set[str] = set()
                    seen_w: set[str] = set()
                    for m in (cdata.get("messages") or []):
                        if not isinstance(m, dict):
                            continue
                        if m.get("role") == "user":
                            utxt = str(m.get("content") or "").strip()
                            if utxt and not utxt.startswith("<CONTEXT_SUMMARY>"):
                                ureqs.append(utxt[:4000])
                            for att in (m.get("attachments") or []):
                                if isinstance(att, dict) and att.get("path"):
                                    p_s = str(att["path"])
                                    p_norm = p_s.replace("\\", "/").lower()
                                    if p_s.lower() not in seen_f and "/tool_spills/" not in p_norm:
                                        seen_f.add(p_s.lower())
                                        afiles.append(p_s)
                        elif m.get("role") == "assistant":
                            for blk in (m.get("blocks") or []):
                                if not isinstance(blk, dict):
                                    continue
                                btype = blk.get("type")
                                if btype == "steer":
                                    st_txt = str(blk.get("text") or "").strip()
                                    if st_txt:
                                        ureqs.append(f"[Mid-turn note]: {st_txt[:1600]}")
                                    continue
                                args = None
                                if btype == "mcp" and isinstance(blk.get("ev"), dict):
                                    args = blk["ev"].get("arguments")
                                elif btype == "tool":
                                    args = blk.get("arguments")
                                if isinstance(args, dict):
                                    for k in ("path", "file_path", "filepath", "target_file"):
                                        pv = args.get(k)
                                        if isinstance(pv, str) and pv.strip():
                                            pv_s = pv.strip()
                                            pv_norm = pv_s.replace("\\", "/").lower()
                                            if pv_s.lower() not in seen_f and "/tool_spills/" not in pv_norm:
                                                seen_f.add(pv_s.lower())
                                                afiles.append(pv_s)
                                    uv = args.get("url")
                                    if isinstance(uv, str) and uv.strip().startswith(("http://", "https://")):
                                        u_clean = uv.strip()
                                        if u_clean.lower() not in seen_w:
                                            seen_w.add(u_clean.lower())
                                            wsources.append(u_clean)
                    # Also include any existing readable spill files in tool_spills/ (newest first)
                    ordered_ws = list(reversed(wsources))
                    sdir = cdir / "tool_spills"
                    if sdir.is_dir():
                        try:
                            spill_fps = sorted(sdir.glob("*.txt"), key=lambda fp: fp.stat().st_mtime, reverse=True)
                            for fp in spill_fps[:8]:
                                sp_str = str(fp)
                                if sp_str.lower() not in seen_w:
                                    seen_w.add(sp_str.lower())
                                    ordered_ws.append(sp_str)
                        except OSError:
                            pass
                    meta["user_requests"] = ureqs
                    meta["active_files"] = list(reversed(afiles))[:30]
                    meta["web_sources"] = ordered_ws[:15]
            except Exception:
                pass
    return meta


class ChatProxyHandler(BaseHTTPRequestHandler):
    upstream_host = "127.0.0.1"
    upstream_port = 8080
    window_ctrl_handler = None

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        # Keep console clean; only log errors or non-polling calls
        msg = fmt % args
        if any(k in msg for k in ("/metrics", "/status", "/v1/telemetry", "/health", "/v1/count_tokens")):
            return
        sys.stderr.write(f"[webchat] {self.address_string()} - {msg}\n")

    def _send_bytes(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _proxy(self, method: str) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length > 0 else None

        fwd_headers = {}
        for k in ("Content-Type", "Accept", "Authorization", "x-api-key"):
            v = self.headers.get(k)
            if v is not None:
                fwd_headers[k] = v
        if body is not None:
            fwd_headers["Content-Length"] = str(len(body))
        # Deliberately omit Origin/Referer so PolyStrata treats this local proxy
        # identically to local CLI tools (no foreign-page CORS block).
        fwd_headers["Host"] = f"{self.upstream_host}:{self.upstream_port}"

        conn = http.client.HTTPConnection(self.upstream_host, self.upstream_port, timeout=3600)
        is_chat = self.path.split("?", 1)[0] == "/v1/chat/completions" and method == "POST"
        is_steer = self.path.split("?", 1)[0] == "/v1/steer" and method == "POST"
        req_chat_id = self.headers.get("X-Chat-Id")
        req_model_dir = self.headers.get("X-Model-Dir")
        if (is_chat or is_steer) and req_chat_id:
            _set_active_chat_id(req_chat_id, req_model_dir)
        if is_chat and body:
            try:
                req_j = json.loads(body.decode("utf-8", "replace"))
                changed_body = _prepare_upstream_messages(req_j, chat_id=req_chat_id, model=req_model_dir)
                # Inject PACE v2 compaction & transcript metadata for PolyStudio requests
                if isinstance(req_j, dict):
                    st_tools = req_j.get("strata_tools")
                    if isinstance(st_tools, dict) and isinstance(st_tools.get("mcp"), list) and st_tools["mcp"]:
                        _ensure_runtime_mcps(st_tools["mcp"], self.upstream_host, self.upstream_port)
                if isinstance(req_j, dict) and ("strata_compaction" not in req_j):
                    proj_hdr = urllib.parse.unquote(self.headers.get("X-Project-Path") or "")
                    req_j["strata_compaction"] = _build_pace_compaction_meta(req_j, req_chat_id, req_model_dir, project_path_hdr=proj_hdr)
                    if req_j.get("strata_ui_lang"):
                        req_j["strata_compaction"]["ui_lang"] = str(req_j["strata_ui_lang"])
                    changed_body = True
                if changed_body:
                    body = json.dumps(req_j, ensure_ascii=False).encode("utf-8")
                    fwd_headers["Content-Length"] = str(len(body))
                n_msgs = len(req_j.get("messages") or [])
                log.info("CHAT_REQ model=%s msgs=%d effort=%s max_tokens=%s budget=%s mcp=%s compact_only=%s",
                         req_j.get("model"), n_msgs, req_j.get("reasoning_effort"),
                         req_j.get("max_tokens"), req_j.get("reasoning_budget_tokens"),
                         req_j.get("strata_mcp"), bool(req_j.get("strata_compact_only")))
            except Exception:
                pass
        elif is_steer and body:
            try:
                sj = json.loads(body.decode("utf-8", "replace"))
                if sj.get("action", "enqueue") == "enqueue" and isinstance(sj.get("content"), list):
                    wrap = {"strata_mcp": True, "messages": [{"role": "user", "content": sj["content"]}]}
                    if _prepare_upstream_messages(wrap, chat_id=req_chat_id, model=req_model_dir):
                        sj["content"] = wrap["messages"][0]["content"]
                        body = json.dumps(sj, ensure_ascii=False).encode("utf-8")
                        fwd_headers["Content-Length"] = str(len(body))
                log.info("STEER %s id=%s", sj.get("action", "enqueue"), sj.get("id"))
            except Exception:
                pass
        elif self.path.split("?", 1)[0] == "/v1/compact-policy" and method == "POST" and body:
            try:
                pj = json.loads(body.decode("utf-8", "replace"))
                log.info("COMPACT_POLICY policy=%s chat_id=%s", pj.get("policy"), pj.get("chat_id"))
            except Exception:
                pass
        elif self.path.split("?", 1)[0] in ("/v1/access-mode", "/v1/access-approve") and method == "POST" and body:
            try:
                aj = json.loads(body.decode("utf-8", "replace"))
                log.info("ACCESS %s %s", self.path.split("?", 1)[0], json.dumps(aj, ensure_ascii=False)[:240])
            except Exception:
                pass
        elif method == "POST" and self.path.split("?", 1)[0] != "/v1/count_tokens":
            log.info("POST %s (%d bytes)", self.path, len(body) if body else 0)

        try:
            conn.request(method, self.path, body=body, headers=fwd_headers)
            resp = conn.getresponse()
        except Exception as exc:
            _log_upstream_error(method, self.path, exc)
            err = json.dumps({
                "error": {
                    "type": "upstream_unreachable",
                    "message": f"PolyStrata engine at http://{self.upstream_host}:{self.upstream_port} is offline ({exc}). Click Start in the top bar or configure YourPC first."
                }
            }).encode("utf-8")
            self._send_bytes(502, err, "application/json; charset=utf-8")
            conn.close()
            return

        _note_upstream_poll_online()
        ctype = resp.getheader("Content-Type", "application/octet-stream")
        is_sse = "text/event-stream" in ctype.lower()

        try:
            if is_sse:
                self.send_response(resp.status, resp.reason)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                sse_buf = bytearray()
                sse_drop_until_nl = False
                win_cb = getattr(self.__class__, "window_ctrl_handler", None)
                while True:
                    chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(256)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    if is_chat:
                        if sse_drop_until_nl:
                            nl_pos = chunk.find(b"\n")
                            if nl_pos == -1:
                                continue
                            chunk = chunk[nl_pos + 1:]
                            sse_drop_until_nl = False
                            if not chunk:
                                continue
                        sse_buf.extend(chunk)
                        if b"\n" in sse_buf:
                            lines = bytes(sse_buf).split(b"\n")
                            tail = lines.pop()
                            sse_buf.clear()
                            if len(tail) > _SSE_MAX_LINE_BYTES:
                                sse_drop_until_nl = True
                            else:
                                sse_buf.extend(tail)
                            for raw_ln in lines:
                                _inspect_sse_line(raw_ln, win_cb)
                        elif len(sse_buf) > _SSE_MAX_LINE_BYTES:
                            sse_buf.clear()
                            sse_drop_until_nl = True
                if is_chat and sse_buf and not sse_drop_until_nl:
                    _inspect_sse_line(bytes(sse_buf), win_cb)
            else:
                data = resp.read()
                if resp.status >= 400:
                    log.warning("HTTP_%d %s %s: %s", resp.status, method, self.path, data[:400].decode("utf-8", "replace"))
                self.send_response(resp.status, resp.reason)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            log.info("CLIENT_ABORT %s %s", method, self.path)
        finally:
            conn.close()

    def do_GET(self) -> None:
        clean = self.path.split("?", 1)[0]
        if clean in ("/", "/index.html"):
            if not INDEX_HTML.is_file():
                self._send_bytes(404, b"index.html not found", "text/plain; charset=utf-8")
                return
            self._send_bytes(200, INDEX_HTML.read_bytes(), "text/html; charset=utf-8")
            return
        if clean.startswith("/assets/"):
            rel = urllib.parse.unquote(clean[len("/assets/"):])
            if not rel or "/" in rel or "\\" in rel or rel in (".", ".."):
                self._send_bytes(400, b"Invalid asset", "text/plain; charset=utf-8")
                return
            ap = (ASSETS_DIR / rel).resolve()
            try:
                ap.relative_to(ASSETS_DIR.resolve())
            except ValueError:
                self._send_bytes(403, b"Forbidden", "text/plain; charset=utf-8")
                return
            if not ap.is_file():
                self._send_bytes(404, b"Asset not found", "text/plain; charset=utf-8")
                return
            ctype = mimetypes.guess_type(ap.name)[0] or "application/octet-stream"
            if ap.suffix.lower() in (".js", ".mjs"):
                ctype = "application/javascript; charset=utf-8"
            elif ap.suffix.lower() == ".css":
                ctype = "text/css; charset=utf-8"
            self._send_bytes(200, ap.read_bytes(), ctype)
            return
        if clean.startswith("/local-diff/"):
            did = re.sub(r"[^a-zA-Z0-9_-]", "", clean[len("/local-diff/"):])
            dp = DIFFS_DIR / f"{did}.json"
            if did and not dp.is_file() and CHATS_ROOT.is_dir():
                found = next(CHATS_ROOT.glob(f"*/*/diffs/{did}.json"), None)
                if found is not None:
                    dp = found
            if not did or not dp.is_file():
                self._send_bytes(404, b'{"ok":false,"error":"Diff not found"}', "application/json; charset=utf-8")
                return
            self._send_bytes(200, dp.read_bytes(), "application/json; charset=utf-8")
            return
        if clean.startswith("/local-chat-media/"):
            fp = _resolve_local_media_url(clean)
            if fp is None:
                self._send_bytes(404, b"Media not found", "text/plain; charset=utf-8")
                return
            _serve_file_with_range(self, fp, cache_control="private, max-age=3600")
            return
        if clean == "/local-storage-info":
            self._send_bytes(200, json.dumps(_storage_info(), ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-ui/window":
            cb = getattr(self.__class__, "window_ctrl_handler", None)
            if callable(cb):
                try:
                    res = cb("state", {})
                except Exception as exc:
                    res = {"ok": False, "native": False, "error": str(exc)}
            else:
                res = {"ok": True, "native": False, "maximized": False}
            self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-projects":
            self._send_bytes(200, json.dumps(_load_projects(), ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-fs/roots":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            chat_id = (qs.get("chat_id") or [""])[0].strip()
            home = Path.home()
            model_root = _model_root()
            chat_dir_str = ""
            if chat_id:
                cdir = _chat_dir(chat_id)
                chat_dir_str = str(cdir)
            quick: list[dict] = []
            if chat_dir_str:
                quick.append({"label": "Chat Folder", "path": chat_dir_str, "kind": "chat"})
            for proj in _load_projects():
                pp = proj.get("path")
                if pp and Path(pp).is_dir():
                    quick.append({"label": proj.get("name") or Path(pp).name, "path": str(Path(pp).resolve()), "kind": "project"})
            for lbl, p in (
                ("Home", home),
                ("Desktop", home / "Desktop"),
                ("Downloads", home / "Downloads"),
                ("Documents", home / "Documents"),
            ):
                if p.is_dir():
                    quick.append({"label": lbl, "path": str(p.resolve()), "kind": "system"})
            out = {
                "ok": True,
                "home": str(home.resolve()),
                "chat_id": chat_id,
                "chats_root": str(model_root.resolve()),
                "chat_dir": chat_dir_str,
                "quick": quick,
            }
            self._send_bytes(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-fs/preview":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            raw_path = (qs.get("path") or [""])[0]
            try:
                p = _resolve_safe_ws_path(raw_path)
                if not p.is_file():
                    raise FileNotFoundError(f"File not found: {p}")
                ext = p.suffix.lower()
                st = p.stat()
                raw_url = "/local-fs/raw?path=" + urllib.parse.quote(str(p))
                dl_url = "/local-fs/download?path=" + urllib.parse.quote(str(p))
                base = {
                    "ok": True, "path": str(p), "name": p.name, "ext": ext,
                    "size": st.st_size, "size_fmt": _fmt_size(st.st_size),
                    "raw_url": raw_url, "download_url": dl_url,
                }
                if ext == ".docx":
                    base["mode"] = "docx"
                    base["html"] = _render_docx_html(p)
                elif ext == ".xlsx":
                    base["mode"] = "table"
                    base.update(_render_xlsx_preview(p))
                elif ext in (".csv", ".tsv"):
                    base["mode"] = "table"
                    base.update(_render_csv_preview(p))
                elif ext == ".pptx":
                    base["mode"] = "pptx"
                    base.update(_render_pptx_preview(p))
                elif ext == ".zip":
                    base["mode"] = "zip"
                    base.update(_render_zip_preview(p))
                elif ext == ".pdf":
                    pages, _, _ = _extract_pdf_text(p, max_chars=2000)
                    base["mode"] = "pdf"
                    base["pages"] = pages
                else:
                    base["mode"] = _classify_ext_kind(ext)
                self._send_bytes(200, json.dumps(base, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-fs/download":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            raw_path = (qs.get("path") or [""])[0]
            try:
                p = _resolve_safe_ws_path(raw_path)
                if not p.is_file():
                    self._send_bytes(404, b"File not found", "text/plain; charset=utf-8")
                    return
                data = p.read_bytes()
                fname_enc = urllib.parse.quote(p.name)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{fname_enc}")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except Exception as exc:
                self._send_bytes(400, str(exc).encode("utf-8"), "text/plain; charset=utf-8")
            return
        if clean == "/local-tasks":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            chat_id = (qs.get("chat_id") or [""])[0].strip()
            tasks = _list_bg_tasks(chat_id=chat_id or None)
            self._send_bytes(200, json.dumps({"ok": True, "tasks": tasks}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-fs/list":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            raw_path = (qs.get("path") or [str(Path.home())])[0]
            try:
                p = _resolve_safe_ws_path(raw_path)
                if not p.exists():
                    # Virtual (not-yet-created) chat directory: return empty listing without creating junk folders
                    try:
                        p.relative_to(_model_root().resolve())
                        parent_str = str(p.parent) if p.parent != p else ""
                        self._send_bytes(200, json.dumps({
                            "ok": True, "path": str(p), "parent": parent_str, "entries": [],
                        }, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                        return
                    except ValueError:
                        pass
                if not p.exists() or not p.is_dir():
                    raise FileNotFoundError(f"Directory not found: {p}")
                entries = []
                children = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
                for ch in children:
                    if ch.is_dir() and ch.name in FS_SKIP_DIRS:
                        continue
                    try:
                        st = ch.stat()
                        entries.append({
                            "name": ch.name,
                            "path": str(ch),
                            "is_dir": ch.is_dir(),
                            "size": 0 if ch.is_dir() else st.st_size,
                            "size_fmt": "" if ch.is_dir() else _fmt_size(st.st_size),
                            "ext": "" if ch.is_dir() else ch.suffix.lower(),
                            "kind": "dir" if ch.is_dir() else _classify_ext_kind(ch.suffix),
                            "mtime": st.st_mtime,
                        })
                    except OSError:
                        continue
                    if len(entries) >= 300:
                        break
                parent = str(p.parent) if p.parent != p else ""
                can_up = False
                if parent:
                    try:
                        _resolve_safe_ws_path(parent)
                        can_up = True
                    except Exception:
                        can_up = False
                out = {"ok": True, "path": str(p), "parent": parent if can_up else "", "entries": entries}
                self._send_bytes(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-fs/read":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            raw_path = (qs.get("path") or [""])[0]
            start_l = max(1, int((qs.get("start") or ["1"])[0] or "1"))
            end_l = int((qs.get("end") or ["800"])[0] or "800")
            try:
                p = _resolve_safe_ws_path(raw_path)
                if not p.is_file():
                    raise FileNotFoundError(f"File not found: {p}")
                st = p.stat()
                ext = p.suffix.lower()
                kind = _classify_ext_kind(ext)
                raw_url = "/local-fs/raw?path=" + urllib.parse.quote(str(p))
                if kind in ("image", "video", "audio", "pdf"):
                    out = {
                        "ok": True, "path": str(p), "name": p.name, "ext": ext, "kind": kind,
                        "size": st.st_size, "size_fmt": _fmt_size(st.st_size), "raw_url": raw_url,
                    }
                    if kind == "pdf":
                        pages, txt, _ = _extract_pdf_text(p, max_chars=48_000)
                        out["pages"] = pages
                        out["text"] = txt
                    self._send_bytes(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                    return
                head = p.read_bytes()[:4096]
                if b"\x00" in head and kind not in ("office", "archive"):
                    out = {
                        "ok": True, "path": str(p), "name": p.name, "ext": ext, "kind": kind or "file",
                        "size": st.st_size, "size_fmt": _fmt_size(st.st_size), "binary": True, "raw_url": raw_url,
                    }
                    self._send_bytes(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                    return
                if kind == "office":
                    full_txt, _ = _extract_office_text(p, max_chars=80_000)
                elif ext == ".zip":
                    full_txt = _inspect_zip(p)
                else:
                    full_txt = p.read_text(encoding="utf-8", errors="replace")
                all_lines = full_txt.splitlines()
                total = len(all_lines)
                s_idx = min(start_l - 1, total)
                e_idx = min(max(end_l, s_idx + 1), s_idx + 1500, total)
                slice_lines = all_lines[s_idx:e_idx]
                out = {
                    "ok": True, "path": str(p), "name": p.name, "ext": ext, "kind": "text",
                    "size": st.st_size, "size_fmt": _fmt_size(st.st_size),
                    "total_lines": total, "start_line": s_idx + 1, "end_line": e_idx,
                    "lines": slice_lines, "raw_url": raw_url,
                }
                self._send_bytes(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-fs/raw":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            raw_path = (qs.get("path") or [""])[0]
            try:
                p = _resolve_safe_ws_path(raw_path)
                if not p.is_file():
                    self._send_bytes(404, b"File not found", "text/plain; charset=utf-8")
                    return
                ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
                if p.suffix.lower() in (".html", ".htm"):
                    ctype = "text/html; charset=utf-8"
                fsize = p.stat().st_size
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    try:
                        spec = rng[6:].split(",", 1)[0].strip()
                        s_str, e_str = spec.split("-", 1)
                        start = max(0, min(int(s_str) if s_str else 0, fsize - 1))
                        end = max(start, min(int(e_str) if e_str else fsize - 1, fsize - 1))
                        with p.open("rb") as fh:
                            fh.seek(start)
                            data = fh.read(end - start + 1)
                        self.send_response(206)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{fsize}")
                        self.send_header("Content-Length", str(len(data)))
                        self.send_header("Cache-Control", "no-cache")
                        self.end_headers()
                        self.wfile.write(data)
                        return
                    except Exception:
                        pass
                data = p.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(data)
            except PermissionError as exc:
                self._send_bytes(403, str(exc).encode("utf-8"), "text/plain; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, str(exc).encode("utf-8"), "text/plain; charset=utf-8")
            return
        if clean.startswith("/local-upload/"):
            fp = _resolve_local_media_url(clean)
            if fp is None:
                self._send_bytes(404, b"File not found", "text/plain; charset=utf-8")
                return
            _serve_file_with_range(self, fp, cache_control="private, max-age=3600")
            return
        if clean == "/local-chats":
            chats_data = _load_all_chats()
            payload = json.dumps(chats_data, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Chats-Root", str(_model_root()))
            self.end_headers()
            self.wfile.write(payload)
            return
        if clean == "/local-draft-state":
            st = _load_draft_state()
            self._send_bytes(200, json.dumps(st, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-engine/status":
            st = ENGINE_MGR.status(self.upstream_host, self.upstream_port)
            self._send_bytes(200, json.dumps(st).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-setup-state":
            st = pc_config.validate_setup_state()
            st["gpu_families"] = pc_config.GPU_FAMILIES
            st["vram_options"] = pc_config.VRAM_OPTIONS_GB
            st["ram_options"] = pc_config.RAM_OPTIONS_GB
            st["vram_cap_options"] = pc_config.VRAM_CAP_OPTIONS
            st["engine_status"] = ENGINE_MGR.status(self.upstream_host, self.upstream_port)
            self._send_bytes(200, json.dumps(st, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-hw-snapshot":
            snap = pc_config.hw_analyzer.get_or_run_hardware_analysis(force=False)
            self._send_bytes(200, json.dumps({"ok": True, "snapshot": snap}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-customizations":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            q1 = lambda k, d="": (qs.get(k) or [d])[0]
            b_raw = q1("builtin", "files,terminal,web")
            m_raw = q1("mcp", "")
            b_list = [x.strip() for x in b_raw.split(",") if x.strip()] if b_raw != "__none__" else []
            m_list = [x.strip() for x in m_raw.split(",") if x.strip()]
            ov = customizations.get_overview(
                project_name=q1("project_name", ""),
                project_path=q1("project_path", ""),
                preset=q1("preset", "auto"),
                engine_mode=q1("mode", "coding"),
                builtin_groups=b_list,
                mcp_servers=m_list,
                chat_dir=q1("chat_dir", ""),
                chat_addendum=q1("chat_addendum", ""),
            )
            self._send_bytes(200, json.dumps(ov, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-mcp-config":
            out = {}
            for mode_name, cfg_path in ENGINE_CONFIGS.items():
                try:
                    d = json.loads(cfg_path.read_text(encoding="utf-8"))
                    raw_en = d.get("mcp_servers") or {}
                    raw_dis = d.get("mcp_servers_disabled") or {}
                    # Filter legacy bundled scripts (fs/shell/web) — now managed as native Built-in Tools
                    en_ext = {n: c for n, c in raw_en.items() if not builtin_tools.is_legacy_builtin_mcp(n, c)}
                    dis_ext = {n: c for n, c in raw_dis.items() if not builtin_tools.is_legacy_builtin_mcp(n, c)}
                    out[mode_name] = {
                        "enabled": en_ext,
                        "disabled": dis_ext,
                        "mcp": d.get("mcp") or {"image_results": True, "timeout_s": 90, "max_result_chars": 24000, "max_rounds": 200},
                    }
                except Exception as exc:
                    out[mode_name] = {"enabled": {}, "disabled": {}, "error": str(exc)}
            out["_builtin_groups"] = builtin_tools.BuiltinToolHub().status()
            self._send_bytes(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if is_proxy_path(self.path):
            self._proxy("GET")
            return
        self._send_bytes(404, b"Not found", "text/plain; charset=utf-8")

    def do_POST(self) -> None:
        clean = self.path.split("?", 1)[0]
        if clean == "/local-engine/start":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 4096)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            res = ENGINE_MGR.start(j.get("mode", "auto"), self.upstream_host, self.upstream_port)
            self._send_bytes(200 if res.get("ok") else 500, json.dumps(res).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-engine/stop":
            res = ENGINE_MGR.stop(self.upstream_host, self.upstream_port)
            self._send_bytes(200, json.dumps(res).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-detect-pc":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 4096)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            force_scan = bool(j.get("force", True))
            hw = pc_config.detect_pc_hardware(force=force_scan)
            self._send_bytes(
                200,
                json.dumps({"ok": True, "hardware": hw, "snapshot": hw.get("snapshot")}, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
            )
            return
        if clean == "/local-pick-file":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            chosen = pc_config.pick_file_native(str(j.get("title") or "Выберите GGUF файл"), str(j.get("initial_dir") or ""))
            role = j.get("role")
            probe = pc_config.probe_gguf(chosen, role) if chosen else None
            self._send_bytes(200, json.dumps({"ok": True, "path": chosen, "probe": probe}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-pick-folder":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            chosen = pc_config.pick_folder_native(str(j.get("title") or "Выберите папку с моделями Qwen4"), str(j.get("initial_dir") or ""))
            scan = pc_config.scan_models_folder(chosen) if chosen else None
            self._send_bytes(200, json.dumps({"ok": True, "folder": chosen, "scan": scan}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-scan-models":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            res = pc_config.scan_models_folder(str(j.get("folder") or ""))
            self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-validate-model":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            probe = pc_config.probe_gguf(str(j.get("path") or ""), j.get("role"))
            self._send_bytes(200, json.dumps({"ok": True, "probe": probe}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-preview-config":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 32768)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            prof = j.get("profile") or {}
            models = j.get("models") or {}
            pc_coding = pc_config.compute_engine_plan(prof, models, "coding")
            pc_blender = pc_config.compute_engine_plan(prof, models, "blender3d")
            self._send_bytes(
                200,
                json.dumps({"ok": True, "coding": pc_coding, "blender3d": pc_blender}, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
            )
            return
        if clean == "/local-apply-setup":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 32768)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            res = pc_config.apply_profile_and_models(j.get("profile"), j.get("models"))
            if res.get("ok") and j.get("restart_engine"):
                eng_res = ENGINE_MGR.restart(j.get("mode"), self.upstream_host, self.upstream_port)
                res["engine"] = eng_res
            if res.get("ok") and isinstance(res.get("state"), dict):
                res["state"]["engine_status"] = ENGINE_MGR.status(self.upstream_host, self.upstream_port)
            self._send_bytes(200 if res.get("ok") else 400, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-ui/window":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 2048)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            action = str(j.get("action") or "state")
            cb = getattr(self.__class__, "window_ctrl_handler", None)
            if callable(cb):
                try:
                    res = cb(action, j)
                except Exception as exc:
                    res = {"ok": False, "error": str(exc)}
            else:
                res = {"ok": False, "native": False}
            self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-ui/titlebar":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 1024)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            is_dark = bool(j.get("dark", True))
            if sys.platform == "win32":
                try:
                    import ctypes as _ct
                    hwnd = _ct.windll.user32.FindWindowW(None, "PolyStudio") or _ct.windll.user32.FindWindowW(None, "PolyStrata Studio")
                    if hwnd:
                        val = _ct.c_int(1 if is_dark else 0)
                        _ct.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, _ct.byref(val), _ct.sizeof(val))
                except Exception:
                    pass
            self._send_bytes(200, b'{"ok":true}', "application/json; charset=utf-8")
            return
        if clean == "/local-set-vram-reserve":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            ov: dict = {}
            if "coding" in j:
                ov["coding"] = j["coding"]
            if "blender3d" in j:
                ov["blender3d"] = j["blender3d"]
            res = pc_config.apply_vram_overrides(ov)
            if res.get("ok"):
                eng_st = ENGINE_MGR.status(self.upstream_host, self.upstream_port)
                active_mode = eng_st.get("mode")
                is_running = bool(eng_st.get("ready") or eng_st.get("starting"))
                changed = list(res.get("changed_modes") or [])
                should_restart = bool(j.get("restart_if_active", True)) and is_running and (active_mode in changed)
                res["restarted"] = False
                res["restarted_mode"] = None
                if should_restart and active_mode:
                    res["engine"] = ENGINE_MGR.restart(active_mode, self.upstream_host, self.upstream_port)
                    res["restarted"] = True
                    res["restarted_mode"] = active_mode
                if isinstance(res.get("state"), dict):
                    res["state"]["engine_status"] = ENGINE_MGR.status(self.upstream_host, self.upstream_port)
            self._send_bytes(200 if res.get("ok") else 400, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-set-context":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            ov: dict = {}
            if "coding" in j:
                ov["coding"] = j["coding"]
            if "blender3d" in j:
                ov["blender3d"] = j["blender3d"]
            res = pc_config.apply_context_overrides(ov)
            if res.get("ok"):
                eng_st = ENGINE_MGR.status(self.upstream_host, self.upstream_port)
                active_mode = eng_st.get("mode")
                is_running = bool(eng_st.get("ready") or eng_st.get("starting"))
                changed = list(res.get("changed_modes") or [])
                should_restart = bool(j.get("restart_if_active", True)) and is_running and (active_mode in changed)
                res["restarted"] = False
                res["restarted_mode"] = None
                if should_restart and active_mode:
                    res["engine"] = ENGINE_MGR.restart(active_mode, self.upstream_host, self.upstream_port)
                    res["restarted"] = True
                    res["restarted_mode"] = active_mode
                if isinstance(res.get("state"), dict):
                    res["state"]["engine_status"] = ENGINE_MGR.status(self.upstream_host, self.upstream_port)
            self._send_bytes(200 if res.get("ok") else 400, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-customizations/preview":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 262144)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                ov = customizations.get_overview(
                    project_name=str(req.get("project_name") or ""),
                    project_path=str(req.get("project_path") or ""),
                    preset=str(req.get("preset") or "auto"),
                    engine_mode=str(req.get("mode") or "coding"),
                    builtin_groups=list(req.get("builtin") if isinstance(req.get("builtin"), list) else ["files", "terminal", "web"]),
                    mcp_servers=list(req.get("mcp") if isinstance(req.get("mcp"), list) else []),
                    chat_dir=str(req.get("chat_dir") or ""),
                    chat_addendum=str(req.get("chat_addendum") or ""),
                )
                self._send_bytes(200, json.dumps(ov, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-customizations/toggle":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 32768)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                st = customizations.toggle_item(
                    kind=str(req.get("kind") or ""),
                    name=str(req.get("name") or ""),
                    enabled=bool(req.get("enabled", True)),
                    project_path=str(req.get("project_path") or ""),
                    chat_dir=str(req.get("chat_dir") or ""),
                )
                self._send_bytes(200, json.dumps({"ok": True, "state": st}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-customizations/create":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 131072)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                res = customizations.create_item(
                    kind=str(req.get("kind") or ""),
                    name=str(req.get("name") or ""),
                    description=str(req.get("description") or ""),
                    content=str(req.get("content") or ""),
                    project_path=str(req.get("project_path") or ""),
                    chat_dir=str(req.get("chat_dir") or ""),
                )
                self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-customizations/delete":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 32768)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                res = customizations.delete_item(
                    kind=str(req.get("kind") or ""),
                    path=str(req.get("path") or ""),
                    project_path=str(req.get("project_path") or ""),
                    chat_dir=str(req.get("chat_dir") or ""),
                )
                self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-mcp-config":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 262144)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                mode_name = req.get("mode", "blender3d")
                if mode_name not in ENGINE_CONFIGS:
                    raise ValueError(f"Unknown mode: {mode_name}")
                cfg_path = ENGINE_CONFIGS[mode_name]
                d = json.loads(cfg_path.read_text(encoding="utf-8"))
                enabled = dict(d.get("mcp_servers") or {})
                disabled = dict(d.get("mcp_servers_disabled") or {})
                action = req.get("action")
                name = str(req.get("name") or "").strip()
                if action == "add":
                    if not name:
                        raise ValueError("Server name is required")
                    url_val = str(req.get("url") or "").strip()
                    cmd_val = str(req.get("command") or "").strip()
                    if url_val:
                        spec = {"url": url_val}
                        if req.get("headers") and isinstance(req.get("headers"), dict):
                            spec["headers"] = dict(req["headers"])
                    else:
                        spec = {"command": cmd_val, "args": list(req.get("args") or [])}
                        if not spec["command"]:
                            raise ValueError("Command or URL is required")
                        if req.get("env"):
                            spec["env"] = dict(req["env"])
                    enabled[name] = spec
                    disabled.pop(name, None)
                elif action == "toggle":
                    if name in enabled:
                        disabled[name] = enabled.pop(name)
                    elif name in disabled:
                        enabled[name] = disabled.pop(name)
                elif action == "delete":
                    enabled.pop(name, None)
                    disabled.pop(name, None)
                    with _RUNTIME_MCP_LOCK:
                        _RUNTIME_EXTRA_MCPS.pop(name, None)
                else:
                    raise ValueError(f"Unknown action: {action}")

                if enabled:
                    d["mcp_servers"] = enabled
                    if "mcp" not in d:
                        d["mcp"] = {"image_results": True, "timeout_s": 90, "max_result_chars": 24000, "max_rounds": 200}
                else:
                    d.pop("mcp_servers", None)
                if disabled:
                    d["mcp_servers_disabled"] = disabled
                else:
                    d.pop("mcp_servers_disabled", None)

                tmp = cfg_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
                tmp.replace(cfg_path)
                log.info("MCP_CFG %s mode=%s name=%s", action, mode_name, name)

                # Hot-reload external MCP servers live without restarting the GPU engine when active mode matches!
                hot_reloaded = False
                hot_reload_err = ""
                if req.get("hot_reload", True) and ENGINE_MGR.is_upstream_ready(self.upstream_host, self.upstream_port):
                    active_mode = ENGINE_MGR.mode or ("blender3d" if ENGINE_MGR.is_blender_running() else "coding")
                    if active_mode == mode_name:
                        try:
                            en_ext = {n: c for n, c in enabled.items() if not builtin_tools.is_legacy_builtin_mcp(n, c)}
                            with _RUNTIME_MCP_LOCK:
                                combined_ext = dict(en_ext)
                                for rn, rspec in _RUNTIME_EXTRA_MCPS.items():
                                    if rn not in combined_ext:
                                        combined_ext[rn] = rspec
                            payload_b = json.dumps({"mcp_servers": combined_ext, "mcp": d.get("mcp") or {}}, ensure_ascii=False).encode("utf-8")
                            hreq = urllib.request.Request(
                                f"http://{self.upstream_host}:{self.upstream_port}/mcp/reload",
                                data=payload_b,
                                headers={"Content-Type": "application/json"},
                                method="POST",
                            )
                            with urllib.request.urlopen(hreq, timeout=8) as hr:
                                if hr.status == 200:
                                    hot_reloaded = True
                        except Exception as hre:
                            hot_reload_err = str(hre)

                self._send_bytes(
                    200,
                    json.dumps({"ok": True, "mode": mode_name, "hot_reloaded": hot_reloaded, "hot_reload_error": hot_reload_err}).encode("utf-8"),
                    "application/json; charset=utf-8",
                )
                return
            except Exception as exc:
                log.warning("MCP_CFG_ERR: %s", exc)
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}).encode("utf-8"), "application/json; charset=utf-8")
                return
        if clean == "/local-mcp-runtime":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 65536)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                names = req.get("names") if isinstance(req.get("names"), list) else ([req["name"]] if req.get("name") else [])
                res = _ensure_runtime_mcps(names, self.upstream_host, self.upstream_port)
                self._send_bytes(200 if res.get("ok") else 400, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-draft-state":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 524288)) if length > 0 else b"{}"
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
                if isinstance(parsed, dict):
                    wrote = _save_draft_state(parsed)
                    self._send_bytes(200, json.dumps({"ok": True, "written": wrote}).encode("utf-8"), "application/json; charset=utf-8")
                    return
            except Exception as exc:
                log.warning("DRAFT_SAVE_ERR: %s", exc)
            self._send_bytes(400, b'{"ok":false}', "application/json; charset=utf-8")
            return
        if clean == "/local-chat-patch":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 524288)) if length > 0 else b"{}"
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
                if isinstance(parsed, dict) and parsed.get("chat_id") and isinstance(parsed.get("patch"), dict):
                    wrote = _patch_chat_meta(str(parsed["chat_id"]), parsed["patch"])
                    self._send_bytes(200, json.dumps({"ok": True, "written": wrote}).encode("utf-8"), "application/json; charset=utf-8")
                    return
            except Exception as exc:
                log.warning("CHAT_PATCH_ERR: %s", exc)
            self._send_bytes(400, b'{"ok":false}', "application/json; charset=utf-8")
            return
        if clean == "/local-upload":
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                self._send_bytes(400, b'{"ok":false,"error":"Empty upload"}', "application/json; charset=utf-8")
                return
            if length > MAX_UPLOAD_BYTES:
                err = json.dumps({"ok": False, "error": f"File exceeds {_fmt_size(MAX_UPLOAD_BYTES)} limit"}).encode("utf-8")
                self._send_bytes(413, err, "application/json; charset=utf-8")
                return
            raw = self.rfile.read(length)
            fname = urllib.parse.unquote(self.headers.get("X-Filename") or "attachment")
            mime_hint = self.headers.get("Content-Type") or "application/octet-stream"
            chat_id = self.headers.get("X-Chat-Id") or "_unscoped"
            model_dir = self.headers.get("X-Model-Dir") or DEFAULT_MODEL_BUCKET
            try:
                info = _handle_upload(raw, fname, mime_hint, chat_id=chat_id, model=model_dir)
                log.info("UPLOAD chat=%s name=%s kind=%s size=%d path=%s", chat_id, info["name"], info["kind"], info["size"], info["path"])
                self._send_bytes(200, json.dumps(info, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                log.warning("UPLOAD_ERR %s: %s", fname, exc)
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-fs/reveal":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 16384)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                p = _resolve_safe_ws_path(str(req.get("path") or ""))
                if not p.exists():
                    raise FileNotFoundError(f"Not found: {p}")
                if p.is_dir():
                    subprocess.Popen(["explorer.exe", str(p)])
                else:
                    subprocess.Popen(["explorer.exe", "/select,", str(p)])
                self._send_bytes(200, b'{"ok":true}', "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-fs/open":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 16384)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                p = _resolve_safe_ws_path(str(req.get("path") or ""))
                if not p.exists():
                    raise FileNotFoundError(f"Not found: {p}")
                os.startfile(str(p))
                self._send_bytes(200, b'{"ok":true}', "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-fs/write":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 10 * 1024 * 1024)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                p = _resolve_safe_ws_path(str(req.get("path") or ""))
                content = str(req.get("content") if req.get("content") is not None else "")
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
                self._send_bytes(200, json.dumps({"ok": True, "path": str(p), "size_fmt": _fmt_size(p.stat().st_size)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-fs/mkdir":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 16384)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                parent = _resolve_safe_ws_path(str(req.get("parent") or ""))
                name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(req.get("name") or "")).strip(" .")
                if not name:
                    raise ValueError("Invalid folder name")
                target = _resolve_safe_ws_path(str(parent / name))
                target.mkdir(parents=True, exist_ok=True)
                self._send_bytes(200, json.dumps({"ok": True, "path": str(target)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-tasks/kill":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                res = _kill_bg_task(
                    req.get("id"),
                    kill_all=bool(req.get("all_running")),
                    chat_id=req.get("chat_id"),
                    kill_terminal=bool(req.get("terminal")),
                )
                self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-tasks/clear":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            chat_id = None
            try:
                req = json.loads(raw.decode("utf-8", "replace")) if raw.strip() else {}
                if isinstance(req, dict):
                    chat_id = req.get("chat_id")
            except Exception:
                pass
            res = _clear_bg_tasks(chat_id=chat_id)
            self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-terminal":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 65536)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                cmd = str(req.get("command") or "").strip()
                chat_id = str(req.get("chat_id") or "").strip()
                cwd_raw = str(req.get("cwd") or "").strip()
                if not cwd_raw and chat_id:
                    cdir = _chat_dir(chat_id)
                    cdir.mkdir(parents=True, exist_ok=True)
                    cwd_raw = str(cdir)
                cwd_raw = cwd_raw or str(Path.home())
                cwd_p = _resolve_safe_ws_path(cwd_raw)
                if not cwd_p.is_dir():
                    if chat_id and str(cwd_p).lower() == str(_chat_dir(chat_id)).lower():
                        cwd_p.mkdir(parents=True, exist_ok=True)
                    else:
                        cwd_p = Path.home().resolve()
                timeout_sec = min(max(1.0, float(req.get("timeout_sec") or 45)), 85.0)
                if str(HERE) not in sys.path:
                    sys.path.insert(0, str(HERE))
                import coding_shell_mcp as _csm  # noqa: E402
                marker = "__POLY_CWD_MARK_9f2a__"
                wrapped = f"{cmd}\n$__rc = $LASTEXITCODE; if ($null -eq $__rc) {{ $__rc = $(if ($?) {{ 0 }} else {{ 1 }}) }}\nWrite-Output ('{marker}' + (Get-Location).Path)\nexit $__rc"
                tracked_pid = [0]
                def _on_term_pid(pid: int) -> None:
                    with _TERM_PIDS_LOCK:
                        if pid > 0:
                            tracked_pid[0] = pid
                            _TERM_ACTIVE_PIDS.add(pid)
                        elif tracked_pid[0] > 0:
                            _TERM_ACTIVE_PIDS.discard(tracked_pid[0])
                            tracked_pid[0] = 0
                blocks, is_err = _csm.tool_run_command({
                    "command": wrapped,
                    "cwd": str(cwd_p),
                    "timeout_sec": timeout_sec,
                    "_source": "terminal",
                    "_chat_id": chat_id,
                    "_on_pid": _on_term_pid,
                })
                raw_txt = "\n".join(str(b.get("text") or "") for b in blocks)
                new_cwd = str(cwd_p)
                stdout_txt = ""
                stderr_txt = ""
                m_out = re.search(r"STDOUT:\n([\s\S]*?)(?:\n\nSTDERR:\n|$)", raw_txt)
                if m_out:
                    stdout_txt = m_out.group(1)
                m_err = re.search(r"STDERR:\n([\s\S]*)$", raw_txt)
                if m_err:
                    stderr_txt = m_err.group(1)
                cleaned_lines = []
                for ln in stdout_txt.splitlines():
                    if marker in ln:
                        cand_cwd = ln.split(marker, 1)[1].strip()
                        if cand_cwd and Path(cand_cwd).is_dir():
                            try:
                                new_cwd = str(_resolve_safe_ws_path(cand_cwd))
                            except Exception:
                                pass
                    else:
                        cleaned_lines.append(ln)
                stdout_clean = "\n".join(cleaned_lines).rstrip()
                stderr_clean = stderr_txt.rstrip()
                if "TIMED OUT" in raw_txt and not stderr_clean:
                    stderr_clean = f"Command timed out after {int(timeout_sec)}s (process tree killed)."
                self._send_bytes(200, json.dumps({
                    "ok": not is_err,
                    "stdout": stdout_clean,
                    "stderr": stderr_clean,
                    "output": (stdout_clean + ("\n" + stderr_clean if stderr_clean else "")).strip(),
                    "cwd": new_cwd,
                }, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-projects":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 262144)) if length > 0 else b"[]"
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
                if isinstance(parsed, list):
                    _save_projects(parsed)
                    self._send_bytes(200, b'{"ok":true}', "application/json; charset=utf-8")
                    return
            except Exception as exc:
                log.warning("PROJECTS_SAVE_ERR: %s", exc)
            self._send_bytes(400, b'{"ok":false}', "application/json; charset=utf-8")
            return
        if clean == "/local-chats":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 64 * 1024 * 1024)) if length > 0 else b"[]"
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
                if isinstance(parsed, list):
                    written = _save_chats_list(parsed)
                    self._send_bytes(200, json.dumps({"ok": True, "written": written}).encode("utf-8"), "application/json; charset=utf-8")
                    return
            except Exception as exc:
                log.warning("CHATS_SAVE_ERR: %s", exc)
            self._send_bytes(400, b'{"ok":false}', "application/json; charset=utf-8")
            return
        if clean == "/local-chats/gc":
            res = _gc_orphaned_media()
            self._send_bytes(200, json.dumps({"ok": True, **res}).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean.startswith("/local-chats/") and clean.endswith("/clear"):
            cid = urllib.parse.unquote(clean[len("/local-chats/"):-len("/clear")]).strip("/")
            if cid:
                res = _clear_chat_dir(cid)
                self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            self._send_bytes(400, b'{"ok":false,"error":"Missing chat id"}', "application/json; charset=utf-8")
            return
        if clean in ("/local-revert/preview", "/local-revert/apply"):
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 262144)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                cid = str(req.get("chat_id") or "").strip()
                dids = req.get("diff_ids") if isinstance(req.get("diff_ids"), list) else []
                dids = [str(x) for x in dids if x]
                if clean == "/local-revert/preview":
                    plan = _build_revert_plan(dids, chat_id=cid, include_rows=True)
                    public_items = [{k: v for k, v in it.items() if not k.startswith("_")} for it in plan]
                    self._send_bytes(
                        200,
                        json.dumps({"ok": True, "items": public_items}, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8",
                    )
                    return
                res = _apply_revert_plan(dids, chat_id=cid)
                self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            except Exception as exc:
                log.warning("REVERT_ERR: %s", exc)
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}).encode("utf-8"), "application/json; charset=utf-8")
                return
        if clean == "/ui-log":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 16384)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
                log.warning("UI_ERR %s: %s", j.get("type", "js"), str(j.get("message", ""))[:1000])
            except Exception:
                pass
            self._send_bytes(204, b"", "text/plain")
            return
        if is_proxy_path(self.path):
            self._proxy("POST")
            return
        self._send_bytes(404, b"Not found", "text/plain; charset=utf-8")

    def do_DELETE(self) -> None:
        clean = self.path.split("?", 1)[0]
        if clean.startswith("/local-chats/"):
            cid = urllib.parse.unquote(clean[len("/local-chats/"):]).strip("/")
            if cid:
                res = _delete_chat_dir(cid)
                self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            self._send_bytes(400, b'{"ok":false,"error":"Missing chat id"}', "application/json; charset=utf-8")
            return
        if is_proxy_path(self.path):
            self._proxy("DELETE")
            return
        self._send_bytes(404, b"Not found", "text/plain; charset=utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="PolyStudio Local Web UI Server")
    ap.add_argument("--port", type=int, default=8081, help="Web UI port (default 8081)")
    ap.add_argument("--upstream-host", default="127.0.0.1")
    ap.add_argument("--upstream-port", type=int, default=8080)
    ap.add_argument("--open", action="store_true", help="Open browser automatically")
    args = ap.parse_args()

    ChatProxyHandler.upstream_host = args.upstream_host
    ChatProxyHandler.upstream_port = args.upstream_port

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), ChatProxyHandler)
    url = f"http://127.0.0.1:{args.port}"
    print("=" * 68, flush=True)
    print(f"  PolyStudio Web UI ready:        {url}", flush=True)
    print(f"  Connected to PolyStrata API:    http://{args.upstream_host}:{args.upstream_port}", flush=True)
    print("  Press Ctrl+C or close this window to stop.", flush=True)
    print("=" * 68, flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
