#!/usr/bin/env python3
"""
PolyStudio — Unified 2-Axis Tool Access Control & Policy Engine (Scope × Mode).

Axis 1 — Access Scope (working perimeter):
  - chat    : Strictly inside the current chat folder (scratch/, uploads/, plans/, rules/, skills/).
  - project : Active project folder + current chat folder (falls back to `chat` if no project attached).
  - desktop : Entire PC (still guarded by unbypassable SYSTEM_SUICIDE_DENY).

Axis 2 — Action Mode (behavior inside the selected scope):
  - read-only-deny : Pure zero-prompt read-only inspection inside scope. Mutations and any
                     out-of-scope access are immediately Denied (zero prompts).
  - read-only-ask  : Read-only inside scope; edits Denied; grey-zone commands & out-of-scope reads Ask.
  - ask            : Reads inside scope Allowed; edits, mutating commands, downloads, POST, external MCP,
                     and out-of-scope reads Ask.
  - turbo          : Full autonomy INSIDE selected scope (`desktop`+`turbo` = full PC autopilot;
                     `chat`/`project`+`turbo` = autonomous inside scope, Ask for outside scope,
                     protected dirs, dangerous/Win32 commands, or external MCP).

Default for new chats: scope="desktop", mode="ask".
Legacy compatibility: mode="project-turbo" automatically maps to (scope="project", mode="turbo").
"""
from __future__ import annotations

import collections
import ctypes
import json
import os
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

VALID_SCOPES: tuple[str, ...] = (
    "chat",
    "project",
    "desktop",
)
DEFAULT_ACCESS_SCOPE = "desktop"

VALID_MODES: tuple[str, ...] = (
    "read-only-deny",
    "read-only-ask",
    "ask",
    "turbo",
)
DEFAULT_ACCESS_MODE = "ask"

_SCOPE_RANK: dict[str, int] = {
    "chat": 0,
    "project": 1,
    "desktop": 2,
}

_MODE_RANK: dict[str, int] = {
    "read-only-deny": 0,
    "read-only-ask": 1,
    "ask": 2,
    "turbo": 3,
}

# Dynamic installation root (works identically on any Windows path)
POLY_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DOWNLOAD_DIR = (Path.home() / "Downloads" / "PolyStudio").resolve()
_TRUSTED_READ_DIRS: tuple[Path, ...] = (
    (POLY_ROOT / "chats" / "rules").resolve(),
    (POLY_ROOT / "chats" / "skills").resolve(),
    (POLY_ROOT / "chat_ui" / "prompts").resolve(),
)

_APP_INSTALL_DIRS: tuple[Path, ...] = tuple(dict.fromkeys(
    Path(p).resolve()
    for p in (
        os.environ.get("ProgramFiles") or r"C:\Program Files",
        os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)",
        os.path.join(os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local"), "Programs"),
        os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData", "chocolatey", "bin"),
    )
    if p
))

_APP_PROBE_CMDS = frozenset({
    "test-path", "get-command", "gcm", "where", "where.exe", "which",
    "get-item", "gi", "get-childitem", "gci", "dir", "ls", "stat",
})


def normalize_access_scope(raw: Any, default: str = DEFAULT_ACCESS_SCOPE) -> str:
    s = str(raw or "").strip().lower().replace("_", "-")
    aliases = {
        "session": "chat",
        "sandbox": "chat",
        "workspace": "project",
        "proj": "project",
        "pc": "desktop",
        "system": "desktop",
        "full": "desktop",
        "all": "desktop",
    }
    s = aliases.get(s, s)
    if s in VALID_SCOPES:
        return s
    return default if default in VALID_SCOPES else DEFAULT_ACCESS_SCOPE


def is_valid_access_scope(raw: Any) -> bool:
    s = str(raw or "").strip().lower().replace("_", "-")
    return s in VALID_SCOPES


def normalize_access_mode(raw: Any, default: str = DEFAULT_ACCESS_MODE) -> str:
    s = str(raw or "").strip().lower().replace("_", "-")
    aliases = {
        "ro-deny": "read-only-deny",
        "ro": "read-only-deny",
        "read-only": "read-only-deny",
        "readonly": "read-only-deny",
        "plan": "read-only-ask",
        "ro-ask": "read-only-ask",
        "default": "ask",
        "request-review": "ask",
        "project-turbo": "turbo",
        "project": "turbo",
        "pt": "turbo",
        "workspace": "turbo",
        "yolo": "turbo",
    }
    s = aliases.get(s, s)
    if s in VALID_MODES:
        return s
    return default if default in VALID_MODES else DEFAULT_ACCESS_MODE


def is_valid_access_mode(raw: Any) -> bool:
    s = str(raw or "").strip().lower().replace("_", "-")
    return s in VALID_MODES or s == "project-turbo"


def normalize_access_pair(
    raw_mode: Any,
    raw_scope: Any = None,
    *,
    has_project: bool = True,
    default_mode: str = DEFAULT_ACCESS_MODE,
    default_scope: str = DEFAULT_ACCESS_SCOPE,
) -> tuple[str, str]:
    """Normalize (mode, scope) with seamless migration from legacy 5-mode strings."""
    ms = str(raw_mode or "").strip().lower().replace("_", "-")
    ss = str(raw_scope or "").strip().lower().replace("_", "-")
    if ms == "project-turbo":
        mode = "turbo"
        scope = normalize_access_scope(ss, default=("project" if has_project else "chat")) if ss else ("project" if has_project else "chat")
    elif ms == "turbo" and not ss:
        mode = "turbo"
        scope = normalize_access_scope(default_scope, default="desktop")
    else:
        mode = normalize_access_mode(ms, default=default_mode)
        scope = normalize_access_scope(ss, default=default_scope) if ss else normalize_access_scope(default_scope)
    if scope == "project" and not has_project:
        scope = "chat"
    return mode, scope


def mode_prompt_hint(mode: str, scope: str | None = None) -> str:
    """Short (~22 tok) tail hint for Scope × Mode; leaves system prefix & tools untouched for KV cache."""
    m, sc = normalize_access_pair(mode, scope)
    scope_note = {
        "chat": "scope=chat (stay inside this chat folder; avoid going outside unless needed or requested — outside actions ask user)",
        "project": "scope=project (stay inside active project & chat folder; avoid going outside unless needed or requested — outside actions ask user)",
        "desktop": "scope=desktop (PC-wide access)",
    }[sc]
    if m == "read-only-deny":
        out_note = "outside-scope access, edits, downloads, and mutating commands are denied" if sc != "desktop" else "edits, downloads, and mutating commands are denied"
        return f"[Access: {scope_note}, mode=read-only-deny — strictly read-only; {out_note}.]"
    if m == "read-only-ask":
        return f"[Access: {scope_note}, mode=read-only-ask — reads & screenshots inside scope allowed; file edits are denied; uncertain commands or out-of-scope reads ask user.]"
    if m == "ask":
        return f"[Access: {scope_note}, mode=ask — reads & screenshots inside scope allowed; edits, mutating commands, downloads, POST, external MCP, and out-of-scope access ask user.]"
    if m == "turbo":
        if sc == "desktop":
            return "[Access: scope=desktop, mode=turbo — full autonomy across the PC (only catastrophic OS/disk destruction is blocked).]"
        return f"[Access: {scope_note}, mode=turbo — autonomous edits & normal commands inside this scope; asks user for external paths, protected configs, dangerous/Win32 commands, or external MCP.]"
    return ""


@dataclass
class PolicyDecision:
    action: str               # "allow" | "ask" | "deny"
    reason: str = ""
    category: str = "ok"
    approval_scope_key: str = ""
    approval_scope_label: str = ""
    risk_level: str = "low"   # "low" | "medium" | "high"


# ---------------------------------------------------------------------------
# Live mode, session approvals, and interactive Ask broker (thread-safe)
# ---------------------------------------------------------------------------
_MODE_LOCK = threading.Lock()
_LIVE_MODES: dict[str, str] = {}
_LIVE_SCOPES: dict[str, str] = {}

_SESSION_LOCK = threading.Lock()
# chat_id -> set of (min_mode_rank, min_scope_rank, scope_key)
_SESSION_GRANTS: collections.OrderedDict[str, set[tuple[int, int, str]]] = collections.OrderedDict()
_MAX_SESSION_CHATS = 64

_APPROVAL_LOCK = threading.Lock()
_PENDING_APPROVALS: dict[str, dict[str, Any]] = {}

_QUESTION_LOCK = threading.Lock()
_PENDING_QUESTIONS: dict[str, dict[str, Any]] = {}

VALID_COMMAND_SCOPES: frozenset[str] = frozenset({
    "plan",
    "grill-me",
    "makeglobalrule",
    "makeprojectrule",
    "makechatrule",
    "makeglobalskill",
    "makeprojectskill",
    "makechatskill",
})


def normalize_command_scopes(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple, set)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        s = str(item or "").strip().lower().lstrip("/")
        if s in VALID_COMMAND_SCOPES and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def scoped_make_dirs(command_scopes: list[str] | tuple[str, ...], proj_root: Path | None, chat_dir: Path | None) -> list[Path]:
    """Return exact target rules/skills directories authorized by active `/make*` command scopes."""
    dirs: list[Path] = []
    for sc in command_scopes:
        if sc == "makeglobalrule":
            dirs.append((POLY_ROOT / "chats" / "rules").resolve())
        elif sc == "makeglobalskill":
            dirs.append((POLY_ROOT / "chats" / "skills").resolve())
        elif sc == "makechatrule" and chat_dir is not None:
            dirs.append((chat_dir / "rules").resolve())
        elif sc == "makechatskill" and chat_dir is not None:
            dirs.append((chat_dir / "skills").resolve())
        elif sc == "makeprojectrule" and proj_root is not None:
            dirs.append((proj_root / ".polystudio" / "rules").resolve())
            dirs.append((proj_root / ".polystrata" / "rules").resolve())
        elif sc == "makeprojectskill" and proj_root is not None:
            dirs.append((proj_root / ".polystudio" / "skills").resolve())
            dirs.append((proj_root / ".polystrata" / "skills").resolve())
    return dirs


def _is_inside_any(tp: Path | None, dirs: list[Path]) -> bool:
    if tp is None or not dirs:
        return False
    return _in_perimeter(tp, dirs)


def _is_single_scoped_make_seg(seg: str, cwd: Path, make_dirs: list[Path]) -> bool:
    """True when one segment is a safe Rename-Item/Move-Item/Remove-Item strictly inside `make_dirs`."""
    if not seg or not make_dirs:
        return False
    if any(ch in seg for ch in (";", "|", "&", "`", "$(", ">", "<", "\n", "\r")):
        return False
    m = re.match(
        r"^\s*(Rename-Item|Move-Item|Remove-Item|ren|rni|mv|mi|rm|del|ri)\b(.*)$",
        seg.strip(),
        re.IGNORECASE,
    )
    if not m:
        return False
    verb = (m.group(1) or "").lower()
    is_rename = verb in ("rename-item", "ren", "rni")
    rest = m.group(2) or ""
    toks = re.findall(r'"([^"]+)"|\'([^\']+)\'|(\S+)', rest)
    paths: list[str] = []
    expect_bare_name = False
    expect_ea_val = False
    for g1, g2, g3 in toks:
        tok = g1 or g2 or g3
        if not tok:
            continue
        low = tok.lower()
        if expect_ea_val:
            expect_ea_val = False
            continue
        if expect_bare_name:
            expect_bare_name = False
            if any(x in tok for x in ("/", "\\", "..", ":")):
                return False
            continue
        if tok.startswith("-"):
            if low.startswith("-newname:"):
                val = tok.split(":", 1)[1].strip('"\'')
                if not val or any(x in val for x in ("/", "\\", "..", ":")):
                    return False
                continue
            if low == "-newname":
                expect_bare_name = True
                continue
            if low in ("-erroraction", "-ea"):
                expect_ea_val = True
                continue
            continue
        if is_rename and len(paths) == 1:
            if any(x in tok for x in ("/", "\\", "..", ":")):
                return False
            continue
        paths.append(tok)
    if not paths:
        return False
    for raw_p in paths:
        tp = _resolve_target_path(raw_p, base_dir=cwd)
        if tp is None or not _is_inside_any(tp, make_dirs):
            return False
    return True


