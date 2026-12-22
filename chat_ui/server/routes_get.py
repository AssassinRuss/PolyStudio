"""HTTP GET route handler mixin for PolyStudio local endpoints and static assets."""
from __future__ import annotations

import json
import mimetypes
import re
import urllib.parse
from pathlib import Path

import builtin_tools
import customizations
import pc_config
import updater

from .bg_tasks import _list_bg_tasks
from .chats_store import _load_all_chats, _load_draft_state, _storage_info
from .config import (
    ASSETS_DIR,
    CHATS_ROOT,
    DIFFS_DIR,
    FS_SKIP_DIRS,
    INDEX_HTML,
    _chat_dir,
    _classify_ext_kind,
    _fmt_size,
    _load_projects,
    _model_root,
    _resolve_local_media_url,
    _resolve_safe_ws_path,
    _resolve_tool_media_path,
    log,
)
from .engine import ENGINE_MGR, is_proxy_path
from .media_files import (
    _extract_office_text,
    _extract_pdf_text,
    _inspect_zip,
    _render_csv_preview,
    _render_docx_html,
    _render_pptx_preview,
    _render_xlsx_preview,
    _render_zip_preview,
    _serve_file_with_range,
)


class GetRoutesMixin:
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
            parts = rel.split("/") if rel else []
            if (
                not parts
                or "\\" in rel
                or any(not p or p in (".", "..") or p.startswith(".") for p in parts)
            ):
                self._send_bytes(400, b"Invalid asset", "text/plain; charset=utf-8")
                return
            ap = ASSETS_DIR.joinpath(*parts).resolve()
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
        if clean.startswith("/tool-media/"):
            fname = urllib.parse.unquote(clean[len("/tool-media/"):])
            if not fname or "/" in fname or "\\" in fname or fname in (".", "..") or fname.startswith("."):
                self._send_bytes(400, b"Invalid media name", "text/plain; charset=utf-8")
                return
            found_fp = _resolve_tool_media_path(fname)
            if found_fp is not None:
                _serve_file_with_range(self, found_fp, cache_control="private, max-age=3600")
                return
            if ENGINE_MGR.is_upstream_ready(self.upstream_host, self.upstream_port):
                self._proxy("GET")
                return
            self._send_bytes(404, b"Tool media not found", "text/plain; charset=utf-8")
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
                ascii_name = p.name.encode("ascii", "ignore").decode("ascii").replace('"', "_").strip() or f"download{p.suffix}"
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{fname_enc}')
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
            self._attach_setup_meta(st)
            self._send_bytes(200, json.dumps(st, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-hw-snapshot":
            snap = pc_config.hw_analyzer.get_or_run_hardware_analysis(force=False)
            self._send_bytes(200, json.dumps({"ok": True, "snapshot": snap}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-update/status":
            st = updater.get_updater(log.info).get_status()
            self._send_bytes(200, json.dumps(st, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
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
            for mode_name, cfg_path in pc_config.get_engine_config_paths().items():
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
