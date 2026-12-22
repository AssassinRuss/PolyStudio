"""HTTP POST and DELETE route handler mixin for PolyStudio local endpoints."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import builtin_tools
import customizations
import pc_config
import updater

from .bg_tasks import (
    _TERM_ACTIVE_PIDS,
    _TERM_PIDS_LOCK,
    _clear_bg_tasks,
    _kill_bg_task,
)
from .chats_store import (
    _clear_chat_dir,
    _delete_chat_dir,
    _gc_orphaned_media,
    _patch_chat_meta,
    _save_chats_list,
    _save_draft_state,
)
from .config import (
    DEFAULT_MODEL_BUCKET,
    HERE,
    MAX_UPLOAD_BYTES,
    _chat_dir,
    _fmt_size,
    _resolve_local_media_url,
    _resolve_safe_ws_path,
    _resolve_tool_media_path,
    _save_projects,
    log,
)
from .engine import (
    ENGINE_CONFIGS,
    ENGINE_MGR,
    _RUNTIME_EXTRA_MCPS,
    _RUNTIME_MCP_LOCK,
    _ensure_runtime_mcps,
    is_proxy_path,
)
from .media_files import _handle_upload
from .revert import _apply_revert_plan, _build_revert_plan


class PostRoutesMixin:
    def _is_trusted_local_request(self) -> bool:
        """Guard mutating local endpoints against cross-site browser CSRF and DNS rebinding."""
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if host_hdr:
            host_only = host_hdr.split(":", 1)[0].strip("[]")
            if host_only not in ("127.0.0.1", "localhost", "::1"):
                return False
        sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sfs == "cross-site":
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if origin and origin.lower() != "null":
            try:
                ou = urllib.parse.urlsplit(origin)
                if (ou.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
                    return False
            except Exception:
                return False
        return True

    def _attach_setup_meta(self, st: dict) -> dict:
        if isinstance(st, dict):
            st["gpu_families"] = pc_config.GPU_FAMILIES
            st["model_catalog"] = pc_config.MODEL_CATALOG
            st["vram_options"] = pc_config.VRAM_OPTIONS_GB
            st["ram_options"] = pc_config.RAM_OPTIONS_GB
            st["vram_cap_options"] = pc_config.VRAM_CAP_OPTIONS
            st["engine_status"] = ENGINE_MGR.status(self.upstream_host, self.upstream_port)
        return st

    def do_POST(self) -> None:
        if not self._is_trusted_local_request():
            self._send_bytes(403, b'{"ok":false,"error":"Forbidden origin"}', "application/json; charset=utf-8")
            return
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
            model_id = j.get("model_id")
            probe = pc_config.probe_gguf(chosen, role, model_id=model_id) if chosen else None
            self._send_bytes(200, json.dumps({"ok": True, "path": chosen, "probe": probe}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-pick-folder":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            chosen = pc_config.pick_folder_native(str(j.get("title") or "Выберите папку с моделями"), str(j.get("initial_dir") or ""))
            model_id = j.get("model_id")
            scan = pc_config.scan_models_folder(chosen, model_id=model_id) if chosen else None
            self._send_bytes(200, json.dumps({"ok": True, "folder": chosen, "scan": scan}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-scan-models":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            res = pc_config.scan_models_folder(str(j.get("folder") or ""), model_id=j.get("model_id"))
            self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-validate-model":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            probe = pc_config.probe_gguf(str(j.get("path") or ""), j.get("role"), model_id=j.get("model_id"))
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
            model_id = j.get("model_id")
            pc_coding = pc_config.compute_engine_plan(prof, models, "coding", model_id=model_id)
            pc_blender = pc_config.compute_engine_plan(prof, models, "blender3d", model_id=model_id)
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
            res = pc_config.apply_profile_and_models(
                j.get("profile"),
                j.get("models"),
                model_id=j.get("model_id"),
                models_by_id_raw=j.get("models_by_id"),
                model_settings_by_id_raw=j.get("model_settings_by_id"),
                activate_model=bool(j.get("activate_model", True)),
                regenerate_all=bool(j.get("regenerate_all", False)),
                variant_id=j.get("variant_id"),
                custom_label=j.get("custom_label"),
                create_new_variant=bool(j.get("create_new_variant", False)),
            )
            res["restarted"] = False
            if res.get("ok") and j.get("restart_engine") and res.get("activated", True):
                eng_st = ENGINE_MGR.status(self.upstream_host, self.upstream_port)
                is_loaded = bool(eng_st.get("loaded") or eng_st.get("starting"))
                is_unloaded_proc = bool(eng_st.get("ready") and not eng_st.get("loaded") and not eng_st.get("starting"))
                if is_loaded or bool(j.get("start_if_offline", False)):
                    eng_res = ENGINE_MGR.restart(j.get("mode"), self.upstream_host, self.upstream_port)
                    res["engine"] = eng_res
                    res["restarted"] = True
                elif is_unloaded_proc:
                    ENGINE_MGR.stop(self.upstream_host, self.upstream_port)
            if res.get("ok") and isinstance(res.get("state"), dict):
                self._attach_setup_meta(res["state"])
            self._send_bytes(200 if res.get("ok") else 400, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-remove-model":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 4096)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            res = pc_config.remove_configured_model(
                model_id=str(j.get("model_id") or ""),
                variant_id=str(j.get("variant_id") or ""),
            )
            if res.get("ok"):
                eng_st = ENGINE_MGR.status(self.upstream_host, self.upstream_port)
                is_loaded = bool(eng_st.get("loaded") or eng_st.get("starting"))
                is_unloaded_proc = bool(eng_st.get("ready") and not eng_st.get("loaded") and not eng_st.get("starting"))
                if res.get("switched") and is_loaded and bool(j.get("restart_if_switched", True)):
                    res["engine"] = ENGINE_MGR.restart(eng_st.get("mode") or "coding", self.upstream_host, self.upstream_port)
                    res["restarted"] = True
                elif res.get("switched") and is_unloaded_proc:
                    ENGINE_MGR.stop(self.upstream_host, self.upstream_port)
                if isinstance(res.get("state"), dict):
                    self._attach_setup_meta(res["state"])
            self._send_bytes(200 if res.get("ok") else 400, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-switch-model":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)) if length > 0 else b"{}"
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = {}
            res = pc_config.switch_active_model(
                model_id=str(j.get("model_id") or ""),
                variant_id=str(j.get("variant_id") or ""),
            )
            if res.get("ok"):
                eng_st = ENGINE_MGR.status(self.upstream_host, self.upstream_port)
                is_loaded = bool(eng_st.get("loaded") or eng_st.get("starting"))
                is_unloaded_proc = bool(eng_st.get("ready") and not eng_st.get("loaded") and not eng_st.get("starting"))
                req_mode = j.get("mode") or eng_st.get("mode") or "coding"
                restart_if_running = bool(j.get("restart_if_running", True))
                start_if_offline = bool(j.get("start_if_offline", False))
                force_restart = bool(j.get("force_restart", False))
                res["restarted"] = False
                res["started"] = False
                if is_loaded and restart_if_running and (res.get("changed") or force_restart):
                    res["engine"] = ENGINE_MGR.restart(req_mode, self.upstream_host, self.upstream_port)
                    res["restarted"] = True
                elif is_unloaded_proc:
                    if start_if_offline:
                        res["engine"] = ENGINE_MGR.restart(req_mode, self.upstream_host, self.upstream_port)
                        res["restarted"] = True
                        res["started"] = True
                    elif res.get("changed"):
                        # Keep 0 VRAM when unloaded: stop stale unloaded process so next Load / message boots the newly selected model cleanly
                        ENGINE_MGR.stop(self.upstream_host, self.upstream_port)
                elif (not is_loaded) and start_if_offline:
                    res["engine"] = ENGINE_MGR.start(req_mode, self.upstream_host, self.upstream_port)
                    res["started"] = True
                if isinstance(res.get("state"), dict):
                    self._attach_setup_meta(res["state"])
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
                is_loaded = bool(eng_st.get("loaded") or eng_st.get("starting"))
                is_unloaded_proc = bool(eng_st.get("ready") and not eng_st.get("loaded") and not eng_st.get("starting"))
                changed = list(res.get("changed_modes") or [])
                should_restart = bool(j.get("restart_if_active", True)) and is_loaded and (active_mode in changed)
                res["restarted"] = False
                res["restarted_mode"] = None
                if should_restart and active_mode:
                    res["engine"] = ENGINE_MGR.restart(active_mode, self.upstream_host, self.upstream_port)
                    res["restarted"] = True
                    res["restarted_mode"] = active_mode
                elif is_unloaded_proc and active_mode in changed:
                    ENGINE_MGR.stop(self.upstream_host, self.upstream_port)
                if isinstance(res.get("state"), dict):
                    self._attach_setup_meta(res["state"])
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
                is_loaded = bool(eng_st.get("loaded") or eng_st.get("starting"))
                is_unloaded_proc = bool(eng_st.get("ready") and not eng_st.get("loaded") and not eng_st.get("starting"))
                changed = list(res.get("changed_modes") or [])
                should_restart = bool(j.get("restart_if_active", True)) and is_loaded and (active_mode in changed)
                res["restarted"] = False
                res["restarted_mode"] = None
                if should_restart and active_mode:
                    res["engine"] = ENGINE_MGR.restart(active_mode, self.upstream_host, self.upstream_port)
                    res["restarted"] = True
                    res["restarted_mode"] = active_mode
                elif is_unloaded_proc and active_mode in changed:
                    ENGINE_MGR.stop(self.upstream_host, self.upstream_port)
                if isinstance(res.get("state"), dict):
                    self._attach_setup_meta(res["state"])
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
                if mode_name not in ("coding", "blender3d"):
                    raise ValueError(f"Unknown mode: {mode_name}")
                cfg_path = pc_config.get_engine_config_path(mode_name)
                if not cfg_path.is_file():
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
                # Keep external MCP server list synced across all per-model configs for this mode
                for other_cfg in pc_config.get_all_existing_engine_config_paths(mode_name):
                    if other_cfg == cfg_path:
                        continue
                    try:
                        od = json.loads(other_cfg.read_text(encoding="utf-8"))
                        if not isinstance(od, dict):
                            continue
                        if enabled:
                            od["mcp_servers"] = enabled
                            if "mcp" not in od:
                                od["mcp"] = dict(d.get("mcp") or {"image_results": True, "timeout_s": 90, "max_result_chars": 24000, "max_rounds": 200})
                        else:
                            od.pop("mcp_servers", None)
                        if disabled:
                            od["mcp_servers_disabled"] = disabled
                        else:
                            od.pop("mcp_servers_disabled", None)
                        otmp = other_cfg.with_suffix(".tmp")
                        otmp.write_text(json.dumps(od, ensure_ascii=False, indent=1), encoding="utf-8")
                        otmp.replace(other_cfg)
                    except Exception:
                        pass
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
        if clean == "/local-fs/save-as":
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > MAX_UPLOAD_BYTES:
                self._send_bytes(413, b'{"ok":false,"error":"Payload too large"}', "application/json; charset=utf-8")
                return
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                if not isinstance(req, dict):
                    raise ValueError("Invalid JSON payload")
                req_path = str(req.get("path") or "").strip()
                req_url = str(req.get("url") or "").strip()
                req_data_url = str(req.get("data_url") or "").strip()
                req_text = req.get("content_text")
                default_name = str(req.get("filename") or "").strip()

                data: bytes | None = None
                if req_path:
                    p = _resolve_safe_ws_path(req_path)
                    if not p.is_file():
                        raise FileNotFoundError(f"File not found: {p}")
                    data = p.read_bytes()
                    if not default_name:
                        default_name = p.name
                elif req_data_url:
                    m = re.match(r"^data:([^;,]+)?(?:;charset=[^;,]+)?(;base64)?,(.*)$", req_data_url, re.I | re.S)
                    if not m:
                        raise ValueError("Invalid data URL")
                    mime = (m.group(1) or "").lower()
                    is_b64 = bool(m.group(2))
                    body_s = m.group(3)
                    data = base64.b64decode(body_s) if is_b64 else urllib.parse.unquote_to_bytes(body_s)
                    if not default_name:
                        ext_map = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif", "image/svg+xml": ".svg"}
                        default_name = "image" + ext_map.get(mime, ".bin")
                elif req_url:
                    u = urllib.parse.urlsplit(req_url)
                    if u.scheme or u.netloc:
                        raise ValueError("External URLs are not allowed in save-as")
                    u_path = u.path
                    if not u_path.startswith("/"):
                        u_path = "/" + u_path
                    if u_path.startswith("/tool-media/"):
                        fname = urllib.parse.unquote(u_path[len("/tool-media/"):])
                        if not fname or "/" in fname or "\\" in fname or fname in (".", "..") or fname.startswith("."):
                            raise ValueError("Invalid tool media filename")
                        fp = _resolve_tool_media_path(fname)
                        if fp is not None:
                            data = fp.read_bytes()
                            if not default_name:
                                default_name = fp.name
                        elif ENGINE_MGR.is_upstream_ready(self.upstream_host, self.upstream_port):
                            with urllib.request.urlopen(
                                f"http://{self.upstream_host}:{self.upstream_port}/tool-media/{urllib.parse.quote(fname, safe='')}",
                                timeout=10,
                            ) as ur:
                                data = ur.read(MAX_UPLOAD_BYTES + 1)
                                if len(data) > MAX_UPLOAD_BYTES:
                                    raise ValueError("Media file exceeds size limit")
                            if not default_name:
                                default_name = fname
                        else:
                            raise FileNotFoundError(f"Tool media not found: {fname}")
                    elif u_path.startswith(("/local-chat-media/", "/local-upload/")):
                        fp = _resolve_local_media_url(u_path)
                        if fp is None or not fp.is_file():
                            raise FileNotFoundError("Media file not found")
                        data = fp.read_bytes()
                        if not default_name:
                            default_name = fp.name
                    elif u_path in ("/local-fs/raw", "/local-fs/download"):
                        qs = urllib.parse.parse_qs(u.query)
                        p = _resolve_safe_ws_path((qs.get("path") or [""])[0])
                        if not p.is_file():
                            raise FileNotFoundError(f"File not found: {p}")
                        data = p.read_bytes()
                        if not default_name:
                            default_name = p.name
                    else:
                        raise ValueError(f"Unsupported local URL: {u_path}")
                elif req_text is not None:
                    data = str(req_text).encode("utf-8")
                    if not default_name:
                        default_name = "export.md"
                else:
                    raise ValueError("Nothing to save")

                hwnd = 0
                cb = getattr(self.__class__, "window_ctrl_handler", None)
                if callable(cb):
                    try:
                        hres = cb("hwnd", {})
                        if isinstance(hres, dict) and hres.get("hwnd"):
                            hwnd = int(hres["hwnd"])
                    except Exception:
                        hwnd = 0

                dlg_title = str(req.get("title") or "").strip()[:80] or "Save As"
                chosen = pc_config.save_file_native(
                    default_name=default_name or "download",
                    title=dlg_title,
                    hwnd=hwnd,
                )
                if not chosen:
                    self._send_bytes(200, b'{"ok":true,"cancelled":true}', "application/json; charset=utf-8")
                    return
                dest = Path(chosen)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                self._send_bytes(
                    200,
                    json.dumps(
                        {"ok": True, "cancelled": False, "saved_path": str(dest), "name": dest.name, "size": len(data)},
                        ensure_ascii=False,
                    ).encode("utf-8"),
                    "application/json; charset=utf-8",
                )
            except Exception as exc:
                self._send_bytes(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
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
        if clean == "/local-update/check":
            res = updater.get_updater(log.info).check_for_updates(manual=True, auto_download=True)
            self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-update/download":
            res = updater.get_updater(log.info).start_download_async()
            self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-update/prefs":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 16384)) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8", "replace"))
                if not isinstance(req, dict):
                    req = {}
            except Exception:
                req = {}
            res = updater.get_updater(log.info).update_prefs(req)
            self._send_bytes(200, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if clean == "/local-update/apply":
            cb = getattr(self.__class__, "window_ctrl_handler", None)

            def _close_for_update() -> None:
                if callable(cb):
                    try:
                        cb("close", {})
                        return
                    except Exception:
                        pass
                os._exit(0)

            res = updater.get_updater(log.info).apply_update(
                stop_engine_fn=lambda: ENGINE_MGR.stop(self.upstream_host, self.upstream_port),
                close_window_fn=_close_for_update,
            )
            code = 200 if res.get("ok") else 409
            self._send_bytes(code, json.dumps(res, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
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
        if not self._is_trusted_local_request():
            self._send_bytes(403, b'{"ok":false,"error":"Forbidden origin"}', "application/json; charset=utf-8")
            return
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
