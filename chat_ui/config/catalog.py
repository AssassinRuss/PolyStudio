"""Model/GPU catalogs, paths, profile constants, variant state helpers, and persistence."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
POLY_ROOT = HERE.parent
TERM_DIR = POLY_ROOT / "terminal"
CHATS_ROOT = POLY_ROOT / "chats"
PROFILE_FILE = CHATS_ROOT / "pc_profile.json"
PACKS_DIR = POLY_ROOT / "packs" / "qwen4-gsq-iq3_xxs"
APP_VERSION_FILE = POLY_ROOT / "app_version.json"
ENGINE_CODING_CFG = TERM_DIR / "strata-qwen4-coding.json"
ENGINE_BLENDER_CFG = TERM_DIR / "strata-qwen4-blender3d.json"
ENGINE_CUDA13_DIR = TERM_DIR / "engine-poly"
ENGINE_CUDA12_DIR = TERM_DIR / "engine-poly-cuda12"
GPU_FAMILIES: list[dict[str, Any]] = [
    {
        "id": "rtx_blackwell",
        "label": "RTX Blackwell (50-series)",
        "sm": 120,
        "cuda": 13,
        "min_driver": 580,
        "supports_nvfp4_kv": True,
        "supports_stage_next": True,
        "examples": "RTX 5050 / 5060 / 5070 / 5080 / 5090",
    },
    {
        "id": "rtx_ada",
        "label": "RTX Ada Lovelace (40-series)",
        "sm": 89,
        "cuda": 13,
        "min_driver": 580,
        "supports_nvfp4_kv": True,
        "supports_stage_next": True,
        "examples": "RTX 4060 / 4070 / 4080 / 4090",
    },
    {
        "id": "rtx_ampere",
        "label": "RTX Ampere (30-series)",
        "sm": 86,
        "cuda": 13,
        "min_driver": 580,
        "supports_nvfp4_kv": True,
        "supports_stage_next": True,
        "examples": "RTX 3050 / 3060 / 3070 / 3080 / 3090",
    },
    {
        "id": "rtx_turing",
        "label": "RTX Turing (20-series)",
        "sm": 75,
        "cuda": 13,
        "min_driver": 580,
        "supports_nvfp4_kv": False,
        "supports_stage_next": True,
        "examples": "RTX 2060 / 2070 / 2080 / 2080 Ti",
    },
    {
        "id": "gtx_turing",
        "label": "GTX Turing (16-series)",
        "sm": 75,
        "cuda": 13,
        "min_driver": 580,
        "supports_nvfp4_kv": False,
        "supports_stage_next": True,
        "examples": "GTX 1660 / 1660 Super / 1660 Ti",
    },
    {
        "id": "gtx_pascal",
        "label": "GTX Pascal (10-series, CUDA 12)",
        "sm": 61,
        "cuda": 12,
        "min_driver": 528,
        "supports_nvfp4_kv": False,
        "supports_stage_next": False,
        "examples": "GTX 1060 6GB / 1070 / 1070 Ti / 1080 / 1080 Ti",
    },
]
GPU_FAMILY_MAP = {g["id"]: g for g in GPU_FAMILIES}
DEFAULT_MODEL_ID = "qwen4-35b-a3b"
MODEL_CATALOG: list[dict[str, Any]] = [
    {
        "id": "qwen4-35b-a3b",
        "family_id": "qwen",
        "family_label": "Qwen",
        "generation_id": "qwen4",
        "generation_label": "Qwen4",
        "label": "Qwen4-35B-A3B",
        "short_label": "Qwen4",
        "config_slug": "qwen4",
        "arch": "qwen4exp",
        "has_ngram": True,
        "ngram_optional": False,
        "has_vision": True,
        "vision_optional": True,
        "has_builtin_draft": True,
        "supported_kv": ["nvfp4", "q8_0", "fp16"],
        "ctx_min": 65536,
        "ctx_max": 1048576,
        "ctx_quick_presets": [65536, 131072, 262144, 524288, 1048576],
        "pack_dir": "qwen4-gsq-iq3_xxs",
        "default_size_gib": 14.47,
        "default_slots_total": 10496,
        "default_experts_per_layer": 256,
        "default_quant": "IQ3_XXS",
        "default_kv_geometry": {
            "full_layers": 11,
            "sum_k_elems": 5632,
            "sum_v_elems": 5632,
            "max_layer_k_elems": 512,
            "max_layer_v_elems": 512,
            "indexer_key_length": 128,
            "has_swa": False,
        },
        "default_script_filter": "ban-cjk",
        "default_effort_position": "start",
        "default_sampling": {
            "temperature": 1.0,
            "top_p": 0.95,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 0.0,
            "repetition_penalty": 1.0,
        },
    },
]
MODEL_CATALOG_MAP: dict[str, dict[str, Any]] = {m["id"]: m for m in MODEL_CATALOG}
VRAM_OPTIONS_GB = [6, 8, 10, 11, 12, 16, 24, 32]
RAM_OPTIONS_GB = [8, 16, 24, 32, 48, 64, 96]
VRAM_CAP_OPTIONS = [50, 70, 80]
CTX_STEP = 1024
CTX_MIN_CODING = 65536
CTX_MAX_CODING = 1048576
CTX_MIN_BLENDER = 65536
CTX_MAX_BLENDER = 1048576
CTX_QUICK_PRESETS: dict[str, list[int]] = {
    "coding": [65536, 131072, 262144, 524288, 1048576],
    "blender3d": [65536, 131072, 262144, 524288, 1048576],
}
DEFAULT_PROFILE: dict[str, Any] = {
    "preset": "custom",
    "label": "RTX Ampere 8 GB · 16 GB DDR4 2ch",
    "gpu_family": "rtx_ampere",
    "gpu_name": "NVIDIA RTX Ampere",
    "vram_gb": 8,
    "ram_gb": 16,
    "ram_type": "DDR4",
    "ram_channels": 2,
    "display_on_dgpu": True,
    "vram_mode": "max",
    "vram_cap_pct": 80,
    "kv_override": "auto",
    "vram_free_override": {"coding": None, "blender3d": None},
    "max_context_override": {"coding": None, "blender3d": None},
}
AUTO_CTX_LADDER = [65536, 98304, 131072, 196608, 229376, 262144]
_SHARD_SUFFIX_RE = re.compile(r"[-_.]0*\d+-of-0*\d+$", re.I)
_MODEL_PREFIX_RE_MAP: dict[str, re.Pattern[str]] = {
    "qwen4-35b-a3b": re.compile(r"^(?:qwen[-_.]?4[-_.]?35b[-_.]?a3b|qwen4[-_.]?35b)[-_.\s]*", re.I),
}


def _no_window_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def _nearest_option(val: float, options: list[int]) -> int:
    return min(options, key=lambda x: abs(x - val))


def normalize_model_id(model_id: str | None) -> str:
    raw = str(model_id or "").strip().lower()
    if raw in MODEL_CATALOG_MAP:
        return raw
    return DEFAULT_MODEL_ID


def get_model_spec(model_id: str | None = None) -> dict[str, Any]:
    return MODEL_CATALOG_MAP[normalize_model_id(model_id)]


def load_saved_state() -> dict[str, Any] | None:
    if PROFILE_FILE.is_file():
        try:
            data = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return None


def save_state(state: dict[str, Any]) -> None:
    CHATS_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = PROFILE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PROFILE_FILE)


def get_active_model_id() -> str:
    saved = load_saved_state()
    if isinstance(saved, dict) and saved.get("active_model_id"):
        return normalize_model_id(saved.get("active_model_id"))
    return DEFAULT_MODEL_ID


def get_active_variant_id() -> str:
    saved = load_saved_state()
    if isinstance(saved, dict):
        vid = str(saved.get("active_variant_id") or "").strip()
        if vid:
            return vid
        mid, _, variants = _extract_variants_state(saved, None)
        return mid
    return ""


def _derive_variant_short_name(model_path: str, spec: dict[str, Any], quant: str = "") -> str:
    """Build a crisp, human-readable build/variant label from the GGUF filename (keeps finetune/uncensored/quant tags)."""
    p = Path(str(model_path or "").strip())
    stem = p.stem if p.name else ""
    if stem:
        stem = _SHARD_SUFFIX_RE.sub("", stem).strip(" -_.")
        rx = _MODEL_PREFIX_RE_MAP.get(spec["id"])
        if rx:
            cleaned = rx.sub("", stem).strip(" -_.")
            if cleaned:
                stem = cleaned
        # Strip trailing standalone -it / _it only when something descriptive remains
        no_it = re.sub(r"[-_.]+it$", "", stem, flags=re.I).strip(" -_.")
        if no_it:
            stem = no_it
        if quant and stem.lower() == quant.lower():
            return quant
        if stem:
            return stem
    return quant or str(spec.get("default_quant") or "Default")


def _make_variant_id(
    model_id: str,
    model_path: str,
    existing_ids: set[str] | None = None,
    custom_label: str = "",
) -> str:
    """Create a stable unique variant ID scoped under `<core_model_id>::<slug>`."""
    mid = normalize_model_id(model_id)
    spec = get_model_spec(mid)
    base_txt = (custom_label or "").strip() or _derive_variant_short_name(model_path, spec)
    slug = re.sub(r"[^a-z0-9]+", "-", base_txt.lower()).strip("-")[:48] or "default"
    cand = f"{mid}::{slug}"
    used = existing_ids or set()
    if cand not in used:
        return cand
    i = 2
    while f"{cand}-{i}" in used:
        i += 1
    return f"{cand}-{i}"


def _norm_win_path(p: str) -> str:
    s = str(p or "").strip().strip('"').strip("'")
    if not s:
        return ""
    try:
        return os.path.normcase(os.path.normpath(s))
    except Exception:
        return s.lower()


def _model_check_keys(spec: dict[str, Any]) -> list[str]:
    keys = ["model"]
    if spec.get("has_ngram"):
        keys.append("ngram")
    keys.append("mmproj")
    return keys


def _unused_optional_probe() -> dict[str, Any]:
    return {
        "path": "",
        "exists": False,
        "valid": True,
        "optional": True,
        "role": "unused",
        "detected_model_id": "",
        "arch": "",
        "name": "",
        "quant": "",
        "size_bytes": 0,
        "size_gb": 0.0,
        "size_gib": 0.0,
        "size_mib": 0,
        "error": "",
        "error_en": "",
    }


def _normalize_model_paths(models_raw: dict[str, Any] | None, model_id: str | None = None) -> dict[str, str]:
    spec = get_model_spec(model_id)
    src = models_raw if isinstance(models_raw, dict) else {}
    main_p = str(src.get("model") if src.get("model") is not None else (src.get("qwen4") or "")).strip().strip('"').strip("'")
    ngram_p = str(src.get("ngram") or "").strip().strip('"').strip("'") if spec.get("has_ngram") else ""
    mmproj_p = str(src.get("mmproj") or "").strip().strip('"').strip("'")
    return {"model": main_p, "qwen4": main_p, "ngram": ngram_p, "mmproj": mmproj_p}


def _get_main_probe(probes: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(probes, dict):
        return {}
    return probes.get("model") or probes.get("qwen4") or {}


def _default_model_settings() -> dict[str, Any]:
    return {
        "kv_override": "auto",
        "max_context_override": {"coding": None, "blender3d": None},
        "vram_free_override": {"coding": None, "blender3d": None},
    }


def _normalize_vram_free_override(raw_ov: Any) -> dict[str, int | None]:
    out: dict[str, int | None] = {"coding": None, "blender3d": None}
    if isinstance(raw_ov, dict):
        for mk in ("coding", "blender3d"):
            v = raw_ov.get(mk)
            if v is not None and v != "":
                try:
                    iv = int(round(float(v)))
                    if 256 <= iv <= 65536:
                        out[mk] = iv
                except (TypeError, ValueError):
                    pass
    return out


def _ctx_bounds_for_mode(mode: str, model_id: str | None = None) -> tuple[int, int]:
    if model_id:
        spec = get_model_spec(model_id)
        return int(spec["ctx_min"]), int(spec["ctx_max"])
    if mode == "blender3d":
        return CTX_MIN_BLENDER, CTX_MAX_BLENDER
    return CTX_MIN_CODING, CTX_MAX_CODING


def _align_context_value(val: float, mode: str, model_id: str | None = None) -> int:
    lo, hi = _ctx_bounds_for_mode(mode, model_id=model_id)
    aligned = int(round(float(val) / CTX_STEP) * CTX_STEP)
    return max(lo, min(hi, aligned))


def _normalize_max_context_override(raw_ov: Any) -> dict[str, int | None]:
    out: dict[str, int | None] = {"coding": None, "blender3d": None}
    if isinstance(raw_ov, dict):
        for mk in ("coding", "blender3d"):
            v = raw_ov.get(mk)
            if v is not None and v != "" and str(v).lower() != "auto":
                try:
                    out[mk] = _align_context_value(float(v), mk)
                except (TypeError, ValueError):
                    pass
    return out


def _normalize_model_settings(raw: dict[str, Any] | None, model_id: str) -> dict[str, Any]:
    spec = get_model_spec(model_id)
    src = raw if isinstance(raw, dict) else {}
    kv_ov = str(src.get("kv_override") or "auto").lower()
    if kv_ov not in ("auto", *spec["supported_kv"]):
        kv_ov = "auto"
    ctx_ov_raw = _normalize_max_context_override(src.get("max_context_override"))
    ctx_ov = {
        mk: (_align_context_value(ctx_ov_raw[mk], mk, model_id=spec["id"]) if ctx_ov_raw.get(mk) is not None else None)
        for mk in ("coding", "blender3d")
    }
    vram_ov = _normalize_vram_free_override(src.get("vram_free_override"))
    return {
        "kv_override": kv_ov,
        "max_context_override": ctx_ov,
        "vram_free_override": vram_ov,
    }


def _extract_model_settings_by_id(
    saved: dict[str, Any] | None,
    active_id: str,
    prof: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Read per-model KV, context, and VRAM reserve overrides (with clean v1 migration)."""
    raw_map = saved.get("model_settings_by_id") if (isinstance(saved, dict) and isinstance(saved.get("model_settings_by_id"), dict)) else {}
    out: dict[str, dict[str, Any]] = {}
    for m in MODEL_CATALOG:
        mid = m["id"]
        if isinstance(raw_map.get(mid), dict):
            out[mid] = _normalize_model_settings(raw_map[mid], mid)
        else:
            out[mid] = _default_model_settings()
    # Migrate v1 pc_profile.json (no model_settings_by_id yet) into active model's settings
    if isinstance(prof, dict) and active_id not in raw_map:
        out[active_id] = _normalize_model_settings(prof, active_id)
    return out


