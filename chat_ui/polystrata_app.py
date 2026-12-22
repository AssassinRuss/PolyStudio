#!/usr/bin/env python3
"""PolyStudio Native Desktop App (Windows 11 WebView2 via pywebview).

- Renders the native Day/Night UI (chat_ui/index.html) pixel-for-pixel
- Zero Chrome / zero Edge browser shell / zero extensions / 0 MiB VRAM (--disable-gpu)
- Embedded local reverse proxy (reuses chat_server.py) -> chats/ & webchat.log on disk
- Full Ctrl+V screenshot paste (EN & RU layouts), drag-and-drop, Blender MCP, Monitor, Log, Settings
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes as wt
import hashlib
import json
import os
import socket
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

# Keep WebView2 completely off the discrete GPU (0 MiB VRAM) and disable unneeded bloat
os.environ.setdefault(
    "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
    "--disable-gpu --disable-features=msEdgeSidebarV2,Translate --disable-background-networking",
)

HERE = Path(__file__).resolve().parent
WINDOW_STATE_FILE = HERE / "window_state.json"
INSTANCE_INFO_FILE = HERE / ".instance.json"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import webview  # noqa: E402
import pc_config  # noqa: E402
import updater  # noqa: E402
from chat_server import ChatProxyHandler, ENGINE_MGR, log  # noqa: E402


# ---- Win32 Borderless Frameless Window (Antigravity / VS Code / Chrome style) ----
# Keeps WS_THICKFRAME | WS_MAXIMIZEBOX | WS_MINIMIZEBOX so Windows 11 gives:
#   - Zero native top titlebar chrome (unified custom topbar with — □ × controls)
#   - Rounded Win11 corners & soft drop shadow
#   - True WorkingArea maximize (never covers the Windows taskbar!)
#   - Native Aero Snap (Win+Left/Right, drag to top edge) and smooth edge resize
class _MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
    ]


class _NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [
        ("rgrc", wt.RECT * 3),
        ("lppos", ctypes.c_void_p),
    ]


_LRESULT = ctypes.c_ssize_t
_WPARAM = ctypes.c_size_t
_LPARAM = ctypes.c_ssize_t
_WNDPROC_TYPE = ctypes.WINFUNCTYPE(_LRESULT, wt.HWND, wt.UINT, _WPARAM, _LPARAM)
_ACTIVE_WNDPROC_CB = None
_OLD_WNDPROC = None
_WM_APP_WIN_ACTION = 0x8000 + 101  # WM_APP + 101: trigger native WM_NCLBUTTONDOWN on UI thread
_WM_APP_WIN_FOCUS = 0x8000 + 102   # WM_APP + 102: restore & bring window to foreground on UI thread
_NONCLIENT_HOOKED = False
_SINGLE_INSTANCE_MUTEX: int = 0


def _instance_mutex_name() -> str:
    root_norm = str(HERE.parent.resolve()).lower()
    digest = hashlib.sha256(root_norm.encode("utf-8")).hexdigest()[:16]
    return f"Local\\PolyStudio_Instance_{digest}"


def _acquire_single_instance_mutex() -> tuple[bool, int]:
    """Acquire per-installation Win32 named mutex. Returns (acquired, handle)."""
    if sys.platform != "win32":
        return True, 0
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
        kernel32.CreateMutexW.restype = wt.HANDLE
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        kernel32.CloseHandle.restype = wt.BOOL
        handle = int(kernel32.CreateMutexW(None, False, _instance_mutex_name()) or 0)
        last_err = ctypes.get_last_error()
        ERROR_ALREADY_EXISTS = 183
        if handle and last_err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(wt.HANDLE(handle))
            return False, 0
        return True, handle
    except Exception as exc:
        log.warning("SINGLE_INSTANCE_MUTEX_ERR: %s", exc)
        return True, 0


def _release_single_instance_mutex(handle: int) -> None:
    if not handle or sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        kernel32.CloseHandle.restype = wt.BOOL
        kernel32.CloseHandle(wt.HANDLE(handle))
    except Exception:
        pass


def _write_instance_info(ui_port: int, hwnd: int = 0) -> None:
    try:
        payload = {
            "pid": os.getpid(),
            "ui_port": int(ui_port),
            "hwnd": int(hwnd or 0),
            "updated_at": time.time(),
        }
        tmp = INSTANCE_INFO_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(INSTANCE_INFO_FILE)
    except Exception:
        pass


def _clear_instance_info() -> None:
    try:
        if not INSTANCE_INFO_FILE.is_file():
            return
        cur = json.loads(INSTANCE_INFO_FILE.read_text(encoding="utf-8"))
        if isinstance(cur, dict) and int(cur.get("pid") or 0) == os.getpid():
            INSTANCE_INFO_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def _bring_hwnd_to_front(hwnd: int) -> bool:
    """Restore if minimized and bring window to foreground cleanly."""
    if not hwnd or sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        user32.IsWindow.argtypes = [wt.HWND]
        user32.IsWindow.restype = wt.BOOL
        user32.IsIconic.argtypes = [wt.HWND]
        user32.IsIconic.restype = wt.BOOL
        user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wt.BOOL
        user32.BringWindowToTop.argtypes = [wt.HWND]
        user32.BringWindowToTop.restype = wt.BOOL
        user32.SetForegroundWindow.argtypes = [wt.HWND]
        user32.SetForegroundWindow.restype = wt.BOOL
        hw = wt.HWND(hwnd)
        if not user32.IsWindow(hw):
            return False
        SW_SHOW = 5
        SW_RESTORE = 9
        if user32.IsIconic(hw):
            user32.ShowWindow(hw, SW_RESTORE)
        else:
            user32.ShowWindow(hw, SW_SHOW)
        user32.BringWindowToTop(hw)
        ok = bool(user32.SetForegroundWindow(hw))
        if not ok:
            _flash_window_taskbar(hwnd, count=3)
        return True
    except Exception:
        return False


def _focus_existing_instance() -> tuple[int, int]:
    """Ask the already-running PolyStudio instance to focus its window. Returns (pid, ui_port)."""
    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            user32.AllowSetForegroundWindow.argtypes = [wt.DWORD]
            user32.AllowSetForegroundWindow.restype = wt.BOOL
            user32.AllowSetForegroundWindow(wt.DWORD(0xFFFFFFFF))  # ASFW_ANY
        except Exception:
            pass

    deadline = time.time() + 2.5
    last_pid = 0
    last_port = 0
    last_hwnd = 0
    while time.time() < deadline:
        info = None
        try:
            if INSTANCE_INFO_FILE.is_file():
                info = json.loads(INSTANCE_INFO_FILE.read_text(encoding="utf-8"))
        except Exception:
            info = None
        if isinstance(info, dict):
            pid = int(info.get("pid") or 0)
            ui_port = int(info.get("ui_port") or 0)
            hwnd = int(info.get("hwnd") or 0)
            if pid and pid != os.getpid():
                last_pid, last_port, last_hwnd = pid, ui_port, hwnd
                if ui_port > 0:
                    try:
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{ui_port}/local-ui/window",
                            data=b'{"action":"focus"}',
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=0.8) as resp:
                            if 200 <= resp.status < 300:
                                return pid, ui_port
                    except Exception:
                        pass
                if hwnd > 0 and _bring_hwnd_to_front(hwnd):
                    return pid, ui_port
        time.sleep(0.15)

    # Fallback: find top-level window by title if instance metadata wasn't ready yet
    if last_hwnd > 0:
        _bring_hwnd_to_front(last_hwnd)
    else:
        found = _find_app_hwnd(own_process_only=False)
        if found:
            _bring_hwnd_to_front(found)
    return last_pid, last_port


def _enable_webview2_nonclient_regions() -> None:
    """Enable native WebView2 CSS `app-region: drag` / `no-drag` support BEFORE initial navigation."""
    global _NONCLIENT_HOOKED
    if _NONCLIENT_HOOKED or sys.platform != "win32":
        return
    try:
        from webview.platforms import edgechromium as _ec  # noqa: E402
        orig_ready = getattr(_ec.EdgeChrome, "on_webview_ready", None)
        if not callable(orig_ready):
            return

        def _patched_on_webview_ready(self_ec, sender, args):
            try:
                if args.IsSuccess and sender.CoreWebView2 is not None:
                    settings = sender.CoreWebView2.Settings
                    if hasattr(settings, "IsNonClientRegionSupportEnabled"):
                        settings.IsNonClientRegionSupportEnabled = True
            except Exception as exc:
                log.warning("NONCLIENT_REGION_ENABLE_ERR: %s", exc)
            return orig_ready(self_ec, sender, args)

        _ec.EdgeChrome.on_webview_ready = _patched_on_webview_ready
        _NONCLIENT_HOOKED = True
    except Exception as exc:
        log.warning("NONCLIENT_REGION_HOOK_ERR: %s", exc)


def _install_borderless_frame(hwnd: int) -> bool:
    """Remove Win32 top titlebar via WM_NCCALCSIZE while preserving native Win11 resize borders, Aero Snap, corners & drag."""
    global _ACTIVE_WNDPROC_CB, _OLD_WNDPROC
    if not hwnd or sys.platform != "win32" or _ACTIVE_WNDPROC_CB is not None:
        return False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        dwmapi = ctypes.windll.dwmapi

        user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT, _WPARAM, _LPARAM]
        user32.CallWindowProcW.restype = _LRESULT
        user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
        user32.SetWindowLongPtrW.restype = ctypes.c_void_p
        user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
        user32.MonitorFromWindow.restype = wt.HMONITOR
        user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        user32.GetMonitorInfoW.restype = wt.BOOL
        user32.IsZoomed.argtypes = [wt.HWND]
        user32.IsZoomed.restype = wt.BOOL
        user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
        user32.GetWindowRect.restype = wt.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
        user32.GetCursorPos.restype = wt.BOOL
        user32.WindowFromPoint.argtypes = [wt.POINT]
        user32.WindowFromPoint.restype = wt.HWND
        user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        user32.GetWindowThreadProcessId.restype = wt.DWORD
        user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
        user32.AttachThreadInput.restype = wt.BOOL
        user32.ReleaseCapture.argtypes = []
        user32.ReleaseCapture.restype = wt.BOOL
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, _WPARAM, _LPARAM]
        user32.SendMessageW.restype = _LRESULT
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wt.DWORD

        has_dpi_api = hasattr(user32, "GetDpiForWindow") and hasattr(user32, "GetSystemMetricsForDpi")
        if has_dpi_api:
            user32.GetDpiForWindow.argtypes = [wt.HWND]
            user32.GetDpiForWindow.restype = wt.UINT
            user32.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, wt.UINT]
            user32.GetSystemMetricsForDpi.restype = ctypes.c_int

        def _frame_thickness(h: int) -> tuple[int, int, int]:
            """Return (frame_x, frame_y, dpi) for invisible Win11 DWM resize borders."""
            try:
                if has_dpi_api:
                    dpi = int(user32.GetDpiForWindow(h) or 96)
                    pad = int(user32.GetSystemMetricsForDpi(92, dpi))  # SM_CXPADDEDBORDER
                    fx = int(user32.GetSystemMetricsForDpi(32, dpi)) + pad  # SM_CXSIZEFRAME
                    fy = int(user32.GetSystemMetricsForDpi(33, dpi)) + pad  # SM_CYSIZEFRAME
                    return max(1, fx), max(1, fy), dpi
            except Exception:
                pass
            pad = int(user32.GetSystemMetrics(92))
            return max(1, int(user32.GetSystemMetrics(32)) + pad), max(1, int(user32.GetSystemMetrics(33)) + pad), 96

        WM_NCCALCSIZE = 0x0083
        WM_NCHITTEST = 0x0084
        WM_NCLBUTTONDOWN = 0x00A1
        HTCLIENT = 1
        HTCAPTION = 2
        HTTOP = 12
        HTTOPLEFT = 13
        HTTOPRIGHT = 14
        VK_LBUTTON = 0x01
        GWLP_WNDPROC = -4
        MONITOR_DEFAULTTONEAREST = 2
        SWP_FRAMECHANGED = 0x0020
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010

        def _wndproc(h, msg, wparam, lparam):
            if msg == WM_NCCALCSIZE and wparam != 0 and lparam != 0:
                try:
                    params = ctypes.cast(lparam, ctypes.POINTER(_NCCALCSIZE_PARAMS)).contents
                    if user32.IsZoomed(h):
                        hmon = user32.MonitorFromWindow(h, MONITOR_DEFAULTTONEAREST)
                        mi = _MONITORINFO()
                        mi.cbSize = ctypes.sizeof(_MONITORINFO)
                        if hmon and user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                            params.rgrc[0].left = mi.rcWork.left
                            params.rgrc[0].top = mi.rcWork.top
                            params.rgrc[0].right = mi.rcWork.right
                            params.rgrc[0].bottom = mi.rcWork.bottom
                    else:
                        # Preserve native invisible Win11 resize borders on left/right/bottom; keep top=0 (no native titlebar)
                        fx, fy, _ = _frame_thickness(h)
                        params.rgrc[0].left += fx
                        params.rgrc[0].right -= fx
                        params.rgrc[0].bottom -= fy
                    return 0
                except Exception:
                    pass

            if msg == WM_NCHITTEST:
                res = user32.CallWindowProcW(_OLD_WNDPROC, h, msg, wparam, lparam)
                if not user32.IsZoomed(h) and res in (HTCLIENT, HTCAPTION):
                    try:
                        x = ctypes.c_short(lparam & 0xFFFF).value
                        y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                        rc = wt.RECT()
                        if user32.GetWindowRect(h, ctypes.byref(rc)):
                            fx, _fy, dpi = _frame_thickness(h)
                            top_h = max(6, int(round(6 * dpi / 96.0)))
                            corner_w = max(12, int(round(12 * dpi / 96.0)))
                            if y < rc.top + top_h:
                                if x < rc.left + fx + corner_w:
                                    return HTTOPLEFT
                                if x >= rc.right - fx - corner_w:
                                    return HTTOPRIGHT
                                return HTTOP
                    except Exception:
                        pass
                return res

            if msg == _WM_APP_WIN_ACTION:
                # Runs strictly on the WinForms UI thread so ReleaseCapture + WM_NCLBUTTONDOWN actually works!
                try:
                    ht_code = int(wparam)
                    if ht_code and (user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000):
                        pt = wt.POINT()
                        user32.GetCursorPos(ctypes.byref(pt))
                        cur_tid = int(kernel32.GetCurrentThreadId())
                        pt_hwnd = user32.WindowFromPoint(pt)
                        pt_tid = int(user32.GetWindowThreadProcessId(pt_hwnd, None)) if pt_hwnd else 0
                        attached = False
                        if pt_tid and pt_tid != cur_tid:
                            attached = bool(user32.AttachThreadInput(cur_tid, pt_tid, True))
                        try:
                            user32.ReleaseCapture()
                        finally:
                            if attached:
                                user32.AttachThreadInput(cur_tid, pt_tid, False)
                        lparam_pt = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
                        user32.SendMessageW(h, WM_NCLBUTTONDOWN, ht_code, lparam_pt)
                except Exception:
                    pass
                return 0

            if msg == _WM_APP_WIN_FOCUS:
                _bring_hwnd_to_front(int(h))
                return 0

            return user32.CallWindowProcW(_OLD_WNDPROC, h, msg, wparam, lparam)

        cb = _WNDPROC_TYPE(_wndproc)
        old = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(cb, ctypes.c_void_p))
        if not old:
            return False
        _ACTIVE_WNDPROC_CB = cb
        _OLD_WNDPROC = old

        # Native Win11 rounded corners + subtle 1px DWM frame shadow
        try:
            corner_pref = ctypes.c_int(2)  # DWMWCP_ROUND
            dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref))
        except Exception:
            pass
        try:
            margins = _MARGINS(0, 0, 1, 0)
            dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
        except Exception:
            pass

        user32.SetWindowPos(
            hwnd, 0, 0, 0, 0, 0,
            SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
        )
        return True
    except Exception as exc:
        log.warning("BORDERLESS_FRAME_ERR: %s", exc)
        return False


def _load_window_state() -> dict:
    """Load persisted native window geometry & maximized state, validated against active monitors."""
    state: dict = {"width": 1280, "height": 840, "x": None, "y": None, "maximized": False}
    if not WINDOW_STATE_FILE.is_file():
        return state
    try:
        raw = json.loads(WINDOW_STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return state
        w = int(raw.get("width") or 1280)
        h = int(raw.get("height") or 840)
        state["width"] = max(920, min(w, 7680))
        state["height"] = max(600, min(h, 4320))
        state["maximized"] = bool(raw.get("maximized", False))
        rx, ry = raw.get("x"), raw.get("y")
        if isinstance(rx, (int, float)) and isinstance(ry, (int, float)):
            ix, iy = int(rx), int(ry)
            visible = False
            try:
                screens = webview.screens or []
                for sc in screens:
                    sx, sy, sw, sh = int(sc.x), int(sc.y), int(sc.width), int(sc.height)
                    if (ix + state["width"] > sx + 80) and (ix < sx + sw - 80) and (iy + 60 > sy) and (iy < sy + sh - 60):
                        visible = True
                        break
            except Exception:
                visible = (-100 <= ix <= 3840 and -40 <= iy <= 2160)
            if visible:
                state["x"] = ix
                state["y"] = iy
    except Exception:
        pass
    return state


def _save_window_state(state: dict) -> None:
    try:
        payload = {
            "width": max(920, int(state.get("width") or 1280)),
            "height": max(600, int(state.get("height") or 840)),
            "x": int(state["x"]) if isinstance(state.get("x"), (int, float)) else None,
            "y": int(state["y"]) if isinstance(state.get("y"), (int, float)) else None,
            "maximized": bool(state.get("maximized", False)),
        }
        tmp = WINDOW_STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(WINDOW_STATE_FILE)
    except Exception:
        pass


def _find_app_hwnd(own_process_only: bool = True) -> int:
    if sys.platform != "win32":
        return 0
    try:
        user32 = ctypes.windll.user32
        if own_process_only:
            my_pid = os.getpid()
            matched: list[int] = []
            buf = ctypes.create_unicode_buffer(128)
            ENUM_CB = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, _LPARAM)

            def _cb(hwnd, _lp):
                pid = wt.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if int(pid.value) == my_pid:
                    n = user32.GetWindowTextW(hwnd, buf, len(buf))
                    if n > 0 and buf.value in ("PolyStudio", "PolyStrata Studio"):
                        matched.append(int(hwnd))
                        return False
                return True

            user32.EnumWindows(ENUM_CB(_cb), 0)
            if matched:
                return matched[0]
        return int(user32.FindWindowW(None, "PolyStudio") or user32.FindWindowW(None, "PolyStrata Studio") or 0)
    except Exception:
        return 0


def _is_hwnd_maximized(hwnd: int) -> bool:
    if not hwnd or sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.user32.IsZoomed(hwnd))
    except Exception:
        return False


def _is_hwnd_minimized(hwnd: int) -> bool:
    if not hwnd or sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.user32.IsIconic(hwnd))
    except Exception:
        return False


class _FLASHWINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("hwnd", wt.HWND),
        ("dwFlags", wt.DWORD),
        ("uCount", wt.UINT),
        ("dwTimeout", wt.DWORD),
    ]


def _flash_window_taskbar(hwnd: int, count: int = 5) -> bool:
    """Gently flash the Windows taskbar icon ONLY when PolyStrata is minimized or unfocused."""
    if not hwnd or sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wt.HWND
        fg = int(user32.GetForegroundWindow() or 0)
        if fg == int(hwnd) and not _is_hwnd_minimized(hwnd):
            return False  # Already active in front of the user — no annoying flash
        FLASHW_ALL = 0x00000003
        FLASHW_TIMERNOFG = 0x0000000C
        fi = _FLASHWINFO(
            cbSize=ctypes.sizeof(_FLASHWINFO),
            hwnd=hwnd,
            dwFlags=FLASHW_ALL | FLASHW_TIMERNOFG,
            uCount=max(1, min(int(count), 10)),
            dwTimeout=0,
        )
        user32.FlashWindowEx.argtypes = [ctypes.POINTER(_FLASHWINFO)]
        user32.FlashWindowEx.restype = wt.BOOL
        return bool(user32.FlashWindowEx(ctypes.byref(fi)))
    except Exception:
        return False


def pick_port(preferred: int = 8081) -> int:
    for p in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return s.getsockname()[1]
            except OSError:
                continue
    return 0


APP_USER_MODEL_ID = "PolyStudio.Desktop"
_CACHED_HICON_BIG: int = 0
_CACHED_HICON_SM: int = 0


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [
        ("fmtid", _GUID),
        ("pid", wt.DWORD),
    ]


class _PROPVARIANT_LPWSTR(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("wReserved1", ctypes.c_ushort),
        ("wReserved2", ctypes.c_ushort),
        ("wReserved3", ctypes.c_ushort),
        ("pwszVal", ctypes.c_void_p),
        ("_pad", ctypes.c_uint64),
    ]


def _set_process_app_id() -> None:
    """Register explicit AppUserModelID BEFORE creating any window so Win11 separates PolyStrata from pythonw.exe."""
    if sys.platform != "win32":
        return
    try:
        shell32 = ctypes.windll.shell32
        shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [wt.LPCWSTR]
        shell32.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception as exc:
        log.warning("APP_USER_MODEL_ID_ERR: %s", exc)


def _configure_taskbar_identity(hwnd: int) -> bool:
    """Bind Win11 taskbar Jump List & Pin identity (name, icon, relaunch command) to PolyStudio instead of Python."""
    if not hwnd or sys.platform != "win32":
        return False
    try:
        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32

        iid_prop_store = _GUID(
            0x886D8EEB, 0x8CF2, 0x4446,
            (ctypes.c_ubyte * 8)(0x8D, 0x02, 0xCD, 0xBA, 0x1D, 0xBD, 0xCF, 0x99),
        )
        fmtid_aumid = _GUID(
            0x9F4C2855, 0x9F79, 0x4B39,
            (ctypes.c_ubyte * 8)(0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3),
        )

        shell32.SHGetPropertyStoreForWindow.argtypes = [
            wt.HWND, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)
        ]
        shell32.SHGetPropertyStoreForWindow.restype = ctypes.c_long

        ole32.CoTaskMemAlloc.argtypes = [ctypes.c_size_t]
        ole32.CoTaskMemAlloc.restype = ctypes.c_void_p
        ole32.PropVariantClear.argtypes = [ctypes.c_void_p]
        ole32.PropVariantClear.restype = ctypes.c_long

        p_store = ctypes.c_void_p()
        hr = shell32.SHGetPropertyStoreForWindow(wt.HWND(hwnd), ctypes.byref(iid_prop_store), ctypes.byref(p_store))
        if hr != 0 or not p_store.value:
            log.warning("TASKBAR_PROPSTORE_FAIL hr=0x%08x", hr & 0xFFFFFFFF)
            return False

        vtable = ctypes.cast(
            ctypes.cast(p_store, ctypes.POINTER(ctypes.c_void_p)).contents.value,
            ctypes.POINTER(ctypes.c_void_p),
        )
        fn_release = ctypes.WINFUNCTYPE(wt.ULONG, ctypes.c_void_p)(vtable[2])
        fn_set_value = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT_LPWSTR)
        )(vtable[6])
        fn_commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtable[7])

        poly_root = HERE.parent
        launcher_exe = poly_root / "PolyStudio.exe"
        if not launcher_exe.is_file():
            launcher_exe = poly_root / "PolyStrata Studio.exe"
        ico_file = HERE / "assets" / "app_icon.ico"

        if launcher_exe.is_file():
            relaunch_cmd = f'"{launcher_exe}"'
        else:
            relaunch_cmd = f'"{sys.executable}" "{HERE / "polystrata_app.py"}" --port 8080'

        if ico_file.is_file():
            relaunch_icon = f"{ico_file},0"
        elif launcher_exe.is_file():
            relaunch_icon = f"{launcher_exe},0"
        else:
            relaunch_icon = ""

        props: list[tuple[int, str]] = [
            (5, APP_USER_MODEL_ID),      # PKEY_AppUserModel_ID
            (4, "PolyStudio"),           # PKEY_AppUserModel_RelaunchDisplayNameResource
            (2, relaunch_cmd),           # PKEY_AppUserModel_RelaunchCommand
        ]
        if relaunch_icon:
            props.append((3, relaunch_icon))  # PKEY_AppUserModel_RelaunchIconResource

        VT_LPWSTR = 31
        all_ok = True
        try:
            for pid, val in props:
                pkey = _PROPERTYKEY(fmtid_aumid, pid)
                buf = ctypes.create_unicode_buffer(val)
                nbytes = ctypes.sizeof(buf)
                mem = ole32.CoTaskMemAlloc(nbytes)
                if not mem:
                    all_ok = False
                    continue
                ctypes.memmove(mem, ctypes.addressof(buf), nbytes)
                pv = _PROPVARIANT_LPWSTR()
                pv.vt = VT_LPWSTR
                pv.pwszVal = mem
                try:
                    shr = fn_set_value(p_store, ctypes.byref(pkey), ctypes.byref(pv))
                    if shr != 0:
                        all_ok = False
                        log.warning("TASKBAR_SETVALUE_FAIL pid=%d hr=0x%08x", pid, shr & 0xFFFFFFFF)
                finally:
                    ole32.PropVariantClear(ctypes.byref(pv))
            chr_commit = fn_commit(p_store)
            if chr_commit != 0:
                all_ok = False
                log.warning("TASKBAR_COMMIT_FAIL hr=0x%08x", chr_commit & 0xFFFFFFFF)
        finally:
            fn_release(p_store)
        return all_ok
    except Exception as exc:
        log.warning("TASKBAR_IDENTITY_ERR: %s", exc)
        return False


def sync_win11_titlebar(dark: bool = True) -> None:
    """Apply soft dark/light Windows 11 DWM attributes and custom Nano Banana window/taskbar icon."""
    global _CACHED_HICON_BIG, _CACHED_HICON_SM
    if sys.platform != "win32":
        return
    try:
        hwnd = _find_app_hwnd()
        if hwnd:
            user32 = ctypes.windll.user32
            user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
            user32.LoadImageW.restype = wt.HANDLE
            user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, _WPARAM, _LPARAM]
            user32.SendMessageW.restype = _LRESULT
            user32.SetClassLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
            user32.SetClassLongPtrW.restype = ctypes.c_void_p

            val = ctypes.c_int(1 if dark else 0)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(wt.HWND(hwnd), 20, ctypes.byref(val), ctypes.sizeof(val))
            ico = HERE / "assets" / "app_icon.ico"
            if ico.is_file():
                IMAGE_ICON = 1
                LR_LOADFROMFILE = 0x0010
                LR_DEFAULTSIZE = 0x0040
                WM_SETICON = 0x0080
                GCLP_HICON = -14
                GCLP_HICONSM = -34
                if not _CACHED_HICON_BIG:
                    cx = int(user32.GetSystemMetrics(11) or 48)  # SM_CXICON
                    cy = int(user32.GetSystemMetrics(12) or 48)  # SM_CYICON
                    h_big = user32.LoadImageW(None, str(ico), IMAGE_ICON, max(cx, 64), max(cy, 64), LR_LOADFROMFILE)
                    if not h_big:
                        h_big = user32.LoadImageW(None, str(ico), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
                    _CACHED_HICON_BIG = int(h_big or 0)
                if not _CACHED_HICON_SM:
                    sx = int(user32.GetSystemMetrics(49) or 16)  # SM_CXSMICON
                    sy = int(user32.GetSystemMetrics(50) or 16)  # SM_CYSMICON
                    h_sm = user32.LoadImageW(None, str(ico), IMAGE_ICON, max(sx, 24), max(sy, 24), LR_LOADFROMFILE)
                    _CACHED_HICON_SM = int(h_sm or _CACHED_HICON_BIG or 0)
                if _CACHED_HICON_BIG:
                    user32.SendMessageW(wt.HWND(hwnd), WM_SETICON, 1, _CACHED_HICON_BIG)
                    user32.SetClassLongPtrW(wt.HWND(hwnd), GCLP_HICON, ctypes.c_void_p(_CACHED_HICON_BIG))
                if _CACHED_HICON_SM:
                    user32.SendMessageW(wt.HWND(hwnd), WM_SETICON, 0, _CACHED_HICON_SM)
                    user32.SetClassLongPtrW(wt.HWND(hwnd), GCLP_HICONSM, ctypes.c_void_p(_CACHED_HICON_SM))
    except Exception:
        pass


# Hit-test codes for native WM_NCLBUTTONDOWN (executed on UI thread via _WM_APP_WIN_ACTION)
_HT_RESIZE_MAP = {
    "w": 10,   # HTLEFT
    "e": 11,   # HTRIGHT
    "n": 12,   # HTTOP
    "nw": 13,  # HTTOPLEFT
    "ne": 14,  # HTTOPRIGHT
    "s": 15,   # HTBOTTOM
    "sw": 16,  # HTBOTTOMLEFT
    "se": 17,  # HTBOTTOMRIGHT
}
_HTCAPTION = 2


def main() -> int:
    global _SINGLE_INSTANCE_MUTEX
    ap = argparse.ArgumentParser(description="PolyStudio Native Desktop App")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080, help="PolyStrata upstream port (default 8080)")
    ap.add_argument("--ui-port", type=int, default=8081, help="Preferred local UI proxy port (default 8081)")
    ap.add_argument("--allow-multiple", action="store_true", help="Bypass single-instance guard (debug only)")
    args = ap.parse_args()

    if not args.allow_multiple:
        acquired, h_mutex = _acquire_single_instance_mutex()
        if not acquired:
            pid, existing_port = _focus_existing_instance()
            log.info(
                "Single-instance guard: PolyStudio is already running (pid=%s, ui_port=%s); focused existing window and exiting.",
                pid or "?",
                existing_port or "?",
            )
            return 0
        _SINGLE_INSTANCE_MUTEX = h_mutex

    ChatProxyHandler.upstream_host = args.host
    ChatProxyHandler.upstream_port = args.port

    srv = None
    try:
        ui_port = pick_port(args.ui_port)
        srv = ThreadingHTTPServer(("127.0.0.1", ui_port), ChatProxyHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        if not args.allow_multiple:
            _write_instance_info(ui_port, 0)

        url = f"http://127.0.0.1:{ui_port}"
        profile_dir = HERE / ".webview_profile"
        profile_dir.mkdir(exist_ok=True)
        _set_process_app_id()
        _enable_webview2_nonclient_regions()
        win_state = _load_window_state()
        log.info("Native WebView2 app starting -> UI %s -> PolyStrata http://%s:%d (state=%s)", url, args.host, args.port, win_state)

        win = webview.create_window(
            title="PolyStudio",
            url=url,
            width=win_state["width"],
            height=win_state["height"],
            x=win_state["x"],
            y=win_state["y"],
            maximized=win_state["maximized"],
            min_size=(920, 600),
            background_color="#070708",
            text_select=True,
        )

        state_lock = threading.Lock()
        save_timer: list[threading.Timer | None] = [None]
        app_hwnd: list[int] = [0]

        def _get_hwnd() -> int:
            if not app_hwnd[0]:
                app_hwnd[0] = _find_app_hwnd()
            return app_hwnd[0]

        def handle_window_ctrl(action: str, payload: dict) -> dict:
            hwnd = _get_hwnd()
            if not hwnd or sys.platform != "win32":
                return {"ok": True, "native": True, "maximized": False}
            user32 = ctypes.windll.user32
            WM_CLOSE = 0x0010
            if action == "state":
                return {"ok": True, "native": True, "maximized": _is_hwnd_maximized(hwnd)}
            if action == "minimize":
                user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
                return {"ok": True, "native": True, "maximized": False}
            if action == "toggle_maximize":
                was_max = _is_hwnd_maximized(hwnd)
                user32.ShowWindow(hwnd, 9 if was_max else 3)  # SW_RESTORE / SW_MAXIMIZE
                return {"ok": True, "native": True, "maximized": not was_max}
            if action == "close":
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                return {"ok": True, "native": True}
            if action == "drag":
                user32.PostMessageW(hwnd, _WM_APP_WIN_ACTION, _HTCAPTION, 0)
                return {"ok": True, "native": True}
            if action == "resize":
                edge = str(payload.get("edge") or "").lower()
                ht_code = _HT_RESIZE_MAP.get(edge)
                if ht_code and not _is_hwnd_maximized(hwnd):
                    user32.PostMessageW(hwnd, _WM_APP_WIN_ACTION, ht_code, 0)
                return {"ok": True, "native": True}
            if action == "flash":
                flashed = _flash_window_taskbar(hwnd, count=int(payload.get("count") or 5))
                return {"ok": True, "native": True, "flashed": flashed}
            if action == "hwnd":
                return {"ok": True, "native": True, "hwnd": hwnd}
            if action == "focus":
                if _ACTIVE_WNDPROC_CB is not None:
                    user32.PostMessageW(hwnd, _WM_APP_WIN_FOCUS, 0, 0)
                else:
                    _bring_hwnd_to_front(hwnd)
                return {"ok": True, "native": True}
            return {"ok": False, "native": True, "error": f"Unknown action: {action}"}

        ChatProxyHandler.window_ctrl_handler = handle_window_ctrl

        def _schedule_save() -> None:
            with state_lock:
                if save_timer[0] is not None:
                    save_timer[0].cancel()
                tm = threading.Timer(0.4, lambda: _save_window_state(dict(win_state)))
                tm.daemon = True
                save_timer[0] = tm
                tm.start()

        def _capture_bounds(force_save: bool = False) -> None:
            hwnd = _get_hwnd()
            is_min = _is_hwnd_minimized(hwnd)
            is_max = _is_hwnd_maximized(hwnd)
            with state_lock:
                if not is_min:
                    win_state["maximized"] = is_max
                if not is_max and not is_min:
                    try:
                        w, h = int(win.width), int(win.height)
                        x, y = int(win.x), int(win.y)
                        if w >= 920 and h >= 600 and x > -10000 and y > -10000:
                            win_state["width"] = w
                            win_state["height"] = h
                            win_state["x"] = x
                            win_state["y"] = y
                    except Exception:
                        pass
                snap = dict(win_state)
            if force_save:
                with state_lock:
                    if save_timer[0] is not None:
                        save_timer[0].cancel()
                        save_timer[0] = None
                _save_window_state(snap)
            else:
                _schedule_save()

        def on_shown():
            hwnd = _get_hwnd()
            if not args.allow_multiple and hwnd:
                _write_instance_info(ui_port, hwnd)
            _configure_taskbar_identity(hwnd)
            sync_win11_titlebar(True)
            _install_borderless_frame(hwnd)
            if win_state.get("maximized") and not _is_hwnd_maximized(hwnd):
                try:
                    win.maximize()
                except Exception:
                    pass
            # Lazy-load architecture: never force-load the GPU model on startup.
            # PolyStudio opens immediately at 0 MiB VRAM; the selected model loads on-demand
            # when the user sends a message, runs an action, or clicks "Load model".
            setup_st = pc_config.validate_setup_state()
            if setup_st.get("ready"):
                log.info(
                    "ENGINE_LAZY_STANDBY active_model=%s active_variant=%s (waiting for user message or Load model)",
                    setup_st.get("active_model_id"),
                    setup_st.get("active_variant_id"),
                )
            else:
                log.info("SETUP_GATE_ACTIVE reason=%s step=%s missing=%s", setup_st.get("reason"), setup_st.get("step"), setup_st.get("missing_models"))
            updater.get_updater(log.info).start_background_checker()

        def on_maximized():
            with state_lock:
                win_state["maximized"] = True
            _schedule_save()

        def on_restored():
            with state_lock:
                win_state["maximized"] = False
            _capture_bounds(force_save=False)

        def on_resized(*_a):
            _capture_bounds(force_save=False)

        def on_moved(*_a):
            _capture_bounds(force_save=False)

        def on_closing():
            _capture_bounds(force_save=True)

        win.events.shown += on_shown
        win.events.maximized += on_maximized
        win.events.restored += on_restored
        win.events.resized += on_resized
        win.events.moved += on_moved
        win.events.closing += on_closing

        webview.start(gui="edgechromium", storage_path=str(profile_dir), private_mode=False)
    finally:
        ChatProxyHandler.window_ctrl_handler = None
        ENGINE_MGR.stop(args.host, args.port)
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        if not args.allow_multiple:
            _clear_instance_info()
            _release_single_instance_mutex(_SINGLE_INSTANCE_MUTEX)
            _SINGLE_INSTANCE_MUTEX = 0
        log.info("Native WebView2 app closed cleanly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
