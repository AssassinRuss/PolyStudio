#!/usr/bin/env python3
"""Prepare clean, portable staging directory for Inno Setup (dist/stage/):
  - dist/stage/app/       : PolyStudio UI, built-in tools, terminal/serve, packs (tokenizer+expert-profile), bat, app_version.json
  - dist/stage/python/    : Self-contained portable CPython 3.12 + pure site-packages (without nvidia-* CUDA libs) + .runtime_manifest.json
  - dist/stage/cuda13/    : engine-poly/ (CUDA 13 sm_75..120) + cuda13_libs/ (cuBLAS 13 + cudart 13 + .cuda_manifest.json)
  - dist/stage/cuda12/    : engine-poly-cuda12/ (CUDA 12 sm_61 + CPU vision) + cuda12_libs/ (cuBLAS 12 + cudart 12 + .cuda_manifest.json)

Zero personal chats, logs, local paths, or model weights are included.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path

POLY_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = POLY_ROOT / "dist"
STAGE = DIST_DIR / "stage"
TMP_BUILD = POLY_ROOT / "_tmp_build"
APP_VER_FILE = POLY_ROOT / "app_version.json"

SKIP_NAMES = {
    "__pycache__", ".git", ".webview_profile", ".diffs", ".tasks_state.json", "webchat.log",
    "native_app.log", "chats.json", "projects.json", "app_prefs.json", "pc_profile.json",
    "hw_snapshot.json", "window_state.json", ".active_chat_id", ".instance.json",
    "customizations.json", "launch_qwen4.py", "updater.log", "updater_prefs.json",
    "_updates", "app_manifest.json",
}
SKIP_EXTS = {".pyc", ".pyo", ".log", ".tmp", ".pdb", ".bak_before_steer"}

# Minimal runtime Python files needed from terminal/tools/ (server.py imports strata_tokenizer,
# serve/models.py imports gguf_reader, strata_control imports calibrate). Excludes C++/bench/test bloat.
TOOLS_RUNTIME_FILES = (
    "strata_tokenizer.py",
    "gguf_reader.py",
    "calibrate.py",
    "_paths.py",
    "hy4_tokenizer.py",
)


def copy_clean_tree(
    src: Path,
    dst: Path,
    extra_skip: set[str] | None = None,
    skip_test_files: bool = False,
) -> None:
    skip = SKIP_NAMES | (extra_skip or set())
    for root, dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        dirs[:] = [d for d in dirs if d not in skip and not d.endswith(".tool-media")]
        out_dir = dst / rel
        out_dir.mkdir(parents=True, exist_ok=True)
        for fn in files:
            fn_l = fn.lower()
            if fn in skip or Path(fn).suffix.lower() in SKIP_EXTS or ".log." in fn_l:
                continue
            if skip_test_files and fn.startswith("test_") and fn.endswith(".py"):
                continue
            shutil.copy2(Path(root) / fn, out_dir / fn)


def find_standalone_cpython() -> Path:
    # Use the uv-managed standalone CPython 3.12 already on this machine (zero registry dependency!)
    uv_py_root = Path.home() / "AppData" / "Roaming" / "uv" / "python"
    if uv_py_root.is_dir():
        for d in sorted(uv_py_root.iterdir(), reverse=True):
            if "cpython-3.12" in d.name.lower() and (d / "python.exe").is_file():
                return d
    raise RuntimeError(f"Standalone CPython 3.12 not found in {uv_py_root}")


def stage_app(ver_meta: dict) -> None:
    app_dst = STAGE / "app"
    print("1. Staging PolyStudio app, built-in tools, terminal/serve, packs...", flush=True)
    copy_clean_tree(POLY_ROOT / "chat_ui", app_dst / "chat_ui")
    copy_clean_tree(POLY_ROOT / "packs" / "qwen4-gsq-iq3_xxs", app_dst / "packs" / "qwen4-gsq-iq3_xxs")

    # Copy terminal Python modules (serve, strata_control, strata_cli, data, runtime tools) without engines/.venv/logs/configs
    term_src = POLY_ROOT / "terminal"
    term_dst = app_dst / "terminal"
    term_dst.mkdir(parents=True, exist_ok=True)
    for sub in ("serve", "strata_control", "strata_cli", "data"):
        if (term_src / sub).is_dir():
            copy_clean_tree(
                term_src / sub,
                term_dst / sub,
                extra_skip={"fixtures"} if sub == "serve" else None,
                skip_test_files=(sub == "serve"),
            )
    tools_src = term_src / "tools"
    tools_dst = term_dst / "tools"
    tools_dst.mkdir(parents=True, exist_ok=True)
    for fn in TOOLS_RUNTIME_FILES:
        src_f = tools_src / fn
        if src_f.is_file():
            shutil.copy2(src_f, tools_dst / fn)
        elif fn in ("strata_tokenizer.py", "gguf_reader.py"):
            raise RuntimeError(f"Missing critical runtime module: {src_f}")
    for top_py in term_src.glob("*.py"):
        if top_py.name == "conftest.py":
            continue
        shutil.copy2(top_py, term_dst / top_py.name)

    # Top-level native launcher (.exe with embedded icon), fallback .bat, version & license files
    shutil.copy2(POLY_ROOT / "PolyStudio.exe", app_dst / "PolyStudio.exe")
    shutil.copy2(POLY_ROOT / "start_qwen4_native_app.bat", app_dst / "start_qwen4_native_app.bat")
    shutil.copy2(APP_VER_FILE, app_dst / "app_version.json")
    for doc_name in ("LICENSE", "THIRD_PARTY_LICENSES.md"):
        if (POLY_ROOT / doc_name).is_file():
            shutil.copy2(POLY_ROOT / doc_name, app_dst / doc_name)

    # Write managed app file manifest so in-app delta updates can safely clean stale app files
    rel_files = sorted(
        fp.relative_to(app_dst).as_posix()
        for fp in app_dst.rglob("*")
        if fp.is_file()
    )
    rel_files.append("app_manifest.json")
    rel_files = sorted(set(rel_files))
    app_manifest = {
        "app": ver_meta.get("app", "PolyStudio"),
        "version": ver_meta.get("version", ""),
        "engine_version": ver_meta.get("engine_version", ""),
        "runtime_version": ver_meta.get("runtime_version", ""),
        "files": rel_files,
    }
    (app_dst / "app_manifest.json").write_text(
        json.dumps(app_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # Build fast in-app delta update archive (dist/PolyStudio-App.zip) directly from dist/stage/app/
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    app_zip = DIST_DIR / "PolyStudio-App.zip"
    if app_zip.exists():
        app_zip.unlink()
    with zipfile.ZipFile(app_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in rel_files:
            zf.write(app_dst / rel, arcname=rel)
    zip_sha = sha256_file(app_zip)
    zip_sz = app_zip.stat().st_size
    print(f"   Built {app_zip.name}: {zip_sz / (1024 * 1024):.2f} MB ({zip_sz:,} B), sha256={zip_sha[:16]}…", flush=True)


def stage_portable_python(ver_meta: dict) -> None:
    py_dst = STAGE / "python"
    base_py = find_standalone_cpython()
    print(f"2. Staging standalone portable Python from {base_py.name} ...", flush=True)
    copy_clean_tree(
        base_py,
        py_dst,
        extra_skip={"test", "tests", "idlelib", "turtledemo", "tkinter", "ensurepip", "Doc", "include", "libs"},
    )
    # Exclude dev/build-only or unused third-party packages from local .venv (e.g. pygame LGPL, PyInstaller GPLv2, python-docx)
    SKIP_SITE_PREFIXES = (
        "nvidia",
        "pygame",
        "pyinstaller",
        "_pyinstaller_hooks_contrib",
        "pyinstaller_hooks_contrib",
        "pefile",
        "altgraph",
        "ordlookup",
        "pywin32_ctypes",
        "win32ctypes",
        "python_docx",
        "docx",
    )

    # Copy our clean .venv site-packages (minus nvidia CUDA wheels and dev/unused packages)
    venv_sp = POLY_ROOT / "terminal" / ".venv" / "Lib" / "site-packages"
    dst_sp = py_dst / "Lib" / "site-packages"
    dst_sp.mkdir(parents=True, exist_ok=True)

    # Prevent duplicate pip dist-info when .venv carries a newer pip than standalone CPython
    if any(p.name.lower().startswith("pip-") and p.name.lower().endswith(".dist-info") for p in venv_sp.iterdir()):
        for old_pip in dst_sp.glob("pip-*.dist-info"):
            shutil.rmtree(old_pip, ignore_errors=True)
        old_pip_pkg = dst_sp / "pip"
        if old_pip_pkg.is_dir():
            shutil.rmtree(old_pip_pkg, ignore_errors=True)

    for item in venv_sp.iterdir():
        name_l = item.name.lower()
        if name_l in ("__pycache__", "_virtualenv.py", "_virtualenv.pth"):
            continue
        if any(
            name_l == pfx
            or name_l.startswith(pfx + "-")
            or name_l.startswith(pfx + "_")
            or name_l.startswith(pfx + ".")
            for pfx in SKIP_SITE_PREFIXES
        ):
            continue
        target = dst_sp / item.name
        if item.is_dir():
            copy_clean_tree(item, target)
        elif item.is_file() and item.suffix.lower() not in SKIP_EXTS:
            shutil.copy2(item, target)

    staged_dists = sorted(p.name[:-10] for p in dst_sp.glob("*.dist-info"))
    print(f"   Staged Python distributions ({len(staged_dists)}): {', '.join(staged_dists)}", flush=True)

    # Create portable pip/pip3 wrappers in terminal/python/Scripts so `pip install ...` works out of the box on any PC!
    scripts_dir = py_dst / "Scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    pip_cmd = '@echo off\r\n"%~dp0..\\python.exe" -m pip %*\r\n'
    (scripts_dir / "pip.cmd").write_text(pip_cmd, encoding="ascii")
    (scripts_dir / "pip3.cmd").write_text(pip_cmd, encoding="ascii")

    manifest = {
        "runtime_version": ver_meta["runtime_version"],
        "python": base_py.name,
        "portable": True,
    }
    (py_dst / ".runtime_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def stage_cuda13(ver_meta: dict) -> None:
    print("3. Staging CUDA 13 engine & runtime DLLs...", flush=True)
    eng_src = POLY_ROOT / "terminal" / "engine-poly"
    eng_dst = STAGE / "cuda13" / "engine-poly"
    eng_dst.mkdir(parents=True, exist_ok=True)
    for fn in ("strata-poly.exe", "strata-vision.exe", "BUILD.json"):
        p = eng_src / fn
        if not p.is_file():
            raise RuntimeError(f"Missing CUDA 13 engine file: {p}")
        shutil.copy2(p, eng_dst / fn)

    dll_src = POLY_ROOT / "terminal" / ".venv" / "Lib" / "site-packages" / "nvidia" / "cu13" / "bin" / "x86_64"
    if not dll_src.is_dir():
        dll_src = POLY_ROOT / "terminal" / "cuda13_libs"
    dll_dst = STAGE / "cuda13" / "cuda13_libs"
    dll_dst.mkdir(parents=True, exist_ok=True)
    copied = 0
    for dll in dll_src.glob("*.dll"):
        shutil.copy2(dll, dll_dst / dll.name)
        copied += 1
    if copied == 0:
        raise RuntimeError(f"No CUDA 13 DLLs found in {dll_src}")
    (dll_dst / ".cuda_manifest.json").write_text(
        json.dumps({"cuda_branch": "13", "engine_version": ver_meta["engine_version"]}, indent=2),
        encoding="utf-8",
    )
    print(f"   CUDA 13 DLLs copied: {copied}", flush=True)


def stage_cuda12(ver_meta: dict) -> None:
    print("4. Staging CUDA 12 (GTX Pascal sm_61) engine & runtime DLLs...", flush=True)
    eng_src = POLY_ROOT / "terminal" / "engine-poly-cuda12"
    eng_dst = STAGE / "cuda12" / "engine-poly-cuda12"
    eng_dst.mkdir(parents=True, exist_ok=True)
    for fn in ("strata-poly.exe", "strata-vision.exe", "BUILD.json"):
        p = eng_src / fn
        if not p.is_file():
            raise RuntimeError(f"Missing CUDA 12 engine file: {p}")
        shutil.copy2(p, eng_dst / fn)

    dll_src = POLY_ROOT / "terminal" / "cuda12_libs"
    if not dll_src.is_dir():
        dll_src = TMP_BUILD / "cuda12_runtime_dlls"
    dll_dst = STAGE / "cuda12" / "cuda12_libs"
    dll_dst.mkdir(parents=True, exist_ok=True)
    copied = 0
    for dll in dll_src.glob("*.dll"):
        shutil.copy2(dll, dll_dst / dll.name)
        copied += 1
    if copied == 0:
        raise RuntimeError(f"No CUDA 12 DLLs found in {dll_src}")
    (dll_dst / ".cuda_manifest.json").write_text(
        json.dumps({"cuda_branch": "12", "engine_version": ver_meta["engine_version"]}, indent=2),
        encoding="utf-8",
    )
    print(f"   CUDA 12 DLLs copied: {copied}", flush=True)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def dir_size_mb(p: Path) -> float:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / (1024 * 1024)


def finalize_release_artifacts(ver_meta: dict) -> int:
    """Write dist/release-manifest.json and dist/SHA256SUMS.txt after ISCC builds PolyStudio-Setup.exe."""
    setup_exe = DIST_DIR / "PolyStudio-Setup.exe"
    app_zip = DIST_DIR / "PolyStudio-App.zip"
    missing = [p.name for p in (setup_exe, app_zip) if not p.is_file()]
    if missing:
        raise RuntimeError(f"Missing release artifact(s) in {DIST_DIR}: {', '.join(missing)}")

    setup_sha = sha256_file(setup_exe)
    setup_sz = setup_exe.stat().st_size
    zip_sha = sha256_file(app_zip)
    zip_sz = app_zip.stat().st_size

    manifest = {
        "app": ver_meta.get("app", "PolyStudio"),
        "version": ver_meta.get("version", ""),
        "engine_version": ver_meta.get("engine_version", ""),
        "cuda12_engine_version": ver_meta.get("cuda12_engine_version", ""),
        "runtime_version": ver_meta.get("runtime_version", ""),
        "app_zip": {
            "name": app_zip.name,
            "sha256": zip_sha,
            "size": zip_sz,
        },
        "setup_exe": {
            "name": setup_exe.name,
            "sha256": setup_sha,
            "size": setup_sz,
        },
    }
    manifest_fp = DIST_DIR / "release-manifest.json"
    manifest_fp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest_sha = sha256_file(manifest_fp)

    sums_lines = [
        f"{setup_sha}  {setup_exe.name}",
        f"{zip_sha}  {app_zip.name}",
        f"{manifest_sha}  {manifest_fp.name}",
    ]
    sums_fp = DIST_DIR / "SHA256SUMS.txt"
    sums_fp.write_text("\n".join(sums_lines) + "\n", encoding="utf-8")

    print("\n=== FINALIZED RELEASE ARTIFACTS ===", flush=True)
    print(f"  Version         : v{manifest['version']} (engine={manifest['engine_version']}, runtime={manifest['runtime_version']})", flush=True)
    print(f"  PolyStudio-Setup.exe : {setup_sz / (1024 * 1024):.1f} MB ({setup_sz:,} B)  sha256={setup_sha}", flush=True)
    print(f"  PolyStudio-App.zip   : {zip_sz / (1024 * 1024):.2f} MB ({zip_sz:,} B)  sha256={zip_sha}", flush=True)
    print(f"  release-manifest.json: {manifest_fp.stat().st_size:,} B  sha256={manifest_sha}", flush=True)
    print(f"  SHA256SUMS.txt       : written to {sums_fp}", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Stage PolyStudio installer assets and release metadata.")
    ap.add_argument(
        "--finalize",
        action="store_true",
        help="Compute SHA-256 and write dist/release-manifest.json + dist/SHA256SUMS.txt (run after ISCC).",
    )
    args = ap.parse_args()

    ver_meta = json.loads(APP_VER_FILE.read_text(encoding="utf-8"))
    if args.finalize:
        return finalize_release_artifacts(ver_meta)

    if STAGE.exists():
        print("Cleaning previous dist/stage...", flush=True)
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True, exist_ok=True)

    stage_app(ver_meta)
    stage_portable_python(ver_meta)
    stage_cuda13(ver_meta)
    stage_cuda12(ver_meta)

    print("\n=== STAGE SIZES (uncompressed) ===", flush=True)
    for sub in ("app", "python", "cuda13", "cuda12"):
        print(f"  {sub:8s}: {dir_size_mb(STAGE / sub):7.1f} MB", flush=True)
    print(f"  TOTAL   : {dir_size_mb(STAGE):7.1f} MB", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
