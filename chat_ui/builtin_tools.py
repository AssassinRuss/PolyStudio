#!/usr/bin/env python3
"""Native Built-in Agent Tool Registry & Executor for PolyStudio.

Replaces legacy stdio MCP wrappers for core agent tools with a fast, in-process,
context-aware registry organized into 3 independently toggleable groups:
  - files    (6 tools): read_file, list_dir, grep_search, write_file, edit_file, compare_images
  - terminal (4 tools): run_command, verify_code, preview_html, capture_screen
  - web      (6 tools): web_search (+ topic=news), web_fetch, web_image_search,
                        web_view_image, web_download, web_api_request

Key properties:
  - Clean unprefixed tool names matching system prompts 1:1 (no fs__/shell__/web__).
  - Per-request execution context (chat_id, chat_dir, project_path) passed directly.
  - Unified per-chat SmartLoopGuard (LRU, shared across all built-in groups).
  - Parallel-safety classifier for concurrent execution of read-only / web batches.
  - Automatic detection of legacy built-in MCP entries in strata-qwen4-*.json.
"""
from __future__ import annotations

import collections
from pathlib import Path
import threading
import time
from typing import Any

HERE = Path(__file__).resolve().parent
import sys
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import coding_shell_mcp as _shell  # noqa: E402
from loop_guard import SmartLoopGuard  # noqa: E402
import websearch_mcp as _web  # noqa: E402
import workspace_fs_mcp as _fs  # noqa: E402

GROUP_ORDER = ("files", "terminal", "web")

# Special command-scoped built-in tool: NEVER included in normal chats; injected ONLY during `/grill-me`.
ASK_QUESTION_SCHEMA: dict[str, Any] = {
    "name": "ask_question",
    "description": (
        "Ask the user ONE structured multiple-choice design question during /grill-me and wait for their answer. "
        "Keep options concise (1-2 sentences each) and put your recommended option first prefixed with "
        "'(Рекомендуется) ' (or '(Recommended) ' in English). The UI automatically adds numbering and an 'Other' free-text field."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "questions": {
                "type": "array",
                "description": "List containing 1 question (ask one at a time).",
                "items": {
                    "type": "object",
                    "properties": {
                        "question": {
                            "type": "string",
                            "description": "Clear, concrete question to ask the user.",
                        },
                        "options": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "2 to 5 concise choices, unnumbered, without 'Other'. Put recommended option first.",
                        },
                        "is_multi_select": {
                            "type": "boolean",
                            "description": "Set true only if multiple choices can be selected together.",
                        },
                    },
                    "required": ["question", "options"],
                },
            },
        },
        "required": ["questions"],
    },
}

SPECIAL_TOOLS: dict[str, dict[str, Any]] = {
    "ask_question": ASK_QUESTION_SCHEMA,
}

GROUP_META: dict[str, dict[str, Any]] = {
    "files": {
        "id": "files",
        "label_ru": "Файлы и сравнение",
        "label_en": "Files & Compare",
        "desc_ru": "Чтение, поиск, точечное редактирование, запись файлов и визуальное сравнение изображений.",
        "desc_en": "Read, list, grep, surgical edit/write workspace files, and compare images side by side.",
        "default_modes": {"coding": True, "blender3d": True},
    },
    "terminal": {
        "id": "terminal",
        "label_ru": "Терминал и проверка",
        "label_en": "Terminal & Verification",
        "desc_ru": "PowerShell/cmd в папке проекта, проверка синтаксиса, headless HTML/WebGL превью и захват экрана.",
        "desc_en": "PowerShell/cmd in active workspace, syntax verification, headless HTML/WebGL preview, and screen capture.",
        "default_modes": {"coding": True, "blender3d": False},
    },
    "web": {
        "id": "web",
        "label_ru": "Интернет и веб",
        "label_en": "Web & Research",
        "desc_ru": "Поиск в сети и новостях, чтение страниц, поиск/просмотр картинок, безопасное скачивание и HTTP API.",
        "desc_en": "Web & news search, page reader, image search/view, safe file download, and HTTP API requests.",
        "default_modes": {"coding": True, "blender3d": True},
    },
}

