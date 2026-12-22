"""Reverse-proxy mixin with SSE streaming and upstream message enrichment."""
from __future__ import annotations

import http.client
import json
import urllib.parse

from .bg_tasks import _set_active_chat_id
from .config import log
from .engine import (
    _SSE_MAX_LINE_BYTES,
    _ensure_runtime_mcps,
    _inspect_sse_line,
    _log_upstream_error,
    _note_upstream_poll_online,
)
from .media_files import _prepare_upstream_messages
from .pace_meta import _build_pace_compaction_meta


class ProxyMixin:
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
