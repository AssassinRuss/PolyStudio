#!/usr/bin/env python3
"""Safe Local Shell, Code Verification & Headless Visual Preview MCP Server for PolyStrata Coding Mode (Qwen4-35B-A3B).

Provides 5 high-leverage, deterministic verification & vision tools over MCP stdio (2025-06-18):
  1. run_command    - Execute a bounded PowerShell 5.1 command inside allowed workspace roots
                      (hard timeout, process-tree cleanup, destructive-command guard, smart head+tail truncation)
  2. verify_code    - Instant syntax & static sanity check for .py, .js/.mjs, .html (validates importmap JSON
                      + every inline <script> via `node --check`), .json, and .c/.cpp (if compiler on PATH)
  3. preview_html   - Render a local .html file or localhost URL in headless Chrome/Edge (CPU SwiftShader WebGL2,
                      0 MB GPU VRAM!), capture JS/console/network errors, optionally run a JS action, and return
                      the rendered screenshot directly to Qwen4 Vision (mmproj)
  4. compare_images - Stitch two local images side-by-side (LEFT | RIGHT with labels) and return to Qwen4 Vision
  5. capture_screen - Capture a Windows desktop or specific window screenshot (DPI-aware, 0 MB VRAM) directly to Vision

Includes State-Delta SmartLoopGuard (zero false positives when output changes).
"""
from __future__ import annotations

import ast
import base64
import ctypes
from ctypes import wintypes
import http.server
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

try:
    from PIL import Image, ImageDraw, ImageGrab, ImageStat  # type: ignore
    HAS_PIL = True
except Exception:
    HAS_PIL = False

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from loop_guard import SmartLoopGuard  # noqa: E402
try:
    import access_policy as _access_policy  # noqa: E402
except Exception:
    _access_policy = None

SERVER_NAME = "coding-shell-mcp"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2025-06-18"

POLY_ROOT = HERE.parent
PROJECTS_FILE = POLY_ROOT / "chats" / "projects.json"

def _default_cwd() -> Path:
    ws = Path.home() / "Documents" / "PolyStudio Projects"
    legacy_ws = Path.home() / "Documents" / "PolyStrata Projects"
    if not ws.is_dir() and legacy_ws.is_dir():
        return legacy_ws.resolve()
    ws.mkdir(parents=True, exist_ok=True)
    return ws.resolve()

DEFAULT_CWD = _default_cwd()

