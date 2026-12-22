"""Binary GGUF header parser, KV-geometry extractor, model prober, and folder scanner."""
from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Any

from .catalog import DEFAULT_MODEL_ID, _unused_optional_probe, get_model_spec

# GGUF file_type numeric mapping (llama.cpp standard)
_GGUF_FTYPE_MAP = {
    0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 7: "Q8_0", 8: "Q5_0", 9: "Q5_1",
    10: "Q2_K", 11: "Q3_K_S", 12: "Q3_K_M", 13: "Q3_K_L", 14: "Q4_K_S", 15: "Q4_K_M",
    16: "Q5_K_S", 17: "Q5_K_M", 18: "Q6_K", 19: "IQ2_XXS", 20: "IQ2_XS", 21: "Q2_K_S",
    22: "IQ3_XS", 23: "IQ3_XXS", 24: "IQ1_S", 25: "IQ4_NL", 26: "IQ3_S", 27: "IQ3_M",
    28: "IQ2_S", 29: "IQ2_M", 30: "IQ4_XS", 31: "IQ1_M", 32: "BF16", 36: "TQ1_0", 37: "TQ2_0",
}
_GGUF_SCALAR_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_GGUF_SCALAR_FMT = {
    0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<B", 10: "<Q", 11: "<q", 12: "<d",
}
_WANT_KEYS = {
    "general.architecture",
    "general.name",
    "general.basename",
    "general.base_model.0.name",
    "general.file_type",
    "clip.projector_type",
    "clip.vision.projector_type",
    "clip.has_vision_encoder",
    "split.no",
    "split.count",
}
_WANT_KEY_SUFFIXES = (
    ".expert_count",
    ".block_count",
    ".context_length",
    ".embedding_length",
    ".full_attention_interval",
    ".attention.head_count",
    ".attention.head_count_kv",
    ".attention.key_length",
    ".attention.value_length",
    ".attention.sliding_window",
    ".attention.sliding_window_pattern",
    ".attention.recurrent_layers",
    ".attention.indexer.key_length",
)
_QUANT_NAME_RE = re.compile(
    r"(UD-(?:IQ|Q)[0-9A-Za-z_]+|IQ[0-9]_[A-Za-z0-9_]+|Q[0-9]_[0-9A-Za-z_]+|BF16|F16|NVFP4|MXFP4)",
    re.I,
)


def _want_gguf_key(k: str) -> bool:
    return (k in _WANT_KEYS) or k.endswith(_WANT_KEY_SUFFIXES)


def _read_gguf_scalar(f, vt: int) -> Any:
    fmt = _GGUF_SCALAR_FMT[vt]
    val = struct.unpack(fmt, f.read(_GGUF_SCALAR_SIZES[vt]))[0]
    return bool(val) if vt == 7 else val


def _read_gguf_val(f, vt: int, max_array_len: int = 256) -> Any:
    if vt in _GGUF_SCALAR_FMT:
        return _read_gguf_scalar(f, vt)
    if vt == 8:
        return _read_gguf_str(f)
    if vt == 9:
        et, ln = struct.unpack("<IQ", f.read(12))
        if ln > max_array_len or et not in _GGUF_SCALAR_FMT:
            if et in _GGUF_SCALAR_SIZES:
                f.seek(_GGUF_SCALAR_SIZES[et] * ln, 1)
            else:
                for _ in range(ln):
                    _skip_gguf_val(f, et)
            return None
        return [_read_gguf_scalar(f, et) for _ in range(ln)]
    _skip_gguf_val(f, vt)
    return None


