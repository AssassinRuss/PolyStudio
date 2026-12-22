/* PolyStudio — YourPC Hardware Configurator & 2-Step Model Setup Wizard
 * Clean modular overlay + modal controller talking to /local-setup-state, /local-detect-pc,
 * /local-pick-file, /local-pick-folder, /local-validate-model, /local-preview-config, /local-apply-setup.
 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const FALLBACK_MODEL_CATALOG = [
    {
      id: "qwen4-35b-a3b",
      family_id: "qwen",
      family_label: "Qwen",
      generation_id: "qwen4",
      generation_label: "Qwen4",
      label: "Qwen4-35B-A3B",
      short_label: "Qwen4",
      arch: "qwen4exp",
      has_ngram: true,
      ngram_optional: false,
      has_vision: true,
      vision_optional: true,
      supported_kv: ["nvfp4", "q8_0", "fp16"],
      ctx_min: 65536,
      ctx_max: 1048576,
    },
  ];

  let hostApi = null;
  let setupState = null;
  let draftProfile = null;
  let draftModelId = "qwen4-35b-a3b";
  let draftVariantId = ""; // saved variant id OR "__new__"
  let draftCustomLabel = "";
  let draftModels = { model: "", ngram: "", mmproj: "" };
  let draftProbes = { model: null, ngram: null, mmproj: null };
  let draftModelsById = {};
  let draftProbesById = {};
  let draftModelSettingsById = {};
  let draftVariantsCache = {}; // variantKey -> { models, probes, settings, custom_label }
  let lastScanCandidates = []; // list of main model probes found in last folder scan for draftModelId
  let initialActiveCtx = { coding: 131072, blender3d: 131072 };
  let initialActiveCtxOverride = { coding: null, blender3d: null };
  let draftContextChoice = "keep"; // "keep" | "auto"
  let missingPromptCtx = null; // null | { brokenActive?: obj, fromChat?: bool, modelId?: str, variantId?: str }
  let lastPreview = null;
  let modalMode = null; // "wizard" | "pc" | "models" | null
  let wizardStep = 1;
  let previewTimer = null;
  let draftVramFree = { coding: null, blender3d: null };
  let draftContext = { coding: null, blender3d: null };
  let activeEngineMode = "coding";

  function showContextChoice() {
    return modalMode === "models" && !!(setupState && setupState.configured);
  }

  function getActiveModeKey() {
    return activeEngineMode === "blender3d" ? "blender3d" : "coding";
  }

  function getAllSavedVariants() {
    return (setupState && Array.isArray(setupState.variants)) ? setupState.variants : [];
  }

  function getVariantsForCoreModel(modelId) {
    const mid = modelId || draftModelId;
    return getAllSavedVariants().filter((v) => v && v.model_id === mid);
  }

  function getConfiguredVariantInfo(variantId, modelId) {
    const list = (setupState && Array.isArray(setupState.configured_variants)) ? setupState.configured_variants : [];
    if (variantId && variantId !== "__new__") {
      const exact = list.find((v) => v && v.id === variantId);
      if (exact) return exact;
    }
    const mid = modelId || draftModelId;
    return list.find((v) => v && v.model_id === mid && v.active) || list.find((v) => v && v.model_id === mid) || null;
  }

  function getConfiguredModelInfo(modelId) {
    return getConfiguredVariantInfo(draftVariantId, modelId);
  }

  function getDraftVariantCacheKey(modelId = draftModelId, variantId = draftVariantId) {
    return (variantId && variantId !== "__new__") ? variantId : `__new__:${modelId}`;
  }

  function clampCtxForSpec(val, spec) {
    const s = spec || getModelSpec();
    const lo = Number(s.ctx_min) || 65536;
    const hi = Number(s.ctx_max) || 262144;
    const aligned = Math.round((Number(val) || lo) / 1024) * 1024;
    return Math.max(lo, Math.min(hi, aligned));
  }

  function getClampedKeepContext(spec) {
    const s = spec || getModelSpec();
    const savedCfg = getConfiguredVariantInfo(draftVariantId, s.id);
    if (savedCfg) {
      return {
        coding: clampCtxForSpec(savedCfg.ctx_coding, s),
        blender3d: clampCtxForSpec(savedCfg.ctx_blender, s),
      };
    }
    return {
      coding: clampCtxForSpec(initialActiveCtx.coding, s),
      blender3d: clampCtxForSpec(initialActiveCtx.blender3d, s),
    };
  }

  function getDefaultContextChoiceForModel() {
    // On re-opening Model Configuration, default to keeping the user's current context;
    // on first-run wizard, auto-calculate context.
    return showContextChoice() ? "keep" : "auto";
  }

  function applyContextChoiceToDraftProfile() {
    if (!draftProfile) return;
    if (!showContextChoice() || draftContextChoice === "auto") {
      draftProfile.max_context_override = { coding: null, blender3d: null };
      return;
    }
    const keepCtx = getClampedKeepContext(getModelSpec());
    draftProfile.max_context_override = {
      coding: keepCtx.coding,
      blender3d: keepCtx.blender3d,
    };
  }

  function formatCtxSingle(val) {
    const unit = isRu() ? "ток." : "tok";
    if (!val) return "…";
    return `${fmtInt(val)} ${unit}`;
  }

  function getModelCatalog() {
    const cat = setupState && Array.isArray(setupState.model_catalog) && setupState.model_catalog.length
      ? setupState.model_catalog
      : FALLBACK_MODEL_CATALOG;
    return cat;
  }

  function getModelSpec(modelId) {
    const cat = getModelCatalog();
    const id = modelId || draftModelId || (setupState && setupState.active_model_id) || "qwen4-35b-a3b";
    return cat.find((m) => m.id === id) || cat[0];
  }

  function getVisibleRoles(spec) {
    const s = spec || getModelSpec();
    const out = ["model"];
    if (s.has_ngram) out.push("ngram");
    if (s.has_vision !== false) out.push("mmproj");
    return out;
  }

  function makeEmptyOptionalProbe() {
    return { path: "", exists: false, valid: true, optional: true, role: "empty", error: "", error_en: "" };
  }

  function normalizeClientModels(raw, spec) {
    const s = spec || getModelSpec();
    const src = raw && typeof raw === "object" ? raw : {};
    const m = cleanPathInput(src.model != null ? src.model : (src.qwen4 || ""));
    const n = s.has_ngram ? cleanPathInput(src.ngram || "") : "";
    const v = cleanPathInput(src.mmproj || "");
    return { model: m, qwen4: m, ngram: n, mmproj: v };
  }

  function normalizeClientProbes(raw, modelsObj, spec) {
    const s = spec || getModelSpec();
    const src = raw && typeof raw === "object" ? raw : {};
    const mProbe = src.model || src.qwen4 || null;
    const nProbe = s.has_ngram ? (src.ngram || null) : makeEmptyOptionalProbe();
    const vProbe = src.mmproj || (modelsObj.mmproj ? null : makeEmptyOptionalProbe());
    return { model: mProbe, qwen4: mProbe, ngram: nProbe, mmproj: vProbe };
  }

  function canRemoveDraftModel() {
    if (modalMode !== "models" || !setupState || !setupState.configured) return false;
    if (!draftVariantId || draftVariantId === "__new__") return false;
    const savedVars = getAllSavedVariants();
    if (!savedVars.some((v) => v && v.id === draftVariantId)) return false;
    const configured = Array.isArray(setupState.configured_variants) ? setupState.configured_variants : [];
    return configured.some((v) => v && v.id !== draftVariantId);
  }

  const esc = (s) =>
    String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const t = (k, vars) => (window.PolyI18n ? window.PolyI18n.t(k, vars) : k);
  const isRu = () => (!window.PolyI18n || window.PolyI18n.getLang() === "ru");
  const unitGib = () => (window.PolyI18n ? window.PolyI18n.unitGib() : "ГиБ");
  const unitMib = () => (window.PolyI18n ? window.PolyI18n.unitMib() : "МиБ");

  function toast(msg, kind = "") {
    if (hostApi && typeof hostApi.toast === "function") hostApi.toast(msg, kind);
  }

  async function apiJson(url, opts = {}) {
    const r = await fetch(url, { cache: "no-store", ...opts });
    const data = await r.json().catch(() => ({}));
    return { ok: r.ok, status: r.status, data };
  }

  function ensureModalRoot() {
    let root = $("pc-modal-root");
    if (!root) {
      root = document.createElement("div");
      root.id = "pc-modal-root";
      root.className = "pc-modal-backdrop";
      root.hidden = true;
      document.body.appendChild(root);
    }
    return root;
  }

  function fmtInt(n) {
    if (n == null || Number.isNaN(Number(n))) return "–";
    return Math.round(Number(n)).toString().replace(/\B(?=(\d{3})+(?!\d))/g, "\u00A0");
  }

  function fmtScanTime(tsSec) {
    if (!tsSec) return "";
    try {
      const d = new Date(Number(tsSec) * 1000);
      return d.toLocaleString(isRu() ? "ru-RU" : "en-US", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
    } catch {
      return "";
    }
  }

  function locFormFactor(sys) {
    if (!sys) return "";
    if (isRu()) return sys.form_factor || (sys.is_laptop ? "Ноутбук" : "Настольный ПК");
    if (sys.form_factor_en) return sys.form_factor_en;
    if (sys.form_factor === "Ноутбук" || sys.is_laptop) return "Laptop";
    if (sys.form_factor === "Настольный ПК") return "Desktop PC";
    return sys.form_factor || "";
  }

  function locResLabel(d) {
    if (!d) return "";
    if (isRu()) return d.resolution_label || "";
    if (d.resolution_label_en) return d.resolution_label_en;
    return String(d.resolution_label || "").replace(/Гц/g, "Hz");
  }

  function locMonName(d) {
    if (!d) return "";
    if (isRu()) return d.monitor_name || d.device || "";
    if (d.monitor_name_en) return d.monitor_name_en;
    if (d.monitor_name === "Встроенный экран ноутбука") return "Built-in laptop display";
    return d.monitor_name || d.device || "";
  }

  function locPcieLabel(gpu) {
    if (!gpu) return "";
    if (isRu()) return gpu.pcie_link_label || "";
    if (gpu.pcie_link_label_en) return gpu.pcie_link_label_en;
    return String(gpu.pcie_link_label || "").replace(/слот/g, "slot").replace(/до/g, "up to");
  }

  function draftFromDetectedHardware(hw) {
    if (!hw) return null;
    return {
      preset: "custom",
      label: "",
      gpu_family: hw.gpu_family || "rtx_ampere",
      gpu_name: hw.gpu_name || "",
      vram_gb: hw.vram_gb || 8,
      ram_gb: hw.ram_gb || 16,
      ram_type: hw.ram_type || "DDR4",
      ram_channels: hw.ram_channels || 2,
      display_on_dgpu: hw.display_on_dgpu !== false,
      vram_mode: "max",
      vram_cap_pct: 80,
      kv_override: "auto",
    };
  }

  function defaultDraftFromState() {
    if (setupState && setupState.profile) {
      return JSON.parse(JSON.stringify(setupState.profile));
    }
    if (setupState && setupState.detected_hardware) {
      return draftFromDetectedHardware(setupState.detected_hardware);
    }
    return {
      preset: "custom",
      label: "",
      gpu_family: "rtx_ampere",
      gpu_name: "",
      vram_gb: 12,
      ram_gb: 16,
      ram_type: "DDR4",
      ram_channels: 2,
      display_on_dgpu: true,
      vram_mode: "max",
      vram_cap_pct: 80,
      kv_override: "auto",
    };
  }

  function buildHwReportHtml(snap, opts = {}) {
    const ru = isRu();
    const gU = unitGib();
    const mU = unitMib();
    if (!snap || typeof snap !== "object") {
      return `<div class="pc-hw-empty">${esc(ru ? "Анализ оборудования ещё не выполнялся. Нажми «Пересканировать ПК»." : "Hardware scan has not been run yet. Click \"Rescan PC\".")}</div>`;
    }
    const gpu = snap.gpu || null;
    const vs = snap.vram_summary || {};
    const ram = snap.ram || {};
    const cpu = snap.cpu || {};
    const st = snap.storage || {};
    const sys = snap.system || {};
    const displays = Array.isArray(snap.displays) ? snap.displays : [];
    const adapters = Array.isArray(snap.adapters) ? snap.adapters : [];
    const diag = snap.diagnostics || {};
    const showRescanBtn = !!opts.showRescanBtn;

    const sysLabel = [locFormFactor(sys), [sys.manufacturer, sys.model].filter(Boolean).join(" ")].filter(Boolean).join(" · ");
    const scanWhen = fmtScanTime(snap.scanned_at);
    const scanDur = snap.scan_ms ? `${(snap.scan_ms / 1000).toFixed(1)} ${ru ? "с" : "s"}` : "";
    const scanMeta = [
      scanWhen ? (ru ? `скан ${scanWhen}` : `scanned ${scanWhen}`) : "",
      scanDur ? (ru ? `за ${scanDur}` : `in ${scanDur}`) : "",
      ru ? "из кэша" : "cached",
    ].filter(Boolean).join(" · ");

    let modeBadge = "";
    if (!gpu) {
      modeBadge = `<span class="badge badge-err">${esc(ru ? "NVIDIA GPU не найдена" : "No NVIDIA GPU detected")}</span>`;
    } else if (!gpu.supported) {
      modeBadge = `<span class="badge badge-err">${esc(ru ? "GPU не поддерживается" : "Unsupported GPU")}</span>`;
    } else if (vs.vram_physical_safe) {
      modeBadge = `<span class="badge badge-ok">${esc(ru ? "Экраны на iGPU – прямой режим VRAM" : "Displays on iGPU – direct VRAM mode")}</span>`;
    } else {
      modeBadge = `<span class="badge">${esc(ru ? "Экран на видеокарте – бюджет Windows" : "Display on dGPU – Windows budget")}</span>`;
    }

    // 1. GPU row
    let gpuMain = ru ? "Не обнаружена" : "Not detected";
    let gpuSub = ru ? "Установи актуальный драйвер NVIDIA (nvidia-smi не найден)" : "Install a current NVIDIA driver (nvidia-smi not found)";
    if (gpu) {
      const shortGpu = String(gpu.name || "").replace(/^NVIDIA\s+GeForce\s+/i, "");
      gpuMain = `${shortGpu} · SM ${gpu.sm || "?"} · CUDA ${gpu.cuda || "?"}`;
      const pParts = [];
      if (gpu.driver) pParts.push(`${ru ? "драйвер" : "driver"} ${gpu.driver}`);
      const pcieTxt = locPcieLabel(gpu);
      if (pcieTxt) pParts.push(pcieTxt);
      if (gpu.power_limit_w) pParts.push(`${ru ? "лимит" : "limit"} ${Math.round(gpu.power_limit_w)} ${ru ? "Вт" : "W"}`);
      if (gpu.clk_gr_max_mhz) pParts.push(`${ru ? "до" : "up to"} ${gpu.clk_gr_max_mhz} ${ru ? "МГц" : "MHz"}`);
      gpuSub = pParts.join(" · ");
    }

    // 2. VRAM row
    let vramMain = "–";
    let vramSub = "";
    if (gpu) {
      const uGib = vs.usable_gib ?? gpu.vram_usable_gib;
      const tGib = vs.total_gib ?? gpu.vram_total_gib;
      vramMain = ru ? `${uGib} ${gU} доступно из ${tGib} ${gU}` : `${uGib} ${gU} usable of ${tGib} ${gU}`;
      const parts = [];
      if (vs.driver_reserved_mib) parts.push(`${ru ? "резерв драйвера" : "driver reserve"} ${fmtInt(vs.driver_reserved_mib)} ${mU}`);
      if (vs.vram_physical_safe) {
        parts.push(
          ru
            ? `свободно в простое ${vs.effective_free_idle_gib} ${gU} (фон ${fmtInt(vs.system_used_mib)} ${mU})`
            : `idle free ${vs.effective_free_idle_gib} ${gU} (OS overhead ${fmtInt(vs.system_used_mib)} ${mU})`
        );
        if (vs.dxgi_hidden_mib) {
          parts.push(ru ? `бюджет Windows режет ${fmtInt(vs.dxgi_hidden_mib)} ${mU}` : `Windows DXGI hides ${fmtInt(vs.dxgi_hidden_mib)} ${mU}`);
        }
      } else {
        parts.push(`${ru ? "бюджет Windows" : "Windows budget"} ${vs.dxgi_budget_gib} ${gU}`);
        parts.push(
          ru
            ? `свободно ${vs.effective_free_idle_gib} ${gU} (система и экраны ${fmtInt(vs.system_used_mib)} ${mU})`
            : `free ${vs.effective_free_idle_gib} ${gU} (OS & displays ${fmtInt(vs.system_used_mib)} ${mU})`
        );
      }
      if (gpu.vram_strata_active_mib > 0) {
        parts.push(
          ru
            ? `активный движок ${fmtInt(gpu.vram_strata_active_mib)} ${mU} вычтен`
            : `active engine ${fmtInt(gpu.vram_strata_active_mib)} ${mU} subtracted`
        );
      }
      vramSub = parts.join(" · ");
    }

    // 3. Displays row
    let dispMain = ru ? "Не обнаружены (headless)" : "None detected (headless)";
    let dispSub = snap.display_on_dgpu
      ? (ru ? "Оценка: экран на видеокарте" : "Estimated: display on dGPU")
      : (ru ? "Оценка: встроенная графика" : "Estimated: integrated graphics");
    if (displays.length > 0) {
      dispMain = displays
        .map((d) => `${locResLabel(d)} (${d.resolution_tier})${d.primary ? "" : (ru ? " · доп." : " · secondary")}`)
        .join("; ");
      dispSub = displays
        .map((d) => `${locMonName(d)} → ${d.adapter_name}${d.on_nvidia_dgpu ? " [dGPU]" : " [iGPU]"}`)
        .join(" · ");
    }

    // 4. RAM row
    const chLabel =
      ram.channel_mode === "single"
        ? (ru ? "одноканал" : "single-channel")
        : ram.channel_mode === "dual_soldered"
          ? (ru ? "распаянная многоканальная" : "soldered multi-channel")
          : ram.channel_mode === "flex"
            ? (ru ? "flex-режим" : "flex mode")
            : (ru ? "двухканал" : "dual-channel");
    const slotTxt = ram.slots_total
      ? (ru ? `${ram.sticks || 0} из ${ram.slots_total} слотов` : `${ram.sticks || 0}/${ram.slots_total} slots`)
      : (ru ? `${ram.sticks || 0} пл.` : `${ram.sticks || 0} DIMM`);
    const ramMain = ru
      ? `${ram.visible_gib || 0} ${gU} видно из ${ram.installed_gib || ram.nominal_gib || 0} ${gU} · ${ram.type_raw || ram.type || "DDR4"}${ram.max_speed_mts ? "-" + ram.max_speed_mts : ""}`
      : `${ram.visible_gib || 0} ${gU} usable of ${ram.installed_gib || ram.nominal_gib || 0} ${gU} · ${ram.type_raw || ram.type || "DDR4"}${ram.max_speed_mts ? "-" + ram.max_speed_mts : ""}`;
    const ramSubParts = [`${chLabel} (${slotTxt})`];
    if (ram.est_bandwidth_gbps) ramSubParts.push(`~${ram.est_bandwidth_gbps} ${ru ? "ГБ/с" : "GB/s"}`);
    if (ram.available_now_gib != null) ramSubParts.push(`${ru ? "свободно при скане" : "free at scan"} ${ram.available_now_gib} ${gU}`);
    if (ram.safe_ram_experts_mib) ramSubParts.push(`${ru ? "безопасный пул экспертов" : "safe expert pool"} ${fmtInt(ram.safe_ram_experts_mib)} ${mU}`);
    const ramSub = ramSubParts.join(" · ");

    // 5. CPU row
    const feat = cpu.features || {};
    const simd = [feat.avx512f ? "AVX-512" : "", feat.avx2 ? "AVX2" : (feat.avx ? "AVX" : (ru ? "без AVX2" : "no AVX2"))].filter(Boolean).join(", ");
    const cpuMain = `${String(cpu.name || "CPU").replace(/\(R\)|\(TM\)/g, "").replace(/\s+/g, " ").trim()}`;
    const cpuSub = `${cpu.physical_cores || "?"} ${t("ypc.cores")} / ${cpu.logical_threads || "?"} ${t("ypc.threads")} · L2 ${cpu.l2_mib || 0} ${mU} · L3 ${cpu.l3_mib || 0} ${mU} · ${simd}`;

    // 6. Storage row
    const iv = st.install_volume || null;
    const storMain = iv
      ? (ru ? `${iv.drive} ${iv.kind} · свободно ${iv.free_gib} из ${iv.size_gib} ${gU}` : `${iv.drive} ${iv.kind} · ${iv.free_gib} of ${iv.size_gib} ${gU} free`)
      : (st.install_drive || "–");
    const storSub = iv && iv.model ? iv.model : (ru ? "Накопитель установки PolyStudio" : "PolyStudio install drive");

    // Expandable technical details
    const dimmsHtml = (ram.dimms || []).length
      ? (ram.dimms || [])
          .map((d) => `<li>${esc(d.capacity_gib)} ${gU} ${esc(d.type)}-${esc(d.speed_mts)} · ${esc(d.manufacturer || "OEM")} · ${esc(d.locator || "DIMM")}</li>`)
          .join("")
      : `<li>${esc(ru ? "Нет данных SMBIOS" : "No SMBIOS data")}</li>`;

    const adaptersHtml = adapters.length
      ? adapters
          .map((a) =>
            ru
              ? `<li>${esc(a.name)} (${esc(a.vendor)}) – выделено ${esc(a.dedicated_gib)} ${gU}, бюджет Windows ${esc(a.dxgi_budget_gib)} ${gU}, экранов: ${esc(a.attached_displays)}</li>`
              : `<li>${esc(a.name)} (${esc(a.vendor)}) – dedicated ${esc(a.dedicated_gib)} ${gU}, Windows budget ${esc(a.dxgi_budget_gib)} ${gU}, displays: ${esc(a.attached_displays)}</li>`
          )
          .join("")
      : `<li>${esc(ru ? "Нет данных DXGI" : "No DXGI data")}</li>`;

    const pfHtml = (ram.pagefiles || []).length
      ? (ram.pagefiles || [])
          .map((pf) =>
            ru
              ? `<li>${esc(pf.path)} – выделено ${fmtInt(pf.allocated_mib)} ${mU} (занято ${fmtInt(pf.used_mib)} ${mU}, пик ${fmtInt(pf.peak_mib)} ${mU})</li>`
              : `<li>${esc(pf.path)} – allocated ${fmtInt(pf.allocated_mib)} ${mU} (used ${fmtInt(pf.used_mib)} ${mU}, peak ${fmtInt(pf.peak_mib)} ${mU})</li>`
          )
          .join("")
      : `<li>${esc(ru ? "Управляется Windows автоматически" : "Managed automatically by Windows")}</li>`;

    const volsHtml = (st.volumes || []).length
      ? (st.volumes || [])
          .map((v) =>
            ru
              ? `<li>${esc(v.drive)} ${esc(v.kind)} – свободно ${esc(v.free_gib)} из ${esc(v.size_gib)} ${gU}${v.model ? ` (${esc(v.model)})` : ""}</li>`
              : `<li>${esc(v.drive)} ${esc(v.kind)} – ${esc(v.free_gib)} of ${esc(v.size_gib)} ${gU} free${v.model ? ` (${esc(v.model)})` : ""}</li>`
          )
          .join("")
      : `<li>${esc(ru ? "Нет данных о томах" : "No volume data")}</li>`;

    const warnsArr = (!ru && Array.isArray(diag.warnings_en) && diag.warnings_en.length) ? diag.warnings_en : (diag.warnings || []);
    const warnsHtml = warnsArr
      .map((w) => `<div class="pc-warn-item">⚠ ${esc(w)}</div>`)
      .join("");

    return `
      <article class="pc-hw-card" aria-label="${esc(ru ? "Анализ оборудования ПК" : "PC Hardware Report")}">
        <header class="pc-hw-head">
          <div class="pc-hw-title-wrap">
            <div class="pc-hw-title">
              <strong>${esc(ru ? "Анализ этого ПК" : "This PC Hardware")}</strong>
              ${sysLabel ? `<span class="pc-hw-sys">${esc(sysLabel)}</span>` : ""}
            </div>
            <div class="pc-hw-meta">${esc(scanMeta)}</div>
          </div>
          <div class="pc-hw-head-right">
            ${modeBadge}
            ${showRescanBtn ? `<button type="button" class="btn btn-sm" id="ypc-btn-rescan">⚡ ${esc(ru ? "Пересканировать" : "Rescan")}</button>` : ""}
          </div>
        </header>

        <dl class="pc-hw-grid">
          <div class="pc-hw-item">
            <dt>${esc(ru ? "Видеокарта" : "GPU")}</dt>
            <dd>
              <div class="pc-hw-val">${esc(gpuMain)}</div>
              <div class="pc-hw-sub">${esc(gpuSub)}</div>
            </dd>
          </div>
          <div class="pc-hw-item">
            <dt>${esc(ru ? "Видеопамять (VRAM)" : "Video Memory (VRAM)")}</dt>
            <dd>
              <div class="pc-hw-val">${esc(vramMain)}</div>
              <div class="pc-hw-sub">${esc(vramSub)}</div>
            </dd>
          </div>
          <div class="pc-hw-item">
            <dt>${esc(ru ? "Экраны" : "Displays")}</dt>
            <dd>
              <div class="pc-hw-val">${esc(dispMain)}</div>
              <div class="pc-hw-sub">${esc(dispSub)}</div>
            </dd>
          </div>
          <div class="pc-hw-item">
            <dt>${esc(ru ? "Оперативная память" : "System Memory (RAM)")}</dt>
            <dd>
              <div class="pc-hw-val">${esc(ramMain)}</div>
              <div class="pc-hw-sub">${esc(ramSub)}</div>
            </dd>
          </div>
          <div class="pc-hw-item">
            <dt>${esc(ru ? "Процессор" : "Processor (CPU)")}</dt>
            <dd>
              <div class="pc-hw-val">${esc(cpuMain)}</div>
              <div class="pc-hw-sub">${esc(cpuSub)}</div>
            </dd>
          </div>
          <div class="pc-hw-item">
            <dt>${esc(ru ? "Накопитель" : "Storage")}</dt>
            <dd>
              <div class="pc-hw-val">${esc(storMain)}</div>
              <div class="pc-hw-sub">${esc(storSub)}</div>
            </dd>
          </div>
        </dl>

        ${warnsHtml ? `<div class="pc-warn-list">${warnsHtml}</div>` : ""}

        <details class="pc-hw-details">
          <summary>${esc(ru ? "Подробности сканирования (планки ОЗУ, DXGI, файл подкачки, диски, ОС)" : "Scan details (RAM DIMMs, DXGI, pagefile, drives, OS)")}</summary>
          <div class="pc-hw-det-body">
            <div class="pc-hw-det-sec">
              <div class="pc-hw-det-lbl">${esc(ru ? "Планки ОЗУ" : "RAM Modules")} (${ram.sticks || 0}${ram.slots_total ? (ru ? ` из ${ram.slots_total} слотов` : ` / ${ram.slots_total} slots`) : ""})</div>
              <ul>${dimmsHtml}</ul>
            </div>
            <div class="pc-hw-det-sec">
              <div class="pc-hw-det-lbl">${esc(ru ? "Графические адаптеры Windows (DXGI)" : "Windows Graphics Adapters (DXGI)")}</div>
              <ul>${adaptersHtml}</ul>
            </div>
            <div class="pc-hw-det-sec">
              <div class="pc-hw-det-lbl">${esc(ru ? "Файл подкачки" : "Pagefile")}</div>
              <ul>${pfHtml}</ul>
            </div>
            <div class="pc-hw-det-sec">
              <div class="pc-hw-det-lbl">${esc(ru ? "Диски и свободное место" : "Drives & Free Space")}</div>
              <ul>${volsHtml}</ul>
            </div>
            <div class="pc-hw-det-sec">
              <div class="pc-hw-det-lbl">${esc(ru ? "Система и движки" : "System & Engines")}</div>
              <ul>
                <li>${esc(sys.os_caption || "Windows")}${sys.os_build ? ` (${ru ? "сборка" : "build"} ${esc(sys.os_build)})` : ""} · Python ${esc(sys.python_version || "?")}</li>
                <li>${ru ? "Движок CUDA 13" : "CUDA 13 engine"}: ${sys.engine_cuda13_installed ? (ru ? "установлен" : "installed") : (ru ? "нет" : "not installed")} · ${ru ? "Движок CUDA 12" : "CUDA 12 engine"}: ${sys.engine_cuda12_installed ? (ru ? "установлен" : "installed") : (ru ? "нет" : "not installed")} · ${ru ? "Словарь кириллицы" : "Cyrillic draft vocab"}: ${sys.draft_vocab_cyrillic_installed ? (ru ? "есть" : "yes") : (ru ? "нет" : "no")}</li>
              </ul>
            </div>
            <div class="pc-hw-det-foot">${esc(ru ? "Снимок выполняется один раз при первом запуске и хранится в chats/hw_snapshot.json." : "Hardware snapshot is captured once on first run and cached in chats/hw_snapshot.json.")}</div>
          </div>
        </details>
      </article>`;
  }

  function updateYourPcBanner() {
    const banner = $("yourpc-profile-bar");
    const vramLbl = $("m-vram-label");
    if (!setupState) return;

    const prof = setupState.profile;
    const plan = setupState.plan_coding;
    const snap = setupState.hw_snapshot || null;
    const vs = (snap && snap.vram_summary) || {};
    const ramS = (snap && snap.ram) || {};
    const dispList = (snap && Array.isArray(snap.displays) && snap.displays) || [];
    const storVol = (snap && snap.storage && snap.storage.install_volume) || null;

    const gU = unitGib();
    if (vramLbl && prof) {
      const shortGpu = (prof.gpu_name || "").replace(/^NVIDIA\s+GeForce\s+/i, "").replace(/\s+Laptop\s+GPU$/i, " Laptop");
      vramLbl.textContent = shortGpu ? `VRAM (${shortGpu})` : `VRAM (${prof.vram_gb} ${gU})`;
    }
    if (!banner) return;

    if (!prof || !plan) {
      banner.innerHTML = `
        <div class="ypc-bar-row">
          <div class="ypc-bar-left">
            <span class="badge badge-warn">${esc(isRu() ? "Не настроено" : "Not configured")}</span>
            <span class="ypc-bar-text">${esc(isRu() ? "Укажите конфигурацию ПК и файлы модели для запуска движка." : "Select your PC configuration and model GGUF files to start the engine.")}</span>
          </div>
          <div class="ypc-bar-actions">
            <button type="button" class="btn btn-primary" id="ypc-btn-open-wizard">${esc(isRu() ? "Настроить сейчас" : "Configure now")}</button>
          </div>
        </div>`;
      const b = $("ypc-btn-open-wizard");
      if (b) b.addEventListener("click", () => openWizard(setupState.step || 1));
      return;
    }

    const famObj = (setupState.gpu_families || []).find((f) => f.id === prof.gpu_family);
    const famTitle = famObj ? famObj.label.split(" (")[0] : prof.gpu_family;
    const detHw = (setupState && setupState.detected_hardware) || {};
    const vramMatchesScan = detHw.vram_gb != null && Number(detHw.vram_gb) === Number(prof.vram_gb);
    const vramUsableTxt = (vramMatchesScan && vs.usable_gib) ? `${vs.usable_gib} ${gU}` : `${prof.vram_gb} ${gU}`;
    const vramBadge = prof.vram_gb >= 16 && prof.vram_mode === "swap"
      ? `${vramUsableTxt} VRAM (${isRu() ? "лимит" : "cap"} ${prof.vram_cap_pct}%)`
      : `${vramUsableTxt} VRAM`;
    const ramMatchesScan = (
      detHw.ram_gb != null
      && Number(detHw.ram_gb) === Number(prof.ram_gb)
      && String(detHw.ram_type || "") === String(prof.ram_type || "")
      && Number(detHw.ram_channels || 0) === Number(prof.ram_channels || 0)
    );
    const ramBadge = (ramMatchesScan && ramS.visible_gib && ramS.max_speed_mts)
      ? `${ramS.visible_gib} ${gU} ${ramS.type_raw || prof.ram_type}-${ramS.max_speed_mts} ${prof.ram_channels}ch`
      : `${prof.ram_gb} ${gU} ${prof.ram_type} ${prof.ram_channels}ch`;
    const kvBadge = `KV: ${plan.kv}`;
    const ctxBadge = `${fmtInt(plan.max_context)} ${t("ypc.ctxTokUnit")}`;
    const modelShort = plan.model_short_label || (setupState.model_spec && setupState.model_spec.short_label) || "Qwen4";
    const quantBadge = plan.quant ? `${modelShort} ${plan.quant}` : modelShort;
    const cudaBadge = `CUDA ${plan.cuda}`;
    const visChipTxt = plan.vision_enabled === false
      ? (isRu() ? "Vision: выкл" : "Vision: off")
      : (plan.vision_gpu ? "Vision: GPU (elastic)" : "Vision: CPU");
    const dispMatchesScan = snap && Boolean(snap.display_on_dgpu) === Boolean(prof.display_on_dgpu);
    let dispBadge = prof.display_on_dgpu
      ? (isRu() ? "Экран на dGPU" : "Display on dGPU")
      : (isRu() ? "Экраны на iGPU" : "Displays on iGPU");
    if (dispMatchesScan && dispList.length > 0) {
      const pDisp = dispList.find((d) => d.primary) || dispList[0];
      dispBadge = `${locResLabel(pDisp)} (${prof.display_on_dgpu ? "dGPU" : "iGPU"})`;
    } else if (snap && !dispMatchesScan) {
      dispBadge += isRu() ? " (вручную)" : " (manual)";
    }
    const storBadge = storVol ? `${storVol.drive} ${storVol.kind}` : "";
    const sysShort = snap && snap.system
      ? [locFormFactor(snap.system), [snap.system.manufacturer, snap.system.model].filter(Boolean).join(" ")].filter(Boolean).join(" · ")
      : "";
    const liveDispWarn = setupState && setupState.live_display_check && setupState.live_display_check.warn_dgpu_monitor_attached;
    const planWarns = (!isRu() && Array.isArray(plan.warnings_en) && plan.warnings_en.length)
      ? plan.warnings_en
      : (Array.isArray(plan.warnings) ? plan.warnings : []);
    const liveWarnHtml = liveDispWarn
      ? `<div class="pc-warn-item" style="margin-top:8px;">⚠ ${esc(isRu()
          ? "К дискретной видеокарте сейчас подключён внешний монитор, хотя включён прямой режим VRAM. Открой паспорт ниже и нажми «Пересканировать», чтобы безопасно переключиться на бюджет Windows."
          : "An external monitor is currently attached to the discrete GPU while direct VRAM mode is active. Open the hardware report below and click Rescan to switch safely to Windows DXGI budget.")}</div>`
      : "";
    const storageWarnHtml = planWarns
      .filter((w) => /HDD|жёстком диске/i.test(String(w)))
      .map((w) => `<div class="pc-warn-item" style="margin-top:6px;">⚠ ${esc(w)}</div>`)
      .join("");
    const hwChangeReason = String(
      (!isRu() && ((setupState && setupState.hardware_changed_reason_en) || (snap && snap.hardware_changed_reason_en)))
        || (setupState && setupState.hardware_changed_reason)
        || ""
    ).trim();
    const hwChangeHtml = hwChangeReason
      ? `<div class="pc-warn-item" style="margin-top:6px;">⚠ ${esc(isRu()
          ? `Обнаружено изменение железа: ${hwChangeReason}. Открой «Конфигурация ПК» и нажми «Пересканировать ПК», чтобы обновить профиль под новое оборудование.`
          : `Hardware change detected: ${hwChangeReason}. Open PC Configuration and click Rescan PC to update your profile.`)}</div>`
      : "";

    banner.innerHTML = `
      <div class="ypc-bar-left">
        <div class="ypc-bar-title">
          <strong>${esc(prof.gpu_name || famTitle)}</strong>
          <span class="badge ${plan.engine_installed ? "badge-ok" : "badge-err"}">${esc(cudaBadge)}${plan.engine_installed ? "" : (isRu() ? " · нет движка" : " · engine missing")}</span>
          <span class="badge">${esc(quantBadge)}</span>
        </div>
        <div class="ypc-bar-chips">
          <span class="ypc-chip">${esc(vramBadge)}</span>
          <span class="ypc-chip">${esc(ramBadge)}</span>
          <span class="ypc-chip">${esc(dispBadge)}</span>
          ${storBadge ? `<span class="ypc-chip">${esc(storBadge)}</span>` : ""}
          <span class="ypc-chip">${esc(kvBadge)}</span>
          <span class="ypc-chip">${esc(ctxBadge)}</span>
          ${plan.ple_direct ? `<span class="ypc-chip">PLE: SSD Direct</span>` : ""}
          <span class="ypc-chip">${esc(visChipTxt)}</span>
        </div>
        ${hwChangeHtml}
        ${liveWarnHtml}
        ${storageWarnHtml}
        ${snap ? `
        <details class="ypc-hw-fold">
          <summary>${esc(isRu() ? "Подробный паспорт ПК" : "Detailed PC Hardware Report")}${sysShort ? ` (${esc(sysShort)})` : ""}</summary>
          <div class="ypc-hw-fold-body">${buildHwReportHtml(snap, { showRescanBtn: true })}</div>
        </details>` : ""}
      </div>`;

    const btnRescan = $("ypc-btn-rescan");
    if (btnRescan) {
      btnRescan.addEventListener("click", async () => {
        const ru = isRu();
        btnRescan.disabled = true;
        btnRescan.textContent = ru ? "Сканирую…" : "Scanning…";
        try {
          const { ok, data } = await apiJson("/local-detect-pc", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ force: true }),
          });
          if (!ok || !data.ok) throw new Error(ru ? "Не удалось пересканировать ПК" : "Failed to rescan PC hardware");
          const stRes = await apiJson("/local-setup-state");
          if (stRes.ok && stRes.data) {
            setupState = { ...setupState, ...stRes.data };
          } else {
            setupState.detected_hardware = data.hardware;
            setupState.hw_snapshot = data.snapshot || (data.hardware && data.hardware.snapshot) || setupState.hw_snapshot;
          }
          syncVramDraftsFromState();
          toast(ru ? "Паспорт ПК обновлён и сохранён в кэш" : "Hardware report updated and cached", "ok");
          updateYourPcBanner();
          renderVramControlsBar();
          renderContextControlsBar();
          const fold = banner.querySelector(".ypc-hw-fold");
          if (fold) fold.open = true;
        } catch (err) {
          toast(`${ru ? "Ошибка сканирования" : "Scan error"}: ${err.message}`, "err");
          btnRescan.disabled = false;
          btnRescan.textContent = ru ? "⚡ Пересканировать" : "⚡ Rescan";
        }
      });
    }
  }

  function getVramZones() {
    return [
      { id: "full_vram", label: t("ypc.zoneFull") },
      { id: "optimal", label: t("ypc.zoneOptimal") },
      { id: "moderate", label: t("ypc.zoneModerate") },
      { id: "slow", label: t("ypc.zoneSlow") },
    ];
  }

  function syncVramDraftsFromState() {
    const vc = (setupState && setupState.vram_controls) || {};
    draftVramFree = {
      coding: vc.coding ? vc.coding.current_free_mib : null,
      blender3d: vc.blender3d ? vc.blender3d.current_free_mib : null,
    };
    const cc = (setupState && setupState.context_controls) || {};
    draftContext = {
      coding: cc.coding ? cc.coding.current_ctx : null,
      blender3d: cc.blender3d ? cc.blender3d.current_ctx : null,
    };
    const es = setupState && setupState.engine_status;
    if (es && es.mode) {
      activeEngineMode = es.mode;
    } else {
      const sel = $("engine-mode-select");
      if (sel && sel.value) activeEngineMode = sel.value;
    }
  }

  function isEngineRunningNow() {
    const es = setupState && setupState.engine_status;
    if (es && (es.starting || (es.ready && es.loaded !== false))) return true;
    const pill = $("state-pill");
    if (pill && pill.dataset.state && !["offline", "unloaded"].includes(pill.dataset.state)) return true;
    return false;
  }

  function buildVramModeSelectHtml(ctrl, modeKey, title) {
    if (!ctrl) return "";
    const curVal = draftVramFree[modeKey] != null ? draftVramFree[modeKey] : ctrl.current_free_mib;
    const savedVal = ctrl.current_free_mib;
    const isActive = activeEngineMode === modeKey;
    const isDirty = curVal !== savedVal;
    const opts = Array.isArray(ctrl.options) ? ctrl.options : [];
    const selOpt = opts.find((o) => o.free_mib === curVal) || opts[0] || null;

    const ru = isRu();
    const groupsHtml = getVramZones().map((z) => {
      const zOpts = opts.filter((o) => o.zone === z.id);
      if (!zOpts.length) return "";
      const items = zOpts
        .map((o) => `<option value="${o.free_mib}"${o.free_mib === curVal ? " selected" : ""}>${esc(ru ? o.label : (o.label_en || o.label))}</option>`)
        .join("");
      return `<optgroup label="${esc(z.label)}">${items}</optgroup>`;
    }).join("");

    const zoneCls = selOpt ? `zone-${selOpt.zone}` : "zone-optimal";
    const mU = unitMib();
    const minTxt = `${fmtInt(ctrl.display_min_mib != null ? ctrl.display_min_mib : ctrl.min_free_mib)} ${mU}`;
    const maxTxt = `${fmtInt(ctrl.display_max_mib != null ? ctrl.display_max_mib : ctrl.max_free_mib)} ${mU}`;
    const ctrlWarn = ru ? ctrl.warning : (ctrl.warning_en || ctrl.warning);
    const selDetail = selOpt ? (ru ? selOpt.detail : (selOpt.detail_en || selOpt.detail)) : "";

    return `
      <div class="ypc-vram-pane${isActive ? " is-active" : ""}" data-vram-mode="${modeKey}">
        <div class="ypc-vram-pane-head">
          <div class="ypc-vram-pane-title">
            <strong>${esc(title)}</strong>
            <span class="badge ${isActive ? "badge-active" : ""}">${esc(isActive ? t("ypc.vramActiveNow") : t("ypc.vramOnSwitch"))}</span>
            ${isDirty ? `<span class="badge badge-warn">${esc(t("ypc.vramDirty"))}</span>` : ""}
          </div>
          <span class="ypc-vram-range">${esc(t("ypc.vramRange", { min: minTxt, max: maxTxt }))}</span>
        </div>
        <select class="pc-select ypc-vram-select" id="ypc-vram-${modeKey}" aria-label="${esc(title)}">
          ${groupsHtml}
        </select>
        ${!ctrl.fits && ctrlWarn ? `<div class="pc-warn-item">⚠ ${esc(ctrlWarn)}</div>` : ""}
        ${selOpt ? `
        <div class="ypc-vram-detail ${zoneCls}" id="ypc-vram-detail-${modeKey}">
          <span class="ypc-zone-dot ${zoneCls}" aria-hidden="true"></span>
          <span>${esc(selDetail)}</span>
        </div>` : ""}
      </div>`;
  }

  function renderVramControlsBar() {
    const bar = $("yourpc-vram-bar");
    if (!bar) return;
    const vc = setupState && setupState.vram_controls;
    if (!setupState || !setupState.profile || !vc || !vc.coding || !vc.blender3d) {
      bar.hidden = true;
      bar.innerHTML = "";
      return;
    }
    bar.hidden = false;

    const cCtrl = vc.coding;
    const bCtrl = vc.blender3d;
    const cChanged = draftVramFree.coding != null && draftVramFree.coding !== cCtrl.current_free_mib;
    const bChanged = draftVramFree.blender3d != null && draftVramFree.blender3d !== bCtrl.current_free_mib;
    const hasChanges = cChanged || bChanged;
    const activeChanged = (activeEngineMode === "coding" && cChanged) || (activeEngineMode === "blender3d" && bChanged);
    const engRun = isEngineRunningNow();
    const canReset =
      draftVramFree.coding !== cCtrl.recommended_free_mib ||
      draftVramFree.blender3d !== bCtrl.recommended_free_mib ||
      cCtrl.is_overridden ||
      bCtrl.is_overridden;

    let applyLabel = t("ypc.vramApplied");
    if (hasChanges) {
      applyLabel = activeChanged && engRun ? t("ypc.vramApplyRestart") : t("ypc.vramSaveSilent");
    }

    const coreGib = (cCtrl.gpu_core_mib / 1024).toFixed(2);
    const expGib = (cCtrl.routed_experts_mib / 1024).toFixed(2);
    const subLine = t("ypc.vramSub", {
      usable: cCtrl.usable_gib,
      core: coreGib,
      exp: expGib,
      slots: fmtInt(cCtrl.expert_slots_total),
    });

    bar.innerHTML = `
      <article class="ypc-vram-card" aria-label="${esc(t("ypc.vramTitle"))}">
        <header class="ypc-vram-head">
          <div class="ypc-vram-head-left">
            <strong>${esc(t("ypc.vramTitle"))}</strong>
            <div class="ypc-vram-sub">${esc(subLine)}</div>
          </div>
          <div class="ypc-vram-actions">
            ${canReset ? `<button type="button" class="btn btn-sm" id="ypc-vram-reset">${esc(t("ypc.vramReset"))}</button>` : ""}
            <button type="button" class="btn btn-sm ${hasChanges ? "btn-primary" : ""}" id="ypc-vram-apply" ${hasChanges ? "" : "disabled"}>${esc(applyLabel)}</button>
          </div>
        </header>
        <div class="ypc-vram-grid">
          ${buildVramModeSelectHtml(cCtrl, "coding", t("ypc.modeCoding"))}
          ${buildVramModeSelectHtml(bCtrl, "blender3d", t("ypc.modeBlender"))}
        </div>
      </article>`;

    for (const mk of ["coding", "blender3d"]) {
      const sel = $(`ypc-vram-${mk}`);
      if (sel) {
        sel.addEventListener("change", () => {
          draftVramFree[mk] = Number(sel.value);
          renderVramControlsBar();
        });
      }
    }

    const btnReset = $("ypc-vram-reset");
    if (btnReset) {
      btnReset.addEventListener("click", () => {
        draftVramFree.coding = cCtrl.recommended_free_mib;
        draftVramFree.blender3d = bCtrl.recommended_free_mib;
        renderVramControlsBar();
        if (cCtrl.is_overridden || bCtrl.is_overridden) {
          toast(isRu() ? "Выбраны сбалансированные значения – нажми «Применить» для сохранения" : "Balanced values selected – click Apply to save");
        }
      });
    }

    const btnApply = $("ypc-vram-apply");
    if (btnApply) {
      btnApply.addEventListener("click", async () => {
        const ru = isRu();
        if (activeChanged && engRun && hostApi && typeof hostApi.isBusy === "function" && hostApi.isBusy()) {
          const msg = ru
            ? "Сейчас идёт генерация ответа. Остановить и перезапустить движок с новым резервом VRAM?"
            : "A response is currently streaming. Stop and restart the engine with the new VRAM reserve?";
          if (!window.confirm(msg)) {
            return;
          }
        }
        btnApply.disabled = true;
        btnApply.textContent = activeChanged && engRun ? (ru ? "Перезапускаю GPU…" : "Restarting GPU…") : (ru ? "Сохраняю…" : "Saving…");
        try {
          const { ok, data } = await apiJson("/local-set-vram-reserve", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              coding: draftVramFree.coding,
              blender3d: draftVramFree.blender3d,
              restart_if_active: true,
            }),
          });
          if (!ok || !data.ok) {
            throw new Error((!ru && data.error_en) || data.error || (ru ? "Не удалось сохранить резерв VRAM" : "Failed to save VRAM reserve"));
          }
          setupState = { ...setupState, ...data.state };
          syncVramDraftsFromState();
          updateYourPcBanner();
          renderVramControlsBar();
          renderContextControlsBar();
          if (data.restarted) {
            toast(
              ru
                ? `Резерв VRAM для ${data.restarted_mode} обновлён – движок перезапускается…`
                : `VRAM reserve for ${data.restarted_mode} updated – engine restarting…`,
              "ok"
            );
            if (hostApi && typeof hostApi.onSetupApplied === "function") {
              hostApi.onSetupApplied(setupState, true);
            }
          } else {
            toast(
              ru
                ? "Резерв VRAM сохранён в конфиг (применится при переключении режима)"
                : "VRAM reserve saved to config (applies on next mode switch)",
              "ok"
            );
          }
        } catch (err) {
          toast(`${ru ? "Ошибка" : "Error"}: ${err.message}`, "err");
          renderVramControlsBar();
        }
      });
    }
  }

  function maxReasoningBudgetJs(ctx) {
    const c = Math.max(65536, Number(ctx) || 131072);
    if (c < 131072) return 16384;
    if (c < 262144) return 32768;
    if (c < 524288) return 65536;
    return 131072;
  }

  function compactSummaryCapJs(ctx) {
    const c = Math.max(65536, Number(ctx) || 131072);
    if (c < 131072) return 2304;
    return 2816;
  }

  function paceThresholdJs(ctx, bEff, policy = "auto") {
    const c = Math.max(65536, Number(ctx) || 131072);
    const b = Math.max(0, Math.min(Number(bEff) || 0, maxReasoningBudgetJs(c)));
    const rComp = 512 + compactSummaryCapJs(c);
    const thinkNeed = b > 0 ? (b + 32 + 512) : 0;
    const thetaMax = Math.max(4096, c - Math.max(thinkNeed, rComp) - 8);
    const pol = String(policy || "auto").trim().toLowerCase();
    const cm = pol.match(/^custom:(\d+)$/);
    if (cm) {
      const raw = Number(cm[1]) || 0;
      const snapped = Math.max(1024, Math.round(raw / 1024) * 1024);
      const maxAligned = Math.max(4096, Math.floor(thetaMax / 1024) * 1024);
      const lo = Math.min(16384, maxAligned);
      return Math.max(lo, Math.min(snapped, maxAligned));
    }
    if (pol === "balanced") return Math.min(Math.floor(0.80 * c), thetaMax);
    if (pol === "vram") return Math.min(Math.floor(0.65 * c), thetaMax);
    return thetaMax;
  }

  function alignCtxValue(raw, ctrl) {
    const step = Number(ctrl.step) || 1024;
    const minC = Number(ctrl.min_ctx) || 65536;
    const maxC = Number(ctrl.max_ctx) || 1048576;
    const v = Math.round((Number(raw) || minC) / step) * step;
    return Math.max(minC, Math.min(maxC, v));
  }

  function formatCtxStatsLine(ctrl, val) {
    const kvBpt = Number(ctrl.kv_bytes_per_tok) || 7616;
    const kvMib = (kvBpt * val) / (1024 * 1024);
    const kvGib = (kvMib / 1024).toFixed(2);
    const availMib = Math.max(256, Number(ctrl.avail_for_experts_mib) || 4096);
    const availGib = (availMib / 1024).toFixed(2);
    const perExp = Number(ctrl.per_expert_mib) || 1.15;
    const slots = Math.round(kvMib / perExp);
    const bmax = maxReasoningBudgetJs(val);
    let userBudget = 12288;
    let compactPolicy = "auto";
    try {
      const activeCfg = (typeof window.PolyActiveChatSettings === "function")
        ? window.PolyActiveChatSettings()
        : JSON.parse(localStorage.getItem("polystrata_soft_prefs_v1") || "{}");
      if (String(activeCfg.effort || "").toLowerCase() === "off") userBudget = 0;
      else if (Number(activeCfg.budget) > 0) userBudget = Number(activeCfg.budget);
      const polStr = String(activeCfg.compactPolicy || "").trim().toLowerCase();
      if (["auto", "balanced", "vram"].includes(polStr) || /^custom:\d+$/.test(polStr)) {
        compactPolicy = polStr;
      }
    } catch {}
    const bdef = Math.min(userBudget, bmax);
    const thr = paceThresholdJs(val, bdef, compactPolicy);
    const overAll = kvMib > availMib;
    const overHalf = kvMib > availMib * 0.50;
    const pctEv = Math.min(999, Math.round((100 * kvMib) / availMib));
    let warnText = "";
    if (overAll) {
      warnText = isRu()
        ? `⚠ При полном заполнении ${fmtInt(val)} ток. KV-кэш (${ctrl.kv_format}) потребует ~${kvGib} ГиБ – это больше всей VRAM под эксперты (~${availGib} ГиБ). Возможен OOM на длинных чатах; используй политику сжатия раньше или GPU 16+ ГиБ.`
        : `⚠ At full ${fmtInt(val)} tokens, KV cache (${ctrl.kv_format}) needs ~${kvGib} GiB – more than total VRAM expert pool (~${availGib} GiB). OOM risk on long chats; use an earlier compaction policy or 16+ GiB GPU.`;
    } else if (overHalf) {
      warnText = isRu()
        ? `⚠ При полном заполнении ${fmtInt(val)} ток. KV-кэш (${ctrl.kv_format}) займёт ~${kvGib} ГиБ (~${pctEv}% VRAM-экспертов).`
        : `⚠ At full ${fmtInt(val)} tokens, KV cache (${ctrl.kv_format}) uses ~${kvGib} GiB (~${pctEv}% of VRAM experts).`;
    }
    return {
      text: t("ypc.ctxStats", {
        kv: ctrl.kv_format || "nvfp4",
        kvGib,
        slots: fmtInt(slots),
        bmax: fmtInt(bmax),
        bdef: fmtInt(bdef),
        thr: fmtInt(thr),
      }),
      kvMib,
      kvGib,
      overAll,
      overHalf,
      pctEv,
      warnText,
    };
  }

  function buildCtxModePaneHtml(ctrl, modeKey, title) {
    if (!ctrl) return "";
    const curVal = draftContext[modeKey] != null ? draftContext[modeKey] : ctrl.current_ctx;
    const savedVal = ctrl.current_ctx;
    const isActive = activeEngineMode === modeKey;
    const isDirty = curVal !== savedVal;
    const isAuto = curVal === ctrl.recommended_ctx;
    const presets = Array.isArray(ctrl.quick_presets) ? ctrl.quick_presets : [];
    const stats = formatCtxStatsLine(ctrl, curVal);

    const chipsHtml = [
      `<button type="button" class="ypc-ctx-chip${isAuto ? " active" : ""}" data-ctx-mode="${modeKey}" data-ctx-val="${ctrl.recommended_ctx}" title="${fmtInt(ctrl.recommended_ctx)}">${esc(t("ypc.ctxAutoBtn"))} (${fmtInt(ctrl.recommended_ctx)})</button>`,
      ...presets
        .filter((p) => p !== ctrl.recommended_ctx)
        .map((p) => `<button type="button" class="ypc-ctx-chip${curVal === p ? " active" : ""}" data-ctx-mode="${modeKey}" data-ctx-val="${p}">${fmtInt(p)}</button>`),
    ].join("");

    const warnHtml = stats.warnText
      ? `<div class="pc-warn-item" id="ypc-ctx-warn-${modeKey}">${esc(stats.warnText)}</div>`
      : `<div class="pc-warn-item" id="ypc-ctx-warn-${modeKey}" hidden></div>`;

    return `
      <div class="ypc-vram-pane${isActive ? " is-active" : ""}" data-ctx-pane="${modeKey}">
        <div class="ypc-vram-pane-head">
          <div class="ypc-vram-pane-title">
            <strong>${esc(title)}</strong>
            <span class="badge ${isActive ? "badge-active" : ""}">${esc(isActive ? t("ypc.vramActiveNow") : t("ypc.vramOnSwitch"))}</span>
            <span class="badge badge-warn" id="ypc-ctx-dirty-${modeKey}"${isDirty ? "" : " hidden"}>${esc(t("ypc.vramDirty"))}</span>
          </div>
          <span class="ypc-vram-range">${fmtInt(ctrl.min_ctx)} – ${fmtInt(ctrl.max_ctx)}</span>
        </div>
        <div class="ypc-ctx-chips" id="ypc-ctx-chips-${modeKey}">${chipsHtml}</div>
        <div class="ypc-ctx-slider-row">
          <input type="range" class="ypc-ctx-range" id="ypc-ctx-range-${modeKey}" min="${ctrl.min_ctx}" max="${ctrl.max_ctx}" step="${ctrl.step || 1024}" value="${curVal}" aria-label="${esc(title)}">
          <div class="ypc-ctx-stepper">
            <button type="button" class="ypc-ctx-step-btn" id="ypc-ctx-dec-${modeKey}" title="-1 024" ${curVal <= ctrl.min_ctx ? "disabled" : ""}>−1 024</button>
            <input type="number" class="ypc-ctx-num" id="ypc-ctx-num-${modeKey}" min="${ctrl.min_ctx}" max="${ctrl.max_ctx}" step="${ctrl.step || 1024}" value="${curVal}" aria-label="${esc(title)} tokens">
            <button type="button" class="ypc-ctx-step-btn" id="ypc-ctx-inc-${modeKey}" title="+1 024" ${curVal >= ctrl.max_ctx ? "disabled" : ""}>+1 024</button>
          </div>
        </div>
        <div class="ypc-ctx-stats" id="ypc-ctx-stats-${modeKey}">${esc(stats.text)}</div>
        ${warnHtml}
      </div>`;
  }

  function updateCtxApplyButtons() {
    const cc = setupState && setupState.context_controls;
    if (!cc || !cc.coding || !cc.blender3d) return;
    const cCtrl = cc.coding;
    const bCtrl = cc.blender3d;
    const cChanged = draftContext.coding != null && draftContext.coding !== cCtrl.current_ctx;
    const bChanged = draftContext.blender3d != null && draftContext.blender3d !== bCtrl.current_ctx;
    const hasChanges = cChanged || bChanged;
    const activeChanged = (activeEngineMode === "coding" && cChanged) || (activeEngineMode === "blender3d" && bChanged);
    const engRun = isEngineRunningNow();
    const canReset =
      draftContext.coding !== cCtrl.recommended_ctx ||
      draftContext.blender3d !== bCtrl.recommended_ctx ||
      cCtrl.is_overridden ||
      bCtrl.is_overridden;

    const btnApply = $("ypc-ctx-apply");
    if (btnApply) {
      btnApply.disabled = !hasChanges;
      btnApply.classList.toggle("btn-primary", hasChanges);
      btnApply.textContent = !hasChanges
        ? t("ypc.ctxApplied")
        : (activeChanged && engRun ? t("ypc.ctxApplyRestart") : t("ypc.ctxSaveSilent"));
    }
    const btnReset = $("ypc-ctx-reset");
    if (btnReset) btnReset.hidden = !canReset;
  }

  function syncSingleCtxModeDom(modeKey, newVal) {
    const cc = setupState && setupState.context_controls;
    if (!cc || !cc[modeKey]) return;
    const ctrl = cc[modeKey];
    const v = alignCtxValue(newVal, ctrl);
    draftContext[modeKey] = v;

    const rng = $(`ypc-ctx-range-${modeKey}`);
    const num = $(`ypc-ctx-num-${modeKey}`);
    const dec = $(`ypc-ctx-dec-${modeKey}`);
    const inc = $(`ypc-ctx-inc-${modeKey}`);
    const dirty = $(`ypc-ctx-dirty-${modeKey}`);
    const stEl = $(`ypc-ctx-stats-${modeKey}`);
    const warnEl = $(`ypc-ctx-warn-${modeKey}`);
    const chipsWrap = $(`ypc-ctx-chips-${modeKey}`);

    if (rng && Number(rng.value) !== v) rng.value = String(v);
    if (num && document.activeElement !== num) num.value = String(v);
    if (dec) dec.disabled = v <= ctrl.min_ctx;
    if (inc) inc.disabled = v >= ctrl.max_ctx;
    if (dirty) dirty.hidden = v === ctrl.current_ctx;
    if (chipsWrap) {
      chipsWrap.querySelectorAll(".ypc-ctx-chip").forEach((b) => {
        b.classList.toggle("active", Number(b.getAttribute("data-ctx-val")) === v);
      });
    }
    const stats = formatCtxStatsLine(ctrl, v);
    if (stEl) stEl.textContent = stats.text;
    if (warnEl) {
      warnEl.hidden = !stats.warnText;
      if (stats.warnText) warnEl.textContent = stats.warnText;
    }
    updateCtxApplyButtons();
  }

  function renderContextControlsBar() {
    const bar = $("yourpc-ctx-bar");
    if (!bar) return;
    const cc = setupState && setupState.context_controls;
    if (!setupState || !setupState.profile || !cc || !cc.coding || !cc.blender3d) {
      bar.hidden = true;
      bar.innerHTML = "";
      return;
    }
    bar.hidden = false;

    const cCtrl = cc.coding;
    const bCtrl = cc.blender3d;
    const cChanged = draftContext.coding != null && draftContext.coding !== cCtrl.current_ctx;
    const bChanged = draftContext.blender3d != null && draftContext.blender3d !== bCtrl.current_ctx;
    const hasChanges = cChanged || bChanged;
    const activeChanged = (activeEngineMode === "coding" && cChanged) || (activeEngineMode === "blender3d" && bChanged);
    const engRun = isEngineRunningNow();
    const canReset =
      draftContext.coding !== cCtrl.recommended_ctx ||
      draftContext.blender3d !== bCtrl.recommended_ctx ||
      cCtrl.is_overridden ||
      bCtrl.is_overridden;

    let applyLabel = t("ypc.ctxApplied");
    if (hasChanges) {
      applyLabel = activeChanged && engRun ? t("ypc.ctxApplyRestart") : t("ypc.ctxSaveSilent");
    }

    bar.innerHTML = `
      <article class="ypc-vram-card ypc-ctx-card" aria-label="${esc(t("ypc.ctxTitle"))}">
        <header class="ypc-vram-head">
          <div class="ypc-vram-head-left">
            <strong>${esc(t("ypc.ctxTitle"))}</strong>
            <div class="ypc-vram-sub">${esc(t("ypc.ctxSub"))}</div>
          </div>
          <div class="ypc-vram-actions">
            <button type="button" class="btn btn-sm" id="ypc-ctx-reset"${canReset ? "" : " hidden"}>${esc(t("ypc.ctxReset"))}</button>
            <button type="button" class="btn btn-sm ${hasChanges ? "btn-primary" : ""}" id="ypc-ctx-apply" ${hasChanges ? "" : "disabled"}>${esc(applyLabel)}</button>
          </div>
        </header>
        <div class="ypc-vram-grid">
          ${buildCtxModePaneHtml(cCtrl, "coding", t("ypc.modeCoding"))}
          ${buildCtxModePaneHtml(bCtrl, "blender3d", t("ypc.modeBlender"))}
        </div>
      </article>`;

    bar.querySelectorAll("[data-ctx-mode][data-ctx-val]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mk = btn.getAttribute("data-ctx-mode");
        const val = Number(btn.getAttribute("data-ctx-val"));
        syncSingleCtxModeDom(mk, val);
      });
    });

    for (const mk of ["coding", "blender3d"]) {
      const ctrl = cc[mk];
      const rng = $(`ypc-ctx-range-${mk}`);
      const num = $(`ypc-ctx-num-${mk}`);
      const dec = $(`ypc-ctx-dec-${mk}`);
      const inc = $(`ypc-ctx-inc-${mk}`);
      if (rng) {
        rng.addEventListener("input", () => syncSingleCtxModeDom(mk, Number(rng.value)));
      }
      if (num) {
        num.addEventListener("change", () => {
          const v = alignCtxValue(Number(num.value), ctrl);
          num.value = String(v);
          syncSingleCtxModeDom(mk, v);
        });
      }
      if (dec) {
        dec.addEventListener("click", () => syncSingleCtxModeDom(mk, (draftContext[mk] ?? ctrl.current_ctx) - (ctrl.step || 1024)));
      }
      if (inc) {
        inc.addEventListener("click", () => syncSingleCtxModeDom(mk, (draftContext[mk] ?? ctrl.current_ctx) + (ctrl.step || 1024)));
      }
    }

    const btnReset = $("ypc-ctx-reset");
    if (btnReset) {
      btnReset.addEventListener("click", () => {
        syncSingleCtxModeDom("coding", cCtrl.recommended_ctx);
        syncSingleCtxModeDom("blender3d", bCtrl.recommended_ctx);
        if (cCtrl.is_overridden || bCtrl.is_overridden) {
          toast(isRu() ? "Выбраны значения Авто – нажми «Применить» для сохранения" : "Auto values selected – click Apply to save");
        }
      });
    }

    const btnApply = $("ypc-ctx-apply");
    if (btnApply) {
      btnApply.addEventListener("click", async () => {
        const cCh = draftContext.coding != null && draftContext.coding !== cCtrl.current_ctx;
        const bCh = draftContext.blender3d != null && draftContext.blender3d !== bCtrl.current_ctx;
        const actCh = (activeEngineMode === "coding" && cCh) || (activeEngineMode === "blender3d" && bCh);
        const running = isEngineRunningNow();
        if (actCh && running && hostApi && typeof hostApi.isBusy === "function" && hostApi.isBusy()) {
          const q = isRu()
            ? "Сейчас идёт генерация ответа. Остановить и перезапустить движок с новым размером контекста?"
            : "A response is currently streaming. Stop and restart the engine with the new context size?";
          if (!window.confirm(q)) return;
        }
        btnApply.disabled = true;
        btnApply.textContent = actCh && running ? (isRu() ? "Перезапускаю GPU…" : "Restarting GPU…") : (isRu() ? "Сохраняю…" : "Saving…");
        try {
          const { ok, data } = await apiJson("/local-set-context", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              coding: draftContext.coding,
              blender3d: draftContext.blender3d,
              restart_if_active: true,
            }),
          });
          if (!ok || !data.ok) {
            throw new Error((!isRu() && data.error_en) || data.error || (isRu() ? "Не удалось сохранить размер контекста" : "Failed to save context size"));
          }
          setupState = { ...setupState, ...data.state };
          syncVramDraftsFromState();
          updateYourPcBanner();
          renderVramControlsBar();
          renderContextControlsBar();
          if (data.restarted) {
            toast(
              isRu()
                ? `Контекст для ${data.restarted_mode} обновлён – движок перезапускается…`
                : `Context size for ${data.restarted_mode} updated – engine restarting…`,
              "ok"
            );
            if (hostApi && typeof hostApi.onSetupApplied === "function") {
              hostApi.onSetupApplied(setupState, true);
            }
          } else {
            toast(
              isRu()
                ? "Размер контекста сохранён в конфиг (применится при переключении режима)"
                : "Context size saved to config (applies on next mode switch)",
              "ok"
            );
            if (hostApi && typeof hostApi.onSetupApplied === "function") {
              hostApi.onSetupApplied(setupState, false);
            }
          }
        } catch (err) {
          toast(`${isRu() ? "Ошибка" : "Error"}: ${err.message}`, "err");
          renderContextControlsBar();
        }
      });
    }
  }

  function setActiveMode(mode) {
    if (!mode || mode === activeEngineMode) return;
    activeEngineMode = mode;
    renderVramControlsBar();
    renderContextControlsBar();
  }

  async function refreshPreview() {
    if (!draftProfile) return;
    const { ok, data } = await apiJson("/local-preview-config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile: draftProfile, models: draftModels, model_id: draftModelId }),
    });
    if (ok && data && data.ok) {
      lastPreview = data;
      renderPreviewBox();
    }
  }

  function schedulePreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(refreshPreview, 90);
  }

  function syncModalActionButtons() {
    const engineOk = !lastPreview || !lastPreview.coding || !!lastPreview.coding.engine_installed;
    const roles = getVisibleRoles();
    const mainInp = $("pc-m-model");
    const ngramInp = $("pc-m-ngram");
    const mainNonEmpty = mainInp ? cleanPathInput(mainInp.value).length > 0 : Boolean(draftModels.model);
    const ngramNonEmpty = ngramInp ? cleanPathInput(ngramInp.value).length > 0 : Boolean(draftModels.ngram);
    const hasPendingInput = roles.some((role) => {
      const inp = $(`pc-m-${role}`);
      return inp && cleanPathInput(inp.value) !== (draftModels[role] || "");
    });
    const modelsReady = allModelsValid() || (mainNonEmpty && ngramNonEmpty && hasPendingInput);

    const wizFin = $("pc-wiz-finish");
    if (wizFin) wizFin.disabled = !(modelsReady && engineOk);
    const btnSave = $("pc-btn-save");
    if (btnSave) btnSave.disabled = modalMode === "models" ? !(modelsReady && engineOk) : !engineOk;
    const btnApply = $("pc-btn-apply-restart");
    if (btnApply) {
      btnApply.disabled = modalMode === "models" ? !(modelsReady && engineOk) : !engineOk;
    }
  }

  function renderPreviewBox() {
    const box = $("pc-preview-box");
    if (!box) return;
    if (!lastPreview || !lastPreview.coding) {
      box.innerHTML = `<div class="pc-prev-muted">${esc(isRu() ? "Расчёт параметров…" : "Computing engine plan…")}</div>`;
      syncModalActionButtons();
      return;
    }
    const ru = isRu();
    const mKey = getActiveModeKey();
    const c = (mKey === "blender3d" && lastPreview.blender3d) ? lastPreview.blender3d : lastPreview.coding;
    const b = (mKey === "blender3d" && lastPreview.blender3d) ? lastPreview.coding : lastPreview.blender3d;
    const altLbl = mKey === "blender3d" ? "Coding" : "Blender";
    const spec = getModelSpec(c.model_id || draftModelId);
    const warnsList = (!ru && Array.isArray(c.warnings_en) && c.warnings_en.length) ? c.warnings_en : (c.warnings || []);
    const summaryList = (!ru && Array.isArray(c.summary_en) && c.summary_en.length) ? c.summary_en : (c.summary || []);
    const warns = warnsList.map((w) => `<div class="pc-warn-item">⚠ ${esc(w)}</div>`).join("");
    const lines = summaryList.map((l) => `<div class="pc-prev-line">• ${esc(l)}</div>`).join("");
    const cudaTag = `<span class="badge ${c.engine_installed ? "badge-ok" : "badge-err"}">CUDA ${esc(c.cuda)}</span>`;

    const blenderResDiff = b && (b.vram_reserve_mib !== c.vram_reserve_mib || !!b.vram_physical !== !!c.vram_physical)
      ? ` (${altLbl}: ${esc(b.vram_reserve_mib)}${b.vram_physical ? " phys" : " dxgi"})`
      : "";
    const draftTag = (c.draft_vocab_file && c.draft_head_q4)
      ? `<code>draft:cyr+q4</code>`
      : (c.draft_head_q4 ? `<code>draft:q4</code>` : (c.draft_vocab_file ? `<code>draft:cyr</code>` : ""));
    const visionTag = c.vision_enabled === false
      ? `<code>vision:off</code>`
      : `<code>vision:${c.vision_gpu ? "gpu(elastic)" : "cpu"}</code>`;
    const headModelTxt = [spec.short_label, c.quant].filter(Boolean).join(" ");

    box.innerHTML = `
      <div class="pc-prev-head">
        <span>${esc(isRu() ? "Расчётные параметры движка" : "Computed Engine Parameters")} (${esc(headModelTxt || spec.label)})</span>
        ${cudaTag}
      </div>
      <div class="pc-prev-lines">${lines}</div>
      <div class="pc-prev-flags">
        <code>--kv ${esc(c.kv)}</code>
        <code>--max-context ${esc(c.max_context)}</code>
        ${c.vram_physical ? `<code>--vram-physical</code>` : `<code>vram:dxgi</code>`}
        <code>--vram-reserve-mib ${esc(c.vram_reserve_mib)}${blenderResDiff}</code>
        <code>--ram-experts-mib ${esc(c.ram_experts_mib)}${b && b.ram_experts_mib !== c.ram_experts_mib ? ` (${altLbl}: ${esc(b.ram_experts_mib)})` : ""}</code>
        ${c.cold_pool ? `<code>STRATA_COLD_POOL=1</code>` : ""}
        ${c.checkpoint_dtype ? `<code>ckpt:${esc(c.checkpoint_dtype)} (${esc(c.prompt_cache)}×${esc(c.prompt_cache_every)})</code>` : ""}
        ${c.ple_direct ? `<code>--ple-direct</code>` : ""}
        ${draftTag}
        <code>--threads ${esc(c.threads)}</code>
        ${visionTag}
      </div>
      ${warns ? `<div class="pc-warn-list">${warns}</div>` : ""}`;
    syncContextChoiceDom();
    syncModalActionButtons();
  }

  function buildPcFormHtml() {
    const ru = isRu();
    const gU = unitGib();
    const fams = (setupState && setupState.gpu_families) || [];
    const vrams = (setupState && setupState.vram_options) || [6, 8, 10, 11, 12, 16, 24, 32];
    const rams = (setupState && setupState.ram_options) || [8, 16, 24, 32, 48, 64, 96];
    const caps = (setupState && setupState.vram_cap_options) || [50, 70, 80];
    const p = draftProfile;

    const ramPills = rams
      .map((gb) => `<button type="button" class="pc-pill${p.ram_gb === gb ? " active" : ""}" data-pc-field="ram_gb" data-val="${gb}">${gb === 96 ? `96+ ${gU}` : `${gb} ${gU}`}</button>`)
      .join("");

    const vramPills = vrams
      .map((gb) => `<button type="button" class="pc-pill${p.vram_gb === gb ? " active" : ""}" data-pc-field="vram_gb" data-val="${gb}">${gb} ${gU}</button>`)
      .join("");

    const famOptions = fams
      .map((f) => `<option value="${esc(f.id)}"${p.gpu_family === f.id ? " selected" : ""}>${esc(f.label)} – ${esc(f.examples)}</option>`)
      .join("");

    const capPills = caps
      .map((pct) => `<button type="button" class="pc-pill${p.vram_cap_pct === pct ? " active" : ""}" data-pc-field="vram_cap_pct" data-val="${pct}">${pct}% VRAM</button>`)
      .join("");

    const showSwapBlock = p.vram_gb >= 16;
    const hwSnap = (setupState && setupState.hw_snapshot) || null;

    return `
      <div class="pc-quick-bar">
        <button type="button" class="btn" id="pc-btn-detect">⚡ ${esc(ru ? "Пересканировать ПК" : "Rescan PC")}</button>
      </div>
      ${hwSnap ? buildHwReportHtml(hwSnap) : ""}

      <div class="pc-form-grid">
        <div class="pc-field">
          <div class="pc-field-label">${esc(ru ? "Семейство видеокарты (NVIDIA)" : "NVIDIA GPU Family")}</div>
          <select class="pc-select" id="pc-sel-gpu-family">${famOptions}</select>
          <div class="pc-field-hint">${esc(ru ? "Поддерживаются 6 семейств: от GTX Pascal (10-я серия, CUDA 12) до RTX Blackwell (50-я серия, CUDA 13)." : "Supports 6 families: from GTX Pascal (10-series, CUDA 12) to RTX Blackwell (50-series, CUDA 13).")}</div>
        </div>

        <div class="pc-field">
          <div class="pc-field-label">${esc(ru ? "Объём видеопамяти (VRAM)" : "Video Memory (VRAM)")}</div>
          <div class="pc-pill-row">${vramPills}</div>
        </div>

        ${showSwapBlock ? `
        <div class="pc-field pc-swap-box">
          <div class="pc-field-label">${esc(ru ? `Режим использования видеопамяти (16+ ${gU} VRAM)` : `VRAM Usage Mode (16+ ${gU} VRAM)`)}</div>
          <div class="pc-pill-row">
            <button type="button" class="pc-pill${p.vram_mode === "max" ? " active" : ""}" data-pc-field="vram_mode" data-val="max">${esc(ru ? "Максимум в VRAM" : "Max in VRAM")}</button>
            <button type="button" class="pc-pill${p.vram_mode === "swap" ? " active" : ""}" data-pc-field="vram_mode" data-val="swap">${esc(ru ? "Своп в RAM (ограничить VRAM)" : "RAM Swap (cap VRAM)")}</button>
          </div>
          ${p.vram_mode === "swap" ? `
          <div class="pc-swap-sub">
            <span class="pc-field-hint">${esc(ru ? "Потолок заполнения VRAM:" : "VRAM cap:")}</span>
            <div class="pc-pill-row">${capPills}</div>
          </div>` : ""}
        </div>` : ""}

        <div class="pc-field">
          <div class="pc-field-label">${esc(ru ? "Объём оперативной памяти (RAM)" : "System Memory (RAM)")}</div>
          <div class="pc-pill-row">${ramPills}</div>
        </div>

        <div class="pc-field-row2">
          <div class="pc-field">
            <div class="pc-field-label">${esc(ru ? "Тип RAM" : "RAM Type")}</div>
            <div class="pc-pill-row">
              <button type="button" class="pc-pill${p.ram_type === "DDR4" ? " active" : ""}" data-pc-field="ram_type" data-val="DDR4">DDR4</button>
              <button type="button" class="pc-pill${p.ram_type === "DDR5" ? " active" : ""}" data-pc-field="ram_type" data-val="DDR5">DDR5</button>
            </div>
          </div>
          <div class="pc-field">
            <div class="pc-field-label">${esc(ru ? "Режим каналов RAM" : "RAM Channels")}</div>
            <div class="pc-pill-row">
              <button type="button" class="pc-pill${p.ram_channels === 1 ? " active" : ""}" data-pc-field="ram_channels" data-val="1">${esc(ru ? "Одноканал (1ch)" : "Single-channel (1ch)")}</button>
              <button type="button" class="pc-pill${p.ram_channels === 2 ? " active" : ""}" data-pc-field="ram_channels" data-val="2">${esc(ru ? "Двухканал (2ch)" : "Dual-channel (2ch)")}</button>
            </div>
          </div>
        </div>

        <label class="pc-check-row">
          <input type="checkbox" id="pc-chk-dgpu" ${p.display_on_dgpu ? "checked" : ""}>
          <span>${esc(ru ? "Монитор подключён к дискретной видеокарте (обычный ПК / десктоп)." : "Display is connected to the discrete GPU (typical desktop PC).")} <span class="pc-field-hint">${esc(ru ? "Сними, если это ноутбук с гибридной графикой (экран на iGPU)." : "Uncheck on a hybrid-graphics laptop where the screen runs on the iGPU.")}</span></span>
        </label>
      </div>

      <div class="pc-preview-box" id="pc-preview-box"></div>`;
  }

  function renderModelRowHtml(role, title, hint, opts = {}) {
    const ru = isRu();
    const gU = unitGib();
    const optional = !!opts.optional;
    const emptyOptText = opts.emptyText || (ru ? "Опционально" : "Optional");
    const placeholder = opts.placeholder || `C:\\path\\to\\${role}.gguf`;
    const val = draftModels[role] || "";
    const pr = draftProbes[role];
    let statusHtml = optional
      ? `<span class="pc-mstat pc-mstat-opt">${esc(emptyOptText)}</span>`
      : `<span class="pc-mstat pc-mstat-empty">${esc(ru ? "Не выбран" : "Not selected")}</span>`;
    let rowCls = "";
    if (!val && optional) {
      statusHtml = `<span class="pc-mstat pc-mstat-opt">${esc(emptyOptText)}</span>`;
      rowCls = "";
    } else if (pr) {
      if (pr.valid && pr.optional && !val) {
        statusHtml = `<span class="pc-mstat pc-mstat-opt">${esc(emptyOptText)}</span>`;
        rowCls = "";
      } else if (pr.valid) {
        const sizeTxt = pr.size_gib ? `${pr.size_gib} ${gU}` : (pr.size_gb ? `${pr.size_gb} ${gU}` : "");
        const detail = [pr.quant, sizeTxt].filter(Boolean).join(" · ");
        statusHtml = `<span class="pc-mstat pc-mstat-ok">✓ OK${detail ? ` · ${esc(detail)}` : ""}</span>`;
        rowCls = " is-ok";
      } else {
        const errTxt = (!ru && pr.error_en) ? pr.error_en : (pr.error || (ru ? "Неверный файл" : "Invalid file"));
        statusHtml = `<span class="pc-mstat pc-mstat-err">✕ ${esc(errTxt)}</span>`;
        rowCls = " is-err";
      }
    }
    return `
      <div class="pc-model-row${rowCls}" data-role="${role}">
        <div class="pc-model-head">
          <div>
            <strong>${esc(title)}</strong>
            <span class="pc-field-hint"> – ${esc(hint)}</span>
          </div>
          ${statusHtml}
        </div>
        <div class="pc-model-input-row">
          <input type="text" class="pc-input" id="pc-m-${role}" value="${esc(val)}" placeholder="${esc(placeholder)}" spellcheck="false">
          ${optional && val ? `<button type="button" class="btn pc-btn-clear" data-clear-role="${role}" title="${esc(ru ? "Очистить (не использовать)" : "Clear (do not use)")}">✕</button>` : ""}
          <button type="button" class="btn pc-btn-browse" data-browse-role="${role}">${esc(ru ? "Обзор…" : "Browse…")}</button>
        </div>
      </div>`;
  }

  function allModelsValid() {
    const spec = getModelSpec();
    const mainPr = draftProbes.model;
    if (!mainPr || !mainPr.valid || !draftModels.model) return false;
    if (spec.has_ngram) {
      if (!draftModels.ngram || !(draftProbes.ngram && draftProbes.ngram.valid)) return false;
    }
    if (draftModels.mmproj && !(draftProbes.mmproj && draftProbes.mmproj.valid)) return false;
    return true;
  }

  function buildKvSelectorHtml() {
    const ru = isRu();
    const p = draftProfile || defaultDraftFromState();
    const fams = (setupState && setupState.gpu_families) || [];
    const famObj = fams.find((f) => f.id === p.gpu_family);
    const canNvfp4 = famObj ? !!famObj.supports_nvfp4_kv : true;
    const spec = getModelSpec();
    const supportedKv = Array.isArray(spec.supported_kv) ? spec.supported_kv : ["nvfp4", "q8_0", "fp16"];
    const curKv = (p.kv_override && supportedKv.includes(p.kv_override)) ? p.kv_override : "auto";
    const kvPillsHtml = `
        <button type="button" class="pc-pill${curKv === "auto" ? " active" : ""}" data-pc-field="kv_override" data-val="auto">${esc(ru ? "Авто" : "Auto")}</button>
        ${canNvfp4 ? `<button type="button" class="pc-pill${curKv === "nvfp4" ? " active" : ""}" data-pc-field="kv_override" data-val="nvfp4">nvfp4 (SM80+)</button>` : ""}
        <button type="button" class="pc-pill${curKv === "q8_0" ? " active" : ""}" data-pc-field="kv_override" data-val="q8_0">q8_0</button>
        <button type="button" class="pc-pill${curKv === "fp16" ? " active" : ""}" data-pc-field="kv_override" data-val="fp16">fp16</button>
      `;
    const kvLabel = ru ? "Формат KV-кэша (q4_0 запрещён для Qwen4)" : "KV Cache Format (q4_0 disabled for Qwen4)";
    const kvHint = canNvfp4
      ? (ru ? "Для RTX 30/40/50 авто ставит nvfp4 (экономия 47% KV без просадки качества) или q8_0." : "For RTX 30/40/50, Auto picks nvfp4 (47% smaller KV cache) or q8_0 when plenty of VRAM is available.")
      : (ru ? "Для Turing/Pascal (SM61/SM75) используется точный q8_0 (nvfp4 требует Ampere+)." : "Turing and Pascal GPUs (SM61/SM75) use q8_0 (nvfp4 requires Ampere RTX 30+).");

    return `
      <div class="pc-field pc-kv-box">
        <div class="pc-field-label">${esc(kvLabel)}</div>
        <div class="pc-pill-row">
          ${kvPillsHtml}
        </div>
        <div class="pc-field-hint">${esc(kvHint)}</div>
      </div>`;
  }

  function buildContextChoiceHtml() {
    if (!showContextChoice()) return "";
    const ru = isRu();
    const spec = getModelSpec();
    const mKey = getActiveModeKey();
    const keepCtx = getClampedKeepContext(spec);
    const keepStr = formatCtxSingle(keepCtx[mKey]);
    const mPrev = lastPreview && (lastPreview[mKey] || lastPreview.coding);
    const autoRec = (mPrev && mPrev.model_id === draftModelId) ? mPrev.recommended_max_context : null;
    const autoStr = autoRec ? formatCtxSingle(autoRec) : (ru ? "расчёт…" : "calculating…");
    return `
      <div class="pc-field pc-kv-box" id="pc-ctx-choice-box">
        <div class="pc-field-label">${esc(ru ? "Длина контекста по умолчанию для этой модели" : "Default Context Length for This Model")}</div>
        <div class="pc-pill-row">
          <button type="button" class="pc-pill${draftContextChoice === "keep" ? " active" : ""}" data-ctx-choice="keep" id="pc-ctx-keep-btn">${esc(ru ? "Оставить текущий" : "Keep current")} (${esc(keepStr)})</button>
          <button type="button" class="pc-pill${draftContextChoice === "auto" ? " active" : ""}" data-ctx-choice="auto" id="pc-ctx-auto-btn">${esc(ru ? "Авто" : "Auto")} (${esc(autoStr)})</button>
        </div>
        <div class="pc-field-hint" id="pc-ctx-choice-hint">${esc(
          draftContextChoice === "auto"
            ? (ru ? "Авторасчёт по формуле из заголовка GGUF и доступной VRAM (сохраняется отдельно для каждой модели)." : "Auto-calculated from GGUF KV geometry and available VRAM (stored per model).")
            : (ru ? "Сохраняет текущее значение контекста для этой модели (изменить позже можно в YourPC)." : "Keeps this context length for this model (you can change it anytime in YourPC).")
        )}</div>
      </div>`;
  }

  function syncContextChoiceDom() {
    if (!showContextChoice()) return;
    const ru = isRu();
    const gU = unitGib();
    const spec = getModelSpec();
    const mKey = getActiveModeKey();
    const keepBtn = $("pc-ctx-keep-btn");
    const autoBtn = $("pc-ctx-auto-btn");
    const hintEl = $("pc-ctx-choice-hint");
    const keepCtx = getClampedKeepContext(spec);
    const keepStr = formatCtxSingle(keepCtx[mKey]);
    if (keepBtn) {
      keepBtn.textContent = `${ru ? "Оставить текущий" : "Keep current"} (${keepStr})`;
      keepBtn.classList.toggle("active", draftContextChoice === "keep");
    }
    const mPrev = lastPreview && (lastPreview[mKey] || lastPreview.coding);
    const matched = mPrev && mPrev.model_id === draftModelId;
    if (autoBtn && matched) {
      const autoStr = formatCtxSingle(mPrev.recommended_max_context);
      autoBtn.textContent = `${ru ? "Авто" : "Auto"} (${autoStr})`;
      autoBtn.classList.toggle("active", draftContextChoice === "auto");
    }
    if (hintEl && matched) {
      const kvMaxGib = mPrev.kv_max_gib;
      const availMib = Number(mPrev.avail_for_kv_and_exp_mib) || 0;
      const kvMib = kvMaxGib != null ? kvMaxGib * 1024 : 0;
      const isHeavyKeep =
        draftContextChoice === "keep"
        && mPrev.max_context > mPrev.recommended_max_context
        && availMib > 0
        && kvMib > availMib * 0.50;
      if (isHeavyKeep) {
        const pct = Math.min(100, Math.round((100 * kvMib) / availMib));
        hintEl.textContent = ru
          ? `При полном заполнении ${fmtInt(mPrev.max_context)} ток. KV-кэш (${mPrev.kv}) займёт ~${kvMaxGib} ${gU} (~${pct}% пула экспертов) – оптимальнее выбрать Авто (${fmtInt(mPrev.recommended_max_context)} ток.).`
          : `At full ${fmtInt(mPrev.max_context)} tok, KV cache (${mPrev.kv}) needs ~${kvMaxGib} ${gU} (~${pct}% of expert pool) – Auto (${fmtInt(mPrev.recommended_max_context)} tok) is recommended.`;
        hintEl.style.color = "var(--warn)";
      } else if (draftContextChoice === "auto") {
        hintEl.textContent = ru
          ? `Авторасчёт по формуле из GGUF (KV ${mPrev.kv}, ~${kvMaxGib} ${gU} при полном заполнении).`
          : `Auto-calculated from GGUF KV geometry (${mPrev.kv}, ~${kvMaxGib} ${gU} at full context).`;
        hintEl.style.color = "";
      } else {
        const clampedNote = initialActiveCtx[mKey] > keepCtx[mKey]
          ? (ru ? ` Ограничено потолком модели (${fmtInt(keepCtx[mKey])} ток.).` : ` Clamped to model maximum (${fmtInt(keepCtx[mKey])} tok).`)
          : "";
        hintEl.textContent = (ru
          ? "Сохраняет текущее значение контекста для этой модели (изменить позже можно во вкладке YourPC)."
          : "Keeps this context length for this model (you can change it anytime in YourPC).") + clampedNote;
        hintEl.style.color = "";
      }
    }
  }

  function buildVariantBarHtml() {
    if (modalMode !== "models") return "";
    const ru = isRu();
    const spec = getModelSpec();
    const vars = getVariantsForCoreModel(draftModelId);
    const activeVid = (setupState && setupState.active_variant_id) || "";
    const isNew = !draftVariantId || draftVariantId === "__new__" || !vars.some((v) => v.id === draftVariantId);

    const optHtml = vars.map((v) => {
      const tag = v.id === activeVid ? (ru ? " · активна" : " · active") : (!v.valid ? (ru ? " · файл не найден" : " · missing") : "");
      return `<option value="${esc(v.id)}"${!isNew && v.id === draftVariantId ? " selected" : ""}>${esc(v.variant_name || v.quant || v.id)}${esc(tag)}</option>`;
    }).join("") + `<option value="__new__"${isNew ? " selected" : ""}>${esc(ru ? "+ Новая сборка (другой квант / файнтьюн / расцензор)" : "+ New build (another quant / finetune / uncensored)")}</option>`;

    return `
      <div class="pc-field pc-kv-box" style="margin-bottom:10px;">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:6px; flex-wrap:wrap;">
          <div class="pc-field-label" style="margin:0;">${esc(ru ? `Сборка / Вариант для ${spec.label}` : `Build / Variant for ${spec.label}`)} (${vars.length})</div>
          ${!isNew ? `<button type="button" class="btn btn-sm" id="pc-btn-new-variant" style="padding:2px 9px; font-size:11.5px;">+ ${esc(ru ? "Новая сборка" : "Add build")}</button>` : ""}
        </div>
        <div style="display:grid; grid-template-columns: 1.35fr 1fr; gap:8px;">
          <select class="pc-select" id="pc-sel-variant" aria-label="${esc(ru ? "Сборка модели" : "Model build")}">${optHtml}</select>
          <input type="text" class="pc-input" id="pc-variant-label" value="${esc(draftCustomLabel)}" maxlength="64" placeholder="${esc(ru ? "Название (необяз., авто из файла)" : "Label (optional, auto from file)")}" spellcheck="false">
        </div>
        <div class="pc-field-hint" style="margin-top:5px;">${esc(ru
          ? `Все сборки ${spec.label} (кванты, файнтьюны, расцензоры) можно свободно переключать прямо посреди чата.`
          : `All ${spec.label} builds (quants, finetunes, uncensored) can be switched freely mid-chat.`)}</div>
      </div>`;
  }

  function buildScanCandidatesHtml() {
    if (!Array.isArray(lastScanCandidates) || lastScanCandidates.length <= 1) return "";
    const ru = isRu();
    const spec = getModelSpec();
    const curPathLow = String(draftModels.model || "").toLowerCase();
    const chips = lastScanCandidates.map((cand, idx) => {
      const fname = String(cand.path || "").split(/[\\/]/).pop() || `build-${idx + 1}`;
      const isCur = String(cand.path || "").toLowerCase() === curPathLow;
      return `<button type="button" class="pc-pill${isCur ? " active" : ""}" data-pick-cand="${idx}" title="${esc(cand.path)}">${esc(fname)}${cand.quant ? ` (${esc(cand.quant)})` : ""}</button>`;
    }).join("");
    return `
      <div class="pc-field pc-kv-box" style="margin-bottom:10px;">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:6px; flex-wrap:wrap;">
          <div class="pc-field-label" style="margin:0;">${esc(ru ? `Найдено несколько сборок ${spec.short_label} (${lastScanCandidates.length})` : `Multiple ${spec.short_label} builds found (${lastScanCandidates.length})`)}</div>
          ${modalMode === "models" ? `<button type="button" class="btn btn-primary btn-sm" id="pc-btn-add-all-cands" style="padding:2px 9px; font-size:11.5px;">+ ${esc(ru ? "Добавить все в список" : "Add all builds")}</button>` : ""}
        </div>
        <div class="pc-pill-row" style="flex-wrap:wrap;">${chips}</div>
      </div>`;
  }

  function buildModelsFormHtml() {
    const ru = isRu();
    const spec = getModelSpec();
    let missingBanner = "";
    if (missingPromptCtx && missingPromptCtx.brokenActive) {
      const ba = missingPromptCtx.brokenActive;
      missingBanner = `<div class="pc-warn-item" style="margin-bottom:10px;">⚠ ${esc(ru
        ? `Файлы активной сборки ${ba.label} не найдены на диске (удалены или перемещены). Укажи путь заново ниже – либо нажми «Отмена» / ✕, чтобы убрать её и переключиться на ${ba.fallback_label}.`
        : `Files for active build ${ba.label} were moved or deleted. Reselect the path below — or press Cancel / ✕ to remove it and fall back to ${ba.fallback_label}.`)}</div>`;
    } else if (missingPromptCtx && missingPromptCtx.fromChat) {
      const mSpec = getModelSpec(missingPromptCtx.modelId);
      missingBanner = `<div class="pc-warn-item" style="margin-bottom:10px;">⚠ ${esc(ru
        ? `Для этого чата нужна базовая модель ${mSpec.label}, но её файлы не найдены на диске. Укажи путь ниже – либо нажми «Отмена» / ✕, если эта модель больше не нужна.`
        : `This chat uses ${mSpec.label}, whose files are missing or not configured. Select the path below — or press Cancel / ✕ if you no longer use this model.`)}</div>`;
    } else if (modalMode === "wizard" && setupState && setupState.reason === "models_missing") {
      missingBanner = `<div class="pc-warn-item" style="margin-bottom:10px;">⚠ ${esc(ru
        ? "На ПК не найдено ни одной рабочей модели – для работы PolyStudio нужна хотя бы одна модель. Укажи путь к GGUF-файлу ниже."
        : "No valid model files were found on disk — PolyStudio requires at least one model to run. Select a GGUF model file below.")}</div>`;
    }
    const mainHint = ru ? "основной GGUF-файл (любой квант, файнтьюн или расцензор)" : "main GGUF file (any quant, finetune, or uncensored build)";
    const mainPlaceholder = "C:\\path\\to\\Qwen4-35B-A3B.gguf";
    const mmprojPlaceholder = "C:\\path\\to\\mmproj-Qwen4-35B-A3B.gguf";

    let idx = 1;
    const rows = [];
    rows.push(renderModelRowHtml(
      "model",
      ru ? `${idx}. Модель ${spec.label}` : `${idx}. ${spec.label} Model`,
      mainHint,
      { optional: false, placeholder: mainPlaceholder }
    ));
    idx++;
    rows.push(renderModelRowHtml(
      "ngram",
      ru ? `${idx}. N-gram таблица (PLE)` : `${idx}. N-gram Table (PLE)`,
      ru ? "обязательно – второй шард / N-gram GGUF" : "required — second shard / N-gram GGUF",
      {
        optional: false,
        placeholder: "C:\\path\\to\\Qwen4-35B-A3B-ngram.gguf",
      }
    ));
    idx++;
    rows.push(renderModelRowHtml(
      "mmproj",
      ru ? `${idx}. Vision проектор (mmproj)` : `${idx}. Vision Projector (mmproj)`,
      ru ? `опционально – Vision-проектор mmproj для ${spec.label}` : `optional — ${spec.label} Vision mmproj GGUF`,
      {
        optional: true,
        emptyText: ru ? "Опционально (без Vision)" : "Optional (no Vision)",
        placeholder: mmprojPlaceholder,
      }
    ));

    return `
      ${missingBanner}
      ${buildVariantBarHtml()}
      <div class="pc-quick-bar">
        <button type="button" class="btn btn-primary" id="pc-btn-scan-folder">📁 ${esc(ru ? "Выбрать папку с моделями (автопоиск)" : "Select models folder (auto-detect)")}</button>
        <span class="pc-field-hint">${esc(ru ? "Сканирует выбранную папку и подпапки на 1 уровень вглубь, проверяет GGUF-заголовки." : "Scans the selected folder and 1 level of subfolders, verifying GGUF headers.")}</span>
      </div>
      ${buildScanCandidatesHtml()}
      <div class="pc-models-list">
        ${rows.join("")}
      </div>
      ${buildKvSelectorHtml()}
      ${buildContextChoiceHtml()}
      <div class="pc-preview-box" id="pc-preview-box"></div>`;
  }

  function renderModal() {
    const root = ensureModalRoot();
    if (!modalMode) {
      root.hidden = true;
      root.innerHTML = "";
      return;
    }
    root.hidden = false;

    const ru = isRu();
    const isWizard = modalMode === "wizard";
    const canClose = !isWizard;
    const spec = getModelSpec();
    let title = "";
    let subtitle = "";
    let bodyHtml = "";
    let footerHtml = "";

    if (isWizard) {
      title = wizardStep === 1
        ? (ru ? "Настройка PolyStudio – Шаг 1 из 2: Твой ПК" : "PolyStudio Setup – Step 1 of 2: Your PC")
        : (ru ? `Настройка PolyStudio – Шаг 2 из 2: Конфигурация модели` : `PolyStudio Setup – Step 2 of 2: Model Configuration`);
      subtitle = wizardStep === 1
        ? (ru ? "Подберём оптимальный движок (CUDA 12/13), контекст, память и потоки под твоё железо." : "Automatically picks the right engine (CUDA 12/13), context length, memory, and threads for your hardware.")
        : (ru ? `Укажи GGUF-файлы и формат KV-кэша для ${spec.label} (подойдёт любой совместимый квант).` : `Select GGUF files and KV cache format for ${spec.label} (any compatible quantization is supported).`);
      const stepTabs = `
        <div class="pc-wiz-steps">
          <div class="pc-wiz-step${wizardStep === 1 ? " active" : " done"}"><span>1</span> ${esc(ru ? "Конфигурация ПК" : "PC Configuration")}</div>
          <div class="pc-wiz-sep"></div>
          <div class="pc-wiz-step${wizardStep === 2 ? " active" : ""}"><span>2</span> ${esc(ru ? "Конфигурация модели" : "Model Configuration")}</div>
        </div>`;
      bodyHtml = stepTabs + (wizardStep === 1 ? buildPcFormHtml() : buildModelsFormHtml());
      if (wizardStep === 1) {
        footerHtml = `
          <div class="pc-foot-left"><span class="pc-field-hint">${esc(ru ? "Настройки можно в любой момент изменить во вкладке YourPC." : "You can change these settings anytime in the YourPC tab.")}</span></div>
          <div class="pc-foot-right">
            <button type="button" class="btn btn-primary" id="pc-wiz-next">${esc(ru ? "Далее: конфигурация модели →" : "Next: Model Configuration →")}</button>
          </div>`;
      } else {
        const canFinish = allModelsValid() && (!lastPreview || !lastPreview.coding || lastPreview.coding.engine_installed);
        footerHtml = `
          <div class="pc-foot-left">
            <button type="button" class="btn" id="pc-wiz-back">${esc(ru ? "← Назад к ПК" : "← Back to PC")}</button>
          </div>
          <div class="pc-foot-right">
            <button type="button" class="btn btn-primary" id="pc-wiz-finish" ${canFinish ? "" : "disabled"}>${esc(ru ? "Готово" : "Finish")}</button>
          </div>`;
      }
    } else if (modalMode === "pc") {
      const engineLoadedNow = !!(hostApi && typeof hostApi.isEngineLoaded === "function" && hostApi.isEngineLoaded());
      title = t("ypc.btnPcConfig");
      subtitle = ru
        ? `Параметры автоматически пересчитают конфиги Coding и Blender 3D под твой текущий квант ${spec.short_label}.`
        : `Settings automatically recalculate Coding & Blender 3D configs for your active ${spec.short_label} quant.`;
      bodyHtml = buildPcFormHtml();
      const canApply = !lastPreview || !lastPreview.coding || lastPreview.coding.engine_installed;
      footerHtml = `
        <div class="pc-foot-left">
          <button type="button" class="btn" id="pc-btn-switch-models">${esc(t("ypc.btnModelPaths"))}…</button>
        </div>
        <div class="pc-foot-right">
          <button type="button" class="btn" id="pc-btn-cancel">${esc(t("dlg.cancel"))}</button>
          ${engineLoadedNow ? `<button type="button" class="btn" id="pc-btn-save" ${canApply ? "" : "disabled"}>${esc(t("dlg.save"))}</button>` : ""}
          <button type="button" class="btn btn-primary" id="pc-btn-apply-restart" ${canApply ? "" : "disabled"}>${esc(engineLoadedNow ? (ru ? "Применить и перезапустить движок" : "Apply & Restart Engine") : t("dlg.save"))}</button>
        </div>`;
    } else if (modalMode === "models") {
      const engineLoadedNow = !!(hostApi && typeof hostApi.isEngineLoaded === "function" && hostApi.isEngineLoaded());
      title = ru ? "Конфигурация модели" : "Model Configuration";
      subtitle = ru
        ? `Добавляй любые кванты, файнтьюны и расцензоры ${spec.label} – их можно свободно переключать прямо посреди чата.`
        : `Add any quants, finetunes, or uncensored ${spec.label} builds — switch between them freely mid-chat.`;
      bodyHtml = buildModelsFormHtml();
      const engineOk = !lastPreview || !lastPreview.coding || !!lastPreview.coding.engine_installed;
      const canSave = allModelsValid() && engineOk;
      const activeVid = (setupState && setupState.active_variant_id) || "";
      const isEditingActive = Boolean(draftVariantId && draftVariantId !== "__new__" && draftVariantId === activeVid);
      const showSaveOnly = Boolean(setupState && setupState.configured && !(missingPromptCtx && missingPromptCtx.brokenActive) && (engineLoadedNow || !isEditingActive));
      const primaryLbl = engineLoadedNow
        ? (isEditingActive
            ? (ru ? "Сохранить и перезапустить движок" : "Save & Restart Engine")
            : (ru ? "Сохранить и активировать" : "Save & Activate"))
        : (isEditingActive
            ? t("dlg.save")
            : (ru ? "Сохранить и выбрать" : "Save & Select"));
      footerHtml = `
        <div class="pc-foot-left" style="display:flex; gap:8px; flex-wrap:wrap;">
          <button type="button" class="btn" id="pc-btn-switch-pc">← ${esc(t("ypc.btnPcConfig"))}</button>
          ${canRemoveDraftModel() ? `<button type="button" class="btn btn-danger" id="pc-btn-remove-model">${esc(ru ? "Убрать сборку" : "Remove Build")}</button>` : ""}
        </div>
        <div class="pc-foot-right">
          <button type="button" class="btn" id="pc-btn-cancel">${esc(t("dlg.cancel"))}</button>
          ${showSaveOnly ? `<button type="button" class="btn" id="pc-btn-save" ${canSave ? "" : "disabled"}>${esc(t("dlg.save"))}</button>` : ""}
          <button type="button" class="btn btn-primary" id="pc-btn-apply-restart" ${canSave ? "" : "disabled"}>${esc(primaryLbl)}</button>
        </div>`;
    }

    const langToggleHtml = isWizard
      ? `<div style="display:flex; gap:4px; align-items:center; flex-shrink:0;" role="group" aria-label="Language">
           <button type="button" class="btn btn-sm${ru ? " btn-primary" : ""}" data-wiz-lang="ru" style="padding:2px 8px; font-size:11.5px;">RU</button>
           <button type="button" class="btn btn-sm${!ru ? " btn-primary" : ""}" data-wiz-lang="en" style="padding:2px 8px; font-size:11.5px;">EN</button>
         </div>`
      : "";

    root.innerHTML = `
      <div class="pc-modal-dialog" role="dialog" aria-modal="true">
        <div class="pc-modal-head">
          <div>
            <h3>${esc(title)}</h3>
            <div class="pc-modal-sub">${esc(subtitle)}</div>
          </div>
          ${langToggleHtml}
          ${canClose ? `<button type="button" class="ag-icon-btn" id="pc-btn-x" title="${esc(t("dlg.close"))}">✕</button>` : ""}
        </div>
        <div class="pc-modal-body">${bodyHtml}</div>
        <div class="pc-modal-foot">${footerHtml}</div>
      </div>`;

    bindModalEvents();
    renderPreviewBox();
  }

  async function detectPcIntoDraft(silent = false, forceScan = true) {
    const ru = isRu();
    const gU = unitGib();
    const btn = $("pc-btn-detect");
    if (btn) { btn.disabled = true; btn.textContent = ru ? "Сканирую ПК…" : "Scanning PC…"; }
    try {
      const { ok, data } = await apiJson("/local-detect-pc", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ force: !!forceScan }),
      });
      if (!ok || !data.ok) throw new Error(ru ? "Не удалось определить железо" : "Failed to detect hardware");
      const hw = data.hardware;
      if (setupState) {
        setupState.detected_hardware = hw;
        setupState.hw_snapshot = data.snapshot || (hw && hw.snapshot) || setupState.hw_snapshot;
      }
      const prevDraft = draftProfile ? JSON.parse(JSON.stringify(draftProfile)) : null;
      draftProfile = draftFromDetectedHardware(hw);
      // Preserve user's custom context (and VRAM reserve if GPU tier + display wiring did not change)
      if (prevDraft && draftProfile) {
        if (prevDraft.max_context_override) {
          draftProfile.max_context_override = prevDraft.max_context_override;
        }
        const sameGpuWiring =
          Number(prevDraft.vram_gb) === Number(draftProfile.vram_gb)
          && Boolean(prevDraft.display_on_dgpu) === Boolean(draftProfile.display_on_dgpu);
        if (sameGpuWiring && prevDraft.vram_free_override) {
          draftProfile.vram_free_override = prevDraft.vram_free_override;
        }
      }
      const gNote = (!ru && hw.gpu_note_en) || hw.gpu_note;
      if (!hw.gpu_supported && gNote) {
        toast(gNote, "err");
      } else if (!silent) {
        toast(`${ru ? "Определено" : "Detected"}: ${hw.gpu_name || hw.gpu_family} (${hw.vram_gb} ${gU}) · ${hw.ram_gb} ${gU} ${hw.ram_type} ${hw.ram_channels}ch`, "ok");
      }
      updateYourPcBanner();
      renderModal();
      await refreshPreview();
    } catch (err) {
      if (!silent) toast(`${ru ? "Ошибка автоопределения" : "Auto-detect error"}: ${err.message}`, "err");
    } finally {
      const b2 = $("pc-btn-detect");
      if (b2) { b2.disabled = false; b2.textContent = `⚡ ${isRu() ? "Пересканировать ПК" : "Rescan PC"}`; }
    }
  }

  function cleanPathInput(pathStr) {
    let s = String(pathStr || "").trim();
    if ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'"))) {
      s = s.slice(1, -1).trim();
    }
    return s;
  }

  function syncInputsIntoDraft() {
    const spec = getModelSpec(draftModelId);
    for (const role of getVisibleRoles(spec)) {
      const inp = $(`pc-m-${role}`);
      if (inp) {
        const cleaned = cleanPathInput(inp.value);
        draftModels[role] = cleaned;
        if (role === "model") draftModels.qwen4 = cleaned;
      }
    }
    const lblInp = $("pc-variant-label");
    if (lblInp) draftCustomLabel = String(lblInp.value || "").trim().slice(0, 64);
  }

  function saveDraftToMap() {
    const spec = getModelSpec(draftModelId);
    const normM = normalizeClientModels(draftModels, spec);
    const normP = normalizeClientProbes(draftProbes, normM, spec);
    const settingsObj = draftProfile
      ? {
          kv_override: draftProfile.kv_override || "auto",
          max_context_override: {
            coding: (draftProfile.max_context_override && draftProfile.max_context_override.coding) ?? null,
            blender3d: (draftProfile.max_context_override && draftProfile.max_context_override.blender3d) ?? null,
          },
          vram_free_override: {
            coding: (draftProfile.vram_free_override && draftProfile.vram_free_override.coding) ?? null,
            blender3d: (draftProfile.vram_free_override && draftProfile.vram_free_override.blender3d) ?? null,
          },
        }
      : { kv_override: "auto", max_context_override: { coding: null, blender3d: null }, vram_free_override: { coding: null, blender3d: null } };

    draftModelsById[draftModelId] = normM;
    draftProbesById[draftModelId] = normP;
    draftModelSettingsById[draftModelId] = settingsObj;
    const vKey = getDraftVariantCacheKey(draftModelId, draftVariantId);
    draftVariantsCache[vKey] = {
      models: normM,
      probes: normP,
      settings: settingsObj,
      custom_label: draftCustomLabel,
    };
  }

  function loadVariantIntoDraft(modelId, targetVariantId, { startNew = false } = {}) {
    const spec = getModelSpec(modelId);
    draftModelId = spec.id;
    const vars = getVariantsForCoreModel(draftModelId);
    const activeVid = (setupState && setupState.active_variant_id) || "";

    let chosenVid = targetVariantId;
    if (startNew || chosenVid === "__new__") {
      chosenVid = "__new__";
    } else if (!chosenVid || !vars.some((v) => v.id === chosenVid)) {
      const actMatch = vars.find((v) => v.id === activeVid);
      chosenVid = actMatch ? actMatch.id : (vars.length ? vars[0].id : "__new__");
    }
    draftVariantId = chosenVid;

    const vKey = getDraftVariantCacheKey(draftModelId, draftVariantId);
    const cached = draftVariantsCache[vKey];
    if (cached) {
      draftModels = normalizeClientModels(cached.models, spec);
      draftProbes = normalizeClientProbes(cached.probes, draftModels, spec);
      draftCustomLabel = cached.custom_label || "";
      const ms = cached.settings || { kv_override: "auto", max_context_override: { coding: null, blender3d: null }, vram_free_override: { coding: null, blender3d: null } };
      if (draftProfile) {
        const sup = Array.isArray(spec.supported_kv) ? spec.supported_kv : [];
        draftProfile.kv_override = (ms.kv_override && sup.includes(ms.kv_override)) ? ms.kv_override : "auto";
        draftProfile.vram_free_override = {
          coding: (ms.vram_free_override && ms.vram_free_override.coding) ?? null,
          blender3d: (ms.vram_free_override && ms.vram_free_override.blender3d) ?? null,
        };
      }
    } else if (draftVariantId === "__new__") {
      // Auto-inherit shared auxiliary files (ngram / mmproj) from any existing build of Qwen4!
      const refVar = vars.find((v) => v.id === activeVid) || vars[0] || null;
      const baseAux = refVar && refVar.models ? refVar.models : {};
      const refProbes = refVar && refVar.probes ? refVar.probes : {};
      draftModels = normalizeClientModels({
        model: "",
        ngram: baseAux.ngram || "",
        mmproj: baseAux.mmproj || "",
      }, spec);
      draftProbes = normalizeClientProbes({
        model: null,
        ngram: baseAux.ngram ? (refProbes.ngram || null) : null,
        mmproj: baseAux.mmproj ? (refProbes.mmproj || null) : makeEmptyOptionalProbe(),
      }, draftModels, spec);
      draftCustomLabel = "";
      const refMs = (refVar && refVar.settings) || { kv_override: "auto", max_context_override: { coding: null, blender3d: null }, vram_free_override: { coding: null, blender3d: null } };
      if (draftProfile) {
        const sup = Array.isArray(spec.supported_kv) ? spec.supported_kv : [];
        draftProfile.kv_override = (refMs.kv_override && sup.includes(refMs.kv_override)) ? refMs.kv_override : "auto";
        draftProfile.vram_free_override = {
          coding: (refMs.vram_free_override && refMs.vram_free_override.coding) ?? null,
          blender3d: (refMs.vram_free_override && refMs.vram_free_override.blender3d) ?? null,
        };
      }
    } else {
      const vObj = vars.find((v) => v.id === draftVariantId);
      draftModels = normalizeClientModels(vObj ? vObj.models : {}, spec);
      draftProbes = normalizeClientProbes(vObj ? vObj.probes : {}, draftModels, spec);
      draftCustomLabel = (vObj && vObj.custom_label) || "";
      const ms = (vObj && vObj.settings) || { kv_override: "auto", max_context_override: { coding: null, blender3d: null }, vram_free_override: { coding: null, blender3d: null } };
      if (draftProfile) {
        const sup = Array.isArray(spec.supported_kv) ? spec.supported_kv : [];
        draftProfile.kv_override = (ms.kv_override && sup.includes(ms.kv_override)) ? ms.kv_override : "auto";
        draftProfile.vram_free_override = {
          coding: (ms.vram_free_override && ms.vram_free_override.coding) ?? null,
          blender3d: (ms.vram_free_override && ms.vram_free_override.blender3d) ?? null,
        };
      }
    }
    draftContextChoice = getDefaultContextChoiceForModel();
    applyContextChoiceToDraftProfile();
  }

  function switchDraftVariant(newVariantId) {
    syncInputsIntoDraft();
    saveDraftToMap();
    loadVariantIntoDraft(draftModelId, newVariantId, { startNew: newVariantId === "__new__" });
    renderModal();
    refreshPreview();
  }

  async function validateSingleModel(role, pathStr) {
    const cleaned = cleanPathInput(pathStr);
    draftModels[role] = cleaned;
    if (role === "model") draftModels.qwen4 = cleaned;
    const { ok, data } = await apiJson("/local-validate-model", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role, path: cleaned, model_id: draftModelId }),
    });
    if (ok && data && data.probe) {
      draftProbes[role] = data.probe;
      if (role === "model") draftProbes.qwen4 = data.probe;
    }
    saveDraftToMap();
    renderModal();
    await refreshPreview();
  }

  async function flushPendingModelInputs() {
    let changed = false;
    const roles = getVisibleRoles();
    for (const role of roles) {
      const inp = $(`pc-m-${role}`);
      const cleaned = inp ? cleanPathInput(inp.value) : "";
      if (inp && cleaned !== (draftModels[role] || "")) {
        draftModels[role] = cleaned;
        if (role === "model") draftModels.qwen4 = cleaned;
        const { ok, data } = await apiJson("/local-validate-model", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ role, path: cleaned, model_id: draftModelId }),
        });
        if (ok && data && data.probe) {
          draftProbes[role] = data.probe;
          if (role === "model") draftProbes.qwen4 = data.probe;
        }
        changed = true;
      }
    }
    if (changed) {
      saveDraftToMap();
      renderModal();
      await refreshPreview();
    }
    return allModelsValid();
  }

  async function removeConfiguredModel(modelId, { variantId = "", restartIfSwitched = true, silent = false } = {}) {
    const ru = isRu();
    const spec = getModelSpec(modelId);
    try {
      const { ok, data } = await apiJson("/local-remove-model", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model_id: modelId || "", variant_id: variantId || "", restart_if_switched: !!restartIfSwitched }),
      });
      if (!ok || !data.ok) {
        if (!silent) {
          toast((!ru && data.error_en) || data.error || (ru ? "Не удалось убрать сборку" : "Failed to remove build"), "err");
        }
        return false;
      }
      setupState = { ...setupState, ...data.state };
      missingPromptCtx = null;
      syncVramDraftsFromState();
      modalMode = null;
      renderModal();
      updateYourPcBanner();
      renderVramControlsBar();
      renderContextControlsBar();
      if (!silent) {
        const nextVar = getConfiguredVariantInfo(setupState.active_variant_id, setupState.active_model_id);
        const nextLbl = (nextVar && nextVar.display_label) || getModelSpec(setupState.active_model_id).label;
        toast(
          data.switched
            ? (ru ? `Сборка убрана – активна ${nextLbl}` : `Build removed — switched to ${nextLbl}`)
            : (ru ? `Сборка ${spec.short_label} убрана из списка` : `${spec.short_label} build removed`),
          "ok"
        );
      }
      if (hostApi && typeof hostApi.onSetupApplied === "function") {
        hostApi.onSetupApplied(setupState, !!data.restarted);
      }
      return true;
    } catch (err) {
      if (!silent) toast(`${ru ? "Ошибка" : "Error"}: ${err.message}`, "err");
      return false;
    }
  }

  async function handleModalDismiss() {
    const ctx = missingPromptCtx;
    missingPromptCtx = null;
    if (ctx && ctx.brokenActive && (ctx.brokenActive.variant_id || ctx.brokenActive.id)) {
      const ok = await removeConfiguredModel(ctx.brokenActive.id, {
        variantId: ctx.brokenActive.variant_id || "",
        restartIfSwitched: true,
        silent: false,
      });
      if (ok) return;
    } else if (ctx && ctx.fromChat && (ctx.variantId || ctx.modelId)) {
      const brokenVars = (setupState && Array.isArray(setupState.broken_variants)) ? setupState.broken_variants : [];
      const hit = ctx.variantId
        ? brokenVars.find((b) => b && b.id === ctx.variantId)
        : brokenVars.find((b) => b && b.model_id === ctx.modelId);
      const otherValid = ((setupState && setupState.configured_variants) || []).some((v) => v && (!hit || v.id !== hit.id));
      if (hit && otherValid) {
        await removeConfiguredModel(hit.model_id, { variantId: hit.id, restartIfSwitched: false, silent: true });
        return;
      }
    }
    modalMode = null;
    renderModal();
  }

  async function applySetup(restartEngine, { activateModel = null } = {}) {
    const ru = isRu();
    const isModelsMode = modalMode === "models" || (modalMode === "wizard" && wizardStep === 2);
    const isPcMode = modalMode === "pc";
    if (isModelsMode) {
      syncInputsIntoDraft();
      const okModels = await flushPendingModelInputs();
      if (!okModels) {
        toast(ru ? "Проверь пути к файлам модели – основной файл и N-gram таблица обязательны" : "Check model file paths — main model and N-gram table are required", "err");
        return;
      }
    }
    saveDraftToMap();
    const curActiveVid = (setupState && setupState.active_variant_id) || "";
    const isEditingActive = Boolean(draftVariantId && draftVariantId !== "__new__" && draftVariantId === curActiveVid);
    const wantActivate = activateModel != null
      ? !!activateModel
      : (restartEngine || modalMode === "wizard" || isEditingActive || !(setupState && setupState.configured));
    if (restartEngine && wantActivate && hostApi && typeof hostApi.isBusy === "function" && hostApi.isBusy()) {
      const msg = ru
        ? "Сейчас идёт генерация ответа. Остановить и перезапустить движок с новыми настройками?"
        : "A response is currently streaming. Stop and restart the engine with the new settings?";
      if (!window.confirm(msg)) {
        return;
      }
    }
    const btns = document.querySelectorAll("#pc-wiz-finish, #pc-btn-save, #pc-btn-apply-restart, #pc-btn-remove-model");
    btns.forEach((b) => { b.disabled = true; });
    try {
      const targetMode = modalMode === "wizard" ? "auto" : activeEngineMode;
      const { ok, data } = await apiJson("/local-apply-setup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          profile: draftProfile,
          model_id: draftModelId,
          variant_id: draftVariantId === "__new__" ? "" : draftVariantId,
          custom_label: draftCustomLabel,
          create_new_variant: draftVariantId === "__new__",
          models: draftModels,
          models_by_id: draftModelsById,
          model_settings_by_id: draftModelSettingsById,
          mode: targetMode,
          restart_engine: !!(restartEngine && wantActivate),
          activate_model: wantActivate,
          regenerate_all: isPcMode,
        }),
      });
      if (!ok || !data.ok) {
        toast((!ru && data.error_en) || data.error || (ru ? "Не удалось применить настройки" : "Failed to apply settings"), "err");
        if (data.models_probe) {
          draftProbes = normalizeClientProbes(data.models_probe, draftModels, getModelSpec());
        }
        renderModal();
        return;
      }
      const savedSpec = getModelSpec(draftModelId);
      setupState = { ...setupState, ...data.state };
      missingPromptCtx = null;
      lastScanCandidates = [];
      syncVramDraftsFromState();
      modalMode = null;
      renderModal();
      updateYourPcBanner();
      renderVramControlsBar();
      renderContextControlsBar();
      const didRestart = !!data.restarted;
      if (didRestart) {
        toast(
          ru ? `Сборка ${savedSpec.short_label} применена – движок перезапускается…` : `${savedSpec.short_label} build applied — engine restarting…`,
          "ok"
        );
      } else if (data.activated === false) {
        toast(
          ru ? `Сборка ${savedSpec.label} добавлена – можно выбрать в списке моделей сверху` : `${savedSpec.label} build saved — ready in the top model selector`,
          "ok"
        );
      } else {
        toast(
          ru ? "Конфигурация сохранена – модель загрузится при первом сообщении или по кнопке «Загрузить модель»" : "Configuration saved — model will load on your first message or via «Load model»",
          "ok"
        );
      }
      if (hostApi && typeof hostApi.onSetupApplied === "function") {
        hostApi.onSetupApplied(setupState, didRestart, { activated: data.activated !== false });
      }
    } catch (err) {
      toast(`${ru ? "Ошибка сохранения" : "Save error"}: ${err.message}`, "err");
      renderModal();
    }
  }

  function bindModalEvents() {
    const root = ensureModalRoot();
    if (modalMode !== "wizard") {
      root.onclick = (e) => {
        if (e.target === root) handleModalDismiss();
      };
    } else {
      root.onclick = null;
    }

    const btnX = $("pc-btn-x");
    const btnCancel = $("pc-btn-cancel");
    if (btnX) btnX.onclick = () => handleModalDismiss();
    if (btnCancel) btnCancel.onclick = () => handleModalDismiss();

    root.querySelectorAll("[data-wiz-lang]").forEach((btn) => {
      btn.onclick = () => {
        const lang = btn.getAttribute("data-wiz-lang");
        if (window.PolyI18n && (lang === "ru" || lang === "en")) {
          window.PolyI18n.setLang(lang);
        }
      };
    });

    const btnDetect = $("pc-btn-detect");
    if (btnDetect) btnDetect.addEventListener("click", () => detectPcIntoDraft(false, true));

    const selFam = $("pc-sel-gpu-family");
    if (selFam) {
      selFam.onchange = () => {
        draftProfile.preset = "custom";
        draftProfile.gpu_family = selFam.value;
        draftProfile.gpu_name = "";
        draftProfile.vram_free_override = { coding: null, blender3d: null };
        const fObj = ((setupState && setupState.gpu_families) || []).find((x) => x.id === selFam.value);
        if (fObj && !fObj.supports_nvfp4_kv && draftProfile.kv_override === "nvfp4") {
          draftProfile.kv_override = "auto";
        }
        renderModal();
        schedulePreview();
      };
    }

    const chkDgpu = $("pc-chk-dgpu");
    if (chkDgpu) {
      chkDgpu.onchange = () => {
        draftProfile.preset = "custom";
        draftProfile.display_on_dgpu = chkDgpu.checked;
        draftProfile.vram_free_override = { coding: null, blender3d: null };
        renderModal();
        schedulePreview();
      };
    }

    root.querySelectorAll("[data-pc-field]").forEach((btn) => {
      btn.onclick = () => {
        if (modalMode === "models" || (modalMode === "wizard" && wizardStep === 2)) {
          syncInputsIntoDraft();
          saveDraftToMap();
        }
        const field = btn.getAttribute("data-pc-field");
        let val = btn.getAttribute("data-val");
        if (["ram_gb", "vram_gb", "ram_channels", "vram_cap_pct"].includes(field)) {
          val = Number(val);
        }
        draftProfile.preset = "custom";
        draftProfile[field] = val;
        if (["vram_gb", "vram_mode", "vram_cap_pct"].includes(field)) {
          draftProfile.vram_free_override = { coding: null, blender3d: null };
        }
        if (field === "vram_gb" && val < 16) {
          draftProfile.vram_mode = "max";
        }
        renderModal();
        schedulePreview();
      };
    });

    root.querySelectorAll("[data-ctx-choice]").forEach((btn) => {
      btn.onclick = () => {
        syncInputsIntoDraft();
        draftContextChoice = btn.getAttribute("data-ctx-choice") === "auto" ? "auto" : "keep";
        applyContextChoiceToDraftProfile();
        saveDraftToMap();
        renderModal();
        schedulePreview();
      };
    });

    const selVar = $("pc-sel-variant");
    if (selVar) {
      selVar.onchange = () => {
        switchDraftVariant(selVar.value);
      };
    }
    const btnNewVar = $("pc-btn-new-variant");
    if (btnNewVar) {
      btnNewVar.onclick = () => {
        switchDraftVariant("__new__");
      };
    }
    const varLblInp = $("pc-variant-label");
    if (varLblInp) {
      varLblInp.oninput = () => {
        draftCustomLabel = String(varLblInp.value || "").trim().slice(0, 64);
      };
    }

    root.querySelectorAll("[data-pick-cand]").forEach((btn) => {
      btn.onclick = () => {
        const idx = Number(btn.getAttribute("data-pick-cand"));
        const cand = lastScanCandidates[idx];
        if (!cand || !cand.path) return;
        draftModels.model = cand.path;
        draftModels.qwen4 = cand.path;
        draftProbes.model = cand;
        draftProbes.qwen4 = cand;
        saveDraftToMap();
        renderModal();
        refreshPreview();
      };
    });

    const btnAddAllCands = $("pc-btn-add-all-cands");
    if (btnAddAllCands) {
      btnAddAllCands.onclick = async () => {
        const ru = isRu();
        if (!lastScanCandidates.length) return;
        if (!draftModels.ngram || !(draftProbes.ngram && draftProbes.ngram.valid)) {
          toast(ru ? "Сначала укажи валидный файл N-gram таблицы (PLE)" : "Select a valid N-gram table (PLE) file first", "err");
          return;
        }
        btnAddAllCands.disabled = true;
        let added = 0;
        try {
          for (const cand of lastScanCandidates) {
            if (!cand || !cand.path) continue;
            const mPayload = {
              model: cand.path,
              qwen4: cand.path,
              ngram: draftModels.ngram || "",
              mmproj: draftModels.mmproj || "",
            };
            const { ok, data } = await apiJson("/local-apply-setup", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                profile: draftProfile,
                model_id: draftModelId,
                models: mPayload,
                create_new_variant: true,
                activate_model: false,
                restart_engine: false,
              }),
            });
            if (ok && data && data.ok && data.state) {
              setupState = { ...setupState, ...data.state };
              added++;
            }
          }
          if (added > 0) {
            syncVramDraftsFromState();
            updateYourPcBanner();
            toast(
              ru ? `Добавлено сборок: ${added} – их можно переключать прямо в чате` : `Saved ${added} builds — ready to switch right in chat`,
              "ok"
            );
            if (hostApi && typeof hostApi.onSetupApplied === "function") {
              hostApi.onSetupApplied(setupState, false);
            }
            const curMid = draftModelId;
            syncDraftsFromState();
            loadVariantIntoDraft(curMid, null);
            renderModal();
            refreshPreview();
          }
        } finally {
          btnAddAllCands.disabled = false;
        }
      };
    }

    // Models step events
    const btnScan = $("pc-btn-scan-folder");
    if (btnScan) {
      btnScan.onclick = async () => {
        const ru = isRu();
        const spec = getModelSpec();
        const roles = getVisibleRoles(spec);
        btnScan.disabled = true;
        btnScan.textContent = ru ? "Выбираю папку…" : "Choosing folder…";
        try {
          const initDir = draftModels.model ? draftModels.model.replace(/[\\/][^\\/]+$/, "") : "";
          const { ok, data } = await apiJson("/local-pick-folder", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              title: ru ? `Выберите папку с GGUF-файлами ${spec.label}` : `Select folder with ${spec.label} GGUF files`,
              initial_dir: initDir,
              model_id: draftModelId,
            }),
          });
          if (ok && data && data.scan && data.scan.ok) {
            const pk = data.scan.picked || {};
            const cands = (data.scan.candidates && Array.isArray(data.scan.candidates.model)) ? data.scan.candidates.model : [];
            lastScanCandidates = cands;
            let cnt = 0;
            for (const role of roles) {
              if (pk[role]) {
                // If user is adding a new variant and multiple builds are in this folder, prefer one not already saved
                if (role === "model" && draftVariantId === "__new__" && cands.length > 1) {
                  const savedPaths = new Set(getVariantsForCoreModel(draftModelId).map((v) => String((v.models && v.models.model) || "").toLowerCase()));
                  const freshCand = cands.find((c) => !savedPaths.has(String(c.path || "").toLowerCase()));
                  const pickM = freshCand || pk.model;
                  draftModels.model = pickM.path;
                  draftModels.qwen4 = pickM.path;
                  draftProbes.model = pickM;
                  draftProbes.qwen4 = pickM;
                  cnt++;
                  continue;
                }
                draftModels[role] = pk[role].path;
                if (role === "model") draftModels.qwen4 = pk[role].path;
                draftProbes[role] = pk[role];
                if (role === "model") draftProbes.qwen4 = pk[role];
                cnt++;
              }
            }
            saveDraftToMap();
            if (cnt > 0) {
              const extraTxt = cands.length > 1
                ? (ru ? ` · сборок в папке: ${cands.length}` : ` · ${cands.length} builds found`)
                : "";
              toast(
                ru
                  ? `Найдено файлов ${spec.short_label}: ${cnt} из ${roles.length}${extraTxt}`
                  : `Found ${cnt} of ${roles.length} ${spec.short_label} files${extraTxt}`,
                pk.model ? "ok" : ""
              );
            } else {
              toast(
                ru
                  ? `В папке (и подпапках глубины 1) не найдено файлов ${spec.label}`
                  : `No ${spec.label} GGUF files found in this folder (or 1-level subfolders)`,
                "err"
              );
            }
            renderModal();
            await refreshPreview();
          }
        } catch (err) {
          toast(`${ru ? "Ошибка автопоиска" : "Auto-detect error"}: ${err.message}`, "err");
        } finally {
          const b = $("pc-btn-scan-folder");
          if (b) { b.disabled = false; b.textContent = `📁 ${isRu() ? "Выбрать папку с моделями (автопоиск)" : "Select models folder (auto-detect)"}`; }
        }
      };
    }

    root.querySelectorAll("[data-clear-role]").forEach((btn) => {
      btn.onclick = async () => {
        const role = btn.getAttribute("data-clear-role");
        await validateSingleModel(role, "");
      };
    });

    root.querySelectorAll("[data-browse-role]").forEach((btn) => {
      btn.onclick = async () => {
        const ru = isRu();
        const spec = getModelSpec();
        const role = btn.getAttribute("data-browse-role");
        const titles = ru
          ? {
              model: `Выберите основной GGUF-файл ${spec.label}`,
              ngram: "Выберите N-gram GGUF-файл (shard 2 / ngram)",
              mmproj: `Выберите Vision-проектор mmproj для ${spec.label}`,
            }
          : {
              model: `Select main ${spec.label} GGUF file`,
              ngram: "Select N-gram GGUF file (shard 2 / ngram)",
              mmproj: `Select ${spec.label} Vision mmproj GGUF file`,
            };
        const cur = draftModels[role] || draftModels.model || "";
        const initDir = cur ? cur.replace(/[\\/][^\\/]+$/, "") : "";
        btn.disabled = true;
        try {
          const { ok, data } = await apiJson("/local-pick-file", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              role,
              model_id: draftModelId,
              title: titles[role] || (ru ? "Выберите GGUF" : "Select GGUF"),
              initial_dir: initDir,
            }),
          });
          if (ok && data && data.path) {
            draftModels[role] = data.path;
            if (role === "model") draftModels.qwen4 = data.path;
            draftProbes[role] = data.probe;
            if (role === "model") draftProbes.qwen4 = data.probe;
            saveDraftToMap();
            renderModal();
            await refreshPreview();
          }
        } finally {
          btn.disabled = false;
        }
      };
    });

    let modelInputTimer = null;
    for (const role of getVisibleRoles()) {
      const inp = $(`pc-m-${role}`);
      if (inp) {
        inp.oninput = () => {
          syncModalActionButtons();
          clearTimeout(modelInputTimer);
          const v = cleanPathInput(inp.value);
          modelInputTimer = setTimeout(() => {
            if (v !== (draftModels[role] || "")) {
              validateSingleModel(role, v);
            }
          }, 450);
        };
        inp.onpaste = () => {
          clearTimeout(modelInputTimer);
          setTimeout(() => {
            const v = cleanPathInput(inp.value);
            if (v !== inp.value) inp.value = v;
            syncModalActionButtons();
            if (v !== (draftModels[role] || "")) {
              validateSingleModel(role, v);
            }
          }, 0);
        };
        inp.onblur = () => {
          clearTimeout(modelInputTimer);
          const v = cleanPathInput(inp.value);
          if (v !== (draftModels[role] || "")) {
            validateSingleModel(role, v);
          }
        };
        inp.onkeydown = (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            clearTimeout(modelInputTimer);
            validateSingleModel(role, inp.value);
          }
        };
      }
    }

    const wizNext = $("pc-wiz-next");
    if (wizNext) {
      wizNext.onclick = () => {
        wizardStep = 2;
        renderModal();
        refreshPreview();
      };
    }
    const wizBack = $("pc-wiz-back");
    if (wizBack) {
      wizBack.onclick = () => {
        syncInputsIntoDraft();
        saveDraftToMap();
        wizardStep = 1;
        renderModal();
        refreshPreview();
      };
    }
    const wizFinish = $("pc-wiz-finish");
    if (wizFinish) wizFinish.onclick = () => applySetup(false, { activateModel: true });

    const btnSave = $("pc-btn-save");
    if (btnSave) {
      btnSave.onclick = () => {
        const curActiveVid = (setupState && setupState.active_variant_id) || "";
        const isEditingActive = Boolean(draftVariantId && draftVariantId !== "__new__" && draftVariantId === curActiveVid);
        applySetup(false, { activateModel: modalMode === "pc" || isEditingActive });
      };
    }

    const btnApplyRestart = $("pc-btn-apply-restart");
    if (btnApplyRestart) btnApplyRestart.onclick = () => applySetup(true, { activateModel: true });

    const btnRemoveModel = $("pc-btn-remove-model");
    if (btnRemoveModel) {
      btnRemoveModel.onclick = async () => {
        const ru = isRu();
        const curVar = getAllSavedVariants().find((v) => v && v.id === draftVariantId);
        const lbl = (curVar && curVar.display_label) || getModelSpec(draftModelId).label;
        const q = ru
          ? `Убрать сборку «${lbl}» из списка? Файлы на диске не удаляются.`
          : `Remove build "${lbl}" from saved list? Files on disk are not deleted.`;
        if (!window.confirm(q)) return;
        btnRemoveModel.disabled = true;
        await removeConfiguredModel(draftModelId, { variantId: draftVariantId, restartIfSwitched: true, silent: false });
      };
    }

    const btnSwModels = $("pc-btn-switch-models");
    if (btnSwModels) btnSwModels.onclick = () => { modalMode = "models"; renderModal(); refreshPreview(); };

    const btnSwPc = $("pc-btn-switch-pc");
    if (btnSwPc) btnSwPc.onclick = () => { syncInputsIntoDraft(); saveDraftToMap(); modalMode = "pc"; renderModal(); refreshPreview(); };
  }

  function syncDraftsFromState() {
    draftProfile = defaultDraftFromState();
    draftModelId = (setupState && setupState.active_model_id) || "qwen4-35b-a3b";
    draftVariantId = (setupState && setupState.active_variant_id) || "";
    draftCustomLabel = "";
    draftModelsById = {};
    draftProbesById = {};
    draftModelSettingsById = {};
    draftVariantsCache = {};
    lastScanCandidates = [];

    const cat = getModelCatalog();
    const rawById = (setupState && setupState.models_by_id) || {};
    const rawPrById = (setupState && setupState.models_probe_by_id) || {};
    const rawMsById = (setupState && setupState.model_settings_by_id) || {};
    for (const spec of cat) {
      const mid = spec.id;
      const srcM = rawById[mid] || (mid === draftModelId ? (setupState && setupState.models) : null);
      const srcP = rawPrById[mid] || (mid === draftModelId ? (setupState && setupState.models_probe) : null);
      const srcMs = rawMsById[mid] || (mid === draftModelId ? draftProfile : null) || {};
      draftModelsById[mid] = normalizeClientModels(srcM, spec);
      draftProbesById[mid] = normalizeClientProbes(srcP, draftModelsById[mid], spec);
      draftModelSettingsById[mid] = {
        kv_override: srcMs.kv_override || "auto",
        max_context_override: {
          coding: (srcMs.max_context_override && srcMs.max_context_override.coding) ?? null,
          blender3d: (srcMs.max_context_override && srcMs.max_context_override.blender3d) ?? null,
        },
        vram_free_override: {
          coding: (srcMs.vram_free_override && srcMs.vram_free_override.coding) ?? null,
          blender3d: (srcMs.vram_free_override && srcMs.vram_free_override.blender3d) ?? null,
        },
      };
    }

    for (const v of getAllSavedVariants()) {
      if (!v || !v.id) continue;
      const sp = getModelSpec(v.model_id);
      const nm = normalizeClientModels(v.models, sp);
      draftVariantsCache[v.id] = {
        models: nm,
        probes: normalizeClientProbes(v.probes, nm, sp),
        settings: v.settings || { kv_override: "auto", max_context_override: { coding: null, blender3d: null }, vram_free_override: { coding: null, blender3d: null } },
        custom_label: v.custom_label || "",
      };
    }

    const pCod = setupState && setupState.plan_coding;
    const pBld = setupState && setupState.plan_blender;
    initialActiveCtx = {
      coding: (pCod && pCod.max_context) || 131072,
      blender3d: (pBld && pBld.max_context) || (pCod && pCod.max_context) || 131072,
    };
    const profCtxOv = (draftProfile && draftProfile.max_context_override) || {};
    initialActiveCtxOverride = {
      coding: profCtxOv.coding ?? null,
      blender3d: profCtxOv.blender3d ?? null,
    };
    loadVariantIntoDraft(draftModelId, draftVariantId || null);
  }

  function openWizard(step = 1) {
    syncDraftsFromState();
    missingPromptCtx = null;
    modalMode = "wizard";
    wizardStep = step;
    draftContextChoice = "auto";
    applyContextChoiceToDraftProfile();
    renderModal();
    if (step === 1 && (!setupState || (!setupState.profile && !setupState.hw_snapshot))) {
      detectPcIntoDraft(true, false);
    } else {
      refreshPreview();
    }
  }

  function openPcModal() {
    syncDraftsFromState();
    missingPromptCtx = null;
    modalMode = "pc";
    renderModal();
    refreshPreview();
  }

  function openModelsModal(targetModelId = null, opts = null) {
    syncDraftsFromState();
    missingPromptCtx = (opts && opts.missingPrompt) || null;
    modalMode = "models";
    const mid = targetModelId || draftModelId;
    const startNew = Boolean(opts && opts.createNew);
    const targetVid = (opts && opts.variantId) || (startNew ? "__new__" : null);
    loadVariantIntoDraft(mid, targetVid, { startNew });
    renderModal();
    refreshPreview();
  }

  function applyExternalState(nextState) {
    if (!nextState || typeof nextState !== "object") return;
    setupState = { ...(setupState || {}), ...nextState };
    syncVramDraftsFromState();
    updateYourPcBanner();
    renderVramControlsBar();
    renderContextControlsBar();
  }

  async function init(api) {
    hostApi = api || {};

    const btnPc = $("btn-open-pc-config");
    if (btnPc) btnPc.onclick = () => openPcModal();
    const btnModels = $("btn-open-model-paths");
    if (btnModels) btnModels.onclick = () => openModelsModal();

    if (window.PolyI18n) {
      window.PolyI18n.onChange(() => {
        updateYourPcBanner();
        renderVramControlsBar();
        renderContextControlsBar();
        if (modalMode) renderModal();
      });
    }

    try {
      const { ok, data } = await apiJson("/local-setup-state");
      if (ok && data) {
        setupState = data;
        syncVramDraftsFromState();
        updateYourPcBanner();
        renderVramControlsBar();
        renderContextControlsBar();
        if (hostApi && typeof hostApi.onSetupLoaded === "function") {
          hostApi.onSetupLoaded(setupState);
        }
        if (!data.ready) {
          if (data.reason === "active_model_missing" && data.broken_active_model) {
            openModelsModal(data.broken_active_model.id, {
              variantId: data.broken_active_model.variant_id || null,
              missingPrompt: { brokenActive: data.broken_active_model },
            });
          } else {
            openWizard(data.step || 1);
          }
        }
      }
    } catch (err) {
      console.warn("PcSetupUI init failed:", err);
    }
  }

  window.PcSetupUI = {
    init,
    openPcModal,
    openModelsModal,
    openWizard,
    setActiveMode,
    applyExternalState,
    refreshContextPreview: renderContextControlsBar,
    getState: () => setupState,
  };
})();
