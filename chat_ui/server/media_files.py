"""HTTP Range streaming, document/archive previews, uploads, video frames, and vision prep."""
from __future__ import annotations

import base64
import csv
import hashlib
import html as _html
import io
import json
import mimetypes
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler
from pathlib import Path

try:
    from PIL import Image as _PILImage  # type: ignore
    _HAS_PIL = True
except Exception:
    _HAS_PIL = False

import doc_vision

from .chats_store import _save_data_image_to_dir
from .config import (
    ARCHIVE_EXTS,
    AUDIO_EXTS,
    IMAGE_EXTS,
    MAX_UPLOAD_BYTES,
    MODEL3D_EXTS,
    OFFICE_EXTS,
    PDF_EXTS,
    TEXT_EXTS,
    TEXT_NAMES,
    VIDEO_EXTS,
    _chat_dir,
    _fmt_duration,
    _fmt_size,
    _resolve_local_media_url,
    _safe_bucket,
    _safe_chat_id,
    _safe_stem_ext,
    log,
)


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
