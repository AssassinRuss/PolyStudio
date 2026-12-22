"""PolyStrata engine JSON config generation, tokenizer extraction, and user-field merge."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .catalog import (
    ENGINE_BLENDER_CFG,
    ENGINE_CODING_CFG,
    ENGINE_CUDA13_DIR,
    POLY_ROOT,
    TERM_DIR,
    _no_window_kwargs,
    _normalize_model_paths,
    get_engine_config_path,
    get_model_spec,
    normalize_model_id,
)
from .hardware import find_uvx_path, get_cuda_lib_dirs, get_python_exe
from .vram_planner import max_reasoning_budget

def _merge_user_preserved_fields(
    cfg_obj: dict[str, Any],
    cfg_path: Path,
    fallback_mcp_path: Path | None = None,
) -> dict[str, Any]:
    """Preserve user-edited MCP servers, disabled MCP list, MCP limits, and same-arch Engine Settings."""
    src_path = cfg_path if cfg_path.is_file() else (fallback_mcp_path if (fallback_mcp_path and fallback_mcp_path.is_file()) else None)
    if src_path is None:
        return cfg_obj
    try:
        old = json.loads(src_path.read_text(encoding="utf-8"))
        if not isinstance(old, dict):
            return cfg_obj
    except Exception:
        return cfg_obj
    if isinstance(old.get("mcp_servers"), dict):
        cfg_obj["mcp_servers"] = old["mcp_servers"]
    if isinstance(old.get("mcp_servers_disabled"), dict):
        cfg_obj["mcp_servers_disabled"] = old["mcp_servers_disabled"]
    if isinstance(old.get("mcp"), dict):
        merged_mcp = dict(cfg_obj.get("mcp") or {})
        merged_mcp.update(old["mcp"])
        cfg_obj["mcp"] = merged_mcp
    same_file_and_arch = (
        src_path == cfg_path
        and str(old.get("arch") or "qwen4exp").lower() == str(cfg_obj.get("arch") or "qwen4exp").lower()
    )
    if same_file_and_arch:
        if isinstance(old.get("sampling"), dict):
            merged_samp = dict(cfg_obj.get("sampling") or {})
            merged_samp.update(old["sampling"])
            cfg_obj["sampling"] = merged_samp
        for key in ("script_filter", "thinking_max_codeblocks", "effort_position", "reasoning_loop_recovery"):
            if key in old and old[key] is not None:
                cfg_obj[key] = old[key]
    for key in ("idle_unload_s", "engine_silence_s"):
        if key in old and old[key] is not None:
            cfg_obj[key] = old[key]
    return cfg_obj


def _ensure_model_tokenizer(tokenizer_dir: Path, model_gguf: str) -> None:
    """Auto-extract tokenizer from model GGUF into packs/<model>/tokenizer/ when absent."""
    if (tokenizer_dir / "vocab.json").is_file():
        return
    gguf_p = Path(str(model_gguf or "")).expanduser()
    tok_script = TERM_DIR / "tools" / "strata_tokenizer.py"
    if not gguf_p.is_file() or not tok_script.is_file():
        return
    try:
        # strata_tokenizer.py --out <pack_dir> writes into <pack_dir>/tokenizer/
        pack_parent = tokenizer_dir.parent
        pack_parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [str(get_python_exe()), str(tok_script), "--gguf", str(gguf_p), "--out", str(pack_parent)],
            capture_output=True,
            timeout=90,
            check=False,
            **_no_window_kwargs(),
        )
    except Exception:
        pass


def _ensure_qwen4_tokenizer(tokenizer_dir: Path, model_gguf: str) -> None:
    _ensure_model_tokenizer(tokenizer_dir, model_gguf)


def _append_qwen4_args(
    args: list[str],
    env: dict[str, str],
    pack_dir: Path,
    norm_models: dict[str, str],
    plan: dict[str, Any],
) -> None:
    """Append Qwen4-35B-A3B-specific flags (PLE N-gram, expert profile, embedded MTP drafter)."""
    ngram_gguf = norm_models.get("ngram") or ""
    if ngram_gguf:
        args += ["--ple-gguf", ngram_gguf]
    expert_profile = pack_dir / "expert-profile.txt"
    if not expert_profile.is_file():
        fallback_ep = TERM_DIR / "data" / "expert-profile-qwen4.txt"
        if fallback_ep.is_file():
            expert_profile = fallback_ep
    if expert_profile.is_file():
        args += ["--expert-profile", str(expert_profile)]
    if plan.get("ple_direct"):
        args.append("--ple-direct")
        env["STRATA_PLE_CACHE_ROWS"] = str(plan["ple_cache_rows"])
        if plan.get("ple_ahead", True):
            env["STRATA_QWEN4_PLE_AHEAD"] = "1"
    if plan.get("draft_head_q4"):
        args.append("--draft-head-q4")
    dv_file = plan.get("draft_vocab_file")
    if dv_file and Path(str(dv_file)).is_file():
        args += ["--draft-vocab-file", str(dv_file)]


def _build_strata_config(
    mode: str,
    profile: dict[str, Any],
    models: dict[str, str],
    plan: dict[str, Any],
) -> dict[str, Any]:
    """Assemble a complete per-model terminal/strata-<slug>-{coding|blender3d}.json config dict."""
    is_blender = mode == "blender3d"
    mid = normalize_model_id(plan.get("model_id"))
    spec = get_model_spec(mid)
    norm_models = _normalize_model_paths(models, mid)
    main_gguf = norm_models["model"]
    mmproj_gguf = norm_models["mmproj"]
    slug = str(spec.get("config_slug") or "qwen4")

    eng_dir = Path(plan["engine_dir"])
    exe = eng_dir / "strata-poly.exe"
    vision_exe = eng_dir / "strata-vision.exe"
    if not vision_exe.is_file():
        vision_exe = ENGINE_CUDA13_DIR / "strata-vision.exe"

    lib_dirs = get_cuda_lib_dirs(int(plan["cuda"]))
    pack_dir = POLY_ROOT / "packs" / spec["pack_dir"]
    tokenizer_dir = pack_dir / "tokenizer"
    _ensure_model_tokenizer(tokenizer_dir, main_gguf)

    args: list[str] = [
        "--model", main_gguf,
        "--max-context", str(plan["max_context"]),
        "--kv", str(plan["kv"]),
    ]
    if plan.get("vram_pool", True):
        args.append("--vram-pool")
    if plan.get("vram_physical"):
        args.append("--vram-physical")
    args += [
        "--vram-reserve-mib", str(plan["vram_reserve_mib"]),
        "--ram-experts-mib", str(plan["ram_experts_mib"]),
    ]
    if int(plan.get("stage_ring") or 0) > 0:
        args += ["--stage-ring", str(plan["stage_ring"])]
    if int(plan.get("stage_next") or 0) > 0:
        args += ["--stage-next", str(plan["stage_next"])]
    if int(plan.get("expert_swaps") or 0) > 0:
        args += ["--expert-swaps", str(int(plan["expert_swaps"]))]
    args += [
        "--conversation-cache-min-free-mib", str(plan["conv_cache_min_free_mib"]),
        "--threads", str(plan["threads"]),
    ]
    if plan.get("checkpoint_dtype"):
        args += ["--checkpoint-dtype", str(plan["checkpoint_dtype"])]
    if int(plan.get("prompt_cache") or 0) > 0:
        args += ["--prompt-cache", str(int(plan["prompt_cache"]))]
    if int(plan.get("prompt_cache_every") or 0) > 0:
        args += ["--prompt-cache-every", str(int(plan["prompt_cache_every"]))]

    env: dict[str, str] = {
        "STRATA_IO_THREADS": str(plan["io_threads"]),
    }
    if plan.get("lookup_aimd", True):
        env["STRATA_POLY_LOOKUP_AIMD"] = "1"
    if plan.get("cold_pool"):
        env["STRATA_COLD_POOL"] = "1"

    # Qwen4-35B-A3B flags (PLE N-gram, expert profile, embedded MTP drafter)
    _append_qwen4_args(args, env, pack_dir, norm_models, plan)

    quant = str(plan.get("quant") or "Custom")
    q_slug = re.sub(r"[^a-z0-9_]+", "-", quant.lower()).strip("-") or "custom"
    mcp_servers: dict[str, Any] = {}
    if is_blender:
        uvx = find_uvx_path()
        if uvx:
            mcp_servers["blender"] = {
                "command": uvx,
                "args": ["mcp-for-blender", "--port", "9877"],
            }
    # Note: Built-in agent tools (files, terminal, web) are served natively by chat_ui/builtin_tools.py
    # without spawning external stdio MCP processes; mcp_servers holds only real external MCP integrations.

    vis_suffix = " + Vision" if mmproj_gguf else ""
    cfg: dict[str, Any] = {
        "exe": str(exe),
        "args": args,
        "env": env,
        "cwd": str(TERM_DIR),
        "tokenizer": str(tokenizer_dir),
        "model_name": f"{spec['id']}-{q_slug}",
        "display_name": (
            f"{spec['label']} {quant} [3D Blender MCP{vis_suffix}]"
            if is_blender else
            f"{spec['label']} {quant} [Coding MCP + Shell{vis_suffix}]"
        ),
        "arch": spec["arch"],
        "log": str(TERM_DIR / f"strata-{slug}-{'blender3d' if is_blender else 'coding'}.log"),
        "lib_dirs": lib_dirs,
        "port": 8080,
        "gpu": int(plan.get("gpu_index") or 0),
        "gpus_asked": True,
        "cuda": int(plan["cuda"]),
        "reasoning_budget_tokens": min(12288, max_reasoning_budget(int(plan["max_context"]))),
        "effort_position": spec["default_effort_position"],
        "drop_oldest": False,
        "shared_prefix_mib": 384,
        "script_filter": spec["default_script_filter"],
        "sampling": dict(spec["default_sampling"]),
        "mcp_servers": mcp_servers,
        "mcp": {
            "image_results": True,
            "timeout_s": 90,
            "max_result_chars": 24000,
            "max_rounds": 200,
        },
    }
    if mmproj_gguf:
        cfg["vision"] = {
            "exe": str(vision_exe),
            "mmproj": mmproj_gguf,
            "model": main_gguf,
            "gpu": bool(plan["vision_gpu"]),
            **({"elastic": True} if plan["vision_gpu"] else {}),
            **({"elastic_idle_s": 0} if plan.get("vision_unload_after_encode") else {}),
            "max_size": [1024, 1024],
            "max_tokens": 1024,
            "threads": int(plan["vision_threads"]),
        }
    return cfg


def _write_model_engine_configs(
    mid: str,
    prof: dict[str, Any],
    models: dict[str, str],
    plan_coding: dict[str, Any],
    plan_blender: dict[str, Any],
) -> None:
    """Atomically write dedicated coding + blender3d JSON configs for model `mid`."""
    fallback_map = {"coding": ENGINE_CODING_CFG, "blender3d": ENGINE_BLENDER_CFG}
    for mode, plan in (("coding", plan_coding), ("blender3d", plan_blender)):
        cfg_path = get_engine_config_path(mode, mid)
        fb = fallback_map[mode] if fallback_map[mode] != cfg_path else None
        cfg_obj = _merge_user_preserved_fields(
            _build_strata_config(mode, prof, models, plan),
            cfg_path,
            fallback_mcp_path=fb,
        )
        tmp = cfg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg_obj, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(cfg_path)


def _extract_models_from_existing_cfg(cfg_path: Path) -> dict[str, str]:
    """Read model / ngram / mmproj paths from an existing strata-qwen4-*.json if present."""
    out = {"model": "", "qwen4": "", "ngram": "", "mmproj": ""}
    if not cfg_path.is_file():
        return out
    try:
        d = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return out
    args = d.get("args") or []
    if isinstance(args, list):
        for i, a in enumerate(args[:-1]):
            if a == "--model":
                out["model"] = str(args[i + 1])
                out["qwen4"] = out["model"]
            elif a == "--ple-gguf":
                out["ngram"] = str(args[i + 1])
    if out["model"] and not out["ngram"] and str(d.get("arch") or "qwen4exp") == "qwen4exp":
        # Infer sibling shard 2 (e.g. -00001-of-00002.gguf -> -00002-of-00002.gguf)
        p1 = Path(out["model"])
        cand = p1.with_name(p1.name.replace("00001-of-00002", "00002-of-00002"))
        if cand != p1 and cand.is_file():
            out["ngram"] = str(cand)
    vis = d.get("vision") or {}
    if isinstance(vis, dict) and vis.get("mmproj"):
        out["mmproj"] = str(vis["mmproj"])
    return out
