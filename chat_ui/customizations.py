#!/usr/bin/env python3
"""Modular Markdown Prompts, Global/Project Rules, and Skills Manager for PolyStudio.

Architecture (strict KV-cache-safe deterministic prefix ordering):
  1. App base prompt modules (`chat_ui/prompts/*.md`):
       core.md -> role_coding.md | role_blender.md -> active tools_*.md modules
  2. Global user rules (`chats/rules/*.md`, sorted alphabetically, preserved across updates)
  3. Project rules (for active project path):
       - `<project>/.polystudio/rules/*.md` (and legacy `.polystrata/rules/*.md`, enabled by default, toggleable)
       - `<project>/AGENTS.md` & `<project>/GEMINI.md` (detected automatically, opt-in by default)
  4. Skills catalog (`chats/skills/<name>/SKILL.md` + `<project>/.polystudio/skills/<name>/SKILL.md`):
       - Compact index only (name + path + 1-line description), capped to protect local 35B context.
  5. Dynamic tail (ALWAYS last so static prefix stays 100% cache-hot across turns & chats):
       - Current date (YYYY-MM-DD, no clock/seconds) + OS
       - Active Project / Workspace root / Chat scratch dir (ONLY when tools are active and preset != none)
       - Per-chat optional addendum (`chat_addendum`)
"""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import re
import shutil
from typing import Any

HERE = Path(__file__).resolve().parent
POLY_ROOT = HERE.parent
PROMPTS_DIR = HERE / "prompts"
CHATS_ROOT = POLY_ROOT / "chats"
GLOBAL_RULES_DIR = CHATS_ROOT / "rules"
GLOBAL_SKILLS_DIR = CHATS_ROOT / "skills"
STATE_FILE = CHATS_ROOT / "customizations.json"

SKILLS_CATALOG_CHAR_BUDGET = 16000  # ~4,200 Qwen4 tokens cap (fits comfortably inside 20K tools/skills budget & 65K+ ctx)
RULE_SINGLE_CHAR_CAP = 16000        # ~4,000 tok per single rule file (line-boundary cap)
RULES_AGGREGATE_CHAR_BUDGET = 32000 # ~8,000 tok aggregate inline rules budget; excess demoted to path pointers

BASE_PROMPT_META: list[dict[str, str]] = [
    {"id": "core", "file": "core.md", "label_ru": "Базовое ядро (дисциплина и контекст)", "label_en": "Core discipline & context"},
    {"id": "role_coding", "file": "role_coding.md", "label_ru": "Роль: Coding", "label_en": "Role: Coding"},
    {"id": "role_blender", "file": "role_blender.md", "label_ru": "Роль: Blender 3D", "label_en": "Role: Blender 3D"},
    {"id": "tools_files", "file": "tools_files.md", "label_ru": "Модуль: Файлы", "label_en": "Module: Files"},
    {"id": "tools_terminal", "file": "tools_terminal.md", "label_ru": "Модуль: Терминал", "label_en": "Module: Terminal"},
    {"id": "tools_web", "file": "tools_web.md", "label_ru": "Модуль: Веб", "label_en": "Module: Web"},
    {"id": "tools_blender", "file": "tools_blender.md", "label_ru": "Модуль: Blender MCP", "label_en": "Module: Blender MCP"},
]

_DEFAULT_STATE: dict[str, Any] = {
    "version": 1,
    "disabled_global_rules": [],
    "disabled_project_rules": {},      # project_key -> [rel_or_name]
    "disabled_chat_rules": {},         # chat_dir_key -> [rel_or_name]
    "enabled_project_std_files": {},   # project_key -> ["AGENTS.md", "GEMINI.md"] (opt-in!)
    "disabled_skills": [],             # skill key ("global:<name>", "proj:<proj_key>:<name>", "chat:<chat_key>:<name>")
}


def is_draft_name(name: str) -> bool:
    """True when a rule file or skill folder ends with `_draft` (excluded from active prompts & / menu)."""
    s = str(name or "").strip()
    if s.lower().endswith(".md"):
        s = s[:-3].strip()
    return s.lower().endswith("_draft")


def _norm_key(p: str | Path) -> str:
    try:
        return str(Path(p).resolve()).lower()
    except Exception:
        return str(p).strip().lower()


