"""Shared paths, constants, logger, project store, and safe path helpers."""
from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import shutil
import sys
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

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


log = logging.getLogger("webchat")
log.setLevel(logging.INFO)
if not log.handlers:
    _fh = RotatingFileHandler(LOG_FILE, maxBytes=2 * 1024 * 1024, backupCount=1, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(_fh)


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


def _clean_project_path(raw: Any) -> str:
    return str(raw or "").strip().strip('"').strip("'").strip()


def _sanitize_projects(items: list[dict]) -> list[dict]:
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        cleaned = dict(item)
        if "path" in cleaned:
            cleaned["path"] = _clean_project_path(cleaned.get("path"))
        out.append(cleaned)
    return out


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
                return _sanitize_projects(data)
        except Exception:
            pass
    return _sanitize_projects(list(DEFAULT_PROJECTS))


def _save_projects(items: list[dict]) -> None:
    CHATS_ROOT.mkdir(parents=True, exist_ok=True)
    cleaned = _sanitize_projects(items if isinstance(items, list) else [])
    tmp = PROJECTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cleaned, ensure_ascii=False, indent=1), encoding="utf-8")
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


def _resolve_tool_media_path(fname: str) -> Path | None:
    """Resolve a /tool-media/<fname> file safely across all terminal/*.tool-media caches."""
    if not fname or "/" in fname or "\\" in fname or fname in (".", "..") or fname.startswith("."):
        return None
    if not TERM_DIR.is_dir():
        return None
    for tdir in sorted(TERM_DIR.glob(TOOL_MEDIA_GLOB)):
        if not tdir.is_dir():
            continue
        cand = (tdir / fname).resolve()
        try:
            cand.relative_to(tdir.resolve())
        except ValueError:
            continue
        if cand.is_file():
            return cand
    return None
