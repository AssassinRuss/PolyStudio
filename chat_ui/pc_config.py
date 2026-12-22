#!/usr/bin/env python3
"""PC hardware profiles, GGUF header validation, and strata-poly config builder for PolyStudio.

Generates clean, hardware-matched Coding & Blender 3D configs for any supported
NVIDIA GPU (GTX Pascal 10-series on CUDA 12 through RTX Blackwell 50-series on CUDA 13)
and Qwen4-35B-A3B (any quantization).

Implementation is modularized under chat_ui/config/ while this file remains
the backwards-compatible import facade.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

try:
    import hw_analyzer  # noqa: E402, F401
except ImportError:
    from . import hw_analyzer  # type: ignore  # noqa: E402, F401

from config.catalog import (  # noqa: E402, F401
    APP_VERSION_FILE,
    AUTO_CTX_LADDER,
    CHATS_ROOT,
    CTX_MAX_BLENDER,
    CTX_MAX_CODING,
    CTX_MIN_BLENDER,
    CTX_MIN_CODING,
    CTX_QUICK_PRESETS,
    CTX_STEP,
    DEFAULT_MODEL_ID,
    DEFAULT_PROFILE,
    ENGINE_BLENDER_CFG,
    ENGINE_CODING_CFG,
    ENGINE_CUDA12_DIR,
    ENGINE_CUDA13_DIR,
    GPU_FAMILIES,
    GPU_FAMILY_MAP,
    MODEL_CATALOG,
    MODEL_CATALOG_MAP,
    PACKS_DIR,
    POLY_ROOT,
    PROFILE_FILE,
    RAM_OPTIONS_GB,
    TERM_DIR,
    VRAM_CAP_OPTIONS,
    VRAM_OPTIONS_GB,
    _MODEL_PREFIX_RE_MAP,
    _SHARD_SUFFIX_RE,
    _align_context_value,
    _ctx_bounds_for_mode,
    _default_model_settings,
    _derive_variant_short_name,
    _extract_model_settings_by_id,
    _extract_models_by_id,
    _extract_variants_state,
    _get_main_probe,
    _make_variant_id,
    _model_check_keys,
    _nearest_option,
    _no_window_kwargs,
    _norm_win_path,
    _normalize_max_context_override,
    _normalize_model_paths,
    _normalize_model_settings,
    _normalize_vram_free_override,
    _sync_legacy_maps_from_variants,
    _unused_optional_probe,
    get_active_model_id,
    get_active_variant_id,
    get_all_existing_engine_config_paths,
    get_app_version,
    get_engine_config_path,
    get_engine_config_paths,
    get_model_spec,
    load_saved_state,
    normalize_model_id,
    save_state,
)
from config.gguf_probe import (  # noqa: E402, F401
    _GGUF_FTYPE_MAP,
    _GGUF_SCALAR_FMT,
    _GGUF_SCALAR_SIZES,
    _QUANT_NAME_RE,
    _WANT_KEYS,
    _WANT_KEY_SUFFIXES,
    _extract_gguf_kv_geometry,
    _infer_quant_label,
    _probe_model_set,
    _read_gguf_scalar,
    _read_gguf_str,
    _read_gguf_val,
    _skip_gguf_val,
    _want_gguf_key,
    probe_gguf,
    scan_models_folder,
)
from config.hardware import (  # noqa: E402, F401
    _check_models_storage_warnings,
    _check_models_storage_warnings_i18n,
    _classify_gpu_name,
    _hardware_summary_from_snapshot,
    detect_pc_hardware,
    find_blender_path,
    find_uvx_path,
    get_cuda_lib_dirs,
    get_python_exe,
    pick_file_native,
    pick_folder_native,
    save_file_native,
)
from config.vram_planner import (  # noqa: E402, F401
    _align_near_step,
    _align_up_step,
    _compute_expert_swaps,
    _compute_recommended_context,
    _compute_vram_bounds,
    _estimate_gpu_core_mib,
    _resolve_vram_geometry,
    _translate_free_target_to_flags,
    compact_summary_cap,
    compute_context_controls,
    compute_engine_plan,
    compute_vram_controls,
    kv_bytes_per_token,
    max_reasoning_budget,
    normalize_profile,
    pace_compaction_threshold,
)
from config.strata_builder import (  # noqa: E402, F401
    _append_qwen4_args,
    _build_strata_config,
    _ensure_model_tokenizer,
    _ensure_qwen4_tokenizer,
    _extract_models_from_existing_cfg,
    _merge_user_preserved_fields,
    _write_model_engine_configs,
)
from config.setup_state import (  # noqa: E402, F401
    _build_variants_summary,
    apply_context_overrides,
    apply_profile_and_models,
    apply_vram_overrides,
    remove_configured_model,
    switch_active_model,
    validate_setup_state,
)