def _is_scoped_make_fs_cmd(cmd: str, cwd: Path, make_dirs: list[Path], *, perimeter: list[Path] | None = None, chat_dir: Path | None = None, chat_id: str = "") -> bool:
    """True when `cmd` consists solely of safe Rename/Move/Remove inside `make_dirs` (plus optional read-only verification segments)."""
    if not cmd or not make_dirs:
        return False
    if any(ch in cmd for ch in ("`", "$(", ">", "<")):
        return False
    segs = _split_shell_segments(cmd)
    if not segs:
        return False
    has_make_seg = False
    for seg in segs:
        if _is_single_scoped_make_seg(seg, cwd, make_dirs):
            has_make_seg = True
            continue
        # Allow pure read-only verification segments (e.g. `Get-ChildItem <rules_dir> | Select-Object Name`)
        kind, _reason, _sk = classify_shell_command(
            seg,
            cwd=cwd,
            perimeter=perimeter or make_dirs,
            active_chat_dir=chat_dir,
            chat_id=chat_id,
        )
        if kind != "readonly":
            return False
    return has_make_seg


def set_live_access(mode: str | None = None, scope: str | None = None, chat_id: str = "") -> tuple[str, str]:
    cid = str(chat_id or "").strip() or "*"
    with _MODE_LOCK:
        cur_m = _LIVE_MODES.get(cid, DEFAULT_ACCESS_MODE)
        cur_s = _LIVE_SCOPES.get(cid, DEFAULT_ACCESS_SCOPE)
        raw_m = str(mode or "").strip().lower().replace("_", "-")
        if raw_m == "project-turbo" and not scope:
            m = "turbo"
            sc = "project"
        else:
            m = normalize_access_mode(mode, default=cur_m) if mode is not None else cur_m
            sc = normalize_access_scope(scope, default=cur_s) if scope is not None else cur_s
        _LIVE_MODES[cid] = m
        _LIVE_SCOPES[cid] = sc
    return m, sc


def get_live_access(
    default_mode: str = DEFAULT_ACCESS_MODE,
    default_scope: str = DEFAULT_ACCESS_SCOPE,
    chat_id: str = "",
) -> tuple[str, str]:
    cid = str(chat_id or "").strip()
    dm, ds = normalize_access_pair(default_mode, default_scope)
    with _MODE_LOCK:
        m = _LIVE_MODES.get(cid) if (cid and cid in _LIVE_MODES) else _LIVE_MODES.get("*", dm)
        sc = _LIVE_SCOPES.get(cid) if (cid and cid in _LIVE_SCOPES) else _LIVE_SCOPES.get("*", ds)
    return normalize_access_mode(m, default=dm), normalize_access_scope(sc, default=ds)


def set_live_access_mode(mode: str, chat_id: str = "", scope: str | None = None) -> str:
    m, _ = set_live_access(mode=mode, scope=scope, chat_id=chat_id)
    return m


def get_live_access_mode(default_mode: str = DEFAULT_ACCESS_MODE, chat_id: str = "") -> str:
    m, _ = get_live_access(default_mode=default_mode, chat_id=chat_id)
    return m


def grant_chat_scope(chat_id: str, mode: str, scope_key: str, scope: str = DEFAULT_ACCESS_SCOPE) -> None:
    cid = str(chat_id or "_global").strip() or "_global"
    sk = str(scope_key or "").strip()
    if not sk:
        return
    m_norm, s_norm = normalize_access_pair(mode, scope)
    m_rank = _MODE_RANK.get(m_norm, 2)
    s_rank = _SCOPE_RANK.get(s_norm, 1)
    with _SESSION_LOCK:
        s = _SESSION_GRANTS.get(cid)
        if s is None:
            s = set()
            _SESSION_GRANTS[cid] = s
            while len(_SESSION_GRANTS) > _MAX_SESSION_CHATS:
                _SESSION_GRANTS.popitem(last=False)
        else:
            _SESSION_GRANTS.move_to_end(cid)
        s.add((m_rank, s_rank, sk))


def has_chat_scope(chat_id: str, mode: str, scope_key: str, scope: str = DEFAULT_ACCESS_SCOPE) -> bool:
    """One-way inheritance: a grant in a stricter (mode, scope) applies to looser pairs, never vice versa."""
    cid = str(chat_id or "_global").strip() or "_global"
    sk = str(scope_key or "").strip()
    if not sk:
        return False
    m_norm, s_norm = normalize_access_pair(mode, scope)
    cur_m = _MODE_RANK.get(m_norm, 2)
    cur_s = _SCOPE_RANK.get(s_norm, 1)
    with _SESSION_LOCK:
        grants = _SESSION_GRANTS.get(cid)
        if not grants:
            return False
        for g_m, g_s, g_key in grants:
            if g_key == sk and g_m <= cur_m and g_s <= cur_s:
                return True
    return False


def clear_chat_approvals(chat_id: str) -> None:
    cid = str(chat_id or "_global").strip() or "_global"
    with _SESSION_LOCK:
        _SESSION_GRANTS.pop(cid, None)


def create_pending_approval(payload: dict[str, Any]) -> dict[str, Any]:
    aid = f"apr_{uuid.uuid4().hex[:12]}"
    entry: dict[str, Any] = {
        "approval_id": aid,
        "event": threading.Event(),
        "decision": None,
        "note": "",
        "created_at": time.monotonic(),
        "payload": payload,
    }
    with _APPROVAL_LOCK:
        # Prune stale orphaned approvals older than 2 hours
        now = time.monotonic()
        stale = [k for k, v in _PENDING_APPROVALS.items() if now - float(v.get("created_at", now)) > 7200]
        for k in stale:
            _PENDING_APPROVALS.pop(k, None)
        _PENDING_APPROVALS[aid] = entry
    return entry


def resolve_pending_approval(approval_id: str, decision: str, note: str = "") -> bool:
    aid = str(approval_id or "").strip()
    dec = str(decision or "").strip().lower()
    if dec not in ("allow_once", "allow_chat", "deny"):
        return False
    with _APPROVAL_LOCK:
        entry = _PENDING_APPROVALS.get(aid)
        if entry is None:
            return False
        entry["decision"] = dec
        entry["note"] = str(note or "").strip()[:1000]
        entry["event"].set()
        return True


def pop_pending_approval(approval_id: str) -> None:
    with _APPROVAL_LOCK:
        _PENDING_APPROVALS.pop(str(approval_id or "").strip(), None)


def create_pending_question(payload: dict[str, Any]) -> dict[str, Any]:
    qid = f"qst_{uuid.uuid4().hex[:12]}"
    entry: dict[str, Any] = {
        "question_id": qid,
        "event": threading.Event(),
        "answers": None,
        "skipped": False,
        "created_at": time.monotonic(),
        "payload": payload,
    }
    with _QUESTION_LOCK:
        now = time.monotonic()
        stale = [k for k, v in _PENDING_QUESTIONS.items() if now - float(v.get("created_at", now)) > 7200]
        for k in stale:
            _PENDING_QUESTIONS.pop(k, None)
        _PENDING_QUESTIONS[qid] = entry
    return entry


def resolve_pending_question(question_id: str, answers: Any = None, skipped: bool = False) -> bool:
    qid = str(question_id or "").strip()
    with _QUESTION_LOCK:
        entry = _PENDING_QUESTIONS.get(qid)
        if entry is None:
            return False
        entry["answers"] = answers
        entry["skipped"] = bool(skipped)
        entry["event"].set()
        return True


def pop_pending_question(question_id: str) -> None:
    with _QUESTION_LOCK:
        _PENDING_QUESTIONS.pop(str(question_id or "").strip(), None)


# ---------------------------------------------------------------------------
# Owned Process Registry (lets agent kill its OWN hung/looped PIDs safely)
# ---------------------------------------------------------------------------
_PID_LOCK = threading.Lock()
_OWNED_PIDS: collections.OrderedDict[str, set[int]] = collections.OrderedDict()
_MAX_PID_CHATS = 64
_MAX_PIDS_PER_CHAT = 256


