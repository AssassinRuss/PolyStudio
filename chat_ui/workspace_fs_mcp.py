#!/usr/bin/env python3
"""Local Workspace Filesystem MCP Server for PolyStudio (Qwen4-35B-A3B).

Provides 5 orthogonal, Antigravity-grade filesystem tools over MCP stdio (2025-06-18):
  1. read_file   - Read text/code with start_line/end_line, OR inspect local images via native MCP image blocks
  2. list_dir    - List directory entries with optional glob pattern & recursion
  3. grep_search - Fast text/regex search across a file or directory tree
  4. write_file  - Create, overwrite, or append text files inside safe workspace roots
  5. edit_file   - Surgical exact-match target -> replacement edits inside safe workspace roots

Includes a built-in Doom-Loop Detector (identical call & repeated-error guard).
Zero external dependencies beyond stdlib (+ optional Pillow for image resizing).
"""
from __future__ import annotations

import base64
import difflib
import fnmatch
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from loop_guard import SmartLoopGuard  # noqa: E402
import doc_vision  # noqa: E402

SERVER_NAME = "workspace-fs-mcp"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2025-06-18"

POLY_ROOT = Path(__file__).resolve().parent.parent
PROJECTS_FILE = POLY_ROOT / "chats" / "projects.json"

def _default_work_dir() -> Path:
    ws = Path.home() / "Documents" / "PolyStudio Projects"
    legacy_ws = Path.home() / "Documents" / "PolyStrata Projects"
    if not ws.is_dir() and legacy_ws.is_dir():
        return legacy_ws.resolve()
    ws.mkdir(parents=True, exist_ok=True)
    return ws.resolve()

DEFAULT_WORK_DIR = _default_work_dir()

def _get_write_allowed_roots(extra_roots: list[Path] | None = None) -> list[Path]:
    home = Path.home()
    cands: list[Path] = [
        POLY_ROOT,
        DEFAULT_WORK_DIR,
        home / "Downloads",
        home / "Desktop",
        home / "Documents",
    ]
    if extra_roots:
        cands.extend(extra_roots)
    if PROJECTS_FILE.is_file():
        try:
            for proj in json.loads(PROJECTS_FILE.read_text(encoding="utf-8")):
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
            if k not in seen and rp.exists():
                seen.add(k)
                out.append(rp)
        except Exception:
            continue
    return out

# Safe writable roots (dynamically refreshes project roots from chats/projects.json)
WRITE_ALLOWED_ROOTS = _get_write_allowed_roots()

# Unbypassable OS system directories (blocked even when policy_approved=True)
OS_SUICIDE_PATHS = [
    Path(r"C:\Windows").resolve(),
    Path(r"C:\System Volume Information").resolve(),
    Path(r"C:\Recovery").resolve(),
    Path(r"C:\$Recycle.Bin").resolve(),
    Path(r"C:\Boot").resolve(),
    Path(r"C:\EFI").resolve(),
]

# Extra standalone fallback blocks when invoked directly without server.py's access_policy
BLOCKED_PATHS = [
    *OS_SUICIDE_PATHS,
    Path(r"C:\Program Files").resolve(),
    Path(r"C:\Program Files (x86)").resolve(),
]

SKIP_DIRS = {
    ".git", ".svn", ".hg", "node_modules", "__pycache__", ".venv", "venv",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build", ".webview_profile",
}

IMAGE_EXTS = doc_vision.RASTER_IMAGE_EXTS
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".ogv"}
PDF_EXTS = doc_vision.PDF_EXTS
OFFICE_EXTS = doc_vision.OFFICE_DOC_EXTS
MAX_READ_LINES = 600
MAX_READ_CHARS = 22000
MAX_GREP_MATCHES = 80
MAX_LIST_ENTRIES = 150

try:
    from PIL import Image  # type: ignore
    HAS_PIL = True
except Exception:
    HAS_PIL = False

try:
    from pypdf import PdfReader  # type: ignore
    HAS_PYPDF = True
except Exception:
    HAS_PYPDF = False


# ===== State-Delta Doom-Loop Detector (zero false positives on changed files/renders) =====
LOOP_GUARD = SmartLoopGuard(notice_at=3, warn_at=4, break_at=5)

# In-memory cache for write_file drafts blocked by overwrite=false (prevents wasting tokens rewriting large files)
_PENDING_DRAFTS: dict[str, str] = {}
_MAX_PENDING_DRAFTS = 8

# Compact diff snapshots for PolyStudio's Diff Review pane
DIFFS_DIR = HERE / ".diffs"
_MAX_SAVED_DIFFS = 80


