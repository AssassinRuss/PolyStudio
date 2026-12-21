#!/usr/bin/env python3
"""PC hardware profiles, GGUF header validation, and strata-poly config builder for PolyStudio.

Generates clean, hardware-matched Coding & Blender 3D configs for any supported
NVIDIA GPU (GTX Pascal 10-series on CUDA 12 through RTX Blackwell 50-series on CUDA 13)
and any Qwen4-35B-A3B quantization (IQ2 through Q8).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import time
from pathlib import Path
from typing import Any

try:
    import hw_analyzer
except ImportError:
    from . import hw_analyzer  # type: ignore

HERE = Path(__file__).resolve().parent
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


def kv_bytes_per_token(kv: str) -> int:
    """Real Qwen4-35B-A3B KV cache footprint (10 QSA + 1 MTP layers + QSA indexer)."""
    k = str(kv or "nvfp4").lower()
    if k == "nvfp4":
        return 7616
    if k == "fp16":
        return 24320
    return 13824  # q8_0

# GGUF file_type numeric mapping (llama.cpp standard)
_GGUF_FTYPE_MAP = {
    0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 7: "Q8_0", 8: "Q5_0", 9: "Q5_1",
    10: "Q2_K", 11: "Q3_K_S", 12: "Q3_K_M", 13: "Q3_K_L", 14: "Q4_K_S", 15: "Q4_K_M",
    16: "Q5_K_S", 17: "Q5_K_M", 18: "Q6_K", 19: "IQ2_XXS", 20: "IQ2_XS", 21: "Q2_K_S",
    22: "IQ3_XS", 23: "IQ3_XXS", 24: "IQ1_S", 25: "IQ4_NL", 26: "IQ3_S", 27: "IQ3_M",
    28: "IQ2_S", 29: "IQ2_M", 30: "IQ4_XS", 31: "IQ1_M", 32: "BF16", 36: "TQ1_0", 37: "TQ2_0",
}

_GGUF_SCALAR_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_WANT_KEYS = {
    "general.architecture",
    "general.name",
    "general.basename",
    "general.file_type",
    "clip.projector_type",
    "clip.has_vision_encoder",
    "split.no",
    "split.count",
    "qwen4exp.expert_count",
    "qwen4exp.block_count",
    "qwen3moe.expert_count",
    "qwen3moe.block_count",
}
_QUANT_NAME_RE = re.compile(
    r"(UD-(?:IQ|Q)[0-9A-Za-z_]+|IQ[0-9]_[A-Za-z0-9_]+|Q[0-9]_[0-9A-Za-z_]+|BF16|F16|NVFP4|MXFP4)",
    re.I,
)


def _no_window_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def _read_gguf_str(f) -> str:
    raw_len = f.read(8)
    if len(raw_len) < 8:
        raise EOFError("Truncated GGUF string length")
    n = struct.unpack("<Q", raw_len)[0]
    if n > 4_000_000:
        raise ValueError(f"Suspicious GGUF string length: {n}")
    data = f.read(n)
    if len(data) < n:
        raise EOFError("Truncated GGUF string data")
    return data.decode("utf-8", "replace")


def _skip_gguf_val(f, vtype: int) -> None:
    if vtype in _GGUF_SCALAR_SIZES:
        f.seek(_GGUF_SCALAR_SIZES[vtype], 1)
    elif vtype == 8:
        n = struct.unpack("<Q", f.read(8))[0]
        f.seek(n, 1)
    elif vtype == 9:
        et, ln = struct.unpack("<IQ", f.read(12))
        if et in _GGUF_SCALAR_SIZES:
            f.seek(_GGUF_SCALAR_SIZES[et] * ln, 1)
        else:
            for _ in range(ln):
                _skip_gguf_val(f, et)
    else:
        raise ValueError(f"Unknown GGUF metadata type: {vtype}")


def _infer_quant_label(filename: str, meta: dict[str, Any]) -> str:
    m = _QUANT_NAME_RE.search(filename or "")
    if m:
        return m.group(1).upper()
    ft = meta.get("general.file_type")
    if isinstance(ft, int) and ft in _GGUF_FTYPE_MAP:
        return _GGUF_FTYPE_MAP[ft]
    return "Custom"


def probe_gguf(path_str: str, expected_role: str | None = None) -> dict[str, Any]:
    """Fast GGUF header inspection (<10 ms) to classify qwen4_model / ngram / mmproj."""
    raw = (path_str or "").strip().strip('"').strip("'")
    out: dict[str, Any] = {
        "path": raw,
        "exists": False,
        "valid": False,
        "role": "unknown",
        "arch": "",
        "name": "",
        "quant": "",
        "size_bytes": 0,
        "size_gb": 0.0,
        "size_gib": 0.0,
        "size_mib": 0,
        "gpu_dense_mib": 0.0,
        "token_embd_mib": 0.0,
        "routed_experts_mib": 0.0,
        "expert_slots_total": 0,
        "per_expert_mib": 0.0,
        "has_ple": False,
        "has_blk0": False,
        "projector_type": "",
        "error": "",
        "error_en": "",
    }
    if not raw:
        out["error"] = "Путь не указан"
        out["error_en"] = "Path not specified"
        return out
    p = Path(raw)
    if not p.is_file():
        out["error"] = "Файл не найден на диске"
        out["error_en"] = "File not found on disk"
        return out
    out["exists"] = True
    try:
        st = p.stat()
        out["size_bytes"] = st.st_size
        out["size_gb"] = round(st.st_size / 1_000_000_000, 2)
        out["size_gib"] = round(st.st_size / (1024 ** 3), 2)
        out["size_mib"] = int(st.st_size // (1024 * 1024))
    except OSError as exc:
        out["error"] = f"Ошибка доступа к файлу: {exc}"
        out["error_en"] = f"File access error: {exc}"
        return out

    if st.st_size < 128:
        out["error"] = "Файл слишком мал (не GGUF)"
        out["error_en"] = "File is too small (not a GGUF file)"
        return out

    try:
        with p.open("rb") as f:
            magic = f.read(4)
            if magic != b"GGUF":
                out["error"] = "Это не GGUF-файл (заголовок не GGUF)"
                out["error_en"] = "Not a GGUF file (invalid GGUF header)"
                return out
            ver, n_tensors, n_kv = struct.unpack("<IQQ", f.read(20))
            if ver not in (2, 3) or n_kv > 500_000 or n_tensors > 200_000:
                out["error"] = f"Неподдерживаемый заголовок GGUF (v{ver})"
                out["error_en"] = f"Unsupported GGUF header (v{ver})"
                return out
            meta: dict[str, Any] = {}
            for _ in range(n_kv):
                k = _read_gguf_str(f)
                vt = struct.unpack("<I", f.read(4))[0]
                if k in _WANT_KEYS:
                    if vt == 8:
                        meta[k] = _read_gguf_str(f)
                    elif vt == 4:
                        meta[k] = struct.unpack("<I", f.read(4))[0]
                    elif vt == 5:
                        meta[k] = struct.unpack("<i", f.read(4))[0]
                    elif vt == 7:
                        meta[k] = bool(struct.unpack("<B", f.read(1))[0])
                    elif vt == 2:
                        meta[k] = struct.unpack("<H", f.read(2))[0]
                    else:
                        _skip_gguf_val(f, vt)
                else:
                    _skip_gguf_val(f, vt)

            has_ple = False
            has_blk0 = False
            has_vision_blk = False
            tensors_meta: list[tuple[int, str]] = []
            parse_all = n_tensors <= 10_000
            scan_limit = n_tensors if parse_all else min(n_tensors, 2500)
            for _ in range(scan_limit):
                tn = _read_gguf_str(f)
                nd = struct.unpack("<I", f.read(4))[0]
                f.seek(nd * 8, 1)
                _ttype, toff = struct.unpack("<IQ", f.read(12))
                if parse_all:
                    tensors_meta.append((toff, tn))
                if "per_layer_token_embd" in tn:
                    has_ple = True
                elif tn.startswith("blk.0."):
                    has_blk0 = True
                elif tn.startswith("v.blk.") or tn.startswith("mm."):
                    has_vision_blk = True

            if parse_all and tensors_meta:
                data_start = ((f.tell() + 31) // 32) * 32
                tensors_meta.sort(key=lambda x: x[0])
                routed_b = 0
                tok_embd_b = 0
                ple_b = 0
                n_exp_layers = 0
                for idx_t, (off_t, name_t) in enumerate(tensors_meta):
                    nxt_off = tensors_meta[idx_t + 1][0] if idx_t + 1 < len(tensors_meta) else max(off_t, st.st_size - data_start)
                    sz_t = max(0, nxt_off - off_t)
                    if "ffn_gate_exps" in name_t or "ffn_up_exps" in name_t or "ffn_down_exps" in name_t:
                        routed_b += sz_t
                        if "ffn_gate_exps" in name_t:
                            n_exp_layers += 1
                    elif name_t == "token_embd.weight":
                        tok_embd_b += sz_t
                    elif "per_layer_token_embd" in name_t:
                        ple_b += sz_t
                payload_b = max(0, st.st_size - data_start)
                dense_gpu_b = max(0, payload_b - routed_b - tok_embd_b - ple_b)
                mib_div = 1024.0 * 1024.0
                out["gpu_dense_mib"] = round(dense_gpu_b / mib_div, 1)
                out["token_embd_mib"] = round(tok_embd_b / mib_div, 1)
                out["routed_experts_mib"] = round(routed_b / mib_div, 1)
                exp_per_layer = int(meta.get("qwen4exp.expert_count") or meta.get("qwen3moe.expert_count") or 256)
                if n_exp_layers > 0:
                    slots_tot = n_exp_layers * exp_per_layer
                    out["expert_slots_total"] = slots_tot
                    out["per_expert_mib"] = round((routed_b / mib_div) / slots_tot, 4) if slots_tot > 0 else 0.0
    except Exception as exc:
        out["error"] = f"Не удалось прочитать GGUF: {exc}"
        out["error_en"] = f"Failed to read GGUF: {exc}"
        return out

    arch = str(meta.get("general.architecture") or "").lower()
    gname = str(meta.get("general.name") or meta.get("general.basename") or p.stem)
    proj = str(meta.get("clip.projector_type") or "").lower()
    has_vis = bool(meta.get("clip.has_vision_encoder"))

    out["arch"] = arch
    out["name"] = gname
    out["quant"] = _infer_quant_label(p.name, meta)
    out["has_ple"] = has_ple
    out["has_blk0"] = has_blk0
    out["projector_type"] = proj

    # Classify role strictly
    if arch == "qwen4exp" and has_blk0:
        role = "qwen4"
    elif has_ple and not has_blk0:
        role = "ngram"
    elif arch == "clip" and (has_vis or has_vision_blk):
        # Verify it is Qwen4's qwen3vl_merger projector (reject Gemma4/LLaVA mmproj!)
        is_qwen4_mmproj = (
            "qwen3vl" in proj
            or "qwen4" in gname.lower()
            or "qwen4" in p.name.lower()
            or (n_tensors >= 200 and st.st_size >= 400_000_000 and "gemma" not in gname.lower() and "gemma" not in p.name.lower())
        )
        role = "mmproj" if is_qwen4_mmproj else "other_mmproj"
    elif arch:
        role = f"other_model:{arch}"
    else:
        role = "unknown"

    out["role"] = role

    if expected_role:
        if role == expected_role:
            out["valid"] = True
        elif expected_role == "qwen4":
            if role == "ngram":
                out["error"] = "Это N-gram таблица (shard 2), а сюда нужна основная модель Qwen4 (shard 1)"
                out["error_en"] = "This is the N-gram table (shard 2); the main Qwen4 model (shard 1) is required here"
            elif role in ("mmproj", "other_mmproj"):
                out["error"] = "Это mmproj-файл (Vision), а сюда нужна основная модель Qwen4"
                out["error_en"] = "This is a Vision mmproj file; the main Qwen4 model is required here"
            elif role.startswith("other_model:"):
                out["error"] = f"Неподходящая модель ({arch}): требуется семейство Qwen4 (qwen4exp)"
                out["error_en"] = f"Unsupported model ({arch}): Qwen4 family (qwen4exp) is required"
            else:
                out["error"] = "Файл не является основной моделью Qwen4-35B-A3B (qwen4exp)"
                out["error_en"] = "File is not a Qwen4-35B-A3B main model (qwen4exp)"
        elif expected_role == "ngram":
            if role == "qwen4":
                out["error"] = "Это основная модель Qwen4 (shard 1), а сюда нужен N-gram файл (shard 2 / ngram)"
                out["error_en"] = "This is the main Qwen4 model (shard 1); the N-gram table (shard 2) is required here"
            elif role in ("mmproj", "other_mmproj"):
                out["error"] = "Это mmproj-файл (Vision), а сюда нужна N-gram таблица (per_layer_token_embd)"
                out["error_en"] = "This is a Vision mmproj file; the N-gram table (per_layer_token_embd) is required here"
            else:
                out["error"] = "В файле нет таблицы N-gram (per_layer_token_embd.weight)"
                out["error_en"] = "File does not contain an N-gram table (per_layer_token_embd.weight)"
        elif expected_role == "mmproj":
            if role == "other_mmproj":
                out["error"] = f"Это mmproj от другой модели ({gname}), нужен mmproj от Qwen4-35B-A3B"
                out["error_en"] = f"This mmproj belongs to another model ({gname}); a Qwen4-35B-A3B mmproj is required"
            elif role == "qwen4":
                out["error"] = "Это основная модель Qwen4, а сюда нужен Vision-проектор mmproj для Qwen4-35B-A3B"
                out["error_en"] = "This is the main Qwen4 model; a Qwen4-35B-A3B Vision mmproj file is required here"
            elif role == "ngram":
                out["error"] = "Это N-gram таблица, а сюда нужен Vision-проектор mmproj для Qwen4-35B-A3B"
                out["error_en"] = "This is the N-gram table; a Qwen4-35B-A3B Vision mmproj file is required here"
            else:
                out["error"] = "Файл не является Vision-проектором mmproj для Qwen4-35B-A3B"
                out["error_en"] = "File is not a Vision mmproj projector for Qwen4-35B-A3B"
    else:
        out["valid"] = role in ("qwen4", "ngram", "mmproj")

    return out


def scan_models_folder(folder_path: str) -> dict[str, Any]:
    """Scan a user folder (and 1 level of subfolders) for Qwen4 model, N-gram, and mmproj."""
    raw = (folder_path or "").strip().strip('"').strip("'")
    if not raw:
        return {"ok": False, "error": "Папка не указана", "error_en": "Folder not specified"}
    root = Path(raw)
    if not root.is_dir():
        return {"ok": False, "error": f"Папка не найдена: {root}", "error_en": f"Folder not found: {root}"}

    candidates: list[Path] = []
    try:
        for entry in root.iterdir():
            if entry.is_file() and entry.suffix.lower() == ".gguf":
                candidates.append(entry)
            elif entry.is_dir() and not entry.name.startswith(".") and entry.name.lower() not in ("$recycle.bin", "system volume information"):
                try:
                    for sub in entry.iterdir():
                        if sub.is_file() and sub.suffix.lower() == ".gguf":
                            candidates.append(sub)
                except OSError:
                    pass
    except OSError as exc:
        return {"ok": False, "error": f"Ошибка чтения папки: {exc}", "error_en": f"Failed to read folder: {exc}"}

    found: dict[str, list[dict[str, Any]]] = {"qwen4": [], "ngram": [], "mmproj": []}
    for fp in sorted(candidates, key=lambda x: x.name.lower()):
        info = probe_gguf(str(fp))
        if info["role"] in found:
            info["valid"] = True
            found[info["role"]].append(info)

    # Prefer matching sibling shard 2 and same-dir mmproj for the chosen qwen4 shard 1
    picked: dict[str, dict[str, Any] | None] = {"qwen4": None, "ngram": None, "mmproj": None}
    if found["qwen4"]:
        q_list = sorted(found["qwen4"], key=lambda d: d["path"].lower())
        picked["qwen4"] = q_list[0]
    if found["ngram"]:
        if picked["qwen4"]:
            q_stem = Path(picked["qwen4"]["path"]).name.replace("00001-of-00002", "00002-of-00002")
            exact = [n for n in found["ngram"] if Path(n["path"]).name.lower() == q_stem.lower()]
            if exact:
                picked["ngram"] = exact[0]
        if not picked["ngram"]:
            n_list = sorted(found["ngram"], key=lambda d: (-d["size_bytes"], d["path"].lower()))
            picked["ngram"] = n_list[0]
    if found["mmproj"]:
        if picked["qwen4"]:
            q_parent = Path(picked["qwen4"]["path"]).parent
            same_dir = [m for m in found["mmproj"] if Path(m["path"]).parent == q_parent]
            if same_dir:
                picked["mmproj"] = same_dir[0]
        if not picked["mmproj"]:
            picked["mmproj"] = found["mmproj"][0]

    return {
        "ok": True,
        "folder": str(root),
        "scanned": len(candidates),
        "picked": picked,
        "candidates": found,
    }


def _classify_gpu_name(name: str) -> tuple[str, bool, str]:
    """Return (family_id, supported, note) from NVIDIA GPU product name."""
    s = (name or "").upper()
    if not s:
        return ("rtx_ampere", True, "")
    # Ada Lovelace (check before RTX 50xx so workstation "RTX 5000 Ada" matches Ada)
    if re.search(r"\bRTX\s*40\d{2}\b|\bADA\b|\bL40S?\b|\bL4\b", s):
        return ("rtx_ada", True, "")
    # Blackwell (RTX 50xx, RTX PRO Blackwell, B100/B200)
    if re.search(r"\bRTX\s*50\d{2}\b|\bBLACKWELL\b|\bB[12]00\b", s):
        return ("rtx_blackwell", True, "")
    # Ampere (RTX 30xx, RTX 2050 Mobile GA107, A100, A6000, A5000, A4000, A40, A10, RTX A2000)
    if re.search(r"\bRTX\s*30\d{2}\b|\bRTX\s*2050\b|\bRTX\s*A\d{4}\b|\bA(?:100|40|30|16|10|2)\b", s):
        return ("rtx_ampere", True, "")
    # RTX Turing (RTX 20xx, Quadro RTX 4000/5000/6000/8000, Titan RTX, T4)
    if re.search(r"\bRTX\s*20\d{2}\b|\bQUADRO\s+RTX\b|\bTITAN\s+RTX\b|\bTESLA\s+T4\b", s):
        return ("rtx_turing", True, "")
    # GTX Turing (GTX 16xx)
    if re.search(r"\bGTX\s*16\d{2}\b", s):
        return ("gtx_turing", True, "")
    # GTX Pascal (GTX 10xx, Titan X Pascal, Titan Xp, P40, P100, P4)
    if re.search(r"\bGTX\s*10\d{2}\b|\bTITAN\s+XP\b|\bP(?:100|40|4)\b|\bQUADRO\s+P\d{4}\b", s):
        return ("gtx_pascal", True, "GTX Pascal работает через CUDA 12 движок (engine-poly-cuda12).")
    # Unsupported older NVIDIA (Maxwell GTX 9xx, Kepler GTX 7xx/6xx)
    if re.search(r"\bGTX\s*[679]\d{2}\b|\bGT\s*\d{3}\b|\bQUADRO\s+[KM]\d{3,4}\b|\bTESLA\s+K\d{2}\b", s):
        return ("unsupported", False, f"Видеокарта {name} (Maxwell/Kepler или старше) не поддерживается PolyStrata.")
    return ("rtx_ampere", True, "")


def _nearest_option(val: float, options: list[int]) -> int:
    return min(options, key=lambda x: abs(x - val))


def _hardware_summary_from_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    """Map deep hw_analyzer snapshot into flat pc_config fields + attach full snapshot."""
    gpu = snap.get("gpu") or {}
    ram = snap.get("ram") or {}
    cpu = snap.get("cpu") or {}
    vram_total_mib = int(gpu.get("vram_total_mib") or 0)
    gpu_supported = bool(gpu.get("supported", True)) if gpu else False
    gpu_fam = str(gpu.get("family") or "rtx_ampere")
    if gpu_fam not in GPU_FAMILY_MAP:
        gpu_fam = "gtx_pascal" if not gpu_supported else "rtx_ampere"

    return {
        "gpu_index": int(gpu.get("index") or 0),
        "gpu_name": str(gpu.get("name") or ""),
        "gpu_family": gpu_fam,
        "gpu_supported": gpu_supported,
        "gpu_note": str(gpu.get("note") or ("" if gpu else "Видеокарта NVIDIA не обнаружена через nvidia-smi.")),
        "gpu_note_en": str(gpu.get("note_en") or ("" if gpu else "NVIDIA GPU was not detected via nvidia-smi.")),
        "vram_gb": _nearest_option(vram_total_mib / 1024.0, VRAM_OPTIONS_GB) if vram_total_mib > 0 else 8,
        "vram_raw_mib": vram_total_mib,
        "vram_usable_mib": int(gpu.get("vram_usable_mib") or 0),
        "vram_driver_reserved_mib": int(gpu.get("vram_driver_reserved_mib") or 0),
        "dxgi_budget_mib": int(gpu.get("dxgi_budget_mib") or 0),
        "driver": str(gpu.get("driver") or ""),
        "driver_major": int(gpu.get("driver_major") or 0),
        "ram_gb": int(ram.get("nominal_gib") or 16),
        "ram_raw_gb": float(ram.get("visible_gib") or 16.0),
        "ram_type": str(ram.get("type") or "DDR4"),
        "ram_channels": int(ram.get("channels") or 2),
        "ram_sticks": int(ram.get("sticks") or 0),
        "has_igpu": bool(snap.get("has_igpu")),
        "display_on_dgpu": bool(snap.get("display_on_dgpu", True)),
        "cpu_cores_phys": int(cpu.get("physical_cores") or max(4, (os.cpu_count() or 8) // 2)),
        "cpu_cores_logical": int(cpu.get("logical_threads") or (os.cpu_count() or 8)),
        "engines_installed": {
            "cuda13": (ENGINE_CUDA13_DIR / "strata-poly.exe").is_file(),
            "cuda12": (ENGINE_CUDA12_DIR / "strata-poly.exe").is_file(),
        },
        "uvx_found": bool(find_uvx_path()),
        "blender_found": bool(find_blender_path()),
        "snapshot": snap,
    }


def detect_pc_hardware(force: bool = False) -> dict[str, Any]:
    """Return cached one-shot hardware analysis (or force a fresh deep scan)."""
    snap = hw_analyzer.get_or_run_hardware_analysis(force=force)
    return _hardware_summary_from_snapshot(snap)


def find_uvx_path() -> str:
    found = shutil.which("uvx")
    if found:
        return found
    for cand in (
        Path.home() / ".local" / "bin" / "uvx.exe",
        Path.home() / ".cargo" / "bin" / "uvx.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "uv" / "uvx.exe",
    ):
        if cand.is_file():
            return str(cand)
    return ""


def find_blender_path() -> str:
    found = shutil.which("blender")
    if found:
        return found
    base = Path(r"C:\Program Files\Blender Foundation")
    if base.is_dir():
        for d in sorted(base.iterdir(), reverse=True):
            exe = d / "blender.exe"
            if exe.is_file():
                return str(exe)
    return ""


def get_python_exe() -> Path:
    """Resolve portable Python or venv Python relative to POLY_ROOT."""
    for cand in (
        TERM_DIR / "python" / "python.exe",
        TERM_DIR / ".venv" / "Scripts" / "python.exe",
    ):
        if cand.is_file():
            return cand
    return Path(os.sys.executable)


def get_cuda_lib_dirs(cuda_major: int) -> list[str]:
    """Find CUDA runtime DLL directories (cu13 or cu12) relative to POLY_ROOT."""
    dirs: list[str] = []
    if cuda_major == 12:
        cands = [
            TERM_DIR / "cuda12_libs",
            TERM_DIR / "engine-poly-cuda12",
            TERM_DIR / "python" / "Lib" / "site-packages" / "nvidia" / "cublas" / "bin",
            TERM_DIR / "python" / "Lib" / "site-packages" / "nvidia" / "cuda_runtime" / "bin",
            TERM_DIR / ".venv" / "Lib" / "site-packages" / "nvidia" / "cublas" / "bin",
            TERM_DIR / ".venv" / "Lib" / "site-packages" / "nvidia" / "cuda_runtime" / "bin",
        ]
    else:
        cands = [
            TERM_DIR / "cuda13_libs",
            TERM_DIR / "python" / "Lib" / "site-packages" / "nvidia" / "cu13" / "bin" / "x86_64",
            TERM_DIR / ".venv" / "Lib" / "site-packages" / "nvidia" / "cu13" / "bin" / "x86_64",
            TERM_DIR / "engine-poly",
        ]
    for c in cands:
        if c.is_dir():
            s = str(c)
            if s not in dirs:
                dirs.append(s)
    return dirs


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


def _ctx_bounds_for_mode(mode: str) -> tuple[int, int]:
    if mode == "blender3d":
        return CTX_MIN_BLENDER, CTX_MAX_BLENDER
    return CTX_MIN_CODING, CTX_MAX_CODING


def _align_context_value(val: float, mode: str) -> int:
    lo, hi = _ctx_bounds_for_mode(mode)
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
) -> tuple[int, float, int, float]:
    """Return (gpu_core_mib, routed_experts_mib, expert_slots_total, per_expert_mib) for any GGUF quant."""
    dense_mib = float(q_info.get("gpu_dense_mib") or 0.0)
    routed_mib = float(q_info.get("routed_experts_mib") or 0.0)
    slots_tot = int(q_info.get("expert_slots_total") or 0)
    per_exp = float(q_info.get("per_expert_mib") or 0.0)

    if dense_mib <= 0 or routed_mib <= 0:
        # Fallback estimation if GGUF hasn't been selected yet
        size_mib = float(q_info.get("size_mib") or round(14.47 * 1024))
        dense_mib = max(1400.0, min(4200.0, size_mib * 0.122))
        routed_mib = max(4000.0, size_mib - dense_mib - min(1400.0, size_mib * 0.065))
        slots_tot = 10496
        per_exp = routed_mib / slots_tot

    if slots_tot <= 0:
        slots_tot = 10496
    if per_exp <= 0:
        per_exp = routed_mib / slots_tot

    kv_b_per_tok = kv_bytes_per_token(kv)
    kv_max_mib = (kv_b_per_tok * int(max_context or 131072)) / (1024.0 * 1024.0)
    # --vram-pool allocates KV lazily from 0 MiB as the conversation grows, evicting cold experts.
    # For startup core sizing use working KV up to 32 768 tokens (so large max_context never triggers false !fits).
    kv_working_mib = min(kv_max_mib, (kv_b_per_tok * 32768) / (1024.0 * 1024.0))
    draft_mib = 65.0 if has_cyr_vocab else 144.0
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
) -> dict[str, Any]:
    """Compute universal, quant-aware free-VRAM dropdown options & speed zones for coding or blender3d."""
    prof = normalize_profile(profile_raw)
    is_blender = mode == "blender3d"
    snap = hw_snapshot if hw_snapshot is not None else hw_analyzer.load_cached_snapshot()
    geom = _resolve_vram_geometry(prof, snap)

    q_info = (models_probe or {}).get("qwen4") or {}
    if plan is None:
        plan = compute_engine_plan(
            prof,
            {"qwen4": q_info.get("path", ""), "ngram": ((models_probe or {}).get("ngram") or {}).get("path", ""), "mmproj": ((models_probe or {}).get("mmproj") or {}).get("path", "")},
            mode=mode,
            hw_snapshot=snap,
            probes_override=models_probe,
        )

    has_cyr = bool(plan.get("draft_vocab_file") and Path(str(plan["draft_vocab_file"])).is_file())
    gpu_core_mib, routed_mib, slots_tot, per_exp = _estimate_gpu_core_mib(
        q_info=q_info,
        kv=str(plan.get("kv") or "nvfp4"),
        max_context=int(plan.get("max_context") or 131072),
        has_cyr_vocab=has_cyr,
        vision_gpu=bool(plan.get("vision_gpu")),
        vram_gb=int(prof["vram_gb"]),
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


def _check_models_storage_warnings_i18n(models: dict[str, str], hw_snap: dict[str, Any] | None) -> tuple[list[str], list[str]]:
    """Warn (RU, EN) if the actual GGUF model or n-gram file resides on a spinning HDD."""
    if not isinstance(hw_snap, dict):
        return [], []
    vols = ((hw_snap.get("storage") or {}).get("volumes") or [])
    if not vols:
        return [], []
    vol_by_drv = {str(v.get("drive") or "").upper(): v for v in vols if v.get("drive")}
    seen_hdd: set[str] = set()
    warns_ru: list[str] = []
    warns_en: list[str] = []
    for role_ru, role_en, key in (("Модель Qwen4", "Qwen4 model", "qwen4"), ("Таблица N-gram", "N-gram table", "ngram")):
        raw = str(models.get(key) or "").strip()
        if not raw:
            continue
        drv = Path(raw).drive.upper()
        if not drv or drv in seen_hdd:
            continue
        vol = vol_by_drv.get(drv)
        if vol and vol.get("is_hdd"):
            seen_hdd.add(drv)
            mdl = f" ({vol['model']})" if vol.get("model") else ""
            warns_ru.append(
                f"{role_ru} лежит на жёстком диске HDD {drv}{mdl}. "
                "Таблица N-gram и холодные эксперты читаются напрямую с диска – для нормальной скорости перенеси файлы на NVMe или SATA SSD."
            )
            warns_en.append(
                f"{role_en} is stored on a spinning HDD {drv}{mdl}. "
                "The N-gram table and cold experts stream directly from disk — move these files to an NVMe or SATA SSD for good speed."
            )
    return warns_ru, warns_en


def _check_models_storage_warnings(models: dict[str, str], hw_snap: dict[str, Any] | None) -> list[str]:
    return _check_models_storage_warnings_i18n(models, hw_snap)[0]


def _merge_user_preserved_fields(cfg_obj: dict[str, Any], cfg_path: Path) -> dict[str, Any]:
    """Preserve user-edited MCP servers, disabled MCP list, MCP limits, sampling, and Engine Settings keys."""
    if not cfg_path.is_file():
        return cfg_obj
    try:
        old = json.loads(cfg_path.read_text(encoding="utf-8"))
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
    if isinstance(old.get("sampling"), dict):
        merged_samp = dict(cfg_obj.get("sampling") or {})
        merged_samp.update(old["sampling"])
        cfg_obj["sampling"] = merged_samp
    for key in ("script_filter", "thinking_max_codeblocks", "effort_position", "idle_unload_s", "engine_silence_s"):
        if key in old and old[key] is not None:
            cfg_obj[key] = old[key]
    return cfg_obj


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
) -> dict[str, Any]:
    """Compute exact strata-poly arguments, env, vision settings, warnings and summary."""
    prof = normalize_profile(profile_raw)
    models = models_raw or {}
    if probes_override:
        q_info = probes_override.get("qwen4") or {}
        n_info = probes_override.get("ngram") or {}
        m_info = probes_override.get("mmproj") or {}
    else:
        q_info = probe_gguf(models.get("qwen4", ""), "qwen4") if models.get("qwen4") else {}
        n_info = probe_gguf(models.get("ngram", ""), "ngram") if models.get("ngram") else {}
        m_info = probe_gguf(models.get("mmproj", ""), "mmproj") if models.get("mmproj") else {}

    model_gb = float(q_info.get("size_gib") or 14.47)
    ple_gb = float(n_info.get("size_gib") or 20.27)
    quant_label = str(q_info.get("quant") or "IQ3_XXS")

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

    # 2. KV format & max_context (q4_0 is strictly banned on Qwen4 due to quality drop; only nvfp4 / q8_0 / fp16)
    kv_ov = str(prof.get("kv_override") or "auto").lower()
    if fam["supports_nvfp4_kv"]:
        if eff_vram_gb <= 6.5:
            kv = "nvfp4"
            max_context = 98304
        elif eff_vram_gb <= 8.5:
            kv = "nvfp4"
            max_context = 229376
        elif eff_vram_gb <= 16.5:
            kv = "nvfp4"
            max_context = 262144
        else:
            # 24–32 GB max mode: use q8_0 when whole model + KV fits with plenty of room, else nvfp4
            if eff_vram_gb >= (model_gb + 4.5):
                kv = "q8_0"
            else:
                kv = "nvfp4"
            max_context = 262144
    else:
        # Turing (RTX 20 / GTX 16) and Pascal (GTX 10): --kv nvfp4 is rejected by engine (requires SM80+); use lossless q8_0
        kv = "q8_0"
        if eff_vram_gb <= 6.5:
            max_context = 65536
        elif eff_vram_gb <= 8.5:
            max_context = 131072
        elif eff_vram_gb <= 12.5:
            max_context = 196608
        else:
            max_context = 262144

    if kv_ov in ("nvfp4", "q8_0", "fp16"):
        if kv_ov == "nvfp4" and not fam["supports_nvfp4_kv"]:
            kv = "q8_0"
        else:
            kv = kv_ov
            if kv == "fp16" and eff_vram_gb <= 8.5:
                max_context = min(max_context, 98304)
            elif kv == "q8_0" and eff_vram_gb <= 6.5:
                max_context = min(max_context, 65536)

    rec_max_context = _align_context_value(max_context, mode)
    max_context = _align_context_value(ctx_ov, mode) if ctx_ov is not None else rec_max_context

    # 3. Unified VRAM bounds & flag translation (single source of truth shared with YourPC dropdown)
    draft_vocab_path = TERM_DIR / "data" / "draft_vocab_cyrillic.bin"
    geom = _resolve_vram_geometry(prof, snap_for_geom)
    gpu_core_mib, routed_mib, _slots_tot, _per_exp = _estimate_gpu_core_mib(
        q_info=q_info,
        kv=kv,
        max_context=max_context,
        has_cyr_vocab=draft_vocab_path.is_file(),
        vision_gpu=False,
        vram_gb=vram_gb,
    )
    bounds = _compute_vram_bounds(prof, geom, mode, gpu_core_mib, routed_mib)
    if vram_free_ov is not None:
        target_free_mib = max(bounds["min_free_mib"], min(bounds["max_free_mib"], int(vram_free_ov)))
    else:
        target_free_mib = bounds["recommended_free_mib"]
    vram_physical, vram_reserve_mib = _translate_free_target_to_flags(target_free_mib, geom)

    # Decide Vision GPU vs CPU dynamically from real available VRAM after user's reserve and model size
    avail_model_vram_mib = max(0, int(geom["usable_mib"]) - int(target_free_mib))
    fits_100_with_vision = (avail_model_vram_mib >= (gpu_core_mib + routed_mib)) and (int(target_free_mib) >= 2048)
    large_pool_with_room = (
        avail_model_vram_mib >= 16384
        and (avail_model_vram_mib - gpu_core_mib) >= 14336
        and int(target_free_mib) >= 1024
    )
    vision_gpu = bool(
        vram_gb >= 24
        and vram_mode == "max"
        and cuda_major == 13
        and (fits_100_with_vision or large_pool_with_room)
    )

    # 4. Cold experts estimate (computed AFTER real target_free_mib / override) + PLE + RAM experts budget
    vram_for_experts_gb = max(0.4, (geom["usable_mib"] - target_free_mib - gpu_core_mib) / 1024.0)
    cold_experts_gb = max(0.0, (routed_mib / 1024.0) - vram_for_experts_gb)
    os_headroom_gb = 8.5 if not is_blender else 10.5

    # Qwen4 n-gram PLE table (~20.3 GiB) is ALWAYS streamed directly from SSD (--ple-direct)
    # with hot-row RAM cache + lookahead, regardless of host RAM size (16..96+ GiB).
    ple_direct = True

    if ram_gb <= 8:
        warnings.append("8 ГиБ RAM – ниже минимума для Qwen4-35B-A3B (рекомендуется 16+ ГиБ). Будет активный своп с SSD.")
        warnings_en.append("8 GB RAM is below the recommended 16 GB+ minimum for Qwen4-35B-A3B. Expect active SSD paging.")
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
        ple_cache_rows = 524288 if not is_blender else 262144
        conv_cache_min_free_mib = 800   # soft_floor = 1000 MiB (prevents continuous 1600 MiB trim thrashing on 16 GiB)
        if model_gb >= 19.0 and eff_vram_gb <= 8.5:
            warnings.append(
                f"Квант {quant_label} ({model_gb:.2f} ГиБ) тяжеловат для 16 ГиБ RAM + {vram_gb} ГиБ VRAM – часть экспертов будет подгружаться с SSD. Для макс. скорости лучше IQ2_S / Q2_K_XL / IQ3_XXS."
            )
            warnings_en.append(
                f"Quant {quant_label} ({model_gb:.2f} GB) is heavy for 16 GB RAM + {vram_gb} GB VRAM — some experts will stream from SSD. Lighter quants (e.g. IQ2_S / Q2_K_XL / IQ3_XXS) run faster."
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
        ple_cache_rows = 524288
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
        ple_cache_rows = 524288 if is_blender else 1048576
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
    st_w_ru, st_w_en = _check_models_storage_warnings_i18n(models, snap_for_geom)
    warnings.extend(st_w_ru)
    warnings_en.extend(st_w_en)

    vram_mode_txt = f"лимит {vram_cap_pct}% ({eff_vram_gb:.1f} ГиБ)" if (vram_gb >= 16 and vram_mode == "swap") else f"максимум ({vram_gb} ГиБ)"
    vram_mode_txt_en = f"cap {vram_cap_pct}% ({eff_vram_gb:.1f} GiB)" if (vram_gb >= 16 and vram_mode == "swap") else f"max ({vram_gb} GiB)"
    ple_txt = f"PLE direct (SSD, кэш {ple_cache_rows // 1024}K строк)"
    ple_txt_en = f"PLE direct (SSD, {ple_cache_rows // 1024}K row cache)"
    ram_exp_txt = "все холодные эксперты (-1)" if ram_experts_mib == -1 else f"{ram_experts_mib} МиБ"
    ram_exp_txt_en = "all cold experts (-1)" if ram_experts_mib == -1 else f"{ram_experts_mib} MiB"
    if cold_pool:
        ram_exp_txt += " (Cold Pool)"
        ram_exp_txt_en += " (Cold Pool)"
    vis_txt = "GPU (по запросу, elastic)" if vision_gpu else "CPU (0 МиБ VRAM)"
    vis_txt_en = "GPU (on-demand, elastic)" if vision_gpu else "CPU (0 MiB VRAM)"

    ctx_txt = f"{max_context:,}".replace(",", " ")
    ctx_txt_en = f"{max_context:,}"
    summary = [
        f"Движок: CUDA {cuda_major} · GPU: {fam['label']} ({vram_mode_txt})",
        f"KV-кэш: {kv} · Контекст: {ctx_txt} ток. · {'прямой режим VRAM' if vram_physical else 'бюджет Windows'} (резерв {vram_reserve_mib} МиБ)",
        f"RAM-эксперты: {ram_exp_txt} · {ple_txt}",
        f"CPU потоки: {threads} ({ram_type} {ram_ch}ch) · Vision: {vis_txt}",
    ]
    summary_en = [
        f"Engine: CUDA {cuda_major} · GPU: {fam['label']} ({vram_mode_txt_en})",
        f"KV cache: {kv} · Context: {ctx_txt_en} tok · {'direct VRAM mode' if vram_physical else 'Windows budget'} (reserve {vram_reserve_mib} MiB)",
        f"RAM experts: {ram_exp_txt_en} · {ple_txt_en}",
        f"CPU threads: {threads} ({ram_type} {ram_ch}ch) · Vision: {vis_txt_en}",
    ]

    return {
        "preset": prof["preset"],
        "gpu_index": gpu_index,
        "cuda": cuda_major,
        "engine_dir": str(engine_dir),
        "engine_installed": engine_installed,
        "kv": kv,
        "max_context": max_context,
        "recommended_max_context": rec_max_context,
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
        "ple_ahead": True,
        "io_threads": io_threads,
        "lookup_aimd": True,
        "stage_ring": stage_ring,
        "stage_next": stage_next,
        "expert_swaps": expert_swaps,
        "draft_head_q4": True,
        "draft_vocab_file": str(draft_vocab_path) if draft_vocab_path.is_file() else None,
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


def _ensure_qwen4_tokenizer(tokenizer_dir: Path, model_gguf: str) -> None:
    """Auto-extract Qwen4 tokenizer from shard-1 GGUF on fresh source checkouts when packs/ is absent."""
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
            timeout=60,
            check=False,
            **_no_window_kwargs(),
        )
    except Exception:
        pass


def _build_strata_config(
    mode: str,
    profile: dict[str, Any],
    models: dict[str, str],
    plan: dict[str, Any],
) -> dict[str, Any]:
    """Assemble a complete strata-qwen4-{coding|blender3d}.json config dict."""
    is_blender = mode == "blender3d"
    eng_dir = Path(plan["engine_dir"])
    exe = eng_dir / "strata-poly.exe"
    vision_exe = eng_dir / "strata-vision.exe"
    if not vision_exe.is_file():
        vision_exe = ENGINE_CUDA13_DIR / "strata-vision.exe"

    py_exe = get_python_exe()
    lib_dirs = get_cuda_lib_dirs(int(plan["cuda"]))
    tokenizer_dir = PACKS_DIR / "tokenizer"
    _ensure_qwen4_tokenizer(tokenizer_dir, models.get("qwen4", ""))
    expert_profile = PACKS_DIR / "expert-profile.txt"
    if not expert_profile.is_file():
        fallback_ep = TERM_DIR / "data" / "expert-profile-qwen4.txt"
        if fallback_ep.is_file():
            expert_profile = fallback_ep

    args: list[str] = [
        "--model", models["qwen4"],
        "--ple-gguf", models["ngram"],
        "--max-context", str(plan["max_context"]),
    ]
    if expert_profile.is_file():
        args += ["--expert-profile", str(expert_profile)]
    args += ["--kv", str(plan["kv"])]
    if plan.get("vram_pool", True):
        args.append("--vram-pool")
    if plan.get("vram_physical"):
        args.append("--vram-physical")
    args += ["--vram-reserve-mib", str(plan["vram_reserve_mib"])]
    args += ["--ram-experts-mib", str(plan["ram_experts_mib"])]
    if plan.get("ple_direct"):
        args.append("--ple-direct")
    if int(plan.get("stage_ring") or 0) > 0:
        args += ["--stage-ring", str(plan["stage_ring"])]
    if int(plan.get("stage_next") or 0) > 0:
        args += ["--stage-next", str(plan["stage_next"])]
    if int(plan.get("expert_swaps") or 0) > 0:
        args += ["--expert-swaps", str(int(plan["expert_swaps"]))]
    if plan.get("draft_head_q4", True):
        args.append("--draft-head-q4")
    dv_file = plan.get("draft_vocab_file")
    if dv_file and Path(str(dv_file)).is_file():
        args += ["--draft-vocab-file", str(dv_file)]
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
    if plan.get("ple_direct"):
        env["STRATA_PLE_CACHE_ROWS"] = str(plan["ple_cache_rows"])
        if plan.get("ple_ahead", True):
            env["STRATA_QWEN4_PLE_AHEAD"] = "1"
    if plan.get("lookup_aimd", True):
        env["STRATA_POLY_LOOKUP_AIMD"] = "1"
    if plan.get("cold_pool"):
        env["STRATA_COLD_POOL"] = "1"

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

    return {
        "exe": str(exe),
        "args": args,
        "env": env,
        "cwd": str(TERM_DIR),
        "tokenizer": str(tokenizer_dir),
        "model_name": f"qwen4-35b-a3b-{q_slug}",
        "display_name": (
            f"Qwen4-35B-A3B {quant} [3D Blender MCP + Vision]"
            if is_blender else
            f"Qwen4-35B-A3B {quant} [Coding MCP + Shell + Vision]"
        ),
        "arch": "qwen4exp",
        "log": str(TERM_DIR / ("strata-qwen4-blender3d.log" if is_blender else "strata-qwen4-coding.log")),
        "lib_dirs": lib_dirs,
        "port": 8080,
        "gpu": int(plan.get("gpu_index") or 0),
        "gpus_asked": True,
        "cuda": int(plan["cuda"]),
        "reasoning_budget_tokens": min(12288, max_reasoning_budget(int(plan["max_context"]))),
        "effort_position": "start",
        "drop_oldest": False,
        "shared_prefix_mib": 384,
        "script_filter": "ban-cjk",
        "sampling": {
            "temperature": 1.0,
            "top_p": 0.95,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 0.0,
            "repetition_penalty": 1.0,
        },
        "vision": {
            "exe": str(vision_exe),
            "mmproj": models["mmproj"],
            "model": models["qwen4"],
            "gpu": bool(plan["vision_gpu"]),
            **({"elastic": True} if plan["vision_gpu"] else {}),
            **({"elastic_idle_s": 0} if plan.get("vision_unload_after_encode") else {}),
            "max_size": [1024, 1024],
            "max_tokens": 1024,
            "threads": int(plan["vision_threads"]),
        },
        "mcp_servers": mcp_servers,
        "mcp": {
            "image_results": True,
            "timeout_s": 90,
            "max_result_chars": 24000,
            "max_rounds": 200,
        },
    }


def _extract_models_from_existing_cfg(cfg_path: Path) -> dict[str, str]:
    """Read qwen4 / ngram / mmproj paths from an existing strata-qwen4-*.json if present."""
    out = {"qwen4": "", "ngram": "", "mmproj": ""}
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
                out["qwen4"] = str(args[i + 1])
            elif a == "--ple-gguf":
                out["ngram"] = str(args[i + 1])
    if out["qwen4"] and not out["ngram"]:
        # Infer sibling shard 2 (e.g. -00001-of-00002.gguf -> -00002-of-00002.gguf)
        p1 = Path(out["qwen4"])
        cand = p1.with_name(p1.name.replace("00001-of-00002", "00002-of-00002"))
        if cand != p1 and cand.is_file():
            out["ngram"] = str(cand)
    vis = d.get("vision") or {}
    if isinstance(vis, dict) and vis.get("mmproj"):
        out["mmproj"] = str(vis["mmproj"])
    return out


def compute_context_controls(
    profile_raw: dict[str, Any],
    models_probe: dict[str, Any] | None = None,
    hw_snapshot: dict[str, Any] | None = None,
    mode: str = "coding",
    plan: dict[str, Any] | None = None,
    vram_ctrl: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute per-mode custom context metadata, KV memory impact, B_max(C), and auto-compact threshold."""
    prof = normalize_profile(profile_raw)
    snap = hw_snapshot if hw_snapshot is not None else hw_analyzer.load_cached_snapshot()
    q_info = (models_probe or {}).get("qwen4") or {}
    if plan is None:
        plan = compute_engine_plan(
            prof,
            {
                "qwen4": q_info.get("path", ""),
                "ngram": ((models_probe or {}).get("ngram") or {}).get("path", ""),
                "mmproj": ((models_probe or {}).get("mmproj") or {}).get("path", ""),
            },
            mode=mode,
            hw_snapshot=snap,
            probes_override=models_probe,
        )
    if vram_ctrl is None:
        vram_ctrl = compute_vram_controls(prof, models_probe, snap, mode=mode, plan=plan)

    min_ctx, max_ctx = _ctx_bounds_for_mode(mode)
    rec_ctx = _align_context_value(int(plan.get("recommended_max_context") or plan.get("max_context") or 131072), mode)
    ov_val = (prof.get("max_context_override") or {}).get(mode)
    cur_ctx = _align_context_value(ov_val, mode) if ov_val is not None else rec_ctx
    is_overridden = ov_val is not None and cur_ctx != rec_ctx

    kv_fmt = str(plan.get("kv") or "nvfp4").lower()
    kv_bpt = kv_bytes_per_token(kv_fmt)
    kv_max_mib = round((kv_bpt * cur_ctx) / (1024.0 * 1024.0), 1)
    kv_max_gib = round(kv_max_mib / 1024.0, 2)

    routed_mib = float(vram_ctrl.get("routed_experts_mib") or 12100.0)
    slots_tot = int(vram_ctrl.get("expert_slots_total") or 10496)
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
        "min_ctx": min_ctx,
        "max_ctx": max_ctx,
        "step": CTX_STEP,
        "recommended_ctx": rec_ctx,
        "current_ctx": cur_ctx,
        "is_overridden": is_overridden,
        "quick_presets": list(CTX_QUICK_PRESETS.get(mode, CTX_QUICK_PRESETS["coding"])),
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