def _windows_process_parent_map() -> dict[int, int]:
    """Fast (~2 ms) snapshot of {pid: parent_pid} using Win32 CreateToolhelp32Snapshot."""
    if sys.platform != "win32":
        return {}
    try:
        from ctypes import wintypes as wt

        TH32CS_SNAPPROCESS = 0x00000002
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wt.DWORD),
                ("cntUsage", wt.DWORD),
                ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wt.DWORD),
                ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wt.DWORD),
                ("szExeFile", wt.WCHAR * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
        k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32FirstW.restype = wt.BOOL
        k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.restype = wt.BOOL
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL

        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            return {}
        out: dict[int, int] = {}
        try:
            pe = PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if k32.Process32FirstW(snap, ctypes.byref(pe)):
                while True:
                    out[int(pe.th32ProcessID)] = int(pe.th32ParentProcessID)
                    if not k32.Process32NextW(snap, ctypes.byref(pe)):
                        break
        finally:
            k32.CloseHandle(snap)
        return out
    except Exception:
        return {}


def register_owned_pid(chat_id: str, pid: int) -> None:
    if not isinstance(pid, int) or pid <= 4:
        return
    cid = str(chat_id or "_global").strip() or "_global"
    with _PID_LOCK:
        s = _OWNED_PIDS.get(cid)
        if s is None:
            s = set()
            _OWNED_PIDS[cid] = s
            while len(_OWNED_PIDS) > _MAX_PID_CHATS:
                _OWNED_PIDS.popitem(last=False)
        else:
            _OWNED_PIDS.move_to_end(cid)
        if len(s) >= _MAX_PIDS_PER_CHAT:
            # Drop arbitrary oldest half to keep bounded
            keep = list(s)[-_MAX_PIDS_PER_CHAT // 2:]
            s.clear()
            s.update(keep)
        s.add(pid)


def register_owned_tree(chat_id: str, root_pid: int) -> list[int]:
    """Register root_pid and all its currently live Windows descendant PIDs for chat_id."""
    if not isinstance(root_pid, int) or root_pid <= 4:
        return []
    register_owned_pid(chat_id, root_pid)
    pmap = _windows_process_parent_map()
    if not pmap:
        return [root_pid]
    children: dict[int, list[int]] = {}
    for p, pp in pmap.items():
        children.setdefault(pp, []).append(p)
    found: list[int] = [root_pid]
    queue = collections.deque([root_pid])
    seen = {root_pid}
    while queue:
        cur = queue.popleft()
        for ch in children.get(cur, ()):
            if ch not in seen and ch > 4:
                seen.add(ch)
                found.append(ch)
                register_owned_pid(chat_id, ch)
                queue.append(ch)
    return found


def list_owned_pids(chat_id: str, chat_dir: str = "") -> set[int]:
    cid = str(chat_id or "_global").strip() or "_global"
    with _PID_LOCK:
        pids = set(_OWNED_PIDS.get(cid, ()))
    if chat_dir:
        try:
            tf = Path(chat_dir) / "tasks.json"
            if tf.is_file():
                items = json.loads(tf.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(items, list):
                    for it in items:
                        if isinstance(it, dict) and isinstance(it.get("pid"), int) and it["pid"] > 4:
                            pids.add(int(it["pid"]))
        except Exception:
            pass
    return pids


def is_owned_pid(chat_id: str, pid: int, chat_dir: str = "") -> bool:
    if not isinstance(pid, int) or pid <= 4:
        return False
    owned = list_owned_pids(chat_id, chat_dir=chat_dir)
    if pid in owned:
        return True
    if not owned:
        return False
    pmap = _windows_process_parent_map()
    cur = pid
    visited: set[int] = set()
    for _ in range(16):
        pp = pmap.get(cur)
        if not pp or pp in visited or pp <= 4:
            break
        visited.add(pp)
        if pp in owned:
            register_owned_pid(chat_id, pid)
            return True
        cur = pp
    return False


# ---------------------------------------------------------------------------
# Path Classification (Windows-aware, symlink-safe, dynamic POLY_ROOT)
# ---------------------------------------------------------------------------
_SUICIDE_WRITE_DIRS: tuple[Path, ...] = tuple(
    Path(p).resolve()
    for p in (
        r"C:\Windows\System32",
        r"C:\Windows\SysWOW64",
        r"C:\Windows\Boot",
        r"C:\Windows\WinSxS",
        r"C:\Windows\servicing",
    )
)

_SENSITIVE_SYSTEM_DIRS: tuple[Path, ...] = tuple(
    Path(p).resolve()
    for p in (
        r"C:\Windows",
        r"C:\Program Files",
        r"C:\Program Files (x86)",
        r"C:\ProgramData",
    )
)

_SECRET_FILENAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\.env(?:\..+)?$", re.I),
    re.compile(r"^id_(?:rsa|dsa|ecdsa|ed25519)(?:\.pub)?$", re.I),
    re.compile(r"^\.(?:git-credentials|netrc|npmrc|pypirc)$", re.I),
    re.compile(r"\.(?:pem|key|pfx|p12|kdbx)$", re.I),
)
_SECRET_ALLOW_NAMES = frozenset({
    ".env.example",
    ".env.sample",
    ".env.template",
    ".env.dist",
    ".env.schema",
})

_PROTECTED_SUBDIR_NAMES = frozenset({
    ".git",
    ".vscode",
    ".cursor",
    ".polystudio",
    ".polystrata",
})
_PROTECTED_FILENAMES = frozenset({
    "hooks.json",
    "mcp_config.json",
    ".mcp.json",
})


def _norm_case(p: Path) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def _is_under(path: Path, root: Path) -> bool:
    try:
        p_s = _norm_case(path)
        r_s = _norm_case(root)
        if p_s == r_s:
            return True
        if not r_s.endswith(os.sep):
            r_s += os.sep
        return p_s.startswith(r_s)
    except Exception:
        return False


def _resolve_target_path(raw: str, base_dir: Path | None = None) -> Path | None:
    s = str(raw or "").strip().strip('"').strip("'")
    if not s:
        return None
    try:
        expanded = os.path.expandvars(os.path.expanduser(s))
        p = Path(expanded)
        if not p.is_absolute() and base_dir is not None:
            p = base_dir / p
        return p.resolve(strict=False)
    except Exception:
        return None


def _is_drive_root(p: Path) -> bool:
    try:
        return p.parent == p
    except Exception:
        return False


def _is_suicide_write_path(p: Path) -> bool:
    if _is_drive_root(p):
        return True
    for bad in _SUICIDE_WRITE_DIRS:
        if _is_under(p, bad):
            return True
    return False


def _is_secret_path(p: Path) -> bool:
    name_low = p.name.lower()
    if name_low in _SECRET_ALLOW_NAMES:
        return False
    for pat in _SECRET_FILENAME_PATTERNS:
        if pat.search(p.name):
            return True
    home = Path.home().resolve()
    for sub in (".ssh", ".gnupg", ".aws", ".kube"):
        if _is_under(p, home / sub):
            return True
    return False


def _is_protected_write_path(p: Path, active_chat_dir: Path | None = None) -> str | None:
    """Return human-readable protection reason if p is a protected config/system/VCS path, else None."""
    if _is_secret_path(p):
        return f"Защищённый файл секретов: {p.name}"
    if p.name.lower() in _PROTECTED_FILENAMES:
        return f"Защищённый конфиг: {p.name}"
    for part in p.parts:
        if part.lower() in _PROTECTED_SUBDIR_NAMES:
            return f"Защищённый каталог: {part}"
    # Dynamic self-protection of PolyStudio installation
    if active_chat_dir is not None and _is_under(p, active_chat_dir):
        return None  # Active chat's own scratch/uploads is always part of perimeter
    for sub in ("terminal", "chat_ui", "installer"):
        sub_dir = (POLY_ROOT / sub).resolve()
        if _is_under(p, sub_dir):
            return f"Защищённые файлы самой PolyStudio ({sub}/)"
    # Other chats' folders inside POLY_ROOT/chats
    chats_root = (POLY_ROOT / "chats").resolve()
    if _is_under(p, chats_root):
        return "Защищённый каталог истории чатов PolyStudio"
    # Sensitive OS / user roaming dirs
    home = Path.home().resolve()
    roaming = (home / "AppData" / "Roaming").resolve()
    if _is_under(p, roaming):
        return "Системный каталог AppData\\Roaming"
    for sys_dir in _SENSITIVE_SYSTEM_DIRS:
        if _is_under(p, sys_dir):
            return f"Системный каталог Windows ({sys_dir})"
    return None


def _is_trusted_read_path(p: Path | None) -> bool:
    """Global PolyStudio rules/skills/prompts are always safe to read so /skills work in Chat/Project scopes."""
    if p is None:
        return False
    return any(_is_under(p, td) for td in _TRUSTED_READ_DIRS)


def _is_app_probe_path(p: Path | None) -> bool:
    """Standard installed-app directories safe for existence/listing probes (Test-Path, Get-Command, dir)."""
    if p is None or _is_secret_path(p):
        return False
    return any(_is_under(p, d) for d in _APP_INSTALL_DIRS)


def _clean_path_str(raw: Any) -> str:
    return str(raw or "").strip().strip('"').strip("'").strip()


def _perimeter_roots(
    tool_ctx: dict[str, Any] | None,
    include_downloads: bool = False,
    scope: str = "project",
) -> tuple[list[Path], Path | None, Path | None]:
    """Return (allowed_perimeter_roots, project_root, chat_dir_root) for the chosen Access Scope.

    - scope='desktop': returns empty `roots` (unrestricted PC perimeter).
    - scope='chat'   : strictly `[chat_dir]`.
    - scope='project': `[proj_root, chat_dir]` (or `[chat_dir]` if no project attached).
    """
    ctx = tool_ctx if isinstance(tool_ctx, dict) else {}
    proj_raw = _clean_path_str(ctx.get("project_path"))
    chat_raw = _clean_path_str(ctx.get("chat_dir"))
    proj_p: Path | None = None
    chat_p: Path | None = None
    if proj_raw:
        try:
            cand = Path(proj_raw).resolve()
            if cand.exists() and cand.is_dir():
                proj_p = cand
        except Exception:
            pass
    if chat_raw:
        try:
            chat_p = Path(chat_raw).resolve()
        except Exception:
            pass

    sc = normalize_access_scope(scope)
    if sc == "desktop":
        return [], proj_p, chat_p

    roots: list[Path] = []
    if sc == "project" and proj_p is not None:
        roots.append(proj_p)
    if chat_p is not None:
        roots.append(chat_p)
    if include_downloads and sc == "project":
        roots.append(DEFAULT_DOWNLOAD_DIR)
    return roots, proj_p, chat_p


def _in_perimeter(p: Path, roots: list[Path]) -> bool:
    return any(_is_under(p, r) for r in roots)


# ---------------------------------------------------------------------------
# Shell Command Parser, Classifier & Static Win32 Script Scanner
# ---------------------------------------------------------------------------
_CRITICAL_OS_PROCS = frozenset({
    "csrss", "csrss.exe",
    "lsass", "lsass.exe",
    "wininit", "wininit.exe",
    "smss", "smss.exe",
    "winlogon", "winlogon.exe",
    "services", "services.exe",
    "system", "ntoskrnl", "ntoskrnl.exe",
})

_SUICIDE_CMD_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\b(format-volume|format\.com|diskpart|clear-disk|initialize-disk|remove-partition|cipher\s+/w)\b", re.I),
        "Уничтожение/форматирование диска или разделов",
    ),
    (
        re.compile(r"(?:^|[;&|(\n])\s*(?:cmd(?:\.exe)?\s+(?:/[a-z]\s+)*[\"']?\s*)?format(?:\.com|\.exe)?\s+(?:[^\n;&|]*\s)?[a-z]:(?:\s|$|[;&|\"'/])", re.I),
        "Форматирование диска",
    ),
    (
        re.compile(r"\bbcdedit\b[^\n;&|]*\b(/delete|/deletevalue|/set)\b", re.I),
        "Изменение загрузчика Windows (bcdedit)",
    ),
    (
        re.compile(r"\bvssadmin\b[^\n;&|]*\bdelete\s+shadows\b", re.I),
        "Удаление теневых копий Windows",
    ),
    (
        re.compile(r"\b(shutdown|restart-computer|stop-computer)\b", re.I),
        "Выключение/перезагрузка ПК",
    ),
    (
        re.compile(r"\b(?:rm|rd|rmdir|del|erase|remove-item|ri)\b[^\n;&|]*(?:['\"]?[a-z]:\\(?:windows(?:\\system32|\\syswow64)?|program files(?:\s*\(x86\))?)?['\"]?(?:\s|$|\\?\*))", re.I),
        "Удаление корня диска или системного каталога Windows",
    ),
    (
        re.compile(r"\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+/(\s|$|\*)", re.I),
        "Рекурсивное удаление корня файловой системы",
    ),
)

_DANGEROUS_CMD_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:^|[\s;|&(])(iex|invoke-expression)\b", re.I), "Динамическое исполнение кода (Invoke-Expression / iex)"),
    (re.compile(r"(?:^|\s)-(?:e|en|enc|enco|encod|encode|encoded|encodedcommand)\s+[A-Za-z0-9+/=]{12,}", re.I), "Обфусцированная команда PowerShell (-EncodedCommand)"),
    (re.compile(r"\bdownloadstring\s*\(", re.I), "Загрузка и исполнение удалённого скрипта (DownloadString)"),
    (re.compile(r"\breg(?:\.exe)?\s+(?:add|delete|import|restore|load)\b", re.I), "Изменение реестра Windows (reg)"),
    (re.compile(r"\b(?:set-itemproperty|new-itemproperty|remove-itemproperty|remove-item)\b[^\n;&|]*\b(?:hk[a-z]+:|registry::)", re.I), "Изменение реестра Windows"),
    (re.compile(r"\bsc(?:\.exe)?\s+(?:create|delete|stop|config|failure)\b", re.I), "Управление службами Windows (sc)"),
    (re.compile(r"\b(?:stop-service|set-service|remove-service|new-service)\b", re.I), "Изменение служб Windows"),
    (re.compile(r"\bnet(?:\.exe)?\s+(?:user|localgroup|accounts|stop|share)\b", re.I), "Администрирование учётных записей/сетей Windows (net)"),
    (re.compile(r"\bschtasks(?:\.exe)?\s+/(?:create|delete|change)\b", re.I), "Изменение планировщика задач Windows (schtasks)"),
    (re.compile(r"\b(?:icacls|takeown|cacls|set-acl)\b", re.I), "Изменение прав доступа NTFS (ACL)"),
    (re.compile(r"\bset-executionpolicy\b", re.I), "Изменение политики выполнения PowerShell"),
    (re.compile(r"\bgit\s+push\b[^\n;&|]*(?:--force\b|-f\b|--force-with-lease\b)", re.I), "Принудительная отправка в Git (git push --force)"),
    (re.compile(r"\bgit\s+reset\s+--hard\b", re.I), "Жёсткий сброс Git (git reset --hard)"),
    (re.compile(r"\bgit\s+clean\b[^\n;&|]*-[a-z]*f", re.I), "Удаление неотслеживаемых файлов (git clean -f)"),
    (re.compile(r"\bnetsh\b[^\n;&|]*(?:advfirewall|firewall|interface|wlan)\b[^\n;&|]*(?:set|add|delete)\b", re.I), "Изменение сетевых настроек / брандмауэра Windows"),
)

# Win32 / system input-hook / registry patterns scanned inside local scripts before execution
_SCRIPT_WIN32_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bBlockInput\b"), "BlockInput"),
    (re.compile(r"\bSetWindowsHookEx[AW]?\b"), "SetWindowsHookEx"),
    (re.compile(r"\bWH_(?:KEYBOARD|MOUSE)_LL\b"), "Low-level input hook"),
    (re.compile(r"\b(?:ctypes\.windll\.user32|windll\.user32|user32\.dll)\b", re.I), "Win32 user32.dll"),
    (re.compile(r"\b(?:SendInput|keybd_event|mouse_event|LockWorkStation|ExitWindowsEx|NtRaiseHardError)\b"), "Win32 input/session control"),
    (re.compile(r"\b(?:import\s+winreg|from\s+winreg|OpenSCManager|CreateService[AW]?)\b"), "Win32 registry/service API"),
    (re.compile(r"\bsuppress\s*=\s*True\b"), "input suppression (pynput)"),
)

_READONLY_CMDS = frozenset({
    "dir", "ls", "gci", "get-childitem",
    "cat", "type", "gc", "get-content", "head", "tail", "more",
    "sls", "select-string", "findstr", "rg", "grep", "find",
    "test-path", "get-item", "gi", "get-itemproperty", "gp", "stat",
    "get-process", "gps", "ps", "tasklist",
    "get-ciminstance", "get-wmiobject", "wmic",
    "get-disk", "get-physicaldisk", "get-partition", "get-volume", "get-psdrive", "get-date",
    "nvidia-smi", "systeminfo", "hostname", "whoami", "ver",
    "ipconfig", "netstat", "nslookup", "ping", "tracert",
    "where", "where.exe", "which", "get-command", "gcm",
    "pwd", "get-location", "gl", "cd", "set-location", "sl",
    "echo", "write-host", "write-output",
    "measure-object", "measure", "sort-object", "sort",
    "select-object", "select", "where-object", "format-table", "ft",
    "format-list", "fl", "out-string", "convertto-json", "convertfrom-json",
    "wc", "tree", "certutil", "get-filehash", "fc", "diff",
})

_READONLY_GIT_SUBS = frozenset({
    "status", "log", "diff", "show", "branch", "rev-parse", "ls-files",
    "tag", "describe", "shortlog", "blame", "grep", "remote", "config",
    "stash",  # handled specially below (only list/show)
})

