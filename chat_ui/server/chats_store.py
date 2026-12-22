"""Chat/draft persistence, media externalization, GC, delete/clear, and storage stats."""
from __future__ import annotations

import base64
import hashlib
import json
import shutil
import threading
import time
import urllib.parse
from pathlib import Path

from .config import (
    CHATS_ROOT,
    DEFAULT_MODEL_BUCKET,
    DIFFS_DIR,
    LEGACY_CHATS_FILE,
    POLY_ROOT,
    TERM_DIR,
    TOOL_MEDIA_GLOB,
    _DATA_IMG_RE,
    _DIFF_ID_RE,
    _SHA_MEDIA_RE,
    _chat_dir,
    _dir_size_bytes,
    _fmt_size,
    _model_root,
    _safe_bucket,
    _safe_chat_id,
    log,
)


_CHATS_LOCK = threading.Lock()
_CHAT_DIGESTS: dict[str, str] = {}


_DRAFT_STATE_DIGESTS: dict[str, str] = {}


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
    "model_id", "variant_id",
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
