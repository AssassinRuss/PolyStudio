#!/usr/bin/env python3
"""Hybrid in-app updater for PolyStudio (GitHub Releases + SHA-256 verification).

Supports two delivery paths:
  1. Fast delta app update (PolyStudio-App.zip, ~1-2 MB) when engine_version and
     runtime_version are unchanged: auto-downloads in the background, verifies SHA-256,
     stages cleanly, and reveals the "Restart to Update" pill in the sidebar.
  2. Full installer update (PolyStudio-Setup.exe) when the C++/CUDA engine or portable
     Python runtime changed: notifies the user without wasting bandwidth, downloads on
     click with live progress, verifies SHA-256, and runs Inno Setup silently.

Preserves chats/, pc_profile.json, rules/skills, and engine configs; refuses to overwrite
a local git checkout (dev repo protection).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
POLY_ROOT = HERE.parent
CHATS_ROOT = POLY_ROOT / "chats"
APP_VERSION_FILE = POLY_ROOT / "app_version.json"
UPDATES_DIR = CHATS_ROOT / "_updates"
PREFS_FILE = CHATS_ROOT / "updater_prefs.json"

GITHUB_REPO = "AssassinRuss/PolyStudio"
DEFAULT_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
DEFAULT_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
ALLOWED_DOWNLOAD_HOSTS = frozenset({
    "api.github.com",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
    "codeload.github.com",
})

MAX_AUTO_APP_ZIP_BYTES = 50 * 1024 * 1024  # 50 MB safety cap for automatic background download
MAX_SETUP_EXE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB safety cap for full installer download
MAX_ZIP_ENTRIES = 2500
MAX_ZIP_UNCOMPRESSED_BYTES = 256 * 1024 * 1024  # 256 MB uncompressed safety cap
AUTO_CHECK_INITIAL_DELAY_S = 6.0
AUTO_CHECK_INTERVAL_S = 4 * 3600.0
_SEMVER_RE = re.compile(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+.]?(.*))?\s*$", re.I)


def _no_window_flags() -> int:
    if os.name != "nt":
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))


def parse_version(raw: str) -> tuple[int, int, int, int, str]:
    """Parse semantic version string into comparable tuple.
    Stable releases sort AFTER pre-releases of the same numeric version:
    (1, 1, 0, 1, '') > (1, 1, 0, 0, 'rc1').
    """
    s = str(raw or "").strip()
    m = _SEMVER_RE.match(s)
    if not m:
        return (0, 0, 0, 0, s)
    major = int(m.group(1) or 0)
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    pre = (m.group(4) or "").strip().lower()
    is_stable = 1 if not pre else 0
    return (major, minor, patch, is_stable, pre)


def is_newer_version(candidate: str, current: str) -> bool:
    return parse_version(candidate) > parse_version(current)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _parse_sha256sums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for ln in (text or "").splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", ln)
        if m:
            out[Path(m.group(2)).name.lower()] = m.group(1).lower()
    return out


def _is_url_allowed(url: str, allow_loopback: bool = False) -> bool:
    try:
        u = urllib.parse.urlsplit(url)
    except Exception:
        return False
    host = (u.hostname or "").lower()
    if allow_loopback and u.scheme in ("http", "https") and host in ("127.0.0.1", "localhost"):
        return True
    return u.scheme == "https" and host in ALLOWED_DOWNLOAD_HOSTS


def _safe_release_url(url: str) -> str:
    s = str(url or "").strip()
    try:
        u = urllib.parse.urlsplit(s)
        if u.scheme == "https" and (u.hostname or "").lower() == "github.com":
            return s
    except Exception:
        pass
    return DEFAULT_RELEASES_PAGE


def _safe_asset_name(raw_name: str, fallback: str) -> str:
    leaf = Path(str(raw_name or "").replace("\\", "/")).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", leaf).lstrip(".")
    if not cleaned or cleaned in (".", ".."):
        return fallback
    return cleaned[:120]


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    if dest_dir.exists():
        shutil.rmtree(dest_dir, ignore_errors=True)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    total_written = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError(f"Zip archive exceeds entry limit ({len(infos)} > {MAX_ZIP_ENTRIES})")
        for info in infos:
            # Skip Unix symlinks so archive entries cannot point outside dest_dir
            if stat.S_ISLNK((info.external_attr >> 16) & 0xFFFF):
                raise ValueError(f"Symlink entry blocked in update zip: {info.filename}")
            name = info.filename.replace("\\", "/")
            if not name or name.startswith("/") or ".." in Path(name).parts:
                raise ValueError(f"Unsafe zip entry: {info.filename}")
            target = (dest_resolved / name).resolve()
            try:
                target.relative_to(dest_resolved)
            except ValueError as exc:
                raise ValueError(f"Zip slip blocked: {info.filename}") from exc
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(256 * 1024)
                        if not chunk:
                            break
                        total_written += len(chunk)
                        if total_written > MAX_ZIP_UNCOMPRESSED_BYTES:
                            raise ValueError("Update archive exceeded uncompressed size safety cap")
                        dst.write(chunk)


def _build_apply_helper_script() -> str:
    """Return standalone Python helper script that swaps staged app files after PolyStudio exits."""
    return r'''#!/usr/bin/env python3
"""Detached PolyStudio delta-update applier (auto-deletes after relaunch)."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

