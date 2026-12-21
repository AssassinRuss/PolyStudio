"""Unified visual document & image extraction helpers for PolyStudio.

Single source of truth shared across:
- chat_ui/chat_server.py   (chat file uploads -> Vision page/image previews)
- chat_ui/workspace_fs_mcp.py (read_file -> PDF pages, Office embedded images, image region zoom)
- chat_ui/websearch_mcp.py (online PDF/image viewing & region zoom)

Supports:
- PDF vector/raster page rendering via pypdfium2 (fast native PDFium, zero Poppler)
  with native page-level crop for high-DPI detail zoom on A3/A2/A1 CAD drawings.
- PDF metadata extraction (CAD fields like KOMPAS-3D /Name, /Material, /Mass, /Designation)
  and broken font/mojibake/scan detection.
- Office & eBook text + embedded raster image extraction (.docx, .pptx, .xlsx, .odt, .ods, .odp, .epub, .fb2)
  with slide/document ordering, tiny-icon filtering, deduplication, and region zoom.
- Raster image EXIF auto-orientation, normalized region=[x1, y1, x2, y2] cropping,
  and crisp PNG/JPEG encoding for Vision (strata-vision mmproj).
"""
from __future__ import annotations

import base64
import hashlib
import io
import logging
import os
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

# Silence noisy pypdf CMap/ToUnicode warnings on CAD/KOMPAS-3D PDFs (thousands of lines per page)
logging.getLogger("pypdf").setLevel(logging.ERROR)
logging.getLogger("pypdf._cmap").setLevel(logging.ERROR)

try:
    from PIL import Image as _PILImage, ImageOps as _PILImageOps
    HAS_PIL = True
except Exception:
    _PILImage = None  # type: ignore
    _PILImageOps = None  # type: ignore
    HAS_PIL = False

try:
    from pypdf import PdfReader as _PdfReader  # type: ignore
    HAS_PYPDF = True
except Exception:
    _PdfReader = None  # type: ignore
    HAS_PYPDF = False

try:
    import pypdfium2 as _pdfium  # type: ignore
    HAS_PDFIUM = True
except Exception:
    _pdfium = None  # type: ignore
    HAS_PDFIUM = False

RASTER_IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".ico", ".avif",
}
OFFICE_DOC_EXTS = {
    ".docx", ".pptx", ".xlsx", ".odt", ".ods", ".odp", ".epub", ".fb2",
}
PDF_EXTS = {".pdf"}

_MOJIBAKE_SEQ_RE = re.compile(
    r"(?:Ñ[\u0080-\u00bf\u2014\u2018-\u203a]|Ð[\u0080-\u00bf]|â€[¢™œ”¦]|"
    r"—[°¾¿µ»†‰‚”˜¡š⁄•…‡„–—]|[\ufffd])"
)
_SUSPICIOUS_CHAR_RE = re.compile(r"[\u00c0-\u00ff\uac00-\ud7af\ufffd]")


def parse_region(raw: Any) -> tuple[float, float, float, float] | None:
    """Parse normalized crop region [x1, y1, x2, y2] in 0..1 (or 0..100%).

    Origin is top-left: x1 < x2 (left..right), y1 < y2 (top..bottom).
    """
    if raw is None or raw == "":
        return None
    vals: list[float] = []
    if isinstance(raw, str):
        parts = [p.strip() for p in re.split(r"[\s,;]+", raw.strip("[]() ")) if p.strip()]
        if len(parts) != 4:
            return None
        try:
            vals = [float(p) for p in parts]
        except ValueError:
            return None
    elif isinstance(raw, (list, tuple)) and len(raw) == 4:
        try:
            vals = [float(v) for v in raw]
        except (TypeError, ValueError):
            return None
    else:
        return None

    # Allow 0..100 percentage input seamlessly
    if any(v > 1.0 for v in vals) and all(0.0 <= v <= 100.0 for v in vals):
        vals = [v / 100.0 for v in vals]

    x1, y1, x2, y2 = (max(0.0, min(1.0, v)) for v in vals)
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1
    if (x2 - x1) < 0.01 or (y2 - y1) < 0.01:
        return None
    # Treat full-frame [0, 0, 1, 1] as no-op
    if x1 <= 0.002 and y1 <= 0.002 and x2 >= 0.998 and y2 >= 0.998:
        return None
    return (round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4))