def _extract_models_by_id(saved: dict[str, Any] | None) -> tuple[str, dict[str, dict[str, str]]]:
    """Read active_model_id and per-model path map from saved v1/v2 state."""
    if not isinstance(saved, dict):
        return DEFAULT_MODEL_ID, {
            m["id"]: _normalize_model_paths({}, m["id"]) for m in MODEL_CATALOG
        }
    active_id = normalize_model_id(saved.get("active_model_id"))
    by_id: dict[str, dict[str, str]] = {}
    raw_by_id = saved.get("models_by_id") if isinstance(saved.get("models_by_id"), dict) else {}
    for m in MODEL_CATALOG:
        mid = m["id"]
        if isinstance(raw_by_id.get(mid), dict):
            by_id[mid] = _normalize_model_paths(raw_by_id[mid], mid)
        else:
            by_id[mid] = _normalize_model_paths({}, mid)
    if isinstance(saved.get("models"), dict):
        cur_m = _normalize_model_paths(saved["models"], active_id)
        if any(cur_m[k] for k in ("model", "ngram", "mmproj")) or not by_id[active_id]["model"]:
            by_id[active_id] = cur_m
    return active_id, by_id


def _extract_variants_state(
    saved: dict[str, Any] | None,
    saved_prof: dict[str, Any] | None = None,
) -> tuple[str, str, list[dict[str, Any]]]:
    """Return (active_variant_id, active_model_id, variants_list), migrating v1/v2 saved state cleanly."""
    if not isinstance(saved, dict):
        return "", DEFAULT_MODEL_ID, []

    raw_variants = saved.get("variants")
    variants: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    if isinstance(raw_variants, list) and len(raw_variants) > 0:
        for rv in raw_variants:
            if not isinstance(rv, dict):
                continue
            raw_mid = str(rv.get("model_id") or "").strip().lower()
            if raw_mid and raw_mid not in MODEL_CATALOG_MAP:
                continue
            mid = normalize_model_id(raw_mid)
            models = _normalize_model_paths(rv.get("models"), mid)
            if not any(models.get(k) for k in ("model", "ngram", "mmproj")):
                continue
            raw_vid = str(rv.get("id") or "").strip()
            custom_lbl = str(rv.get("custom_label") or "").strip()[:64]
            if not raw_vid or raw_vid in seen_ids or not raw_vid.startswith(f"{mid}::"):
                vid = _make_variant_id(mid, models.get("model", ""), seen_ids, custom_lbl)
            else:
                vid = raw_vid
            seen_ids.add(vid)
            settings = _normalize_model_settings(rv.get("settings"), mid)
            variants.append({
                "id": vid,
                "model_id": mid,
                "custom_label": custom_lbl,
                "models": models,
                "settings": settings,
            })
    else:
        # Seamless migration from v1/v2 pc_profile.json (one variant per configured core model)
        prev_mid, models_by_id = _extract_models_by_id(saved)
        ms_by_id = _extract_model_settings_by_id(saved, prev_mid, saved_prof)
        for spec in MODEL_CATALOG:
            mid = spec["id"]
            mp = models_by_id.get(mid) or _normalize_model_paths({}, mid)
            if not any(mp.get(k) for k in ("model", "ngram", "mmproj")):
                continue
            vid = _make_variant_id(mid, mp.get("model", ""), seen_ids)
            seen_ids.add(vid)
            variants.append({
                "id": vid,
                "model_id": mid,
                "custom_label": "",
                "models": mp,
                "settings": _normalize_model_settings(ms_by_id.get(mid), mid),
            })

    # Resolve active_variant_id and active_model_id
    req_vid = str(saved.get("active_variant_id") or "").strip()
    active_v = next((v for v in variants if v["id"] == req_vid), None)
    if active_v is None:
        req_mid = normalize_model_id(saved.get("active_model_id"))
        active_v = next((v for v in variants if v["model_id"] == req_mid), None)
    if active_v is None and variants:
        active_v = variants[0]

    if active_v is not None:
        return active_v["id"], active_v["model_id"], variants
    return "", normalize_model_id(saved.get("active_model_id")), variants