PROTECTED_TOP = {"chats", "models", "dist", ".git"}
PROTECTED_CHAT_UI = {
    ".webview_profile", ".diffs", ".tasks_state.json", "webchat.log",
    "native_app.log", "chats.json", "projects.json", "app_prefs.json",
    "pc_profile.json", "hw_snapshot.json", "window_state.json",
    ".active_chat_id", ".instance.json", "customizations.json", "updater.log",
}
PROTECTED_TERMINAL_TOP = {
    "python", ".venv", "engine-poly", "engine-poly-cuda12",
    "cuda13_libs", "cuda12_libs",
}
ALLOWED_DELETE_PREFIXES = (
    "chat_ui/", "terminal/serve/", "terminal/strata_control/",
    "terminal/strata_cli/", "terminal/data/", "terminal/tools/", "packs/",
)


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
        if not h:
            return False
        res = ctypes.windll.kernel32.WaitForSingleObject(h, 0)
        ctypes.windll.kernel32.CloseHandle(h)
        return res == 0x00000102  # WAIT_TIMEOUT
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def is_protected_rel(rel_posix: str) -> bool:
    parts = [p for p in rel_posix.split("/") if p]
    if not parts:
        return True
    top = parts[0].lower()
    if top in PROTECTED_TOP:
        return True
    if top == "chat_ui" and len(parts) >= 2 and parts[1].lower() in PROTECTED_CHAT_UI:
        return True
    if top == "terminal" and len(parts) >= 2:
        p1 = parts[1].lower()
        if p1 in PROTECTED_TERMINAL_TOP or p1.endswith(".tool-media"):
            return True
        if len(parts) == 2 and p1.startswith("strata-") and p1.endswith(".json"):
            return True
    return False


def copy_with_retry(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".upd_tmp")
    last_err = None
    for attempt in range(8):
        try:
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
            return
        except OSError as exc:
            last_err = exc
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            time.sleep(0.35 * (attempt + 1))
    raise RuntimeError(f"Failed to replace {dst}: {last_err}")


def main() -> int:
    if len(sys.argv) < 5:
        return 2
    wait_pid = int(sys.argv[1])
    install_dir = Path(sys.argv[2]).resolve()
    stage_dir = Path(sys.argv[3]).resolve()
    updates_root = Path(sys.argv[4]).resolve()
    relaunch = len(sys.argv) < 6 or sys.argv[5] != "--no-relaunch"

    log_fp = install_dir / "chat_ui" / "updater.log"

    def wlog(msg: str) -> None:
        try:
            with log_fp.open("a", encoding="utf-8") as fp:
                fp.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
        except OSError:
            pass

    wlog(f"Helper started: wait_pid={wait_pid} install={install_dir} stage={stage_dir}")
    deadline = time.time() + 18.0
    while wait_pid > 0 and time.time() < deadline and is_pid_alive(wait_pid):
        time.sleep(0.25)
    time.sleep(0.4)

    try:
        old_manifest_fp = install_dir / "app_manifest.json"
        new_manifest_fp = stage_dir / "app_manifest.json"
        old_files = set()
        new_files = set()
        if old_manifest_fp.is_file():
            try:
                old_files = set(json.loads(old_manifest_fp.read_text(encoding="utf-8")).get("files") or [])
            except Exception:
                old_files = set()
        if new_manifest_fp.is_file():
            try:
                new_files = set(json.loads(new_manifest_fp.read_text(encoding="utf-8")).get("files") or [])
            except Exception:
                new_files = set()

        copied = 0
        for fp in stage_dir.rglob("*"):
            if not fp.is_file():
                continue
            rel = fp.relative_to(stage_dir)
            rel_posix = rel.as_posix()
            if is_protected_rel(rel_posix):
                continue
            dst = (install_dir / rel).resolve()
            dst.relative_to(install_dir)
            copy_with_retry(fp, dst)
            copied += 1

        removed = 0
        if old_files and new_files:
            for stale in sorted(old_files - new_files):
                stale_norm = stale.replace("\\", "/").lstrip("/")
                if not stale_norm.startswith(ALLOWED_DELETE_PREFIXES):
                    continue
                if is_protected_rel(stale_norm):
                    continue
                target = (install_dir / stale_norm).resolve()
                try:
                    target.relative_to(install_dir)
                except ValueError:
                    continue
                if target.is_file():
                    try:
                        target.unlink()
                        removed += 1
                    except OSError:
                        pass

        wlog(f"Update applied cleanly: copied={copied} removed_stale={removed}")
        shutil.rmtree(updates_root, ignore_errors=True)
    except Exception as exc:
        wlog(f"UPDATE_APPLY_ERROR: {exc}")
        return 1

    if relaunch:
        exe = install_dir / "PolyStudio.exe"
        bat = install_dir / "start_qwen4_native_app.bat"
        flags = 0x00000200 | 0x00000008  # CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
        try:
            if exe.is_file():
                subprocess.Popen([str(exe)], cwd=str(install_dir), creationflags=flags)
                wlog(f"Relaunched {exe}")
            elif bat.is_file():
                subprocess.Popen(["cmd.exe", "/c", str(bat)], cwd=str(install_dir), creationflags=flags)
                wlog(f"Relaunched {bat}")
        except Exception as exc:
            wlog(f"RELAUNCH_ERROR: {exc}")

    try:
        Path(__file__).unlink(missing_ok=True)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