def encode_pil_image(
    im: Any,
    *,
    max_side: int = 1024,
    region: tuple[float, float, float, float] | None = None,
    prefer_png: bool = False,
    jpeg_quality: int = 90,
    bg_rgb: tuple[int, int, int] = (255, 255, 255),
) -> tuple[bytes, str, tuple[int, int], tuple[int, int]]:
    """Orient, optionally crop, resize, and encode a PIL image for Vision.

    Returns (encoded_bytes, mime_type, final_size, original_size).
    """
    if not HAS_PIL:
        raise RuntimeError("Pillow is not installed")
    try:
        im = _PILImageOps.exif_transpose(im)
    except Exception:
        pass

    orig_w, orig_h = im.size
    work = im
    if region is not None:
        x1, y1, x2, y2 = region
        left = max(0, min(orig_w - 1, int(round(x1 * orig_w))))
        top = max(0, min(orig_h - 1, int(round(y1 * orig_h))))
        right = max(left + 1, min(orig_w, int(round(x2 * orig_w))))
        bottom = max(top + 1, min(orig_h, int(round(y2 * orig_h))))
        work = work.crop((left, top, right, bottom))

    # Flatten transparency onto clean white/specified background (critical for diagrams/CAD PNGs)
    if work.mode in ("RGBA", "LA") or (work.mode == "P" and "transparency" in work.info):
        rgba = work.convert("RGBA")
        bg = _PILImage.new("RGB", rgba.size, bg_rgb)
        bg.paste(rgba, mask=rgba.split()[-1])
        work = bg
    elif work.mode != "RGB":
        work = work.convert("RGB")

    if max_side > 0 and max(work.size) > max_side:
        work = work.copy()
        work.thumbnail((max_side, max_side), _PILImage.Resampling.LANCZOS)

    out_size = work.size
    if prefer_png:
        buf = io.BytesIO()
        work.save(buf, format="PNG", optimize=True)
        png_bytes = buf.getvalue()
        if len(png_bytes) <= 950_000:
            return png_bytes, "image/png", out_size, (orig_w, orig_h)

    buf = io.BytesIO()
    work.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
    return buf.getvalue(), "image/jpeg", out_size, (orig_w, orig_h)


def encode_image_bytes(
    raw: bytes,
    *,
    max_side: int = 1024,
    min_side: int = 16,
    region: tuple[float, float, float, float] | None = None,
    prefer_png: bool = False,
    jpeg_quality: int = 90,
) -> tuple[bytes, str, tuple[int, int], tuple[int, int]] | None:
    """Decode raw raster bytes and encode for Vision; returns None if unreadable or too small."""
    if not HAS_PIL or not raw:
        return None
    try:
        with _PILImage.open(io.BytesIO(raw)) as im:
            if min(im.size) < min_side:
                return None
            return encode_pil_image(
                im,
                max_side=max_side,
                region=region,
                prefer_png=prefer_png,
                jpeg_quality=jpeg_quality,
            )
    except Exception:
        return None


def detect_garbled_pdf_text(text: str) -> tuple[bool, str]:
    """Detect whether extracted PDF text is empty (scanned) or has broken font encoding (mojibake)."""
    cleaned = re.sub(r"---\s*Page\s+\d+/\d+\s*---", "", text or "").strip()
    non_ws = re.sub(r"\s+", "", cleaned)
    if len(non_ws) < 20:
        return True, "no extractable text layer (scanned or vector-only page)"

    seq_hits = len(_MOJIBAKE_SEQ_RE.findall(cleaned))
    if seq_hits >= 5:
        return True, "broken font encoding / missing ToUnicode table (garbled Cyrillic/symbols)"

    susp_chars = len(_SUSPICIOUS_CHAR_RE.findall(non_ws))
    ratio = susp_chars / max(1, len(non_ws))
    # Pure Western European languages use accented Latin chars without Russian/mojibake markers;
    # flag only when paired with mojibake sequences or unusually dense Latin-1 symbols/Hangul/FFFD.
    if ("\ufffd" in non_ws and non_ws.count("\ufffd") >= 4) or (ratio >= 0.14 and seq_hits >= 2) or ratio >= 0.25:
        return True, "damaged PDF font encoding (missing ToUnicode CMap)"
    return False, ""