def _sync_legacy_maps_from_variants(
    variants: list[dict[str, Any]],
    active_variant_id: str,
    active_model_id: str,
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, Any]]]:
    """Keep legacy models_by_id and model_settings_by_id synchronized from the active/first variant per core model."""
    models_by_id: dict[str, dict[str, str]] = {m["id"]: _normalize_model_paths({}, m["id"]) for m in MODEL_CATALOG}
    ms_by_id: dict[str, dict[str, Any]] = {m["id"]: _default_model_settings() for m in MODEL_CATALOG}
    # First pass: first variant of each core model
    for v in variants:
        mid = v["model_id"]
        if not models_by_id[mid].get("model"):
            models_by_id[mid] = _normalize_model_paths(v.get("models"), mid)
            ms_by_id[mid] = _normalize_model_settings(v.get("settings"), mid)
    # Second pass: active variant always wins for its core model
    act = next((v for v in variants if v["id"] == active_variant_id), None)
    if act is not None:
        mid = act["model_id"]
        models_by_id[mid] = _normalize_model_paths(act.get("models"), mid)
        ms_by_id[mid] = _normalize_model_settings(act.get("settings"), mid)
    return models_by_id, ms_by_id


def get_engine_config_path(mode: str, model_id: str | None = None) -> Path:
    """Return dedicated per-model engine JSON config path: terminal/strata-<slug>-<mode>.json."""
    mid = normalize_model_id(model_id if model_id is not None else get_active_model_id())
    spec = get_model_spec(mid)
    slug = str(spec.get("config_slug") or "qwen4")
    suffix = "blender3d" if mode == "blender3d" else "coding"
    return TERM_DIR / f"strata-{slug}-{suffix}.json"


def get_engine_config_paths(model_id: str | None = None) -> dict[str, Path]:
    mid = normalize_model_id(model_id if model_id is not None else get_active_model_id())
    return {
        "coding": get_engine_config_path("coding", mid),
        "blender3d": get_engine_config_path("blender3d", mid),
    }


def get_all_existing_engine_config_paths(mode: str) -> list[Path]:
    paths: list[Path] = []
    for m in MODEL_CATALOG:
        p = get_engine_config_path(mode, m["id"])
        if p.is_file() and p not in paths:
            paths.append(p)
    return paths


def get_app_version() -> dict[str, Any]:
    if APP_VERSION_FILE.is_file():
        try:
            return json.loads(APP_VERSION_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"app": "PolyStudio", "version": "1.0.0", "engine_version": "0.1.66"}