_EXPLICIT_MUTATING_CMDS = frozenset({
    "rm", "del", "erase", "rd", "rmdir", "remove-item", "ri",
    "mv", "move", "move-item", "mi", "ren", "rename", "rename-item", "rni",
    "cp", "copy", "xcopy", "robocopy", "copy-item", "cpi",
    "mkdir", "md", "new-item", "ni", "touch",
    "set-content", "sc", "add-content", "ac", "out-file", "tee", "tee-object",
    "expand-archive", "compress-archive", "tar", "unzip", "7z",
    "winget", "choco", "scoop", "msiexec", "start-process", "saps",
})

_STANDARD_TOOLCHAIN_EXES = frozenset({
    "python", "python.exe", "python3", "python3.exe", "pythonw", "pythonw.exe",
    "py", "py.exe", "pip", "pip.exe", "uv", "uv.exe", "pytest", "pytest.exe",
    "node", "node.exe", "npm", "npm.cmd", "npx", "npx.cmd", "bun", "bun.exe",
    "git", "git.exe", "cmake", "cmake.exe", "ninja", "ninja.exe", "cl", "cl.exe",
    "gcc", "g++", "clang", "clang++", "cargo", "rustc", "go", "dotnet",
    "ffmpeg", "ffprobe", "iscc", "iscc.exe", "pwsh", "powershell", "powershell.exe",
    "cmd", "cmd.exe", "curl", "curl.exe", "aria2c", "aria2c.exe", "adb", "adb.exe",
    "blender", "blender.exe", "strata-poly.exe", "strata-vision.exe",
})

_SCRIPT_EXTS = frozenset({".py", ".pyw", ".ps1", ".bat", ".cmd", ".vbs"})


_SCRIPTBLOCK_MUTATE_RE = re.compile(
    r"(?:^|[\s;{(&|])("
    r"remove-item|rm|del|erase|rd|rmdir|ri|"
    r"set-content|add-content|out-file|clear-content|new-item|copy-item|move-item|rename-item|"
    r"start-process|saps|stop-process|spps|taskkill|kill|"
    r"invoke-webrequest|invoke-restmethod|iwr|irm|curl|wget|add-type|new-object"
    r")\b",
    re.I,
)


def _split_shell_segments(cmd: str) -> list[str]:
    """Split shell command on ;, &&, ||, |, newline while respecting quotes and {...} blocks."""
    segs: list[str] = []
    cur: list[str] = []
    in_sq = False
    in_dq = False
    brace_depth = 0
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if ch == "`" and not in_sq and i + 1 < n:
            cur.append(ch)
            cur.append(cmd[i + 1])
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            cur.append(ch)
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            cur.append(ch)
            i += 1
            continue
        if not in_sq and not in_dq:
            if ch == "{":
                brace_depth += 1
                cur.append(ch)
                i += 1
                continue
            if ch == "}" and brace_depth > 0:
                brace_depth -= 1
                cur.append(ch)
                i += 1
                continue
            if brace_depth == 0:
                if ch in (";", "\n"):
                    s = "".join(cur).strip()
                    if s:
                        segs.append(s)
                    cur = []
                    i += 1
                    continue
                if cmd[i:i + 2] in ("&&", "||"):
                    s = "".join(cur).strip()
                    if s:
                        segs.append(s)
                    cur = []
                    i += 2
                    continue
                if ch == "|":
                    s = "".join(cur).strip()
                    if s:
                        segs.append(s)
                    cur = []
                    i += 1
                    continue
        cur.append(ch)
        i += 1
    s = "".join(cur).strip()
    if s:
        segs.append(s)
    return segs


def _has_write_redirection(seg: str) -> bool:
    """Detect > / >> file redirection outside quotes (ignores 2>&1 and 2>$null / >$null)."""
    in_sq = False
    in_dq = False
    i = 0
    n = len(seg)
    while i < n:
        ch = seg[i]
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif not in_sq and not in_dq and ch == ">":
            rest = seg[i + 1:].lstrip()
            if rest.startswith(">"):
                rest = rest[1:].lstrip()
            # Ignore 2>&1 / >$null / >nul
            low_rest = rest.lower()
            if rest.startswith("&") or low_rest.startswith("$null") or low_rest.startswith("nul"):
                i += 1
                continue
            return True
        i += 1
    return False


def _tokenize_simple(seg: str) -> list[str]:
    """Lightweight quote-preserving tokenizer for Windows shell segments."""
    out: list[str] = []
    cur: list[str] = []
    q: str | None = None
    for ch in seg:
        if q:
            if ch == q:
                q = None
            else:
                cur.append(ch)
        elif ch in ('"', "'"):
            q = ch
        elif ch.isspace():
            if cur:
                out.append("".join(cur))
                cur = []
        else:
            cur.append(ch)
    if cur:
        out.append("".join(cur))
    return out


def _classify_kill_segment(
    tokens: list[str], chat_id: str, chat_dir: str
) -> tuple[str, str]:
    """Classify taskkill / Stop-Process / kill / tskill segment -> (kind, reason)."""
    head = tokens[0].lower().lstrip("&").strip()
    args = tokens[1:]
    pids: list[int] = []
    has_name_or_wildcard = False
    target_names: list[str] = []

    i = 0
    while i < len(args):
        tok = args[i]
        low = tok.lower()
        if low in ("/pid", "-id", "-pid") and i + 1 < len(args):
            raw_ids = args[i + 1].split(",")
            for rid in raw_ids:
                rid = rid.strip()
                if rid.isdigit():
                    pids.append(int(rid))
                else:
                    has_name_or_wildcard = True
            i += 2
            continue
        if low in ("/im", "-name", "-processname") and i + 1 < len(args):
            has_name_or_wildcard = True
            target_names.append(args[i + 1].strip().lower())
            i += 2
            continue
        if low.startswith(("/pid:", "-id:")):
            val = tok.split(":", 1)[1].strip()
            if val.isdigit():
                pids.append(int(val))
            else:
                has_name_or_wildcard = True
            i += 1
            continue
        if low.startswith(("/im:", "-name:")):
            has_name_or_wildcard = True
            target_names.append(tok.split(":", 1)[1].strip().lower())
            i += 1
            continue
        if low.startswith(("/", "-")):
            i += 1
            continue
        # Positional argument (e.g. `Stop-Process 12345` or `kill 12345`)
        if tok.isdigit():
            pids.append(int(tok))
        elif head in ("stop-process", "spps", "kill"):
            has_name_or_wildcard = True
            target_names.append(low)
        i += 1

    # Always block critical Windows kernel/session processes even in turbo!
    for nm in target_names:
        base_nm = nm.replace("*", "")
        if nm in _CRITICAL_OS_PROCS or base_nm in _CRITICAL_OS_PROCS:
            return "suicide", f"Запрещено завершать критический системный процесс Windows ({nm})"

    if pids and not has_name_or_wildcard:
        foreign = [p for p in pids if not is_owned_pid(chat_id, p, chat_dir=chat_dir)]
        if not foreign:
            return "kill_own", f"Завершение собственного процесса чата (PID {', '.join(map(str, pids))})"
        owned_now = sorted(list_owned_pids(chat_id, chat_dir=chat_dir))
        hint = f" (собственные PID этого чата: {owned_now[-6:]})" if owned_now else ""
        return "dangerous", f"Завершение чужого процесса PID {', '.join(map(str, foreign))}{hint}"

    owned_now = sorted(list_owned_pids(chat_id, chat_dir=chat_dir))
    hint = f" (для своих процессов укажи PID: {owned_now[-6:]})" if owned_now else ""
    nm_s = ", ".join(target_names) if target_names else "процессов по имени"
    return "dangerous", f"Завершение процессов по имени ({nm_s}){hint}"


def _scan_script_for_win32_hooks(script_path: Path) -> list[str]:
    """Static (<1 ms) scan of first 64 KiB of a local script for dangerous Win32/input hooks."""
    try:
        if not script_path.is_file():
            return []
        raw = script_path.read_bytes()[:65536]
        text = raw.decode("utf-8", errors="ignore")
    except Exception:
        return []
    hits: list[str] = []
    for pat, label in _SCRIPT_WIN32_PATTERNS:
        if pat.search(text) and label not in hits:
            hits.append(label)
    return hits


def _find_executed_scripts(tokens: list[str], cwd: Path) -> list[Path]:
    found: list[Path] = []
    for tok in tokens:
        if not tok or tok.startswith(("-", "/")):
            continue
        low = tok.lower()
        if any(low.endswith(ext) for ext in _SCRIPT_EXTS):
            p = _resolve_target_path(tok, base_dir=cwd)
            if p is not None and p not in found:
                found.append(p)
    return found


def _extract_path_candidates(tokens: list[str], cwd: Path) -> list[Path]:
    out: list[Path] = []
    for tok in tokens[1:]:
        if not tok or tok.startswith(("-", "/")):
            continue
        if "://" in tok:
            continue
        if "\\" in tok or "/" in tok or ":" in tok or tok.startswith(".."):
            p = _resolve_target_path(tok, base_dir=cwd)
            if p is not None:
                out.append(p)
    return out


_NESTED_PS_PREFIX_RE = re.compile(
    r"^\s*(?:&\s+)?(?:\"[^\"]*\\powershell(?:\.exe)?\"|'(?:[^']*\\)?powershell(?:\.exe)?'|(?:[A-Za-z]:\\[^\s\"']*\\)?powershell(?:\.exe)?)\s+",
    re.I,
)
_PS_SAFE_NOARG_FLAGS = {
    "-noprofile", "-nop", "-noninteractive", "-noni", "-nologo", "-nol",
    "-sta", "-mta", "-noexit",
}
_PS_SAFE_VALUE_FLAGS = {
    "-executionpolicy", "-ep", "-windowstyle", "-w",
}