def extract_pdf_metadata(reader: Any) -> dict[str, str]:
    """Extract clean human-readable + CAD metadata (KOMPAS-3D, SolidWorks, AutoCAD, Word)."""
    meta_raw = getattr(reader, "metadata", None) or {}
    if not isinstance(meta_raw, dict):
        try:
            meta_raw = dict(meta_raw)
        except Exception:
            meta_raw = {}

    wanted = [
        ("/Name", "Name"),
        ("/Title", "Title"),
        ("/Designation", "Designation"),
        ("/Material", "Material"),
        ("/Mass", "Mass"),
        ("/Subject", "Subject"),
        ("/Author", "Author"),
        ("/Creator", "Creator"),
    ]
    out: dict[str, str] = {}
    for key, label in wanted:
        val = meta_raw.get(key)
        if val is None:
            continue
        s = str(val).strip()
        # KOMPAS-3D appends "$|$|$|$|$|$|" padding to /Designation
        s = re.sub(r"(?:\$\|)+\$?$", "", s).strip()
        s = re.sub(r"\s+", " ", s)
        if s and len(s) <= 200:
            out[label] = s
    return out


def format_pdf_metadata(meta: dict[str, str]) -> str:
    if not meta:
        return ""
    return "PDF Metadata: " + " | ".join(f"{k}={v}" for k, v in meta.items())


def parse_page_spec(
    *,
    page: int | None = None,
    pages: str | list[int] | None = None,
    total_pages: int = 1,
    default_limit: int = 3,
    max_pages: int = 4,
) -> list[int]:
    """Resolve 1-based page numbers from `page` or `pages` spec (e.g. '1-3', '2,5')."""
    total = max(1, int(total_pages or 1))
    picked: list[int] = []

    def _add(p: int) -> None:
        if 1 <= p <= total and p not in picked:
            picked.append(p)

    if page is not None:
        try:
            _add(int(page))
        except (TypeError, ValueError):
            pass

    if pages is not None:
        if isinstance(pages, (list, tuple)):
            for item in pages:
                try:
                    _add(int(item))
                except (TypeError, ValueError):
                    pass
        else:
            s = str(pages).strip()
            for tok in re.split(r"[,;\s]+", s):
                if not tok:
                    continue
                if "-" in tok:
                    ab = tok.split("-", 1)
                    try:
                        a, b = int(ab[0]), int(ab[1])
                        if a > b:
                            a, b = b, a
                        for p in range(max(1, a), min(total, b) + 1):
                            _add(p)
                            if len(picked) >= max_pages:
                                break
                    except ValueError:
                        continue
                else:
                    try:
                        _add(int(tok))
                    except ValueError:
                        continue
                if len(picked) >= max_pages:
                    break

    if not picked:
        lim = min(total, max(1, min(default_limit, max_pages)))
        picked = list(range(1, lim + 1))

    return picked[:max_pages]


