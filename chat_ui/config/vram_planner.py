"""PACE context math, KV-cache sizing, VRAM budget bounds, and engine plan computation."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .catalog import (
    AUTO_CTX_LADDER,
    CTX_MIN_CODING,
    CTX_STEP,
    DEFAULT_PROFILE,
    ENGINE_CUDA12_DIR,
    ENGINE_CUDA13_DIR,
    GPU_FAMILY_MAP,
    RAM_OPTIONS_GB,
    TERM_DIR,
    VRAM_CAP_OPTIONS,
    VRAM_OPTIONS_GB,
    _align_context_value,
    _ctx_bounds_for_mode,
    _get_main_probe,
    _nearest_option,
    _normalize_max_context_override,
    _normalize_model_paths,
    _normalize_vram_free_override,
    get_model_spec,
    normalize_model_id,
)
from .gguf_probe import probe_gguf
from .hardware import _check_models_storage_warnings_i18n

import hw_analyzer  # noqa: E402

def max_reasoning_budget(max_context: int) -> int:
    """Strict B_max(C) <= C/4 ladder for Coding & Blender 3D modes (C >= 65 536)."""
    c = max(CTX_MIN_CODING, int(max_context or 131072))
    if c < 131072:
        return 16384
    if c < 262144:
        return 32768
    if c < 524288:
        return 65536
    return 131072


def compact_summary_cap(max_context: int) -> int:
    c = max(CTX_MIN_CODING, int(max_context or 131072))
    if c < 131072:
        return 2304
    return 2816


def pace_compaction_threshold(max_context: int, b_eff: int, policy: str = "auto") -> int:
    """Exact PACE v2 threshold formula matching terminal/serve/compactor.py."""
    c = max(CTX_MIN_CODING, int(max_context or 131072))
    b = max(0, min(int(b_eff or 0), max_reasoning_budget(c)))
    r_comp = 512 + compact_summary_cap(c)
    think_need = (b + 32 + 512) if b > 0 else 0
    theta_max = max(4096, c - max(think_need, r_comp) - 8)
    pol = str(policy or "auto").lower()
    if pol == "balanced":
        return min(int(0.80 * c), theta_max)
    if pol == "vram":
        return min(int(0.65 * c), theta_max)
    return theta_max


def kv_bytes_per_token(
    kv: str,
    model_id: str | None = None,
    q_info: dict[str, Any] | None = None,
) -> int:
    """Universal KV cache bytes/token formula derived from GGUF header geometry (or catalog fallback)."""
    k = str(kv or "").lower()
    spec = get_model_spec(model_id) if model_id else None
    geom = (q_info.get("kv_geometry") if isinstance(q_info, dict) else None) or (
        spec.get("default_kv_geometry") if isinstance(spec, dict) else None
    )
    arch = str(
        (q_info.get("arch") if isinstance(q_info, dict) else "")
        or (spec.get("arch") if isinstance(spec, dict) else "")
    ).lower()

    if isinstance(geom, dict) and int(geom.get("sum_k_elems") or 0) > 0 and int(geom.get("sum_v_elems") or 0) > 0:
        sk = int(geom["sum_k_elems"])
        sv = int(geom["sum_v_elems"])
        n_full = max(1, int(geom.get("full_layers") or 1))
        idx_dim = int(geom.get("indexer_key_length") or 0)

        if k == "nvfp4" or not k:
            # 16 values = 8 bytes packed fp4 + 1 byte E4M3 scale -> 9/16 B/elem
            base = int(round((sk + sv) * (9.0 / 16.0)))
        elif k == "q8_0":
            base = int(round((sk + sv) * (34.0 / 32.0)))
        elif k == "q4_0":
            base = int(round((sk + sv) * (18.0 / 32.0)))
        elif k == "fp8":
            base = sk + sv
        else:
            # fp16
            base = (sk + sv) * 2

        idx_bytes = 0
        if idx_dim > 0:
            # Qwen4 QSA indexer sits on the QSA full layers (full_layers - 1 when MTP layer is last)
            n_idx = max(1, n_full - 1) if arch == "qwen4exp" else n_full
            if k == "nvfp4" or not k:
                idx_bytes = n_idx * idx_dim
            elif k == "q8_0":
                idx_bytes = int(round(n_idx * idx_dim * 1.45))
            else:
                idx_bytes = int(round(n_idx * idx_dim * 1.40))
        return max(512, base + idx_bytes)

    # Last-resort fallback when neither GGUF nor catalog spec is available
    if k == "nvfp4" or not k:
        return 7616
    if k == "fp16":
        return 24320
    return 13824


def _compute_recommended_context(
    kv_bpt: int,
    avail_for_kv_and_exp_mib: float,
    routed_mib: float,
    native_max_ctx: int,
    mode: str,
    model_id: str | None = None,
) -> int:
    """Universal physics formula: size auto max_context so full KV stays within safe share of VRAM pool."""
    avail = max(512.0, float(avail_for_kv_and_exp_mib))
    surplus = avail - float(routed_mib)
    # If the whole model fits in VRAM with generous headroom, allow KV to use surplus;
    # otherwise keep full KV <= ~36% of the VRAM pool above dense core so >=64% stays for hot experts.
    if surplus >= 2048.0:
        target_kv_mib = max(avail * 0.36, surplus * 0.80)
    else:
        target_kv_mib = avail * 0.36

    raw_ctx = int((target_kv_mib * 1024.0 * 1024.0) / max(1, int(kv_bpt)))
    lo, hi = _ctx_bounds_for_mode(mode, model_id=model_id)
    eff_hi = min(hi, int(native_max_ctx or hi))
    auto_cap = min(eff_hi, 262144)

    rungs = [r for r in AUTO_CTX_LADDER if lo <= r <= auto_cap]
    if not rungs:
        return _align_context_value(min(max(raw_ctx, lo), auto_cap), mode, model_id=model_id)

    chosen = rungs[0]
    for r in rungs:
        if r <= raw_ctx * 1.04:
            chosen = r
        else:
            break
    return chosen


def normalize_profile(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        p = dict(DEFAULT_PROFILE)
        p["vram_free_override"] = {"coding": None, "blender3d": None}
        p["max_context_override"] = {"coding": None, "blender3d": None}
        return p
    vram_free_ov = _normalize_vram_free_override(raw.get("vram_free_override"))
    ctx_ov = _normalize_max_context_override(raw.get("max_context_override"))
    fam = str(raw.get("gpu_family") or "rtx_ampere")
    if fam not in GPU_FAMILY_MAP:
        fam = "rtx_ampere"
    vram_gb = _nearest_option(float(raw.get("vram_gb") or 8), VRAM_OPTIONS_GB)
    ram_gb = _nearest_option(float(raw.get("ram_gb") or 16), RAM_OPTIONS_GB)
    ram_type = "DDR5" if str(raw.get("ram_type") or "DDR4").upper() == "DDR5" else "DDR4"
    ram_ch = 1 if int(raw.get("ram_channels") or 2) == 1 else 2
    display_on_dgpu = bool(raw.get("display_on_dgpu", True))
    vram_mode = str(raw.get("vram_mode") or "max")
    if vram_gb < 16 or vram_mode not in ("max", "swap"):
        vram_mode = "max"
    cap_pct = int(raw.get("vram_cap_pct") or 80)
    if cap_pct not in VRAM_CAP_OPTIONS:
        cap_pct = 80
    kv_override = str(raw.get("kv_override") or "auto").lower()
    if kv_override not in ("auto", "nvfp4", "q8_0", "fp16"):
        kv_override = "auto"
    fam_info = GPU_FAMILY_MAP[fam]
    if kv_override == "nvfp4" and not fam_info["supports_nvfp4_kv"]:
        kv_override = "q8_0"
    raw_lbl = str(raw.get("label") or "").strip()
    if not raw_lbl or raw.get("preset") == "akim_pc":
        raw_lbl = f"{fam_info['label'].split(' (')[0]} {vram_gb} GB · {ram_gb} GB {ram_type} {ram_ch}ch"
    return {
        "preset": "custom",
        "label": raw_lbl,
        "gpu_family": fam,
        "gpu_name": str(raw.get("gpu_name") or fam_info["label"]),
        "vram_gb": vram_gb,
        "ram_gb": ram_gb,
        "ram_type": ram_type,
        "ram_channels": ram_ch,
        "display_on_dgpu": display_on_dgpu,
        "vram_mode": vram_mode,
        "vram_cap_pct": cap_pct,
        "kv_override": kv_override,
        "vram_free_override": vram_free_ov,
        "max_context_override": ctx_ov,
    }


def _align_up_step(val: float, step: int = 128) -> int:
    return int(((max(0, int(val)) + step - 1) // step) * step)


def _align_near_step(val: float, step: int = 128) -> int:
    return max(step, int(round(float(val) / step) * step))


def _resolve_vram_geometry(prof: dict[str, Any], hw_snap: dict[str, Any] | None) -> dict[str, Any]:
    """Resolve real usable VRAM, Windows DXGI budget, and display reserve geometry in strict MiB."""
    vram_nom_gb = int(prof.get("vram_gb") or 8)
    display_on_dgpu = bool(prof.get("display_on_dgpu", True))

    use_snap = False
    vs: dict[str, Any] = {}
    if isinstance(hw_snap, dict) and hw_snap.get("gpu"):
        vs = hw_snap.get("vram_summary") or {}
        snap_tot = int(vs.get("total_mib") or 0)
        if snap_tot > 0:
            snap_nom_gb = _nearest_option(snap_tot / 1024.0, VRAM_OPTIONS_GB)
            if snap_nom_gb == vram_nom_gb:
                use_snap = True

    if use_snap and int(vs.get("usable_mib") or 0) > 0:
        usable_mib = int(vs["usable_mib"])
        dxgi_budget_mib = int(vs.get("dxgi_budget_mib") or round(usable_mib * 0.903))
        dxgi_hidden_mib = max(0, usable_mib - dxgi_budget_mib)
        sys_used_mib = int(vs.get("system_used_mib") or 0)
        snap_min_res = int(vs.get("min_safe_vram_reserve_mib") or 384)
        snap_rec_res = int(vs.get("recommended_vram_reserve_mib") or 640)
    else:
        usable_mib = int(round(vram_nom_gb * 1024 * 0.97))
        dxgi_budget_mib = int(round(usable_mib * 0.903))
        dxgi_hidden_mib = max(0, usable_mib - dxgi_budget_mib)
        sys_used_mib = 0
        if vram_nom_gb <= 6:
            snap_min_res, snap_rec_res = 384, 384
        elif vram_nom_gb <= 8:
            snap_min_res, snap_rec_res = 384, 512
        elif vram_nom_gb <= 12:
            snap_min_res, snap_rec_res = 512, 640
        else:
            snap_min_res, snap_rec_res = 512, 768

    if display_on_dgpu:
        # Calibrated from real dGPU desktop telemetry (RTX 3060 12 GiB 1080p 144Hz):
        # 768 MiB reserve leaves ~160 MiB free after WDDM/DWM/apps/graphs; 1280 MiB leaves ~625 MiB safely.
        tier_min = 512 if vram_nom_gb <= 6 else (640 if vram_nom_gb <= 8 else 768)
        tier_rec = 768 if vram_nom_gb <= 6 else (1024 if vram_nom_gb <= 8 else 1280)
        if use_snap and hw_snap and hw_snap.get("display_on_dgpu"):
            min_dxgi_res = max(tier_min, snap_min_res)
            rec_dxgi_res = max(tier_rec, min_dxgi_res + 256, snap_rec_res)
        else:
            min_dxgi_res = tier_min
            rec_dxgi_res = tier_rec
    else:
        min_dxgi_res = 384
        rec_dxgi_res = 384

    return {
        "usable_mib": usable_mib,
        "usable_gib": round(usable_mib / 1024.0, 2),
        "dxgi_budget_mib": dxgi_budget_mib,
        "dxgi_budget_gib": round(dxgi_budget_mib / 1024.0, 2),
        "dxgi_hidden_mib": dxgi_hidden_mib,
        "system_used_mib": sys_used_mib,
        "display_on_dgpu": display_on_dgpu,
        "vram_physical_safe": not display_on_dgpu,
        "min_dxgi_res": min_dxgi_res,
        "rec_dxgi_res": rec_dxgi_res,
    }


def _translate_free_target_to_flags(
    free_target_mib: int,
    geom: dict[str, Any],
) -> tuple[bool, int]:
    """Translate desired real free VRAM (from usable_mib) into (use_vram_physical, --vram-reserve-mib)."""
    dxgi_hidden = int(geom["dxgi_hidden_mib"])
    vram_phys_safe = bool(geom["vram_physical_safe"])
    dxgi_threshold = dxgi_hidden + 384

    if vram_phys_safe and free_target_mib < (dxgi_threshold - 16):
        # Need --vram-physical to go above Windows' DXGI budget cap safely (only when displays are on iGPU)
        res_mib = max(384, int(round(free_target_mib / 32) * 32))
        return True, res_mib

    # Standard Windows DXGI coordination (always used on desktop dGPU displays, and for generous reserves on iGPU)
    res_mib = max(384, int(round((free_target_mib - dxgi_hidden) / 32) * 32))
    return False, res_mib


def _estimate_gpu_core_mib(
    q_info: dict[str, Any],
    kv: str,
    max_context: int,
    has_cyr_vocab: bool,
    vision_gpu: bool,
    vram_gb: int,
    model_id: str | None = None,
) -> tuple[int, float, int, float]:
    """Return (gpu_core_mib, routed_experts_mib, expert_slots_total, per_expert_mib) for any GGUF quant."""
    spec = get_model_spec(model_id)
    dense_mib = float(q_info.get("gpu_dense_mib") or 0.0)
    routed_mib = float(q_info.get("routed_experts_mib") or 0.0)
    slots_tot = int(q_info.get("expert_slots_total") or 0)
    per_exp = float(q_info.get("per_expert_mib") or 0.0)

    if dense_mib <= 0 or routed_mib <= 0:
        # Fallback estimation if GGUF hasn't been selected yet
        size_mib = float(q_info.get("size_mib") or round(spec["default_size_gib"] * 1024))
        dense_mib = max(1400.0, min(4200.0, size_mib * 0.122))
        routed_mib = max(4000.0, size_mib - dense_mib - min(1400.0, size_mib * 0.065))
        slots_tot = int(spec["default_slots_total"])
        per_exp = routed_mib / slots_tot

    if slots_tot <= 0:
        slots_tot = int(spec["default_slots_total"])
    if per_exp <= 0:
        per_exp = routed_mib / slots_tot

    kv_b_per_tok = kv_bytes_per_token(kv, model_id=spec["id"], q_info=q_info)
    kv_max_mib = (kv_b_per_tok * int(max_context or 131072)) / (1024.0 * 1024.0)
    # --vram-pool allocates KV lazily from 0 MiB as the conversation grows, evicting cold experts.
    # For startup core sizing use working KV up to 32 768 tokens (so large max_context never triggers false !fits).
    kv_working_mib = min(kv_max_mib, (kv_b_per_tok * 32768) / (1024.0 * 1024.0))
    draft_mib = (65.0 if has_cyr_vocab else 144.0) if spec["has_builtin_draft"] else 0.0
    runtime_mib = 480.0 if vram_gb <= 12 else 540.0
    # GPU vision uses elastic on-demand mode ("elastic": true), so it holds 0 MiB in steady-state VRAM core.
    vision_mib = 0.0

    gpu_core_mib = int(round(dense_mib + kv_working_mib + draft_mib + runtime_mib + vision_mib))
    return gpu_core_mib, routed_mib, slots_tot, per_exp


def _compute_vram_bounds(
    prof: dict[str, Any],
    geom: dict[str, Any],
    mode: str,
    gpu_core_mib: int,
    routed_mib: float,
) -> dict[str, Any]:
    """Single source of truth for (min_free_mib, recommended_free_mib, max_free_mib, full_fit_free_mib)."""
    is_blender = mode == "blender3d"
    usable_mib = int(geom["usable_mib"])
    dxgi_hidden = int(geom["dxgi_hidden_mib"])
    display_on_dgpu = bool(geom["display_on_dgpu"])
    vram_nom_gb = int(prof["vram_gb"])

    # 1. Mode-specific safe minimum & baseline recommended VRAM reserve
    if is_blender:
        if display_on_dgpu:
            min_res_b = _align_up_step(max(768, geom["min_dxgi_res"] + 256), 128)
            rec_res_b = _align_near_step(max(1280, geom["rec_dxgi_res"] + 512), 128)
            min_free_mib = dxgi_hidden + min_res_b
            rec_free_mib = dxgi_hidden + rec_res_b
        else:
            min_free_mib = 640 if vram_nom_gb <= 6 else 768
            if vram_nom_gb <= 8:
                # Balanced Blender VRAM reserve on hybrid 8 GiB laptops (DXGI reserve 384 MiB -> ~1152 MiB real free)
                rec_free_mib = _align_near_step(max(1152, dxgi_hidden + 384), 128)
            elif vram_nom_gb <= 12:
                rec_free_mib = _align_near_step(max(1536, dxgi_hidden + 512), 128)
            else:
                rec_free_mib = _align_near_step(max(2048, dxgi_hidden + 768), 128)
    else:
        if display_on_dgpu:
            min_free_mib = dxgi_hidden + _align_up_step(geom["min_dxgi_res"], 128)
            rec_free_mib = dxgi_hidden + _align_near_step(geom["rec_dxgi_res"], 128)
        else:
            min_free_mib = 384
            if vram_nom_gb <= 6:
                rec_free_mib = 512
            elif vram_nom_gb <= 12:
                rec_free_mib = 768
            else:
                rec_free_mib = 1024

    # If the user chose 16+ GiB swap cap in PC modal, reflect that exact free-VRAM baseline
    if vram_nom_gb >= 16 and prof.get("vram_mode") == "swap":
        cap_pct = int(prof.get("vram_cap_pct") or 80)
        if display_on_dgpu:
            swap_res = _align_near_step(max(384.0, usable_mib * (1.0 - cap_pct / 100.0) - dxgi_hidden), 512)
            swap_free = dxgi_hidden + swap_res
        else:
            swap_free = _align_near_step(usable_mib * (1.0 - cap_pct / 100.0), 512)
        rec_free_mib = max(rec_free_mib, swap_free)

    # 2. Hard physical upper limit: model core + at least 512 MiB working expert buffer MUST fit in VRAM
    hard_min_model_mib = gpu_core_mib + min(int(round(routed_mib)), 512)
    raw_max_free = usable_mib - hard_min_model_mib
    fits = raw_max_free >= min_free_mib

    full_model_vram_mib = int(round(gpu_core_mib + routed_mib + 128))
    full_fit_free_mib: int | None = None
    if usable_mib - full_model_vram_mib >= min_free_mib:
        raw_ff = usable_mib - full_model_vram_mib
        if display_on_dgpu:
            raw_ff_res = max(0, raw_ff - dxgi_hidden)
            step_ff = 128 if raw_ff_res < 1024 else (256 if raw_ff_res < 2048 else 512)
            ff_res = int((raw_ff_res // step_ff) * step_ff)
            full_fit_free_mib = max(min_free_mib, dxgi_hidden + ff_res)
        else:
            step_ff = 128 if raw_ff < 1024 else (256 if raw_ff < 2048 else 512)
            full_fit_free_mib = max(min_free_mib, (raw_ff // step_ff) * step_ff)
        # If the whole model fits with extra headroom, recommend the exact 100%-in-VRAM sweet spot
        if full_fit_free_mib > rec_free_mib:
            rec_free_mib = full_fit_free_mib

    if not fits:
        max_free_mib = min_free_mib
    elif display_on_dgpu:
        raw_max_res = max(0, raw_max_free - dxgi_hidden)
        max_step = 128 if raw_max_res < 1024 else (256 if raw_max_res < 2048 else (512 if raw_max_res < 6144 else 1024))
        max_res_mib = int((raw_max_res // max_step) * max_step)
        max_free_mib = max(min_free_mib, dxgi_hidden + max_res_mib)
    else:
        max_step = 128 if raw_max_free < 1024 else (256 if raw_max_free < 2048 else (512 if raw_max_free < 6144 else 1024))
        max_free_mib = max(min_free_mib, int((raw_max_free // max_step) * max_step))

    rec_free_mib = max(min_free_mib, min(max_free_mib, rec_free_mib))
    return {
        "min_free_mib": min_free_mib,
        "recommended_free_mib": rec_free_mib,
        "max_free_mib": max_free_mib,
        "full_fit_free_mib": full_fit_free_mib,
        "hard_min_model_mib": hard_min_model_mib,
        "fits": fits,
    }


def compute_vram_controls(
    profile_raw: dict[str, Any],
    models_probe: dict[str, Any] | None = None,
    hw_snapshot: dict[str, Any] | None = None,
    mode: str = "coding",
    plan: dict[str, Any] | None = None,
    model_id: str | None = None,
) -> dict[str, Any]:
    """Compute universal, quant-aware free-VRAM dropdown options & speed zones for coding or blender3d."""
    prof = normalize_profile(profile_raw)
    is_blender = mode == "blender3d"
    snap = hw_snapshot if hw_snapshot is not None else hw_analyzer.load_cached_snapshot()
    geom = _resolve_vram_geometry(prof, snap)

    q_info = _get_main_probe(models_probe)
    mid = normalize_model_id(
        model_id
        or (plan.get("model_id") if isinstance(plan, dict) else None)
        or q_info.get("detected_model_id")
    )
    if plan is None:
        plan = compute_engine_plan(
            prof,
            {
                "model": q_info.get("path", ""),
                "ngram": ((models_probe or {}).get("ngram") or {}).get("path", ""),
                "mmproj": ((models_probe or {}).get("mmproj") or {}).get("path", ""),
            },
            mode=mode,
            hw_snapshot=snap,
            probes_override=models_probe,
            model_id=mid,
        )

    has_cyr = bool(plan.get("draft_vocab_file") and Path(str(plan["draft_vocab_file"])).is_file())
    gpu_core_mib, routed_mib, slots_tot, per_exp = _estimate_gpu_core_mib(
        q_info=q_info,
        kv=str(plan.get("kv") or "nvfp4"),
        max_context=int(plan.get("max_context") or 131072),
        has_cyr_vocab=has_cyr,
        vision_gpu=bool(plan.get("vision_gpu")),
        vram_gb=int(prof["vram_gb"]),
        model_id=mid,
    )

    usable_mib = geom["usable_mib"]
    dxgi_hidden = geom["dxgi_hidden_mib"]
    display_on_dgpu = geom["display_on_dgpu"]
    vram_nom_gb = int(prof["vram_gb"])

    bounds = _compute_vram_bounds(prof, geom, mode, gpu_core_mib, routed_mib)
    min_free_mib = bounds["min_free_mib"]
    rec_free_mib = bounds["recommended_free_mib"]
    max_free_mib = bounds["max_free_mib"]
    full_fit_free_mib = bounds["full_fit_free_mib"]
    hard_min_model_mib = bounds["hard_min_model_mib"]
    fits = bounds["fits"]

    warning = ""
    warning_en = ""
    if not fits:
        q_lbl = str(q_info.get("quant") or "выбранного кванта")
        q_lbl_en = str(q_info.get("quant") or "selected quant")
        warning = (
            f"Ядро {q_lbl} с буферами требует минимум {round(hard_min_model_mib / 1024.0, 2)} ГиБ VRAM, "
            f"а на карте при минимальном резерве доступно {round(max(0, usable_mib - min_free_mib) / 1024.0, 2)} ГиБ. "
            "Для этой видеокарты нужен более лёгкий квант (например, IQ2 / IQ3_XXS)."
        )
        warning_en = (
            f"The {q_lbl_en} core + buffers require at least {round(hard_min_model_mib / 1024.0, 2)} GiB VRAM, "
            f"while only {round(max(0, usable_mib - min_free_mib) / 1024.0, 2)} GiB is available at minimum reserve. "
            "Use a smaller quantization (e.g. IQ2 / IQ3_XXS) for this GPU."
        )

    # 3. Build adaptive step grid between min_free_mib and max_free_mib.
    # For desktop dGPU (display_on_dgpu=True), step directly on clean --vram-reserve-mib numbers
    # (768, 1024, 1280, 1536, 2048...) offset by dxgi_hidden so dropdown labels show exact round reserves.
    grid: set[int] = {min_free_mib, rec_free_mib, max_free_mib}
    if full_fit_free_mib is not None and min_free_mib <= full_fit_free_mib <= max_free_mib:
        grid.add(full_fit_free_mib)

    if display_on_dgpu:
        cur_res = max(384, min_free_mib - dxgi_hidden)
        max_res = max(cur_res, max_free_mib - dxgi_hidden)
        while cur_res < max_res:
            grid.add(dxgi_hidden + cur_res)
            if cur_res < 1024:
                step = 128
            elif cur_res < 2048:
                step = 256
            elif cur_res < 6144:
                step = 512
            elif cur_res < 16384:
                step = 1024
            else:
                step = 2048
            nxt = ((cur_res // step) + 1) * step
            cur_res = nxt if nxt > cur_res else cur_res + step
    else:
        cur = min_free_mib
        while cur < max_free_mib:
            grid.add(cur)
            if cur < 1024:
                step = 128
            elif cur < 2048:
                step = 256
            elif cur < 6144:
                step = 512
            elif cur < 16384:
                step = 1024
            else:
                step = 2048
            nxt = ((cur // step) + 1) * step
            cur = nxt if nxt > cur else cur + step

    # Deduplicate points that map to identical visible reserve & engine flags,
    # keeping priority: rec_free_mib > min_free_mib / max_free_mib > smallest fm.
    def _grid_key(fm_val: int) -> tuple[bool, int]:
        if display_on_dgpu:
            return _translate_free_target_to_flags(fm_val, geom)
        return (False, fm_val)

    dedup_map: dict[tuple[bool, int], int] = {}
    prio_order = sorted(
        [g for g in grid if min_free_mib <= g <= max_free_mib],
        key=lambda g: (0 if g == rec_free_mib else (1 if g in (min_free_mib, max_free_mib) else 2), g),
    )
    for g in prio_order:
        k = _grid_key(g)
        if k not in dedup_map:
            dedup_map[k] = g
    grid = set(dedup_map.values())

    ov_val = (prof.get("vram_free_override") or {}).get(mode)
    if ov_val is not None:
        clamped_ov = max(min_free_mib, min(max_free_mib, int(ov_val)))
        # Snap legacy override to existing grid point if it translates to the exact same engine flags
        ov_flags = _translate_free_target_to_flags(clamped_ov, geom)
        matched_fm = (
            rec_free_mib
            if _translate_free_target_to_flags(rec_free_mib, geom) == ov_flags
            else next((g for g in sorted(grid) if _translate_free_target_to_flags(g, geom) == ov_flags), None)
        )
        if matched_fm is not None:
            clamped_ov = matched_fm
        else:
            grid.add(clamped_ov)
        current_free_mib = clamped_ov
        is_overridden = clamped_ov != rec_free_mib
    else:
        current_free_mib = rec_free_mib
        is_overridden = False

    ram_plan_mib = int(plan.get("ram_experts_mib") or 4608)
    # Effective host RAM capacity for cold experts (for display & speed-zone awareness)
    ram_nom_gb = int(prof.get("ram_gb") or 16)
    safe_ram_cap_mib = (
        max(0, int(round((ram_nom_gb - (10.5 if is_blender else 8.5)) * 1024)))
        if ram_plan_mib == -1
        else max(0, ram_plan_mib)
    )

    options: list[dict[str, Any]] = []
    for fm in sorted(grid):
        if fm < min_free_mib or fm > max_free_mib:
            continue
        model_vram_mib = max(0, usable_mib - fm)
        vram_exp_mib = min(routed_mib, max(0.0, float(model_vram_mib - gpu_core_mib)))
        vram_exp_pct = round(100.0 * vram_exp_mib / routed_mib, 1) if routed_mib > 0 else 100.0
        vram_slots = min(slots_tot, int(round(vram_exp_mib / per_exp))) if per_exp > 0 else 0
        cold_mib = max(0.0, routed_mib - vram_exp_mib)
        in_ram_mib = cold_mib if ram_plan_mib == -1 else min(cold_mib, float(safe_ram_cap_mib))
        on_ssd_mib = max(0.0, cold_mib - in_ram_mib)

        use_phys, eng_res = _translate_free_target_to_flags(fm, geom)

        # Speed zone classification (softened by 5% if 0 MiB goes to SSD)
        opt_thr = 30.0 if on_ssd_mib < 64.0 else 35.0
        mod_thr = 18.0 if on_ssd_mib < 64.0 else 25.0
        if vram_exp_pct >= 99.5:
            zone = "full_vram"
        elif vram_exp_pct >= opt_thr or (fm == min_free_mib and vram_nom_gb <= 6):
            zone = "optimal"
        elif vram_exp_pct >= mod_thr:
            zone = "moderate"
        else:
            zone = "slow"

        free_gib = round(fm / 1024.0, 2)
        mod_gib = round(model_vram_mib / 1024.0, 2)
        shown_res_mib = eng_res if display_on_dgpu else fm
        shown_res_gib = round(shown_res_mib / 1024.0, 2)
        is_rec = fm == rec_free_mib
        star = "★ " if is_rec else ""
        res_txt = f"{shown_res_mib:,}".replace(",", " ")
        res_txt_en = f"{shown_res_mib:,}"
        slots_txt = f"{vram_slots:,}".replace(",", " ")
        slots_txt_en = f"{vram_slots:,}"
        slots_tot_txt = f"{slots_tot:,}".replace(",", " ")
        slots_tot_txt_en = f"{slots_tot:,}"
        tag = ""
        tag_en = ""
        if is_rec:
            tag = " – баланс" if zone != "full_vram" else " – 100% в VRAM"
            tag_en = " – balanced" if zone != "full_vram" else " – 100% in VRAM"
        elif zone == "full_vram":
            tag = " – 100% в VRAM"
            tag_en = " – 100% in VRAM"

        label = f"{star}Резерв {res_txt} МиБ ({shown_res_gib:.2f} ГиБ) · ~{slots_txt} эксп. ({int(round(vram_exp_pct))}%){tag}"
        label_en = f"{star}Reserve {res_txt_en} MiB ({shown_res_gib:.2f} GiB) · ~{slots_txt_en} exp. ({int(round(vram_exp_pct))}%){tag_en}"

        mode_hint = (
            f"прямой режим VRAM (резерв {eng_res} МиБ)"
            if use_phys
            else (
                f"резерв движка {eng_res} МиБ + буфер WDDM {dxgi_hidden} МиБ (фактический остаток меньше на фон экрана и программ)"
                if display_on_dgpu
                else f"мягкий режим Windows (резерв {eng_res} МиБ + буфер {dxgi_hidden} МиБ)"
            )
        )
        mode_hint_en = (
            f"direct VRAM mode (reserve {eng_res} MiB)"
            if use_phys
            else (
                f"engine reserve {eng_res} MiB + WDDM buffer {dxgi_hidden} MiB (actual free VRAM is lower due to desktop/apps)"
                if display_on_dgpu
                else f"Windows soft budget (reserve {eng_res} MiB + buffer {dxgi_hidden} MiB)"
            )
        )
        if zone == "full_vram":
            detail = f"Модель ~{mod_gib:.2f} ГиБ целиком в VRAM ({slots_txt} из {slots_tot_txt} эксп., 100%) · ОЗУ и SSD не требуются · {mode_hint}."
            detail_en = f"Model ~{mod_gib:.2f} GiB fits 100% in VRAM ({slots_txt_en} / {slots_tot_txt_en} experts) · no RAM/SSD spillover · {mode_hint_en}."
        else:
            ram_gib = round(in_ram_mib / 1024.0, 2)
            ssd_gib = round(on_ssd_mib / 1024.0, 2)
            if on_ssd_mib >= 64.0:
                spill_txt = f"в ОЗУ ~{ram_gib:.2f} ГиБ, на SSD ~{ssd_gib:.2f} ГиБ"
                spill_txt_en = f"~{ram_gib:.2f} GiB in RAM, ~{ssd_gib:.2f} GiB on SSD"
            else:
                spill_txt = f"остаток ~{ram_gib:.2f} ГиБ целиком в ОЗУ (без SSD)"
                spill_txt_en = f"remaining ~{ram_gib:.2f} GiB fully in RAM (no SSD)"
            spd_txt = (
                "высокая скорость"
                if zone == "optimal"
                else ("умеренное снижение скорости" if zone == "moderate" else "сильное падение скорости – частая подгрузка экспертов")
            )
            spd_txt_en = (
                "high speed"
                if zone == "optimal"
                else ("moderate slowdown" if zone == "moderate" else "heavy slowdown – frequent expert swaps")
            )
            detail = f"Модель ~{mod_gib:.2f} ГиБ (~{slots_txt} из {slots_tot_txt} эксп., {vram_exp_pct:.0f}%) · {spill_txt} · {mode_hint} · {spd_txt}."
            detail_en = f"Model ~{mod_gib:.2f} GiB (~{slots_txt_en} / {slots_tot_txt_en} exp., {vram_exp_pct:.0f}%) · {spill_txt_en} · {mode_hint_en} · {spd_txt_en}."

        options.append({
            "free_mib": fm,
            "free_gib": free_gib,
            "display_reserve_mib": shown_res_mib,
            "display_reserve_gib": shown_res_gib,
            "model_vram_mib": model_vram_mib,
            "model_vram_gib": mod_gib,
            "vram_experts_slots": vram_slots,
            "vram_experts_pct": vram_exp_pct,
            "ram_experts_mib": int(round(in_ram_mib)),
            "ssd_experts_mib": int(round(on_ssd_mib)),
            "use_vram_physical": use_phys,
            "engine_reserve_mib": eng_res,
            "zone": zone,
            "is_recommended": is_rec,
            "label": label,
            "label_en": label_en,
            "detail": detail,
            "detail_en": detail_en,
        })

    display_min_mib = options[0]["display_reserve_mib"] if options else min_free_mib
    display_max_mib = options[-1]["display_reserve_mib"] if options else max_free_mib

    return {
        "mode": mode,
        "fits": fits,
        "warning": warning,
        "warning_en": warning_en,
        "usable_mib": usable_mib,
        "usable_gib": geom["usable_gib"],
        "dxgi_budget_mib": geom["dxgi_budget_mib"],
        "dxgi_hidden_mib": dxgi_hidden,
        "display_on_dgpu": display_on_dgpu,
        "vram_physical_safe": geom["vram_physical_safe"],
        "gpu_core_mib": gpu_core_mib,
        "routed_experts_mib": round(routed_mib, 1),
        "expert_slots_total": slots_tot,
        "ram_pool_mib": ram_plan_mib,
        "min_free_mib": min_free_mib,
        "max_free_mib": max_free_mib,
        "display_min_mib": display_min_mib,
        "display_max_mib": display_max_mib,
        "recommended_free_mib": rec_free_mib,
        "current_free_mib": current_free_mib,
        "is_overridden": is_overridden,
        "options": options,
    }


def _compute_expert_swaps(prof: dict[str, Any], snap: dict[str, Any] | None) -> int:
    """Choose --expert-swaps from the GPU's real max PCIe link to bypass cold-start Gen1 probe."""
    gen_max, w_cur, w_max = 0, 0, 0
    if isinstance(snap, dict) and isinstance(snap.get("gpu"), dict):
        g = snap["gpu"]
        gen_max = int(g.get("pcie_gen_max") or 0)
        w_cur = int(g.get("pcie_width_current") or 0)
        w_max = int(g.get("pcie_width_max") or 0)
    if gen_max > 0:
        eff_w = w_cur if (w_cur > 0 and w_max > 0 and w_cur < w_max) else (w_max or w_cur or 16)
        per_lane_eff = {1: 0.20, 2: 0.40, 3: 0.80, 4: 1.60, 5: 3.20, 6: 6.40}.get(gen_max, 1.60)
        eff_gbps = per_lane_eff * eff_w
        if eff_gbps >= 42.0:
            return 64
        if eff_gbps >= 20.0:
            return 32
        if eff_gbps >= 10.0:
            return 16
        return 8
    fam = str(prof.get("gpu_family") or "rtx_ampere")
    if fam in ("rtx_blackwell", "rtx_ada", "rtx_ampere"):
        return 32
    return 16


