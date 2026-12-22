/* PolyStudio App – Hybrid Auto-Updater UI (Antigravity-style sidebar pill + state store) */
"use strict";

(function () {
  let state = {
    ok: true,
    status: "idle",
    current_version: "",
    latest_version: "",
    engine_version: "",
    runtime_version: "",
    kind: "",
    asset_name: "",
    size_bytes: 0,
    downloaded_bytes: 0,
    progress_pct: 0,
    release_notes: "",
    release_url: "https://github.com/AssassinRuss/PolyStudio/releases",
    published_at: "",
    error: "",
    auto_check: true,
    auto_download_app_zip: true,
    is_dev_repo: false,
    last_checked_at: 0,
  };

  let hostApi = {};
  let pollTimer = null;
  const listeners = new Set();

  function _t(key, vars) {
    if (window.PolyI18n && typeof window.PolyI18n.t === "function") {
      return window.PolyI18n.t(key, vars);
    }
    return key;
  }

  function _fmtBytes(bytes) {
    const n = Number(bytes) || 0;
    const ru = !(window.PolyI18n && window.PolyI18n.getLang() === "en");
    if (n <= 0) return "0 B";
    if (n < 1024) return `${n} ${ru ? "Б" : "B"}`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} ${ru ? "КБ" : "KB"}`;
    if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} ${ru ? "МБ" : "MB"}`;
    return `${(n / (1024 * 1024 * 1024)).toFixed(2)} ${ru ? "ГБ" : "GB"}`;
  }

  function _notify() {
    renderSidebarPill();
    listeners.forEach((fn) => {
      try { fn(state); } catch {}
    });
  }

  function _scheduleNextPoll() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    const fast = state.status === "downloading" || state.status === "checking" || state.status === "applying";
    const delayMs = fast ? 500 : 60000;
    pollTimer = setTimeout(() => {
      refresh({ silent: true });
    }, delayMs);
  }

  function renderSidebarPill() {
    const wrap = document.getElementById("sb-update-wrap");
    const btn = document.getElementById("sb-update-btn");
    const lbl = document.getElementById("sb-update-lbl");
    const arrow = document.getElementById("sb-update-arrow");
    if (!wrap || !btn || !lbl || !arrow) return;

    const st = state.status || "idle";
    const ver = state.latest_version || "";

    btn.classList.remove("is-ready", "is-available", "is-downloading", "is-applying");
    btn.style.removeProperty("--upd-pct");

    if (st === "ready" && ver) {
      wrap.hidden = false;
      btn.disabled = false;
      btn.classList.add("is-ready");
      lbl.textContent = _t("upd.pillReady");
      arrow.textContent = "→";
      arrow.hidden = false;
      btn.title = _t("upd.pillReadyTitle", { ver });
    } else if (st === "available" && ver) {
      wrap.hidden = false;
      btn.disabled = false;
      btn.classList.add("is-available");
      lbl.textContent = _t("upd.pillAvailable", { ver });
      arrow.textContent = "↓";
      arrow.hidden = false;
      btn.title = _t("upd.pillAvailTitle", { ver });
    } else if (st === "downloading" && ver) {
      const pct = Math.max(0, Math.min(100, Number(state.progress_pct) || 0));
      wrap.hidden = false;
      btn.disabled = false;
      btn.classList.add("is-downloading");
      btn.style.setProperty("--upd-pct", `${pct}%`);
      lbl.textContent = _t("upd.pillDownloading", { ver, pct });
      arrow.textContent = "";
      arrow.hidden = true;
      btn.title = _t("upd.statusDownloading", {
        ver,
        pct,
        got: _fmtBytes(state.downloaded_bytes),
        total: _fmtBytes(state.size_bytes),
      });
    } else if (st === "applying") {
      wrap.hidden = false;
      btn.disabled = true;
      btn.classList.add("is-applying");
      lbl.textContent = _t("upd.pillApplying");
      arrow.textContent = "";
      arrow.hidden = true;
      btn.title = _t("upd.statusApplying");
    } else {
      wrap.hidden = true;
    }
  }

  async function refresh(opts = {}) {
    try {
      const r = await fetch("/local-update/status", { cache: "no-store" });
      if (!r.ok) return state;
      const j = await r.json();
      if (j && typeof j === "object") {
        state = { ...state, ...j };
        _notify();
      }
    } catch {
      if (!opts.silent && hostApi.toast) {
        hostApi.toast(_t("upd.checkErrToast", { err: "network" }), "err");
      }
    } finally {
      _scheduleNextPoll();
    }
    return state;
  }

  async function checkNow({ showToast = true } = {}) {
    state = { ...state, status: "checking", error: "" };
    _notify();
    try {
      const r = await fetch("/local-update/check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const j = await r.json().catch(() => null);
      if (j && typeof j === "object") {
        state = { ...state, ...j };
        _notify();
        if (showToast && hostApi.toast) {
          if (state.status === "up_to_date") {
            hostApi.toast(_t("upd.upToDateToast", { ver: state.current_version || "1.1.0" }), "ok");
          } else if (state.status === "error" && state.error) {
            hostApi.toast(_t("upd.checkErrToast", { err: state.error }), "err");
          }
        }
      }
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      state = { ...state, status: "error", error: msg };
      _notify();
      if (showToast && hostApi.toast) {
        hostApi.toast(_t("upd.checkErrToast", { err: msg }), "err");
      }
    } finally {
      _scheduleNextPoll();
    }
    return state;
  }

  function _isSafeGithubUrl(url) {
    return typeof url === "string" && /^https:\/\/github\.com\//i.test(url.trim());
  }

  async function downloadNow() {
    if (state.kind === "manual" && _isSafeGithubUrl(state.release_url)) {
      window.open(state.release_url, "_blank", "noopener");
      return state;
    }
    try {
      const r = await fetch("/local-update/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const j = await r.json().catch(() => null);
      if (j && typeof j === "object") {
        state = { ...state, ...j };
        _notify();
      }
    } catch (err) {
      if (hostApi.toast) hostApi.toast(_t("upd.checkErrToast", { err: err.message || String(err) }), "err");
    } finally {
      _scheduleNextPoll();
    }
    return state;
  }

  async function applyNow() {
    if (typeof hostApi.isBusy === "function" && hostApi.isBusy()) {
      if (hostApi.toast) hostApi.toast(_t("upd.busyToast"), "err");
      return { ok: false, error: "busy" };
    }
    try {
      const r = await fetch("/local-update/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const j = await r.json().catch(() => ({ ok: false, error: `HTTP ${r.status}` }));
      if (!r.ok || !j.ok) {
        if (j && j.error === "dev_repo_protected") {
          if (hostApi.toast) hostApi.toast(_t("upd.devRepoToast"), "err");
          if (window.PolySettingsUI && typeof window.PolySettingsUI.open === "function") {
            window.PolySettingsUI.open("updates");
          }
        } else {
          if (hostApi.toast) {
            hostApi.toast(_t("upd.checkErrToast", { err: (j && (j.message || j.error)) || `HTTP ${r.status}` }), "err");
          }
          refresh({ silent: true });
        }
        return j;
      }
      state = { ...state, status: "applying" };
      _notify();
      if (hostApi.toast) hostApi.toast(_t("upd.statusApplying"), "ok");
      return j;
    } catch (err) {
      if (hostApi.toast) hostApi.toast(_t("upd.checkErrToast", { err: err.message || String(err) }), "err");
      return { ok: false, error: String(err) };
    }
  }

  async function setPrefs(patch) {
    try {
      const r = await fetch("/local-update/prefs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch || {}),
      });
      const j = await r.json().catch(() => null);
      if (j && typeof j === "object") {
        state = { ...state, ...j };
        _notify();
      }
    } catch {}
    return state;
  }

  function handlePillClick() {
    const st = state.status;
    if (st === "ready") {
      applyNow();
      return;
    }
    if (st === "available") {
      if (state.kind === "app_zip") {
        downloadNow();
      } else if (window.PolySettingsUI && typeof window.PolySettingsUI.open === "function") {
        window.PolySettingsUI.open("updates");
      } else if (_isSafeGithubUrl(state.release_url)) {
        window.open(state.release_url, "_blank", "noopener");
      }
      return;
    }
    if (st === "downloading") {
      if (window.PolySettingsUI && typeof window.PolySettingsUI.open === "function") {
        window.PolySettingsUI.open("updates");
      }
    }
  }

  function init(api) {
    hostApi = api || {};
    const btn = document.getElementById("sb-update-btn");
    if (btn && !btn.dataset.boundUpdater) {
      btn.dataset.boundUpdater = "1";
      btn.addEventListener("click", handlePillClick);
    }
    renderSidebarPill();
    refresh({ silent: true });
    // Pick up the result of the 6s startup background check promptly
    setTimeout(() => refresh({ silent: true }), 9000);
  }

  function onChange(fn) {
    if (typeof fn === "function") listeners.add(fn);
    return () => listeners.delete(fn);
  }

  window.PolyUpdaterUI = {
    init,
    refresh,
    checkNow,
    downloadNow,
    applyNow,
    setPrefs,
    renderSidebarPill,
    fmtBytes: _fmtBytes,
    getState: () => ({ ...state }),
    hasBadge: () => state.status === "ready" || state.status === "available",
    onChange,
  };
})();
