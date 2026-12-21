#!/usr/bin/env python3
"""Deep one-shot Windows PC hardware analyzer for PolyStudio.

Runs once on first launch (persisting to chats/hw_snapshot.json) and serves cached
results instantaneously on subsequent starts unless explicitly re-scanned.

All memory/storage capacities use strict binary units (MiB / GiB, base 1024),
matching Windows Task Manager, Explorer, NVIDIA driver/NVML, DXGI, and strata-poly.
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
POLY_ROOT = HERE.parent
TERM_DIR = POLY_ROOT / "terminal"
CHATS_ROOT = POLY_ROOT / "chats"
SNAPSHOT_FILE = CHATS_ROOT / "hw_snapshot.json"
SNAPSHOT_SCHEMA_VERSION = 1

MIB = 1024 * 1024
GIB = 1024 * 1024 * 1024

_BUS_TYPES = {
    0: "Unknown",
    1: "SCSI",
    2: "ATAPI",
    3: "ATA",
    4: "1394",
    5: "SSA",
    6: "Fibre Channel",
    7: "USB",
    8: "RAID",
    9: "iSCSI",
    10: "SAS",
    11: "SATA",
    12: "SD",
    13: "MMC",
    14: "Virtual",
    15: "File-Backed Virtual",
    16: "Storage Spaces",
    17: "NVMe",
    18: "SCM",
    19: "UFS",
}

_MEDIA_TYPES = {
    0: "Unspecified",
    3: "HDD",
    4: "SSD",
    5: "SCM",
}

_SMBIOS_RAM_TYPES = {
    24: "DDR3",
    26: "DDR4",
    27: "LPDDR",
    28: "LPDDR2",
    29: "LPDDR3",
    30: "LPDDR4",
    34: "DDR5",
    35: "LPDDR5",
}


def _no_window_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def _round_gib(mib: float | int) -> float:
    return round(float(mib) / 1024.0, 2)


def _resolution_tier(w: int, h: int) -> str:
    px = max(0, int(w)) * max(0, int(h))
    if w >= 7000 or px >= 30_000_000:
        return "8K"
    if w >= 5000 or px >= 14_000_000:
        return "5K"
    if w >= 3800 or h >= 2100 or px >= 7_500_000:
        return "4K UHD"
    if w >= 3400 and h >= 1400:
        return "UWQHD"
    if w >= 2500 or h >= 1400 or px >= 3_500_000:
        return "2K QHD"
    if w >= 1900 or h >= 1050:
        return "Full HD"
    if w >= 1200:
        return "HD+"
    return f"{w}x{h}" if (w and h) else "Unknown"


def _classify_nvidia_gpu(name: str, compute_cap: str = "") -> dict[str, Any]:
    """Return architecture metadata (family, sm, cuda, nvfp4/stage_next support)."""
    s = (name or "").upper()
    sm = 0
    if compute_cap:
        m = re.match(r"(\d+)\.(\d+)", compute_cap.strip())
        if m:
            sm = int(m.group(1)) * 10 + int(m.group(2))

    # Primary classification by real compute capability if nvidia-smi provided it
    if sm >= 120:
        return {"family": "rtx_blackwell", "sm": sm, "cuda": 13, "min_driver": 580, "supported": True, "supports_nvfp4_kv": True, "supports_stage_next": True, "note": "", "note_en": ""}
    if sm >= 89:
        return {"family": "rtx_ada", "sm": sm, "cuda": 13, "min_driver": 580, "supported": True, "supports_nvfp4_kv": True, "supports_stage_next": True, "note": "", "note_en": ""}
    if sm >= 80:
        return {"family": "rtx_ampere", "sm": sm, "cuda": 13, "min_driver": 580, "supported": True, "supports_nvfp4_kv": True, "supports_stage_next": True, "note": "", "note_en": ""}
    if sm >= 75:
        is_gtx = "GTX" in s
        return {"family": "gtx_turing" if is_gtx else "rtx_turing", "sm": sm, "cuda": 13, "min_driver": 580, "supported": True, "supports_nvfp4_kv": False, "supports_stage_next": True, "note": "", "note_en": ""}
    if sm >= 60:
        return {"family": "gtx_pascal", "sm": sm, "cuda": 12, "min_driver": 528, "supported": True, "supports_nvfp4_kv": False, "supports_stage_next": False, "note": "", "note_en": ""}
    if 0 < sm < 60:
        return {
            "family": "gtx_legacy", "sm": sm, "cuda": 12, "min_driver": 0, "supported": False,
            "supports_nvfp4_kv": False, "supports_stage_next": False,
            "note": f"Архитектура sm_{sm} (< Pascal sm_61) не поддерживается движком strata-poly.",
            "note_en": f"GPU architecture sm_{sm} (< Pascal sm_61) is not supported by strata-poly.",
        }

    # Name fallback if compute_cap wasn't available (check Ada before RTX 50xx so "RTX 5000 Ada" matches Ada)
    if re.search(r"\bRTX\s*40\d{2}\b|\bADA\b|\bL40S?\b|\bL4\b", s):
        return {"family": "rtx_ada", "sm": 89, "cuda": 13, "min_driver": 580, "supported": True, "supports_nvfp4_kv": True, "supports_stage_next": True, "note": "", "note_en": ""}
    if re.search(r"\bRTX\s*50\d{2}\b|\bBLACKWELL\b|\bB[12]00\b", s):
        return {"family": "rtx_blackwell", "sm": 120, "cuda": 13, "min_driver": 580, "supported": True, "supports_nvfp4_kv": True, "supports_stage_next": True, "note": "", "note_en": ""}
    if re.search(r"\bRTX\s*30\d{2}\b|\bRTX\s*2050\b|\bRTX\s*A\d{4}\b|\bA(?:100|40|30|16|10|2)\b", s):
        return {"family": "rtx_ampere", "sm": 86, "cuda": 13, "min_driver": 580, "supported": True, "supports_nvfp4_kv": True, "supports_stage_next": True, "note": "", "note_en": ""}
    if re.search(r"\bRTX\s*20\d{2}\b|\bQUADRO\s+RTX\b|\bTITAN\s+RTX\b|\bT4\b", s):
        return {"family": "rtx_turing", "sm": 75, "cuda": 13, "min_driver": 580, "supported": True, "supports_nvfp4_kv": False, "supports_stage_next": True, "note": "", "note_en": ""}
    if re.search(r"\bGTX\s*16\d{2}\b", s):
        return {"family": "gtx_turing", "sm": 75, "cuda": 13, "min_driver": 580, "supported": True, "supports_nvfp4_kv": False, "supports_stage_next": True, "note": "", "note_en": ""}
    if re.search(r"\bGTX\s*10\d{2}\b|\bTITAN\s*X[Pp]?\b|\bP(?:100|40|6000|5000|4000|2000)\b", s):
        return {"family": "gtx_pascal", "sm": 61, "cuda": 12, "min_driver": 528, "supported": True, "supports_nvfp4_kv": False, "supports_stage_next": False, "note": "", "note_en": ""}
    if re.search(r"\bGTX\s*(?:9\d{2}|7[45]0|780|6\d{2})\b", s):
        return {
            "family": "gtx_legacy", "sm": 50, "cuda": 12, "min_driver": 0, "supported": False,
            "supports_nvfp4_kv": False, "supports_stage_next": False,
            "note": f"{name} (Maxwell/Kepler) не поддерживается: минимум GTX Pascal (10-я серия, sm_61).",
            "note_en": f"{name} (Maxwell/Kepler) is not supported: GTX Pascal (10-series, sm_61) or newer is required.",
        }
    return {"family": "rtx_ampere", "sm": 86, "cuda": 13, "min_driver": 580, "supported": True, "supports_nvfp4_kv": True, "supports_stage_next": True, "note": "", "note_en": ""}


def _find_nvidia_smi() -> str | None:
    p = shutil.which("nvidia-smi")
    if p:
        return p
    for cand in (
        Path(r"C:\Windows\System32\nvidia-smi.exe"),
        Path(r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe"),
    ):
        if cand.is_file():
            return str(cand)
    return None


def _probe_nvidia_gpus() -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Query all NVIDIA GPUs and active strata-poly compute VRAM usage via nvidia-smi."""
    smi = _find_nvidia_smi()
    if not smi:
        return [], {}

    def _f(v: str) -> float | None:
        s = (v or "").strip()
        if not s or s.upper() in ("N/A", "[N/A]", "[NOT SUPPORTED]", "NOT SUPPORTED"):
            return None
        try:
            return float(s)
        except ValueError:
            return None

    def _i(v: str) -> int | None:
        x = _f(v)
        return int(round(x)) if x is not None else None

    # Check if strata-poly is currently holding VRAM so we don't miscount it as "system idle VRAM"
    strata_vram_by_bus: dict[str, int] = {}
    try:
        app_out = subprocess.check_output(
            [smi, "--query-compute-apps=gpu_bus_id,process_name,used_gpu_memory", "--format=csv,noheader,nounits"],
            text=True, encoding="utf-8", errors="replace", timeout=4, **_no_window_kwargs(),
        ).strip()
        for line in app_out.splitlines():
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 3:
                bus, pname, umib = parts[0], parts[1].lower(), _i(parts[2]) or 0
                if "strata-poly" in pname or "strata-vision" in pname:
                    strata_vram_by_bus[bus] = strata_vram_by_bus.get(bus, 0) + umib
    except Exception:
        pass

    fields_rich = [
        "index", "name", "driver_version", "pci.bus_id", "compute_cap",
        "memory.total", "memory.used", "memory.free",
        "pcie.link.gen.current", "pcie.link.gen.max",
        "pcie.link.width.current", "pcie.link.width.max",
        "pstate", "temperature.gpu",
        "enforced.power.limit", "power.limit", "power.max_limit",
        "clocks.max.graphics", "clocks.max.memory",
        "pcie.link.gen.hostmax",
    ]
    fields_core = [
        "index", "name", "driver_version", "pci.bus_id", "compute_cap",
        "memory.total", "memory.used", "memory.free",
        "pcie.link.gen.current", "pcie.link.gen.max",
        "pcie.link.width.current", "pcie.link.width.max",
        "pstate", "temperature.gpu", "power.limit",
        "clocks.max.graphics", "clocks.max.memory",
    ]
    fields_min = [
        "index", "name", "driver_version", "pci.bus_id",
        "memory.total", "memory.used", "memory.free",
    ]

    used_fields: list[str] = []
    out = ""
    for flist in (fields_rich, fields_core, fields_min):
        try:
            res = subprocess.run(
                [smi, f"--query-gpu={','.join(flist)}", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, **_no_window_kwargs(),
            )
            if res.returncode == 0 and res.stdout.strip():
                used_fields = flist
                out = res.stdout.strip()
                break
        except Exception:
            continue

    gpus: list[dict[str, Any]] = []
    for line in out.splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) < len(used_fields):
            continue
        row = dict(zip(used_fields, parts))
        name = row.get("name", "")
        drv = row.get("driver_version", "")
        bus_id = row.get("pci.bus_id", "")
        cc = row.get("compute_cap", "")
        tot = _i(row.get("memory.total", "")) or 0
        used_raw = _i(row.get("memory.used", "")) or 0
        free_raw = _i(row.get("memory.free", "")) or 0
        strata_mib = strata_vram_by_bus.get(bus_id, 0)
        usable = used_raw + free_raw
        drv_reserved = max(0, tot - usable) if (tot > 0 and usable > 0) else 0
        used_excl_strata = max(0, used_raw - strata_mib)
        free_excl_strata = free_raw + strata_mib

        cls = _classify_nvidia_gpu(name, cc)
        m_drv = re.match(r"(\d+)", drv)
        drv_major = int(m_drv.group(1)) if m_drv else 0

        pwr_enforced = _f(row.get("enforced.power.limit", ""))
        pwr_limit = _f(row.get("power.limit", ""))
        pwr_max = _f(row.get("power.max_limit", ""))
        effective_pwr = pwr_enforced if pwr_enforced is not None else (pwr_limit if pwr_limit is not None else pwr_max)

        gen_cur = _i(row.get("pcie.link.gen.current", ""))
        gen_max = _i(row.get("pcie.link.gen.max", ""))
        gen_host = _i(row.get("pcie.link.gen.hostmax", ""))
        eff_gen_max = min(x for x in (gen_max, gen_host) if x is not None) if (gen_max or gen_host) else None
        w_cur = _i(row.get("pcie.link.width.current", ""))
        w_max = _i(row.get("pcie.link.width.max", ""))
        eff_w = w_cur or w_max
        pcie_label = ""
        pcie_label_en = ""
        if eff_gen_max and eff_w:
            pcie_label = f"PCIe Gen{eff_gen_max} ×{eff_w}"
            pcie_label_en = pcie_label
            if w_max and w_cur and w_max > w_cur:
                pcie_label += f" (слот ×{w_cur}, GPU до ×{w_max})"
                pcie_label_en += f" (slot ×{w_cur}, GPU up to ×{w_max})"

        gpus.append({
            "index": _i(row.get("index", "")) or 0,
            "name": name,
            "driver": drv,
            "driver_major": drv_major,
            "driver_ok": (drv_major >= cls["min_driver"]) if (drv_major and cls["min_driver"]) else True,
            "bus_id": bus_id,
            "compute_cap": cc,
            **cls,
            "is_laptop_gpu": ("laptop" in name.lower() or "mobile" in name.lower() or "max-q" in name.lower()),
            "vram_total_mib": tot,
            "vram_total_gib": _round_gib(tot),
            "vram_usable_mib": usable,
            "vram_usable_gib": _round_gib(usable),
            "vram_driver_reserved_mib": drv_reserved,
            "vram_used_now_mib": used_raw,
            "vram_free_now_mib": free_raw,
            "vram_strata_active_mib": strata_mib,
            "vram_system_used_mib": used_excl_strata,
            "vram_free_idle_mib": free_excl_strata,
            "vram_free_idle_gib": _round_gib(free_excl_strata),
            "pcie_gen_current": gen_cur,
            "pcie_gen_max": eff_gen_max,
            "pcie_width_current": w_cur,
            "pcie_width_max": w_max,
            "pcie_link_label": pcie_label,
            "pcie_link_label_en": pcie_label_en,
            "pstate": row.get("pstate", ""),
            "temp_c": _i(row.get("temperature.gpu", "")),
            "power_limit_w": round(effective_pwr, 1) if effective_pwr is not None else None,
            "power_max_limit_w": round(pwr_max, 1) if pwr_max is not None else None,
            "clk_gr_max_mhz": _i(row.get("clocks.max.graphics", "")),
            "clk_mem_max_mhz": _i(row.get("clocks.max.memory", "")),
        })

    return gpus, strata_vram_by_bus