# Read-only / stateless tools safe to execute concurrently within a multi-call batch
PARALLEL_SAFE_TOOLS = frozenset({
    "read_file",
    "list_dir",
    "grep_search",
    "compare_images",
    "verify_code",
    "web_search",
    "web_fetch",
    "web_image_search",
    "web_view_image",
    "web_api_request",
})

LEGACY_BUILTIN_SCRIPTS = frozenset({
    "workspace_fs_mcp.py",
    "coding_shell_mcp.py",
    "websearch_mcp.py",
})


def is_legacy_builtin_mcp(name: str, cfg: Any) -> bool:
    """True when an mcp_servers config entry points to one of PolyStudio's bundled legacy scripts."""
    if not isinstance(cfg, dict):
        return False
    args = cfg.get("args") or []
    if not isinstance(args, list):
        return False
    for a in args:
        s = str(a or "").replace("\\", "/").strip().lower()
        if any(s.endswith("/" + scr) or s == scr for scr in LEGACY_BUILTIN_SCRIPTS):
            return True
    return False


def _fs_schema_by_name() -> dict[str, dict[str, Any]]:
    return {t["name"]: t for t in _fs.TOOL_DEFS}


def _shell_schema_by_name() -> dict[str, dict[str, Any]]:
    return {t["name"]: t for t in _shell.TOOL_DEFS}


def _web_schema_by_name() -> dict[str, dict[str, Any]]:
    return {t["name"]: t for t in _web.TOOLS}


def _build_registry() -> tuple[dict[str, list[dict[str, Any]]], dict[str, tuple[str, Any, str]]]:
    """Build deterministic (group -> tool schemas) and (tool_name -> (group, handler, kind))."""
    fs_m = _fs_schema_by_name()
    sh_m = _shell_schema_by_name()
    wb_m = _web_schema_by_name()

    groups: dict[str, list[dict[str, Any]]] = {
        "files": [
            fs_m["read_file"],
            fs_m["list_dir"],
            fs_m["grep_search"],
            fs_m["write_file"],
            fs_m["edit_file"],
            sh_m["compare_images"],
        ],
        "terminal": [
            sh_m["run_command"],
            sh_m["verify_code"],
            sh_m["preview_html"],
            sh_m["capture_screen"],
        ],
        "web": [
            wb_m["web_search"],
            wb_m["web_fetch"],
            wb_m["web_image_search"],
            wb_m["web_view_image"],
            wb_m["web_download"],
            wb_m["web_api_request"],
        ],
    }

    handlers: dict[str, tuple[str, Any, str]] = {
        # tuple-returning handlers: (blocks, is_error)
        "read_file": ("files", _fs.tool_read_file, "tuple"),
        "list_dir": ("files", _fs.tool_list_dir, "tuple"),
        "grep_search": ("files", _fs.tool_grep_search, "tuple"),
        "write_file": ("files", _fs.tool_write_file, "tuple"),
        "edit_file": ("files", _fs.tool_edit_file, "tuple"),
        "compare_images": ("files", _shell.tool_compare_images, "tuple"),
        "run_command": ("terminal", _shell.tool_run_command, "tuple"),
        "verify_code": ("terminal", _shell.tool_verify_code, "tuple"),
        "preview_html": ("terminal", _shell.tool_preview_html, "tuple"),
        "capture_screen": ("terminal", _shell.tool_capture_screen, "tuple"),
        # dict-returning handlers: {"content": [...], "isError": bool}
        "web_search": ("web", _web._do_web_search, "dict"),
        "web_fetch": ("web", _web._do_web_fetch, "dict"),
        "web_image_search": ("web", _web._do_web_image_search, "dict"),
        "web_view_image": ("web", _web._do_web_view_image, "dict"),
        "web_download": ("web", _web._do_web_download, "dict"),
        "web_api_request": ("web", _web._do_web_api_request, "dict"),
    }
    return groups, handlers


