"""Setup state validation, model/variant CRUD, and VRAM/context override workflows."""
from __future__ import annotations

import json
import time
from typing import Any

from .catalog import (
    DEFAULT_MODEL_ID,
    ENGINE_BLENDER_CFG,
    ENGINE_CODING_CFG,
    MODEL_CATALOG,
    _align_context_value,
    _default_model_settings,
    _derive_variant_short_name,
    _extract_variants_state,
    _make_variant_id,
    _model_check_keys,
    _norm_win_path,
    _normalize_model_paths,
    _normalize_model_settings,
    _sync_legacy_maps_from_variants,
    get_app_version,
    get_engine_config_path,
    get_engine_config_paths,
    get_model_spec,
    load_saved_state,
    normalize_model_id,
    save_state,
)
from .gguf_probe import _probe_model_set
from .hardware import _hardware_summary_from_snapshot
from .strata_builder import (
    _build_strata_config,
    _extract_models_from_existing_cfg,
    _merge_user_preserved_fields,
    _write_model_engine_configs,
)
from .vram_planner import (
    compute_context_controls,
    compute_engine_plan,
    compute_vram_controls,
    normalize_profile,
)

import hw_analyzer  # noqa: E402

def _build_variants_summary(
    prof: dict[str, Any],
    variants: list[dict[str, Any]],
    active_variant_id: str,
    phys_cores: int | None,
    hw_snap: dict[str, Any],
    active_plan_coding: dict[str, Any] | None = None,
    active_plan_blender: dict[str, Any] | None = None,
    active_probes: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Evaluate every saved variant on disk and return:
    (all_variants_payload, configured_variants, broken_variants, configured_models_legacy, broken_models_legacy).
    """
    all_payload: list[dict[str, Any]] = []
    configured_variants: list[dict[str, Any]] = []
    broken_variants: list[dict[str, Any]] = []

    catalog_order = {m["id"]: idx for idx, m in enumerate(MODEL_CATALOG)}
    ordered_vars = sorted(
        enumerate(variants),
        key=lambda iv: (catalog_order.get(iv[1]["model_id"], 999), iv[0]),
    )

    for _, v in ordered_vars:
        vid = v["id"]
        mid = v["model_id"]
        spec = get_model_spec(mid)
        mp = _normalize_model_paths(v.get("models"), mid)
        ms = _normalize_model_settings(v.get("settings"), mid)
        custom_lbl = str(v.get("custom_label") or "").strip()
        pr = active_probes if (vid == active_variant_id and active_probes is not None) else _probe_model_set(mp, mid)
        chk = _model_check_keys(spec)
        miss = [k for k in chk if not (pr.get(k) or {}).get("valid")]
        is_valid = len(miss) == 0 and bool(mp.get("model"))

        main_pr = pr.get("model") or {}
        quant = str(main_pr.get("quant") or "")
        auto_short = _derive_variant_short_name(mp.get("model", ""), spec, quant=quant)
        variant_name = custom_lbl or auto_short
        display_label = f"{spec['label']} · {variant_name}" if variant_name else spec["label"]

        base_entry: dict[str, Any] = {
            "id": vid,
            "model_id": mid,
            "label": spec["label"],
            "short_label": spec["short_label"],
            "variant_name": variant_name,
            "custom_label": custom_lbl,
            "display_label": display_label,
            "arch": spec["arch"],
            "family_id": spec["family_id"],
            "generation_id": spec["generation_id"],
            "quant": quant,
            "models": mp,
            "settings": ms,
            "probes": pr,
            "valid": is_valid,
            "missing": miss,
            "has_vision": bool(mp.get("mmproj")),
            "has_ngram": bool(spec.get("has_ngram") and mp.get("ngram")),
            "config_slug": str(spec.get("config_slug") or "qwen4"),
            "active": vid == active_variant_id,
        }

        if is_valid:
            if vid == active_variant_id and active_plan_coding and active_plan_blender:
                p_cod = active_plan_coding
                p_bld = active_plan_blender
            else:
                m_prof = dict(prof)
                m_prof["kv_override"] = ms["kv_override"]
                m_prof["max_context_override"] = dict(ms["max_context_override"])
                m_prof["vram_free_override"] = dict(ms["vram_free_override"])
                p_cod = compute_engine_plan(
                    m_prof, mp, "coding", phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=pr, model_id=mid
                )
                p_bld = compute_engine_plan(
                    m_prof, mp, "blender3d", phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=pr, model_id=mid
                )
            quant = quant or str(p_cod.get("quant") or "")
            base_entry["quant"] = quant
            base_entry["kv"] = str(p_cod.get("kv") or "")
            base_entry["ctx_coding"] = int(p_cod.get("max_context") or 131072)
            base_entry["ctx_blender"] = int(p_bld.get("max_context") or 131072)
            base_entry["recommended_ctx_coding"] = int(p_cod.get("recommended_max_context") or p_cod.get("max_context") or 131072)
            base_entry["recommended_ctx_blender"] = int(p_bld.get("recommended_max_context") or p_bld.get("max_context") or 131072)
            base_entry["engine_installed"] = bool(p_cod.get("engine_installed"))
            # Lightweight summary entry for topbar dropdowns & chat checks
            cfg_item = {k: v_ for k, v_ in base_entry.items() if k != "probes"}
            configured_variants.append(cfg_item)
        else:
            base_entry["kv"] = ""
            base_entry["ctx_coding"] = 0
            base_entry["ctx_blender"] = 0
            base_entry["engine_installed"] = False
            broken_variants.append({
                "id": vid,
                "model_id": mid,
                "label": spec["label"],
                "short_label": spec["short_label"],
                "variant_name": variant_name,
                "display_label": display_label,
                "missing": miss,
                "was_active": vid == active_variant_id,
            })

        all_payload.append(base_entry)

    # Legacy per-core-model summaries (one entry per core model, preferring its active variant)
    configured_models: list[dict[str, Any]] = []
    for spec in MODEL_CATALOG:
        mid = spec["id"]
        cands = [cv for cv in configured_variants if cv["model_id"] == mid]
        if not cands:
            continue
        pick = next((cv for cv in cands if cv["active"]), cands[0])
        configured_models.append({
            "id": mid,
            "variant_id": pick["id"],
            "label": spec["label"],
            "short_label": spec["short_label"],
            "variant_name": pick["variant_name"],
            "arch": spec["arch"],
            "family_id": spec["family_id"],
            "generation_id": spec["generation_id"],
            "quant": pick["quant"],
            "display_label": pick["display_label"],
            "kv": pick["kv"],
            "ctx_coding": pick["ctx_coding"],
            "ctx_blender": pick["ctx_blender"],
            "recommended_ctx_coding": pick["recommended_ctx_coding"],
            "recommended_ctx_blender": pick["recommended_ctx_blender"],
            "has_vision": pick["has_vision"],
            "has_ngram": pick["has_ngram"],
            "config_slug": pick["config_slug"],
            "active": pick["active"],
            "engine_installed": pick["engine_installed"],
        })

    broken_models: list[dict[str, Any]] = [
        {
            "id": bv["model_id"],
            "variant_id": bv["id"],
            "label": bv["label"],
            "short_label": bv["short_label"],
            "variant_name": bv["variant_name"],
            "missing": bv["missing"],
            "was_active": bv["was_active"],
        }
        for bv in broken_variants
    ]

    return all_payload, configured_variants, broken_variants, configured_models, broken_models


def validate_setup_state() -> dict[str, Any]:
    """Check whether PC profile & active model variant files are valid on disk right now.

    Ensures the one-shot hardware snapshot (chats/hw_snapshot.json) exists once on first
    launch and loads instantaneously from cache on all subsequent starts.
    """
    hw_snap = hw_analyzer.get_or_run_hardware_analysis(force=False)
    hw_summary = _hardware_summary_from_snapshot(hw_snap)
    phys_cores = int((hw_snap.get("cpu") or {}).get("physical_cores") or 0) or None

    saved = load_saved_state()

    if saved is None:
        empty_by_id = {m["id"]: _normalize_model_paths({}, m["id"]) for m in MODEL_CATALOG}
        empty_settings = {m["id"]: _default_model_settings() for m in MODEL_CATALOG}
        empty_probes = _probe_model_set(empty_by_id[DEFAULT_MODEL_ID], DEFAULT_MODEL_ID)
        return {
            "ready": False,
            "configured": False,
            "step": 1,
            "reason": "first_run",
            "active_model_id": DEFAULT_MODEL_ID,
            "active_variant_id": "",
            "model_spec": get_model_spec(DEFAULT_MODEL_ID),
            "variants": [],
            "configured_variants": [],
            "broken_variants": [],
            "configured_models": [],
            "broken_models": [],
            "broken_active_model": None,
            "has_any_valid_model": False,
            "profile": None,
            "models": empty_by_id[DEFAULT_MODEL_ID],
            "models_by_id": empty_by_id,
            "model_settings_by_id": empty_settings,
            "models_probe": empty_probes,
            "models_probe_by_id": {m["id"]: _probe_model_set(empty_by_id[m["id"]], m["id"]) for m in MODEL_CATALOG},
            "missing_models": ["model", "ngram"],
            "plan_coding": None,
            "plan_blender": None,
            "hw_snapshot": hw_snap,
            "detected_hardware": hw_summary,
            "app_version": get_app_version(),
        }

    prof = normalize_profile(saved.get("profile"))
    active_variant_id, active_model_id, variants = _extract_variants_state(saved, prof)
    models_by_id, model_settings_by_id = _sync_legacy_maps_from_variants(variants, active_variant_id, active_model_id)
    active_v = next((v for v in variants if v["id"] == active_variant_id), None)
    active_ms = active_v["settings"] if active_v else model_settings_by_id[active_model_id]
    prof["kv_override"] = active_ms["kv_override"]
    prof["max_context_override"] = dict(active_ms["max_context_override"])
    prof["vram_free_override"] = dict(active_ms["vram_free_override"])
    spec = get_model_spec(active_model_id)
    models = active_v["models"] if active_v else models_by_id[active_model_id]
    probes_by_id = {mid: _probe_model_set(mp, mid) for mid, mp in models_by_id.items()}
    probes = _probe_model_set(models, active_model_id)
    probes_by_id[active_model_id] = probes
    check_keys = _model_check_keys(spec)
    missing = [k for k in check_keys if not probes[k]["valid"]]

    plan_coding = compute_engine_plan(
        prof, models, "coding", phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=probes, model_id=active_model_id
    )
    plan_blender = compute_engine_plan(
        prof, models, "blender3d", phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=probes, model_id=active_model_id
    )
    vram_controls = {
        "coding": compute_vram_controls(prof, probes, hw_snap, "coding", plan=plan_coding, model_id=active_model_id),
        "blender3d": compute_vram_controls(prof, probes, hw_snap, "blender3d", plan=plan_blender, model_id=active_model_id),
    }
    context_controls = {
        "coding": compute_context_controls(
            prof, probes, hw_snap, "coding", plan=plan_coding, vram_ctrl=vram_controls["coding"], model_id=active_model_id
        ),
        "blender3d": compute_context_controls(
            prof, probes, hw_snap, "blender3d", plan=plan_blender, vram_ctrl=vram_controls["blender3d"], model_id=active_model_id
        ),
    }

    configured = bool(saved.get("configured", True))
    ready = configured and len(missing) == 0 and bool(plan_coding["engine_installed"])
    if not configured:
        step = 1
        reason = "first_run"
    elif missing:
        step = 2
        reason = "models_missing"
    elif not plan_coding["engine_installed"]:
        step = 1
        reason = "engine_missing"
    else:
        step = 0
        reason = "ok"

    primary_gpu_name = str((hw_snap.get("gpu") or {}).get("name") or "")
    multi_nv = len(hw_snap.get("nvidia_gpus") or []) > 1
    live_disp = hw_analyzer.probe_display_on_dgpu_fast(primary_gpu_name, multi_nv=multi_nv)
    display_changed_to_dgpu = bool(
        live_disp.get("ok")
        and live_disp.get("display_on_dgpu") is True
        and not bool(prof.get("display_on_dgpu"))
        and bool(plan_coding.get("vram_physical"))
    )

    hw_changed_reason = str(hw_snap.get("hardware_changed_reason") or "")
    hw_changed_reason_en = str(hw_snap.get("hardware_changed_reason_en") or "")

    all_variants, configured_variants, broken_variants, configured_models, broken_models = _build_variants_summary(
        prof=prof,
        variants=variants,
        active_variant_id=active_variant_id,
        phys_cores=phys_cores,
        hw_snap=hw_snap,
        active_plan_coding=plan_coding,
        active_plan_blender=plan_blender,
        active_probes=probes,
    )
    has_any_valid_model = len(configured_variants) > 0
    broken_active_model = None
    if configured and missing and has_any_valid_model:
        # Prefer fallback from the same core model if available
        same_core = [cv for cv in configured_variants if cv["model_id"] == active_model_id]
        fb = same_core[0] if same_core else configured_variants[0]
        cur_var_obj = next((v for v in all_variants if v["id"] == active_variant_id), None)
        broken_active_model = {
            "id": active_model_id,
            "variant_id": active_variant_id,
            "label": (cur_var_obj or {}).get("display_label") or spec["label"],
            "short_label": spec["short_label"],
            "variant_name": (cur_var_obj or {}).get("variant_name") or "",
            "missing": missing,
            "fallback_model_id": fb["model_id"],
            "fallback_variant_id": fb["id"],
            "fallback_label": fb["display_label"],
        }
        reason = "active_model_missing"

    return {
        "ready": ready,
        "configured": configured,
        "step": step,
        "reason": reason,
        "active_model_id": active_model_id,
        "active_variant_id": active_variant_id,
        "model_spec": spec,
        "variants": all_variants,
        "configured_variants": configured_variants,
        "broken_variants": broken_variants,
        "configured_models": configured_models,
        "broken_models": broken_models,
        "broken_active_model": broken_active_model,
        "has_any_valid_model": has_any_valid_model,
        "profile": prof,
        "models": models,
        "models_by_id": models_by_id,
        "model_settings_by_id": model_settings_by_id,
        "models_probe": probes,
        "models_probe_by_id": probes_by_id,
        "missing_models": missing,
        "plan_coding": plan_coding,
        "plan_blender": plan_blender,
        "vram_controls": vram_controls,
        "context_controls": context_controls,
        "hw_snapshot": hw_snap,
        "detected_hardware": hw_summary,
        "hardware_changed_reason": hw_changed_reason,
        "hardware_changed_reason_en": hw_changed_reason_en,
        "live_display_check": {
            **live_disp,
            "warn_dgpu_monitor_attached": display_changed_to_dgpu,
        },
        "app_version": get_app_version(),
    }


def apply_profile_and_models(
    profile_raw: dict[str, Any] | None = None,
    models_raw: dict[str, str] | None = None,
    model_id: str | None = None,
    models_by_id_raw: dict[str, Any] | None = None,
    model_settings_by_id_raw: dict[str, Any] | None = None,
    activate_model: bool = True,
    regenerate_all: bool = False,
    variant_id: str | None = None,
    custom_label: str | None = None,
    create_new_variant: bool = False,
) -> dict[str, Any]:
    """Validate, persist chats/pc_profile.json (v3 with unlimited variants per core model),
    and write dedicated per-model engine configs.
    """
    saved = load_saved_state() or {}
    saved_prof = normalize_profile(saved.get("profile")) if saved.get("profile") else None
    prof = normalize_profile(profile_raw if profile_raw is not None else saved.get("profile"))
    prev_vid, prev_mid, variants = _extract_variants_state(saved, saved_prof)
    mid = normalize_model_id(model_id if model_id is not None else prev_mid)
    spec = get_model_spec(mid)

    # Find target variant entry (or prepare to create a new one)
    req_vid = str(variant_id or "").strip()
    is_new = bool(create_new_variant) or req_vid == "__new__"
    target_idx: int | None = None
    if not is_new and req_vid:
        for i, v in enumerate(variants):
            if v["id"] == req_vid and v["model_id"] == mid:
                target_idx = i
                break
    if not is_new and target_idx is None:
        # Prefer active variant if same core model, otherwise first variant of this core model
        for i, v in enumerate(variants):
            if v["id"] == prev_vid and v["model_id"] == mid:
                target_idx = i
                break
        if target_idx is None:
            for i, v in enumerate(variants):
                if v["model_id"] == mid:
                    target_idx = i
                    break

    prev_models = (
        dict(variants[target_idx]["models"])
        if target_idx is not None
        else _extract_models_from_existing_cfg(get_engine_config_path("coding", mid))
    )
    if models_raw is not None:
        merged_in = dict(prev_models) if not is_new else {}
        if "model" in models_raw or "qwen4" in models_raw:
            val_m = models_raw.get("model") if "model" in models_raw else models_raw.get("qwen4")
            merged_in["model"] = val_m
            merged_in["qwen4"] = val_m
        if "ngram" in models_raw:
            merged_in["ngram"] = models_raw.get("ngram")
        if "mmproj" in models_raw:
            merged_in["mmproj"] = models_raw.get("mmproj")
        models = _normalize_model_paths(merged_in, mid)
    else:
        models = _normalize_model_paths(prev_models, mid)

    probes = _probe_model_set(models, mid)
    check_keys = _model_check_keys(spec)
    invalid = {k: probes[k]["error"] for k in check_keys if not probes[k]["valid"]}
    if invalid:
        return {
            "ok": False,
            "error": "Не все файлы модели валидны",
            "error_en": "One or more model files are invalid",
            "invalid": invalid,
            "models_probe": probes,
        }

    edited_ms = _normalize_model_settings(prof, mid)
    prof["kv_override"] = edited_ms["kv_override"]
    prof["max_context_override"] = dict(edited_ms["max_context_override"])
    prof["vram_free_override"] = dict(edited_ms["vram_free_override"])

    plan_coding = compute_engine_plan(prof, models, "coding", probes_override=probes, model_id=mid)
    plan_blender = compute_engine_plan(prof, models, "blender3d", probes_override=probes, model_id=mid)
    # Cleanly collapse redundant override to None when it already matches the auto-calculated value
    for mk, pl in (("coding", plan_coding), ("blender3d", plan_blender)):
        ov_v = edited_ms["max_context_override"].get(mk)
        if ov_v is not None and int(ov_v) == int(pl.get("recommended_max_context") or 0):
            edited_ms["max_context_override"][mk] = None
            prof["max_context_override"][mk] = None

    if not plan_coding["engine_installed"]:
        return {
            "ok": False,
            "error": (
                f"Не найден бинарник движка CUDA {plan_coding['cuda']} в {plan_coding['engine_dir']}. "
                "Установите соответствующую ветку движка или переустановите через PolyStudio-Setup.exe."
            ),
            "error_en": (
                f"CUDA {plan_coding['cuda']} engine binary not found in {plan_coding['engine_dir']}. "
                "Install the matching engine branch or reinstall using PolyStudio-Setup.exe."
            ),
            "plan_coding": plan_coding,
        }

    # Deduplicate if creating a new variant whose main GGUF path already exists under this core model
    norm_main = _norm_win_path(models.get("model", ""))
    if is_new and norm_main:
        for i, v in enumerate(variants):
            if v["model_id"] == mid and _norm_win_path(v["models"].get("model", "")) == norm_main:
                target_idx = i
                is_new = False
                break

    existing_ids = {v["id"] for v in variants}
    clean_custom_lbl = (
        str(custom_label).strip()[:64]
        if custom_label is not None
        else (variants[target_idx].get("custom_label", "") if target_idx is not None else "")
    )
    if target_idx is not None and not is_new:
        target_vid = variants[target_idx]["id"]
        variants[target_idx] = {
            "id": target_vid,
            "model_id": mid,
            "custom_label": clean_custom_lbl,
            "models": models,
            "settings": edited_ms,
        }
    else:
        target_vid = _make_variant_id(mid, models.get("model", ""), existing_ids, clean_custom_lbl)
        variants.append({
            "id": target_vid,
            "model_id": mid,
            "custom_label": clean_custom_lbl,
            "models": models,
            "settings": edited_ms,
        })

    # Determine whether we stay on the previously active variant (activate_model=False)
    stay_on_prev = False
    if (not activate_model) and bool(saved.get("configured")) and prev_vid and prev_vid != target_vid:
        prev_v = next((v for v in variants if v["id"] == prev_vid), None)
        if prev_v is not None and prev_v["models"].get("model"):
            prev_spec = get_model_spec(prev_v["model_id"])
            prev_pr = _probe_model_set(prev_v["models"], prev_v["model_id"])
            if all((prev_pr.get(k) or {}).get("valid") for k in _model_check_keys(prev_spec)):
                stay_on_prev = True

    # Write dedicated strata-<slug>-*.json ONLY when:
    # - activating this variant, OR
    # - editing the already-active variant, OR
    # - this is a different core model than the active one and its config doesn't exist yet
    should_write_cfg = (not stay_on_prev) or (mid != prev_mid and not get_engine_config_path("coding", mid).is_file())
    if should_write_cfg:
        _write_model_engine_configs(mid, prof, models, plan_coding, plan_blender)

    if stay_on_prev:
        prev_v = next(v for v in variants if v["id"] == prev_vid)
        keep_mid = prev_v["model_id"]
        keep_prof = dict(saved_prof or prof)
        keep_ms = prev_v["settings"]
        keep_prof["kv_override"] = keep_ms["kv_override"]
        keep_prof["max_context_override"] = dict(keep_ms["max_context_override"])
        keep_prof["vram_free_override"] = dict(keep_ms["vram_free_override"])
        models_by_id, ms_by_id = _sync_legacy_maps_from_variants(variants, prev_vid, keep_mid)
        new_state = {
            "version": 3,
            "configured": True,
            "updated_at": int(time.time()),
            "active_variant_id": prev_vid,
            "active_model_id": keep_mid,
            "profile": keep_prof,
            "models": prev_v["models"],
            "variants": variants,
            "models_by_id": models_by_id,
            "model_settings_by_id": ms_by_id,
        }
        save_state(new_state)
        return {
            "ok": True,
            "activated": False,
            "saved_variant_id": target_vid,
            "saved_model_id": mid,
            "active_variant_id": prev_vid,
            "active_model_id": keep_mid,
            "state": validate_setup_state(),
        }

    # When PC hardware profile changed, refresh other core models' active dedicated configs too
    if regenerate_all:
        seen_cores = {mid}
        for v in variants:
            oid = v["model_id"]
            if oid in seen_cores:
                continue
            other_spec = get_model_spec(oid)
            om = v["models"]
            if not om.get("model"):
                continue
            opr = _probe_model_set(om, oid)
            if not all((opr.get(k) or {}).get("valid") for k in _model_check_keys(other_spec)):
                continue
            seen_cores.add(oid)
            o_prof = dict(prof)
            oms = v["settings"]
            o_prof["kv_override"] = oms["kv_override"]
            o_prof["max_context_override"] = dict(oms["max_context_override"])
            o_prof["vram_free_override"] = dict(oms["vram_free_override"])
            opc = compute_engine_plan(o_prof, om, "coding", probes_override=opr, model_id=oid)
            opb = compute_engine_plan(o_prof, om, "blender3d", probes_override=opr, model_id=oid)
            if opc.get("engine_installed"):
                _write_model_engine_configs(oid, o_prof, om, opc, opb)

    models_by_id, ms_by_id = _sync_legacy_maps_from_variants(variants, target_vid, mid)
    new_state = {
        "version": 3,
        "configured": True,
        "updated_at": int(time.time()),
        "active_variant_id": target_vid,
        "active_model_id": mid,
        "profile": prof,
        "models": models,
        "variants": variants,
        "models_by_id": models_by_id,
        "model_settings_by_id": ms_by_id,
    }
    save_state(new_state)
    return {
        "ok": True,
        "activated": True,
        "saved_variant_id": target_vid,
        "saved_model_id": mid,
        "active_variant_id": target_vid,
        "active_model_id": mid,
        "state": validate_setup_state(),
    }


def remove_configured_model(model_id: str = "", variant_id: str = "") -> dict[str, Any]:
    """Remove a variant (or all variants of a core model) from the registry; refuses if < 1 valid variant remains."""
    saved = load_saved_state()
    if not saved or not saved.get("profile"):
        return {
            "ok": False,
            "error": "Сначала завершите первоначальную настройку ПК и моделей.",
            "error_en": "Finish the initial PC and model setup first.",
        }

    saved_prof = normalize_profile(saved.get("profile"))
    prev_vid, prev_mid, variants = _extract_variants_state(saved, saved_prof)
    req_vid = str(variant_id or "").strip()
    req_mid = normalize_model_id(model_id) if model_id else ""

    if req_vid:
        remaining = [v for v in variants if v["id"] != req_vid]
        removed_list = [v for v in variants if v["id"] == req_vid]
    elif req_mid:
        remaining = [v for v in variants if v["model_id"] != req_mid]
        removed_list = [v for v in variants if v["model_id"] == req_mid]
    else:
        return {"ok": False, "error": "Не указана сборка для удаления.", "error_en": "No variant specified."}

    if not removed_list:
        return {"ok": False, "error": "Сборка не найдена в списке.", "error_en": "Model variant not found."}

    removed_mid = removed_list[0]["model_id"]

    # Check that at least 1 valid variant remains on disk (prefer same core model for fallback)
    valid_remaining: list[dict[str, Any]] = []
    for v in remaining:
        sp = get_model_spec(v["model_id"])
        mp = v["models"]
        if not mp.get("model"):
            continue
        pr = _probe_model_set(mp, v["model_id"])
        if all((pr.get(k) or {}).get("valid") for k in _model_check_keys(sp)):
            valid_remaining.append(v)

    if not valid_remaining:
        return {
            "ok": False,
            "error": "Для работы PolyStudio на ПК должна остаться хотя бы одна рабочая модель.",
            "error_en": "At least one valid configured model must remain for PolyStudio to run.",
        }

    active_was_removed = all(v["id"] != prev_vid for v in remaining)
    if active_was_removed:
        same_core = [v for v in valid_remaining if v["model_id"] == removed_mid]
        next_v = same_core[0] if same_core else valid_remaining[0]
    else:
        next_v = next(v for v in remaining if v["id"] == prev_vid)

    next_vid = next_v["id"]
    next_mid = next_v["model_id"]
    prof = dict(saved_prof)
    next_ms = next_v["settings"]
    prof["kv_override"] = next_ms["kv_override"]
    prof["max_context_override"] = dict(next_ms["max_context_override"])
    prof["vram_free_override"] = dict(next_ms["vram_free_override"])

    if active_was_removed or not get_engine_config_path("coding", next_mid).is_file():
        hw_snap = hw_analyzer.get_or_run_hardware_analysis(force=False)
        phys_cores = int((hw_snap.get("cpu") or {}).get("physical_cores") or 0) or None
        next_pr = _probe_model_set(next_v["models"], next_mid)
        pc_c = compute_engine_plan(prof, next_v["models"], "coding", phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=next_pr, model_id=next_mid)
        pc_b = compute_engine_plan(prof, next_v["models"], "blender3d", phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=next_pr, model_id=next_mid)
        if pc_c.get("engine_installed"):
            _write_model_engine_configs(next_mid, prof, next_v["models"], pc_c, pc_b)

    models_by_id, ms_by_id = _sync_legacy_maps_from_variants(remaining, next_vid, next_mid)
    new_state = {
        "version": 3,
        "configured": True,
        "updated_at": int(time.time()),
        "active_variant_id": next_vid,
        "active_model_id": next_mid,
        "profile": prof,
        "models": next_v["models"],
        "variants": remaining,
        "models_by_id": models_by_id,
        "model_settings_by_id": ms_by_id,
    }
    save_state(new_state)
    return {
        "ok": True,
        "removed_variant_id": req_vid or removed_list[0]["id"],
        "removed_model_id": removed_mid,
        "active_variant_id": next_vid,
        "active_model_id": next_mid,
        "switched": next_vid != prev_vid,
        "state": validate_setup_state(),
    }


def switch_active_model(model_id: str = "", variant_id: str = "") -> dict[str, Any]:
    """Switch active engine target to any configured variant (same or different core model)."""
    saved = load_saved_state()
    if not saved or not saved.get("profile"):
        return {
            "ok": False,
            "error": "Сначала завершите первоначальную настройку ПК и моделей.",
            "error_en": "Finish the initial PC and model setup first.",
        }

    hw_snap = hw_analyzer.get_or_run_hardware_analysis(force=False)
    phys_cores = int((hw_snap.get("cpu") or {}).get("physical_cores") or 0) or None
    saved_prof = normalize_profile(saved.get("profile"))
    prev_vid, prev_mid, variants = _extract_variants_state(saved, saved_prof)

    req_vid = str(variant_id or "").strip()
    target_v: dict[str, Any] | None = None
    if req_vid:
        target_v = next((v for v in variants if v["id"] == req_vid), None)
    if target_v is None and model_id:
        t_mid = normalize_model_id(model_id)
        # Prefer currently active variant if already matching t_mid, otherwise first valid variant of t_mid
        cand_same = [v for v in variants if v["model_id"] == t_mid]
        if cand_same:
            act_match = next((v for v in cand_same if v["id"] == prev_vid), None)
            if act_match is not None:
                target_v = act_match
            else:
                # Pick first valid one if multiple
                sp_t = get_model_spec(t_mid)
                chk_t = _model_check_keys(sp_t)
                for cv in cand_same:
                    pr_c = _probe_model_set(cv["models"], t_mid)
                    if all((pr_c.get(k) or {}).get("valid") for k in chk_t):
                        target_v = cv
                        break
                if target_v is None:
                    target_v = cand_same[0]

    if target_v is None:
        spec_fb = get_model_spec(model_id or prev_mid)
        return {
            "ok": False,
            "not_configured": True,
            "error": f"Модель {spec_fb['label']} не настроена – укажи её GGUF-файл в YourPC → Конфигурация модели.",
            "error_en": f"Model {spec_fb['label']} is not configured — select its GGUF file in YourPC → Model Configuration.",
        }

    target_vid = target_v["id"]
    target_mid = target_v["model_id"]
    spec = get_model_spec(target_mid)
    models = target_v["models"]

    probes = _probe_model_set(models, target_mid)
    check_keys = _model_check_keys(spec)
    invalid = {k: probes[k]["error"] for k in check_keys if not probes[k]["valid"]}
    if invalid:
        return {
            "ok": False,
            "not_configured": True,
            "error": f"Файлы сборки {spec['label']} не найдены или невалидны – проверь пути в YourPC → Конфигурация модели.",
            "error_en": f"Files for {spec['label']} build are missing or invalid — check paths in YourPC → Model Configuration.",
            "invalid": invalid,
        }

    prof = dict(saved_prof)
    target_ms = target_v["settings"]
    prof["kv_override"] = target_ms["kv_override"]
    prof["max_context_override"] = dict(target_ms["max_context_override"])
    prof["vram_free_override"] = dict(target_ms["vram_free_override"])

    plan_coding = compute_engine_plan(
        prof, models, "coding", phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=probes, model_id=target_mid
    )
    plan_blender = compute_engine_plan(
        prof, models, "blender3d", phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=probes, model_id=target_mid
    )

    if not plan_coding["engine_installed"]:
        return {
            "ok": False,
            "error": f"Не найден бинарник движка CUDA {plan_coding['cuda']} в {plan_coding['engine_dir']}.",
            "error_en": f"CUDA {plan_coding['cuda']} engine binary not found in {plan_coding['engine_dir']}.",
        }

    _write_model_engine_configs(target_mid, prof, models, plan_coding, plan_blender)
    models_by_id, ms_by_id = _sync_legacy_maps_from_variants(variants, target_vid, target_mid)

    new_state = {
        "version": 3,
        "configured": True,
        "updated_at": int(time.time()),
        "active_variant_id": target_vid,
        "active_model_id": target_mid,
        "profile": prof,
        "models": models,
        "variants": variants,
        "models_by_id": models_by_id,
        "model_settings_by_id": ms_by_id,
    }
    save_state(new_state)
    return {
        "ok": True,
        "changed": (prev_vid != target_vid) or (prev_mid != target_mid),
        "prev_variant_id": prev_vid,
        "prev_model_id": prev_mid,
        "active_variant_id": target_vid,
        "active_model_id": target_mid,
        "state": validate_setup_state(),
    }


def apply_vram_overrides(overrides: dict[str, Any]) -> dict[str, Any]:
    """Update per-mode free-VRAM target (coding and/or blender3d) cleanly on disk for the active variant."""
    saved = load_saved_state()
    if not saved or not saved.get("profile"):
        return {
            "ok": False,
            "error": "Сначала завершите первоначальную настройку ПК и моделей.",
            "error_en": "Finish the initial PC and model setup first.",
        }

    hw_snap = hw_analyzer.get_or_run_hardware_analysis(force=False)
    prof = normalize_profile(saved.get("profile"))
    active_vid, active_model_id, variants = _extract_variants_state(saved, prof)
    active_v = next((v for v in variants if v["id"] == active_vid), None)
    models = active_v["models"] if active_v else _normalize_model_paths(saved.get("models"), active_model_id)
    probes = _probe_model_set(models, active_model_id)
    cur_ov = dict(prof.get("vram_free_override") or {"coding": None, "blender3d": None})
    changed_modes: list[str] = []

    for mode_k in ("coding", "blender3d"):
        if mode_k not in overrides:
            continue
        ctrl = compute_vram_controls(prof, probes, hw_snap, mode_k, model_id=active_model_id)
        raw_v = overrides.get(mode_k)
        if raw_v is None or raw_v == "" or str(raw_v).lower() == "auto":
            new_v: int | None = None
        else:
            iv = int(round(float(raw_v)))
            iv = max(int(ctrl["min_free_mib"]), min(int(ctrl["max_free_mib"]), iv))
            new_v = None if iv == int(ctrl["recommended_free_mib"]) else iv

        prev_eff = ctrl["current_free_mib"]
        new_eff = ctrl["recommended_free_mib"] if new_v is None else new_v
        if cur_ov.get(mode_k) != new_v or prev_eff != new_eff:
            cur_ov[mode_k] = new_v
            changed_modes.append(mode_k)

    prof["vram_free_override"] = cur_ov
    if active_v is not None:
        active_v["settings"]["vram_free_override"] = dict(cur_ov)
    models_by_id, ms_by_id = _sync_legacy_maps_from_variants(variants, active_vid, active_model_id)
    saved["version"] = 3
    saved["active_variant_id"] = active_vid
    saved["active_model_id"] = active_model_id
    saved["profile"] = prof
    saved["models"] = models
    saved["variants"] = variants
    saved["models_by_id"] = models_by_id
    saved["model_settings_by_id"] = ms_by_id
    saved["updated_at"] = int(time.time())
    save_state(saved)

    phys_cores = int((hw_snap.get("cpu") or {}).get("physical_cores") or 0) or None
    cfg_map = get_engine_config_paths(active_model_id)
    for mode_k in changed_modes:
        plan_m = compute_engine_plan(
            prof, models, mode_k, phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=probes, model_id=active_model_id
        )
        cfg_path = cfg_map[mode_k]
        fb = (ENGINE_CODING_CFG if mode_k == "coding" else ENGINE_BLENDER_CFG)
        cfg_obj = _merge_user_preserved_fields(
            _build_strata_config(mode_k, prof, models, plan_m),
            cfg_path,
            fallback_mcp_path=fb if fb != cfg_path else None,
        )
        tmp = cfg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg_obj, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(cfg_path)

    return {
        "ok": True,
        "changed_modes": changed_modes,
        "state": validate_setup_state(),
    }


def apply_context_overrides(overrides: dict[str, Any]) -> dict[str, Any]:
    """Update per-mode --max-context (coding and/or blender3d, step 1024) cleanly on disk for the active variant."""
    saved = load_saved_state()
    if not saved or not saved.get("profile"):
        return {
            "ok": False,
            "error": "Сначала завершите первоначальную настройку ПК и моделей.",
            "error_en": "Finish the initial PC and model setup first.",
        }

    hw_snap = hw_analyzer.get_or_run_hardware_analysis(force=False)
    prof = normalize_profile(saved.get("profile"))
    active_vid, active_model_id, variants = _extract_variants_state(saved, prof)
    active_v = next((v for v in variants if v["id"] == active_vid), None)
    models = active_v["models"] if active_v else _normalize_model_paths(saved.get("models"), active_model_id)
    probes = _probe_model_set(models, active_model_id)
    cur_ov = dict(prof.get("max_context_override") or {"coding": None, "blender3d": None})
    changed_modes: list[str] = []

    for mode_k in ("coding", "blender3d"):
        if mode_k not in overrides:
            continue
        ctrl = compute_context_controls(prof, probes, hw_snap, mode_k, model_id=active_model_id)
        raw_v = overrides.get(mode_k)
        if raw_v is None or raw_v == "" or str(raw_v).lower() == "auto":
            new_v: int | None = None
        else:
            iv = _align_context_value(float(raw_v), mode_k, model_id=active_model_id)
            new_v = None if iv == int(ctrl["recommended_ctx"]) else iv

        prev_eff = int(ctrl["current_ctx"])
        new_eff = int(ctrl["recommended_ctx"]) if new_v is None else int(new_v)
        if cur_ov.get(mode_k) != new_v or prev_eff != new_eff:
            cur_ov[mode_k] = new_v
            changed_modes.append(mode_k)

    prof["max_context_override"] = cur_ov
    if active_v is not None:
        active_v["settings"]["max_context_override"] = dict(cur_ov)
    models_by_id, ms_by_id = _sync_legacy_maps_from_variants(variants, active_vid, active_model_id)
    saved["version"] = 3
    saved["active_variant_id"] = active_vid
    saved["active_model_id"] = active_model_id
    saved["profile"] = prof
    saved["models"] = models
    saved["variants"] = variants
    saved["models_by_id"] = models_by_id
    saved["model_settings_by_id"] = ms_by_id
    saved["updated_at"] = int(time.time())
    save_state(saved)

    phys_cores = int((hw_snap.get("cpu") or {}).get("physical_cores") or 0) or None
    cfg_map = get_engine_config_paths(active_model_id)
    for mode_k in changed_modes:
        plan_m = compute_engine_plan(
            prof, models, mode_k, phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=probes, model_id=active_model_id
        )
        cfg_path = cfg_map[mode_k]
        fb = (ENGINE_CODING_CFG if mode_k == "coding" else ENGINE_BLENDER_CFG)
        cfg_obj = _merge_user_preserved_fields(
            _build_strata_config(mode_k, prof, models, plan_m),
            cfg_path,
            fallback_mcp_path=fb if fb != cfg_path else None,
        )
        tmp = cfg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg_obj, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(cfg_path)

    return {
        "ok": True,
        "changed_modes": changed_modes,
        "state": validate_setup_state(),
    }
