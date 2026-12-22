#!/usr/bin/env python3
"""Lightweight local web-chat server + zero-CORS reverse proxy for PolyStrata.

Serves chat_ui/index.html on http://127.0.0.1:8081 and transparently proxies
PolyStrata API/telemetry/MCP/config/media endpoints to http://127.0.0.1:8080
with chunk-by-chunk SSE streaming and zero modifications to PolyStrata itself.

Implementation is modularized under chat_ui/server/ while this file remains
the stable CLI entrypoint and backwards-compatible import facade.
"""
from __future__ import annotations

import argparse
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import updater  # noqa: E402

# Re-export core symbols so external callers (polystrata_app.py, tests, scripts)
# can continue importing directly from chat_server.
from server.config import (  # noqa: E402, F401
    ASSETS_DIR,
    CHATS_ROOT,
    DEFAULT_MODEL_BUCKET,
    DEFAULT_PROJECTS,
    DIFFS_DIR,
    INDEX_HTML,
    LOG_FILE,
    POLY_ROOT,
    POLY_SERVER,
    PROJECTS_FILE,
    TERM_DIR,
    VENV_PY,
    _chat_dir,
    _clean_project_path,
    _load_projects,
    _resolve_local_media_url,
    _resolve_safe_ws_path,
    _safe_bucket,
    _safe_chat_id,
    _sanitize_projects,
    _save_projects,
    log,
)
from server.chats_store import (  # noqa: E402, F401
    _clear_chat_dir,
    _delete_chat_dir,
    _gc_orphaned_media,
    _load_all_chats,
    _load_draft_state,
    _patch_chat_meta,
    _save_chats_list,
    _save_draft_state,
    _storage_info,
)
from server.engine import (  # noqa: E402, F401
    ENGINE_CONFIGS,
    ENGINE_MGR,
    PROXY_PREFIXES,
    EngineManager,
    _WinProcessJob,
    is_proxy_path,
)
from server.proxy import ProxyMixin  # noqa: E402
from server.routes_get import GetRoutesMixin  # noqa: E402
from server.routes_post import PostRoutesMixin  # noqa: E402


class ChatProxyHandler(ProxyMixin, GetRoutesMixin, PostRoutesMixin, BaseHTTPRequestHandler):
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
    updater.get_updater(log.info).start_background_checker()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
