"""Hardware detection wrapper, CUDA/Python/Blender/uvx discovery, and native file pickers."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as _wt
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .catalog import (
    ENGINE_CUDA12_DIR,
    ENGINE_CUDA13_DIR,
    GPU_FAMILY_MAP,
    TERM_DIR,
    VRAM_OPTIONS_GB,
    _nearest_option,
    _no_window_kwargs,
    get_model_spec,
)

import hw_analyzer  # noqa: E402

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


def _check_models_storage_warnings_i18n(
    models: dict[str, str],
    hw_snap: dict[str, Any] | None,
    model_id: str | None = None,
) -> tuple[list[str], list[str]]:
    """Warn (RU, EN) if the actual GGUF model or n-gram file resides on a spinning HDD."""
    if not isinstance(hw_snap, dict):
        return [], []
    vols = ((hw_snap.get("storage") or {}).get("volumes") or [])
    if not vols:
        return [], []
    spec = get_model_spec(model_id)
    vol_by_drv = {str(v.get("drive") or "").upper(): v for v in vols if v.get("drive")}
    seen_hdd: set[str] = set()
    warns_ru: list[str] = []
    warns_en: list[str] = []
    checks = [(f"Модель {spec['short_label']}", f"{spec['short_label']} model", "model")]
    if spec["has_ngram"]:
        checks.append(("Таблица N-gram", "N-gram table", "ngram"))
    for role_ru, role_en, key in checks:
        raw = str(models.get(key) or (models.get("qwen4") if key == "model" else "") or "").strip()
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
                "Холодные эксперты и данные модели читаются с диска – для нормальной скорости перенеси файлы на NVMe или SATA SSD."
            )
            warns_en.append(
                f"{role_en} is stored on a spinning HDD {drv}{mdl}. "
                "Cold experts and model weights stream from disk — move these files to an NVMe or SATA SSD for good speed."
            )
    return warns_ru, warns_en


def _check_models_storage_warnings(models: dict[str, str], hw_snap: dict[str, Any] | None, model_id: str | None = None) -> list[str]:
    return _check_models_storage_warnings_i18n(models, hw_snap, model_id=model_id)[0]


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


def pick_folder_native(title: str = "Выберите папку с файлами модели", initial_dir: str = "") -> str:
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


class _OPENFILENAMEW(ctypes.Structure):
    _fields_ = [
        ("lStructSize", _wt.DWORD),
        ("hwndOwner", _wt.HWND),
        ("hInstance", _wt.HINSTANCE),
        ("lpstrFilter", _wt.LPCWSTR),
        ("lpstrCustomFilter", _wt.LPWSTR),
        ("nMaxCustFilter", _wt.DWORD),
        ("nFilterIndex", _wt.DWORD),
        ("lpstrFile", _wt.LPWSTR),
        ("nMaxFile", _wt.DWORD),
        ("lpstrFileTitle", _wt.LPWSTR),
        ("nMaxFileTitle", _wt.DWORD),
        ("lpstrInitialDir", _wt.LPCWSTR),
        ("lpstrTitle", _wt.LPCWSTR),
        ("Flags", _wt.DWORD),
        ("nFileOffset", _wt.WORD),
        ("nFileExtension", _wt.WORD),
        ("lpstrDefExt", _wt.LPCWSTR),
        ("lCustData", _wt.LPARAM),
        ("lpfnHook", ctypes.c_void_p),
        ("lpTemplateName", _wt.LPCWSTR),
        ("pvReserved", ctypes.c_void_p),
        ("dwReserved", _wt.DWORD),
        ("FlagsEx", _wt.DWORD),
    ]


def save_file_native(
    default_name: str = "download",
    title: str = "Сохранить файл",
    initial_dir: str = "",
    hwnd: int = 0,
) -> str:
    """Open native Windows Save-As dialog via Win32 comdlg32.GetSaveFileNameW (zero browser UI)."""
    if os.name != "nt":
        return ""
    clean_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", Path(default_name or "download").name).strip(" .") or "download"
    ext = Path(clean_name).suffix.lower()
    if not initial_dir or not Path(initial_dir).is_dir():
        dl = Path.home() / "Downloads"
        initial_dir = str(dl if dl.is_dir() else Path.home())

    if ext and re.fullmatch(r"\.[a-z0-9]{1,8}", ext):
        flt_raw = f"{ext[1:].upper()} (*{ext})\0*{ext}\0All Files (*.*)\0*.*\0\0"
        def_ext = ext[1:]
    else:
        flt_raw = "All Files (*.*)\0*.*\0\0"
        def_ext = ""

    file_buf = ctypes.create_unicode_buffer(clean_name, 4096)
    flt_buf = ctypes.create_unicode_buffer(flt_raw)
    ofn = _OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(_OPENFILENAMEW)
    ofn.hwndOwner = _wt.HWND(int(hwnd)) if hwnd else None
    ofn.lpstrFilter = ctypes.cast(flt_buf, _wt.LPCWSTR)
    ofn.nFilterIndex = 1
    ofn.lpstrFile = ctypes.cast(file_buf, _wt.LPWSTR)
    ofn.nMaxFile = len(file_buf)
    ofn.lpstrInitialDir = initial_dir
    ofn.lpstrTitle = title
    # OFN_OVERWRITEPROMPT (0x2) | OFN_NOCHANGEDIR (0x8) | OFN_PATHMUSTEXIST (0x800) | OFN_EXPLORER (0x80000)
    ofn.Flags = 0x00000002 | 0x00000008 | 0x00000800 | 0x00080000
    ofn.lpstrDefExt = def_ext or None

    try:
        comdlg32 = ctypes.windll.comdlg32
        comdlg32.GetSaveFileNameW.argtypes = [ctypes.POINTER(_OPENFILENAMEW)]
        comdlg32.GetSaveFileNameW.restype = _wt.BOOL
        ok = bool(comdlg32.GetSaveFileNameW(ctypes.byref(ofn)))
        return file_buf.value.strip() if ok else ""
    except Exception:
        return ""