def validate_setup_state() -> dict[str, Any]:
    """Check whether PC profile & all 3 model files are valid on disk right now.

    Ensures the one-shot hardware snapshot (chats/hw_snapshot.json) exists once on first
    launch and loads instantaneously from cache on all subsequent starts.
    """
    hw_snap = hw_analyzer.get_or_run_hardware_analysis(force=False)
    hw_summary = _hardware_summary_from_snapshot(hw_snap)
    phys_cores = int((hw_snap.get("cpu") or {}).get("physical_cores") or 0) or None

    saved = load_saved_state()

    if saved is None:
        return {
            "ready": False,
            "configured": False,
            "step": 1,
            "reason": "first_run",
            "profile": None,
            "models": {"qwen4": "", "ngram": "", "mmproj": ""},
            "models_probe": {
                "qwen4": probe_gguf("", "qwen4"),
                "ngram": probe_gguf("", "ngram"),
                "mmproj": probe_gguf("", "mmproj"),
            },
            "missing_models": ["qwen4", "ngram", "mmproj"],
            "plan_coding": None,
            "plan_blender": None,
            "hw_snapshot": hw_snap,
            "detected_hardware": hw_summary,
            "app_version": get_app_version(),
        }

    prof = normalize_profile(saved.get("profile"))
    models_raw = saved.get("models") or {}
    models = {
        "qwen4": str(models_raw.get("qwen4") or ""),
        "ngram": str(models_raw.get("ngram") or ""),
        "mmproj": str(models_raw.get("mmproj") or ""),
    }
    probes = {k: probe_gguf(models[k], k) for k in ("qwen4", "ngram", "mmproj")}
    missing = [k for k in ("qwen4", "ngram", "mmproj") if not probes[k]["valid"]]

    plan_coding = compute_engine_plan(prof, models, "coding", phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=probes)
    plan_blender = compute_engine_plan(prof, models, "blender3d", phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=probes)
    vram_controls = {
        "coding": compute_vram_controls(prof, probes, hw_snap, "coding", plan=plan_coding),
        "blender3d": compute_vram_controls(prof, probes, hw_snap, "blender3d", plan=plan_blender),
    }
    context_controls = {
        "coding": compute_context_controls(prof, probes, hw_snap, "coding", plan=plan_coding, vram_ctrl=vram_controls["coding"]),
        "blender3d": compute_context_controls(prof, probes, hw_snap, "blender3d", plan=plan_blender, vram_ctrl=vram_controls["blender3d"]),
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

    # Fast (<2 ms) live display wiring check to catch external HDMI/USB-C monitors plugged into dGPU after initial scan
    primary_gpu_name = str((hw_snap.get("gpu") or {}).get("name") or "")
    multi_nv = len(hw_snap.get("nvidia_gpus") or []) > 1
    live_disp = hw_analyzer.probe_display_on_dgpu_fast(primary_gpu_name, multi_nv=multi_nv)
    display_changed_to_dgpu = bool(
        live_disp.get("ok")
        and live_disp.get("display_on_dgpu") is True
        and not bool(prof.get("display_on_dgpu"))
        and bool(plan_coding.get("vram_physical"))
    )

    # Detect if core hardware upgraded/changed compared to saved profile (e.g. RAM 16 -> 32 GiB or new GPU)
    hw_changed_reason = str(hw_snap.get("hardware_changed_reason") or "")
    hw_changed_reason_en = str(hw_snap.get("hardware_changed_reason_en") or "")

    return {
        "ready": ready,
        "configured": configured,
        "step": step,
        "reason": reason,
        "profile": prof,
        "models": models,
        "models_probe": probes,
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
) -> dict[str, Any]:
    """Validate, persist chats/pc_profile.json, and write strata-qwen4-{coding,blender3d}.json."""
    saved = load_saved_state() or {}
    prof = normalize_profile(profile_raw if profile_raw is not None else saved.get("profile"))
    prev_models = saved.get("models") or _extract_models_from_existing_cfg(ENGINE_CODING_CFG)
    models = {
        "qwen4": str((models_raw or {}).get("qwen4") if models_raw and "qwen4" in models_raw else prev_models.get("qwen4", "")).strip().strip('"'),
        "ngram": str((models_raw or {}).get("ngram") if models_raw and "ngram" in models_raw else prev_models.get("ngram", "")).strip().strip('"'),
        "mmproj": str((models_raw or {}).get("mmproj") if models_raw and "mmproj" in models_raw else prev_models.get("mmproj", "")).strip().strip('"'),
    }

    probes = {k: probe_gguf(models[k], k) for k in ("qwen4", "ngram", "mmproj")}
    invalid = {k: probes[k]["error"] for k in ("qwen4", "ngram", "mmproj") if not probes[k]["valid"]}
    if invalid:
        return {
            "ok": False,
            "error": "Не все файлы модели валидны",
            "error_en": "One or more model files are invalid",
            "invalid": invalid,
            "models_probe": probes,
        }

    plan_coding = compute_engine_plan(prof, models, "coding")
    plan_blender = compute_engine_plan(prof, models, "blender3d")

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

    for mode, cfg_path, plan in (
        ("coding", ENGINE_CODING_CFG, plan_coding),
        ("blender3d", ENGINE_BLENDER_CFG, plan_blender),
    ):
        cfg_obj = _merge_user_preserved_fields(_build_strata_config(mode, prof, models, plan), cfg_path)
        tmp = cfg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg_obj, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(cfg_path)

    new_state = {
        "version": 1,
        "configured": True,
        "updated_at": int(time.time()),
        "profile": prof,
        "models": models,
    }
    save_state(new_state)
    return {
        "ok": True,
        "state": validate_setup_state(),
    }


def apply_vram_overrides(overrides: dict[str, Any]) -> dict[str, Any]:
    """Update per-mode free-VRAM target (coding and/or blender3d) cleanly on disk."""
    saved = load_saved_state()
    if not saved or not saved.get("profile"):
        return {
            "ok": False,
            "error": "Сначала завершите первоначальную настройку ПК и моделей.",
            "error_en": "Finish the initial PC and model setup first.",
        }

    hw_snap = hw_analyzer.get_or_run_hardware_analysis(force=False)
    prof = normalize_profile(saved.get("profile"))
    models_raw = saved.get("models") or {}
    models = {
        "qwen4": str(models_raw.get("qwen4") or ""),
        "ngram": str(models_raw.get("ngram") or ""),
        "mmproj": str(models_raw.get("mmproj") or ""),
    }
    probes = {k: probe_gguf(models[k], k) for k in ("qwen4", "ngram", "mmproj")}
    cur_ov = dict(prof.get("vram_free_override") or {"coding": None, "blender3d": None})
    changed_modes: list[str] = []

    for mode_k in ("coding", "blender3d"):
        if mode_k not in overrides:
            continue
        ctrl = compute_vram_controls(prof, probes, hw_snap, mode_k)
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
    saved["profile"] = prof
    saved["updated_at"] = int(time.time())
    save_state(saved)

    phys_cores = int((hw_snap.get("cpu") or {}).get("physical_cores") or 0) or None
    cfg_map = {"coding": ENGINE_CODING_CFG, "blender3d": ENGINE_BLENDER_CFG}
    for mode_k in changed_modes:
        plan_m = compute_engine_plan(prof, models, mode_k, phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=probes)
        cfg_path = cfg_map[mode_k]
        cfg_obj = _merge_user_preserved_fields(_build_strata_config(mode_k, prof, models, plan_m), cfg_path)
        tmp = cfg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg_obj, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(cfg_path)

    return {
        "ok": True,
        "changed_modes": changed_modes,
        "state": validate_setup_state(),
    }


def apply_context_overrides(overrides: dict[str, Any]) -> dict[str, Any]:
    """Update per-mode --max-context (coding and/or blender3d, step 1024) cleanly on disk."""
    saved = load_saved_state()
    if not saved or not saved.get("profile"):
        return {
            "ok": False,
            "error": "Сначала завершите первоначальную настройку ПК и моделей.",
            "error_en": "Finish the initial PC and model setup first.",
        }

    hw_snap = hw_analyzer.get_or_run_hardware_analysis(force=False)
    prof = normalize_profile(saved.get("profile"))
    models_raw = saved.get("models") or {}
    models = {
        "qwen4": str(models_raw.get("qwen4") or ""),
        "ngram": str(models_raw.get("ngram") or ""),
        "mmproj": str(models_raw.get("mmproj") or ""),
    }
    probes = {k: probe_gguf(models[k], k) for k in ("qwen4", "ngram", "mmproj")}
    cur_ov = dict(prof.get("max_context_override") or {"coding": None, "blender3d": None})
    changed_modes: list[str] = []

    for mode_k in ("coding", "blender3d"):
        if mode_k not in overrides:
            continue
        ctrl = compute_context_controls(prof, probes, hw_snap, mode_k)
        raw_v = overrides.get(mode_k)
        if raw_v is None or raw_v == "" or str(raw_v).lower() == "auto":
            new_v: int | None = None
        else:
            iv = _align_context_value(float(raw_v), mode_k)
            new_v = None if iv == int(ctrl["recommended_ctx"]) else iv

        prev_eff = int(ctrl["current_ctx"])
        new_eff = int(ctrl["recommended_ctx"]) if new_v is None else int(new_v)
        if cur_ov.get(mode_k) != new_v or prev_eff != new_eff:
            cur_ov[mode_k] = new_v
            changed_modes.append(mode_k)

    prof["max_context_override"] = cur_ov
    saved["profile"] = prof
    saved["updated_at"] = int(time.time())
    save_state(saved)

    phys_cores = int((hw_snap.get("cpu") or {}).get("physical_cores") or 0) or None
    cfg_map = {"coding": ENGINE_CODING_CFG, "blender3d": ENGINE_BLENDER_CFG}
    for mode_k in changed_modes:
        plan_m = compute_engine_plan(prof, models, mode_k, phys_cores=phys_cores, hw_snapshot=hw_snap, probes_override=probes)
        cfg_path = cfg_map[mode_k]
        cfg_obj = _merge_user_preserved_fields(_build_strata_config(mode_k, prof, models, plan_m), cfg_path)
        tmp = cfg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg_obj, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(cfg_path)

    return {
        "ok": True,
        "changed_modes": changed_modes,
        "state": validate_setup_state(),
    }


def get_app_version() -> dict[str, Any]:
    if APP_VERSION_FILE.is_file():
        try:
            return json.loads(APP_VERSION_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"app": "PolyStudio", "version": "1.0.0", "engine_version": "0.1.66"}


def pick_file_native(title: str = "Выберите GGUF файл", initial_dir: str = "") -> str:
    """Open native Windows file dialog (returns selected path or empty string)."""
    if os.name != "nt":
        return ""
    init = initial_dir if (initial_dir and Path(initial_dir).is_dir()) else ""
    safe_title = title.replace("'", "''")
    safe_init = init.replace("'", "''")
    ps = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.OpenFileDialog; "
        f"$d.Title = '{safe_title}'; "
        "$d.Filter = 'GGUF Models (*.gguf)|*.gguf|All Files (*.*)|*.*'; "
        + (f"$d.InitialDirectory = '{safe_init}'; " if safe_init else "")
        + "$top = New-Object System.Windows.Forms.Form; $top.TopMost = $true; $top.StartPosition = 'CenterScreen'; "
        "if ($d.ShowDialog($top) -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($d.FileName) }; "
        "$top.Dispose()"
    )
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
            **_no_window_kwargs(),
        )
        return (p.stdout or "").strip()
    except Exception:
        return ""


def pick_folder_native(title: str = "Выберите папку с файлами Qwen4", initial_dir: str = "") -> str:
    """Open native Windows folder picker dialog (returns folder path or empty string)."""
    if os.name != "nt":
        return ""
    init = initial_dir if (initial_dir and Path(initial_dir).is_dir()) else ""
    safe_title = title.replace("'", "''")
    safe_init = init.replace("'", "''")
    ps = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
        f"$d.Description = '{safe_title}'; "
        "$d.UseDescriptionForTitle = $true; "
        + (f"$d.SelectedPath = '{safe_init}'; " if safe_init else "")
        + "$top = New-Object System.Windows.Forms.Form; $top.TopMost = $true; $top.StartPosition = 'CenterScreen'; "
        "if ($d.ShowDialog($top) -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($d.SelectedPath) }; "
        "$top.Dispose()"
    )
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
            **_no_window_kwargs(),
        )
        return (p.stdout or "").strip()
    except Exception:
        return ""
