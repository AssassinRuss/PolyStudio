"""Background agent task tracking, PID liveness, kill/clear, and active chat pointer."""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

from .config import HERE, _chat_dir


def _is_pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == 259  # STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


_TASKS_STATE_FILE = HERE / ".tasks_state.json"
_ACTIVE_CHAT_FILE = HERE / ".active_chat_id"
_TASKS_LOCK = threading.Lock()
_TERM_PIDS_LOCK = threading.Lock()
_TERM_ACTIVE_PIDS: set[int] = set()


def _set_active_chat_id(chat_id: str | None, model: str | None = None) -> None:
    cid = str(chat_id or "").strip()
    if not cid:
        return
    try:
        cdir = _chat_dir(cid, model)
        tmp = _ACTIVE_CHAT_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"chat_id": cid, "chat_dir": str(cdir), "ts": time.time()}), encoding="utf-8")
        tmp.replace(_ACTIVE_CHAT_FILE)
    except Exception:
        pass


def _ensure_task_summary(it: dict) -> bool:
    if it.get("summary"):
        return False
    try:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import coding_shell_mcp as _csm  # noqa: E402
        it["summary"] = _csm.auto_task_summary(str(it.get("command") or ""))
    except Exception:
        cmd = str(it.get("command") or "").strip().splitlines()[0] if it.get("command") else "Shell command"
        it["summary"] = cmd[:45]
    return True


def _migrate_legacy_tasks_for_chat(cid: str, target_file: Path) -> list[dict]:
    """One-time migration of legacy .tasks_state.json entries belonging to this chat into <chat_dir>/tasks.json."""
    if not cid or not _TASKS_STATE_FILE.is_file():
        return []
    try:
        legacy = json.loads(_TASKS_STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(legacy, list):
            return []
    except Exception:
        return []
    matched: list[dict] = []
    remaining: list[dict] = []
    for it in legacy:
        if isinstance(it, dict) and str(it.get("chat_id") or "") == cid:
            if str(it.get("source") or "agent") != "terminal":
                _ensure_task_summary(it)
                matched.append(it)
        else:
            remaining.append(it)
    if not matched:
        return []
    try:
        existing: list[dict] = []
        if target_file.is_file():
            raw = json.loads(target_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                existing = raw
        seen_ids = {str(x.get("id") or "") for x in existing if isinstance(x, dict)}
        merged = existing + [x for x in matched if str(x.get("id") or "") not in seen_ids]
        merged.sort(key=lambda x: float(x.get("started_at") or 0), reverse=True)
        target_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = target_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged[:200], ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(target_file)
        # Update legacy file so migrated items are not re-imported
        if remaining:
            ltmp = _TASKS_STATE_FILE.with_suffix(".tmp")
            ltmp.write_text(json.dumps(remaining[:200], ensure_ascii=False, indent=1), encoding="utf-8")
            ltmp.replace(_TASKS_STATE_FILE)
        else:
            _TASKS_STATE_FILE.unlink(missing_ok=True)
        return merged[:200]
    except Exception:
        return matched


def _list_bg_tasks(chat_id: str | None = None) -> list[dict]:
    cid = str(chat_id or "").strip()
    if not cid:
        return []
    target_file = _chat_dir(cid) / "tasks.json"
    with _TASKS_LOCK:
        items: list[dict] = []
        if _TASKS_STATE_FILE.is_file():
            _migrate_legacy_tasks_for_chat(cid, target_file)
        if not target_file.is_file():
            return []
        try:
            raw = json.loads(target_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                items = [it for it in raw if isinstance(it, dict) and str(it.get("source") or "agent") != "terminal"]
        except Exception:
            return []
        changed = False
        now = time.time()
        for it in items:
            if _ensure_task_summary(it):
                changed = True
            if it.get("status") == "running":
                pid = int(it.get("pid") or 0)
                if not _is_pid_alive(pid):
                    it["status"] = "done"
                    it["ended_at"] = it.get("ended_at") or now
                    changed = True
                else:
                    it["elapsed_s"] = round(max(0.0, now - float(it.get("started_at") or now)), 1)
        if changed:
            try:
                tmp = target_file.with_suffix(".tmp")
                tmp.write_text(json.dumps(items[:200], ensure_ascii=False, indent=1), encoding="utf-8")
                tmp.replace(target_file)
            except Exception:
                pass
        return items[:200]


def _kill_bg_task(task_id: str | None = None, kill_all: bool = False, chat_id: str | None = None, kill_terminal: bool = False) -> dict:
    killed: list[str] = []
    if kill_terminal:
        with _TERM_PIDS_LOCK:
            pids = list(_TERM_ACTIVE_PIDS)
        for pid in pids:
            if pid > 0:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(pid)],
                        capture_output=True,
                        timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    killed.append(f"term:{pid}")
                except Exception:
                    pass
        if not task_id and not kill_all:
            return {"ok": True, "killed": killed}
    cid = str(chat_id or "").strip()
    if not cid:
        return {"ok": True, "killed": killed}
    target_file = _chat_dir(cid) / "tasks.json"
    with _TASKS_LOCK:
        if not target_file.is_file():
            return {"ok": True, "killed": killed}
        try:
            items = json.loads(target_file.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                items = []
        except Exception:
            items = []
        now = time.time()
        for it in items:
            if not isinstance(it, dict):
                continue
            if it.get("status") != "running":
                continue
            if not kill_all and it.get("id") != task_id:
                continue
            pid = int(it.get("pid") or 0)
            if pid > 0:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(pid)],
                        capture_output=True,
                        timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except Exception:
                    pass
            it["status"] = "killed"
            it["ended_at"] = now
            it["duration_s"] = round(max(0.0, now - float(it.get("started_at") or now)), 2)
            killed.append(str(it.get("id") or ""))
        try:
            tmp = target_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(items[:200], ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(target_file)
        except Exception:
            pass
    return {"ok": True, "killed": killed}


def _clear_bg_tasks(chat_id: str | None = None) -> dict:
    cid = str(chat_id or "").strip()
    if not cid:
        return {"ok": True, "remaining": 0}
    target_file = _chat_dir(cid) / "tasks.json"
    with _TASKS_LOCK:
        if not target_file.is_file():
            return {"ok": True, "remaining": 0}
        try:
            items = json.loads(target_file.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                items = []
        except Exception:
            items = []
        kept = [it for it in items if isinstance(it, dict) and it.get("status") == "running" and _is_pid_alive(int(it.get("pid") or 0))]
        try:
            tmp = target_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(kept[:200], ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(target_file)
        except Exception:
            pass
    return {"ok": True, "remaining": len(kept)}