def extract_pdf_text_and_meta(
    path: Path,
    *,
    max_chars: int = 48_000,
    page_numbers: list[int] | None = None,
) -> dict[str, Any]:
    """Extract PDF page count, metadata, text, and garbled-encoding diagnostics."""
    result: dict[str, Any] = {
        "pages": 0,
        "metadata": {},
        "meta_line": "",
        "text": "",
        "truncated": False,
        "garbled": False,
        "garbled_reason": "",
        "page_texts": [],
    }
    if not HAS_PYPDF:
        # Fallback page count via pypdfium2 if pypdf is missing
        if HAS_PDFIUM:
            try:
                doc = _pdfium.PdfDocument(str(path))
                try:
                    result["pages"] = len(doc)
                finally:
                    doc.close()
            except Exception:
                pass
        return result

    try:
        reader = _PdfReader(str(path))
        total_pages = len(reader.pages)
        result["pages"] = total_pages
        meta = extract_pdf_metadata(reader)
        result["metadata"] = meta
        result["meta_line"] = format_pdf_metadata(meta)

        indices = (
            [p - 1 for p in page_numbers if 1 <= p <= total_pages]
            if page_numbers
            else list(range(total_pages))
        )
        chunks: list[str] = []
        page_texts: list[tuple[int, str]] = []
        total_c = 0
        truncated = False
        for i in indices:
            try:
                txt = (reader.pages[i].extract_text() or "").strip()
            except Exception:
                txt = ""
            page_texts.append((i + 1, txt))
            if not txt:
                continue
            part = f"--- Page {i + 1}/{total_pages} ---\n{txt}\n"
            if total_c + len(part) > max_chars:
                rem = max(0, max_chars - total_c)
                if rem > 120:
                    chunks.append(part[:rem] + "\n…[truncated]")
                truncated = True
                break
            chunks.append(part)
            total_c += len(part)

        full_text = "\n".join(chunks).strip()
        garbled, reason = detect_garbled_pdf_text(full_text)
        result["text"] = full_text
        result["truncated"] = truncated
        result["garbled"] = garbled
        result["garbled_reason"] = reason
        result["page_texts"] = page_texts
        return result
    except Exception:
        return result


def render_pdf_pages(
    path: Path,
    page_numbers: list[int] | None = None,
    *,
    max_side: int = 1024,
    region: tuple[float, float, float, float] | None = None,
    prefer_png: bool = True,
    max_pages: int = 4,
) -> tuple[int, list[dict[str, Any]]]:
    """Render selected 1-based PDF pages via pypdfium2 (with optional high-DPI region crop).

    Returns (total_pages, rendered_list) where each item has:
      page, total_pages, bytes, mime, ext, size, page_pt, region, scale.
    """
    if not HAS_PDFIUM or not HAS_PIL:
        return 0, []

    doc = _pdfium.PdfDocument(str(path))
    rendered: list[dict[str, Any]] = []
    try:
        total_pages = len(doc)
        if total_pages <= 0:
            return 0, []
        targets = parse_page_spec(
            pages=page_numbers,
            total_pages=total_pages,
            default_limit=min(total_pages, max_pages),
            max_pages=max_pages,
        )
        for pno in targets:
            page = doc[pno - 1]
            try:
                w_pt, h_pt = page.get_size()
                w_pt = max(1.0, float(w_pt))
                h_pt = max(1.0, float(h_pt))
                if region is not None:
                    x1, y1, x2, y2 = region
                    # PDFium crop=(left, bottom, right, top) trims margins from page edges (origin bottom-left)
                    crop_margins = (
                        x1 * w_pt,
                        (1.0 - y2) * h_pt,
                        (1.0 - x2) * w_pt,
                        y1 * h_pt,
                    )
                    crop_w = max(1.0, (x2 - x1) * w_pt)
                    crop_h = max(1.0, (y2 - y1) * h_pt)
                    scale = min(5.0, max(1.0, float(max_side) / max(crop_w, crop_h)))
                    pil_im = page.render(scale=scale, crop=crop_margins).to_pil()
                else:
                    scale = min(3.0, max(0.5, float(max_side) / max(w_pt, h_pt)))
                    pil_im = page.render(scale=scale).to_pil()
            finally:
                page.close()

            out_bytes, mime, out_size, _ = encode_pil_image(
                pil_im,
                max_side=max_side,
                region=None,  # already natively cropped by PDFium!
                prefer_png=prefer_png,
                jpeg_quality=92,
            )
            rendered.append({
                "page": pno,
                "total_pages": total_pages,
                "bytes": out_bytes,
                "mime": mime,
                "ext": ".png" if mime == "image/png" else ".jpg",
                "size": out_size,
                "page_pt": (round(w_pt, 1), round(h_pt, 1)),
                "region": region,
                "scale": round(scale, 2),
            })
        return total_pages, rendered
    finally:
        doc.close()