def _build_work_roots(extra_roots: list[Path] | None = None) -> list[Path]:
    home = Path.home()
    cands: list[Path] = [
        POLY_ROOT,
        DEFAULT_CWD,
        home,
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

ALLOWED_WORK_ROOTS = _build_work_roots()
BLOCKED_ROOTS = [
    Path(r"C:\Windows").resolve(),
    Path(r"C:\Program Files").resolve(),
    Path(r"C:\Program Files (x86)").resolve(),
]

MAX_OUTPUT_CHARS = 12000
HEAD_CHARS = 4000
TAIL_CHARS = 7800
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Guard against catastrophic host/OS destruction (still lets user run builds, tests, git, linters, scripts)
DANGEROUS_PATTERNS = [
    (re.compile(r"\b(format-volume|format\.com|diskpart|bcdedit|cipher\s+/w|clear-disk|initialize-disk)\b", re.I), "disk/boot modification"),
    (re.compile(r"(?:^|[;&|(\n])\s*(?:cmd(?:\.exe)?\s+(?:/[a-z]\s+)*[\"']?\s*)?format(?:\.com|\.exe)?\s+(?:[^\n;&|]*\s)?[a-z]:(?:\s|$|[;&|\"'/])", re.I), "disk/boot modification"),
    (re.compile(r"\b(shutdown|restart-computer|stop-computer)\b", re.I), "system power/reboot command"),
    (re.compile(r"\breg\s+(delete|add)\s+hk(lm|cr|u)\b", re.I), "system registry modification"),
    (re.compile(r"\b(schtasks\s+/create|sc\s+(delete|config))\b", re.I), "persistent Windows service/task modification"),
    (re.compile(r"\b(remove-item|del|erase|rd|rmdir|rm)\b[^\n]*(c:\\windows|system32|program files)", re.I), "deletion in Windows system directory"),
    (re.compile(r"\b(rm\s+-rf\s+/(\s|$)|rd\s+/s\s+/q\s+c:\\(\s|$)|remove-item\s+[^\n]*-recurse[^\n]*c:\\(\s|$))", re.I), "root drive wipe"),
]

LOOP_GUARD = SmartLoopGuard(notice_at=3, warn_at=4, break_at=5)


def _ctx_base_and_roots(args: dict[str, Any]) -> tuple[Path, list[Path]]:
    extra: list[Path] = []
    base = DEFAULT_CWD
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
                if base == DEFAULT_CWD and not proj_raw and cd.is_dir():
                    base = cd
        except Exception:
            pass
    return base, extra


def _resolve_path(raw: str | None, default: Path | None = None, base_dir: Path | None = None) -> Path:
    if not raw or not str(raw).strip():
        if default is not None:
            return default
        raise ValueError("path is required")
    p = Path(os.path.expandvars(os.path.expanduser(str(raw).strip())))
    if not p.is_absolute():
        p = ((base_dir or default or DEFAULT_CWD) / p).resolve()
    else:
        p = p.resolve()
    return p


def _check_allowed_cwd(p: Path, extra_roots: list[Path] | None = None, policy_approved: bool = False) -> None:
    for blk in BLOCKED_ROOTS:
        try:
            p.relative_to(blk)
            raise PermissionError(f"Running commands inside protected system directory is blocked: {blk}")
        except ValueError:
            pass
    if policy_approved:
        return
    # Dynamically refresh workspace roots on every call so newly added projects work immediately without GPU restart
    roots = _build_work_roots(extra_roots)
    for root in roots:
        try:
            p.relative_to(root)
            return
        except ValueError:
            continue
    allowed = ", ".join(str(r) for r in roots)
    raise PermissionError(f"cwd must be inside allowed workspace roots ({allowed}). Refused: {p}")


def _truncate_output(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    omitted = len(text) - HEAD_CHARS - TAIL_CHARS
    return (
        text[:HEAD_CHARS]
        + f"\n\n... [truncated {omitted:,} chars — showing head + tail to preserve errors/tracebacks] ...\n\n"
        + text[-TAIL_CHARS:]
    )


TASKS_FILE = HERE / ".tasks_state.json"
ACTIVE_CHAT_FILE = HERE / ".active_chat_id"
_TASKS_LOCK = threading.Lock()


def auto_task_summary(cmd: str) -> str:
    """Generate a concise 2-5 word English task title as fallback when model omits summary."""
    raw = str(cmd or "").strip()
    if not raw:
        return "Shell command"
    first = raw.splitlines()[0].strip()
    # Strip common PS preludes or env assignments
    first = re.sub(r"^\$env:[A-Za-z0-9_]+\s*=\s*[^;]+;\s*", "", first, flags=re.I)
    seg = first.split(";")[0].strip()
    low = seg.lower()

    m = re.search(r"\bpip\s+install\s+([^\s;|&]+)", seg, re.I)
    if m:
        pkg = m.group(1).strip("\"'")
        return f"Install {pkg}"[:48]
    m = re.search(r"\bgit\s+(status|diff|log|add|commit|push|pull|checkout|branch|clone|reset|stash)\b", seg, re.I)
    if m:
        return f"Git {m.group(1).lower()}"
    m = re.search(r"\bpython(?:3)?(?:\.exe)?\s+(?:\"([^\"]+\.py)\"|'([^']+\.py)'|([^\s;]+\.py))", seg, re.I)
    if m:
        script_path = m.group(1) or m.group(2) or m.group(3)
        return f"Run {Path(script_path).name}"[:48]
    if re.search(r"\bpython(?:3)?(?:\.exe)?\s+-c\b", seg, re.I):
        if "import " in low:
            mi = re.search(r"import\s+([A-Za-z0-9_.,\s]+)", seg)
            if mi:
                mod = mi.group(1).split(",")[0].strip().split()[0]
                return f"Check Python module {mod}"[:48]
        return "Run Python snippet"
    m = re.search(r"\b(?:Copy-Item|cp|copy)\s+(?:\"([^\"]+)\"|'([^']+)'|([^\s;]+))", seg, re.I)
    if m:
        src_p = m.group(1) or m.group(2) or m.group(3)
        return f"Copy {Path(src_p).name}"[:48]
    m = re.search(r"\b(?:Remove-Item|rm|del)\s+(?:\"([^\"]+)\"|'([^']+)'|([^\s;]+))", seg, re.I)
    if m:
        rem_p = m.group(1) or m.group(2) or m.group(3)
        return f"Remove {Path(rem_p).name}"[:48]
    m = re.search(r"\b(?:Get-ChildItem|dir|ls)\b", seg, re.I)
    if m:
        return "List directory files"
    m = re.search(r"\b(?:Select-String|rg|grep)\b", seg, re.I)
    if m:
        return "Search text in files"
    m = re.search(r"\bnode\s+(?:--check\s+)?(?:\"([^\"]+\.(?:js|mjs|cjs|ts))\"|'([^']+\.(?:js|mjs|cjs|ts))'|([^\s;]+\.(?:js|mjs|cjs|ts)))", seg, re.I)
    if m:
        js_p = m.group(1) or m.group(2) or m.group(3)
        verb = "Check" if "--check" in low else "Run"
        return f"{verb} {Path(js_p).name}"[:48]
    m = re.search(r"\b(npm|npx|pnpm|yarn|uv|pytest|cargo|gcc|clang|cmake|msbuild)\s+([^\s;|&]+)", seg, re.I)
    if m:
        return f"{m.group(1)} {m.group(2)}"[:48]
    # Generic concise fallback
    clean = re.sub(r"\s+", " ", seg).strip()
    return (clean[:42].rstrip() + "…") if len(clean) > 43 else clean


def _read_active_chat_meta() -> tuple[str, Path | None]:
    try:
        if ACTIVE_CHAT_FILE.is_file():
            d = json.loads(ACTIVE_CHAT_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                cid = str(d.get("chat_id") or "").strip()
                cdir_s = str(d.get("chat_dir") or "").strip()
                cdir = Path(cdir_s) if cdir_s else None
                return cid, cdir
    except Exception:
        pass
    return "", None


def _tasks_file_for_chat(chat_id: str, chat_dir: Path | None = None) -> Path:
    if chat_dir is not None:
        try:
            chat_dir.mkdir(parents=True, exist_ok=True)
            return chat_dir / "tasks.json"
        except Exception:
            pass
    if chat_id:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", chat_id).strip("._-")[:80]
        if safe:
            d = POLY_ROOT / "chats" / "Qwen4-35B-A3B" / safe
            try:
                d.mkdir(parents=True, exist_ok=True)
                return d / "tasks.json"
            except Exception:
                pass
    return TASKS_FILE


def _record_task_state(task_id: str, patch: dict[str, Any], tasks_path: Path | None = None) -> None:
    """Persist live/recent agent shell task metadata in per-chat tasks.json."""
    target = tasks_path or TASKS_FILE
    with _TASKS_LOCK:
        try:
            items: list[dict[str, Any]] = []
            if target.is_file():
                try:
                    raw = json.loads(target.read_text(encoding="utf-8"))
                    if isinstance(raw, list):
                        items = raw
                except Exception:
                    items = []
            found = None
            for it in items:
                if isinstance(it, dict) and it.get("id") == task_id:
                    found = it
                    break
            if found is None:
                found = {"id": task_id}
                items.insert(0, found)
            found.update(patch)
            items = items[:200]
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(target)
        except Exception:
            pass


def _kill_process_tree(pid: int) -> None:
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception:
        pass


_WIN_FALLBACK_ENCODINGS: tuple[str, ...] | None = None


def _windows_fallback_encodings() -> tuple[str, ...]:
    global _WIN_FALLBACK_ENCODINGS
    if _WIN_FALLBACK_ENCODINGS is not None:
        return _WIN_FALLBACK_ENCODINGS
    encs: list[str] = []
    if sys.platform == "win32":
        try:
            oem = ctypes.windll.kernel32.GetOEMCP()
            if oem and oem != 65001:
                encs.append(f"cp{oem}")
        except Exception:
            pass
        try:
            acp = ctypes.windll.kernel32.GetACP()
            if acp and acp != 65001 and f"cp{acp}" not in encs:
                encs.append(f"cp{acp}")
        except Exception:
            pass
    for fb in ("cp866", "cp1251"):
        if fb not in encs:
            encs.append(fb)
    _WIN_FALLBACK_ENCODINGS = tuple(encs)
    return _WIN_FALLBACK_ENCODINGS


def _decode_shell_bytes(raw: bytes | None) -> str:
    """Decode subprocess bytes cleanly: strict UTF-8 first, then per-line fallback to Windows OEM/ANSI (fixes CP866 garbling)."""
    if not raw:
        return ""
    try:
        return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        pass
    fallbacks = _windows_fallback_encodings()
    parts: list[str] = []
    for chunk in raw.splitlines(keepends=True):
        try:
            parts.append(chunk.decode("utf-8"))
            continue
        except UnicodeDecodeError:
            pass
        decoded = None
        for enc in fallbacks:
            try:
                decoded = chunk.decode(enc)
                break
            except (UnicodeDecodeError, LookupError):
                continue
        parts.append(decoded if decoded is not None else chunk.decode("utf-8", errors="replace"))
    return "".join(parts).replace("\r\n", "\n").replace("\r", "\n")


_CLIXML_BLOCK_RE = re.compile(r"(?:^|\n)#<\s*CLIXML\s*\n(<Objs\b[^>]*>.*?</Objs>)", re.DOTALL)
_CLIXML_ESC_RE = re.compile(r"_x([0-9A-Fa-f]{4})_")


def _unescape_clixml_text(text: str) -> str:
    return _CLIXML_ESC_RE.sub(lambda m: chr(int(m.group(1), 16)), text)


def _strip_ps_clixml_progress(stderr_text: str) -> str:
    """Strip Windows PowerShell CLIXML progress-bar noise from stderr while preserving all real errors/warnings."""
    if not stderr_text or "CLIXML" not in stderr_text or "<Objs" not in stderr_text:
        return stderr_text

    def _replace_block(m: re.Match[str]) -> str:
        raw_xml = m.group(1)
        try:
            root = ET.fromstring(raw_xml)
        except Exception:
            # Truncated or malformed XML — never risk dropping real stderr text
            return m.group(0)
        remaining = [ch for ch in list(root) if (ch.attrib.get("S") or "").strip().lower() != "progress"]
        if not remaining:
            return ""
        # If every remaining element is a simple <S S="Error|Warning|..."> text node, decode cleanly
        if all(ch.tag.rsplit("}", 1)[-1] == "S" for ch in remaining):
            decoded_parts = [_unescape_clixml_text(ch.text or "") for ch in remaining]
            joined = "".join(decoded_parts).replace("\r\n", "\n").replace("\r", "\n").strip("\n")
            return ("\n" + joined) if joined else ""
        # Complex non-progress objects — keep original block intact so nothing is lost
        return m.group(0)

    cleaned = _CLIXML_BLOCK_RE.sub(_replace_block, stderr_text)
    return cleaned.strip("\n") if cleaned != stderr_text else stderr_text


def tool_run_command(args: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    cmd = str(args.get("command") or "").strip()
    if not cmd:
        raise ValueError("command is required")

    for pat, reason in DANGEROUS_PATTERNS:
        if pat.search(cmd):
            raise PermissionError(f"Blocked dangerous command ({reason}). Ask the user to run it manually if intended.")

    base_dir, extra_roots = _ctx_base_and_roots(args)
    cwd = _resolve_path(args.get("cwd"), default=base_dir, base_dir=base_dir)
    _check_allowed_cwd(cwd, extra_roots=extra_roots, policy_approved=bool(args.get("_policy_approved")))
    if not cwd.exists() or not cwd.is_dir():
        raise FileNotFoundError(f"Working directory does not exist: {cwd}")

    timeout_s = float(args.get("timeout_sec") if args.get("timeout_sec") is not None else 30.0)
    timeout_s = max(1.0, min(timeout_s, 85.0))

    shell_name = str(args.get("shell") or "powershell").strip().lower()
    if shell_name == "cmd":
        # Pass raw command string so Python's list2cmdline does not inject backslashes before inner quotes;
        # cmd.exe /d /c strips only the outermost pair of quotes and preserves all inner quotes verbatim.
        argv: str | list[str] = f'cmd.exe /d /c "{cmd}"'
    else:
        cmd_exec = cmd
        if _access_policy is not None and hasattr(_access_policy, "unwrap_nested_powershell"):
            cmd_exec, unwrapped = _access_policy.unwrap_nested_powershell(cmd)
            if unwrapped:
                for pat, reason in DANGEROUS_PATTERNS:
                    if pat.search(cmd_exec):
                        raise PermissionError(f"Blocked dangerous command ({reason}). Ask the user to run it manually if intended.")
        ps_prelude = (
            "$ProgressPreference = 'SilentlyContinue'; "
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$OutputEncoding = [System.Text.Encoding]::UTF8; "
        )
        full_ps = ps_prelude + cmd_exec
        # Pass via UTF-16LE -EncodedCommand so quotes, `$_`, Cyrillic paths, and multi-line scripts
        # arrive verbatim without Windows CreateProcess / CRT argument-mangling.
        enc_ps = base64.b64encode(full_ps.encode("utf-16-le")).decode("ascii")
        if len(enc_ps) <= 24000:
            argv = [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-EncodedCommand",
                enc_ps,
            ]
        else:
            argv = [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                full_ps,
            ]

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    # Prepend PolyStrata's own full CPython + pip Scripts dir to PATH so `python` / `pip`
    # never fall back to broken MSYS2 python (no pip) or Microsoft Store WindowsApps stubs.
    py_dir = Path(sys.executable).resolve().parent
    prepend_dirs: list[str] = [str(py_dir)]
    scripts_sub = py_dir / "Scripts"
    if scripts_sub.is_dir():
        prepend_dirs.append(str(scripts_sub))
    if py_dir.name.lower() == "scripts" and (py_dir.parent / "pyvenv.cfg").is_file():
        env["VIRTUAL_ENV"] = str(py_dir.parent)

    old_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    normal_parts: list[str] = []
    winapps_parts: list[str] = []
    seen_low = {p.lower() for p in prepend_dirs}
    for p in old_parts:
        pl = p.lower()
        if pl in seen_low:
            continue
        seen_low.add(pl)
        if "microsoft\\windowsapps" in pl:
            winapps_parts.append(p)
        else:
            normal_parts.append(p)
    env["PATH"] = os.pathsep.join(prepend_dirs + normal_parts + winapps_parts)

    task_id = f"sh_{int(time.time() * 1000)}_{os.getpid()}_{threading.get_ident() & 0xffff:x}"
    source = str(args.get("_source") or "agent")
    is_agent_task = (source == "agent")
    active_cid, active_cdir = _read_active_chat_meta()
    chat_id = str(args.get("_chat_id") or "").strip() or active_cid
    explicit_cdir = str(args.get("_chat_dir") or "").strip()
    chat_dir = Path(explicit_cdir) if explicit_cdir else (active_cdir if (chat_id and chat_id == active_cid) else None)
    raw_summary = str(args.get("summary") or "").strip()
    summary = (raw_summary.splitlines()[0].strip()[:80] if raw_summary else "") or auto_task_summary(cmd)
    tasks_path = _tasks_file_for_chat(chat_id, chat_dir) if is_agent_task else None
    on_pid_cb = args.get("_on_pid")
    t_start = time.time()

    proc = subprocess.Popen(
        argv,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW,
    )
    if _access_policy is not None and is_agent_task:
        try:
            _access_policy.register_owned_pid(chat_id, proc.pid)
        except Exception:
            pass
    if callable(on_pid_cb):
        try:
            on_pid_cb(proc.pid)
        except Exception:
            pass
    if is_agent_task:
        _record_task_state(task_id, {
            "chat_id": chat_id,
            "pid": proc.pid,
            "source": source,
            "summary": summary,
            "command": cmd[:2000],
            "cwd": str(cwd),
            "status": "running",
            "started_at": t_start,
            "ended_at": None,
            "exit_code": None,
            "output": "",
        }, tasks_path=tasks_path)
    timed_out = False
    try:
        raw_out, raw_err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_tree(proc.pid)
        try:
            raw_out, raw_err = proc.communicate(timeout=3)
        except Exception:
            raw_out, raw_err = b"", b""
    finally:
        if _access_policy is not None and is_agent_task:
            try:
                _access_policy.register_owned_tree(chat_id, proc.pid)
            except Exception:
                pass
        if callable(on_pid_cb):
            try:
                on_pid_cb(0)
            except Exception:
                pass

    out = _decode_shell_bytes(raw_out)
    err = _decode_shell_bytes(raw_err)
    if shell_name != "cmd" and err:
        err = _strip_ps_clixml_progress(err)

    rc = proc.returncode if not timed_out else -1
    t_end = time.time()
    combined_preview = ((out or "") + ("\n" + err if err else "")).strip()
    if len(combined_preview) > 80000:
        combined_preview = combined_preview[:20000] + "\n...\n" + combined_preview[-58000:]
    if is_agent_task:
        # If task was externally killed from Background Tasks UI, preserve 'killed' status
        final_status = "timeout" if timed_out else ("done" if rc == 0 else "error")
        try:
            if tasks_path and tasks_path.is_file():
                cur_items = json.loads(tasks_path.read_text(encoding="utf-8"))
                for it in cur_items:
                    if it.get("id") == task_id and it.get("status") == "killed":
                        final_status = "killed"
                        break
        except Exception:
            pass
        _record_task_state(task_id, {
            "status": final_status,
            "ended_at": t_end,
            "duration_s": round(t_end - t_start, 2),
            "exit_code": rc,
            "output": combined_preview,
        }, tasks_path=tasks_path)

    parts: list[str] = [f"cwd: {cwd}", f"exit_code: {rc}" + (f" (TIMED OUT after {timeout_s:.0f}s — process tree killed)" if timed_out else "")]
    if out and out.strip():
        parts.append("STDOUT:\n" + _truncate_output(out.rstrip()))
    if err and err.strip():
        parts.append("STDERR:\n" + _truncate_output(err.rstrip()))
    if (not out or not out.strip()) and (not err or not err.strip()):
        parts.append("(no output)")

    is_err = timed_out or (rc != 0)
    return [{"type": "text", "text": "\n\n".join(parts)}], is_err


class _ScriptExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.scripts: list[dict[str, Any]] = []
        self._in_script = False
        self._cur: dict[str, Any] | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            amap = {k.lower(): (v or "") for k, v in attrs}
            self._in_script = True
            self._buf = []
            self._cur = {
                "type": amap.get("type", "").strip().lower(),
                "src": amap.get("src", "").strip(),
                "line": self.getpos()[0],
            }

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_script and self._cur is not None:
            self._cur["code"] = "".join(self._buf)
            self.scripts.append(self._cur)
            self._in_script = False
            self._cur = None
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._buf.append(data)


def _node_check_code(code: str, is_module: bool, label: str) -> tuple[bool, str]:
    node = shutil.which("node")
    if not node:
        return True, f"SKIP {label}: node not found on PATH"
    suffix = ".mjs" if is_module else ".js"
    with tempfile.TemporaryDirectory(prefix="qwen4_chk_") as td:
        tmp = Path(td) / f"check{suffix}"
        tmp.write_text(code, encoding="utf-8")
        pr = subprocess.run(
            [node, "--check", str(tmp)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
        if pr.returncode == 0:
            return True, f"OK {label} ({len(code.splitlines())} lines, node --check passed)"
        msg = (pr.stderr or pr.stdout or "syntax error").strip()
        msg = msg.replace(str(tmp), label)
        return False, f"FAIL {label}:\n{_truncate_output(msg)}"


def tool_verify_code(args: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    base_dir, _ = _ctx_base_and_roots(args)
    p = _resolve_path(args.get("path", ""), base_dir=base_dir)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {p}")
    if p.is_dir():
        raise IsADirectoryError(f"Path is a directory: {p}")

    ext = p.suffix.lower()
    text = p.read_text(encoding="utf-8", errors="replace")

    if ext == ".py":
        try:
            ast.parse(text, filename=str(p))
            return [{"type": "text", "text": f"OK: {p} ({len(text.splitlines())} lines) — Python AST syntax valid."}], False
        except SyntaxError as exc:
            err_msg = f"FAIL: Python SyntaxError in {p} line {exc.lineno}, col {exc.offset}: {exc.msg}\n  {(exc.text or '').rstrip()}"
            return [{"type": "text", "text": err_msg}], True

    if ext == ".json":
        try:
            json.loads(text)
            return [{"type": "text", "text": f"OK: {p} ({len(text.splitlines())} lines) — valid JSON."}], False
        except json.JSONDecodeError as exc:
            return [{"type": "text", "text": f"FAIL: JSONDecodeError in {p} line {exc.lineno}, col {exc.colno}: {exc.msg}"}], True

    if ext in (".js", ".mjs", ".cjs"):
        node = shutil.which("node")
        if not node:
            return [{"type": "text", "text": "SKIP: node not found on PATH."}], False
        pr = subprocess.run(
            [node, "--check", str(p)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
        if pr.returncode == 0:
            return [{"type": "text", "text": f"OK: {p} ({len(text.splitlines())} lines) — node --check passed."}], False
        return [{"type": "text", "text": f"FAIL: {p}:\n{_truncate_output((pr.stderr or pr.stdout).strip())}"}], True

    if ext in (".html", ".htm"):
        parser = _ScriptExtractor()
        parser.feed(text)
        parser.close()
        checks: list[str] = []
        any_fail = False
        if not parser.scripts:
            checks.append("WARN: No <script> blocks found in HTML.")
        for idx, sc in enumerate(parser.scripts, 1):
            st = sc["type"]
            ln = sc["line"]
            code = sc["code"]
            if sc["src"] and not code.strip():
                checks.append(f"OK script #{idx} (line {ln}): external src={sc['src']}")
                continue
            if st in ("importmap", "application/json", "application/ld+json"):
                try:
                    parsed = json.loads(code)
                    extra = ""
                    if st == "importmap" and isinstance(parsed, dict) and isinstance(parsed.get("imports"), dict):
                        extra = f" ({len(parsed['imports'])} import mappings)"
                    checks.append(f"OK script #{idx} (line {ln}, {st}): valid JSON{extra}")
                except json.JSONDecodeError as exc:
                    any_fail = True
                    checks.append(f"FAIL script #{idx} (line {ln}, {st}): JSONDecodeError line {exc.lineno}: {exc.msg}")
                continue
            if st and st not in ("module", "text/javascript", "application/javascript"):
                checks.append(f"SKIP script #{idx} (line {ln}, type={st})")
                continue
            ok, msg = _node_check_code(code, is_module=(st == "module"), label=f"script #{idx} (HTML line {ln}, {st or 'classic'})")
            if not ok:
                any_fail = True
            checks.append(msg)

        status = "FAIL" if any_fail else "OK"
        summary = f"{status}: {p} ({len(text.splitlines())} lines, {len(parser.scripts)} script block(s)):\n" + "\n".join(checks)
        return [{"type": "text", "text": summary}], any_fail

    if ext in (".c", ".cpp", ".cc", ".cxx", ".h", ".hpp"):
        compiler = shutil.which("clang++") if ext in (".cpp", ".cc", ".cxx", ".hpp") else shutil.which("clang")
        if not compiler:
            compiler = shutil.which("g++") if ext in (".cpp", ".cc", ".cxx", ".hpp") else shutil.which("gcc")
        if not compiler:
            return [{"type": "text", "text": f"SKIP: No clang/gcc compiler found on PATH to syntax-check {p}."}], False
        pr = subprocess.run(
            [compiler, "-fsyntax-only", str(p)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
        if pr.returncode == 0:
            return [{"type": "text", "text": f"OK: {p} — {Path(compiler).name} -fsyntax-only passed."}], False
        return [{"type": "text", "text": f"FAIL: {p}:\n{_truncate_output((pr.stderr or pr.stdout).strip())}"}], True

    return [{"type": "text", "text": f"No built-in syntax checker for extension '{ext}' ({p}). Use run_command with the appropriate toolchain."}], False


# ===== Headless Chrome/Edge CDP Visual Preview (0 MB VRAM via SwiftShader WebGL2) =====
BROWSER_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def _find_chromium_exe() -> str:
    for cand in BROWSER_CANDIDATES:
        if cand and Path(cand).is_file():
            return cand
    for name in ("chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    raise FileNotFoundError("Neither Chrome nor Edge was found on this machine for preview_html.")


class _CDPClient:
    """Minimal stdlib RFC 6455 WebSocket client for local Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        _, rest = ws_url.split("ws://", 1)
        hostport, path = rest.split("/", 1)
        host, port_s = hostport.split(":", 1)
        self.sock = socket.create_connection((host, int(port_s)), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET /{path} HTTP/1.1\r\n"
            f"Host: {hostport}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("CDP WebSocket handshake closed unexpectedly")
            buf += chunk
        if b"101 " not in buf.split(b"\r\n", 1)[0]:
            raise ConnectionError(f"CDP WebSocket handshake failed: {buf[:160]!r}")
        self._buf = buf.split(b"\r\n\r\n", 1)[1]
        self._mid = 0
        self.events: list[dict[str, Any]] = []

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("CDP socket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        hdr = bytearray([0x80 | opcode])
        ln = len(payload)
        if ln < 126:
            hdr.append(0x80 | ln)
        elif ln < 65536:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack("!H", ln))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", ln))
        hdr.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(bytes(hdr) + masked)

    def _recv_msg(self, timeout: float | None = None) -> dict[str, Any] | None:
        prev_to = self.sock.gettimeout()
        if timeout is not None:
            self.sock.settimeout(timeout)
        try:
            chunks: list[bytes] = []
            msg_op = None
            while True:
                b1, b2 = self._recv_exact(2)
                fin = bool(b1 & 0x80)
                op = b1 & 0x0F
                masked = bool(b2 & 0x80)
                ln = b2 & 0x7F
                if ln == 126:
                    ln = struct.unpack("!H", self._recv_exact(2))[0]
                elif ln == 127:
                    ln = struct.unpack("!Q", self._recv_exact(8))[0]
                mask = self._recv_exact(4) if masked else b""
                data = self._recv_exact(ln)
                if masked:
                    data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
                if op == 8:
                    raise EOFError("CDP WebSocket closed by browser")
                if op == 9:  # ping -> pong
                    self._send_frame(10, data)
                    continue
                if op == 10:  # pong
                    continue
                if op in (1, 2):
                    msg_op = op
                chunks.append(data)
                if fin:
                    if msg_op == 1:
                        return json.loads(b"".join(chunks).decode("utf-8", errors="replace"))
                    chunks.clear()
                    msg_op = None
        except socket.timeout:
            return None
        finally:
            self.sock.settimeout(prev_to)

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 20.0) -> dict[str, Any]:
        self._mid += 1
        req_id = self._mid
        self._send_frame(1, json.dumps({"id": req_id, "method": method, "params": params or {}}).encode("utf-8"))
        deadline = time.monotonic() + timeout
        while True:
            rem = max(0.1, deadline - time.monotonic())
            msg = self._recv_msg(timeout=rem)
            if msg is None:
                raise TimeoutError(f"CDP call timed out: {method}")
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP error in {method}: {msg['error']}")
                return msg.get("result") or {}
            if "method" in msg:
                self.events.append(msg)

    def drain_events(self, duration_s: float, stop_on_method: str | None = None) -> bool:
        deadline = time.monotonic() + max(0.05, duration_s)
        while time.monotonic() < deadline:
            rem = min(0.15, max(0.02, deadline - time.monotonic()))
            msg = self._recv_msg(timeout=rem)
            if msg is None:
                continue
            if "method" in msg:
                self.events.append(msg)
                if stop_on_method and msg["method"] == stop_on_method:
                    return True
        return False


def _format_cdp_diagnostics(events: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    notes: list[str] = []
    for ev in events:
        m = ev.get("method")
        p = ev.get("params") or {}
        if m == "Runtime.exceptionThrown":
            det = p.get("exceptionDetails") or {}
            exc = det.get("exception") or {}
            desc = exc.get("description") or det.get("text") or "Uncaught JS exception"
            ln = det.get("lineNumber")
            loc = f" (line {ln + 1})" if isinstance(ln, int) else ""
            errors.append(f"JS Exception{loc}: {str(desc).splitlines()[0][:240]}")
        elif m == "Runtime.consoleAPICalled":
            ctype = str(p.get("type") or "")
            vals = []
            for a in (p.get("args") or [])[:6]:
                if "value" in a:
                    vals.append(str(a["value"]))
                elif a.get("description"):
                    vals.append(str(a["description"]))
            txt = " ".join(vals).strip()[:240]
            if not txt:
                continue
            if ctype in ("error", "assert"):
                errors.append(f"console.{ctype}: {txt}")
            elif ctype == "warning" and "GPU stall" not in txt and "ReadPixels" not in txt:
                notes.append(f"console.warn: {txt}")
        elif m == "Log.entryAdded":
            ent = p.get("entry") or {}
            lvl = str(ent.get("level") or "")
            txt = str(ent.get("text") or "").strip()
            url = str(ent.get("url") or "")
            if "favicon.ico" in url or "GPU stall due to ReadPixels" in txt:
                continue
            if lvl == "error":
                errors.append(f"browser.error: {txt[:200]}" + (f" [{url[:100]}]" if url else ""))
            elif lvl == "warning" and "SwiftShader" not in txt:
                notes.append(f"browser.warn: {txt[:200]}")
    # Deduplicate preserving order
    errors = list(dict.fromkeys(errors))[:15]
    notes = list(dict.fromkeys(notes))[:8]
    return errors, notes


def _encode_image_for_vision(raw_png: bytes, max_dim: int = 1024) -> tuple[bytes, str, tuple[int, int] | None]:
    if not HAS_PIL:
        return raw_png, "image/png", None
    im = Image.open(io.BytesIO(raw_png)).convert("RGB")
    if max(im.size) > max_dim:
        im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=88)
    return buf.getvalue(), "image/jpeg", im.size


def tool_preview_html(args: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    raw_target = str(args.get("target") or "").strip()
    if not raw_target:
        raise ValueError("target (local .html file path or http://127.0.0.1:... URL) is required")

    width = max(320, min(int(args.get("width") or 1024), 1280))
    height = max(240, min(int(args.get("height") or 768), 1024))
    wait_ms = max(200, min(int(args.get("wait_ms") or 1800), 10000))
    full_page = bool(args.get("full_page", False))
    js_action = str(args.get("js_action") or "").strip()
    base_dir, extra_roots = _ctx_base_and_roots(args)
    save_path_raw = str(args.get("save_path") or "").strip()
    save_path: Path | None = None
    if save_path_raw:
        save_path = _resolve_path(save_path_raw, base_dir=base_dir)
        _check_allowed_cwd(save_path.parent, extra_roots=extra_roots, policy_approved=bool(args.get("_policy_approved")))

    httpd: http.server.ThreadingHTTPServer | None = None
    url = raw_target
    if re.match(r"^https?://", raw_target, re.I):
        parsed = urllib.parse.urlparse(raw_target)
        if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise PermissionError("preview_html only allows local .html files or localhost/127.0.0.1 URLs (use web_fetch for remote sites).")
    else:
        fpath = _resolve_path(raw_target, base_dir=base_dir)
        if not fpath.is_file():
            raise FileNotFoundError(f"HTML file not found: {fpath}")
        serve_dir = str(fpath.parent)

        class _LocalHandler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a: Any, **kw: Any) -> None:
                super().__init__(*a, directory=serve_dir, **kw)

            def do_GET(self) -> None:
                if self.path.split("?", 1)[0] == "/favicon.ico":
                    self.send_response(204)
                    self.end_headers()
                    return
                super().do_GET()

            def log_message(self, *a: Any) -> None:
                pass

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LocalHandler)
        hport = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{hport}/{urllib.parse.quote(fpath.name)}"

    chrome_exe = _find_chromium_exe()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dport = s.getsockname()[1]

    with tempfile.TemporaryDirectory(prefix="qwen4_preview_", ignore_cleanup_errors=True) as td:
        prof_dir = Path(td) / "prof"
        proc = subprocess.Popen(
            [
                chrome_exe,
                "--headless=new",
                f"--remote-debugging-port={dport}",
                f"--user-data-dir={prof_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--disable-background-networking",
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
                f"--window-size={width},{height}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
        client: _CDPClient | None = None
        try:
            ws_url = None
            for _ in range(60):
                if proc.poll() is not None:
                    raise RuntimeError(f"Headless browser exited prematurely (code {proc.returncode}).")
                try:
                    tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{dport}/json/list", timeout=1.0).read())
                    for tab in tabs:
                        if tab.get("type") == "page" and tab.get("webSocketDebuggerUrl"):
                            ws_url = tab["webSocketDebuggerUrl"]
                            break
                    if ws_url:
                        break
                except Exception:
                    time.sleep(0.1)
            if not ws_url:
                raise TimeoutError("Timed out waiting for headless browser DevTools endpoint.")

            client = _CDPClient(ws_url, timeout=20.0)
            client.call("Page.enable")
            client.call("Runtime.enable")
            client.call("Log.enable")
            client.call(
                "Emulation.setDeviceMetricsOverride",
                {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
            )
            client.call("Page.navigate", {"url": url})
            loaded = client.drain_events(12.0, stop_on_method="Page.loadEventFired")
            client.drain_events(wait_ms / 1000.0)

            action_res = None
            if js_action:
                ev = client.call(
                    "Runtime.evaluate",
                    {"expression": js_action, "awaitPromise": True, "returnByValue": True},
                    timeout=10.0,
                )
                if ev.get("exceptionDetails"):
                    client.events.append({"method": "Runtime.exceptionThrown", "params": ev})
                else:
                    action_res = (ev.get("result") or {}).get("value")
                client.drain_events(0.45)

            shot_params: dict[str, Any] = {"format": "png"}
            if full_page:
                shot_params["captureBeyondViewport"] = True
            shot = client.call("Page.captureScreenshot", shot_params, timeout=15.0)
            raw_png = base64.b64decode(shot["data"])
            errors, notes = _format_cdp_diagnostics(client.events)
        finally:
            if client is not None:
                client.close()
            _kill_process_tree(proc.pid)
            if httpd is not None:
                try:
                    httpd.shutdown()
                    httpd.server_close()
                except Exception:
                    pass

    img_bytes, mime, dims = _encode_image_for_vision(raw_png, max_dim=1024)
    saved_note = ""
    if save_path is not None:
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_bytes(raw_png if save_path.suffix.lower() == ".png" else img_bytes)
        saved_note = f"\nSaved screenshot: {save_path}"

    dim_str = f"{dims[0]}x{dims[1]}" if dims else f"{width}x{height}"
    lines = [
        f"Preview rendered: {raw_target} ({dim_str}, SwiftShader WebGL2, loadEvent={'ok' if loaded else 'timeout'}, wait={wait_ms}ms){saved_note}"
    ]
    if js_action:
        lines.append(f"js_action result: {json.dumps(action_res, ensure_ascii=False)[:240]}")
    if errors:
        lines.append(f"JS/Browser ERRORS ({len(errors)}):\n- " + "\n- ".join(errors))
    else:
        lines.append("JS/Browser ERRORS: 0 (clean)")
    if notes:
        lines.append("Warnings:\n- " + "\n- ".join(notes))

    b64 = base64.b64encode(img_bytes).decode("ascii")
    return [
        {"type": "text", "text": "\n".join(lines)},
        {"type": "image", "data": b64, "mimeType": mime},
    ], False


def tool_compare_images(args: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    if not HAS_PIL:
        raise RuntimeError("Pillow is not available in this Python environment.")
    base_dir, extra_roots = _ctx_base_and_roots(args)
    lp = _resolve_path(args.get("left_path", ""), base_dir=base_dir)
    rp = _resolve_path(args.get("right_path", ""), base_dir=base_dir)
    if not lp.is_file():
        raise FileNotFoundError(f"Left image not found: {lp}")
    if not rp.is_file():
        raise FileNotFoundError(f"Right image not found: {rp}")

    left_lbl = str(args.get("left_label") or "REFERENCE")[:32]
    right_lbl = str(args.get("right_label") or "RENDER")[:32]

    def _load_rgb(path: Path) -> "Image.Image":
        with Image.open(path) as im:
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                bg = Image.new("RGB", im.size, (32, 34, 38))
                rgba = im.convert("RGBA")
                bg.paste(rgba, mask=rgba.split()[-1])
                return bg
            return im.convert("RGB")

    im_l = _load_rgb(lp)
    im_r = _load_rgb(rp)
    target_h = min(512, max(im_l.height, im_r.height))
    lw = max(1, round(im_l.width * (target_h / max(1, im_l.height))))
    rw = max(1, round(im_r.width * (target_h / max(1, im_r.height))))
    im_l = im_l.resize((lw, target_h), Image.Resampling.LANCZOS)
    im_r = im_r.resize((rw, target_h), Image.Resampling.LANCZOS)

    header_h = 26
    gap = 6
    canvas = Image.new("RGB", (lw + gap + rw, header_h + target_h), (24, 24, 28))
    canvas.paste(im_l, (0, header_h))
    canvas.paste(im_r, (lw + gap, header_h))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([lw, 0, lw + gap - 1, header_h + target_h], fill=(95, 130, 170))
    draw.text((8, 6), f"LEFT: {left_lbl}", fill=(235, 235, 240))
    draw.text((lw + gap + 8, 6), f"RIGHT: {right_lbl}", fill=(160, 220, 255))

    if max(canvas.size) > 1024:
        canvas.thumbnail((1024, 1024), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=88)
    raw = buf.getvalue()

    save_path_raw = str(args.get("save_path") or "").strip()
    saved_note = ""
    if save_path_raw:
        sp = _resolve_path(save_path_raw, base_dir=base_dir)
        _check_allowed_cwd(sp.parent, extra_roots=extra_roots, policy_approved=bool(args.get("_policy_approved")))
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_bytes(raw)
        saved_note = f" (saved to {sp})"

    b64 = base64.b64encode(raw).decode("ascii")
    return [
        {"type": "text", "text": f"Side-by-side comparison ({canvas.width}x{canvas.height}): LEFT={lp.name} [{left_lbl}] | RIGHT={rp.name} [{right_lbl}]{saved_note}"},
        {"type": "image", "data": b64, "mimeType": "image/jpeg"},
    ], False


# ===== Tool 5: capture_screen (Windows desktop / window screenshot directly to Vision, 0 MB VRAM) =====
_DPI_AWARE_SET = False


def _ensure_dpi_aware() -> None:
    global _DPI_AWARE_SET
    if _DPI_AWARE_SET or sys.platform != "win32":
        return
    _DPI_AWARE_SET = True
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _enum_visible_windows() -> list[tuple[int, str, tuple[int, int, int, int]]]:
    if sys.platform != "win32":
        return []
    _ensure_dpi_aware()
    user32 = ctypes.windll.user32
    dwmapi = getattr(ctypes.windll, "dwmapi", None)
    results: list[tuple[int, str, tuple[int, int, int, int]]] = []

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        rect = wintypes.RECT()
        got = False
        if dwmapi is not None:
            try:
                # DWMWA_EXTENDED_FRAME_BOUNDS = 9 (excludes invisible Win11 drop shadows)
                if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) == 0:
                    got = True
            except Exception:
                pass
        if not got:
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w >= 60 and h >= 40:
            results.append((hwnd, title, (rect.left, rect.top, rect.right, rect.bottom)))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return results


def _capture_hwnd_printwindow(hwnd: int, bbox: tuple[int, int, int, int]) -> "Image.Image | None":
    if sys.platform != "win32" or not HAS_PIL:
        return None
    left, top, right, bottom = bbox
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0:
        return None

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hwnd_dc = user32.GetWindowDC(hwnd)
    if not hwnd_dc:
        return None
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old_obj = gdi32.SelectObject(mem_dc, bmp)
    try:
        # PW_RENDERFULLCONTENT = 2 (captures modern DWM/DirectComposition apps too)
        ok = user32.PrintWindow(hwnd, mem_dc, 2)
        if not ok:
            ok = user32.PrintWindow(hwnd, mem_dc, 0)
        if not ok:
            return None

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        raw_buf = ctypes.create_string_buffer(w * h * 4)
        lines = gdi32.GetDIBits(mem_dc, bmp, 0, h, raw_buf, ctypes.byref(bmi), 0)
        if lines == 0:
            return None
        im = Image.frombuffer("RGB", (w, h), raw_buf, "raw", "BGRX", 0, 1).copy()
        # If PrintWindow returned an all-black frame (e.g. certain OpenGL/DX windows), fall back to screen bbox
        stat = ImageStat.Stat(im)
        if max(stat.mean) < 1.5 and max(stat.stddev) < 1.0:
            return None
        return im
    except Exception:
        return None
    finally:
        gdi32.SelectObject(mem_dc, old_obj)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def tool_capture_screen(args: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    if not HAS_PIL:
        raise RuntimeError("Pillow is required for capture_screen.")
    _ensure_dpi_aware()

    if bool(args.get("list_windows", False)):
        wins = _enum_visible_windows()
        if not wins:
            return [{"type": "text", "text": "No visible top-level windows found."}], False
        lines = [f"Visible windows ({len(wins)}):"]
        for _hwnd, title, (l, t, r, b) in wins[:50]:
            lines.append(f"  - {title}  ({r - l}x{b - t} at {l},{t})")
        return [{"type": "text", "text": "\n".join(lines)}], False

    win_query = str(args.get("window_title") or "").strip()
    all_screens = bool(args.get("all_screens", False))
    save_path_raw = str(args.get("save_path") or "").strip()

    matched_label = "Full desktop (all screens)" if all_screens else "Primary monitor"
    im = None

    if win_query:
        wins = _enum_visible_windows()
        q = win_query.lower()
        match = next((w for w in wins if q in w[1].lower()), None)
        if not match:
            avail = ", ".join(w[1] for w in wins[:12])
            raise ValueError(f"No visible window matching {win_query!r}. Visible windows: {avail}")
        hwnd, title, bbox = match
        matched_label = f"Window '{title}' ({bbox[2] - bbox[0]}x{bbox[3] - bbox[1]})"
        im = _capture_hwnd_printwindow(hwnd, bbox)
        if im is None:
            im = ImageGrab.grab(bbox=bbox, all_screens=True)
    else:
        im = ImageGrab.grab(all_screens=all_screens)

    im = im.convert("RGB")
    orig_w, orig_h = im.size
    if max(orig_w, orig_h) > 1024:
        im.thumbnail((1024, 1024), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=88)
    raw = buf.getvalue()

    base_dir, extra_roots = _ctx_base_and_roots(args)
    saved_note = ""
    if save_path_raw:
        sp = _resolve_path(save_path_raw, base_dir=base_dir)
        _check_allowed_cwd(sp.parent, extra_roots=extra_roots, policy_approved=bool(args.get("_policy_approved")))
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_bytes(raw)
        saved_note = f" (saved to {sp})"

    b64 = base64.b64encode(raw).decode("ascii")
    return [
        {"type": "text", "text": f"Screen captured: {matched_label} -> {im.width}x{im.height} (orig {orig_w}x{orig_h}, {len(raw) // 1024} KB){saved_note}"},
        {"type": "image", "data": b64, "mimeType": "image/jpeg"},
    ], False


TOOL_DEFS = [
    {
        "name": "run_command",
        "description": (
            "Run a Windows PowerShell 5.1 (default; use ';' instead of '&&'/'||', write PowerShell directly "
            "without nesting 'powershell -Command \"...\"') or cmd command "
            "(pass shell='cmd' for cmd.exe syntax instead of nesting 'cmd /c' inside PowerShell) "
            "inside an allowed workspace directory. Never pipe to interactive pagers like 'more'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Exact command string to execute."},
                "summary": {
                    "type": "string",
                    "description": "Brief 2-5 word English task title (e.g. 'Run unit tests', 'Git status check').",
                },
                "cwd": {"type": "string", "description": "Working directory inside workspace roots (defaults to active project/chat)."},
                "timeout_sec": {"type": "number", "description": "Timeout in seconds (default 30, max 85)."},
                "shell": {"type": "string", "enum": ["powershell", "cmd"], "description": "Shell to use (default 'powershell')."},
            },
            "required": ["command", "summary"],
        },
    },
    {
        "name": "verify_code",
        "description": (
            "Fast zero-side-effect syntax check for .py, .json, .js/.mjs/.cjs, .html/.htm (importmap + inline scripts), "
            "and .c/.cpp (if compiler is on PATH)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to file to verify."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "preview_html",
        "description": (
            "Render a local .html file (HTML/CSS/JS/Three.js/WebGL2) or localhost URL in headless Chrome/Edge "
            "(CPU SwiftShader, 0 MB VRAM), capture JS/console errors, and return the screenshot to Vision."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Local .html file path or http://127.0.0.1:... URL."},
                "width": {"type": "integer", "description": "Viewport width (320-1280, default 1024)."},
                "height": {"type": "integer", "description": "Viewport height (240-1024, default 768)."},
                "wait_ms": {"type": "integer", "description": "Wait after load in ms (200-10000, default 1800)."},
                "js_action": {"type": "string", "description": "Optional JS snippet to run before capturing."},
                "full_page": {"type": "boolean", "description": "Capture full scrollable page (default false)."},
                "save_path": {"type": "string", "description": "Optional workspace path to save the screenshot."},
            },
            "required": ["target"],
        },
    },
    {
        "name": "compare_images",
        "description": "Stitch two local images side-by-side (LEFT | RIGHT with labels) and return to Vision.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "left_path": {"type": "string", "description": "Path to left image (e.g. reference)."},
                "right_path": {"type": "string", "description": "Path to right image (e.g. render/preview)."},
                "left_label": {"type": "string", "description": "Label above left image (default 'REFERENCE')."},
                "right_label": {"type": "string", "description": "Label above right image (default 'RENDER')."},
                "save_path": {"type": "string", "description": "Optional workspace path to save the composite."},
            },
            "required": ["left_path", "right_path"],
        },
    },
    {
        "name": "capture_screen",
        "description": "Capture the Windows desktop or a specific window (0 MB VRAM) directly to Vision. Set list_windows=true to list visible titles.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_title": {"type": "string", "description": "Optional case-insensitive window title substring."},
                "list_windows": {"type": "boolean", "description": "List visible top-level windows instead of capturing."},
                "all_screens": {"type": "boolean", "description": "Capture all monitors if window_title omitted (default false)."},
                "save_path": {"type": "string", "description": "Optional workspace path to save the screenshot."},
            },
        },
    },
]

HANDLERS = {
    "run_command": tool_run_command,
    "verify_code": tool_verify_code,
    "preview_html": tool_preview_html,
    "compare_images": tool_compare_images,
    "capture_screen": tool_capture_screen,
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
            targs = params.get("arguments") or {}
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