def compute_engine_plan(
    profile_raw: dict[str, Any],
    models_raw: dict[str, str] | None = None,
    mode: str = "coding",
    phys_cores: int | None = None,
    hw_snapshot: dict[str, Any] | None = None,
    probes_override: dict[str, Any] | None = None,
    model_id: str | None = None,
) -> dict[str, Any]:
    """Compute exact strata-poly arguments, env, vision settings, warnings and summary."""
    prof = normalize_profile(profile_raw)
    inferred_mid = model_id
    if not inferred_mid and probes_override:
        inferred_mid = _get_main_probe(probes_override).get("detected_model_id") or None
    mid = normalize_model_id(inferred_mid)
    spec = get_model_spec(mid)

    models = _normalize_model_paths(models_raw, mid)
    if probes_override:
        q_info = _get_main_probe(probes_override)
        n_info = probes_override.get("ngram") or {}
        m_info = probes_override.get("mmproj") or {}
    else:
        q_info = probe_gguf(models["model"], "model", model_id=mid) if models["model"] else {}
        n_info = probe_gguf(models["ngram"], "ngram", model_id=mid) if (spec["has_ngram"] and models["ngram"]) else {}
        m_info = probe_gguf(models["mmproj"], "mmproj", model_id=mid) if models["mmproj"] else {}

    has_ngram_file = bool(spec["has_ngram"] and models["ngram"])
    has_mmproj_file = bool(models["mmproj"])
    model_gb = float(q_info.get("size_gib") or spec["default_size_gib"])
    ple_gb = float(n_info.get("size_gib") or 20.27)
    quant_label = str(q_info.get("quant") or spec["default_quant"])

    # Use real GGUF tensor sizes when available; fallback to proportional estimate
    if float(q_info.get("gpu_dense_mib") or 0) > 0 and float(q_info.get("routed_experts_mib") or 0) > 0:
        dense_gb = (float(q_info["gpu_dense_mib"]) + 550.0) / 1024.0
        experts_gb = float(q_info["routed_experts_mib"]) / 1024.0
    else:
        dense_gb = min(4.3, max(2.1, 2.2 + max(0.0, (model_gb - 12.0) * 0.08)))
        experts_gb = max(5.6, model_gb - dense_gb)

    snap_for_geom = hw_snapshot if hw_snapshot is not None else hw_analyzer.load_cached_snapshot()
    vram_free_ov = (prof.get("vram_free_override") or {}).get(mode)
    ctx_ov = (prof.get("max_context_override") or {}).get(mode)

    fam = GPU_FAMILY_MAP[prof["gpu_family"]]
    cuda_major = int(fam["cuda"])
    engine_dir = ENGINE_CUDA12_DIR if cuda_major == 12 else ENGINE_CUDA13_DIR
    engine_installed = (engine_dir / "strata-poly.exe").is_file()
    vram_gb = int(prof["vram_gb"])
    ram_gb = int(prof["ram_gb"])
    ram_type = prof["ram_type"]
    ram_ch = int(prof["ram_channels"])
    display_on_dgpu = bool(prof["display_on_dgpu"])
    vram_mode = prof["vram_mode"]
    vram_cap_pct = int(prof["vram_cap_pct"])
    is_blender = mode == "blender3d"

    warnings: list[str] = []
    warnings_en: list[str] = []

    if not engine_installed:
        if cuda_major == 12:
            warnings.append("Не найден CUDA 12 движок (terminal/engine-poly-cuda12/strata-poly.exe) для GTX Pascal.")
            warnings_en.append("CUDA 12 engine not found (terminal/engine-poly-cuda12/strata-poly.exe) for GTX Pascal.")
        else:
            warnings.append("Не найден CUDA 13 движок (terminal/engine-poly/strata-poly.exe).")
            warnings_en.append("CUDA 13 engine not found (terminal/engine-poly/strata-poly.exe).")

    # Resolve target NVIDIA GPU index on multi-GPU systems (when snapshot matches selected VRAM tier)
    gpu_index = 0
    if isinstance(snap_for_geom, dict) and isinstance(snap_for_geom.get("gpu"), dict):
        sgpu = snap_for_geom["gpu"]
        stot = int(sgpu.get("vram_total_mib") or 0)
        if stot > 0 and _nearest_option(stot / 1024.0, VRAM_OPTIONS_GB) == vram_gb:
            gpu_index = int(sgpu.get("index") or 0)

    # 1. Effective VRAM tier (Vision GPU/CPU is decided after real free-VRAM target is resolved)
    if vram_gb >= 16 and vram_mode == "swap":
        eff_vram_gb = round(vram_gb * (vram_cap_pct / 100.0), 2)
    else:
        eff_vram_gb = float(vram_gb)
    if display_on_dgpu and vram_gb <= 6:
        warnings.append("На 6 ГиБ VRAM при мониторе в дискретной GPU закрывай лишние вкладки браузера и игры перед запуском.")
        warnings_en.append("On 6 GB VRAM with the display wired to the dGPU, close heavy browser tabs and games before starting.")

    # 2. KV format selection for Qwen4-35B-A3B (q4_0 is strictly banned due to quality drop; only nvfp4 / q8_0 / fp16)
    kv_ov = str(prof.get("kv_override") or "auto").lower()
    if fam["supports_nvfp4_kv"]:
        if eff_vram_gb > 16.5 and eff_vram_gb >= (model_gb + 4.5):
            kv = "q8_0"
        else:
            kv = "nvfp4"
    else:
        # Turing (RTX 20 / GTX 16) and Pascal (GTX 10): --kv nvfp4 requires SM80+; use lossless q8_0
        kv = "q8_0"

    if kv_ov in ("nvfp4", "q8_0", "fp16"):
        if kv_ov == "nvfp4" and not fam["supports_nvfp4_kv"]:
            kv = "q8_0"
        else:
            kv = kv_ov

    # 3. Unified VRAM bounds & flag translation (single source of truth shared with YourPC dropdown)
    # Note: gpu_core_mib uses 32K working KV (constant for any max_context >= 65536), so bounds are computed cleanly first.
    draft_vocab_path = TERM_DIR / "data" / "draft_vocab_cyrillic.bin"
    use_draft_head = bool(spec["has_builtin_draft"])
    use_draft_vocab = bool(spec["has_builtin_draft"] and draft_vocab_path.is_file())
    geom = _resolve_vram_geometry(prof, snap_for_geom)
    kv_bpt = kv_bytes_per_token(kv, model_id=mid, q_info=q_info)
    native_max_ctx = int(q_info.get("context_length") or spec["ctx_max"] or 262144)
    gpu_core_mib, routed_mib, _slots_tot, _per_exp = _estimate_gpu_core_mib(
        q_info=q_info,
        kv=kv,
        max_context=max(65536, min(native_max_ctx, 131072)),
        has_cyr_vocab=use_draft_vocab,
        vision_gpu=False,
        vram_gb=vram_gb,
        model_id=mid,
    )
    bounds = _compute_vram_bounds(prof, geom, mode, gpu_core_mib, routed_mib)
    if vram_free_ov is not None:
        target_free_mib = max(bounds["min_free_mib"], min(bounds["max_free_mib"], int(vram_free_ov)))
    else:
        target_free_mib = bounds["recommended_free_mib"]
    vram_physical, vram_reserve_mib = _translate_free_target_to_flags(target_free_mib, geom)

    # 3b. Universal physics-based auto max_context from real GGUF kv_bytes_per_token and available VRAM pool
    kv_working_mib = (kv_bpt * 32768) / (1024.0 * 1024.0)
    avail_for_kv_and_exp_mib = max(
        512.0,
        float(geom["usable_mib"] - target_free_mib - max(0.0, gpu_core_mib - kv_working_mib)),
    )
    rec_max_context = _compute_recommended_context(
        kv_bpt=kv_bpt,
        avail_for_kv_and_exp_mib=avail_for_kv_and_exp_mib,
        routed_mib=routed_mib,
        native_max_ctx=native_max_ctx,
        mode=mode,
        model_id=mid,
    )
    max_context = _align_context_value(ctx_ov, mode, model_id=mid) if ctx_ov is not None else rec_max_context
    kv_max_gib = round((kv_bpt * max_context) / (1024.0 ** 3), 2)

    # Decide Vision GPU vs CPU dynamically from real available VRAM after user's reserve and model size
    avail_model_vram_mib = max(0, int(geom["usable_mib"]) - int(target_free_mib))
    fits_100_with_vision = (avail_model_vram_mib >= (gpu_core_mib + routed_mib)) and (int(target_free_mib) >= 2048)
    large_pool_with_room = (
        avail_model_vram_mib >= 16384
        and (avail_model_vram_mib - gpu_core_mib) >= 14336
        and int(target_free_mib) >= 1024
    )
    vision_gpu = bool(
        has_mmproj_file
        and vram_gb >= 24
        and vram_mode == "max"
        and cuda_major == 13
        and (fits_100_with_vision or large_pool_with_room)
    )

    # 4. Cold experts estimate (computed AFTER real target_free_mib / override) + PLE + RAM experts budget
    vram_for_experts_gb = max(0.4, (geom["usable_mib"] - target_free_mib - gpu_core_mib) / 1024.0)
    cold_experts_gb = max(0.0, (routed_mib / 1024.0) - vram_for_experts_gb)
    os_headroom_gb = 8.5 if not is_blender else 10.5

    # Qwen4 n-gram PLE table (~20.3 GiB) is mandatory and streams directly from SSD (--ple-direct)
    ple_direct = True

    if ram_gb <= 8:
        warnings.append(f"8 ГиБ RAM – ниже минимума для {spec['label']} (рекомендуется 16+ ГиБ). Будет активный своп с SSD.")
        warnings_en.append(f"8 GB RAM is below the recommended 16 GB+ minimum for {spec['label']}. Expect active SSD paging.")
        ram_experts_mib = 2048 if not is_blender else 1536
        cold_pool = True
        checkpoint_dtype = "bf16"
        prompt_cache = 6
        prompt_cache_every = 4096
        ple_cache_rows = 131072
        conv_cache_min_free_mib = 768   # soft_floor = 960 MiB
    elif ram_gb <= 16:
        max_cap = 4608 if not is_blender else 4096
        cold_pool = True
        checkpoint_dtype = "bf16"
        prompt_cache = 10
        prompt_cache_every = 4096
        if cold_experts_gb <= 0.3:
            ram_experts_mib = 2048
        else:
            ram_experts_mib = min(max_cap, max(3072, int(round((cold_experts_gb + 0.5) * 1024 / 256) * 256)))
        ple_cache_rows = (524288 if not is_blender else 262144) if ple_direct else 0
        conv_cache_min_free_mib = 800   # soft_floor = 1000 MiB (prevents continuous 1600 MiB trim thrashing on 16 GiB)
        if model_gb >= 19.0 and eff_vram_gb <= 8.5:
            warnings.append(
                f"Квант {quant_label} ({model_gb:.2f} ГиБ) тяжеловат для 16 ГиБ RAM + {vram_gb} ГиБ VRAM – часть экспертов будет подгружаться с SSD. Для макс. скорости лучше более лёгкий квант."
            )
            warnings_en.append(
                f"Quant {quant_label} ({model_gb:.2f} GB) is heavy for 16 GB RAM + {vram_gb} GB VRAM — some experts will stream from SSD. A lighter quant will run faster."
            )
    elif ram_gb <= 24:
        max_cap = 12288 if not is_blender else 10240
        cold_pool = False
        checkpoint_dtype = "bf16"
        prompt_cache = 10
        prompt_cache_every = 4096
        if cold_experts_gb <= (max_cap / 1024.0 - 0.5):
            ram_experts_mib = -1
        else:
            ram_experts_mib = max_cap
        ple_cache_rows = 524288 if ple_direct else 0
        conv_cache_min_free_mib = 1536
    else:
        cold_pool = False
        checkpoint_dtype = "bf16"
        prompt_cache = 10
        prompt_cache_every = 4096
        avail_for_cold = ram_gb - os_headroom_gb
        if avail_for_cold >= cold_experts_gb + 1.5:
            ram_experts_mib = -1
        else:
            ram_experts_mib = max(8192, int(round(max(8.0, avail_for_cold) * 1024 / 512) * 512))
        ple_cache_rows = (524288 if is_blender else 1048576) if ple_direct else 0
        conv_cache_min_free_mib = 2048

    if phys_cores is None:
        if isinstance(snap_for_geom, dict) and (snap_for_geom.get("cpu") or {}).get("physical_cores"):
            phys_cores = int(snap_for_geom["cpu"]["physical_cores"])
    # 5. CPU threads & IO threads scaled by DDR4/DDR5 and single/dual channel bandwidth
    cores_p = phys_cores if (phys_cores and phys_cores > 0) else max(4, (os.cpu_count() or 8) // 2)
    if ram_type == "DDR4" and ram_ch == 1:
        thr_cap, io_threads = 6, 12
    elif ram_type == "DDR4" and ram_ch == 2:
        thr_cap, io_threads = 8, 16
    elif ram_type == "DDR5" and ram_ch == 1:
        thr_cap, io_threads = 8, 16
    else:
        # DDR5 dual channel
        thr_cap, io_threads = 14, 24
    threads = max(4, min(cores_p, thr_cap))
    vision_threads = max(4, min(os.cpu_count() or 8, 16))

    # 6. Prefill staging, PCIe swap queue & draft head + model storage checks
    stage_ring = 1 if eff_vram_gb >= 8.0 else 0
    stage_next = 1 if (fam["supports_stage_next"] and eff_vram_gb >= 8.0 and cold_experts_gb > 1.0) else 0
    expert_swaps = _compute_expert_swaps(prof, snap_for_geom)
    vision_unload_after_encode = (not vision_gpu) and (ram_gb <= 16)

    if cuda_major == 12:
        warnings.append("GTX Pascal (sm_61) использует CUDA 12 движок (требуется драйвер NVIDIA >= 528, рекомендуется >= 576).")
        warnings_en.append("GTX Pascal (sm_61) uses the CUDA 12 engine (requires NVIDIA driver >= 528, >= 576 recommended).")
    st_w_ru, st_w_en = _check_models_storage_warnings_i18n(models, snap_for_geom, model_id=mid)
    warnings.extend(st_w_ru)
    warnings_en.extend(st_w_en)

    vram_mode_txt = f"лимит {vram_cap_pct}% ({eff_vram_gb:.1f} ГиБ)" if (vram_gb >= 16 and vram_mode == "swap") else f"максимум ({vram_gb} ГиБ)"
    vram_mode_txt_en = f"cap {vram_cap_pct}% ({eff_vram_gb:.1f} GiB)" if (vram_gb >= 16 and vram_mode == "swap") else f"max ({vram_gb} GiB)"
    ram_exp_txt = "все холодные эксперты (-1)" if ram_experts_mib == -1 else f"{ram_experts_mib} МиБ"
    ram_exp_txt_en = "all cold experts (-1)" if ram_experts_mib == -1 else f"{ram_experts_mib} MiB"
    if cold_pool:
        ram_exp_txt += " (Cold Pool)"
        ram_exp_txt_en += " (Cold Pool)"
    if ple_direct:
        ram_line_ru = f"RAM-эксперты: {ram_exp_txt} · PLE direct (SSD, кэш {ple_cache_rows // 1024}K строк)"
        ram_line_en = f"RAM experts: {ram_exp_txt_en} · PLE direct (SSD, {ple_cache_rows // 1024}K row cache)"
    else:
        ram_line_ru = f"RAM-эксперты: {ram_exp_txt}"
        ram_line_en = f"RAM experts: {ram_exp_txt_en}"
    if has_mmproj_file:
        vis_txt = "GPU (по запросу, elastic)" if vision_gpu else "CPU (0 МиБ VRAM)"
        vis_txt_en = "GPU (on-demand, elastic)" if vision_gpu else "CPU (0 MiB VRAM)"
    else:
        vis_txt = "отключён (mmproj не выбран)"
        vis_txt_en = "disabled (no mmproj)"

    ctx_txt = f"{max_context:,}".replace(",", " ")
    ctx_txt_en = f"{max_context:,}"
    summary = [
        f"Движок: CUDA {cuda_major} · GPU: {fam['label']} ({vram_mode_txt})",
        f"KV-кэш: {kv} · Контекст: {ctx_txt} ток. · {'прямой режим VRAM' if vram_physical else 'бюджет Windows'} (резерв {vram_reserve_mib} МиБ)",
        ram_line_ru,
        f"CPU потоки: {threads} ({ram_type} {ram_ch}ch) · Vision: {vis_txt}",
    ]
    summary_en = [
        f"Engine: CUDA {cuda_major} · GPU: {fam['label']} ({vram_mode_txt_en})",
        f"KV cache: {kv} · Context: {ctx_txt_en} tok · {'direct VRAM mode' if vram_physical else 'Windows budget'} (reserve {vram_reserve_mib} MiB)",
        ram_line_en,
        f"CPU threads: {threads} ({ram_type} {ram_ch}ch) · Vision: {vis_txt_en}",
    ]

    return {
        "preset": prof["preset"],
        "model_id": mid,
        "model_label": spec["label"],
        "model_short_label": spec["short_label"],
        "arch": spec["arch"],
        "has_ngram": bool(spec["has_ngram"]),
        "has_ngram_file": has_ngram_file,
        "vision_enabled": has_mmproj_file,
        "gpu_index": gpu_index,
        "cuda": cuda_major,
        "engine_dir": str(engine_dir),
        "engine_installed": engine_installed,
        "kv": kv,
        "kv_bytes_per_tok": kv_bpt,
        "kv_max_gib": kv_max_gib,
        "avail_for_kv_and_exp_mib": round(avail_for_kv_and_exp_mib, 1),
        "max_context": max_context,
        "recommended_max_context": rec_max_context,
        "native_max_context": native_max_ctx,
        "vram_pool": True,
        "vram_physical": vram_physical,
        "vram_reserve_mib": vram_reserve_mib,
        "ram_experts_mib": ram_experts_mib,
        "cold_pool": cold_pool,
        "checkpoint_dtype": checkpoint_dtype,
        "prompt_cache": prompt_cache,
        "prompt_cache_every": prompt_cache_every,
        "ple_direct": ple_direct,
        "ple_cache_rows": ple_cache_rows,
        "ple_ahead": ple_direct,
        "io_threads": io_threads,
        "lookup_aimd": True,
        "stage_ring": stage_ring,
        "stage_next": stage_next,
        "expert_swaps": expert_swaps,
        "draft_head_q4": use_draft_head,
        "draft_vocab_file": str(draft_vocab_path) if use_draft_vocab else None,
        "conv_cache_min_free_mib": conv_cache_min_free_mib,
        "threads": threads,
        "vision_gpu": vision_gpu,
        "vision_threads": vision_threads,
        "vision_unload_after_encode": vision_unload_after_encode,
        "quant": quant_label,
        "model_gb": model_gb,
        "ple_gb": ple_gb,
        "eff_vram_gb": eff_vram_gb,
        "warnings": warnings,
        "warnings_en": warnings_en,
        "summary": summary,
        "summary_en": summary_en,
    }


def compute_context_controls(
    profile_raw: dict[str, Any],
    models_probe: dict[str, Any] | None = None,
    hw_snapshot: dict[str, Any] | None = None,
    mode: str = "coding",
    plan: dict[str, Any] | None = None,
    vram_ctrl: dict[str, Any] | None = None,
    model_id: str | None = None,
) -> dict[str, Any]:
    """Compute per-mode custom context metadata, KV memory impact, B_max(C), and auto-compact threshold."""
    prof = normalize_profile(profile_raw)
    snap = hw_snapshot if hw_snapshot is not None else hw_analyzer.load_cached_snapshot()
    q_info = _get_main_probe(models_probe)
    mid = normalize_model_id(
        model_id
        or (plan.get("model_id") if isinstance(plan, dict) else None)
        or q_info.get("detected_model_id")
    )
    spec = get_model_spec(mid)
    if plan is None:
        plan = compute_engine_plan(
            prof,
            {
                "model": q_info.get("path", ""),
                "ngram": ((models_probe or {}).get("ngram") or {}).get("path", ""),
                "mmproj": ((models_probe or {}).get("mmproj") or {}).get("path", ""),
            },
            mode=mode,
            hw_snapshot=snap,
            probes_override=models_probe,
            model_id=mid,
        )
    if vram_ctrl is None:
        vram_ctrl = compute_vram_controls(prof, models_probe, snap, mode=mode, plan=plan, model_id=mid)

    min_ctx, max_ctx = _ctx_bounds_for_mode(mode, model_id=mid)
    rec_ctx = _align_context_value(int(plan.get("recommended_max_context") or plan.get("max_context") or 131072), mode, model_id=mid)
    ov_val = (prof.get("max_context_override") or {}).get(mode)
    cur_ctx = _align_context_value(ov_val, mode, model_id=mid) if ov_val is not None else rec_ctx
    is_overridden = ov_val is not None and cur_ctx != rec_ctx

    kv_fmt = str(plan.get("kv") or "nvfp4").lower()
    kv_bpt = int(plan.get("kv_bytes_per_tok") or kv_bytes_per_token(kv_fmt, model_id=mid, q_info=q_info))
    kv_max_mib = round((kv_bpt * cur_ctx) / (1024.0 * 1024.0), 1)
    kv_max_gib = round(kv_max_mib / 1024.0, 2)

    routed_mib = float(vram_ctrl.get("routed_experts_mib") or 12100.0)
    slots_tot = int(vram_ctrl.get("expert_slots_total") or spec["default_slots_total"])
    per_exp_mib = routed_mib / slots_tot if slots_tot > 0 else 1.15
    kv_evicted_slots = int(round(kv_max_mib / per_exp_mib)) if per_exp_mib > 0 else 0

    usable_mib = int(vram_ctrl.get("usable_mib") or 7900)
    free_mib = int(vram_ctrl.get("current_free_mib") or 768)
    core_mib = int(vram_ctrl.get("gpu_core_mib") or 2200)
    # Remove the 32K working KV already embedded in core_mib so full kv_max_mib isn't double-counted
    kv_working_mib = min(kv_max_mib, (kv_bpt * 32768) / (1024.0 * 1024.0))
    avail_for_exp_mib = max(256.0, float(usable_mib - free_mib - max(0.0, core_mib - kv_working_mib)))

    b_max = max_reasoning_budget(cur_ctx)
    b_def = min(12288, b_max)
    theta_def = pace_compaction_threshold(cur_ctx, b_def, "auto")

    warning = ""
    warning_en = ""
    if kv_max_mib > avail_for_exp_mib * 0.50:
        pct_ev = min(100, int(round(100.0 * kv_max_mib / avail_for_exp_mib)))
        warning = (
            f"При полном заполнении {cur_ctx:,} ток. KV-кэш ({kv_fmt}) займёт ~{kv_max_gib:.2f} ГиБ "
            f"и вытеснит ~{pct_ev}% VRAM-экспертов в ОЗУ (ускорение сохраняется на пустом/среднем чате)."
        ).replace(",", " ")
        warning_en = (
            f"At full {cur_ctx:,} tokens, the KV cache ({kv_fmt}) takes ~{kv_max_gib:.2f} GiB "
            f"and evicts ~{pct_ev}% of VRAM experts to RAM (short and medium chats stay fast)."
        )

    return {
        "mode": mode,
        "model_id": mid,
        "min_ctx": min_ctx,
        "max_ctx": max_ctx,
        "step": CTX_STEP,
        "recommended_ctx": rec_ctx,
        "current_ctx": cur_ctx,
        "is_overridden": is_overridden,
        "quick_presets": list(spec["ctx_quick_presets"]),
        "kv_format": kv_fmt,
        "kv_bytes_per_tok": kv_bpt,
        "kv_max_mib": kv_max_mib,
        "kv_max_gib": kv_max_gib,
        "kv_evicted_slots": kv_evicted_slots,
        "per_expert_mib": round(per_exp_mib, 4),
        "avail_for_experts_mib": round(avail_for_exp_mib, 1),
        "max_reasoning_budget": b_max,
        "default_reasoning_budget": b_def,
        "auto_compact_threshold_default": theta_def,
        "warning": warning,
        "warning_en": warning_en,
    }