def _office_pptx_image_order(zf: zipfile.ZipFile, names: list[str]) -> list[tuple[str, str]]:
    """Return ordered [(zip_member, label)] for PPTX media mapped to slide numbers."""
    slides = sorted(
        [n for n in names if re.match(r"^ppt/slides/slide\d+\.xml$", n)],
        key=lambda s: int(re.search(r"(\d+)", s).group(1)),
    )
    name_set = set(names)
    ordered: list[tuple[str, str]] = []
    seen: set[str] = set()
    for idx, sn in enumerate(slides, 1):
        rels_path = f"ppt/slides/_rels/{Path(sn).name}.rels"
        if rels_path not in name_set:
            continue
        try:
            root = ET.fromstring(zf.read(rels_path))
            for rel in root:
                if not rel.tag.endswith("}Relationship"):
                    continue
                target = str(rel.attrib.get("Target") or "").strip()
                if not target or target.startswith(("http://", "https://")):
                    continue
                resolved = posixpath.normpath(posixpath.join("ppt/slides", target)).lstrip("/")
                if resolved in name_set and resolved.startswith("ppt/media/") and resolved not in seen:
                    seen.add(resolved)
                    ordered.append((resolved, f"Slide {idx}: {Path(resolved).name}"))
        except Exception:
            continue
    for n in sorted(names):
        if n.startswith("ppt/media/") and n not in seen:
            seen.add(n)
            ordered.append((n, Path(n).name))
    return ordered


def _office_docx_image_order(zf: zipfile.ZipFile, names: list[str]) -> list[tuple[str, str]]:
    """Return ordered [(zip_member, label)] for DOCX media following document.xml.rels order."""
    name_set = set(names)
    ordered: list[tuple[str, str]] = []
    seen: set[str] = set()
    rels_path = "word/_rels/document.xml.rels"
    if rels_path in name_set:
        try:
            root = ET.fromstring(zf.read(rels_path))
            for rel in root:
                if not rel.tag.endswith("}Relationship"):
                    continue
                target = str(rel.attrib.get("Target") or "").strip()
                if not target or target.startswith(("http://", "https://")):
                    continue
                resolved = posixpath.normpath(posixpath.join("word", target)).lstrip("/")
                if resolved in name_set and resolved.startswith("word/media/") and resolved not in seen:
                    seen.add(resolved)
                    ordered.append((resolved, Path(resolved).name))
        except Exception:
            pass
    for n in sorted(names):
        if n.startswith("word/media/") and n not in seen:
            seen.add(n)
            ordered.append((n, Path(n).name))
    return ordered