def _prune_diffs_dir() -> None:
    try:
        if not DIFFS_DIR.is_dir():
            return
        files = sorted([f for f in DIFFS_DIR.iterdir() if f.is_file()], key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[_MAX_SAVED_DIFFS:]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


_MAX_SNAPSHOT_CHARS = 2 * 1024 * 1024  # 2 MiB cap for pre-edit undo snapshot


def _save_diff_record(
    path: Path,
    action: str,
    before_text: str,
    after_text: str,
    *,
    existed: bool | None = None,
) -> tuple[str, int, int]:
    """Compute exact line diff stats (+added, -removed) and save compact hunk + pre-edit undo snapshot."""
    before_lines = before_text.splitlines() if before_text else []
    after_lines = after_text.splitlines() if after_text else []
    sm = difflib.SequenceMatcher(None, before_lines, after_lines, autojunk=False)
    added = 0
    removed = 0
    rows: list[dict[str, Any]] = []
    max_rows = 900
    truncated = False

    grouped = list(sm.get_grouped_opcodes(3))
    prev_end_b = 0
    for grp in grouped:
        first_i1 = grp[0][1]
        first_j1 = grp[0][3]
        skipped = first_j1 - prev_end_b
        if skipped > 0:
            rows.append({"t": "sep", "n": skipped})
        for tag, i1, i2, j1, j2 in grp:
            if tag == "equal":
                for off in range(i2 - i1):
                    if len(rows) < max_rows:
                        rows.append({"t": "ctx", "o": i1 + off + 1, "n": j1 + off + 1, "s": after_lines[j1 + off]})
                    else:
                        truncated = True
            elif tag in ("replace", "delete"):
                removed += (i2 - i1)
                for off in range(i2 - i1):
                    if len(rows) < max_rows:
                        rows.append({"t": "del", "o": i1 + off + 1, "n": None, "s": before_lines[i1 + off]})
                    else:
                        truncated = True
                if tag == "replace":
                    added += (j2 - j1)
                    for off in range(j2 - j1):
                        if len(rows) < max_rows:
                            rows.append({"t": "add", "o": None, "n": j1 + off + 1, "s": after_lines[j1 + off]})
                        else:
                            truncated = True
            elif tag == "insert":
                added += (j2 - j1)
                for off in range(j2 - j1):
                    if len(rows) < max_rows:
                        rows.append({"t": "add", "o": None, "n": j1 + off + 1, "s": after_lines[j1 + off]})
                    else:
                        truncated = True
        prev_end_b = grp[-1][4]

    if prev_end_b < len(after_lines):
        rows.append({"t": "sep", "n": len(after_lines) - prev_end_b})

    sig = f"{time.time_ns()}:{path}:{added}:{removed}".encode("utf-8", "replace")
    did = hashlib.sha256(sig).hexdigest()[:10]
    was_existed = (action != "created") if existed is None else bool(existed)
    try:
        DIFFS_DIR.mkdir(parents=True, exist_ok=True)
        rec = {
            "id": did,
            "ts": time.time(),
            "path": str(path),
            "name": path.name,
            "action": action,
            "existed": was_existed,
            "added": added,
            "removed": removed,
            "total_lines": len(after_lines),
            "truncated": truncated,
            "rows": rows,
        }
        if was_existed and len(before_text) <= _MAX_SNAPSHOT_CHARS:
            rec["before_text"] = before_text
        elif not was_existed:
            rec["before_text"] = ""
        (DIFFS_DIR / f"{did}.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        _prune_diffs_dir()
    except OSError:
        did = ""
    return did, added, removed


def _ctx_base_and_roots(args: dict[str, Any]) -> tuple[Path, list[Path]]:
    extra: list[Path] = []
    base = DEFAULT_WORK_DIR
    proj_raw = str(args.get("_project_path") or "").strip()
    chat_raw = str(args.get("_chat_dir") or "").strip()
    if proj_raw:
        try:
            pp = Path(proj_raw).resolve()
            if pp.is_dir():
                base = pp
                extra.append(pp)
        except Exception:
            pass
    if chat_raw:
        try:
            cd = Path(chat_raw).resolve()
            if cd.exists():
                extra.append(cd)
                if base == DEFAULT_WORK_DIR and not proj_raw and cd.is_dir():
                    base = cd
        except Exception:
            pass
    return base, extra


def _resolve_path(raw: str, base_dir: Path | None = None) -> Path:
    if not raw or not str(raw).strip():
        raise ValueError("path is required")
    p = Path(os.path.expandvars(os.path.expanduser(str(raw).strip())))
    if not p.is_absolute():
        p = ((base_dir or DEFAULT_WORK_DIR) / p).resolve()
    else:
        p = p.resolve()
    return p


def _check_writable(p: Path, extra_roots: list[Path] | None = None, *, policy_approved: bool = False) -> None:
    for blk in OS_SUICIDE_PATHS:
        try:
            p.relative_to(blk)
            raise PermissionError(f"Writing inside protected OS system directory is blocked: {blk}")
        except ValueError:
            pass
    # When called via server.py + builtin_tools after 2-axis access_policy evaluation/user approval,
    # trust access_policy (Desktop Ask/Turbo, Chat/Project Ask-approved paths, etc.) instead of a static folder list.
    if policy_approved:
        return
    for blk in BLOCKED_PATHS:
        try:
            p.relative_to(blk)
            raise PermissionError(f"Writing inside protected system directory is blocked: {blk}")
        except ValueError:
            pass
    roots = _get_write_allowed_roots(extra_roots)
    for root in roots:
        try:
            p.relative_to(root)
            return
        except ValueError:
            continue
    allowed = ", ".join(str(r) for r in roots)
    raise PermissionError(
        f"Write/edit restricted to workspace directories ({allowed}). Refused path: {p}"
    )


def _format_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.2f} MB"


# ===== Tool Implementations =====
def tool_read_file(args: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    base_dir, _ = _ctx_base_and_roots(args)
    p = _resolve_path(args.get("path", ""), base_dir=base_dir)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {p}")
    if p.is_dir():
        raise IsADirectoryError(f"Path is a directory (use list_dir instead): {p}")

    ext = p.suffix.lower()
    region = doc_vision.parse_region(args.get("region"))

    if ext in IMAGE_EXTS:
        raw = p.read_bytes()
        mime = "image/jpeg" if ext in (".jpg", ".jpeg") else f"image/{ext.lstrip('.')}"
        orig_sz: tuple[int, int] | None = None
        out_sz: tuple[int, int] | None = None
        if HAS_PIL:
            enc = doc_vision.encode_image_bytes(
                raw,
                max_side=1024,
                min_side=1,
                region=region,
                prefer_png=(region is not None or ext == ".png"),
                jpeg_quality=90,
            )
            if enc is not None:
                raw, mime, out_sz, orig_sz = enc
        b64 = base64.b64encode(raw).decode("ascii")
        if region is not None and orig_sz and out_sz:
            desc = (
                f"Loaded zoomed image crop region={list(region)} from {p} "
                f"(original {orig_sz[0]}x{orig_sz[1]} -> crop {out_sz[0]}x{out_sz[1]})"
            )
        elif orig_sz and out_sz and max(orig_sz) > 1024:
            desc = (
                f"Loaded image: {p} (original {orig_sz[0]}x{orig_sz[1]}, resized to {out_sz[0]}x{out_sz[1]}, "
                f"{_format_size(p.stat().st_size)}). Pass region=[x1,y1,x2,y2] (0..1) to zoom into fine text/details."
            )
        else:
            dim_str = f" ({orig_sz[0]}x{orig_sz[1]})" if orig_sz else ""
            desc = f"Loaded image: {p}{dim_str}, {_format_size(p.stat().st_size)}"
        return [
            {"type": "text", "text": desc},
            {"type": "image", "data": b64, "mimeType": mime},
        ], False

    if ext in VIDEO_EXTS:
        ffmpeg = shutil.which("ffmpeg")
        ffprobe = shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            raise RuntimeError("ffmpeg/ffprobe not found on PATH — cannot extract video frames for Vision.")
        kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
        pr = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "format=duration:stream=width,height,r_frame_rate,codec_name",
             "-of", "json", str(p)],
            capture_output=True, text=True, timeout=15, **kw,
        )
        info = json.loads(pr.stdout or "{}") if pr.returncode == 0 else {}
        dur = float((info.get("format") or {}).get("duration") or 0.0)
        st0 = (info.get("streams") or [{}])[0]
        vw, vh = st0.get("width", "?"), st0.get("height", "?")
        codec = st0.get("codec_name", "?")

        start_s = float(args.get("start_sec") if args.get("start_sec") is not None else (dur * 0.05 if dur > 4 else 0.0))
        end_s = float(args.get("end_sec") if args.get("end_sec") is not None else (dur * 0.95 if dur > 4 else max(dur, 0.1)))
        if dur > 0:
            start_s = max(0.0, min(start_s, max(0.0, dur - 0.1)))
            end_s = max(start_s, min(end_s, dur))
        n_frames = min(max(1, int(args.get("frames") or 4)), 4)
        if n_frames == 1 or end_s <= start_s:
            stamps = [start_s]
        else:
            step = (end_s - start_s) / (n_frames - 1)
            stamps = [start_s + i * step for i in range(n_frames)]

        def fmt_ts(sec: float) -> str:
            m, s = divmod(int(sec), 60)
            h, m = divmod(m, 60)
            return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

        blocks: list[dict[str, Any]] = []
        ts_labels: list[str] = []
        with tempfile.TemporaryDirectory(prefix="qwen4_vid_") as td:
            for idx, ts in enumerate(stamps):
                out_jpg = Path(td) / f"f{idx}.jpg"
                subprocess.run(
                    [ffmpeg, "-v", "error", "-ss", f"{ts:.2f}", "-i", str(p),
                     "-frames:v", "1", "-vf", "scale='min(896,iw)':'min(896,ih)':force_original_aspect_ratio=decrease",
                     "-q:v", "4", "-y", str(out_jpg)],
                    capture_output=True, timeout=20, **kw,
                )
                if out_jpg.is_file() and out_jpg.stat().st_size > 128:
                    b64 = base64.b64encode(out_jpg.read_bytes()).decode("ascii")
                    blocks.append({"type": "image", "data": b64, "mimeType": "image/jpeg"})
                    ts_labels.append(fmt_ts(ts))

        if not blocks:
            raise RuntimeError(f"Could not extract any frames from video: {p}")
        hdr = (
            f"Loaded video frames: {p} ({vw}x{vh}, {codec}, duration={fmt_ts(dur)} / {dur:.1f}s, {_format_size(p.stat().st_size)}). "
            f"Showing {len(blocks)} frame(s) at {', '.join(ts_labels)} (visual frames only, no audio). "
            "Call read_file with start_sec/end_sec to inspect any specific segment closer."
        )
        return [{"type": "text", "text": hdr}] + blocks, False

    start_line = max(1, int(args.get("start_line") or 1))
    end_line_raw = args.get("end_line")
    end_line = int(end_line_raw) if end_line_raw is not None else (start_line + MAX_READ_LINES - 1)
    if end_line < start_line:
        end_line = start_line + MAX_READ_LINES - 1
    if end_line - start_line + 1 > MAX_READ_LINES:
        end_line = start_line + MAX_READ_LINES - 1

    # PDF document: visual page rendering (pypdfium2) + CAD/doc metadata + text layer
    if ext in PDF_EXTS:
        info = doc_vision.extract_pdf_text_and_meta(p, max_chars=80_000)
        total_pages = int(info["pages"] or 0)
        page_arg = args.get("page")
        pages_arg = args.get("pages")
        if region is not None and page_arg is None and pages_arg is None:
            page_arg = 1
        target_pages = doc_vision.parse_page_spec(
            page=page_arg,
            pages=pages_arg,
            total_pages=max(1, total_pages),
            default_limit=1 if region is not None else 3,
            max_pages=1 if region is not None else 4,
        )
        total_r, rendered = doc_vision.render_pdf_pages(
            p,
            target_pages,
            max_side=1024,
            region=region,
            prefer_png=True,
            max_pages=4,
        )
        if total_r > 0 and total_pages <= 0:
            total_pages = total_r

        blocks: list[dict[str, Any]] = []
        vis_notes: list[str] = []
        for item in rendered:
            b64 = base64.b64encode(item["bytes"]).decode("ascii")
            blocks.append({"type": "image", "data": b64, "mimeType": item["mime"]})
            sw, sh = item["size"]
            if region is not None:
                vis_notes.append(f"Page {item['page']}/{total_pages} crop={list(region)} @ {item['scale']}x ({sw}x{sh})")
            else:
                vis_notes.append(f"Page {item['page']}/{total_pages} ({sw}x{sh})")

        hdr_lines = [f"PDF: {p} ({total_pages} page(s), {_format_size(p.stat().st_size)})"]
        if info["meta_line"]:
            hdr_lines.append(info["meta_line"])
        if vis_notes:
            hdr_lines.append("Attached Vision render(s): " + ", ".join(vis_notes))
            if region is None:
                more_p = f" (call with pages='4-7' for more pages)" if total_pages > len(vis_notes) else ""
                hdr_lines.append(
                    f"Tip: pass page=N, region=[x1,y1,x2,y2] (0..1) to zoom into fine dimensions, stamps, or small text at high DPI{more_p}."
                )
        if info["garbled"] and region is None:
            hdr_lines.append(
                f"[WARNING: PDF text layer is unreliable ({info['garbled_reason']}) — trust the rendered Vision image(s) over text below!]"
            )

        # For focused region zoom, return crisp image + metadata without repeating full document text
        if region is not None and blocks:
            return [{"type": "text", "text": "\n".join(hdr_lines)}] + blocks, False

        doc_lines: list[str] = []
        for pno, ptxt in (info.get("page_texts") or []):
            doc_lines.append(f"=== Page {pno}/{total_pages} ===")
            if ptxt:
                doc_lines.extend(ptxt.splitlines())
            else:
                doc_lines.append("(no extractable text on this page)")

        total = len(doc_lines)
        s_idx = min(start_line - 1, total)
        e_idx = min(end_line, total)
        out_lines: list[str] = []
        chars = 0
        truncated = False
        actual_end = s_idx
        text_cap = 2000 if (info["garbled"] and blocks) else MAX_READ_CHARS
        for i in range(s_idx, e_idx):
            ln = f"{i + 1}: {doc_lines[i]}"
            if chars + len(ln) + 1 > text_cap and out_lines:
                truncated = True
                break
            out_lines.append(ln)
            chars += len(ln) + 1
            actual_end = i + 1
        if total > 0:
            line_hdr = f"Text layer lines {start_line}-{actual_end} of {total}"
            if actual_end < total and not (info["garbled"] and blocks):
                line_hdr += f" — call read_file with start_line={actual_end + 1} for more"
            if truncated:
                line_hdr += " [capped]"
            hdr_lines.append(line_hdr)
            hdr_lines.extend(out_lines)
        return [{"type": "text", "text": "\n".join(hdr_lines)}] + blocks, False

    # Office / eBook documents (.docx/.xlsx/.pptx/.odt/.ods/.odp/.epub/.fb2): XML text + embedded Vision images
    if ext in OFFICE_EXTS:
        img_idx_arg = args.get("image_index")
        if img_idx_arg is not None:
            idx_int = max(1, int(img_idx_arg))
            img_info = doc_vision.extract_office_images(
                p,
                image_index=idx_int,
                max_side=1024,
                region=region,
            )
            if not img_info["images"]:
                cat_txt = ", ".join(f"#{c['index']} {c['label']}" for c in img_info["catalog"][:12]) or "none"
                return [{
                    "type": "text",
                    "text": f"Document ({ext}): {p} — image_index={idx_int} not found (total usable images: {img_info['total']}; available: {cat_txt}).",
                }], True
            im_item = img_info["images"][0]
            b64 = base64.b64encode(im_item["bytes"]).decode("ascii")
            ow, oh = im_item["orig_size"]
            sw, sh = im_item["size"]
            crop_note = f" crop={list(region)}" if region is not None else ""
            txt_hdr = (
                f"Document ({ext}): {p} — embedded image #{im_item['index']}/{img_info['total']} "
                f"({im_item['label']}, original {ow}x{oh} -> {sw}x{sh}{crop_note})."
            )
            if region is None and max(ow, oh) > 1024:
                txt_hdr += f" Pass image_index={im_item['index']}, region=[x1,y1,x2,y2] to zoom in."
            return [
                {"type": "text", "text": txt_hdr},
                {"type": "image", "data": b64, "mimeType": im_item["mime"]},
            ], False

        full_doc_txt, _ = doc_vision.extract_office_text(p, max_chars=80_000)
        doc_lines = full_doc_txt.splitlines() if full_doc_txt else []
        total = len(doc_lines)
        s_idx = min(start_line - 1, total)
        e_idx = min(end_line, total)
        out_lines = []
        chars = 0
        truncated = False
        actual_end = s_idx
        for i in range(s_idx, e_idx):
            ln = f"{i + 1}: {doc_lines[i]}"
            if chars + len(ln) + 1 > MAX_READ_CHARS and out_lines:
                truncated = True
                break
            out_lines.append(ln)
            chars += len(ln) + 1
            actual_end = i + 1
        header = f"Document ({ext}): {p} (lines {start_line}-{actual_end} of {total}, {_format_size(p.stat().st_size)})"
        if actual_end < total:
            header += f" — call read_file with start_line={actual_end + 1} for more"
        if truncated:
            header += " [char-capped]"

        blocks = []
        img_note_lines: list[str] = []
        if start_line == 1:
            img_info = doc_vision.extract_office_images(p, max_images=3, max_side=1024)
            if img_info["total"] > 0:
                cat_parts = [
                    f"#{c['index']} {c['label']} ({c['orig_size'][0]}x{c['orig_size'][1]})"
                    for c in img_info["catalog"][:16]
                ]
                img_note_lines.append(
                    f"Embedded images ({img_info['total']} total; attached first {len(img_info['images'])} to Vision): "
                    + ", ".join(cat_parts)
                )
                if img_info["total"] > len(img_info["images"]):
                    img_note_lines.append("Call read_file(path=..., image_index=N, region=[x1,y1,x2,y2]) to view/zoom any image.")
                for im_item in img_info["images"]:
                    blocks.append({
                        "type": "image",
                        "data": base64.b64encode(im_item["bytes"]).decode("ascii"),
                        "mimeType": im_item["mime"],
                    })
            elif img_info["skipped_vector"] > 0:
                img_note_lines.append(f"(Document contains {img_info['skipped_vector']} vector EMF/WMF/SVG media item(s) not directly rasterizable.)")

        body_parts = [header] + img_note_lines + out_lines
        return [{"type": "text", "text": "\n".join(body_parts)}] + blocks, False

    # ZIP archive listing + optional direct entry inspection (text, images, or PDF inside ZIP!)
    if ext == ".zip":
        entry_name = str(args.get("entry") or "").strip()
        with zipfile.ZipFile(p, "r") as zf:
            if entry_name:
                names = zf.namelist()
                if entry_name not in names:
                    # Match case-insensitively or by slash normalization
                    norm_req = entry_name.replace("\\", "/").lstrip("/")
                    matched = next((n for n in names if n.replace("\\", "/").lstrip("/").lower() == norm_req.lower()), None)
                    if matched is None:
                        raise FileNotFoundError(f"ZIP entry {entry_name!r} not found in {p}")
                    entry_name = matched
                info_z = zf.getinfo(entry_name)
                if info_z.file_size > 25_000_000:
                    raise ValueError(f"ZIP entry {entry_name!r} exceeds 25 MB direct read limit.")
                raw_entry = zf.read(entry_name)
                eext = Path(entry_name).suffix.lower()
                if eext in IMAGE_EXTS:
                    enc = doc_vision.encode_image_bytes(
                        raw_entry,
                        max_side=1024,
                        min_side=1,
                        region=region,
                        prefer_png=(region is not None or eext == ".png"),
                    )
                    if enc is None:
                        raise RuntimeError(f"Could not decode image entry {entry_name!r} in {p}")
                    out_b, mime, out_sz, orig_sz = enc
                    b64 = base64.b64encode(out_b).decode("ascii")
                    return [
                        {"type": "text", "text": f"ZIP image entry: {p} :: {entry_name} ({orig_sz[0]}x{orig_sz[1]} -> {out_sz[0]}x{out_sz[1]})"},
                        {"type": "image", "data": b64, "mimeType": mime},
                    ], False
                if eext in PDF_EXTS:
                    with tempfile.TemporaryDirectory(prefix="polystrata_zip_pdf_") as td:
                        tmp_pdf = Path(td) / (Path(entry_name).name or "entry.pdf")
                        tmp_pdf.write_bytes(raw_entry)
                        sub_args = dict(args, path=str(tmp_pdf))
                        sub_args.pop("entry", None)
                        return tool_read_file(sub_args)
                if b"\x00" in raw_entry[:4096]:
                    return [{"type": "text", "text": f"Binary ZIP entry: {p} :: {entry_name} ({_format_size(len(raw_entry))})"}], False
                e_lines = raw_entry.decode("utf-8", errors="replace").splitlines()
                tot_e = len(e_lines)
                s_i = min(start_line - 1, tot_e)
                e_i = min(end_line, tot_e)
                shown = [f"{i + 1}: {e_lines[i]}" for i in range(s_i, e_i)]
                return [{"type": "text", "text": f"ZIP entry: {p} :: {entry_name} (lines {start_line}-{e_i} of {tot_e})\n" + "\n".join(shown)}], False

            infos = zf.infolist()
            out_lines = [f"ZIP archive: {p} ({len(infos)} entries, {_format_size(p.stat().st_size)})"]
            out_lines.append("Tip: call read_file(path=..., entry='<filename>') to view any image, PDF, or text file inside directly.")
            for inf in infos[:150]:
                iext = Path(inf.filename).suffix.lower()
                tag = " [image]" if iext in IMAGE_EXTS else (" [pdf]" if iext in PDF_EXTS else "")
                out_lines.append(f"  {inf.filename} ({_format_size(inf.file_size)}){tag}")
            if len(infos) > 150:
                out_lines.append(f"  ... and {len(infos) - 150} more entries")
        return [{"type": "text", "text": "\n".join(out_lines)}], False

    # Detect binary files early
    head = p.read_bytes()[:4096]
    if b"\x00" in head:
        return [{
            "type": "text",
            "text": f"Binary file: {p} ({_format_size(p.stat().st_size)}). Cannot read as text.",
        }], False

    text = p.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    total = len(lines)
    if total == 0:
        return [{"type": "text", "text": f"File: {p} (0 lines, empty)"}], False

    s_idx = min(start_line - 1, total)
    e_idx = min(end_line, total)
    out_lines: list[str] = []
    chars = 0
    truncated = False
    actual_end = s_idx
    for i in range(s_idx, e_idx):
        ln = f"{i + 1}: {lines[i]}"
        if chars + len(ln) + 1 > MAX_READ_CHARS and out_lines:
            truncated = True
            break
        out_lines.append(ln)
        chars += len(ln) + 1
        actual_end = i + 1

    header = f"File: {p} (showing lines {start_line}-{actual_end} of {total}, {_format_size(p.stat().st_size)})"
    if actual_end < total:
        header += f" — call read_file with start_line={actual_end + 1} for more"
    if truncated:
        header += " [char-capped]"
    return [{"type": "text", "text": header + "\n" + "\n".join(out_lines)}], False


