"""Diff loading, inverse-diff computation, and multi-file revert preview/apply."""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

from .config import CHATS_ROOT, DIFFS_DIR, _chat_dir


def _load_diff_json(did: str, chat_id: str = "") -> dict | None:
    clean_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(did or ""))
    if not clean_id:
        return None
    candidates: list[Path] = []
    if chat_id:
        candidates.append(_chat_dir(chat_id, create=False) / "diffs" / f"{clean_id}.json")
    candidates.append(DIFFS_DIR / f"{clean_id}.json")
    for cand in candidates:
        if cand.is_file():
            try:
                return json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                return None
    found = next(CHATS_ROOT.glob(f"*/*/diffs/{clean_id}.json"), None)
    if found and found.is_file():
        try:
            return json.loads(found.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def _reconstruct_before_from_rows(rec: dict) -> str | None:
    """Fallback for pre-snapshot diff JSONs: reconstruct exact pre-edit text if diff wasn't truncated or gapped."""
    if rec.get("truncated"):
        return None
    rows = rec.get("rows")
    if not isinstance(rows, list):
        return None
    if any(isinstance(r, dict) and r.get("t") == "sep" for r in rows):
        return None
    lines: list[str] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if r.get("t") in ("ctx", "del"):
            lines.append(str(r.get("s", "")))
    return ("\n".join(lines) + "\n") if lines else ""


def _compute_inverse_diff(cur_text: str, target_text: str) -> tuple[int, int, list[dict]]:
    cur_lines = cur_text.splitlines() if cur_text else []
    tgt_lines = target_text.splitlines() if target_text else []
    sm = difflib.SequenceMatcher(None, cur_lines, tgt_lines, autojunk=False)
    added = 0
    removed = 0
    rows: list[dict] = []
    max_rows = 900
    prev_end_b = 0
    for grp in sm.get_grouped_opcodes(3):
        first_j1 = grp[0][3]
        skipped = first_j1 - prev_end_b
        if skipped > 0 and len(rows) < max_rows:
            rows.append({"t": "sep", "n": skipped})
        for tag, i1, i2, j1, j2 in grp:
            if tag == "equal":
                for off in range(i2 - i1):
                    if len(rows) < max_rows:
                        rows.append({"t": "ctx", "o": i1 + off + 1, "n": j1 + off + 1, "s": tgt_lines[j1 + off]})
            elif tag in ("replace", "delete"):
                removed += (i2 - i1)
                for off in range(i2 - i1):
                    if len(rows) < max_rows:
                        rows.append({"t": "del", "o": i1 + off + 1, "n": None, "s": cur_lines[i1 + off]})
                if tag == "replace":
                    added += (j2 - j1)
                    for off in range(j2 - j1):
                        if len(rows) < max_rows:
                            rows.append({"t": "add", "o": None, "n": j1 + off + 1, "s": tgt_lines[j1 + off]})
            elif tag == "insert":
                added += (j2 - j1)
                for off in range(j2 - j1):
                    if len(rows) < max_rows:
                        rows.append({"t": "add", "o": None, "n": j1 + off + 1, "s": tgt_lines[j1 + off]})
        prev_end_b = grp[-1][4]
    if prev_end_b < len(tgt_lines) and len(rows) < max_rows:
        rows.append({"t": "sep", "n": len(tgt_lines) - prev_end_b})
    return added, removed, rows


def _reverse_apply_single_diff(cur_lines: list[str], rec: dict) -> list[str] | None:
    """Apply a single legacy diff's hunks in reverse (after -> before) with exact context verification."""
    if rec.get("truncated"):
        return None
    rows = rec.get("rows")
    if not isinstance(rows, list):
        return None
    # Split rows into contiguous hunks separated by `sep`
    hunks: list[list[dict]] = []
    cur_h: list[dict] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if r.get("t") == "sep":
            if cur_h:
                hunks.append(cur_h)
                cur_h = []
        else:
            cur_h.append(r)
    if cur_h:
        hunks.append(cur_h)
    if not hunks:
        return list(cur_lines)

    out = list(cur_lines)
    # Apply hunks from bottom to top so earlier line indices don't shift!
    for h in reversed(hunks):
        after_rows = [r for r in h if r.get("t") in ("ctx", "add")]
        before_rows = [r for r in h if r.get("t") in ("ctx", "del")]
        expected_after = [str(r.get("s", "")) for r in after_rows]
        replacement_before = [str(r.get("s", "")) for r in before_rows]

        # Locate exact 0-based start line in `out`
        if after_rows and after_rows[0].get("n") is not None:
            start_idx = int(after_rows[0]["n"]) - 1
        elif before_rows and before_rows[0].get("o") is not None:
            # Pure deletion hunk (0 lines in after_rows): compute insertion point from nearest line
            start_idx = max(0, min(len(out), int(before_rows[0]["o"]) - 1))
        else:
            return None

        end_idx = start_idx + len(expected_after)
        if start_idx < 0 or end_idx > len(out):
            return None
        if out[start_idx:end_idx] != expected_after:
            return None
        out[start_idx:end_idx] = replacement_before
    return out


def _reverse_patch_legacy_chain(cur_text: str, recs: list[dict]) -> str | None:
    """Fallback for pre-snapshot chats: reverse-patch current file through chronological diff records."""
    if not recs:
        return None
    had_trailing_nl = cur_text.endswith("\n") or cur_text.endswith("\r\n")
    eol = "\r\n" if "\r\n" in cur_text else "\n"
    lines = cur_text.splitlines()
    for rec in reversed(recs):
        nxt = _reverse_apply_single_diff(lines, rec)
        if nxt is None:
            return None
        lines = nxt
    if not lines:
        return ""
    return eol.join(lines) + (eol if had_trailing_nl else "")


def _build_revert_plan(diff_ids: list[str], chat_id: str = "", *, include_rows: bool = True) -> list[dict]:
    """Build per-file revert plan from chronological diff_ids starting at the rewind point."""
    recs_by_path: dict[str, list[dict]] = {}
    order: list[str] = []
    for did in diff_ids or []:
        rec = _load_diff_json(did, chat_id=chat_id)
        if not rec or not rec.get("path"):
            continue
        raw_p = str(rec["path"]).strip()
        try:
            key = str(Path(raw_p).resolve()).lower()
        except Exception:
            key = raw_p.replace("/", "\\").lower()
        if key not in recs_by_path:
            recs_by_path[key] = []
            order.append(key)
        recs_by_path[key].append(rec)

    plan: list[dict] = []
    for key in order:
        recs = recs_by_path[key]
        rec = recs[0]
        raw_p = str(rec["path"]).strip()
        p = Path(raw_p)
        name = str(rec.get("name") or p.name or raw_p)
        existed = bool(rec["existed"]) if "existed" in rec else (str(rec.get("action") or "").lower() != "created")

        if not existed:
            if not p.exists():
                continue
            cur_text = ""
            try:
                cur_text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                cur_text = ""
            added, removed, rows = _compute_inverse_diff(cur_text, "")
            item = {
                "path": str(p),
                "name": name,
                "action": "delete",
                "added": 0,
                "removed": removed,
                "diff_id": str(rec.get("id") or ""),
            }
            if include_rows:
                item["preview_rec"] = {"path": str(p), "name": name, "rows": rows}
            plan.append(item)
            continue

        cur_text = ""
        cur_exists = p.is_file()
        if cur_exists:
            try:
                cur_text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                cur_text = ""

        if "before_text" in rec and isinstance(rec.get("before_text"), str):
            before_text: str | None = rec["before_text"]
        else:
            before_text = _reconstruct_before_from_rows(rec)
            if before_text is None and cur_exists:
                before_text = _reverse_patch_legacy_chain(cur_text, recs)

        if before_text is None:
            plan.append({
                "path": str(p),
                "name": name,
                "action": "unavailable",
                "added": 0,
                "removed": 0,
                "diff_id": str(rec.get("id") or ""),
            })
            continue

        if cur_exists and cur_text == before_text:
            continue

        added, removed, rows = _compute_inverse_diff(cur_text, before_text)
        item = {
            "path": str(p),
            "name": name,
            "action": "restore",
            "added": added,
            "removed": removed,
            "diff_id": str(rec.get("id") or ""),
            "_before_text": before_text,
        }
        if include_rows:
            item["preview_rec"] = {"path": str(p), "name": name, "rows": rows}
        plan.append(item)
    return plan


def _apply_revert_plan(diff_ids: list[str], chat_id: str = "") -> dict:
    plan = _build_revert_plan(diff_ids, chat_id=chat_id, include_rows=False)
    try:
        import access_policy as _ap_rev  # type: ignore
    except Exception:
        _ap_rev = None
    reverted: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = []
    for item in plan:
        p = Path(item["path"])
        act = item["action"]
        if act == "unavailable":
            skipped.append({"path": item["path"], "name": item["name"], "reason": "no_snapshot"})
            continue
        if _ap_rev is not None and _ap_rev._is_suicide_write_path(p):
            errors.append({"path": item["path"], "error": "Protected system path"})
            continue
        try:
            if act == "delete":
                if p.is_file():
                    p.unlink(missing_ok=True)
                reverted.append({"path": item["path"], "name": item["name"], "action": "delete", "deleted": True})
            elif act == "restore":
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(item.get("_before_text") or ""), encoding="utf-8")
                reverted.append({"path": item["path"], "name": item["name"], "action": "restore", "deleted": False})
        except Exception as exc:
            errors.append({"path": item["path"], "error": str(exc)})
    return {"ok": len(errors) == 0, "reverted": reverted, "skipped": skipped, "errors": errors}