def _unescape_ps_double_quoted(inner: str) -> str:
    """Undo C-runtime / nested-PS double-quote escaping from `powershell -Command "..."`."""
    out: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\":
            # Count consecutive backslashes; per Win32 CommandLineToArgvW rules,
            # only backslashes immediately preceding `"` are treated as escapes.
            j = i
            while j < n and inner[j] == "\\":
                j += 1
            bs_count = j - i
            if j < n and inner[j] == '"':
                out.append("\\" * (bs_count // 2))
                if bs_count % 2 == 1:
                    out.append('"')
                    i = j + 1
                else:
                    i = j
            else:
                out.append(inner[i:j])
                i = j
        elif ch == "`" and i + 1 < n and inner[i + 1] in ('"', "$", "`"):
            # Unescape PS backtick escapes written specifically to survive an outer double-quoted PS call.
            out.append(inner[i + 1])
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def unwrap_nested_powershell(cmd: str) -> tuple[str, bool]:
    """If `cmd` is a standalone nested `powershell [-NoProfile ...] -Command "..."`, unwrap it cleanly.

    Prevents the classic nested-PowerShell trap where an outer PowerShell expands `$_` / `$var`
    inside `"..."` before the inner `powershell.exe` even runs (turning `$_.Length` into `.Length`).
    Leaves `-File`, `-EncodedCommand`, `pwsh`, and chained/piped outer commands completely untouched.
    """
    raw = str(cmd or "").strip()
    if not raw:
        return raw, False
    m = _NESTED_PS_PREFIX_RE.match(raw)
    if not m:
        return raw, False

    rest = raw[m.end():].lstrip()
    # Parse only benign wrapper flags before `-Command` / `-c`.
    while rest.startswith("-"):
        fm = re.match(r"^(-\S+)(?:\s+|$)", rest)
        if not fm:
            return raw, False
        flag = fm.group(1).lower()
        after_flag = rest[fm.end():].lstrip()
        if flag in ("-command", "-c"):
            payload = after_flag
            break
        if flag in _PS_SAFE_NOARG_FLAGS:
            rest = after_flag
            continue
        if flag in _PS_SAFE_VALUE_FLAGS:
            vm = re.match(r"^(?:\"[^\"]*\"|'[^']*'|\S+)(?:\s+|$)", after_flag)
            if not vm:
                return raw, False
            rest = after_flag[vm.end():].lstrip()
            continue
        # Unknown / sensitive flag (e.g. -File, -EncodedCommand, -Version) -> do NOT unwrap.
        return raw, False
    else:
        return raw, False

    payload = payload.strip()
    if not payload or payload == "-":
        return raw, False

    # Case 1: Double-quoted payload `"..."` with nothing trailing after closing quote.
    if payload[0] == '"':
        i = 1
        n = len(payload)
        closed_at = -1
        while i < n:
            ch = payload[i]
            if ch == "\\":
                j = i
                while j < n and payload[j] == "\\":
                    j += 1
                if j < n and payload[j] == '"' and ((j - i) % 2 == 1):
                    i = j + 1
                    continue
                i = j
                continue
            if ch == "`" and i + 1 < n and payload[i + 1] == '"':
                i += 2
                continue
            if ch == '"':
                closed_at = i
                break
            i += 1
        if closed_at < 0 or payload[closed_at + 1:].strip():
            return raw, False
        unwrapped = _unescape_ps_double_quoted(payload[1:closed_at]).strip()
        return (unwrapped, True) if unwrapped else (raw, False)

    # Case 2: Single-quoted payload `'...'` with nothing trailing after closing quote.
    if payload[0] == "'":
        i = 1
        n = len(payload)
        closed_at = -1
        while i < n:
            if payload[i] == "'":
                if i + 1 < n and payload[i + 1] == "'":
                    i += 2
                    continue
                closed_at = i
                break
            i += 1
        if closed_at < 0 or payload[closed_at + 1:].strip():
            return raw, False
        unwrapped = payload[1:closed_at].replace("''", "'").strip()
        return (unwrapped, True) if unwrapped else (raw, False)

    # Case 3: Script block `{ ... }` with balanced braces and nothing trailing.
    if payload[0] == "{":
        depth = 0
        in_sq = False
        in_dq = False
        closed_at = -1
        i = 0
        n = len(payload)
        while i < n:
            ch = payload[i]
            if ch == "`" and in_dq and i + 1 < n:
                i += 2
                continue
            if ch == "'" and not in_dq:
                in_sq = not in_sq
            elif ch == '"' and not in_sq:
                in_dq = not in_dq
            elif not in_sq and not in_dq:
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        closed_at = i
                        break
            i += 1
        if closed_at < 0 or payload[closed_at + 1:].strip():
            return raw, False
        unwrapped = payload[1:closed_at].strip()
        return (unwrapped, True) if unwrapped else (raw, False)

    # Case 4: Unquoted single/piped command after `-Command` (e.g. `powershell -NoProfile -Command Get-Date`).
    return payload, True


def classify_shell_command(
    cmd: str,
    cwd: Path,
    perimeter: list[Path],
    active_chat_dir: Path | None,
    chat_id: str,
) -> tuple[str, str, str]:
    """Classify full shell command -> (kind, reason, scope_key).

    kind in: 'suicide', 'dangerous', 'mutating', 'grey', 'kill_own', 'readonly'
    """
    # Check both raw command and unwrapped nested `powershell -Command "..."` so policy
    # inspects the real inner pipeline (while never allowing obfuscation bypasses).
    effective_cmd, was_unwrapped = unwrap_nested_powershell(cmd)
    check_variants = [cmd, effective_cmd] if was_unwrapped else [cmd]

    # 1. Full-string suicide patterns (never bypassable, even in turbo)
    for variant in check_variants:
        for pat, reason in _SUICIDE_CMD_PATTERNS:
            if pat.search(variant):
                return "suicide", reason, ""

    # 2. Full-string dangerous system patterns
    dangerous_reason = ""
    dangerous_scope = "cmd:system"
    for variant in check_variants:
        for pat, reason in _DANGEROUS_CMD_PATTERNS:
            if pat.search(variant):
                dangerous_reason = reason
                break
        if dangerous_reason:
            break

    # 3. Direct Win32/input hook in inline command (e.g. powershell Add-Type user32 BlockInput or python -c)
    if not dangerous_reason:
        for variant in check_variants:
            inline_hits = [lbl for pat, lbl in _SCRIPT_WIN32_PATTERNS if pat.search(variant)]
            if inline_hits:
                dangerous_reason = f"Команда обращается к системным Win32 API: {', '.join(inline_hits[:3])}"
                dangerous_scope = "cmd:win32"
                break

    segs = _split_shell_segments(effective_cmd)
    if not segs:
        return "readonly", "", ""

    rank_order = {
        "readonly": 0,
        "kill_own": 1,
        "readonly_outside": 2,
        "grey": 3,
        "mutating": 4,
        "dangerous": 5,
        "suicide": 6,
    }
    worst_kind = "readonly"
    worst_reason = ""
    worst_scope = ""

    def _bump(k: str, r: str, sc: str = "") -> None:
        nonlocal worst_kind, worst_reason, worst_scope
        if rank_order[k] > rank_order[worst_kind]:
            worst_kind, worst_reason, worst_scope = k, r, sc

    if dangerous_reason:
        _bump("dangerous", dangerous_reason, dangerous_scope)

    chat_dir_s = str(active_chat_dir) if active_chat_dir else ""

    for seg in segs:
        tokens = _tokenize_simple(seg)
        if not tokens:
            continue
        # Strip leading PowerShell call operator `&`
        if tokens[0] == "&" and len(tokens) > 1:
            tokens = tokens[1:]
        head_raw = tokens[0]
        head = Path(head_raw).name.lower()
        head_stem = Path(head_raw).stem.lower()
        sub = tokens[1].lower() if len(tokens) > 1 else ""
        has_redir = _has_write_redirection(seg)

        # Check redirect target for suicide / outside-perimeter writes
        if has_redir:
            m_red = re.search(r">{1,2}\s*([^\s;|&]+)", seg)
            if m_red:
                rp = _resolve_target_path(m_red.group(1), base_dir=cwd)
                if rp is not None:
                    if _is_suicide_write_path(rp):
                        return "suicide", f"Запрещённая запись в системный путь {rp}", ""
                    prot = _is_protected_write_path(rp, active_chat_dir=active_chat_dir)
                    if prot:
                        _bump("dangerous", f"Перенаправление вывода в защищённый путь ({prot})", f"write:{rp.parent}")
                    elif perimeter and not _in_perimeter(rp, perimeter):
                        _bump("dangerous", f"Перенаправление вывода за пределами рабочей зоны: {rp}", f"dir:{rp.parent}")
            _bump("mutating", "Запись вывода команды в файл (редирект >)", "cmd:redirect")

        # Kill commands: distinguish own PIDs vs foreign/critical
        if head in ("taskkill", "taskkill.exe", "stop-process", "spps", "kill", "tskill", "tskill.exe"):
            k_kind, k_reason = _classify_kill_segment(tokens, chat_id=chat_id, chat_dir=chat_dir_s)
            if k_kind == "suicide":
                return "suicide", k_reason, ""
            _bump(k_kind, k_reason, "cmd:kill_foreign" if k_kind == "dangerous" else "")
            continue

        # Static scan of executed local scripts (.py / .ps1 / .bat / .cmd)
        scripts = _find_executed_scripts(tokens, cwd)
        for sp in scripts:
            hits = _scan_script_for_win32_hooks(sp)
            if hits:
                _bump(
                    "dangerous",
                    f"Запускаемый скрипт {sp.name} использует системные Win32 API: {', '.join(hits[:3])}",
                    "script:win32",
                )
            if perimeter and not _in_perimeter(sp, perimeter):
                _bump("dangerous", f"Запуск скрипта за пределами рабочей зоны: {sp}", f"run_ext:{sp.parent}")

        # Check explicit .exe launched from outside perimeter & outside standard toolchain
        if head.endswith((".exe", ".bat", ".cmd", ".msi", ".ps1")) and head not in _STANDARD_TOOLCHAIN_EXES:
            exe_p = _resolve_target_path(head_raw, base_dir=cwd)
            if exe_p is not None and ("\\" in head_raw or "/" in head_raw or ":" in head_raw):
                if perimeter and not _in_perimeter(exe_p, perimeter):
                    _bump("dangerous", f"Запуск исполняемого файла за пределами рабочей зоны: {exe_p}", f"run_ext:{exe_p.parent}")

        # Variable assignment like `$x = ...`
        if head_raw.startswith("$"):
            _bump("grey", f"Выражение PowerShell ({head_raw})", "cmd:ps_expr")
            continue

        # Git subcommands
        if head in ("git", "git.exe"):
            # Skip leading flags like `-C <path>`
            gi = 1
            while gi < len(tokens) and tokens[gi].startswith("-"):
                if tokens[gi] in ("-C", "-c", "--git-dir", "--work-tree"):
                    gi += 2
                else:
                    gi += 1
            gsub = tokens[gi].lower() if gi < len(tokens) else ""
            gsub2 = tokens[gi + 1].lower() if gi + 1 < len(tokens) else ""
            if gsub in _READONLY_GIT_SUBS:
                if gsub == "stash" and gsub2 not in ("list", "show", ""):
                    _bump("mutating", f"Изменяющая команда git stash {gsub2}", "cmd:git")
                elif gsub == "branch" and any(a in ("-d", "-D", "-m", "-M", "--delete") for a in tokens[gi + 1:]):
                    _bump("mutating", "Удаление/переименование ветки git", "cmd:git")
                elif gsub == "config" and any(a in ("--set", "--unset", "--add", "--global") for a in tokens[gi + 1:]):
                    _bump("mutating", "Изменение git config", "cmd:git")
                elif gsub == "remote" and gsub2 in ("add", "remove", "rm", "set-url", "rename"):
                    _bump("mutating", f"Изменение git remote {gsub2}", "cmd:git")
                else:
                    _bump("readonly", "")
            elif gsub in ("push",):
                _bump("dangerous", "Отправка изменений на удалённый сервер (git push)", "cmd:git_push")
            else:
                _bump("mutating", f"Команда git {gsub or '(мутация)'}", f"cmd:git_{gsub}")
            continue

        # Python / Node / Pip inspection vs execution
        if head in ("python", "python.exe", "python3", "python3.exe", "py", "py.exe"):
            if sub in ("-v", "--version", "-V"):
                _bump("readonly", "")
            elif sub == "-m" and len(tokens) > 2 and tokens[2].lower() in ("py_compile", "pytest", "unittest", "pip"):
                if tokens[2].lower() == "pip" and len(tokens) > 3 and tokens[3].lower() in ("list", "show", "freeze", "--version"):
                    _bump("readonly", "")
                else:
                    _bump("mutating", f"Запуск python -m {tokens[2]}", f"cmd:python_{tokens[2]}")
            elif sub == "-c":
                _bump("grey", "Выполнение inline-кода python -c", "cmd:python_c")
            else:
                _bump("mutating", f"Запуск Python ({tokens[1] if len(tokens) > 1 else 'script'})", "cmd:python")
            continue

        if head in ("pip", "pip.exe", "pip3", "pip3.exe"):
            if sub in ("list", "show", "freeze", "check", "--version", "-v"):
                _bump("readonly", "")
            else:
                _bump("mutating", f"Операция pip {sub}", f"cmd:pip_{sub}")
            continue

        if head in ("node", "node.exe"):
            if sub in ("-v", "--version", "--check", "-c"):
                _bump("readonly", "")
            else:
                _bump("mutating", f"Запуск Node.js ({sub})", "cmd:node")
            continue

        if head in ("npm", "npm.cmd"):
            if sub in ("-v", "--version", "list", "ls", "outdated", "view", "info"):
                _bump("readonly", "")
            else:
                _bump("mutating", f"Команда npm {sub}", f"cmd:npm_{sub}")
            continue

        if head in ("curl", "curl.exe", "invoke-webrequest", "iwr", "invoke-restmethod", "irm"):
            if any(a.lower() in ("-o", "--output", "-outfile", "-x", "--request", "-d", "--data", "--data-raw") for a in tokens[1:]):
                _bump("mutating", f"Сетевая запись/скачивание ({head})", f"cmd:{head_stem}")
            else:
                _bump("grey", f"Сетевой запрос ({head})", f"cmd:{head_stem}")
            continue

        # Explicit mutating file/package commands
        if head in _EXPLICIT_MUTATING_CMDS or head_stem in _EXPLICIT_MUTATING_CMDS:
            paths = _extract_path_candidates(tokens, cwd)
            for ep in paths:
                if _is_suicide_write_path(ep):
                    return "suicide", f"Запрещённое изменение системного пути {ep}", ""
                prot = _is_protected_write_path(ep, active_chat_dir=active_chat_dir)
                if prot:
                    _bump("dangerous", f"Изменение защищённого пути ({prot})", f"write:{ep.parent}")
                elif perimeter and not _in_perimeter(ep, perimeter):
                    _bump("dangerous", f"Изменение файлов за пределами рабочей зоны: {ep}", f"dir:{ep.parent}")
            _bump("mutating", f"Изменяющая команда ({head})", f"cmd:{head_stem}")
            continue

        # Pure read-only allowlist
        if head in _READONLY_CMDS or head_stem in _READONLY_CMDS:
            cand_paths = _extract_path_candidates(tokens, cwd)
            # Guard reading secrets via Get-Content / cat / type
            if head in ("cat", "type", "gc", "get-content", "head", "tail", "more"):
                for ep in cand_paths:
                    if _is_secret_path(ep):
                        _bump("dangerous", f"Чтение файла секретов через консоль: {ep.name}", f"secret:{ep.name}")
            # Guard against mutating commands hidden inside a PowerShell scriptblock `{ ... }`
            if "{" in seg:
                m_sb = _SCRIPTBLOCK_MUTATE_RE.search(seg)
                if m_sb:
                    _bump("mutating", f"Изменяющая операция внутри блок-выражения ({m_sb.group(1)})", "cmd:scriptblock")
                    continue
            # Strict perimeter on read-only path arguments when scope is chat/project
            if perimeter:
                is_app_probe = (head in _APP_PROBE_CMDS or head_stem in _APP_PROBE_CMDS)
                for ep in cand_paths:
                    if not _in_perimeter(ep, perimeter) and not _is_trusted_read_path(ep):
                        if is_app_probe and _is_app_probe_path(ep):
                            continue
                        d_dir = ep.parent if ep.is_file() else ep
                        _bump(
                            "readonly_outside",
                            f"Чтение/осмотр через консоль за пределами рабочей зоны: {ep}",
                            f"read_dir:{_norm_case(d_dir)}",
                        )
            _bump("readonly", "")
            continue

        # Everything else is grey-zone
        _bump("grey", f"Команда вне белого списка чтения ({head})", f"cmd:{head_stem}")

    # Check cwd itself against strict perimeter
    if perimeter and not _in_perimeter(cwd, perimeter):
        if worst_kind in ("mutating", "dangerous", "grey"):
            if _is_suicide_write_path(cwd):
                return "suicide", f"Запрещённый системный каталог: {cwd}", ""
            _bump("dangerous", f"Выполнение команды в каталоге за пределами рабочей зоны: {cwd}", f"dir:{cwd}")
        elif worst_kind == "readonly" and not _is_trusted_read_path(cwd):
            _bump("readonly_outside", f"Осмотр каталога за пределами рабочей зоны: {cwd}", f"read_dir:{_norm_case(cwd)}")

    return worst_kind, worst_reason, worst_scope


# ---------------------------------------------------------------------------
# External MCP Read-Only / Screenshot Heuristics (incl. Blender viewport/look!)
# ---------------------------------------------------------------------------
_MCP_READONLY_EXACT = frozenset({
    "look",
    "ping",
    "status",
    "info",
    "screenshot",
    "get_viewport_screenshot",
    "capture_viewport",
    "viewport_screenshot",
    "render_preview",
    "get_scene_info",
    "get_object_info",
    "get_addon_status",
    "get_state",
})

_MCP_READONLY_PREFIXES = (
    "get_", "list_", "search_", "read_", "inspect_", "find_",
    "describe_", "view_", "fetch_", "check_", "query_", "screenshot_", "capture_",
)

_MCP_MUTATING_TOKENS = (
    "execute", "exec", "create", "write", "edit", "delete", "remove", "drop",
    "import", "set_", "update", "modify", "patch", "run_", "post_", "send_",
    "disable", "enable", "generate", "render_cloud", "install", "kill", "clear_",
    "annotate", "highlight",
)


def classify_external_mcp_tool(tool_name: str, server_name: str = "", tool_meta: dict[str, Any] | None = None) -> str:
    """Return 'readonly', 'mutating', or 'unknown' for an external MCP tool."""
    if isinstance(tool_meta, dict):
        ann = tool_meta.get("annotations")
        if isinstance(ann, dict) and ann.get("readOnlyHint") is True:
            return "readonly"
        if isinstance(ann, dict) and ann.get("destructiveHint") is True:
            return "mutating"
    low = str(tool_name or "").strip().lower()
    # Strip optional server prefix like `blender__get_scene_info`
    short = low.split("__", 1)[-1] if "__" in low else low
    if short in _MCP_READONLY_EXACT or low in _MCP_READONLY_EXACT:
        return "readonly"
    if any(tok in short for tok in _MCP_MUTATING_TOKENS):
        return "mutating"
    if short.startswith(_MCP_READONLY_PREFIXES):
        return "readonly"
    return "unknown"


# ---------------------------------------------------------------------------
# Main Policy Evaluator (single entry point for ALL built-in + external MCP calls)
# ---------------------------------------------------------------------------
_READ_FS_TOOLS = frozenset({"read_file", "list_dir", "grep_search"})
_SCREENSHOT_TOOLS = frozenset({"capture_screen", "compare_images", "preview_html"})
_WEB_READ_TOOLS = frozenset({"web_search", "web_fetch", "web_image_search", "web_view_image"})
_WRITE_FS_TOOLS = frozenset({"write_file", "edit_file"})


def evaluate_tool_call(
    tool_name: str,
    arguments: dict[str, Any] | None,
    mode: str,
    tool_ctx: dict[str, Any] | None = None,
    *,
    scope: str | None = None,
    is_builtin: bool = True,
    server_name: str = "",
    tool_meta: dict[str, Any] | None = None,
) -> PolicyDecision:
    """Evaluate a tool call under the active 2-axis policy (Access Scope × Action Mode).

    Returns PolicyDecision(action='allow'|'ask'|'deny', ...).
    Session chat grants are checked automatically (only upgrading 'ask' -> 'allow', never 'deny').
    """
    dec = _evaluate_tool_call_impl(
        tool_name=tool_name,
        arguments=arguments,
        mode=mode,
        tool_ctx=tool_ctx,
        scope=scope,
        is_builtin=is_builtin,
        server_name=server_name,
        tool_meta=tool_meta,
    )
    lang = str((tool_ctx or {}).get("lang") or "ru").strip().lower()
    if lang.startswith("en"):
        return _localize_decision_en(dec)
    return dec


_EN_EXACT_REWRITES: tuple[tuple[str, str], ...] = (
    ("Разрешено ранее в этом чате", "Previously approved in this chat"),
    ("Инструмент ask_question доступен строго только в режиме /grill-me.", "The ask_question tool is only available during /grill-me."),
    ("Запись файла плана в папку чата (/plan)", "Write plan file to chat plans folder (/plan)"),
    ("Разрешить скачивание в эту папку в этом чате", "Allow downloads to this folder in this chat"),
    ("Разрешить web_download в этом чате", "Allow web_download in this chat"),
    ("Запуск проверки кода (verify_code) запрещён в режиме Read-Only (Deny).", "Code verification (verify_code) is blocked in Read-Only (Deny)."),
    ("Разрешить verify_code в этом чате", "Allow verify_code in this chat"),
    ("Разрешить чтение из этой папки в этом чате", "Allow reading from this folder in this chat"),
    ("Разрешить переименование черновиков правил/навыков в этом чате", "Allow finalizing rule/skill drafts in this chat"),
    ("Потенциально опасная или системная команда", "Potentially dangerous or system command"),
    ("Выполнение команды в терминале", "Run terminal command"),
    ("Защищённый каталог истории чатов PolyStudio", "Protected PolyStudio chat history directory"),
    ("Системный каталог AppData\\Roaming", "System directory AppData\\Roaming"),
    ("Уничтожение/форматирование диска или разделов", "Disk or partition destruction/formatting"),
    ("Форматирование диска", "Disk formatting"),
    ("Изменение загрузчика Windows (bcdedit)", "Windows bootloader modification (bcdedit)"),
    ("Удаление теневых копий Windows", "Deletion of Windows Volume Shadow Copies"),
    ("Выключение/перезагрузка ПК", "System shutdown or restart"),
    ("Удаление корня диска или системного каталога Windows", "Deletion of drive root or Windows system directory"),
    ("Рекурсивное удаление корня файловой системы", "Recursive deletion of filesystem root"),
    ("Динамическое исполнение кода (Invoke-Expression / iex)", "Dynamic code execution (Invoke-Expression / iex)"),
    ("Обфусцированная команда PowerShell (-EncodedCommand)", "Obfuscated PowerShell command (-EncodedCommand)"),
    ("Загрузка и исполнение удалённого скрипта (DownloadString)", "Remote script download and execution (DownloadString)"),
    ("Изменение реестра Windows (reg)", "Windows Registry modification (reg)"),
    ("Изменение реестра Windows", "Windows Registry modification"),
    ("Управление службами Windows (sc)", "Windows service management (sc)"),
    ("Изменение служб Windows", "Windows service modification"),
    ("Администрирование учётных записей/сетей Windows (net)", "Windows accounts/network administration (net)"),
    ("Изменение планировщика задач Windows (schtasks)", "Windows Task Scheduler modification (schtasks)"),
    ("Изменение прав доступа NTFS (ACL)", "NTFS permissions (ACL) modification"),
    ("Изменение политики выполнения PowerShell", "PowerShell execution policy change"),
    ("Принудительная отправка в Git (git push --force)", "Force push to Git remote (git push --force)"),
    ("Жёсткий сброс Git (git reset --hard)", "Hard Git reset (git reset --hard)"),
    ("Удаление неотслеживаемых файлов (git clean -f)", "Delete untracked files (git clean -f)"),
    ("Изменение сетевых настроек / брандмауэра Windows", "Windows network / firewall configuration change"),
    ("Запись вывода команды в файл (редирект >)", "Write command output to file (> redirect)"),
    ("Удаление/переименование ветки git", "Delete/rename Git branch"),
    ("Изменение git config", "Modify git config"),
    ("Отправка изменений на удалённый сервер (git push)", "Push changes to remote repository (git push)"),
    ("Выполнение inline-кода python -c", "Run inline Python code (python -c)"),
    ("процессов по имени", "processes by name"),
)

_EN_FRAGMENT_REWRITES: tuple[tuple[str, str], ...] = (
    ("зоны «Чат»", "scope 'Chat'"),
    ("зоны «Проект»", "scope 'Project'"),
    ("зоны «ПК»", "scope 'Desktop'"),
    ("Заблокировано предохранителем ОС (даже в Turbo): ", "Blocked by OS safety guard (even in Turbo): "),
    ("Чтение за пределами ", "Read outside "),
    ("Осмотр за пределами ", "Inspect outside "),
    ("Запись за пределами ", "Write outside "),
    ("Предпросмотр HTML за пределами ", "HTML preview outside "),
    ("Проверка кода за пределами ", "Code check outside "),
    ("Скачивание файла за пределы ", "Download outside "),
    (" заблокировано в режиме Read-Only (Deny): ", " is blocked in Read-Only (Deny): "),
    (" заблокировано в Read-Only (Deny): ", " is blocked in Read-Only (Deny): "),
    (" заблокирован в режиме Read-Only (Deny).", " is blocked in Read-Only (Deny)."),
    (" заблокирован в режиме Read-Only (Ask).", " is blocked in Read-Only (Ask)."),
    (" заблокирован в Read-Only (Deny).", " is blocked in Read-Only (Deny)."),
    (" запрещено в режиме Read-Only (Deny).", " is blocked in Read-Only (Deny)."),
    (" запрещено в режиме ", " is blocked in mode "),
    (" запрещён в режиме ", " is blocked in mode "),
    ("Разрешить правку файлов в папке в этом чате", "Allow file edits in this folder in this chat"),
    (" требует подтверждения", " requires confirmation"),
    ("Инструмент MCP ", "MCP tool "),
    ("Мутирующий инструмент MCP ", "Mutating MCP tool "),
    ("Вызов внешнего MCP-инструмента ", "External MCP tool call "),
    ("Внешний MCP-инструмент ", "External MCP tool "),
    ("Отправка HTTP ", "Send HTTP "),
    (" запроса на ", " request to "),
    (" запрос через web_api_request", " request via web_api_request"),
    ("Чтение файла секретов (", "Reading secret file ("),
    ("Чтение потенциального файла секретов: ", "Reading potential secret file: "),
    ("Запрещённая системная запись в ", "Blocked system write to "),
    (" (защита от повреждения ОС).", " (OS protection)."),
    ("Создание/правка правила или навыка (/make…): ", "Create/edit rule or skill (/make…): "),
    ("Изменение файлов (", "File edits ("),
    ("Запись/правка файла: ", "Write/edit file: "),
    ("Запрещённое скачивание в системную папку ", "Blocked download into system folder "),
    ("Скачивание файлов (web_download)", "File download (web_download)"),
    ("Скачивание файла из сети (", "Download file from web ("),
    ("Запуск проверки кода: ", "Run code verification: "),
    ("Переименование/финализация правила или навыка (/make…): ", "Finalize/rename rule or skill (/make…): "),
    ("Команда не является чисто читающей и заблокирована в Read-Only (Deny): ", "Non-read-only command blocked in Read-Only (Deny): "),
    ("Изменяющая/опасная команда заблокирована в Read-Only (Ask): ", "Mutating/dangerous command blocked in Read-Only (Ask): "),
    ("Спорная команда в режиме Read-Only (Ask): ", "Uncertain command in Read-Only (Ask): "),
    ("Неизвестный инструмент ", "Unknown tool "),
    ("Вызов инструмента ", "Tool call "),
    ("Защищённый файл секретов: ", "Protected secret file: "),
    ("Защищённый конфиг: ", "Protected config: "),
    ("Защищённый каталог: ", "Protected directory: "),
    ("Защищённые файлы самой PolyStudio (", "Protected PolyStudio app files ("),
    ("Системный каталог Windows (", "Windows system directory ("),
    ("Запрещено завершать критический системный процесс Windows (", "Cannot terminate critical Windows system process ("),
    ("Завершение собственного процесса чата (", "Terminate chat-owned process ("),
    ("Завершение чужого процесса ", "Terminate external process "),
    ("Завершение процессов по имени (", "Terminate processes by name ("),
    (" (собственные PID этого чата: ", " (chat-owned PIDs: "),
    (" (для своих процессов укажи PID: ", " (use PID for chat-owned processes: "),
    ("Команда обращается к системным Win32 API: ", "Command calls Windows Win32 APIs: "),
    ("Запрещённая запись в системный путь ", "Blocked write to system path "),
    ("Перенаправление вывода в защищённый путь (", "Output redirection to protected path ("),
    ("Перенаправление вывода за пределами рабочей зоны: ", "Output redirection outside workspace: "),
    ("Запускаемый скрипт ", "Executed script "),
    (" использует системные Win32 API: ", " calls Windows Win32 APIs: "),
    ("Запуск скрипта за пределами рабочей зоны: ", "Run script outside workspace: "),
    ("Запуск исполняемого файла за пределами рабочей зоны: ", "Run executable outside workspace: "),
    ("Выражение PowerShell (", "PowerShell expression ("),
    ("Изменяющая команда git stash ", "Mutating git stash "),
    ("Изменение git remote ", "Modify git remote "),
    ("Команда git ", "Git command "),
    ("(мутация)", "(mutating)"),
    ("Запуск python -m ", "Run python -m "),
    ("Запуск Python (", "Run Python ("),
    ("Операция pip ", "pip operation "),
    ("Запуск Node.js (", "Run Node.js ("),
    ("Команда npm ", "npm command "),
    ("Сетевая запись/скачивание (", "Network upload/download ("),
    ("Сетевой запрос (", "Network request ("),
    ("Запрещённое изменение системного пути ", "Blocked modification of system path "),
    ("Изменение защищённого пути (", "Modify protected path ("),
    ("Изменение файлов за пределами рабочей зоны: ", "Modify files outside workspace: "),
    ("Изменяющая команда (", "Mutating command ("),
    ("Чтение файла секретов через консоль: ", "Read secret file via shell: "),
    ("Изменяющая операция внутри блок-выражения (", "Mutating operation inside script block ("),
    ("Чтение/осмотр через консоль за пределами рабочей зоны: ", "Read/inspect outside workspace via shell: "),
    ("Команда вне белого списка чтения (", "Command outside read-only allowlist ("),
    ("Запрещённый системный каталог: ", "Blocked system directory: "),
    ("Выполнение команды в каталоге за пределами рабочей зоны: ", "Run command in directory outside workspace: "),
    ("Осмотр каталога за пределами рабочей зоны: ", "Inspect directory outside workspace: "),
    # Approval button scope labels
    ("Разрешить MCP-сервер «", "Allow MCP server '"),
    ("» в этом чате", "' in this chat"),
    ("Разрешить чтение из ", "Allow reading from "),
    ("Разрешить чтение ", "Allow reading "),
    ("Разрешить правку файлов в ", "Allow editing files in "),
    ("Разрешить запись в ", "Allow writing to "),
    ("Разрешить команды типа «", "Allow commands like '"),
    ("Разрешить категорию «", "Allow category '"),
    ("Разрешить команды «", "Allow commands '"),
    ("Разрешить HTTP ", "Allow HTTP "),
    ("Разрешить ", "Allow "),
    (" на ", " to "),
    (" в этом чате", " in this chat"),
)


def _translate_str_en(text: str) -> str:
    if not text:
        return text
    s = text
    for ru, en in _EN_EXACT_REWRITES:
        if s == ru:
            return en
    for ru, en in _EN_EXACT_REWRITES:
        if ru in s:
            s = s.replace(ru, en)
    for ru, en in _EN_FRAGMENT_REWRITES:
        if ru in s:
            s = s.replace(ru, en)
    return s


def _localize_decision_en(dec: PolicyDecision) -> PolicyDecision:
    if not dec.reason and not dec.approval_scope_label:
        return dec
    return PolicyDecision(
        action=dec.action,
        reason=_translate_str_en(dec.reason),
        category=dec.category,
        approval_scope_key=dec.approval_scope_key,
        approval_scope_label=_translate_str_en(dec.approval_scope_label),
        risk_level=dec.risk_level,
    )


def _evaluate_tool_call_impl(
    tool_name: str,
    arguments: dict[str, Any] | None,
    mode: str,
    tool_ctx: dict[str, Any] | None = None,
    *,
    scope: str | None = None,
    is_builtin: bool = True,
    server_name: str = "",
    tool_meta: dict[str, Any] | None = None,
) -> PolicyDecision:
    args = arguments if isinstance(arguments, dict) else {}
    ctx = tool_ctx if isinstance(tool_ctx, dict) else {}
    chat_id = str(ctx.get("chat_id") or "").strip()
    raw_proj = _clean_path_str(ctx.get("project_path"))
    has_proj = bool(raw_proj and Path(raw_proj).is_dir())
    raw_scope = scope if scope is not None else ctx.get("access_scope")
    m, sc = normalize_access_pair(mode, raw_scope, has_project=has_proj)

    perimeter, proj_root, chat_dir = _perimeter_roots(
        ctx,
        include_downloads=(tool_name == "web_download"),
        scope=sc,
    )
    if sc == "chat":
        base_dir = chat_dir or proj_root or Path.cwd()
    else:
        base_dir = proj_root or chat_dir or Path.cwd()
    cmd_scopes = normalize_command_scopes(ctx.get("command_scopes"))
    make_dirs = scoped_make_dirs(cmd_scopes, proj_root, chat_dir)
    plan_dir = (chat_dir / "plans").resolve() if chat_dir is not None else None

    is_full_turbo = (m == "turbo" and sc == "desktop")
    is_scoped_turbo = (m == "turbo" and sc != "desktop")
    scope_ru = {"chat": "Чат", "project": "Проект", "desktop": "ПК"}.get(sc, sc)

    def _finish(dec: PolicyDecision) -> PolicyDecision:
        # One-way session approval: upgrades Ask -> Allow ONLY; NEVER overrides Deny!
        if dec.action == "ask" and dec.approval_scope_key and has_chat_scope(chat_id, m, dec.approval_scope_key, scope=sc):
            return PolicyDecision(action="allow", reason="Разрешено ранее в этом чате", category=dec.category)
        return dec

    # ===== 0. Interactive ask_question (strictly gated to /grill-me turns) =====
    if tool_name == "ask_question":
        if "grill-me" in cmd_scopes:
            return PolicyDecision("allow", category="grill_me_question")
        return PolicyDecision(
            "deny",
            reason="Инструмент ask_question доступен строго только в режиме /grill-me.",
            category="grill_me_only",
            risk_level="low",
        )

    # ===== 1. External MCP tools (e.g. Blender, custom servers) =====
    if not is_builtin:
        kind = classify_external_mcp_tool(tool_name, server_name=server_name, tool_meta=tool_meta)
        srv = server_name or "mcp"
        if kind == "readonly":
            return PolicyDecision("allow", category="mcp_readonly")
        if is_full_turbo:
            return PolicyDecision("allow", category="mcp_turbo")
        if m == "read-only-deny":
            return PolicyDecision(
                "deny",
                reason=f"Инструмент MCP {srv}/{tool_name} заблокирован в режиме Read-Only (Deny).",
                category="mcp_mutate",
                risk_level="medium",
            )
        if m == "read-only-ask":
            if kind == "mutating":
                return PolicyDecision(
                    "deny",
                    reason=f"Мутирующий инструмент MCP {srv}/{tool_name} заблокирован в режиме Read-Only (Ask).",
                    category="mcp_mutate",
                    risk_level="medium",
                )
            return _finish(PolicyDecision(
                "ask",
                reason=f"Вызов внешнего MCP-инструмента {srv}/{tool_name} требует подтверждения",
                category="mcp_unknown",
                approval_scope_key=f"mcp:{srv}:{tool_name}",
                approval_scope_label=f"Разрешить {srv}/{tool_name} в этом чате",
                risk_level="medium",
            ))
        # ask & scoped turbo -> Ask with clean server-level scope for turbo convenience (e.g. Blender!)
        scope_key = f"mcp:{srv}" if is_scoped_turbo else f"mcp:{srv}:{tool_name}"
        scope_lbl = f"Разрешить MCP-сервер «{srv}» в этом чате" if is_scoped_turbo else f"Разрешить {srv}/{tool_name} в этом чате"
        return _finish(PolicyDecision(
            "ask",
            reason=f"Внешний MCP-инструмент {srv}/{tool_name}",
            category="mcp_mutate",
            approval_scope_key=scope_key,
            approval_scope_label=scope_lbl,
            risk_level="medium",
        ))

    # ===== 2. Pure Web Read tools =====
    if tool_name in _WEB_READ_TOOLS:
        return PolicyDecision("allow", category="web_read")

    # ===== 3. Screenshot & visual inspection tools =====
    if tool_name in _SCREENSHOT_TOOLS:
        if tool_name == "preview_html" and perimeter:
            raw_t = str(args.get("target") or args.get("path") or args.get("url") or "").strip()
            tp = _resolve_target_path(raw_t, base_dir=base_dir) if raw_t and not raw_t.startswith(("http://", "https://")) else None
            if tp is not None and not _in_perimeter(tp, perimeter) and not _is_trusted_read_path(tp):
                if m == "read-only-deny":
                    return PolicyDecision(
                        "deny",
                        reason=f"Предпросмотр HTML за пределами зоны «{scope_ru}» заблокирован в Read-Only (Deny): {tp}",
                        category="preview_outside",
                        risk_level="low",
                    )
                return _finish(PolicyDecision(
                    "ask",
                    reason=f"Предпросмотр HTML за пределами зоны «{scope_ru}»: {tp}",
                    category="preview_outside",
                    approval_scope_key=f"read_dir:{_norm_case(tp.parent if tp.is_file() else tp)}",
                    approval_scope_label=f"Разрешить чтение из {tp.parent.name or tp.parent} в этом чате",
                    risk_level="low",
                ))
        return PolicyDecision("allow", category="screenshot")

    # ===== 4. web_api_request (GET/HEAD vs POST) =====
    if tool_name == "web_api_request":
        method = str(args.get("method") or "GET").strip().upper()
        if method in ("GET", "HEAD"):
            return PolicyDecision("allow", category="web_read")
        if is_full_turbo:
            return PolicyDecision("allow", category="web_post")
        if m in ("read-only-deny", "read-only-ask"):
            return PolicyDecision(
                "deny",
                reason=f"HTTP {method} запрос через web_api_request запрещён в режиме {m}.",
                category="web_post",
                risk_level="medium",
            )
        host = (urlparse(str(args.get("url") or "")).hostname or "api").lower()
        return _finish(PolicyDecision(
            "ask",
            reason=f"Отправка HTTP {method} запроса на {host}",
            category="web_post",
            approval_scope_key=f"web_post:{host}",
            approval_scope_label=f"Разрешить HTTP {method} на {host} в этом чате",
            risk_level="medium",
        ))

    # ===== 5. Filesystem Reads (read_file, list_dir, grep_search) — STRICT PERIMETER =====
    if tool_name in _READ_FS_TOOLS:
        raw_p = str(args.get("path") or args.get("directory") or "").strip()
        tp = _resolve_target_path(raw_p, base_dir=base_dir) if raw_p else base_dir
        if tp is not None and _is_secret_path(tp):
            if is_full_turbo:
                return PolicyDecision("allow", category="read_secret")
            if m == "read-only-deny":
                return PolicyDecision(
                    "deny",
                    reason=f"Чтение файла секретов ({tp.name}) запрещено в режиме Read-Only (Deny).",
                    category="read_secret",
                    risk_level="high",
                )
            return _finish(PolicyDecision(
                "ask",
                reason=f"Чтение потенциального файла секретов: {tp}",
                category="read_secret",
                approval_scope_key=f"secret_read:{tp.name.lower()}",
                approval_scope_label=f"Разрешить чтение {tp.name} в этом чате",
                risk_level="high",
            ))
        # Strict perimeter for Chat / Project scopes: out-of-scope reads -> Deny (in RO-Deny) or Ask!
        if (
            tp is not None
            and perimeter
            and not _in_perimeter(tp, perimeter)
            and not _is_trusted_read_path(tp)
            and not (make_dirs and _is_inside_any(tp, make_dirs))
        ):
            if m == "read-only-deny":
                return PolicyDecision(
                    "deny",
                    reason=f"Чтение за пределами зоны «{scope_ru}» заблокировано в режиме Read-Only (Deny): {tp}",
                    category="read_outside",
                    risk_level="low",
                )
            target_dir = tp.parent if (tp.is_file() or (tool_name == "read_file" and not tp.is_dir())) else tp
            return _finish(PolicyDecision(
                "ask",
                reason=f"Чтение за пределами зоны «{scope_ru}»: {tp}",
                category="read_outside",
                approval_scope_key=f"read_dir:{_norm_case(target_dir)}",
                approval_scope_label=f"Разрешить чтение из {target_dir.name or target_dir} в этом чате",
                risk_level="low",
            ))
        return PolicyDecision("allow", category="fs_read")

    # ===== 6. Filesystem Writes (write_file, edit_file) =====
    if tool_name in _WRITE_FS_TOOLS:
        raw_p = str(args.get("path") or "").strip()
        tp = _resolve_target_path(raw_p, base_dir=base_dir)
        if tp is not None and _is_suicide_write_path(tp):
            return PolicyDecision(
                "deny",
                reason=f"Запрещённая системная запись в {tp} (защита от повреждения ОС).",
                category="system_suicide",
                risk_level="high",
            )
        if is_full_turbo:
            return PolicyDecision("allow", category="fs_write")
        if m in ("read-only-deny", "read-only-ask"):
            # /plan scoped exception: allow writing ONLY .md plan files inside `<chat_dir>/plans/`
            if (
                "plan" in cmd_scopes
                and tp is not None
                and plan_dir is not None
                and _is_inside_any(tp, [plan_dir])
                and tp.suffix.lower() == ".md"
            ):
                return PolicyDecision("allow", reason="Запись файла плана в папку чата (/plan)", category="plan_artifact")
            # /make* scoped exception: Ask ONLY for the target rules/skills directory
            if make_dirs and tp is not None and _is_inside_any(tp, make_dirs):
                return _finish(PolicyDecision(
                    "ask",
                    reason=f"Создание/правка правила или навыка (/make…): {tp}",
                    category="make_customization",
                    approval_scope_key=f"make_dir:{_norm_case(tp.parent)}",
                    approval_scope_label=f"Разрешить запись в {tp.parent.name} в этом чате",
                    risk_level="low",
                ))
            return PolicyDecision(
                "deny",
                reason=f"Изменение файлов ({tool_name}) запрещено в режиме {m}.",
                category="fs_write",
                risk_level="medium",
            )
        prot = _is_protected_write_path(tp, active_chat_dir=chat_dir) if tp is not None else None
        in_perim = _in_perimeter(tp, perimeter) if (tp is not None and perimeter) else True
        if is_scoped_turbo:
            if prot:
                return _finish(PolicyDecision(
                    "ask",
                    reason=f"{prot}: {tp}",
                    category="protected_path",
                    approval_scope_key=f"write_prot:{_norm_case(tp.parent) if tp else raw_p}",
                    approval_scope_label=f"Разрешить запись в {tp.parent.name if tp else raw_p} в этом чате",
                    risk_level="high",
                ))
            if tp is not None and perimeter and not in_perim:
                return _finish(PolicyDecision(
                    "ask",
                    reason=f"Запись за пределами зоны «{scope_ru}»: {tp}",
                    category="write_outside",
                    approval_scope_key=f"write_dir:{_norm_case(tp.parent)}",
                    approval_scope_label=f"Разрешить запись в {tp.parent.name or tp.parent} в этом чате",
                    risk_level="medium",
                ))
            return PolicyDecision("allow", category="fs_write")
        # m == "ask" (all scopes: chat / project / desktop)
        if prot:
            reason = f"{prot}: {tp}"
        elif tp is not None and perimeter and not in_perim:
            reason = f"Запись за пределами зоны «{scope_ru}»: {tp}"
        else:
            reason = f"Запись/правка файла: {tp or raw_p}"
        return _finish(PolicyDecision(
            "ask",
            reason=reason,
            category="protected_path" if prot else ("write_outside" if (perimeter and not in_perim) else "fs_write"),
            approval_scope_key=f"write_dir:{_norm_case(tp.parent) if tp else 'workspace'}",
            approval_scope_label=f"Разрешить правку файлов в {(tp.parent.name if tp else 'папке')} в этом чате",
            risk_level="high" if prot else "medium",
        ))

    # ===== 7. web_download =====
    if tool_name == "web_download":
        save_raw = str(args.get("save_dir") or "").strip()
        default_dl_base = (chat_dir / "uploads") if (sc == "chat" and chat_dir) else (proj_root or (chat_dir / "uploads" if chat_dir else DEFAULT_DOWNLOAD_DIR))
        dest_dir = _resolve_target_path(save_raw, base_dir=default_dl_base) if save_raw else (chat_dir / "uploads" if chat_dir else DEFAULT_DOWNLOAD_DIR)
        if dest_dir is not None and _is_suicide_write_path(dest_dir):
            return PolicyDecision("deny", reason=f"Запрещённое скачивание в системную папку {dest_dir}.", category="system_suicide", risk_level="high")
        if is_full_turbo:
            return PolicyDecision("allow", category="web_download")
        if m in ("read-only-deny", "read-only-ask"):
            return PolicyDecision("deny", reason=f"Скачивание файлов (web_download) запрещено в режиме {m}.", category="web_download", risk_level="medium")
        if is_scoped_turbo:
            prot = _is_protected_write_path(dest_dir, active_chat_dir=chat_dir) if dest_dir else None
            if not prot and dest_dir is not None and (not perimeter or _in_perimeter(dest_dir, perimeter)):
                return PolicyDecision("allow", category="web_download")
            return _finish(PolicyDecision(
                "ask",
                reason=prot or f"Скачивание файла за пределы зоны «{scope_ru}»: {dest_dir}",
                category="web_download_outside",
                approval_scope_key=f"dl:{_norm_case(dest_dir) if dest_dir else 'ext'}",
                approval_scope_label="Разрешить скачивание в эту папку в этом чате",
                risk_level="medium",
            ))
        return _finish(PolicyDecision(
            "ask",
            reason=f"Скачивание файла из сети ({args.get('url', '')[:80]})",
            category="web_download",
            approval_scope_key="tool:web_download",
            approval_scope_label="Разрешить web_download в этом чате",
            risk_level="medium",
        ))

    # ===== 8. verify_code =====
    if tool_name == "verify_code":
        if is_full_turbo:
            return PolicyDecision("allow", category="verify_code")
        if m == "read-only-deny":
            return PolicyDecision("deny", reason="Запуск проверки кода (verify_code) запрещён в режиме Read-Only (Deny).", category="verify_code", risk_level="low")
        raw_p = str(args.get("path") or "").strip()
        tp = _resolve_target_path(raw_p, base_dir=base_dir) if raw_p else base_dir
        if is_scoped_turbo:
            if tp is not None and perimeter and not _in_perimeter(tp, perimeter):
                return _finish(PolicyDecision(
                    "ask",
                    reason=f"Проверка кода за пределами зоны «{scope_ru}»: {tp}",
                    category="verify_outside",
                    approval_scope_key="tool:verify_code",
                    approval_scope_label="Разрешить verify_code в этом чате",
                    risk_level="low",
                ))
            return PolicyDecision("allow", category="verify_code")
        return _finish(PolicyDecision(
            "ask",
            reason=f"Запуск проверки кода: {tp or raw_p}",
            category="verify_code",
            approval_scope_key="tool:verify_code",
            approval_scope_label="Разрешить verify_code в этом чате",
            risk_level="low",
        ))

    # ===== 9. run_command =====
    if tool_name == "run_command":
        cmd = str(args.get("command") or "").strip()
        cwd_raw = str(args.get("cwd") or "").strip()
        cwd = _resolve_target_path(cwd_raw, base_dir=base_dir) if cwd_raw else base_dir
        if cwd is None:
            cwd = base_dir
        kind, reason, scope_key = classify_shell_command(
            cmd=cmd,
            cwd=cwd,
            perimeter=perimeter,
            active_chat_dir=chat_dir,
            chat_id=chat_id,
        )
        if kind == "suicide":
            return PolicyDecision(
                "deny",
                reason=f"Заблокировано предохранителем ОС (даже в Turbo): {reason}",
                category="system_suicide",
                risk_level="high",
            )
        if kind in ("readonly", "kill_own"):
            return PolicyDecision("allow", reason=reason, category=kind)
        if kind == "readonly_outside":
            if m == "read-only-deny":
                return PolicyDecision(
                    "deny",
                    reason=f"Чтение за пределами зоны «{scope_ru}» заблокировано в Read-Only (Deny): {reason}",
                    category="read_outside",
                    risk_level="low",
                )
            return _finish(PolicyDecision(
                "ask",
                reason=f"Осмотр за пределами зоны «{scope_ru}»: {reason}",
                category="read_outside",
                approval_scope_key=scope_key or "cmd:read_outside",
                approval_scope_label="Разрешить чтение из этой папки в этом чате",
                risk_level="low",
            ))
        if is_full_turbo:
            return PolicyDecision("allow", category="shell_turbo")
        if m == "read-only-deny":
            if make_dirs and _is_scoped_make_fs_cmd(cmd, cwd, make_dirs, perimeter=perimeter, chat_dir=chat_dir, chat_id=chat_id):
                return _finish(PolicyDecision(
                    "ask",
                    reason=f"Переименование/финализация правила или навыка (/make…): {cmd}",
                    category="make_customization",
                    approval_scope_key="make_cmd:rename",
                    approval_scope_label="Разрешить переименование черновиков правил/навыков в этом чате",
                    risk_level="low",
                ))
            return PolicyDecision(
                "deny",
                reason=f"Команда не является чисто читающей и заблокирована в Read-Only (Deny): {reason}",
                category=f"shell_{kind}",
                risk_level="medium" if kind != "dangerous" else "high",
            )
        if m == "read-only-ask":
            if make_dirs and _is_scoped_make_fs_cmd(cmd, cwd, make_dirs, perimeter=perimeter, chat_dir=chat_dir, chat_id=chat_id):
                return _finish(PolicyDecision(
                    "ask",
                    reason=f"Переименование/финализация правила или навыка (/make…): {cmd}",
                    category="make_customization",
                    approval_scope_key="make_cmd:rename",
                    approval_scope_label="Разрешить переименование черновиков правил/навыков в этом чате",
                    risk_level="low",
                ))
            if kind in ("mutating", "dangerous"):
                return PolicyDecision(
                    "deny",
                    reason=f"Изменяющая/опасная команда заблокирована в Read-Only (Ask): {reason}",
                    category=f"shell_{kind}",
                    risk_level="high" if kind == "dangerous" else "medium",
                )
            # grey-zone command -> Ask!
            return _finish(PolicyDecision(
                "ask",
                reason=f"Спорная команда в режиме Read-Only (Ask): {reason}",
                category="shell_grey",
                approval_scope_key=scope_key or "cmd:grey",
                approval_scope_label=f"Разрешить команды типа «{scope_key or 'grey'}» в этом чате",
                risk_level="medium",
            ))
        if is_scoped_turbo:
            if kind == "dangerous":
                return _finish(PolicyDecision(
                    "ask",
                    reason=reason or "Потенциально опасная или системная команда",
                    category="shell_dangerous",
                    approval_scope_key=scope_key or "cmd:dangerous",
                    approval_scope_label=f"Разрешить категорию «{scope_key or 'system'}» в этом чате",
                    risk_level="high",
                ))
            # mutating & grey inside active scope perimeter -> Allow automatically!
            return PolicyDecision("allow", category=f"shell_{kind}")
        # m == "ask"
        return _finish(PolicyDecision(
            "ask",
            reason=reason or "Выполнение команды в терминале",
            category=f"shell_{kind}",
            approval_scope_key=scope_key or "cmd:shell",
            approval_scope_label=f"Разрешить команды «{scope_key or 'shell'}» в этом чате",
            risk_level="high" if kind == "dangerous" else "medium",
        ))

    # Fallback for any unknown future built-in tool
    if is_full_turbo:
        return PolicyDecision("allow", category="unknown_builtin")
    if m == "read-only-deny":
        return PolicyDecision("deny", reason=f"Неизвестный инструмент {tool_name} заблокирован в Read-Only (Deny).", category="unknown_builtin")
    return _finish(PolicyDecision(
        "ask",
        reason=f"Вызов инструмента {tool_name}",
        category="unknown_builtin",
        approval_scope_key=f"tool:{tool_name}",
        approval_scope_label=f"Разрешить {tool_name} в этом чате",
        risk_level="medium",
    ))