def _extract_gguf_kv_geometry(meta: dict[str, Any], arch: str) -> dict[str, Any] | None:
    """Derive exact per-token KV cache geometry directly from GGUF metadata for any architecture."""
    if not arch:
        return None
    p = f"{arch}."
    n_layers = int(meta.get(p + "block_count") or 0)
    if n_layers <= 0:
        return None
    hkv_raw = meta.get(p + "attention.head_count_kv")
    if hkv_raw is None:
        hkv_raw = meta.get(p + "attention.head_count")
    if hkv_raw is None:
        return None
    n_head = int(meta.get(p + "attention.head_count") or 0)
    embd = int(meta.get(p + "embedding_length") or 0)
    fallback_dim = (embd // n_head) if (embd > 0 and n_head > 0) else 0
    k_len = int(meta.get(p + "attention.key_length") or fallback_dim or 0)
    v_len = int(meta.get(p + "attention.value_length") or k_len or 0)
    if k_len <= 0 or v_len <= 0:
        return None

    swa_pat = meta.get(p + "attention.sliding_window_pattern")
    rec_pat = meta.get(p + "attention.recurrent_layers")
    full_iv = int(meta.get(p + "full_attention_interval") or 0)
    idx_dim = int(meta.get(p + "attention.indexer.key_length") or 0)

    sum_k = 0
    sum_v = 0
    max_k = 0
    max_v = 0
    full_layers = 0
    has_swa = isinstance(swa_pat, list) and any(bool(x) for x in swa_pat)

    for il in range(n_layers):
        if isinstance(swa_pat, list) and il < len(swa_pat) and bool(swa_pat[il]):
            continue
        if isinstance(rec_pat, list) and il < len(rec_pat) and bool(rec_pat[il]):
            continue
        if not isinstance(swa_pat, list) and not isinstance(rec_pat, list) and full_iv > 1:
            if ((il + 1) % full_iv) != 0 and il != (n_layers - 1):
                continue
        if isinstance(hkv_raw, list):
            n_kv = int(hkv_raw[il]) if il < len(hkv_raw) else int(hkv_raw[-1])
        else:
            n_kv = int(hkv_raw)
        if n_kv <= 0:
            continue
        ke = n_kv * k_len
        ve = n_kv * v_len
        sum_k += ke
        sum_v += ve
        if ke > max_k:
            max_k = ke
        if ve > max_v:
            max_v = ve
        full_layers += 1

    if full_layers <= 0 or sum_k <= 0:
        return None
    return {
        "full_layers": full_layers,
        "sum_k_elems": sum_k,
        "sum_v_elems": sum_v,
        "max_layer_k_elems": max_k,
        "max_layer_v_elems": max_v,
        "indexer_key_length": idx_dim,
        "has_swa": has_swa,
    }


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


def probe_gguf(
    path_str: str,
    expected_role: str | None = None,
    model_id: str | None = None,
) -> dict[str, Any]:
    """Fast GGUF header inspection (<10 ms) to classify model / ngram / mmproj across supported families."""
    raw = (path_str or "").strip().strip('"').strip("'")
    exp_role = "model" if expected_role == "qwen4" else expected_role
    target_spec = get_model_spec(model_id) if model_id else get_model_spec(DEFAULT_MODEL_ID)
    out: dict[str, Any] = {
        "path": raw,
        "exists": False,
        "valid": False,
        "optional": False,
        "role": "unknown",
        "detected_model_id": "",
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
        "context_length": 0,
        "block_count": 0,
        "kv_geometry": None,
        "error": "",
        "error_en": "",
    }
    if not raw:
        if exp_role == "mmproj":
            out["valid"] = True
            out["optional"] = True
            out["role"] = "empty"
            return out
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
                if _want_gguf_key(k):
                    v = _read_gguf_val(f, vt)
                    if v is not None:
                        meta[k] = v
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

            arch_meta = str(meta.get("general.architecture") or "").lower()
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
                    if (
                        "ffn_gate_exps" in name_t
                        or "ffn_up_exps" in name_t
                        or "ffn_down_exps" in name_t
                        or "ffn_gate_up_exps" in name_t
                    ):
                        routed_b += sz_t
                        if (
                            ("ffn_gate_exps" in name_t or "ffn_gate_up_exps" in name_t)
                            and not name_t.endswith(".scale")
                        ):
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
                exp_per_layer = int(
                    meta.get(f"{arch_meta}.expert_count")
                    or meta.get("qwen4exp.expert_count")
                    or meta.get("qwen3moe.expert_count")
                    or 256
                )
                if n_exp_layers > 0:
                    slots_tot = n_exp_layers * exp_per_layer
                    out["expert_slots_total"] = slots_tot
                    out["per_expert_mib"] = round((routed_b / mib_div) / slots_tot, 4) if slots_tot > 0 else 0.0
    except Exception as exc:
        out["error"] = f"Не удалось прочитать GGUF: {exc}"
        out["error_en"] = f"Failed to read GGUF: {exc}"
        return out

    arch = str(meta.get("general.architecture") or "").lower()
    base_name = str(meta.get("general.base_model.0.name") or "")
    gname = str(meta.get("general.name") or base_name or meta.get("general.basename") or p.stem)
    proj = str(meta.get("clip.vision.projector_type") or meta.get("clip.projector_type") or "").lower()
    has_vis = bool(meta.get("clip.has_vision_encoder"))
    low_all = f"{gname} {base_name} {p.name}".lower()

    out["arch"] = arch
    out["name"] = gname
    out["quant"] = _infer_quant_label(p.name, meta)
    out["has_ple"] = has_ple
    out["has_blk0"] = has_blk0
    out["projector_type"] = proj
    out["context_length"] = int(meta.get(f"{arch}.context_length") or 0) if arch else 0
    out["block_count"] = int(meta.get(f"{arch}.block_count") or 0) if arch else 0
    out["kv_geometry"] = _extract_gguf_kv_geometry(meta, arch) if (arch and has_blk0) else None

    # Classify role strictly for Qwen4-35B-A3B
    detected_mid = ""
    if arch == "qwen4exp" and has_blk0:
        role = "model"
        detected_mid = "qwen4-35b-a3b"
    elif has_ple and not has_blk0:
        role = "ngram"
        detected_mid = "qwen4-35b-a3b"
    elif arch == "clip" and (has_vis or has_vision_blk):
        if (
            "qwen3vl" in proj
            or "qwen4" in low_all
            or (n_tensors >= 200 and st.st_size >= 400_000_000 and "gemma" not in low_all)
        ):
            role = "mmproj"
            detected_mid = "qwen4-35b-a3b"
        else:
            role = "other_mmproj"
    elif arch:
        role = f"other_model:{arch}"
    else:
        role = "unknown"

    out["role"] = role
    out["detected_model_id"] = detected_mid

    if exp_role:
        t_lbl = target_spec["label"]
        t_arch = target_spec["arch"]
        if exp_role == "model":
            if role == "model" and detected_mid == target_spec["id"]:
                out["valid"] = True
            elif role == "ngram":
                out["error"] = f"Это N-gram таблица (shard 2), а сюда нужна основная модель {t_lbl}"
                out["error_en"] = f"This is an N-gram table (shard 2); the main {t_lbl} model is required here"
            elif role in ("mmproj", "other_mmproj"):
                out["error"] = f"Это mmproj-файл (Vision), а сюда нужна основная модель {t_lbl}"
                out["error_en"] = f"This is a Vision mmproj file; the main {t_lbl} model is required here"
            elif role.startswith("other_model:"):
                out["error"] = f"Неподходящая модель ({arch}): требуется {t_lbl} ({t_arch})"
                out["error_en"] = f"Unsupported model ({arch}): {t_lbl} ({t_arch}) is required"
            else:
                out["error"] = f"Файл не является основной моделью {t_lbl} ({t_arch})"
                out["error_en"] = f"File is not a {t_lbl} main model ({t_arch})"
        elif exp_role == "ngram":
            if role == "ngram":
                out["valid"] = True
            elif role == "model":
                out["error"] = "Это основная модель, а сюда нужен N-gram файл (shard 2 / ngram)"
                out["error_en"] = "This is a main model file; the N-gram table (shard 2) is required here"
            elif role in ("mmproj", "other_mmproj"):
                out["error"] = "Это mmproj-файл (Vision), а сюда нужна N-gram таблица (per_layer_token_embd)"
                out["error_en"] = "This is a Vision mmproj file; the N-gram table (per_layer_token_embd) is required here"
            else:
                out["error"] = "В файле нет таблицы N-gram (per_layer_token_embd.weight)"
                out["error_en"] = "File does not contain an N-gram table (per_layer_token_embd.weight)"
        elif exp_role == "mmproj":
            if role == "mmproj" and detected_mid == target_spec["id"]:
                out["valid"] = True
            elif role == "other_mmproj":
                out["error"] = f"Это mmproj от другой модели ({gname}), нужен mmproj для {t_lbl}"
                out["error_en"] = f"This mmproj belongs to another model ({gname}); a {t_lbl} mmproj is required"
            elif role == "model":
                out["error"] = f"Это основная модель, а сюда нужен Vision-проектор mmproj для {t_lbl}"
                out["error_en"] = f"This is a main model file; a {t_lbl} Vision mmproj file is required here"
            elif role == "ngram":
                out["error"] = f"Это N-gram таблица, а сюда нужен Vision-проектор mmproj для {t_lbl}"
                out["error_en"] = f"This is an N-gram table; a {t_lbl} Vision mmproj file is required here"
            else:
                out["error"] = f"Файл не является Vision-проектором mmproj для {t_lbl}"
                out["error_en"] = f"File is not a Vision mmproj projector for {t_lbl}"
    else:
        out["valid"] = role in ("model", "ngram", "mmproj")

    return out


def scan_models_folder(folder_path: str, model_id: str | None = None) -> dict[str, Any]:
    """Scan a user folder (and 1 level of subfolders) for the selected model's GGUF files."""
    spec = get_model_spec(model_id)
    mid = spec["id"]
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

    found: dict[str, list[dict[str, Any]]] = {"model": [], "ngram": [], "mmproj": []}
    for fp in sorted(candidates, key=lambda x: x.name.lower()):
        info = probe_gguf(str(fp), model_id=mid)
        role = info["role"]
        det_mid = info.get("detected_model_id") or ""
        if role == "model" and det_mid == mid:
            info["valid"] = True
            found["model"].append(info)
        elif role == "ngram" and spec.get("has_ngram"):
            info["valid"] = True
            found["ngram"].append(info)
        elif role == "mmproj" and det_mid == mid:
            info["valid"] = True
            found["mmproj"].append(info)

    picked: dict[str, dict[str, Any] | None] = {"model": None, "qwen4": None, "ngram": None, "mmproj": None}
    if found["model"]:
        m_list = sorted(found["model"], key=lambda d: d["path"].lower())
        picked["model"] = m_list[0]
        picked["qwen4"] = m_list[0]
    if spec.get("has_ngram") and found["ngram"]:
        if picked["model"]:
            q_stem = Path(picked["model"]["path"]).name.replace("00001-of-00002", "00002-of-00002")
            exact = [n for n in found["ngram"] if Path(n["path"]).name.lower() == q_stem.lower()]
            if exact:
                picked["ngram"] = exact[0]
        if not picked["ngram"]:
            n_list = sorted(found["ngram"], key=lambda d: (-d["size_bytes"], d["path"].lower()))
            picked["ngram"] = n_list[0]
    if found["mmproj"]:
        if picked["model"]:
            m_parent = Path(picked["model"]["path"]).parent
            same_dir = [m for m in found["mmproj"] if Path(m["path"]).parent == m_parent]
            if same_dir:
                picked["mmproj"] = same_dir[0]
        if not picked["mmproj"]:
            picked["mmproj"] = found["mmproj"][0]

    return {
        "ok": True,
        "model_id": mid,
        "folder": str(root),
        "scanned": len(candidates),
        "picked": picked,
        "candidates": found,
    }


def _probe_model_set(models: dict[str, str], model_id: str) -> dict[str, dict[str, Any]]:
    spec = get_model_spec(model_id)
    main_probe = probe_gguf(models.get("model") or models.get("qwen4") or "", "model", model_id=spec["id"])
    ngram_probe = probe_gguf(models.get("ngram") or "", "ngram", model_id=spec["id"]) if spec.get("has_ngram") else _unused_optional_probe()
    mmproj_probe = probe_gguf(models.get("mmproj") or "", "mmproj", model_id=spec["id"])
    return {
        "model": main_probe,
        "qwen4": main_probe,
        "ngram": ngram_probe,
        "mmproj": mmproj_probe,
    }