def tool_list_dir(args: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    base_dir, _ = _ctx_base_and_roots(args)
    raw_p = str(args.get("path") or "").strip()
    p = _resolve_path(raw_p, base_dir=base_dir) if raw_p else base_dir
    if not p.exists():
        raise FileNotFoundError(f"Directory not found: {p}")
    if not p.is_dir():
        raise NotADirectoryError(f"Not a directory: {p}")

    pattern = str(args.get("pattern") or "").strip()
    recursive = bool(args.get("recursive", False))
    max_entries = min(max(1, int(args.get("max_entries") or MAX_LIST_ENTRIES)), 400)

    entries: list[str] = []
    truncated = False

    if not recursive:
        children = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        for item in children:
            if pattern and not fnmatch.fnmatch(item.name.lower(), pattern.lower()):
                continue
            if len(entries) >= max_entries:
                truncated = True
                break
            try:
                st = item.stat()
                if item.is_dir():
                    entries.append(f"[DIR]  {item.name}\\")
                else:
                    entries.append(f"[FILE] {item.name}  ({_format_size(st.st_size)})")
            except OSError:
                entries.append(f"[?]    {item.name}")
    else:
        for root, dirs, files in os.walk(p):
            dirs[:] = sorted([d for d in dirs if d not in SKIP_DIRS], key=str.lower)
            rel_root = Path(root).relative_to(p)
            for fname in sorted(files, key=str.lower):
                if pattern and not fnmatch.fnmatch(fname.lower(), pattern.lower()):
                    continue
                if len(entries) >= max_entries:
                    truncated = True
                    break
                full = Path(root) / fname
                rel = str(rel_root / fname) if str(rel_root) != "." else fname
                try:
                    sz = _format_size(full.stat().st_size)
                except OSError:
                    sz = "?"
                entries.append(f"{rel}  ({sz})")
            if truncated:
                break

    hdr = f"Directory: {p} ({len(entries)} entries" + (f", pattern={pattern!r}" if pattern else "") + (
        ", recursive" if recursive else "") + ("; truncated" if truncated else "") + ")"
    body = "\n".join(entries) if entries else "(empty / no matching entries)"
    return [{"type": "text", "text": hdr + "\n" + body}], False


def tool_grep_search(args: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    query = str(args.get("query") or "")
    if not query:
        raise ValueError("query is required")
    base_dir, _ = _ctx_base_and_roots(args)
    raw_p = str(args.get("path") or "").strip()
    p = _resolve_path(raw_p, base_dir=base_dir) if raw_p else base_dir
    if not p.exists():
        raise FileNotFoundError(f"Path not found: {p}")

    is_regex = bool(args.get("is_regex", False))
    case_sensitive = bool(args.get("case_sensitive", False))
    file_pattern = str(args.get("file_pattern") or "").strip()
    max_matches = min(max(1, int(args.get("max_matches") or MAX_GREP_MATCHES)), 200)

    flags = 0 if case_sensitive else re.IGNORECASE
    rx = re.compile(query if is_regex else re.escape(query), flags)

    matches: list[str] = []
    files_scanned = 0
    truncated = False

    def scan_file(fp: Path) -> None:
        nonlocal files_scanned, truncated
        if truncated:
            return
        try:
            st = fp.stat()
            if st.st_size > 8 * 1024 * 1024:  # skip >8 MB files
                return
            head = fp.read_bytes()[:2048]
            if b"\x00" in head:
                return
            files_scanned += 1
            text = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        rel = str(fp.relative_to(p)) if p.is_dir() else fp.name
        for idx, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                snippet = line.strip()
                if len(snippet) > 220:
                    snippet = snippet[:220] + "…"
                matches.append(f"{rel}:{idx}: {snippet}")
                if len(matches) >= max_matches:
                    truncated = True
                    return

    if p.is_file():
        scan_file(p)
    else:
        for root, dirs, files in os.walk(p):
            dirs[:] = sorted([d for d in dirs if d not in SKIP_DIRS], key=str.lower)
            for fname in sorted(files, key=str.lower):
                if file_pattern and not fnmatch.fnmatch(fname.lower(), file_pattern.lower()):
                    continue
                if Path(fname).suffix.lower() in IMAGE_EXTS | {".gguf", ".bin", ".exe", ".dll", ".pyd", ".zip", ".7z", ".mp4", ".blend"}:
                    continue
                scan_file(Path(root) / fname)
                if truncated:
                    break
            if truncated:
                break

    hdr = f"Grep {query!r} in {p} — {len(matches)} matches across {files_scanned} files" + (
        " (truncated)" if truncated else "")
    return [{"type": "text", "text": hdr + ("\n" + "\n".join(matches) if matches else "\n(no matches)")}], False


def tool_write_file(args: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    base_dir, extra_roots = _ctx_base_and_roots(args)
    p = _resolve_path(args.get("path", ""), base_dir=base_dir)
    _check_writable(p, extra_roots=extra_roots, policy_approved=bool(args.get("_policy_approved")))
    overwrite = bool(args.get("overwrite", False))
    append = bool(args.get("append", False))
    if overwrite and append:
        raise ValueError("Cannot set both overwrite=true and append=true")

    confirm_draft = str(args.get("confirm_draft") or "").strip()
    if confirm_draft:
        if confirm_draft not in _PENDING_DRAFTS:
            raise ValueError(
                f"Unknown or expired confirm_draft='{confirm_draft}'. Pass content directly instead."
            )
        content = _PENDING_DRAFTS[confirm_draft]
    else:
        raw_content = args.get("content")
        if raw_content is None:
            raise ValueError("Either content or confirm_draft is required")
        content = str(raw_content)

    existed = p.exists()
    if existed and not overwrite and not append:
        did = confirm_draft or hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()[:6]
        if did not in _PENDING_DRAFTS:
            if len(_PENDING_DRAFTS) >= _MAX_PENDING_DRAFTS:
                oldest = next(iter(_PENDING_DRAFTS))
                _PENDING_DRAFTS.pop(oldest, None)
            _PENDING_DRAFTS[did] = content
        existing_sz = _format_size(p.stat().st_size)
        new_lines = content.count("\n") + (1 if content else 0)
        new_sz = _format_size(len(content.encode("utf-8", "replace")))
        raise FileExistsError(
            f"File already exists ({existing_sz}): {p}\n"
            f"Your new content ({new_lines} lines, {new_sz}) was cached in memory as draft_id=\"{did}\".\n"
            f"Do NOT rewrite content! Apply it immediately with a tiny call:\n"
            f"  - Overwrite this file: write_file(path=\"{p}\", confirm_draft=\"{did}\", overwrite=true)\n"
            f"  - Or save under a new name: write_file(path=\"<new_path>\", confirm_draft=\"{did}\")"
        )

    before_text = ""
    if existed:
        try:
            before_text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            before_text = ""

    p.parent.mkdir(parents=True, exist_ok=True)
    if append:
        with p.open("a", encoding="utf-8", newline="") as f:
            f.write(content)
        action = "Appended"
        after_text = before_text + content
    else:
        p.write_text(content, encoding="utf-8")
        action = "Overwrote" if existed else "Created"
        after_text = content
    if confirm_draft:
        _PENDING_DRAFTS.pop(confirm_draft, None)
    did, added, removed = _save_diff_record(p, action.lower(), before_text, after_text, existed=existed)
    lines = content.count("\n") + (1 if content else 0)
    diff_tag = f" (+{added} -{removed}) [diff:{did}]" if did else f" (+{added} -{removed})"
    return [{"type": "text", "text": f"{action} {p} ({lines} lines, {_format_size(p.stat().st_size)}){diff_tag}"}], False


def tool_edit_file(args: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    base_dir, extra_roots = _ctx_base_and_roots(args)
    p = _resolve_path(args.get("path", ""), base_dir=base_dir)
    _check_writable(p, extra_roots=extra_roots, policy_approved=bool(args.get("_policy_approved")))
    if not p.exists():
        raise FileNotFoundError(f"File not found: {p}")
    target = args.get("target")
    replacement = args.get("replacement")
    if target is None or replacement is None:
        raise ValueError("Both target and replacement are required")
    target = str(target)
    replacement = str(replacement)
    if not target:
        raise ValueError("target must be non-empty")
    replace_all = bool(args.get("replace_all", False))

    text = p.read_text(encoding="utf-8")
    count = text.count(target)
    if count == 0:
        raise ValueError(
            f"Target text not found in {p}. Read the relevant lines with read_file first to match exact whitespace."
        )
    if count > 1 and not replace_all:
        raise ValueError(
            f"Target text appears {count} times in {p}. Include more surrounding context lines to make it unique, or set replace_all=true."
        )

    new_text = text.replace(target, replacement) if replace_all else text.replace(target, replacement, 1)
    p.write_text(new_text, encoding="utf-8")
    did, added, removed = _save_diff_record(p, "edit", text, new_text, existed=True)
    replaced = count if replace_all else 1
    diff_tag = f" (+{added} -{removed}) [diff:{did}]" if did else f" (+{added} -{removed})"
    return [{"type": "text", "text": f"Edited {p}: applied {replaced} replacement(s) ({_format_size(p.stat().st_size)}){diff_tag}"}], False


TOOL_DEFS = [
    {
        "name": "read_file",
        "description": (
            "Read a local text/code/config file, PDF (with Vision page renders + metadata), Office/eBook doc "
            "(.docx/.xlsx/.pptx/.odt/.ods/.odp/.epub/.fb2 with embedded Vision images), ZIP archive/entry, "
            "view or zoom an image in Vision, or sample up to 4 video frames."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path or path relative to the active workspace."},
                "start_line": {"type": "integer", "description": "1-based start line for text/docs (default 1)."},
                "end_line": {"type": "integer", "description": "1-based inclusive end line (up to 600 lines/call)."},
                "page": {"type": "integer", "description": "PDF: 1-based page number to render to Vision."},
                "pages": {"type": "string", "description": "PDF: page range/list to render (e.g. '1-3', '4,6', max 4)."},
                "image_index": {"type": "integer", "description": "Office/eBook: 1-based embedded image index to view/zoom."},
                "region": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Normalized crop [x1,y1,x2,y2] (0..1, top-left origin) to zoom into images, PDF pages, or doc images.",
                },
                "entry": {"type": "string", "description": "ZIP: optional archive member path to read/view directly."},
                "start_sec": {"type": "number", "description": "Video: optional start timestamp in seconds."},
                "end_sec": {"type": "number", "description": "Video: optional end timestamp in seconds."},
                "frames": {"type": "integer", "description": "Video: frames to sample (1-4, default 4)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "list_dir",
        "description": "List files and folders in a local directory with optional glob filter and recursion.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path (defaults to active workspace if relative)."},
                "pattern": {"type": "string", "description": "Optional filename glob filter, e.g. '*.py'."},
                "recursive": {"type": "boolean", "description": "Recurse into subdirectories (default false)."},
                "max_entries": {"type": "integer", "description": "Max entries to return (default 150, max 400)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "grep_search",
        "description": "Search for a text substring or regex across a file or directory tree, returning paths and line numbers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Text substring or regex pattern."},
                "path": {"type": "string", "description": "File or directory to search inside."},
                "is_regex": {"type": "boolean", "description": "Treat query as regex (default false)."},
                "case_sensitive": {"type": "boolean", "description": "Case-sensitive search (default false)."},
                "file_pattern": {"type": "string", "description": "Optional filename glob filter, e.g. '*.py'."},
                "max_matches": {"type": "integer", "description": "Max matches to return (default 80)."},
            },
            "required": ["query", "path"],
        },
    },
    {
        "name": "write_file",
        "description": (
            "Create, overwrite, or append to a text file inside allowed workspace roots (creates parent dirs). "
            "If blocked because the target exists with overwrite=false, content is cached under a short draft_id for instant confirm_draft."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Target file path inside an allowed workspace root."},
                "content": {"type": "string", "description": "Text content to write (omit when using confirm_draft)."},
                "confirm_draft": {"type": "string", "description": "Cached draft_id from a prior blocked write_file call."},
                "overwrite": {"type": "boolean", "description": "Overwrite existing file (default false)."},
                "append": {"type": "boolean", "description": "Append to end of file (default false)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "edit_file",
        "description": "Surgically replace an exact target substring in an existing text file inside allowed workspace roots.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to existing file inside an allowed workspace root."},
                "target": {"type": "string", "description": "Exact existing text to replace (including whitespace)."},
                "replacement": {"type": "string", "description": "Replacement text (empty string to delete)."},
                "replace_all": {"type": "boolean", "description": "Replace all occurrences instead of requiring uniqueness (default false)."},
            },
            "required": ["path", "target", "replacement"],
        },
    },
]

HANDLERS = {
    "read_file": tool_read_file,
    "list_dir": tool_list_dir,
    "grep_search": tool_grep_search,
    "write_file": tool_write_file,
    "edit_file": tool_edit_file,
}


def send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        if method == "initialize":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            })
        elif method == "notifications/initialized":
            continue
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFS}})
        elif method == "tools/call":
            tname = params.get("name", "")
            raw_targs = params.get("arguments") or {}
            targs = {k: v for k, v in raw_targs.items() if not str(k).startswith("_")} if isinstance(raw_targs, dict) else {}
            fn = HANDLERS.get(tname)
            if fn is None:
                send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Unknown tool: {tname}"}],
                        "isError": True,
                    },
                })
                continue

            try:
                blocks, is_err = fn(targs)
            except Exception as exc:
                blocks, is_err = [{"type": "text", "text": f"Error: {exc}"}], True

            blocks, is_err = LOOP_GUARD.observe(tname, targs, blocks, is_err)
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": blocks, "isError": is_err},
            })
        elif req_id is not None:
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            })


if __name__ == "__main__":
    main()