class UpdateManager:
    """Thread-safe hybrid GitHub Releases updater for PolyStudio."""

    def __init__(
        self,
        install_root: Path | None = None,
        updates_dir: Path | None = None,
        prefs_file: Path | None = None,
        api_url: str | None = None,
        log_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.install_root = (install_root or POLY_ROOT).resolve()
        self.app_version_file = self.install_root / "app_version.json"
        self.updates_dir = (updates_dir or (self.install_root / "chats" / "_updates")).resolve()
        self.prefs_file = (prefs_file or (self.install_root / "chats" / "updater_prefs.json")).resolve()
        self._custom_api_url = api_url
        self._log_fn = log_fn

        self._lock = threading.Lock()
        self._prefs = self._load_prefs()
        self._state: dict[str, Any] = {
            "status": "idle",  # idle | checking | up_to_date | available | downloading | ready | applying | error
            "latest_version": "",
            "tag_name": "",
            "kind": "",  # "app_zip" | "setup_exe"
            "asset_name": "",
            "asset_url": "",
            "asset_sha256": "",
            "size_bytes": 0,
            "downloaded_bytes": 0,
            "progress_pct": 0,
            "release_notes": "",
            "release_url": DEFAULT_RELEASES_PAGE,
            "published_at": "",
            "staged_path": "",
            "error": "",
            "last_checked_at": 0.0,
        }
        self._bg_started = False
        self._cleanup_obsolete_staged()
        self._restore_cached_ready()

    def _log(self, msg: str) -> None:
        if callable(self._log_fn):
            try:
                self._log_fn(msg)
            except Exception:
                pass

    def _api_url(self) -> str:
        env_url = os.environ.get("POLYSTUDIO_UPDATE_API_URL", "").strip()
        if env_url:
            return env_url
        if self._custom_api_url:
            return self._custom_api_url
        return DEFAULT_RELEASES_API

    def _allow_loopback(self) -> bool:
        return bool(self._custom_api_url or os.environ.get("POLYSTUDIO_UPDATE_API_URL", "").strip())

    def is_dev_repo(self) -> bool:
        return (self.install_root / ".git").exists()

    def read_local_version_meta(self) -> dict[str, Any]:
        default = {
            "app": "PolyStudio",
            "version": "1.0.0",
            "engine_version": "",
            "runtime_version": "",
        }
        try:
            if self.app_version_file.is_file():
                d = json.loads(self.app_version_file.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    default.update(d)
        except Exception:
            pass
        return default

    def _load_prefs(self) -> dict[str, Any]:
        prefs = {
            "auto_check": True,
            "auto_download_app_zip": True,
            "dismissed_version": "",
        }
        try:
            if self.prefs_file.is_file():
                d = json.loads(self.prefs_file.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    if "auto_check" in d:
                        prefs["auto_check"] = bool(d["auto_check"])
                    if "auto_download_app_zip" in d:
                        prefs["auto_download_app_zip"] = bool(d["auto_download_app_zip"])
                    if "dismissed_version" in d:
                        prefs["dismissed_version"] = str(d["dismissed_version"] or "").strip()
        except Exception:
            pass
        return prefs

    def _save_prefs(self) -> None:
        try:
            self.prefs_file.parent.mkdir(parents=True, exist_ok=True)
            self.prefs_file.write_text(json.dumps(self._prefs, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def update_prefs(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "auto_check" in patch:
                self._prefs["auto_check"] = bool(patch["auto_check"])
            if "auto_download_app_zip" in patch:
                self._prefs["auto_download_app_zip"] = bool(patch["auto_download_app_zip"])
            if "dismissed_version" in patch:
                self._prefs["dismissed_version"] = str(patch["dismissed_version"] or "").strip()
            self._save_prefs()
        return self.get_status()

    def _cleanup_obsolete_staged(self) -> None:
        """Delete already-installed or stale update caches to keep SSD clean."""
        if not self.updates_dir.is_dir():
            return
        cur_ver = str(self.read_local_version_meta().get("version") or "0.0.0")
        for child in list(self.updates_dir.iterdir()):
            if not child.is_dir():
                continue
            ready_fp = child / "ready.json"
            if ready_fp.is_file():
                try:
                    rmeta = json.loads(ready_fp.read_text(encoding="utf-8"))
                    v = str(rmeta.get("version") or "")
                    if v and is_newer_version(v, cur_ver):
                        continue
                except Exception:
                    pass
            shutil.rmtree(child, ignore_errors=True)
        try:
            if self.updates_dir.is_dir() and not any(self.updates_dir.iterdir()):
                self.updates_dir.rmdir()
        except OSError:
            pass

    def _restore_cached_ready(self) -> None:
        """If a verified update for a newer version is already staged on disk, restore 'ready' state."""
        if not self.updates_dir.is_dir():
            return
        cur_ver = str(self.read_local_version_meta().get("version") or "0.0.0")
        upd_root_res = self.updates_dir.resolve()
        best: dict[str, Any] | None = None
        for child in self.updates_dir.iterdir():
            ready_fp = child / "ready.json"
            if not ready_fp.is_file():
                continue
            try:
                rmeta = json.loads(ready_fp.read_text(encoding="utf-8"))
                ver = str(rmeta.get("version") or "")
                raw_staged = str(rmeta.get("staged_path") or "")
                if not ver or not raw_staged or not is_newer_version(ver, cur_ver):
                    continue
                staged = Path(raw_staged).resolve()
                staged.relative_to(upd_root_res)
                if not staged.exists():
                    continue
                if best is None or is_newer_version(ver, best["version"]):
                    best = rmeta
            except Exception:
                continue
        if best is not None:
            self._state.update(
                status="ready",
                latest_version=str(best.get("version") or ""),
                tag_name=str(best.get("tag_name") or ""),
                kind=str(best.get("kind") or "app_zip"),
                asset_name=str(best.get("asset_name") or ""),
                asset_sha256=str(best.get("asset_sha256") or ""),
                size_bytes=int(best.get("size_bytes") or 0),
                downloaded_bytes=int(best.get("size_bytes") or 0),
                progress_pct=100,
                release_notes=str(best.get("release_notes") or ""),
                release_url=_safe_release_url(str(best.get("release_url") or DEFAULT_RELEASES_PAGE)),
                published_at=str(best.get("published_at") or ""),
                staged_path=str(Path(str(best.get("staged_path") or "")).resolve()),
                error="",
            )

    def get_status(self) -> dict[str, Any]:
        local = self.read_local_version_meta()
        with self._lock:
            st = dict(self._state)
            prefs = dict(self._prefs)
        st["ok"] = True
        st["current_version"] = str(local.get("version") or "1.0.0")
        st["engine_version"] = str(local.get("engine_version") or "")
        st["runtime_version"] = str(local.get("runtime_version") or "")
        st["auto_check"] = bool(prefs["auto_check"])
        st["auto_download_app_zip"] = bool(prefs["auto_download_app_zip"])
        st["dismissed_version"] = str(prefs["dismissed_version"] or "")
        st["is_dev_repo"] = self.is_dev_repo()
        st["repo"] = GITHUB_REPO
        return st

    def _http_get_bytes(self, url: str, timeout: float = 12.0, max_bytes: int = 2 * 1024 * 1024) -> bytes:
        if not _is_url_allowed(url, allow_loopback=self._allow_loopback()):
            raise ValueError(f"Blocked untrusted update URL: {url}")
        local_ver = str(self.read_local_version_meta().get("version") or "1.0.0")
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": f"PolyStudio/{local_ver}",
                "Accept": "application/vnd.github+json, application/json;q=0.9, */*;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_url = resp.geturl()
            if final_url and not _is_url_allowed(final_url, allow_loopback=self._allow_loopback()):
                raise ValueError(f"Blocked untrusted redirect target: {final_url}")
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError("Metadata response exceeded safety limit")
            return data

    def check_for_updates(self, *, manual: bool = False, auto_download: bool = True) -> dict[str, Any]:
        """Synchronously check GitHub Releases for a newer PolyStudio release."""
        with self._lock:
            if self._state["status"] in ("downloading", "applying"):
                return self.get_status()
            prev_status = self._state["status"]
            prev_ready_ver = self._state["latest_version"] if prev_status == "ready" else ""
            self._state["status"] = "checking"
            self._state["error"] = ""

        local = self.read_local_version_meta()
        cur_ver = str(local.get("version") or "1.0.0")
        cur_eng = str(local.get("engine_version") or "")
        cur_eng12 = str(local.get("cuda12_engine_version") or "")
        cur_rt = str(local.get("runtime_version") or "")

        try:
            raw = self._http_get_bytes(self._api_url(), timeout=12.0)
            rel = json.loads(raw.decode("utf-8", "replace"))
            if not isinstance(rel, dict):
                raise ValueError("Unexpected GitHub release payload")
            if rel.get("draft") or rel.get("prerelease"):
                with self._lock:
                    self._state.update(status="up_to_date", last_checked_at=time.time(), error="")
                return self.get_status()

            tag = str(rel.get("tag_name") or "").strip()
            latest_ver = re.sub(r"^(?:polystudio[-_])?v?", "", tag, flags=re.I).strip() or tag
            rel_url = _safe_release_url(str(rel.get("html_url") or DEFAULT_RELEASES_PAGE))
            rel_notes = str(rel.get("body") or "")[:12000]
            published_at = str(rel.get("published_at") or "")

            if not latest_ver or not is_newer_version(latest_ver, cur_ver):
                with self._lock:
                    self._state.update(
                        status="up_to_date",
                        latest_version=latest_ver or cur_ver,
                        tag_name=tag,
                        release_url=rel_url,
                        published_at=published_at,
                        last_checked_at=time.time(),
                        error="",
                    )
                return self.get_status()

            # Already staged and verified for this exact latest_ver?
            if prev_status == "ready" and prev_ready_ver == latest_ver:
                with self._lock:
                    self._state.update(status="ready", last_checked_at=time.time(), error="")
                return self.get_status()

            assets = [a for a in (rel.get("assets") or []) if isinstance(a, dict)]
            by_name = {str(a.get("name") or "").lower(): a for a in assets}

            manifest: dict[str, Any] = {}
            man_asset = by_name.get("release-manifest.json")
            if man_asset and man_asset.get("browser_download_url"):
                try:
                    mraw = self._http_get_bytes(str(man_asset["browser_download_url"]), timeout=12.0, max_bytes=256 * 1024)
                    parsed_m = json.loads(mraw.decode("utf-8", "replace"))
                    if isinstance(parsed_m, dict):
                        manifest = parsed_m
                except Exception as exc:
                    self._log(f"UPDATER manifest fetch warn: {exc}")

            sums: dict[str, str] = {}
            sums_asset = by_name.get("sha256sums.txt")
            if sums_asset and sums_asset.get("browser_download_url"):
                try:
                    sraw = self._http_get_bytes(str(sums_asset["browser_download_url"]), timeout=12.0, max_bytes=128 * 1024)
                    sums = _parse_sha256sums(sraw.decode("utf-8", "replace"))
                except Exception as exc:
                    self._log(f"UPDATER sha256sums fetch warn: {exc}")

            def _asset_sha(asset_obj: dict[str, Any], manifest_entry: dict[str, Any] | None) -> str:
                if isinstance(manifest_entry, dict) and re.fullmatch(r"[0-9a-fA-F]{64}", str(manifest_entry.get("sha256") or "")):
                    return str(manifest_entry["sha256"]).lower()
                nm = str(asset_obj.get("name") or "").lower()
                if nm in sums:
                    return sums[nm]
                # GitHub Releases API since 2025 also returns asset.digest = "sha256:..."
                dig = str(asset_obj.get("digest") or "")
                if dig.lower().startswith("sha256:") and len(dig) == 71:
                    return dig[7:].lower()
                return ""

            # Choose fast app_zip if engine_version & runtime_version are unchanged
            app_zip_asset = by_name.get("polystudio-app.zip")
            setup_asset = by_name.get("polystudio-setup.exe")
            if not setup_asset:
                setup_asset = next((a for a in assets if str(a.get("name") or "").lower().endswith(".exe")), None)

            m_eng = str(manifest.get("engine_version") or "")
            m_eng12 = str(manifest.get("cuda12_engine_version") or "")
            m_rt = str(manifest.get("runtime_version") or "")
            cuda12_ok = (not cur_eng12 or not m_eng12 or m_eng12 == cur_eng12)
            compat_for_delta = bool(
                app_zip_asset
                and manifest
                and m_eng
                and m_rt
                and m_eng == cur_eng
                and m_rt == cur_rt
                and cuda12_ok
            )

            chosen_kind = ""
            chosen_asset: dict[str, Any] | None = None
            chosen_sha = ""

            if compat_for_delta and app_zip_asset:
                sha = _asset_sha(app_zip_asset, manifest.get("app_zip"))
                if sha:
                    chosen_kind = "app_zip"
                    chosen_asset = app_zip_asset
                    chosen_sha = sha

            if not chosen_asset and setup_asset:
                sha = _asset_sha(setup_asset, manifest.get("setup_exe"))
                if sha:
                    chosen_kind = "setup_exe"
                    chosen_asset = setup_asset
                    chosen_sha = sha

            if not chosen_asset or not chosen_asset.get("browser_download_url"):
                with self._lock:
                    self._state.update(
                        status="available",
                        latest_version=latest_ver,
                        tag_name=tag,
                        kind="manual",
                        asset_name="",
                        asset_url="",
                        asset_sha256="",
                        size_bytes=0,
                        release_notes=rel_notes,
                        release_url=rel_url,
                        published_at=published_at,
                        last_checked_at=time.time(),
                        error="",
                    )
                return self.get_status()

            size_b = int(chosen_asset.get("size") or 0)
            with self._lock:
                self._state.update(
                    status="available",
                    latest_version=latest_ver,
                    tag_name=tag,
                    kind=chosen_kind,
                    asset_name=str(chosen_asset.get("name") or ""),
                    asset_url=str(chosen_asset.get("browser_download_url") or ""),
                    asset_sha256=chosen_sha,
                    size_bytes=size_b,
                    downloaded_bytes=0,
                    progress_pct=0,
                    release_notes=rel_notes,
                    release_url=rel_url,
                    published_at=published_at,
                    staged_path="",
                    last_checked_at=time.time(),
                    error="",
                )
                should_auto_dl = (
                    auto_download
                    and self._prefs.get("auto_download_app_zip", True)
                    and chosen_kind == "app_zip"
                    and bool(chosen_sha)
                    and (size_b == 0 or size_b <= MAX_AUTO_APP_ZIP_BYTES)
                )

            self._log(f"UPDATER found v{latest_ver} kind={chosen_kind} size={size_b} auto_dl={should_auto_dl}")
            if should_auto_dl:
                self.start_download_async()
            return self.get_status()

        except Exception as exc:
            self._log(f"UPDATER check failed (manual={manual}): {exc}")
            with self._lock:
                if prev_status == "ready":
                    self._state["status"] = "ready"
                elif manual:
                    self._state["status"] = "error"
                    self._state["error"] = str(exc)
                else:
                    # Silent failure in background offline mode
                    self._state["status"] = "idle"
                    self._state["error"] = ""
                self._state["last_checked_at"] = time.time()
            return self.get_status()

    def start_download_async(self) -> dict[str, Any]:
        with self._lock:
            if self._state["status"] in ("downloading", "ready", "applying"):
                return self.get_status()
            if not self._state.get("asset_url"):
                return self.get_status()
            self._state["status"] = "downloading"
            self._state["downloaded_bytes"] = 0
            self._state["progress_pct"] = 0
            self._state["error"] = ""
        t = threading.Thread(target=self._download_worker, name="polystudio-updater-dl", daemon=True)
        t.start()
        return self.get_status()

    def _download_worker(self) -> None:
        with self._lock:
            ver = self._state["latest_version"]
            tag = self._state["tag_name"]
            kind = self._state["kind"]
            asset_name = self._state["asset_name"] or ("PolyStudio-App.zip" if kind == "app_zip" else "PolyStudio-Setup.exe")
            url = self._state["asset_url"]
            expected_sha = self._state["asset_sha256"]
            expected_size = int(self._state["size_bytes"] or 0)
            rel_notes = self._state["release_notes"]
            rel_url = self._state["release_url"]
            published_at = self._state["published_at"]

        safe_ver = re.sub(r"[^A-Za-z0-9._-]+", "_", ver or "latest")
        fallback_name = "PolyStudio-App.zip" if kind == "app_zip" else "PolyStudio-Setup.exe"
        safe_asset = _safe_asset_name(asset_name, fallback_name)
        ver_dir = (self.updates_dir / f"v{safe_ver}").resolve()
        ver_dir.relative_to(self.updates_dir.resolve())
        dl_tmp = (ver_dir / (safe_asset + ".part")).resolve()
        dl_final = (ver_dir / safe_asset).resolve()
        dl_tmp.relative_to(ver_dir)
        dl_final.relative_to(ver_dir)
        max_dl_bytes = MAX_AUTO_APP_ZIP_BYTES if kind == "app_zip" else MAX_SETUP_EXE_BYTES

        try:
            if not _is_url_allowed(url, allow_loopback=self._allow_loopback()):
                raise ValueError(f"Blocked untrusted download URL: {url}")
            if not expected_sha or not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
                raise ValueError("Missing SHA-256 checksum in release metadata; refusing unverified download")

            ver_dir.mkdir(parents=True, exist_ok=True)
            local_ver = str(self.read_local_version_meta().get("version") or "1.0.0")
            req = urllib.request.Request(url, headers={"User-Agent": f"PolyStudio/{local_ver}"})
            with urllib.request.urlopen(req, timeout=45.0) as resp:
                final_url = resp.geturl()
                if final_url and not _is_url_allowed(final_url, allow_loopback=self._allow_loopback()):
                    raise ValueError(f"Blocked untrusted download redirect: {final_url}")
                total = int(resp.headers.get("Content-Length") or expected_size or 0)
                if total > max_dl_bytes:
                    raise ValueError(f"Update download exceeded safety size limit ({total} > {max_dl_bytes})")
                h = hashlib.sha256()
                got = 0
                with dl_tmp.open("wb") as out_fp:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        got += len(chunk)
                        if got > max_dl_bytes:
                            raise ValueError(f"Update stream exceeded safety size limit ({max_dl_bytes} bytes)")
                        out_fp.write(chunk)
                        h.update(chunk)
                        pct = int(min(99, round((got / total) * 100))) if total > 0 else 0
                        with self._lock:
                            self._state["downloaded_bytes"] = got
                            if total > 0:
                                self._state["size_bytes"] = total
                            self._state["progress_pct"] = pct

            actual_sha = h.hexdigest().lower()
            if actual_sha != expected_sha:
                dl_tmp.unlink(missing_ok=True)
                raise ValueError(f"SHA-256 mismatch for {safe_asset} (expected {expected_sha[:12]}…, got {actual_sha[:12]}…)")

            os.replace(dl_tmp, dl_final)

            if kind == "app_zip":
                stage_dir = ver_dir / "staged_app"
                _safe_extract_zip(dl_final, stage_dir)
                # Validate critical entrypoints exist in staged archive
                if not (stage_dir / "app_version.json").is_file() or not (stage_dir / "chat_ui" / "index.html").is_file():
                    shutil.rmtree(stage_dir, ignore_errors=True)
                    raise ValueError("Downloaded app archive is missing required PolyStudio files")
                # Remove zip after clean extraction to save SSD space
                dl_final.unlink(missing_ok=True)
                staged_path = str(stage_dir.resolve())
            else:
                staged_path = str(dl_final.resolve())

            ready_meta = {
                "version": ver,
                "tag_name": tag,
                "kind": kind,
                "asset_name": safe_asset,
                "asset_sha256": expected_sha,
                "size_bytes": got,
                "release_notes": rel_notes,
                "release_url": _safe_release_url(rel_url),
                "published_at": published_at,
                "staged_path": staged_path,
                "verified_at": time.time(),
            }
            (ver_dir / "ready.json").write_text(json.dumps(ready_meta, ensure_ascii=False, indent=2), encoding="utf-8")

            with self._lock:
                self._state.update(
                    status="ready",
                    downloaded_bytes=got,
                    size_bytes=got,
                    progress_pct=100,
                    staged_path=staged_path,
                    error="",
                )
            self._log(f"UPDATER ready v{ver} ({kind}, {got} B, sha256 verified)")
        except Exception as exc:
            self._log(f"UPDATER download error: {exc}")
            try:
                dl_tmp.unlink(missing_ok=True)
            except OSError:
                pass
            with self._lock:
                self._state.update(status="error", error=str(exc), progress_pct=0)

    def apply_update(
        self,
        *,
        stop_engine_fn: Callable[[], Any] | None = None,
        close_window_fn: Callable[[], Any] | None = None,
        allow_dev_override: bool = False,
        relaunch: bool = True,
    ) -> dict[str, Any]:
        """Apply a verified 'ready' update and restart PolyStudio."""
        if self.is_dev_repo() and not allow_dev_override:
            return {
                "ok": False,
                "error": "dev_repo_protected",
                "message": "Auto-update apply is disabled inside a git development repository.",
            }

        with self._lock:
            if self._state["status"] != "ready":
                return {"ok": False, "error": f"Update is not ready (status={self._state['status']})"}
            kind = self._state["kind"]
            staged_path = Path(self._state["staged_path"]).resolve()
            expected_sha = str(self._state.get("asset_sha256") or "").lower()
            ver = self._state["latest_version"]
            try:
                staged_path.relative_to(self.updates_dir.resolve())
            except ValueError:
                self._state["status"] = "available"
                return {"ok": False, "error": "Staged update path escapes updates directory; refusing to apply."}
            if not staged_path.exists():
                self._state["status"] = "available"
                return {"ok": False, "error": "Staged update files are missing; please download again."}
            if kind == "setup_exe":
                if not staged_path.is_file() or not expected_sha or _sha256_file(staged_path) != expected_sha:
                    self._state["status"] = "available"
                    return {"ok": False, "error": "Staged installer failed SHA-256 re-verification; please download again."}
            self._state["status"] = "applying"

        # Stop inference engine gracefully before replacing files
        if callable(stop_engine_fn):
            try:
                stop_engine_fn()
            except Exception as exc:
                self._log(f"UPDATER stop_engine warn: {exc}")

        cur_pid = os.getpid()
        detach_flags = 0
        if os.name == "nt":
            detach_flags = 0x00000200 | 0x00000008 | _no_window_flags()  # CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | NO_WINDOW

        try:
            if kind == "app_zip":
                fd, helper_name = tempfile.mkstemp(prefix="polystudio_apply_update_", suffix=".py")
                helper_fp = Path(helper_name)
                with os.fdopen(fd, "w", encoding="utf-8") as hfp:
                    hfp.write(_build_apply_helper_script())
                py_exe = Path(sys.executable)
                pyw = py_exe.with_name("pythonw.exe")
                runner = str(pyw if (os.name == "nt" and pyw.is_file()) else py_exe)
                cmd = [runner, str(helper_fp), str(cur_pid), str(self.install_root), str(staged_path), str(self.updates_dir)]
                if not relaunch:
                    cmd.append("--no-relaunch")
                subprocess.Popen(cmd, cwd=tempfile.gettempdir(), creationflags=detach_flags)
            elif kind == "setup_exe":
                cmd = [
                    str(staged_path),
                    "/SILENT",
                    "/SUPPRESSMSGBOXES",
                    "/NORESTART",
                    "/CLOSEAPPLICATIONS",
                    f"/DIR={self.install_root}",
                    "/AUTOLAUNCH",
                ]
                subprocess.Popen(cmd, cwd=str(staged_path.parent), creationflags=detach_flags)
            else:
                raise ValueError(f"Unsupported update kind: {kind}")

            self._log(f"UPDATER launched applier for v{ver} ({kind})")
        except Exception as exc:
            with self._lock:
                self._state["status"] = "error"
                self._state["error"] = str(exc)
            return {"ok": False, "error": str(exc)}

        if callable(close_window_fn):
            def _delayed_close() -> None:
                time.sleep(0.35)
                try:
                    close_window_fn()
                except Exception:
                    pass
            threading.Thread(target=_delayed_close, daemon=True).start()

        return {"ok": True, "restarting": True, "version": ver, "kind": kind}

    def start_background_checker(self) -> None:
        """Start daemon thread that quietly checks GitHub Releases on startup and every 4h."""
        with self._lock:
            if self._bg_started:
                return
            self._bg_started = True

        def _loop() -> None:
            time.sleep(AUTO_CHECK_INITIAL_DELAY_S)
            while True:
                try:
                    with self._lock:
                        auto_on = bool(self._prefs.get("auto_check", True))
                    if auto_on:
                        self.check_for_updates(manual=False, auto_download=True)
                except Exception as exc:
                    self._log(f"UPDATER bg loop warn: {exc}")
                time.sleep(AUTO_CHECK_INTERVAL_S)

        threading.Thread(target=_loop, name="polystudio-updater-bg", daemon=True).start()


_DEFAULT_UPDATER: UpdateManager | None = None
_UPDATER_INIT_LOCK = threading.Lock()


def get_updater(log_fn: Callable[[str], None] | None = None) -> UpdateManager:
    global _DEFAULT_UPDATER
    with _UPDATER_INIT_LOCK:
        if _DEFAULT_UPDATER is None:
            _DEFAULT_UPDATER = UpdateManager(log_fn=log_fn)
        return _DEFAULT_UPDATER