def default_groups_for_mode(mode: str | None) -> list[str]:
    m = str(mode or "coding").strip().lower()
    if m not in ("coding", "blender3d"):
        m = "coding"
    return [g for g in GROUP_ORDER if GROUP_META[g]["default_modes"].get(m, True)]


class BuiltinToolHub:
    """In-process native executor for PolyStudio's built-in agent tools."""

    def __init__(self, settings: dict[str, Any] | None = None, media_dir: Path | None = None) -> None:
        self.groups, self.handlers = _build_registry()
        self.media_dir = media_dir
        self.settings = {
            "timeout_s": 90.0,
            "max_result_chars": 24000,
            "max_rounds": 200,
            "image_results": True,
            **(settings or {}),
        }
        self._guard_lock = threading.Lock()
        self._guards: collections.OrderedDict[str, SmartLoopGuard] = collections.OrderedDict()
        self._max_guards = 32

    def _guard_for_chat(self, chat_id: str) -> SmartLoopGuard:
        key = str(chat_id or "_global").strip() or "_global"
        with self._guard_lock:
            g = self._guards.get(key)
            if g is None:
                g = SmartLoopGuard(notice_at=3, warn_at=4, break_at=5)
                self._guards[key] = g
                while len(self._guards) > self._max_guards:
                    self._guards.popitem(last=False)
            else:
                self._guards.move_to_end(key)
            return g

    def reset_guard(self, chat_id: str) -> None:
        key = str(chat_id or "_global").strip() or "_global"
        with self._guard_lock:
            self._guards.pop(key, None)

    def has_tool(self, name: str) -> bool:
        return name in self.handlers or name in SPECIAL_TOOLS

    def group_of(self, name: str) -> str | None:
        if name in SPECIAL_TOOLS:
            return "interactive"
        entry = self.handlers.get(name)
        return entry[0] if entry else None

    @staticmethod
    def is_parallel_safe(name: str) -> bool:
        return name in PARALLEL_SAFE_TOOLS

    def normalize_groups(self, groups: list[str] | tuple[str, ...] | None, fallback_mode: str = "coding") -> list[str]:
        if groups is None:
            return default_groups_for_mode(fallback_mode)
        wanted = {str(g).strip().lower() for g in groups if str(g).strip()}
        return [g for g in GROUP_ORDER if g in wanted]

    def template_tools(
        self,
        groups: list[str] | tuple[str, ...] | None = None,
        exclude: set[str] | tuple[str, ...] = (),
        extra_tools: list[str] | tuple[str, ...] | set[str] = (),
    ) -> list[dict[str, Any]]:
        active_groups = self.normalize_groups(groups) if groups is not None else list(GROUP_ORDER)
        excl = set(exclude or ())
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for g in active_groups:
            for t in self.groups.get(g, ()):
                if t["name"] in excl or t["name"] in seen:
                    continue
                seen.add(t["name"])
                schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {}
                out.append({
                    "name": t["name"],
                    "description": str(t.get("description") or ""),
                    "parameters": schema or {"type": "object", "properties": {}},
                })
        for ename in (extra_tools or ()):
            t = SPECIAL_TOOLS.get(str(ename or "").strip())
            if t is None or t["name"] in excl or t["name"] in seen:
                continue
            seen.add(t["name"])
            schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {}
            out.append({
                "name": t["name"],
                "description": str(t.get("description") or ""),
                "parameters": schema or {"type": "object", "properties": {}},
            })
        return out

    def status(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for g in GROUP_ORDER:
            meta = GROUP_META[g]
            tools = self.groups.get(g, ())
            out.append({
                "id": g,
                "label_ru": meta["label_ru"],
                "label_en": meta["label_en"],
                "desc_ru": meta["desc_ru"],
                "desc_en": meta["desc_en"],
                "default_modes": dict(meta["default_modes"]),
                "tools": [
                    {
                        "name": t["name"],
                        "tool": t["name"],
                        "description": str(t.get("description") or "")[:300],
                        "parallel_safe": t["name"] in PARALLEL_SAFE_TOOLS,
                    }
                    for t in tools
                ],
            })
        return out

    def call(
        self,
        name: str,
        arguments: dict[str, Any],
        tool_ctx: dict[str, Any] | None = None,
        cancel: threading.Event | None = None,
        *,
        policy_approved: bool = False,
    ) -> dict[str, Any]:
        """Execute one built-in tool -> dict matching serve.mcp.McpHub.call() contract."""
        from serve import mcp as _mcp  # lazy import to avoid circular dependency

        t0 = time.monotonic()
        entry = self.handlers.get(name)
        if entry is None:
            return {
                "server": None,
                "tool": name,
                "ok": False,
                "text": f"error: there is no built-in tool named {name!r}",
                "chars": 0,
                "truncated": False,
                "ms": 0,
            }

        group, fn, kind = entry
        if cancel is not None and cancel.is_set():
            raise _mcp.McpCancelled("stopped")

        # Strip any model-supplied internal `_` keys so model cannot spoof _project_path/_chat_dir/_policy_approved
        call_args = (
            {k: v for k, v in arguments.items() if not str(k).startswith("_")}
            if isinstance(arguments, dict)
            else {}
        )
        ctx = tool_ctx if isinstance(tool_ctx, dict) else {}
        chat_id = str(ctx.get("chat_id") or "").strip()
        if chat_id:
            call_args["_chat_id"] = chat_id
        if ctx.get("chat_dir"):
            call_args["_chat_dir"] = str(ctx["chat_dir"])
        if ctx.get("project_path"):
            call_args["_project_path"] = str(ctx["project_path"])
        if policy_approved:
            call_args["_policy_approved"] = True

        try:
            if kind == "tuple":
                blocks, is_err = fn(call_args)
            else:
                res_d = fn(call_args)
                blocks = list(res_d.get("content") or [])
                is_err = bool(res_d.get("isError"))
        except Exception as exc:
            blocks = [{"type": "text", "text": f"Error: {exc}"}]
            is_err = True

        # Unified per-chat SmartLoopGuard (synchronized per guard)
        guard = self._guard_for_chat(chat_id)
        with self._guard_lock:
            blocks, is_err = guard.observe(name, arguments if isinstance(arguments, dict) else {}, blocks, is_err)

        mcp_res = {"content": blocks, "isError": is_err}
        text = _mcp.result_text(mcp_res)
        ok = not is_err
        out: dict[str, Any] = {"server": group, "tool": name, "builtin": True}

        if ok and self.settings.get("image_results") and self.media_dir is not None:
            try:
                images = _mcp.cache_images(mcp_res, self.media_dir)
            except OSError:
                images = []
            if images:
                out["images"] = images

        if not ok and not text.lower().startswith("error:"):
            text = "error: " + (text or "the tool reported an error")

        cap = int(self.settings.get("max_result_chars") or 24000)
        full = len(text)
        if cap > 0 and full > cap:
            text = text[:cap] + (
                f"\n\n[... truncated: the tool returned {full:,} characters; only the first {cap:,} are shown]"
            )
        if ok and out.get("images"):
            text = text.replace(": not shown to the model]", ": image attached]")
            out["model_content"] = [
                {"type": "text", "text": text}
            ] + [
                {"type": "image", "source": str(Path(self.media_dir) / im["url"].split("/")[-1])}
                for im in out["images"]
            ]

        out.update(
            ok=ok,
            text=text,
            chars=full,
            truncated=(cap > 0 and full > cap),
            ms=int((time.monotonic() - t0) * 1000),
        )
        return out
