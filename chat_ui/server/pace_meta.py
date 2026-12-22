"""PACE v2 deterministic compaction metadata builder."""
from __future__ import annotations

import json

from .bg_tasks import _list_bg_tasks
from .config import _chat_dir, _load_projects, _safe_bucket
from .engine import ENGINE_MGR


def _build_pace_compaction_meta(req_j: dict, chat_id: str | None, model: str | None, project_path_hdr: str | None = None) -> dict:
    """Build deterministic PACE v2 metadata for server.py (transcript paths, running tasks, user requests, files)."""
    cid = str(chat_id or "").strip()
    bucket = _safe_bucket(model)
    meta: dict = {
        "chat_id": cid,
        "policy": str(req_j.get("strata_compact_policy") or "auto").strip().lower(),
        "access_mode": str(req_j.get("strata_access_mode") or "").strip().lower(),
        "access_scope": str(req_j.get("strata_access_scope") or "").strip().lower(),
        "engine_mode": ENGINE_MGR.mode or ("blender3d" if ENGINE_MGR.is_blender_running() else "coding"),
        "active_bg_tasks": [],
        "user_requests": [],
        "active_files": [],
        "web_sources": [],
        "project_path": str(project_path_hdr or "").strip(),
    }
    if cid:
        cdir = _chat_dir(cid, bucket, create=True)
        meta["chat_dir"] = str(cdir)
        meta["transcript_path"] = str(cdir / "transcript.jsonl")
        meta["transcript_full_path"] = str(cdir / "transcript_full.jsonl")
        meta["spills_dir"] = str(cdir / "tool_spills")
        meta["uploads_dir"] = str(cdir / "uploads")
        # STRICTLY running background tasks only
        meta["active_bg_tasks"] = [
            {
                "id": t.get("id"),
                "summary": t.get("summary") or str(t.get("command") or "")[:60],
                "pid": t.get("pid"),
                "elapsed_s": t.get("elapsed_s"),
                "status": "running",
            }
            for t in _list_bg_tasks(cid)
            if isinstance(t, dict) and str(t.get("status") or "").strip().lower() == "running"
        ]
        # Pull full user-request history & active files from persisted chat.json so Request #1 stays pinned forever
        cfile = cdir / "chat.json"
        if cfile.is_file():
            try:
                cdata = json.loads(cfile.read_text(encoding="utf-8"))
                if isinstance(cdata, dict):
                    pid = cdata.get("projectId")
                    if pid:
                        for pr in _load_projects():
                            if str(pr.get("id")) == str(pid) and pr.get("path"):
                                meta["project_path"] = str(pr["path"])
                                break
                    ureqs: list[str] = []
                    afiles: list[str] = []
                    wsources: list[str] = []
                    seen_f: set[str] = set()
                    seen_w: set[str] = set()
                    for m in (cdata.get("messages") or []):
                        if not isinstance(m, dict):
                            continue
                        if m.get("role") == "user":
                            utxt = str(m.get("content") or "").strip()
                            if utxt and not utxt.startswith("<CONTEXT_SUMMARY>"):
                                ureqs.append(utxt[:4000])
                            for att in (m.get("attachments") or []):
                                if isinstance(att, dict) and att.get("path"):
                                    p_s = str(att["path"])
                                    p_norm = p_s.replace("\\", "/").lower()
                                    if p_s.lower() not in seen_f and "/tool_spills/" not in p_norm:
                                        seen_f.add(p_s.lower())
                                        afiles.append(p_s)
                        elif m.get("role") == "assistant":
                            for blk in (m.get("blocks") or []):
                                if not isinstance(blk, dict):
                                    continue
                                btype = blk.get("type")
                                if btype == "steer":
                                    st_txt = str(blk.get("text") or "").strip()
                                    if st_txt:
                                        ureqs.append(f"[Mid-turn note]: {st_txt[:1600]}")
                                    continue
                                args = None
                                if btype == "mcp" and isinstance(blk.get("ev"), dict):
                                    args = blk["ev"].get("arguments")
                                elif btype == "tool":
                                    args = blk.get("arguments")
                                if isinstance(args, dict):
                                    for k in ("path", "file_path", "filepath", "target_file"):
                                        pv = args.get(k)
                                        if isinstance(pv, str) and pv.strip():
                                            pv_s = pv.strip()
                                            pv_norm = pv_s.replace("\\", "/").lower()
                                            if pv_s.lower() not in seen_f and "/tool_spills/" not in pv_norm:
                                                seen_f.add(pv_s.lower())
                                                afiles.append(pv_s)
                                    uv = args.get("url")
                                    if isinstance(uv, str) and uv.strip().startswith(("http://", "https://")):
                                        u_clean = uv.strip()
                                        if u_clean.lower() not in seen_w:
                                            seen_w.add(u_clean.lower())
                                            wsources.append(u_clean)
                    # Also include any existing readable spill files in tool_spills/ (newest first)
                    ordered_ws = list(reversed(wsources))
                    sdir = cdir / "tool_spills"
                    if sdir.is_dir():
                        try:
                            spill_fps = sorted(sdir.glob("*.txt"), key=lambda fp: fp.stat().st_mtime, reverse=True)
                            for fp in spill_fps[:8]:
                                sp_str = str(fp)
                                if sp_str.lower() not in seen_w:
                                    seen_w.add(sp_str.lower())
                                    ordered_ws.append(sp_str)
                        except OSError:
                            pass
                    meta["user_requests"] = ureqs
                    meta["active_files"] = list(reversed(afiles))[:30]
                    meta["web_sources"] = ordered_ws[:15]
            except Exception:
                pass
    return meta
