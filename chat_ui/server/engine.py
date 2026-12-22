"""EngineManager, Windows Job Object lifecycle, runtime MCP sync, and upstream proxy helpers."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

import builtin_tools
import pc_config

from .config import POLY_SERVER, TERM_DIR, VENV_PY, log


_RUNTIME_MCP_LOCK = threading.Lock()
_RUNTIME_EXTRA_MCPS: dict[str, dict] = {}


def _collect_all_known_mcp_specs(active_mode: str = "coding") -> tuple[dict[str, dict], dict[str, dict], dict]:
    """Return (active_enabled_ext, all_known_ext_specs, mcp_settings) across active model's coding & blender3d configs."""
    cfg_map = pc_config.get_engine_config_paths()
    order = [active_mode] + [m for m in cfg_map.keys() if m != active_mode]
    active_enabled: dict[str, dict] = {}
    all_specs: dict[str, dict] = {}
    mcp_settings: dict = {"image_results": True, "timeout_s": 90, "max_result_chars": 24000, "max_rounds": 200}
    for idx, m_name in enumerate(order):
        cfg_path = cfg_map.get(m_name)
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
        self.model_id: str | None = None
        self.variant_id: str | None = None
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

    def get_upstream_health(self, host: str = "127.0.0.1", port: int = 8080) -> dict | None:
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=1.5) as r:
                d = json.loads(r.read().decode("utf-8"))
                if isinstance(d, dict) and (d.get("status") in ("ok", "ready") or d.get("ready") or d.get("model_loaded")):
                    return d
                return None
        except Exception:
            return None

    def is_upstream_ready(self, host: str = "127.0.0.1", port: int = 8080) -> bool:
        return self.get_upstream_health(host, port) is not None

    def is_upstream_loaded(self, host: str = "127.0.0.1", port: int = 8080) -> bool:
        h = self.get_upstream_health(host, port)
        if not h:
            return False
        if "loaded" in h:
            return bool(h.get("loaded"))
        return bool(h.get("model_loaded", True))

    def start(self, mode: str = "auto", host: str = "127.0.0.1", port: int = 8080) -> dict:
        with self._lock:
            setup_st = pc_config.validate_setup_state()
            if not setup_st.get("ready"):
                return {
                    "ok": False,
                    "status": "setup_required",
                    "error": "Требуется настройка ПК и путей к файлам модели.",
                    "error_en": "PC setup and model file paths are required.",
                    "setup": setup_st,
                }
            if mode == "auto":
                mode = "blender3d" if self.is_blender_running() else "coding"
            if mode not in ("coding", "blender3d"):
                return {"ok": False, "error": f"Unknown mode: {mode}"}
            active_mid = str(setup_st.get("active_model_id") or pc_config.DEFAULT_MODEL_ID)
            active_vid = str(setup_st.get("active_variant_id") or "")

            if self.is_upstream_ready(host, port):
                if (
                    (self.proc is None or self.mode == mode)
                    and (self.model_id is None or self.model_id == active_mid)
                    and (not self.variant_id or not active_vid or self.variant_id == active_vid)
                ):
                    self.mode = self.mode or mode
                    self.model_id = self.model_id or active_mid
                    self.variant_id = self.variant_id or active_vid
                    return {"ok": True, "status": "ready", "mode": self.mode, "model_id": self.model_id, "variant_id": self.variant_id}
                self._stop_locked(host, port)

            if self.proc is not None and self.proc.poll() is None:
                if self.mode == mode and self.model_id == active_mid and (not active_vid or self.variant_id == active_vid):
                    return {"ok": True, "status": "starting", "mode": mode, "model_id": active_mid, "variant_id": active_vid}
                self._stop_locked(host, port)

            cfg = pc_config.get_engine_config_path(mode, active_mid)
            if not cfg.is_file():
                # Auto-materialize dedicated per-model config if missing on disk
                pc_config.switch_active_model(active_mid, variant_id=active_vid)
            if not cfg.is_file():
                return {"ok": False, "error": f"Config not found: {cfg}"}

            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            self.last_error = ""
            self.starting = True
            self.mode = mode
            self.model_id = active_mid
            self.variant_id = active_vid
            log.info("ENGINE_AUTOSTART model=%s variant=%s mode=%s cfg=%s", active_mid, active_vid, mode, cfg.name)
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
            return {"ok": True, "status": "starting", "mode": mode, "model_id": active_mid, "variant_id": active_vid}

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
        health = self.get_upstream_health(host, port)
        ready = health is not None
        loaded = bool(health.get("loaded", health.get("model_loaded", True))) if health else False
        alive = self.proc is not None and self.proc.poll() is None
        if ready:
            self.starting = False
        elif not alive and self.starting:
            self.starting = False
            slug = str(pc_config.get_model_spec(self.model_id or pc_config.get_active_model_id()).get("config_slug") or "qwen4")
            self.last_error = f"PolyStrata exited before becoming ready (check terminal/strata-{slug}-*.log)."
        return {
            "ready": ready,
            "loaded": loaded,
            "starting": self.starting and alive,
            "managed": alive,
            "mode": self.mode or ("blender3d" if self.is_blender_running() else "coding"),
            "model_id": self.model_id or pc_config.get_active_model_id(),
            "variant_id": self.variant_id or pc_config.get_active_variant_id(),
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