def _probe_dxgi_adapters() -> list[dict[str, Any]]:
    """Query Windows DXGI adapters and exact WDDM VRAM budgets via dxgi.dll (no external packages)."""
    if os.name != "nt":
        return []
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class DXGI_ADAPTER_DESC1(ctypes.Structure):
        _fields_ = [
            ("Description", wintypes.WCHAR * 128),
            ("VendorId", wintypes.UINT),
            ("DeviceId", wintypes.UINT),
            ("SubSysId", wintypes.UINT),
            ("Revision", wintypes.UINT),
            ("DedicatedVideoMemory", ctypes.c_size_t),
            ("DedicatedSystemMemory", ctypes.c_size_t),
            ("SharedSystemMemory", ctypes.c_size_t),
            ("AdapterLuid", LUID),
            ("Flags", wintypes.UINT),
        ]

    class DXGI_QUERY_VIDEO_MEMORY_INFO(ctypes.Structure):
        _fields_ = [
            ("Budget", ctypes.c_uint64),
            ("CurrentUsage", ctypes.c_uint64),
            ("AvailableForReservation", ctypes.c_uint64),
            ("CurrentReservation", ctypes.c_uint64),
        ]

    def _guid(s: str) -> GUID:
        return GUID.from_buffer_copy(uuid.UUID(s).bytes_le)

    def _vcall(obj_ptr: ctypes.c_void_p, idx: int, restype, *args_spec):
        vtbl = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        argtypes = [ctypes.c_void_p] + [a[0] for a in args_spec]
        vals = [obj_ptr] + [a[1] for a in args_spec]
        return ctypes.WINFUNCTYPE(restype, *argtypes)(vtbl[idx])(*vals)

    iid_factory1 = _guid("770aae78-f26f-4dba-a829-253c83d1b387")
    iid_adapter3 = _guid("645967a4-1392-4310-a798-8053ce3e93fd")
    vendors = {0x10DE: "NVIDIA", 0x8086: "Intel", 0x1002: "AMD", 0x1414: "Microsoft"}

    adapters: list[dict[str, Any]] = []
    try:
        dxgi = ctypes.windll.dxgi
        fac = ctypes.c_void_p()
        hr = dxgi.CreateDXGIFactory1(ctypes.byref(iid_factory1), ctypes.byref(fac))
        if hr != 0 or not fac:
            return []
        try:
            idx = 0
            while True:
                ad1 = ctypes.c_void_p()
                hr_e = _vcall(fac, 12, ctypes.c_long, (wintypes.UINT, idx), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(ad1)))
                if hr_e != 0 or not ad1:
                    break
                idx += 1
                try:
                    desc = DXGI_ADAPTER_DESC1()
                    _vcall(ad1, 10, ctypes.c_long, (ctypes.POINTER(DXGI_ADAPTER_DESC1), ctypes.byref(desc)))
                    is_software = bool(desc.Flags & 0x2) or desc.VendorId == 0x1414
                    if is_software:
                        continue
                    budget_mib = 0
                    avail_res_mib = 0
                    ad3 = ctypes.c_void_p()
                    hr_qi = _vcall(ad1, 0, ctypes.c_long, (ctypes.POINTER(GUID), ctypes.byref(iid_adapter3)), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(ad3)))
                    if hr_qi == 0 and ad3:
                        try:
                            info = DXGI_QUERY_VIDEO_MEMORY_INFO()
                            hr_q = _vcall(ad3, 14, ctypes.c_long, (wintypes.UINT, 0), (wintypes.UINT, 0), (ctypes.POINTER(DXGI_QUERY_VIDEO_MEMORY_INFO), ctypes.byref(info)))
                            if hr_q == 0:
                                budget_mib = int(info.Budget // MIB)
                                avail_res_mib = int(info.AvailableForReservation // MIB)
                        finally:
                            _vcall(ad3, 2, ctypes.c_ulong)
                    ded_mib = int(desc.DedicatedVideoMemory // MIB)
                    sh_mib = int(desc.SharedSystemMemory // MIB)
                    vname = vendors.get(desc.VendorId, f"0x{desc.VendorId:04x}")
                    is_igpu = (
                        desc.VendorId == 0x8086 and ded_mib < 2048
                    ) or (
                        desc.VendorId == 0x1002 and ded_mib < 2048 and bool(re.search(r"radeon.*graphics|vega|780m|890m|680m|610m", desc.Description, re.I))
                    )
                    adapters.append({
                        "name": desc.Description,
                        "vendor": vname,
                        "vendor_id": f"0x{desc.VendorId:04x}",
                        "device_id": f"0x{desc.DeviceId:04x}",
                        "is_nvidia": desc.VendorId == 0x10DE,
                        "is_igpu": bool(is_igpu),
                        "dedicated_mib": ded_mib,
                        "dedicated_gib": _round_gib(ded_mib),
                        "shared_system_mib": sh_mib,
                        "dxgi_budget_mib": budget_mib,
                        "dxgi_budget_gib": _round_gib(budget_mib),
                        "dxgi_avail_for_reservation_mib": avail_res_mib,
                        "attached_displays": 0,
                    })
                finally:
                    _vcall(ad1, 2, ctypes.c_ulong)
        finally:
            _vcall(fac, 2, ctypes.c_ulong)
    except Exception:
        pass
    return adapters


def _probe_active_displays() -> list[dict[str, Any]]:
    """Enumerate every active Windows display, resolution, refresh rate, and its exact driving GPU."""
    if os.name != "nt":
        return []
    from ctypes import wintypes

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("DeviceName", wintypes.WCHAR * 32),
            ("DeviceString", wintypes.WCHAR * 128),
            ("StateFlags", wintypes.DWORD),
            ("DeviceID", wintypes.WCHAR * 128),
            ("DeviceKey", wintypes.WCHAR * 128),
        ]

    class DEVMODEW(ctypes.Structure):
        _fields_ = [
            ("dmDeviceName", wintypes.WCHAR * 32),
            ("dmSpecVersion", wintypes.WORD),
            ("dmDriverVersion", wintypes.WORD),
            ("dmSize", wintypes.WORD),
            ("dmDriverExtra", wintypes.WORD),
            ("dmFields", wintypes.DWORD),
            ("dmPositionX", wintypes.LONG),
            ("dmPositionY", wintypes.LONG),
            ("dmDisplayOrientation", wintypes.DWORD),
            ("dmDisplayFixedOutput", wintypes.DWORD),
            ("dmColor", ctypes.c_short),
            ("dmDuplex", ctypes.c_short),
            ("dmYResolution", ctypes.c_short),
            ("dmTTOption", ctypes.c_short),
            ("dmCollate", ctypes.c_short),
            ("dmFormName", wintypes.WCHAR * 32),
            ("dmLogPixels", wintypes.WORD),
            ("dmBitsPerPel", wintypes.DWORD),
            ("dmPelsWidth", wintypes.DWORD),
            ("dmPelsHeight", wintypes.DWORD),
            ("dmDisplayFlags", wintypes.DWORD),
            ("dmDisplayFrequency", wintypes.DWORD),
            ("dmICMMethod", wintypes.DWORD),
            ("dmICMIntent", wintypes.DWORD),
            ("dmMediaType", wintypes.DWORD),
            ("dmDitherType", wintypes.DWORD),
            ("dmReserved1", wintypes.DWORD),
            ("dmReserved2", wintypes.DWORD),
            ("dmPanningWidth", wintypes.DWORD),
            ("dmPanningHeight", wintypes.DWORD),
        ]

    displays: list[dict[str, Any]] = []
    try:
        user32 = ctypes.windll.user32
        i = 0
        while True:
            dd = DISPLAY_DEVICEW()
            dd.cb = ctypes.sizeof(dd)
            if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
                break
            i += 1
            if not (dd.StateFlags & 0x1):  # DISPLAY_DEVICE_ATTACHED_TO_DESKTOP
                continue
            dm = DEVMODEW()
            dm.dmSize = ctypes.sizeof(dm)
            ok_dm = bool(user32.EnumDisplaySettingsW(dd.DeviceName, -1, ctypes.byref(dm)))
            w = int(dm.dmPelsWidth) if ok_dm else 0
            h = int(dm.dmPelsHeight) if ok_dm else 0
            hz = int(dm.dmDisplayFrequency) if ok_dm else 0
            mon_name = ""
            mon = DISPLAY_DEVICEW()
            mon.cb = ctypes.sizeof(mon)
            if user32.EnumDisplayDevicesW(dd.DeviceName, 0, ctypes.byref(mon), 0):
                mon_name = mon.DeviceString.strip()
            adapter = dd.DeviceString.strip()
            on_nvidia = "nvidia" in adapter.lower()
            on_igpu = (not on_nvidia) and bool(re.search(r"intel|radeon.*graphics|vega|amd.*graphics", adapter, re.I))
            displays.append({
                "device": dd.DeviceName.strip(),
                "monitor_name": mon_name or "Monitor",
                "adapter_name": adapter,
                "width": w,
                "height": h,
                "refresh_hz": hz,
                "resolution_label": f"{w}×{h} @ {hz} Гц" if (w and h) else "Unknown",
                "resolution_label_en": f"{w}×{h} @ {hz} Hz" if (w and h) else "Unknown",
                "resolution_tier": _resolution_tier(w, h),
                "primary": bool(dd.StateFlags & 0x4),
                "on_nvidia_dgpu": on_nvidia,
                "on_igpu": on_igpu,
            })
    except Exception:
        pass
    return displays


def _probe_cpu_features() -> dict[str, bool]:
    """Query CPU SIMD support (AVX / AVX2 / AVX-512F) via kernel32.IsProcessorFeaturePresent."""
    out = {"avx": False, "avx2": False, "avx512f": False}
    if os.name != "nt":
        return out
    try:
        k32 = ctypes.windll.kernel32
        out["avx"] = bool(k32.IsProcessorFeaturePresent(39))
        out["avx2"] = bool(k32.IsProcessorFeaturePresent(40))
        out["avx512f"] = bool(k32.IsProcessorFeaturePresent(41))
    except Exception:
        pass
    return out


def _probe_windows_cim() -> dict[str, Any]:
    """Collect CPU, RAM DIMMs/slots, OS, chassis, monitors, Pagefile, and storage in one UTF-8 CIM pass."""
    if os.name != "nt":
        return {}
    ps = "\n".join([
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
        "$OutputEncoding = [System.Text.Encoding]::UTF8",
        "$cs  = Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue",
        "$enc = @(Get-CimInstance Win32_SystemEnclosure -ErrorAction SilentlyContinue)",
        "$arr = @(Get-CimInstance Win32_PhysicalMemoryArray -ErrorAction SilentlyContinue)",
        "$cpu = @(Get-CimInstance Win32_Processor -ErrorAction SilentlyContinue)",
        "$mem = @(Get-CimInstance Win32_PhysicalMemory -ErrorAction SilentlyContinue)",
        "$os  = Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue",
        "$pf  = @(Get-CimInstance Win32_PageFileUsage -ErrorAction SilentlyContinue)",
        "$wmon = @(Get-CimInstance -Namespace root\\wmi WmiMonitorID -ErrorAction SilentlyContinue)",
        "$disks = @(Get-CimInstance -Namespace root\\Microsoft\\Windows\\Storage MSFT_PhysicalDisk -ErrorAction SilentlyContinue)",
        "$parts = @(Get-CimInstance -Namespace root\\Microsoft\\Windows\\Storage MSFT_Partition -ErrorAction SilentlyContinue | Where-Object { $_.DriveLetter })",
        "$vols  = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' -ErrorAction SilentlyContinue)",
        "$slots = 0; foreach($a in $arr){ if($a.Use -eq 3 -or $arr.Count -eq 1){ $slots += [int]$a.MemoryDevices } }",
        "$ctypes = @(); foreach($e in $enc){ if($e.ChassisTypes){ $ctypes += @($e.ChassisTypes | ForEach-Object { [int]$_ }) } }",
        "$out = @{",
        "  sys_mfr    = if($cs){([string]$cs.Manufacturer).Trim()}else{''}",
        "  sys_model  = if($cs){([string]$cs.Model).Trim()}else{''}",
        "  chassis    = $ctypes",
        "  ram_slots  = $slots",
        "  os_caption = if($os){([string]$os.Caption).Trim()}else{''}",
        "  os_build   = if($os){([string]$os.BuildNumber).Trim()}else{''}",
        "  ram_visible_kib = if($os){[int64]$os.TotalVisibleMemorySize}else{0}",
        "  ram_free_kib    = if($os){[int64]$os.FreePhysicalMemory}else{0}",
        "  cpus = @($cpu | ForEach-Object { @{ name=([string]$_.Name).Trim(); cores=[int]$_.NumberOfCores; threads=[int]$_.NumberOfLogicalProcessors; max_mhz=[int]$_.MaxClockSpeed; l2_kb=[int]$_.L2CacheSize; l3_kb=[int]$_.L3CacheSize } })",
        "  dimms = @($mem | ForEach-Object { @{ cap_bytes=[int64]$_.Capacity; speed=[int]$_.Speed; conf_speed=[int]$_.ConfiguredClockSpeed; smbios=[int]$_.SMBIOSMemoryType; bank=[string]$_.BankLabel; loc=[string]$_.DeviceLocator; mfr=([string]$_.Manufacturer).Trim(); width=[int]$_.DataWidth } })",
        "  pagefiles = @($pf | ForEach-Object { @{ name=[string]$_.Name; alloc_mib=[int]$_.AllocatedBaseSize; used_mib=[int]$_.CurrentUsage; peak_mib=[int]$_.PeakUsage } })",
        "  wmi_monitors = @($wmon | ForEach-Object { @{ name=([char[]]($_.UserFriendlyName | Where-Object { $_ -gt 0 }) -join '').Trim(); mfr=([char[]]($_.ManufacturerName | Where-Object { $_ -gt 0 }) -join '').Trim(); inst=[string]$_.InstanceName } })",
        "  phys_disks = @($disks | ForEach-Object { @{ num=[string]$_.DeviceId; model=([string]$_.FriendlyName).Trim(); bus=[int]$_.BusType; media=[int]$_.MediaType; size_bytes=[int64]$_.Size } })",
        "  partitions = @($parts | ForEach-Object { @{ letter=[string]$_.DriveLetter; disk_num=[string]$_.DiskNumber } })",
        "  volumes = @($vols | ForEach-Object { @{ id=[string]$_.DeviceID; size_bytes=[int64]$_.Size; free_bytes=[int64]$_.FreeSpace } })",
        "}",
        "$out | ConvertTo-Json -Depth 4 -Compress",
    ])
    try:
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            text=True, encoding="utf-8", errors="replace", timeout=14, **_no_window_kwargs(),
        ).strip()
        if raw:
            return json.loads(raw)
    except Exception:
        pass
    return {}


def _as_list(v: Any) -> list[Any]:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def _nearest_option(value: float, options: list[int]) -> int:
    return min(options, key=lambda x: abs(x - value))


def _plural_ru(n: int, one: str, few: str, many: str) -> str:
    n_abs = abs(int(n))
    if 11 <= (n_abs % 100) <= 19:
        return many
    rem = n_abs % 10
    if rem == 1:
        return one
    if 2 <= rem <= 4:
        return few
    return many


def _estimate_display_vram_mib(dgpu_displays: list[dict[str, Any]]) -> int:
    """Estimate desktop/compositor VRAM footprint (MiB) for active displays wired to NVIDIA dGPU."""
    if not dgpu_displays:
        return 0
    total = 128  # Base DWM / desktop shell surfaces
    for d in dgpu_displays:
        tier = d.get("resolution_tier", "")
        hz = int(d.get("refresh_hz") or 60)
        hi_hz = 48 if hz >= 120 else 0
        if tier == "8K":
            total += 640 + hi_hz
        elif tier == "5K":
            total += 512 + hi_hz
        elif tier == "4K UHD":
            total += 384 + hi_hz
        elif tier == "UWQHD":
            total += 256 + hi_hz
        elif tier == "2K QHD":
            total += 224 + hi_hz
        else:
            total += 160 + (32 if hz >= 120 else 0)
    return total


def _align_up(val: int, step: int = 128) -> int:
    return ((max(0, int(val)) + step - 1) // step) * step


_LAPTOP_CHASSIS_TYPES = {8, 9, 10, 11, 12, 14, 18, 21, 30, 31, 32}


def _pick_primary_nvidia_gpu(nv_gpus: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the best supported NVIDIA GPU (highest VRAM, then newest SM, then lowest index)."""
    if not nv_gpus:
        return None
    return max(
        nv_gpus,
        key=lambda g: (
            1 if g.get("supported") else 0,
            int(g.get("vram_total_mib") or 0),
            int(g.get("sm") or 0),
            -int(g.get("index") or 0),
        ),
    )


def _display_matches_gpu(disp: dict[str, Any], gpu_name: str, multi_nv: bool) -> bool:
    if not disp.get("on_nvidia_dgpu"):
        return False
    if not multi_nv or not gpu_name:
        return True
    ad = str(disp.get("adapter_name") or "").lower()
    gn = gpu_name.lower()
    return ad == gn or gn in ad or ad in gn


def probe_display_on_dgpu_fast(target_gpu_name: str = "", multi_nv: bool = False) -> dict[str, Any]:
    """Sub-2ms Win32 check of whether any active monitor is currently wired to the target NVIDIA GPU."""
    displays = _probe_active_displays()
    if not displays:
        return {"ok": False, "display_on_dgpu": None, "dgpu_displays": []}
    matched = [d for d in displays if _display_matches_gpu(d, target_gpu_name, multi_nv)]
    return {
        "ok": True,
        "display_on_dgpu": len(matched) > 0,
        "dgpu_displays": [d.get("resolution_label") for d in matched],
    }


def _fast_visible_ram_mib() -> int:
    """Sub-millisecond check of OS-visible physical RAM in MiB via GlobalMemoryStatusEx."""
    if os.name != "nt":
        return 0
    try:
        class _MEMSTAT(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        ms = _MEMSTAT(dwLength=ctypes.sizeof(_MEMSTAT))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)) and ms.ullTotalPhys > 0:
            return int(ms.ullTotalPhys // MIB)
    except Exception:
        pass
    return 0


def _fast_hardware_fingerprint() -> dict[str, Any]:
    """Fast (<5 ms) host/RAM/NVIDIA-GPU fingerprint to auto-detect hardware upgrades or folder moves."""
    host = (os.environ.get("COMPUTERNAME") or platform.node() or "").strip().upper()
    ram_mib = _fast_visible_ram_mib()
    dxgi = _probe_dxgi_adapters()
    nv = sorted(
        (str(a.get("name") or "").strip().lower(), int(round((a.get("dedicated_mib") or 0) / 512.0)))
        for a in dxgi
        if a.get("is_nvidia")
    )
    return {
        "host": host,
        "ram_visible_mib": ram_mib,
        "nv_adapters": nv,
    }


def _detect_hardware_change_i18n(cached: dict[str, Any], live_fp: dict[str, Any]) -> tuple[str, str]:
    """Return (ru, en) short reason if core PC hardware changed since cached snapshot, else ('', '')."""
    old_fp = cached.get("hw_fingerprint") if isinstance(cached.get("hw_fingerprint"), dict) else None

    if old_fp and old_fp.get("host") and live_fp.get("host") and old_fp["host"] != live_fp["host"]:
        return (
            f"Перенос на другой ПК ({old_fp['host']} -> {live_fp['host']})",
            f"Moved to another PC ({old_fp['host']} -> {live_fp['host']})",
        )

    live_ram = int(live_fp.get("ram_visible_mib") or 0)
    old_ram = int((old_fp or {}).get("ram_visible_mib") or ((cached.get("ram") or {}).get("visible_mib") or 0))
    if live_ram > 0 and old_ram > 0 and abs(live_ram - old_ram) >= 1024:
        return (
            f"Изменился объём ОЗУ ({_round_gib(old_ram)} -> {_round_gib(live_ram)} ГиБ)",
            f"RAM size changed ({_round_gib(old_ram)} -> {_round_gib(live_ram)} GiB)",
        )

    live_nv = live_fp.get("nv_adapters") or []
    if old_fp is not None:
        old_nv = [tuple(x) for x in (old_fp.get("nv_adapters") or [])]
        if [tuple(x) for x in live_nv] != old_nv:
            return ("Изменилась конфигурация видеокарты NVIDIA", "NVIDIA GPU configuration changed")
    else:
        old_gpu_name = str((cached.get("gpu") or {}).get("name") or "").strip().lower()
        live_names = [x[0] for x in live_nv]
        if old_gpu_name and live_names and not any(old_gpu_name == ln or old_gpu_name in ln or ln in old_gpu_name for ln in live_names):
            return ("Обнаружена другая видеокарта NVIDIA", "Different NVIDIA GPU detected")
        if not old_gpu_name and live_names:
            return ("Обнаружена новая видеокарта NVIDIA", "New NVIDIA GPU detected")

    return ("", "")


def _detect_hardware_change(cached: dict[str, Any], live_fp: dict[str, Any]) -> str:
    return _detect_hardware_change_i18n(cached, live_fp)[0]


def run_full_hardware_analysis() -> dict[str, Any]:
    """Perform a comprehensive, read-only hardware analysis (all memory values in MiB/GiB)."""
    t0 = time.perf_counter()

    nv_gpus, strata_vram_by_bus = _probe_nvidia_gpus()
    dxgi_adapters = _probe_dxgi_adapters()
    displays = _probe_active_displays()
    cpu_feat = _probe_cpu_features()
    cim = _probe_windows_cim()

    chassis_codes = [int(c) for c in _as_list(cim.get("chassis")) if isinstance(c, (int, float, str)) and str(c).isdigit()]
    is_laptop_chassis = any(c in _LAPTOP_CHASSIS_TYPES for c in chassis_codes)

    # Enrich generic monitor labels with WmiMonitorID friendly names when available
    wmi_mons = _as_list(cim.get("wmi_monitors"))
    wmi_names = [str(m.get("name") or "").strip() for m in wmi_mons if str(m.get("name") or "").strip()]
    for idx_d, d in enumerate(displays):
        mn = d.get("monitor_name", "")
        if mn.lower() in ("generic pnp monitor", "monitor", "универсальный монитор pnp", ""):
            if idx_d < len(wmi_names) and wmi_names[idx_d]:
                d["monitor_name"] = wmi_names[idx_d]
            elif is_laptop_chassis and d.get("primary") and d.get("on_igpu"):
                d["monitor_name"] = "Встроенный экран ноутбука"
                d["monitor_name_en"] = "Built-in laptop display"

    # 1. Link active displays to DXGI adapters
    for ad in dxgi_adapters:
        ad_low = ad["name"].lower()
        ad["attached_displays"] = sum(1 for d in displays if d["adapter_name"].lower() == ad_low)

    # 2. Pick primary NVIDIA GPU (best supported on multi-GPU rigs) and match its DXGI adapter
    primary_gpu: dict[str, Any] | None = _pick_primary_nvidia_gpu(nv_gpus)
    multi_nv = len(nv_gpus) > 1
    nv_dxgi = [a for a in dxgi_adapters if a.get("is_nvidia")]
    igpu_adapters = [a for a in dxgi_adapters if a.get("is_igpu")]
    has_igpu = len(igpu_adapters) > 0

    if primary_gpu is not None:
        matched_dxgi = None
        g_low = primary_gpu["name"].lower()
        for a in nv_dxgi:
            if a["name"].lower() == g_low or g_low in a["name"].lower() or a["name"].lower() in g_low:
                matched_dxgi = a
                break
        if matched_dxgi is None and nv_dxgi:
            matched_dxgi = nv_dxgi[0]
        if matched_dxgi is not None:
            primary_gpu["dxgi_dedicated_mib"] = matched_dxgi["dedicated_mib"]
            primary_gpu["dxgi_shared_system_mib"] = matched_dxgi["shared_system_mib"]
            primary_gpu["dxgi_budget_mib"] = matched_dxgi["dxgi_budget_mib"]
            primary_gpu["dxgi_budget_gib"] = matched_dxgi["dxgi_budget_gib"]
            usable = primary_gpu["vram_usable_mib"] or matched_dxgi["dedicated_mib"]
            primary_gpu["dxgi_hidden_by_windows_mib"] = max(0, usable - matched_dxgi["dxgi_budget_mib"])
        else:
            primary_gpu["dxgi_dedicated_mib"] = primary_gpu["vram_usable_mib"]
            primary_gpu["dxgi_shared_system_mib"] = 0
            primary_gpu["dxgi_budget_mib"] = 0
            primary_gpu["dxgi_budget_gib"] = 0.0
            primary_gpu["dxgi_hidden_by_windows_mib"] = 0

    # 3. Exact display-to-GPU determination (scoped to primary_gpu on multi-GPU systems)
    primary_gpu_name = primary_gpu["name"] if primary_gpu else ""
    dgpu_displays = [d for d in displays if _display_matches_gpu(d, primary_gpu_name, multi_nv)]
    igpu_displays = [d for d in displays if d not in dgpu_displays]
    if displays:
        display_on_dgpu = len(dgpu_displays) > 0
        display_method = "win32_enum_display_devices"
    else:
        # Fallback if headless / session-0 without desktop
        is_laptop = is_laptop_chassis or bool(primary_gpu and primary_gpu.get("is_laptop_gpu"))
        display_on_dgpu = not (has_igpu and is_laptop)
        display_method = "heuristic_fallback"

    vram_physical_safe = bool(primary_gpu is not None and not display_on_dgpu)
    display_vram_est_mib = _estimate_display_vram_mib(dgpu_displays)
    effective_vram_budget_mib = 0
    effective_vram_free_idle_mib = 0
    min_safe_reserve_mib = 384
    rec_reserve_mib = 768
    high_bg_vram_at_scan = 0
    if primary_gpu is not None:
        usable = primary_gpu["vram_usable_mib"] or primary_gpu.get("dxgi_dedicated_mib") or primary_gpu["vram_total_mib"]
        dxgi_b = primary_gpu.get("dxgi_budget_mib") or usable
        sys_used = primary_gpu.get("vram_system_used_mib") or 0
        if vram_physical_safe:
            effective_vram_budget_mib = usable
            effective_vram_free_idle_mib = max(0, usable - sys_used)
            min_safe_reserve_mib = 384
            rec_reserve_mib = 768 if usable <= 12288 else 512
            if sys_used > 512:
                high_bg_vram_at_scan = sys_used
        else:
            effective_vram_budget_mib = min(usable, dxgi_b)
            effective_vram_free_idle_mib = max(0, effective_vram_budget_mib - sys_used)
            # Base permanent reserve bounds strictly on connected displays (not transient games/browsers at scan time).
            # Empirical RTX 3060 12 GiB (1080p 144Hz dGPU) telemetry: 768 MiB reserve leaves ~160 MiB free (pressure guard
            # triggers 19x), while 1280 MiB leaves ~625 MiB free with zero pressure guard triggers.
            raw_min = max(512 if usable <= 9000 else 640, display_vram_est_mib + 128)
            min_safe_reserve_mib = min(1536, _align_up(raw_min, 128))
            if usable <= 9000:
                raw_rec = max(min_safe_reserve_mib + 256, display_vram_est_mib + 384)
            else:
                raw_rec = max(1280, min_safe_reserve_mib + 512, display_vram_est_mib + 640)
            rec_reserve_mib = min(2048, _align_up(raw_rec, 128))
            if sys_used > display_vram_est_mib + 384:
                high_bg_vram_at_scan = sys_used

    # 4. RAM & DIMMs analysis (strict binary MiB/GiB)
    raw_dimms = _as_list(cim.get("dimms"))
    dimms: list[dict[str, Any]] = []
    installed_bytes = 0
    for dm in raw_dimms:
        cap_b = int(dm.get("cap_bytes") or 0)
        if cap_b <= 0:
            continue
        installed_bytes += cap_b
        smbios = int(dm.get("smbios") or 0)
        spd = int(dm.get("conf_speed") or dm.get("speed") or 0)
        rtype = _SMBIOS_RAM_TYPES.get(smbios, "")
        if not rtype:
            rtype = "DDR5" if spd >= 4400 else ("DDR4" if spd > 0 else "DDR4")
        dimms.append({
            "capacity_mib": int(cap_b // MIB),
            "capacity_gib": round(cap_b / GIB, 1),
            "type": rtype,
            "speed_mts": spd,
            "data_width_bits": int(dm.get("width") or 64),
            "manufacturer": str(dm.get("mfr") or "").strip(),
            "locator": str(dm.get("loc") or dm.get("bank") or "").strip(),
        })

    visible_mib = int(int(cim.get("ram_visible_kib") or 0) // 1024)
    free_mib = int(int(cim.get("ram_free_kib") or 0) // 1024)
    installed_mib = int(installed_bytes // MIB) if installed_bytes > 0 else visible_mib
    hw_reserved_mib = max(0, installed_mib - visible_mib)
    used_ram_mib = max(0, visible_mib - free_mib)

    ram_types_seen = [d["type"] for d in dimms if d["type"]]
    ram_type_raw = ram_types_seen[0] if ram_types_seen else "DDR4"
    ram_type_norm = "DDR5" if "DDR5" in ram_type_raw else "DDR4"
    is_soldered_lpddr = "LPDDR" in ram_type_raw.upper()

    sticks = len(dimms)
    slots_total = max(sticks, int(cim.get("ram_slots") or 0))
    if sticks <= 1:
        if is_soldered_lpddr:
            # Soldered LPDDR4/LPDDR5/LPDDR5X often reports a single SMBIOS entry while running wide 128-bit dual/quad sub-channels
            channels = 2
            channel_mode = "dual_soldered"
        else:
            channels = 1
            channel_mode = "single"
    elif sticks == 2:
        channels = 2
        caps = {d["capacity_mib"] for d in dimms}
        channel_mode = "dual" if len(caps) == 1 else "flex"
    elif sticks >= 4:
        channels = 2
        channel_mode = "dual_4dimm"
    else:
        channels = 2
        channel_mode = "flex"

    max_mts = max((d["speed_mts"] for d in dimms), default=0)
    # Theoretical peak bandwidth (GB/s): MT/s * 8 bytes/channel * channels / 1000
    est_bw_gbps = round((max_mts * 8.0 * channels) / 1000.0, 1) if max_mts > 0 else 0.0

    # Safe RAM budget for cold experts (GiB / MiB, leaving room for OS + browser + UI)
    ram_gib_nom = _nearest_option(installed_mib / 1024.0 if installed_mib else 16.0, [8, 16, 24, 32, 48, 64, 96])
    if ram_gib_nom <= 8:
        safe_ram_experts_mib = 2048
    elif ram_gib_nom <= 16:
        safe_ram_experts_mib = 4608
    elif ram_gib_nom <= 24:
        safe_ram_experts_mib = 12288
    elif ram_gib_nom <= 32:
        safe_ram_experts_mib = 20480
    elif ram_gib_nom <= 48:
        safe_ram_experts_mib = 32768
    else:
        safe_ram_experts_mib = max(40960, int(visible_mib - 16384))

    pagefiles = [
        {
            "path": str(pf.get("name") or ""),
            "allocated_mib": int(pf.get("alloc_mib") or 0),
            "used_mib": int(pf.get("used_mib") or 0),
            "peak_mib": int(pf.get("peak_mib") or 0),
        }
        for pf in _as_list(cim.get("pagefiles"))
    ]

    # 5. CPU details
    raw_cpus = _as_list(cim.get("cpus"))
    cpu_name = str(raw_cpus[0].get("name") or platform.processor() or "Unknown CPU") if raw_cpus else (platform.processor() or "Unknown CPU")
    phys_cores = sum(int(c.get("cores") or 0) for c in raw_cpus) or max(1, (os.cpu_count() or 8) // 2)
    log_threads = sum(int(c.get("threads") or 0) for c in raw_cpus) or (os.cpu_count() or 8)
    cpu_max_mhz = max((int(c.get("max_mhz") or 0) for c in raw_cpus), default=0)
    l2_mib = round(sum(int(c.get("l2_kb") or 0) for c in raw_cpus) / 1024.0, 1)
    l3_mib = round(sum(int(c.get("l3_kb") or 0) for c in raw_cpus) / 1024.0, 1)

    # 6. Storage mapping (volumes -> physical disk bus/media, read-only, zero disk writes)
    phys_by_num: dict[str, dict[str, Any]] = {}
    for pd in _as_list(cim.get("phys_disks")):
        num = str(pd.get("num") or "")
        bus_id = int(pd.get("bus") or 0)
        media_id = int(pd.get("media") or 0)
        bus_str = _BUS_TYPES.get(bus_id, f"Bus-{bus_id}")
        media_str = _MEDIA_TYPES.get(media_id, "Unknown")
        if bus_str == "NVMe":
            kind = "NVMe SSD"
        elif media_str == "SSD":
            kind = f"{bus_str} SSD"
        elif media_str == "HDD":
            kind = f"{bus_str} HDD"
        else:
            kind = f"{bus_str} {media_str}".strip()
        phys_by_num[num] = {
            "disk_num": num,
            "model": str(pd.get("model") or "Disk").strip(),
            "bus": bus_str,
            "media": media_str,
            "kind": kind,
            "size_gib": round(int(pd.get("size_bytes") or 0) / GIB, 1),
        }

    letter_to_disk: dict[str, str] = {}
    for pt in _as_list(cim.get("partitions")):
        ltr = str(pt.get("letter") or "").strip().upper().rstrip(":")
        if ltr:
            letter_to_disk[ltr] = str(pt.get("disk_num") or "")

    volumes: list[dict[str, Any]] = []
    for vol in _as_list(cim.get("volumes")):
        vid = str(vol.get("id") or "").strip().upper()
        ltr = vid.rstrip(":")
        sz_b = int(vol.get("size_bytes") or 0)
        fr_b = int(vol.get("free_bytes") or 0)
        dnum = letter_to_disk.get(ltr, "")
        pinfo = phys_by_num.get(dnum, {})
        volumes.append({
            "drive": vid,
            "size_gib": round(sz_b / GIB, 1),
            "free_gib": round(fr_b / GIB, 1),
            "model": pinfo.get("model", ""),
            "bus": pinfo.get("bus", "Unknown"),
            "media": pinfo.get("media", "Unknown"),
            "kind": pinfo.get("kind", "Unknown"),
            "is_nvme": pinfo.get("bus") == "NVMe",
            "is_hdd": pinfo.get("media") == "HDD",
        })

    install_drive_ltr = POLY_ROOT.drive.upper() if POLY_ROOT.drive else "C:"
    install_vol = next((v for v in volumes if v["drive"] == install_drive_ltr), volumes[0] if volumes else None)

    # 7. Environment / engines installed
    has_cu13 = (TERM_DIR / "engine-poly" / "strata-poly.exe").is_file()
    has_cu12 = (TERM_DIR / "engine-poly-cuda12" / "strata-poly.exe").is_file()
    has_cyr_vocab = (TERM_DIR / "data" / "draft_vocab_cyrillic.bin").is_file()

    # 8. Human-readable diagnostic summary (RU + EN)
    notes: list[str] = []
    notes_en: list[str] = []
    warnings: list[str] = []
    warnings_en: list[str] = []

    if primary_gpu is None:
        warnings.append("Видеокарта NVIDIA не обнаружена через nvidia-smi – установите актуальный драйвер NVIDIA.")
        warnings_en.append("NVIDIA GPU not detected via nvidia-smi — install a current NVIDIA driver.")
    else:
        g_short = re.sub(r"^NVIDIA\s+GeForce\s+", "", primary_gpu["name"], flags=re.I)
        if not primary_gpu["supported"]:
            warnings.append(primary_gpu["note"])
            warnings_en.append(f"{primary_gpu['name']} is not supported by PolyStrata (minimum NVIDIA GTX 10-series Pascal sm_61).")
        elif not primary_gpu["driver_ok"]:
            warnings.append(
                f"Версия драйвера NVIDIA {primary_gpu['driver']} старее рекомендуемой (>={primary_gpu['min_driver']}) "
                f"для ветки CUDA {primary_gpu['cuda']}."
            )
            warnings_en.append(
                f"NVIDIA driver {primary_gpu['driver']} is older than required (>={primary_gpu['min_driver']}) "
                f"for CUDA {primary_gpu['cuda']}."
            )
        if vram_physical_safe:
            igpu_res = ", ".join(d["resolution_label"] for d in igpu_displays) or "встроенная графика"
            igpu_res_en = ", ".join(d.get("resolution_label_en") or d["resolution_label"] for d in igpu_displays) or "integrated graphics"
            notes.append(
                f"Экраны подключены к встроенной графике ({igpu_res}) – {g_short} полностью свободна под нейросеть "
                f"(доступно {_round_gib(effective_vram_free_idle_mib)} ГиБ из {primary_gpu['vram_usable_gib']} ГиБ; "
                f"стандартный лимит Windows отрезает {primary_gpu['dxgi_hidden_by_windows_mib']} МиБ, прямой режим это снимает)."
            )
            notes_en.append(
                f"Displays are wired to integrated graphics ({igpu_res_en}) — {g_short} is free for CUDA compute "
                f"({_round_gib(effective_vram_free_idle_mib)} GiB free of {primary_gpu['vram_usable_gib']} GiB; "
                f"direct VRAM mode bypasses the {primary_gpu['dxgi_hidden_by_windows_mib']} MiB Windows DXGI reserve)."
            )
        else:
            dgpu_res = ", ".join(f"{d['resolution_label']} ({d['resolution_tier']})" for d in dgpu_displays) or "монитор на видеокарте"
            dgpu_res_en = ", ".join(f"{d.get('resolution_label_en') or d['resolution_label']} ({d['resolution_tier']})" for d in dgpu_displays) or "display on dGPU"
            notes.append(
                f"К {g_short} подключён экран ({dgpu_res}) – используется безопасный бюджет Windows "
                f"({_round_gib(effective_vram_budget_mib)} ГиБ, свободно сейчас {_round_gib(effective_vram_free_idle_mib)} ГиБ, "
                f"система и экраны занимают {primary_gpu['vram_system_used_mib']} МиБ)."
            )
            notes_en.append(
                f"Display is connected to {g_short} ({dgpu_res_en}) — using safe Windows DXGI VRAM budget "
                f"({_round_gib(effective_vram_budget_mib)} GiB budget, {_round_gib(effective_vram_free_idle_mib)} GiB free now, "
                f"OS and displays use {primary_gpu['vram_system_used_mib']} MiB)."
            )
        if primary_gpu["vram_strata_active_mib"] > 0:
            notes.append(
                f"Во время сканирования движок PolyStrata уже был запущен ({primary_gpu['vram_strata_active_mib']} МиБ) – "
                "его память автоматически учтена и не принята за системный фон."
            )
            notes_en.append(
                f"PolyStrata was already running during scan ({primary_gpu['vram_strata_active_mib']} MiB) — "
                "its VRAM footprint was subtracted automatically."
            )
        if high_bg_vram_at_scan > 0:
            warnings.append(
                f"Во время сканирования фоновые приложения занимали {high_bg_vram_at_scan} МиБ VRAM на видеокарте. "
                "Перед запуском модели закрой лишние игры, 3D-редакторы и тяжёлые вкладки браузера."
            )
            warnings_en.append(
                f"Background apps used {high_bg_vram_at_scan} MiB VRAM during scan. "
                "Close games, 3D editors, and heavy browser tabs before loading the model."
            )
        if multi_nv:
            notes.append(
                f"Найдено {len(nv_gpus)} видеокарты NVIDIA – основной для нейросети выбрана GPU #{primary_gpu['index']} ({g_short}, {primary_gpu['vram_total_gib']} ГиБ)."
            )
            notes_en.append(
                f"Detected {len(nv_gpus)} NVIDIA GPUs — selected GPU #{primary_gpu['index']} ({g_short}, {primary_gpu['vram_total_gib']} GiB) as primary."
            )

    if channels == 1:
        slot_note = f", занято {sticks} из {slots_total} слотов" if slots_total > sticks else ""
        slot_note_en = f", {sticks}/{slots_total} slots used" if slots_total > sticks else ""
        notes.append(
            f"Оперативная память работает в одноканальном режиме ({sticks} {_plural_ru(sticks, 'планка', 'планки', 'планок')}{slot_note}, "
            f"{_round_gib(visible_mib)} ГиБ доступно, {ram_type_raw}-{max_mts}, ~{est_bw_gbps} ГБ/с)."
        )
        notes_en.append(
            f"System RAM is running in single-channel mode ({sticks} {'module' if sticks == 1 else 'modules'}{slot_note_en}, "
            f"{_round_gib(visible_mib)} GiB usable, {ram_type_raw}-{max_mts}, ~{est_bw_gbps} GB/s)."
        )
    else:
        ch_lbl = (
            "распаянная многоканальная"
            if channel_mode == "dual_soldered"
            else ("асимметричный flex-режим" if channel_mode == "flex" else "двухканальный режим")
        )
        ch_lbl_en = (
            "soldered multi-channel"
            if channel_mode == "dual_soldered"
            else ("asymmetric flex mode" if channel_mode == "flex" else "dual-channel")
        )
        slot_note = f", слотов {sticks}/{slots_total}" if slots_total >= sticks and slots_total > 0 else ""
        slot_note_en = f", {sticks}/{slots_total} slots" if slots_total >= sticks and slots_total > 0 else ""
        notes.append(
            f"Оперативная память: {_round_gib(visible_mib)} ГиБ доступно ({sticks} {_plural_ru(sticks, 'планка', 'планки', 'планок')}{slot_note}, {ram_type_raw}-{max_mts}, "
            f"{ch_lbl}, ~{est_bw_gbps} ГБ/с)."
        )
        notes_en.append(
            f"System RAM: {_round_gib(visible_mib)} GiB usable ({sticks} {'module' if sticks == 1 else 'modules'}{slot_note_en}, {ram_type_raw}-{max_mts}, "
            f"{ch_lbl_en}, ~{est_bw_gbps} GB/s)."
        )

    if install_vol:
        if install_vol["is_hdd"]:
            warnings.append(
                f"Диск {install_vol['drive']} – жёсткий диск HDD ({install_vol['model']}). "
                "Для быстрой работы Qwen4 с таблицей n-gram крайне желателен NVMe/SATA SSD."
            )
            warnings_en.append(
                f"Drive {install_vol['drive']} is a spinning HDD ({install_vol['model']}). "
                "An NVMe or SATA SSD is strongly recommended for Qwen4 N-gram table streaming."
            )
        else:
            notes.append(
                f"Диск {install_vol['drive']} – {install_vol['kind']} ({install_vol['model']}, свободно {install_vol['free_gib']} ГиБ)."
            )
            notes_en.append(
                f"Drive {install_vol['drive']} — {install_vol['kind']} ({install_vol['model']}, {install_vol['free_gib']} GiB free)."
            )
            if install_vol["free_gib"] < 20.0:
                warnings.append(
                    f"На диске {install_vol['drive']} осталось всего {install_vol['free_gib']} ГиБ свободного места – "
                    "при активной работе файла подкачки Windows может не хватать пространства."
                )
                warnings_en.append(
                    f"Only {install_vol['free_gib']} GiB free space left on drive {install_vol['drive']} — "
                    "Windows pagefile may run out of space under heavy load."
                )

    if not cpu_feat["avx2"]:
        warnings.append("Процессор не поддерживает AVX2 – расчёт экспертов на CPU будет заметно медленнее.")
        warnings_en.append("CPU does not support AVX2 — CPU expert inference will be noticeably slower.")

    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
    hw_fp = {
        "host": (os.environ.get("COMPUTERNAME") or platform.node() or "").strip().upper(),
        "ram_visible_mib": visible_mib or _fast_visible_ram_mib(),
        "nv_adapters": sorted(
            (str(a.get("name") or "").strip().lower(), int(round((a.get("dedicated_mib") or 0) / 512.0)))
            for a in dxgi_adapters
            if a.get("is_nvidia")
        ),
    }

    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "scanned_at": int(time.time()),
        "scan_ms": elapsed_ms,
        "install_root": str(POLY_ROOT),
        "hw_fingerprint": hw_fp,
        "gpu": primary_gpu,
        "nvidia_gpus": nv_gpus,
        "adapters": dxgi_adapters,
        "has_igpu": has_igpu,
        "displays": displays,
        "display_on_dgpu": display_on_dgpu,
        "display_detection_method": display_method,
        "dgpu_display_count": len(dgpu_displays),
        "igpu_display_count": len(igpu_displays),
        "vram_summary": {
            "vram_physical_safe": vram_physical_safe,
            "total_mib": primary_gpu["vram_total_mib"] if primary_gpu else 0,
            "total_gib": primary_gpu["vram_total_gib"] if primary_gpu else 0.0,
            "usable_mib": primary_gpu["vram_usable_mib"] if primary_gpu else 0,
            "usable_gib": primary_gpu["vram_usable_gib"] if primary_gpu else 0.0,
            "driver_reserved_mib": primary_gpu["vram_driver_reserved_mib"] if primary_gpu else 0,
            "dxgi_budget_mib": primary_gpu.get("dxgi_budget_mib", 0) if primary_gpu else 0,
            "dxgi_budget_gib": primary_gpu.get("dxgi_budget_gib", 0.0) if primary_gpu else 0.0,
            "dxgi_hidden_mib": primary_gpu.get("dxgi_hidden_by_windows_mib", 0) if primary_gpu else 0,
            "system_used_mib": primary_gpu["vram_system_used_mib"] if primary_gpu else 0,
            "display_vram_overhead_est_mib": display_vram_est_mib,
            "min_safe_vram_reserve_mib": min_safe_reserve_mib,
            "recommended_vram_reserve_mib": rec_reserve_mib,
            "effective_budget_mib": effective_vram_budget_mib,
            "effective_budget_gib": _round_gib(effective_vram_budget_mib),
            "effective_free_idle_mib": effective_vram_free_idle_mib,
            "effective_free_idle_gib": _round_gib(effective_vram_free_idle_mib),
        },
        "ram": {
            "nominal_gib": ram_gib_nom,
            "installed_mib": installed_mib,
            "installed_gib": _round_gib(installed_mib),
            "visible_mib": visible_mib,
            "visible_gib": _round_gib(visible_mib),
            "available_now_mib": free_mib,
            "available_now_gib": _round_gib(free_mib),
            "used_now_mib": used_ram_mib,
            "hardware_reserved_mib": hw_reserved_mib,
            "type": ram_type_norm,
            "type_raw": ram_type_raw,
            "max_speed_mts": max_mts,
            "sticks": sticks,
            "slots_total": slots_total,
            "channels": channels,
            "channel_mode": channel_mode,
            "est_bandwidth_gbps": est_bw_gbps,
            "safe_ram_experts_mib": safe_ram_experts_mib,
            "dimms": dimms,
            "pagefiles": pagefiles,
        },
        "cpu": {
            "name": cpu_name,
            "physical_cores": phys_cores,
            "logical_threads": log_threads,
            "base_mhz": cpu_max_mhz,
            "l2_mib": l2_mib,
            "l3_mib": l3_mib,
            "features": cpu_feat,
        },
        "storage": {
            "install_drive": install_drive_ltr,
            "install_volume": install_vol,
            "volumes": volumes,
        },
        "system": {
            "manufacturer": str(cim.get("sys_mfr") or "").strip(),
            "model": str(cim.get("sys_model") or "").strip(),
            "form_factor": "Ноутбук" if (is_laptop_chassis or (primary_gpu and primary_gpu.get("is_laptop_gpu"))) else "Настольный ПК",
            "form_factor_en": "Laptop" if (is_laptop_chassis or (primary_gpu and primary_gpu.get("is_laptop_gpu"))) else "Desktop PC",
            "is_laptop": bool(is_laptop_chassis or (primary_gpu and primary_gpu.get("is_laptop_gpu"))),
            "os_caption": str(cim.get("os_caption") or platform.platform()).strip(),
            "os_build": str(cim.get("os_build") or ""),
            "python_version": platform.python_version(),
            "engine_cuda13_installed": has_cu13,
            "engine_cuda12_installed": has_cu12,
            "draft_vocab_cyrillic_installed": has_cyr_vocab,
        },
        "diagnostics": {
            "notes": notes,
            "notes_en": notes_en,
            "warnings": warnings,
            "warnings_en": warnings_en,
        },
    }


def load_cached_snapshot() -> dict[str, Any] | None:
    if not SNAPSHOT_FILE.is_file():
        return None
    try:
        data = json.loads(SNAPSHOT_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("schema_version") == SNAPSHOT_SCHEMA_VERSION:
            return data
    except Exception:
        pass
    return None


def save_snapshot(snap: dict[str, Any]) -> None:
    CHATS_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = SNAPSHOT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SNAPSHOT_FILE)


def get_or_run_hardware_analysis(force: bool = False) -> dict[str, Any]:
    """Return cached hardware snapshot (<5 ms) or auto-rescan if GPU/RAM/PC changed."""
    change_reason = ""
    change_reason_en = ""
    if not force:
        cached = load_cached_snapshot()
        if cached is not None:
            live_fp = _fast_hardware_fingerprint()
            change_reason, change_reason_en = _detect_hardware_change_i18n(cached, live_fp)
            if not change_reason:
                return cached
    snap = run_full_hardware_analysis()
    if change_reason:
        snap["hardware_changed_reason"] = change_reason
        snap["hardware_changed_reason_en"] = change_reason_en
        diag = snap.setdefault("diagnostics", {})
        diag.setdefault("notes", []).insert(0, f"Автоматически выполнен повторный скан ПК: {change_reason}.")
        diag.setdefault("notes_en", []).insert(0, f"Automatic hardware re-scan triggered: {change_reason_en}.")
    try:
        save_snapshot(snap)
    except Exception:
        pass
    return snap


if __name__ == "__main__":
    import sys
    force_flag = "--force" in sys.argv
    result = get_or_run_hardware_analysis(force=force_flag)
    print(json.dumps(result, ensure_ascii=False, indent=2))