def extract_office_images(
    path: Path,
    *,
    max_images: int = 4,
    image_index: int | None = None,
    max_side: int = 1024,
    region: tuple[float, float, float, float] | None = None,
    min_dim: int = 48,
) -> dict[str, Any]:
    """Extract embedded raster images from Office/eBook files (.docx/.pptx/.xlsx/.odt/.ods/.odp/.epub/.fb2).

    Filters tiny decorative icons (< min_dim) and byte-identical duplicates.
    Returns:
      {
        "total": int,              # total unique usable raster images in document
        "skipped_vector": int,     # count of unsupported EMF/WMF/SVG media inside doc
        "catalog": [{"index": 1, "label": ..., "orig_size": (w, h)}],
        "images": [{"index": 1, "label": ..., "bytes": ..., "mime": ..., "ext": ..., "size": (w, h), "orig_size": (w, h)}],
      }
    """
    out: dict[str, Any] = {"total": 0, "skipped_vector": 0, "catalog": [], "images": []}
    if not HAS_PIL:
        return out

    ext = path.suffix.lower()
    raw_candidates: list[tuple[str, bytes]] = []
    skipped_vector = 0

    try:
        if ext == ".fb2":
            raw_xml = path.read_bytes()
            root = ET.fromstring(raw_xml)
            for el in root.iter():
                if not el.tag.endswith("}binary") and el.tag != "binary":
                    continue
                ctype = str(el.attrib.get("content-type") or "").lower()
                bid = str(el.attrib.get("id") or "image").strip()
                if "svg" in ctype:
                    skipped_vector += 1
                    continue
                if ctype.startswith("image/") or Path(bid).suffix.lower() in RASTER_IMAGE_EXTS:
                    btxt = "".join(el.itertext()).strip()
                    if btxt:
                        try:
                            raw_candidates.append((bid, base64.b64decode(btxt)))
                        except Exception:
                            continue
        else:
            with zipfile.ZipFile(path, "r") as zf:
                names = zf.namelist()
                if ext == ".pptx":
                    ordered = _office_pptx_image_order(zf, names)
                elif ext == ".docx":
                    ordered = _office_docx_image_order(zf, names)
                elif ext == ".xlsx":
                    ordered = [(n, Path(n).name) for n in sorted(names) if n.startswith("xl/media/")]
                elif ext in (".odt", ".ods", ".odp"):
                    ordered = [(n, Path(n).name) for n in sorted(names) if n.startswith("Pictures/")]
                elif ext == ".epub":
                    ordered = [
                        (n, Path(n).name)
                        for n in sorted(names)
                        if Path(n).suffix.lower() in RASTER_IMAGE_EXTS
                    ]
                else:
                    ordered = []

                for member, label in ordered:
                    mext = Path(member).suffix.lower()
                    if mext in (".emf", ".wmf", ".svg"):
                        skipped_vector += 1
                        continue
                    if mext not in RASTER_IMAGE_EXTS:
                        continue
                    try:
                        info = zf.getinfo(member)
                        if info.file_size <= 0 or info.file_size > 20_000_000:
                            continue
                        raw_candidates.append((label, zf.read(member)))
                    except Exception:
                        continue
    except Exception:
        return out

    # Deduplicate & filter tiny decorative icons while building full catalog
    seen_hashes: set[str] = set()
    usable: list[tuple[int, str, bytes, tuple[int, int]]] = []
    for label, raw_b in raw_candidates:
        h = hashlib.sha256(raw_b).hexdigest()
        if h in seen_hashes:
            continue
        try:
            with _PILImage.open(io.BytesIO(raw_b)) as im:
                w, h_px = im.size
        except Exception:
            continue
        if min(w, h_px) < min_dim or max(w, h_px) < max(min_dim, 64):
            continue
        seen_hashes.add(h)
        idx = len(usable) + 1
        usable.append((idx, label, raw_b, (w, h_px)))
        out["catalog"].append({"index": idx, "label": label, "orig_size": (w, h_px)})

    out["total"] = len(usable)
    out["skipped_vector"] = skipped_vector
    if not usable:
        return out

    if image_index is not None:
        selected = [u for u in usable if u[0] == int(image_index)]
    else:
        selected = usable[:max(0, int(max_images))]

    for idx, label, raw_b, _orig in selected:
        enc = encode_image_bytes(
            raw_b,
            max_side=max_side,
            min_side=16,
            region=region,
            prefer_png=(region is not None),
            jpeg_quality=90,
        )
        if enc is None:
            continue
        out_bytes, mime, out_size, orig_size = enc
        out["images"].append({
            "index": idx,
            "label": label,
            "bytes": out_bytes,
            "mime": mime,
            "ext": ".png" if mime == "image/png" else ".jpg",
            "size": out_size,
            "orig_size": orig_size,
            "region": region,
        })
    return out