_LATIN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _validate_latin_slug(name: str) -> str:
    raw = str(name or "").strip()
    if raw.lower().endswith(".md"):
        raw = raw[:-3].strip()
    if not raw or not _LATIN_NAME_RE.fullmatch(raw) or raw in (".", "..") or ".." in raw:
        raise ValueError(
            "Name must contain only Latin letters, digits, '-' or '_' (no Cyrillic or spaces, e.g. my_rule or win-debug)."
        )
    return raw


def _read_text(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    """Lightweight YAML frontmatter parser supporting single-line and multi-line (> / >- / | / |-) values."""
    txt = raw.lstrip("\ufeff")
    if not txt.startswith("---"):
        return {}, txt.strip()
    lines = txt.splitlines()
    end_idx = None
    for i in range(1, min(len(lines), 60)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return {}, txt.strip()
    meta: dict[str, str] = {}
    i = 1
    while i < end_idx:
        ln = lines[i]
        if ":" not in ln or ln.startswith((" ", "\t")):
            i += 1
            continue
        k, v = ln.split(":", 1)
        k = k.strip().lower()
        v = v.strip()
        if v in (">", ">-", "|", "|-"):
            fold = v.startswith(">")
            block_lines: list[str] = []
            i += 1
            while i < end_idx and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
                block_lines.append(lines[i].strip())
                i += 1
            joined = (" ".join(x for x in block_lines if x) if fold else "\n".join(block_lines)).strip()
            if k and joined:
                meta[k] = joined
            continue
        v = v.strip('"').strip("'")
        if k and v:
            meta[k] = v
        i += 1
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def _cap_rule_text(body: str, path: str, max_chars: int = RULE_SINGLE_CHAR_CAP) -> str:
    if len(body) <= max_chars:
        return body
    cut = body[:max_chars]
    nl = cut.rfind("\n")
    if nl > max_chars // 2:
        cut = cut[:nl]
    return cut.rstrip() + f"\n\n[Rule truncated at {len(cut)} chars; read full file via read_file: {path}]"


def _first_summary_line(body: str, max_len: int = 160) -> str:
    for ln in body.splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or s.startswith("```") or s.startswith("---"):
            continue
        s = re.sub(r"\s+", " ", s)
        return (s[: max_len - 1] + "…") if len(s) > max_len else s
    return ""


def load_state() -> dict[str, Any]:
    CHATS_ROOT.mkdir(parents=True, exist_ok=True)
    st = {
        "version": 1,
        "disabled_global_rules": [],
        "disabled_project_rules": {},
        "disabled_chat_rules": {},
        "enabled_project_std_files": {},
        "disabled_skills": [],
    }
    if STATE_FILE.is_file():
        try:
            raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if isinstance(raw.get("disabled_global_rules"), list):
                    st["disabled_global_rules"] = [str(x) for x in raw["disabled_global_rules"]]
                if isinstance(raw.get("disabled_project_rules"), dict):
                    st["disabled_project_rules"] = {
                        str(k): [str(x) for x in v]
                        for k, v in raw["disabled_project_rules"].items()
                        if isinstance(v, list)
                    }
                if isinstance(raw.get("disabled_chat_rules"), dict):
                    st["disabled_chat_rules"] = {
                        str(k): [str(x) for x in v]
                        for k, v in raw["disabled_chat_rules"].items()
                        if isinstance(v, list)
                    }
                if isinstance(raw.get("enabled_project_std_files"), dict):
                    st["enabled_project_std_files"] = {
                        str(k): [str(x) for x in v]
                        for k, v in raw["enabled_project_std_files"].items()
                        if isinstance(v, list)
                    }
                if isinstance(raw.get("disabled_skills"), list):
                    st["disabled_skills"] = [str(x) for x in raw["disabled_skills"]]
        except Exception:
            pass
    return st


def save_state(st: dict[str, Any]) -> None:
    CHATS_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE_FILE)


def list_base_prompts() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for meta in BASE_PROMPT_META:
        fp = PROMPTS_DIR / meta["file"]
        txt = _read_text(fp) if fp.is_file() else ""
        out.append({
            **meta,
            "path": str(fp),
            "exists": fp.is_file(),
            "chars": len(txt),
            "text": txt,
        })
    return out


def list_global_rules(st: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    state = st if st is not None else load_state()
    disabled = {x.lower() for x in state.get("disabled_global_rules", [])}
    GLOBAL_RULES_DIR.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    for fp in sorted(GLOBAL_RULES_DIR.glob("*.md"), key=lambda p: p.name.lower()):
        if not fp.is_file():
            continue
        raw = _read_text(fp)
        fm, body = _parse_frontmatter(raw)
        key = fp.name.lower()
        draft = is_draft_name(fp.name)
        items.append({
            "id": f"rule_global:{fp.name}",
            "scope": "global",
            "name": fp.name,
            "title": fm.get("title") or fm.get("name") or fp.stem,
            "description": fm.get("description") or _first_summary_line(body, 140),
            "path": str(fp),
            "enabled": (not draft) and (key not in disabled),
            "is_draft": draft,
            "chars": len(body),
            "text": body,
            "deletable": True,
        })
    return items


def list_project_rules(project_path: str | None, st: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if not project_path or not str(project_path).strip():
        return []
    pdir = Path(str(project_path).strip())
    if not pdir.is_dir():
        return []
    state = st if st is not None else load_state()
    pkey = _norm_key(pdir)
    dis_rules = {x.lower() for x in state.get("disabled_project_rules", {}).get(pkey, [])}
    en_std = {x.lower() for x in state.get("enabled_project_std_files", {}).get(pkey, [])}

    items: list[dict[str, Any]] = []
    # 1. Native .polystudio/rules/*.md (plus legacy .polystrata/rules/*.md for backward compatibility)
    seen_rule_names: set[str] = set()
    for folder_name in (".polystudio", ".polystrata"):
        poly_rules_dir = pdir / folder_name / "rules"
        if not poly_rules_dir.is_dir():
            continue
        for fp in sorted(poly_rules_dir.glob("*.md"), key=lambda p: p.name.lower()):
            if not fp.is_file():
                continue
            fn_low = fp.name.lower()
            if fn_low in seen_rule_names:
                continue
            seen_rule_names.add(fn_low)
            raw = _read_text(fp)
            fm, body = _parse_frontmatter(raw)
            draft = is_draft_name(fp.name)
            items.append({
                "id": f"rule_proj:{fp.name}",
                "scope": "project",
                "kind": "polystudio_rule",
                "name": fp.name,
                "title": fm.get("title") or fm.get("name") or fp.stem,
                "description": fm.get("description") or _first_summary_line(body, 140),
                "path": str(fp),
                "enabled": (not draft) and (fn_low not in dis_rules),
                "is_draft": draft,
                "chars": len(body),
                "text": body,
                "deletable": True,
            })

    # 2. Standard AGENTS.md / GEMINI.md at project root (opt-in by default so upstream AGENTS.md isn't injected blindly!)
    for std_name in ("AGENTS.md", "GEMINI.md"):
        fp = pdir / std_name
        if not fp.is_file():
            continue
        raw = _read_text(fp)
        fm, body = _parse_frontmatter(raw)
        items.append({
            "id": f"rule_std:{std_name}",
            "scope": "project_std",
            "kind": "std_file",
            "name": std_name,
            "title": std_name,
            "description": fm.get("description") or _first_summary_line(body, 140),
            "path": str(fp),
            "enabled": std_name.lower() in en_std,
            "is_draft": False,
            "chars": len(body),
            "text": body,
            "deletable": False,
        })
    return items


def list_chat_rules(chat_dir: str | None, st: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """List per-chat rules stored inside `<chat_dir>/rules/*.md` (strictly scoped to one chat)."""
    if not chat_dir or not str(chat_dir).strip():
        return []
    cdir = Path(str(chat_dir).strip())
    rdir = cdir / "rules"
    if not rdir.is_dir():
        return []
    state = st if st is not None else load_state()
    ckey = _norm_key(cdir)
    dis_rules = {x.lower() for x in state.get("disabled_chat_rules", {}).get(ckey, [])}
    items: list[dict[str, Any]] = []
    for fp in sorted(rdir.glob("*.md"), key=lambda p: p.name.lower()):
        if not fp.is_file():
            continue
        raw = _read_text(fp)
        fm, body = _parse_frontmatter(raw)
        draft = is_draft_name(fp.name)
        items.append({
            "id": f"rule_chat:{fp.name}",
            "scope": "chat",
            "kind": "chat_rule",
            "name": fp.name,
            "title": fm.get("title") or fm.get("name") or fp.stem,
            "description": fm.get("description") or _first_summary_line(body, 140),
            "path": str(fp),
            "enabled": (not draft) and (fp.name.lower() not in dis_rules),
            "is_draft": draft,
            "chars": len(body),
            "text": body,
            "deletable": True,
        })
    return items


def list_skills(
    project_path: str | None = None,
    st: dict[str, Any] | None = None,
    chat_dir: str | None = None,
) -> list[dict[str, Any]]:
    state = st if st is not None else load_state()
    disabled = {x.lower() for x in state.get("disabled_skills", [])}
    items: list[dict[str, Any]] = []

    def _scan(root: Path, scope: str, prefix: str) -> None:
        if not root.is_dir():
            return
        for sub in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if not sub.is_dir():
                continue
            sf = sub / "SKILL.md"
            if not sf.is_file():
                continue
            raw = _read_text(sf)
            fm, body = _parse_frontmatter(raw)
            name = fm.get("name") or sub.name
            desc = fm.get("description") or _first_summary_line(body, 160) or "Custom skill instructions."
            key = f"{prefix}:{sub.name}".lower()
            draft = is_draft_name(sub.name)
            scope_note = " [this chat only]" if scope == "chat" else ""
            entry_line = f"- {name}{scope_note} ({sf}): {desc}"
            items.append({
                "id": f"skill:{key}",
                "key": key,
                "scope": scope,
                "folder": sub.name,
                "name": name,
                "description": desc,
                "path": str(sf),
                "enabled": (not draft) and (key not in disabled),
                "is_draft": draft,
                "catalog_line": entry_line,
                "catalog_chars": len(entry_line),
                "body_chars": len(body),
                "deletable": True,
            })

    GLOBAL_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    _scan(GLOBAL_SKILLS_DIR, "global", "global")
    if project_path and str(project_path).strip():
        pdir = Path(str(project_path).strip())
        if pdir.is_dir():
            _scan(pdir / ".polystudio" / "skills", "project", f"proj:{_norm_key(pdir)}")
            _scan(pdir / ".polystrata" / "skills", "project", f"proj:{_norm_key(pdir)}")
    if chat_dir and str(chat_dir).strip():
        cdir = Path(str(chat_dir).strip())
        if cdir.is_dir():
            _scan(cdir / "skills", "chat", f"chat:{_norm_key(cdir)}")
    return items


def assemble_system_prompt(
    *,
    preset: str = "auto",
    engine_mode: str = "coding",
    builtin_groups: list[str] | tuple[str, ...] = ("files", "terminal", "web"),
    mcp_servers: list[str] | tuple[str, ...] = (),
    project_name: str = "",
    project_path: str = "",
    chat_dir: str = "",
    chat_addendum: str = "",
) -> dict[str, Any]:
    """Assemble the complete, KV-cache-ordered system prompt and structured part breakdown."""
    st = load_state()
    eff_preset = str(preset or "auto").strip().lower()
    mode = str(engine_mode or "coding").strip().lower()
    if eff_preset == "auto":
        eff_preset = "blender" if mode == "blender3d" else "coding"

    b_set = {str(g).strip().lower() for g in (builtin_groups or ()) if str(g).strip()}
    m_set = {str(s).strip().lower() for s in (mcp_servers or ()) if str(s).strip()}
    addendum = str(chat_addendum or "").strip()

    parts: list[dict[str, Any]] = []

    # Honest "none" preset: zero base prompt, zero hidden scratch injection; optional chat_addendum only if typed!
    if eff_preset == "none":
        if addendum:
            parts.append({
                "id": "chat_addendum",
                "category": "system_base",
                "label": "Chat custom prompt",
                "path": "",
                "text": addendum,
                "chars": len(addendum),
            })
        return {
            "effective_preset": "none",
            "system_prompt": addendum,
            "parts": parts,
            "skills_truncated": False,
        }

    # 1. Base prompt modules (deterministic order, cleanly grouped into XML sections)
    base_map = {m["id"]: m for m in list_base_prompts()}
    role_id = "role_blender" if eff_preset == "blender" else "role_coding"
    tool_ids: list[str] = []
    if "files" in b_set:
        tool_ids.append("tools_files")
    if "terminal" in b_set:
        tool_ids.append("tools_terminal")
    if "web" in b_set:
        tool_ids.append("tools_web")
    if "blender" in m_set:
        tool_ids.append("tools_blender")

    role_m = base_map.get(role_id)
    if role_m and role_m.get("text"):
        parts.append({
            "id": f"base:{role_id}",
            "category": "system_base",
            "section": "identity",
            "label": role_m["file"],
            "path": role_m["path"],
            "text": role_m["text"],
            "chars": len(role_m["text"]),
        })

    for tid in tool_ids:
        tm = base_map.get(tid)
        if tm and tm.get("text"):
            parts.append({
                "id": f"base:{tid}",
                "category": "system_base",
                "section": "tools_guidance",
                "label": tm["file"],
                "path": tm["path"],
                "text": tm["text"],
                "chars": len(tm["text"]),
            })

    core_m = base_map.get("core")
    if core_m and core_m.get("text"):
        parts.append({
            "id": "base:core",
            "category": "system_base",
            "section": "guidelines",
            "label": core_m["file"],
            "path": core_m["path"],
            "text": core_m["text"],
            "chars": len(core_m["text"]),
        })

    # 2 & 3. Global & Project rules (deduplicated by resolved path, excluding *_draft files)
    seen_rule_paths: set[str] = set()
    rules_chars_used = 0
    rules_demoted = False
    ordered_rules = [
        r for r in list_global_rules(st) if r["enabled"] and not r.get("is_draft") and r["text"]
    ] + [
        r for r in list_project_rules(project_path, st) if r["enabled"] and not r.get("is_draft") and r["text"]
    ]
    for r in ordered_rules:
        rkey = _norm_key(r["path"])
        if rkey in seen_rule_paths:
            continue
        seen_rule_paths.add(rkey)
        capped = _cap_rule_text(r["text"], r["path"])
        if rules_chars_used + len(capped) <= RULES_AGGREGATE_CHAR_BUDGET:
            wrapped = f"<rule name=\"{r['name']}\" scope=\"{r['scope']}\">\n{capped}\n</rule>"
            rules_chars_used += len(capped)
        else:
            rules_demoted = True
            desc_hint = f" ({r['description']})" if r.get("description") else ""
            wrapped = (
                f"<rule name=\"{r['name']}\" scope=\"{r['scope']}\" mode=\"pointer\" path=\"{r['path']}\">"
                f"Read via read_file when relevant{desc_hint}.</rule>"
            )
        parts.append({
            "id": r["id"],
            "category": "rules",
            "section": "user_rules",
            "label": r["name"],
            "path": r["path"],
            "text": wrapped,
            "chars": len(wrapped),
        })

    # 4. Global & Project Skills catalog (static KV-cache-hot prefix; excludes *_draft & chat-only skills)
    skills_truncated = False
    all_skills_loaded = list_skills(project_path, st, chat_dir=chat_dir) if "files" in b_set else []
    if "files" in b_set:
        active_shared_skills = [
            s for s in all_skills_loaded if s["enabled"] and not s.get("is_draft") and s.get("scope") != "chat"
        ]
        if active_shared_skills:
            header = (
                "If a skill below matches the user's task, read its SKILL.md via `read_file` "
                "using the exact path before proceeding:\n"
            )
            used = len(header)
            lines: list[str] = []
            for sk in active_shared_skills:
                ln = sk["catalog_line"]
                if used + len(ln) + 1 > SKILLS_CATALOG_CHAR_BUDGET:
                    skills_truncated = True
                    break
                lines.append(ln)
                used += len(ln) + 1
            if lines:
                cat_txt = header + "\n".join(lines)
                parts.append({
                    "id": "skills_catalog",
                    "category": "skills",
                    "section": "skills",
                    "label": f"Skills ({len(lines)})",
                    "path": str(GLOBAL_SKILLS_DIR),
                    "text": cat_txt,
                    "chars": len(cat_txt),
                })

    # 5. Dynamic tail (ALWAYS LAST to preserve 99%+ KV-cache hit across turns & chats!)
    env_lines = [
        f"Current date: {date.today().isoformat()}",
        "OS: Windows",
    ]
    has_fs_or_shell = bool(b_set & {"files", "terminal"})
    proj_p = str(project_path or "").strip()
    proj_n = str(project_name or "").strip()
    cdir = str(chat_dir or "").strip()
    scratch = f"{cdir}\\scratch" if cdir else ""

    if has_fs_or_shell:
        if proj_p:
            env_lines.append(f"Active project: {proj_n or Path(proj_p).name}")
            env_lines.append(f"Workspace root: {proj_p}")
        if scratch:
            env_lines.append(f"Chat scratch directory: {scratch}")
        if proj_p and scratch:
            env_lines.append(
                "Save deliverables and project files inside the workspace root unless the user specifies another path; "
                "place one-off helper scripts, throwaway tests, and temporary dumps in the chat scratch directory."
            )
        elif proj_p:
            env_lines.append(
                "Default to reading and writing project files inside the workspace root unless the user specifies another path."
            )
        elif scratch:
            env_lines.append(
                "Place one-off helper scripts, throwaway tests, and temporary dumps in the chat scratch directory unless the user specifies another path."
            )
    tail_txt = "\n".join(env_lines)
    parts.append({
        "id": "env_tail",
        "category": "system_base",
        "section": "environment",
        "label": "Environment & Workspace",
        "path": "",
        "text": tail_txt,
        "chars": len(tail_txt),
    })

    # 5b. Per-chat Rules & Skills (STRICTLY in dynamic tail so other chats keep 99%+ KV-cache hit!)
    chat_only_rules = [
        r for r in list_chat_rules(cdir, st) if r["enabled"] and not r.get("is_draft") and r["text"]
    ] if cdir else []
    for r in chat_only_rules:
        rkey = _norm_key(r["path"])
        if rkey in seen_rule_paths:
            continue
        seen_rule_paths.add(rkey)
        capped = _cap_rule_text(r["text"], r["path"])
        if rules_chars_used + len(capped) <= RULES_AGGREGATE_CHAR_BUDGET:
            wrapped = f"<rule name=\"{r['name']}\" scope=\"this_chat_only\">\n{capped}\n</rule>"
            rules_chars_used += len(capped)
        else:
            rules_demoted = True
            desc_hint = f" ({r['description']})" if r.get("description") else ""
            wrapped = (
                f"<rule name=\"{r['name']}\" scope=\"this_chat_only\" mode=\"pointer\" path=\"{r['path']}\">"
                f"Chat-only rule (applies ONLY to this chat). Read via read_file when relevant{desc_hint}.</rule>"
            )
        parts.append({
            "id": r["id"],
            "category": "rules",
            "section": "chat_instructions",
            "label": f"{r['name']} (this chat)",
            "path": r["path"],
            "text": wrapped,
            "chars": len(wrapped),
        })

    if "files" in b_set and cdir:
        active_chat_skills = [
            s for s in all_skills_loaded if s["enabled"] and not s.get("is_draft") and s.get("scope") == "chat"
        ]
        if active_chat_skills:
            c_header = (
                "Chat-only skills (scoped strictly to THIS chat only; read SKILL.md via `read_file` when relevant):\n"
            )
            c_lines = [sk["catalog_line"] for sk in active_chat_skills]
            c_txt = c_header + "\n".join(c_lines)
            parts.append({
                "id": "chat_skills_catalog",
                "category": "skills",
                "section": "chat_instructions",
                "label": f"Chat Skills ({len(c_lines)})",
                "path": str(Path(cdir) / "skills"),
                "text": c_txt,
                "chars": len(c_txt),
            })

    if addendum:
        parts.append({
            "id": "chat_addendum",
            "category": "rules",
            "section": "chat_instructions",
            "label": "Chat addendum",
            "path": "",
            "text": addendum,
            "chars": len(addendum),
        })

    # Assemble clean XML containers in deterministic KV-cache-safe order
    section_order = ("identity", "tools_guidance", "guidelines", "user_rules", "skills", "environment", "chat_instructions")
    blocks: list[str] = []
    for sec in section_order:
        sec_texts = [p["text"] for p in parts if p.get("section") == sec and p.get("text")]
        if not sec_texts:
            continue
        joined = "\n\n".join(sec_texts)
        blocks.append(f"<{sec}>\n{joined}\n</{sec}>")

    full_prompt = "\n\n".join(blocks)
    return {
        "effective_preset": eff_preset,
        "system_prompt": full_prompt,
        "parts": parts,
        "skills_truncated": skills_truncated,
        "rules_demoted": rules_demoted,
    }


def toggle_item(
    *,
    kind: str,
    name: str,
    enabled: bool,
    project_path: str = "",
    chat_dir: str = "",
) -> dict[str, Any]:
    st = load_state()
    k = str(kind or "").strip().lower()
    nm = str(name or "").strip()
    if not nm:
        raise ValueError("Item name is required")

    if k == "global_rule":
        cur = [x for x in st["disabled_global_rules"] if x.lower() != nm.lower()]
        if not enabled:
            cur.append(nm)
        st["disabled_global_rules"] = cur
    elif k == "project_rule":
        if not project_path:
            raise ValueError("project_path is required")
        pkey = _norm_key(project_path)
        cur = [x for x in st["disabled_project_rules"].get(pkey, []) if x.lower() != nm.lower()]
        if not enabled:
            cur.append(nm)
        st["disabled_project_rules"][pkey] = cur
    elif k == "chat_rule":
        if not chat_dir:
            raise ValueError("chat_dir is required")
        ckey = _norm_key(chat_dir)
        cur = [x for x in st.setdefault("disabled_chat_rules", {}).get(ckey, []) if x.lower() != nm.lower()]
        if not enabled:
            cur.append(nm)
        st["disabled_chat_rules"][ckey] = cur
    elif k == "project_std":
        if not project_path:
            raise ValueError("project_path is required")
        pkey = _norm_key(project_path)
        cur = [x for x in st["enabled_project_std_files"].get(pkey, []) if x.lower() != nm.lower()]
        if enabled:
            cur.append(nm)
        st["enabled_project_std_files"][pkey] = cur
    elif k == "skill":
        cur = [x for x in st["disabled_skills"] if x.lower() != nm.lower()]
        if not enabled:
            cur.append(nm)
        st["disabled_skills"] = cur
    else:
        raise ValueError(f"Unknown toggle kind: {kind}")

    save_state(st)
    return st


def create_item(
    *,
    kind: str,
    name: str,
    description: str = "",
    content: str = "",
    project_path: str = "",
    chat_dir: str = "",
) -> dict[str, Any]:
    k = str(kind or "").strip().lower()
    slug = _validate_latin_slug(name)

    if k == "global_rule":
        GLOBAL_RULES_DIR.mkdir(parents=True, exist_ok=True)
        fp = GLOBAL_RULES_DIR / f"{slug}.md"
        if not fp.exists():
            body = content.strip() or (
                f"# {name.strip() or slug}\n\n"
                "<!-- Add persistent instructions for Qwen4 here (style, hardware specs, conventions). -->\n"
            )
            fp.write_text(body + "\n", encoding="utf-8")
        return {"ok": True, "path": str(fp), "name": fp.name}

    if k == "project_rule":
        pdir = Path(str(project_path or "").strip())
        if not project_path or not pdir.is_dir():
            raise ValueError("Valid project_path is required")
        rdir = pdir / ".polystudio" / "rules"
        rdir.mkdir(parents=True, exist_ok=True)
        fp = rdir / f"{slug}.md"
        if not fp.exists():
            body = content.strip() or (
                f"# {name.strip() or slug}\n\n"
                "<!-- Project-specific architecture, build commands, and coding rules. -->\n"
            )
            fp.write_text(body + "\n", encoding="utf-8")
        return {"ok": True, "path": str(fp), "name": fp.name}

    if k == "chat_rule":
        cdir = Path(str(chat_dir or "").strip())
        if not chat_dir:
            raise ValueError("Valid chat_dir is required")
        cdir.mkdir(parents=True, exist_ok=True)
        rdir = cdir / "rules"
        rdir.mkdir(parents=True, exist_ok=True)
        fp = rdir / f"{slug}.md"
        if not fp.exists():
            body = content.strip() or (
                f"# {name.strip() or slug}\n\n"
                "<!-- Rule scoped ONLY to this chat (does not affect other chats or projects). -->\n"
            )
            fp.write_text(body + "\n", encoding="utf-8")
        return {"ok": True, "path": str(fp), "name": fp.name}

    if k in ("global_skill", "project_skill", "chat_skill"):
        if k == "project_skill":
            pdir = Path(str(project_path or "").strip())
            if not project_path or not pdir.is_dir():
                raise ValueError("Valid project_path is required")
            base = pdir / ".polystudio" / "skills"
        elif k == "chat_skill":
            cdir = Path(str(chat_dir or "").strip())
            if not chat_dir:
                raise ValueError("Valid chat_dir is required")
            cdir.mkdir(parents=True, exist_ok=True)
            base = cdir / "skills"
        else:
            base = GLOBAL_SKILLS_DIR
        sdir = base / slug
        sdir.mkdir(parents=True, exist_ok=True)
        sf = sdir / "SKILL.md"
        if not sf.exists():
            desc = (description or "").strip() or "Describe in one concise sentence when Qwen4 should read this skill."
            body = content.strip() or (
                f"---\nname: {slug}\ndescription: >-\n  {desc}\n---\n\n"
                f"# {name.strip() or slug}\n\n"
                "## Steps\n\n"
                "1. Describe the concrete procedure step-by-step.\n\n"
                "## Verification\n\n"
                "- Specify how to verify the result before finishing.\n"
            )
            sf.write_text(body + "\n", encoding="utf-8")
        return {"ok": True, "path": str(sf), "name": slug}

    raise ValueError(f"Unknown create kind: {kind}")


def delete_item(*, kind: str, path: str, project_path: str = "", chat_dir: str = "") -> dict[str, Any]:
    k = str(kind or "").strip().lower()
    target = Path(str(path or "").strip()).resolve()
    allowed_dirs: list[Path] = [GLOBAL_RULES_DIR.resolve(), GLOBAL_SKILLS_DIR.resolve()]
    if project_path and Path(project_path).is_dir():
        pdir = Path(project_path).resolve()
        allowed_dirs.append((pdir / ".polystudio" / "rules").resolve())
        allowed_dirs.append((pdir / ".polystudio" / "skills").resolve())
        allowed_dirs.append((pdir / ".polystrata" / "rules").resolve())
        allowed_dirs.append((pdir / ".polystrata" / "skills").resolve())
    if chat_dir and Path(chat_dir).is_dir():
        cdir = Path(chat_dir).resolve()
        allowed_dirs.append((cdir / "rules").resolve())
        allowed_dirs.append((cdir / "skills").resolve())

    inside = False
    for ad in allowed_dirs:
        try:
            target.relative_to(ad)
            inside = True
            break
        except ValueError:
            continue
    if not inside:
        raise PermissionError(f"Refused to delete outside rules/skills directories: {target}")

    if k in ("global_skill", "project_skill", "chat_skill", "skill"):
        sdir = target.parent if target.name.upper() == "SKILL.MD" else target
        if sdir.is_dir():
            shutil.rmtree(sdir)
        return {"ok": True, "deleted": str(sdir)}

    if target.is_file():
        target.unlink()
    return {"ok": True, "deleted": str(target)}


def get_overview(
    *,
    project_name: str = "",
    project_path: str = "",
    preset: str = "auto",
    engine_mode: str = "coding",
    builtin_groups: list[str] | tuple[str, ...] = ("files", "terminal", "web"),
    mcp_servers: list[str] | tuple[str, ...] = (),
    chat_dir: str = "",
    chat_addendum: str = "",
) -> dict[str, Any]:
    st = load_state()
    assembled = assemble_system_prompt(
        preset=preset,
        engine_mode=engine_mode,
        builtin_groups=builtin_groups,
        mcp_servers=mcp_servers,
        project_name=project_name,
        project_path=project_path,
        chat_dir=chat_dir,
        chat_addendum=chat_addendum,
    )
    return {
        "ok": True,
        "prompts_dir": str(PROMPTS_DIR),
        "global_rules_dir": str(GLOBAL_RULES_DIR),
        "global_skills_dir": str(GLOBAL_SKILLS_DIR),
        "chat_rules_dir": str(Path(chat_dir) / "rules") if chat_dir else "",
        "chat_skills_dir": str(Path(chat_dir) / "skills") if chat_dir else "",
        "base_prompts": [
            {k: v for k, v in m.items() if k != "text"} for m in list_base_prompts()
        ],
        "global_rules": [
            {k: v for k, v in r.items() if k != "text"} for r in list_global_rules(st)
        ],
        "project_rules": [
            {k: v for k, v in r.items() if k != "text"} for r in list_project_rules(project_path, st)
        ],
        "chat_rules": [
            {k: v for k, v in r.items() if k != "text"} for r in list_chat_rules(chat_dir, st)
        ],
        "skills": list_skills(project_path, st, chat_dir=chat_dir),
        "assembled": assembled,
    }