def extract_office_text(path: Path, max_chars: int = 48_000) -> tuple[str, bool]:
    """Zero-dep XML text extraction for .docx/.pptx/.xlsx/.odt/.ods/.odp/.epub/.fb2."""
    ext = path.suffix.lower()
    chunks: list[str] = []
    total = 0
    truncated = False

    def _add(txt: str) -> bool:
        nonlocal total, truncated
        if not txt:
            return True
        if total + len(txt) > max_chars:
            rem = max(0, max_chars - total)
            if rem > 100:
                chunks.append(txt[:rem] + "\n…[truncated]")
            truncated = True
            return False
        chunks.append(txt)
        total += len(txt)
        return True

    try:
        if ext == ".fb2":
            root = ET.fromstring(path.read_bytes())
            for body in root.iter():
                if not (body.tag.endswith("}body") or body.tag == "body"):
                    continue
                for el in body.iter():
                    tag_local = el.tag.rsplit("}", 1)[-1]
                    if tag_local in ("p", "title", "subtitle", "v"):
                        line = re.sub(r"\s+", " ", "".join(el.itertext())).strip()
                        if line and not _add(line + "\n"):
                            break
                if truncated:
                    break
            return "".join(chunks).strip(), truncated

        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            if ext == ".docx" and "word/document.xml" in names:
                root = ET.fromstring(zf.read("word/document.xml"))
                for p in root.iter():
                    if p.tag.endswith("}p"):
                        line = "".join(t.text or "" for t in p.iter() if t.tag.endswith("}t"))
                        if line.strip() and not _add(line + "\n"):
                            break
            elif ext == ".pptx":
                slides = sorted(
                    [n for n in names if re.match(r"^ppt/slides/slide\d+\.xml$", n)],
                    key=lambda s: int(re.search(r"(\d+)", s).group(1)),
                )
                for idx, sn in enumerate(slides, 1):
                    root = ET.fromstring(zf.read(sn))
                    texts = [t.text.strip() for t in root.iter() if t.tag.endswith("}t") and t.text and t.text.strip()]
                    if texts and not _add(f"--- Slide {idx} ---\n" + "\n".join(texts) + "\n\n"):
                        break
            elif ext == ".xlsx":
                shared: list[str] = []
                if "xl/sharedStrings.xml" in names:
                    sr = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in sr.iter():
                        if si.tag.endswith("}si"):
                            shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))
                sheets = sorted(
                    [n for n in names if re.match(r"^xl/worksheets/sheet\d+\.xml$", n)],
                    key=lambda s: int(re.search(r"(\d+)", s).group(1)),
                )
                for idx, sn in enumerate(sheets, 1):
                    if not _add(f"--- Sheet {idx} ({Path(sn).stem}) ---\n"):
                        break
                    root = ET.fromstring(zf.read(sn))
                    for row in root.iter():
                        if not row.tag.endswith("}row"):
                            continue
                        vals = []
                        for c in row:
                            if not c.tag.endswith("}c"):
                                continue
                            ctype = c.attrib.get("t", "")
                            v_el = next((ch for ch in c if ch.tag.endswith("}v")), None)
                            val = ""
                            if v_el is not None and v_el.text is not None:
                                if ctype == "s" and v_el.text.isdigit() and int(v_el.text) < len(shared):
                                    val = shared[int(v_el.text)]
                                else:
                                    val = v_el.text
                            elif ctype == "inlineStr":
                                val = "".join(t.text or "" for t in c.iter() if t.tag.endswith("}t"))
                            vals.append(val)
                        if any(vals) and not _add("\t".join(vals) + "\n"):
                            break
                    if truncated:
                        break
            elif ext in (".odt", ".ods", ".odp") and "content.xml" in names:
                root = ET.fromstring(zf.read("content.xml"))
                for el in root.iter():
                    if el.tag.endswith("}p") or el.tag.endswith("}h"):
                        line = "".join(el.itertext()).strip()
                        if line and not _add(line + "\n"):
                            break
            elif ext == ".epub":
                htmls = [n for n in names if n.lower().endswith((".xhtml", ".html", ".htm"))]
                for hn in htmls[:40]:
                    raw_s = zf.read(hn).decode("utf-8", "replace")
                    plain = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", raw_s, flags=re.I)
                    plain = re.sub(r"<[^>]+>", " ", plain)
                    plain = re.sub(r"[ \t]+", " ", plain)
                    plain = re.sub(r"\n{3,}", "\n\n", plain).strip()
                    if plain and not _add(f"--- {Path(hn).name} ---\n{plain}\n\n"):
                        break
    except Exception:
        return "", False
    return "".join(chunks).strip(), truncated
