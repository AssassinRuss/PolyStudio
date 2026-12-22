/* PolyStudio App – Telemetry, engine modes, load/unload, topbar model switching, MCP & config */
"use strict";

/* ===== PolyStrata Telemetry, Models, Unload/Load, MCP, Config ===== */

let _fallbackPhaseName = "";
let _fallbackPhaseBaseGen = 0;

async function pollTelemetry() {
  try {
    const r = await fetch("/metrics", { cache: "no-store" });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const d = await r.json();
    const live = d.live || {};
    const hw = d.hardware || d.hw || {};
    const eng = d.engine || {};
    const st = d.hardware_static || d.static || {};
    const tot = d.totals || {};
    const reqs = d.requests || [];

    const prevModelName = serverModelName;
    if (eng.model) {
      serverModelName = eng.model;
    }
    const liveMid = inferModelIdFromLiveName(serverModelName);
    const activeEngMid = getActiveEngineModelId();
    if (eng.model && eng.model !== prevModelName) {
      syncControls();
      const cc = currentChat();
      if (!cc || !cc.messages.length) renderMessages();
    }
    if (eng.max_context && (!liveMid || liveMid === activeEngMid) && eng.max_context !== serverMaxCtx) {
      serverMaxCtx = eng.max_context;
      syncControls();
    }
    const wasOffline = (currentServerState === "offline" || currentServerState === "starting");
    const state = live.state || (eng.model ? "idle" : "unloaded");
    currentServerState = state;
    if (wasOffline && state !== "offline" && state !== "starting") {
      // Engine just finished booting -> auto-refresh MCP tools, models, and config!
      loadMcp();
      syncTopbarModelSelect();
      loadConfig();
      requestExactHeaderCtx({ immediate: true, wantBreakdown: true });
    } else if (state === "idle" && !mcpAvailable && !mcpStarting) {
      loadMcp();
    }
    const curViewSameModel = getChatModelId(currentChat()) === activeEngMid;
    if ((state === "reading" || state === "generating") && live.prompt_tokens && curViewSameModel && (!streamingChatId || activeChatId === streamingChatId)) {
      if (streamLiveState && (!streamingChatId || streamLiveState.chatId === streamingChatId)) {
        streamLiveState.promptTok = live.prompt_tokens;
        streamLiveState.metricsGenTok = live.generated || 0;
        streamLiveState.charsSinceMetrics = 0;
        streamLiveState.lastPaintMs = performance.now();
      }
      updateHeaderCtx((live.prompt_tokens || 0) + (live.generated || 0));
    } else if (!(abortCtrl && streamingChatId && activeChatId === streamingChatId && streamLiveState && streamLiveState.promptTok > 0)) {
      if (curViewSameModel && !exactHeaderCtx && state !== "offline" && state !== "starting") {
        requestExactHeaderCtx({ immediate: true });
      }
      updateHeaderCtx(null);
    }

    // Sync live.phase into header pill, active stream indicator, and Live Log!
    // Use per-phase token count (`live.phase_tokens`) so tool calls / replies don't include prior thinking tokens.
    const phaseTxt = live.phase || "";
    const genTotal = Number(live.generated) || 0;
    let phaseTok = 0;
    if (live.phase_tokens != null) {
      phaseTok = Math.max(0, Number(live.phase_tokens) || 0);
      _fallbackPhaseName = phaseTxt;
      _fallbackPhaseBaseGen = Math.max(0, genTotal - phaseTok);
    } else if (phaseTxt && genTotal > 0) {
      if (genTotal < _fallbackPhaseBaseGen) _fallbackPhaseBaseGen = 0;
      if (phaseTxt !== _fallbackPhaseName) {
        if (phaseTxt !== "tool call complete") {
          _fallbackPhaseBaseGen = _fallbackPhaseName ? genTotal : 0;
        }
        _fallbackPhaseName = phaseTxt;
      }
      phaseTok = Math.max(0, genTotal - _fallbackPhaseBaseGen);
    } else {
      _fallbackPhaseName = "";
      _fallbackPhaseBaseGen = 0;
    }

    if (phaseTxt && phaseTxt !== lastLoggedPhase) {
      lastLoggedPhase = phaseTxt;
      const logMeta = phaseTok > 0
        ? ` (${fmt(phaseTok)} tok, ${fmt(live.tok_s, 1)} t/s)`
        : (genTotal > 0 && live.tok_s != null ? ` (${fmt(live.tok_s, 1)} t/s)` : "");
      addLog("phase", `${phaseTxt}${logMeta}`);
    } else if (!phaseTxt && lastLoggedPhase) {
      lastLoggedPhase = "";
    }
    if (activeStreamDom && phaseTxt) {
      const tokPart = phaseTok > 0 ? ` · ${fmt(phaseTok)} tok` : "";
      const tpsPart = (live.tok_s != null && genTotal > 0) ? ` · ${fmt(live.tok_s, 1)} t/s` : "";
      const fullPhase = `${phaseTxt}${tokPart}${tpsPart}`;
      activeStreamDom.livePhaseSpan.textContent = fullPhase;
      if (streamingChatId && activeChatId !== streamingChatId) {
        const sc = chats.find((x) => x.id === streamingChatId);
        const bTxt = $("bg-stream-txt");
        if (bTxt) bTxt.textContent = t("chat.bgActive", { model: activeModelShortName(sc), title: sc?.title || t("chat.newTitle"), phase: fullPhase });
      }
    }

    $("state-pill").dataset.state = state;
    const stateMap = {
      idle: t("top.idle"),
      generating: t("top.busy"),
      reading: t("top.busy"),
      unloaded: t("top.unloaded"),
      offline: t("top.offline"),
    };
    $("state-text").textContent = phaseTxt ? phaseTxt : (stateMap[state] || (state.charAt(0).toUpperCase() + state.slice(1)));
    $("state-pill").title = phaseTxt || state;
    $("unload-btn").disabled = false;
    const isUnloadedNow = state === "unloaded";
    $("unload-btn").textContent = isUnloadedNow ? t("top.btnLoadModel") : t("top.btnUnload");
    $("unload-btn").title = isUnloadedNow ? t("top.loadModelTitle") : t("top.unloadModelTitle");

    const newest = reqs.length ? reqs[0] : null;
    const decTps = live.tok_s ?? live.tok_s_mean ?? newest?.decode_tok_s ?? null;
    const preTps = live.prefill_tok_s_mean ?? (newest && newest.prompt_ms > 0 ? Math.max(0, (newest.prompt_tokens || 0) - (newest.reused || 0)) / (newest.prompt_ms / 1000) : null);

    const pcSt = window.PcSetupUI && typeof window.PcSetupUI.getState === "function" ? window.PcSetupUI.getState() : null;
    const snapUsableMib = pcSt && pcSt.hw_snapshot && pcSt.hw_snapshot.vram_summary && pcSt.hw_snapshot.vram_summary.usable_mib
      ? Number(pcSt.hw_snapshot.vram_summary.usable_mib)
      : 0;
    const vramTotBytes = snapUsableMib > 0 ? snapUsableMib * 1048576 : (hw.gpu_mem_total || 0);
    const vramUsedMib = hw.gpu_mem_used != null ? Math.round(hw.gpu_mem_used / 1048576) : null;
    const vramFreeMib = (vramUsedMib != null && vramTotBytes > 0) ? Math.max(0, Math.round(vramTotBytes / 1048576) - vramUsedMib) : null;
    const gUnit = unitGib();
    const mUnit = unitMib();

    $("hdr-vram").textContent = hw.gpu_mem_used != null ? `${gb(hw.gpu_mem_used, 2)}/${gb(vramTotBytes, 2)} ${gUnit}` : "–";
    $("hdr-tps").textContent = decTps != null ? `${fmt(decTps, 1)} t/s` : "–";

    // Monitor cards (strict binary GiB / MiB)
    $("mon-model-sub").textContent = `${eng.model || "No model"} · ${eng.max_context ? fmt(eng.max_context) + " ctx" : ""} · engine ${eng.version || eng.engine || "–"}${st.gpu_name ? " · " + st.gpu_name : ""}`;
    $("m-decode").textContent = decTps != null ? fmt(decTps, 1) : "–";
    $("m-decode-sub").textContent = `${t("ypc.mean")}: ${fmt(live.tok_s_mean, 1)} t/s · ${t("ypc.prefill")}: ${preTps != null ? fmt(preTps, 1) + " t/s" : "–"}`;
    $("m-vram").textContent = hw.gpu_mem_used != null ? gb(hw.gpu_mem_used, 2) : "–";
    $("m-vram-tot").textContent = vramTotBytes ? `/ ${gb(vramTotBytes, 2)} ${gUnit}` : gUnit;
    const expBase = eng.expert_slots ? `${fmt(eng.expert_slots)} / ${fmt(eng.experts)} ${t("ypc.expertsInVram")}` : "";
    const freePart = vramFreeMib != null ? `${t("ypc.freeApprox")} ~${fmt(vramFreeMib)} ${mUnit}` : "";
    $("m-experts").textContent = [expBase, freePart].filter(Boolean).join(" · ") || "–";

    $("m-ram").textContent = hw.ram_used != null ? gb(hw.ram_used, 1) : "–";
    $("m-ram-tot").textContent = hw.ram_total ? `/ ${gb(hw.ram_total, 2)} ${gUnit}` : gUnit;
    $("m-swap").textContent = hw.swap_used != null ? `${t("ypc.swapLabel")}: ${fmt(Math.round(hw.swap_used / (1024 ** 2)))} ${mUnit}` : "–";

    $("m-gpu").textContent = hw.gpu_util != null ? fmt(hw.gpu_util) : "–";
    $("m-temp-pwr").textContent = hw.gpu_temp != null ? `${fmt(hw.gpu_temp)}°C · ${fmt(hw.gpu_power)} W${hw.gpu_power_limit ? ` / ${fmt(hw.gpu_power_limit)} W ${t("ypc.limit")}` : ""}` : "–";

    const gen = hw.gpu_pcie_gen_max || hw.gpu_pcie_gen;
    $("m-pcie").textContent = gen ? `Gen${gen} x${hw.gpu_pcie_width || "?"}` : "–";
    $("m-disk").textContent = hw.disk_read_mb != null ? `${t("ypc.diskRead")} ${fmt(hw.disk_read_mb, 1)} / ${t("ypc.diskWrite")} ${fmt(hw.disk_write_mb, 1)} ${mUnit}/s` : "–";

    const mtpPct = tot.drafts_offered > 0 ? (tot.drafts_accepted / tot.drafts_offered) * 100 : null;
    $("m-mtp").textContent = mtpPct != null ? fmt(mtpPct, 1) : "–";
    $("m-mtp-sub").textContent = `${fmt(tot.requests)} ${t("ypc.reqs")} · ${fmt(tot.output_tokens)} ${t("ypc.outTok")} · ${fmt(tot.drafts_accepted)}/${fmt(tot.drafts_offered)} ${t("ypc.drafts")}`;

    $("m-cpu").textContent = hw.cpu != null ? fmt(hw.cpu, 1) : "–";
    $("m-cpu-sub").textContent = st.cores ? `${st.cores} ${t("ypc.cores")} · ${st.threads} ${t("ypc.threads")}` : `${eng.pool_workers || "–"} pool workers`;

    const ctxMax = eng.max_context || 0;
    const ctxUsed = live.prompt_tokens ? (live.prompt_tokens + (live.generated || 0)) : (newest ? (newest.prompt_tokens || 0) + (newest.output_tokens || 0) : 0);
    const pct = ctxMax > 0 ? Math.min(100, Math.round((ctxUsed / ctxMax) * 100)) : 0;
    $("m-ctx-pct").textContent = pct;
    $("m-ctx-sub").textContent = ctxMax ? `${fmt(ctxUsed)} / ${fmt(ctxMax)} ${t("ypc.tokens")}` : "–";
    $("m-ctx-bar").style.width = pct + "%";

    if (reqs.length) {
      $("m-req-body").innerHTML = reqs.slice(0, 20).map((q) => {
        const dt = q.duration_s != null ? `${fmt(q.duration_s, 1)}s` : "–";
        const pt = q.prompt_ms > 0 ? `${fmt(Math.max(0, (q.prompt_tokens || 0) - (q.reused || 0)) / (q.prompt_ms / 1000), 1)} t/s` : "–";
        const gt = q.decode_tok_s != null ? `${fmt(q.decode_tok_s, 1)} t/s` : (q.decode_ms > 0 ? `${fmt((q.output_tokens || 0) / (q.decode_ms / 1000), 1)} t/s` : "–");
        const hit = q.hit_rate != null ? `${fmt(q.hit_rate * 100, 1)}%` : "–";
        const tm = q.time ? new Date(q.time * 1000).toLocaleTimeString() : "–";
        return `<tr><td>${esc(tm)}</td><td>${esc(q.finish || "ok")}</td><td>${fmt(q.prompt_tokens)}</td><td>${fmt(q.reused)}</td><td>${fmt(q.output_tokens)}</td><td>${pt}</td><td>${gt}</td><td>${hit}</td><td>${dt}</td></tr>`;
      }).join("");
    }
  } catch {
    // Check if EngineManager is currently auto-starting PolyStrata
    let starting = false;
    try {
      const es = await (await fetch("/local-engine/status", { cache: "no-store" })).json();
      if (es.mode && !$("engine-mode-select").dataset.userPicked && $("engine-mode-select").value !== es.mode) {
        $("engine-mode-select").value = es.mode;
        if ($("mcp-cfg-mode")) $("mcp-cfg-mode").value = es.mode;
        syncControls();
        renderBuiltinToolsGrid();
        refreshAssembledPrompt(currentChat(), { force: true });
      }
      if (es.mode && window.PcSetupUI && typeof window.PcSetupUI.setActiveMode === "function") {
        window.PcSetupUI.setActiveMode(es.mode);
      }
      starting = !!es.starting;
    } catch {}
    currentServerState = starting ? "starting" : "offline";
    $("state-pill").dataset.state = starting ? "reading" : "offline";
    const startingTxt = isRu() ? `Загрузка ${activeEngineModelShortName()}…` : `Loading ${activeEngineModelShortName()}…`;
    $("state-text").textContent = starting ? startingTxt : t("top.offline");
    $("unload-btn").disabled = starting;
    $("unload-btn").textContent = starting ? t("top.btnStarting") : t("top.btnLoadModel");
    $("unload-btn").title = t("top.loadModelTitle");
    $("hdr-vram").textContent = "–";
    $("hdr-tps").textContent = "–";
  }
}

$("engine-mode-select").addEventListener("change", async (e) => {
  e.target.dataset.userPicked = "1";
  const mode = e.target.value;
  $("mcp-cfg-mode").value = mode;
  if (window.PcSetupUI && typeof window.PcSetupUI.setActiveMode === "function") {
    window.PcSetupUI.setActiveMode(mode);
  }
  syncControls();
  updateHeaderCtx(null);
  renderBuiltinToolsGrid();
  if ($("tools-popover") && !$("tools-popover").hidden) renderToolsPopover();
  loadMcpConfig();
  refreshAssembledPrompt(currentChat(), { force: true });
  if (currentServerState !== "offline" && currentServerState !== "starting" && currentServerState !== "unloaded") {
    toast(isRu() ? `Переключение профиля движка на ${mode}…` : `Switching engine profile to ${mode}…`);
    addLog("info", `Switching engine mode -> ${mode}`);
    await fetch("/local-engine/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode }) });
    setTimeout(() => { pollTelemetry(); loadMcp(); loadConfig(); }, 2000);
  }
});

$("unload-btn").addEventListener("click", async () => {
  const ru = isRu();
  if (currentServerState === "offline" || currentServerState === "unloaded") {
    const c = currentChat();
    const targetMid = getChatModelId(c);
    const targetVid = getChatVariantId(c);
    if (!(await ensureModelConfiguredOrPrompt(targetMid, targetVid))) {
      return;
    }
    const resolvedVid = getChatVariantId(c);
    const vMeta = getVariantMetaById(resolvedVid, targetMid);
    const niceLbl = (vMeta && (vMeta.display_label || vMeta.label)) || getModelMetaById(targetMid).label;
    const mode = $("engine-mode-select")?.value || "coding";
    $("unload-btn").disabled = true;
    $("unload-btn").textContent = t("top.btnStarting");
    try {
      const sameAsUnloaded = (currentServerState === "unloaded")
        && (targetMid === getActiveEngineModelId())
        && (!resolvedVid || !getActiveEngineVariantId() || resolvedVid === getActiveEngineVariantId());
      if (sameAsUnloaded) {
        const r = await fetch("/load", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        if (!r.ok) throw new Error("HTTP " + r.status);
        toast(ru ? `Загрузка ${niceLbl}…` : `Loading ${niceLbl}…`, "ok");
        addLog("info", `Loading unloaded model -> ${niceLbl}`);
      } else {
        const r = await fetch("/local-switch-model", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            model_id: targetMid,
            variant_id: resolvedVid,
            mode,
            restart_if_running: true,
            start_if_offline: true,
            force_restart: true,
          }),
        });
        const b = await r.json().catch(() => ({}));
        if (!r.ok || !b.ok) throw new Error((!ru && b.error_en) || b.error || (ru ? "Не удалось загрузить модель" : "Failed to load model"));
        if (b.state && window.PcSetupUI && typeof window.PcSetupUI.applyExternalState === "function") {
          window.PcSetupUI.applyExternalState(b.state);
        }
        serverModelArch = (vMeta && vMeta.arch) || serverModelArch;
        const modeCtx = b.state && b.state.context_controls && b.state.context_controls[mode];
        if (modeCtx && modeCtx.current_ctx) serverMaxCtx = modeCtx.current_ctx;
        toast(ru ? `Загрузка ${niceLbl}…` : `Loading ${niceLbl}…`, "ok");
        addLog("info", `Manual load model -> ${resolvedVid || targetMid} (${mode})`);
      }
      setTimeout(pollTelemetry, 700);
    } catch (e) {
      toast((ru ? "Ошибка загрузки модели: " : "Load failed: ") + e.message, "err");
      $("unload-btn").disabled = false;
      $("unload-btn").textContent = t("top.btnLoadModel");
    }
    return;
  }
  $("unload-btn").disabled = true;
  try {
    const r = await fetch("/unload", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    if (!r.ok) throw new Error("HTTP " + r.status);
    toast(ru ? "Модель выгружена из памяти" : "Model unloaded from memory", "ok");
    addLog("info", "Model unloaded from VRAM.");
    setTimeout(pollTelemetry, 600);
  } catch (e) {
    toast((ru ? "Ошибка выгрузки: " : "Unload failed: ") + e.message, "err");
    $("unload-btn").disabled = false;
  }
});

function syncTopbarModelSelect() {
  const sel = $("model-select");
  if (!sel) return;
  const configuredVars = getConfiguredVariants();
  const c = currentChat();
  const chatBaseMid = getChatModelId(c);
  const selectedVid = getChatVariantId(c);
  const baseMeta = getModelMetaById(chatBaseMid);
  const ru = isRu();

  const parts = [];
  const hasSelectedInCfg = Boolean(selectedVid && configuredVars.some((v) => v && v.id === selectedVid));
  if (!hasSelectedInCfg && chatBaseMid) {
    const fallbackVal = selectedVid || chatBaseMid;
    parts.push(`<option value="${esc(fallbackVal)}" selected>${esc(baseMeta.label)} (${esc(ru ? "не настроена" : "not configured")})</option>`);
  }

  for (const v of configuredVars) {
    if (!v) continue;
    const isSel = v.id === selectedVid;
    parts.push(`<option value="${esc(v.id)}"${isSel ? " selected" : ""}>${esc(v.display_label || v.label)}</option>`);
  }

  if (configuredVars.length > 0) {
    parts.push(`<option value="__add_variant__">+ ${esc(ru ? "Добавить сборку…" : "Add build…")}</option>`);
  } else {
    parts.push(`<option value="__add_variant__">+ ${esc(ru ? `Настроить ${baseMeta.short_label}…` : `Configure ${baseMeta.short_label}…`)}</option>`);
  }

  sel.hidden = configuredVars.length === 0 && !chatBaseMid;
  const html = parts.join("");
  if (sel.innerHTML !== html) sel.innerHTML = html;
  if (selectedVid && hasSelectedInCfg && sel.value !== selectedVid) {
    sel.value = selectedVid;
  }

  const busyLocked = isSwitchingModel || !!abortCtrl;
  sel.disabled = busyLocked;
  sel.classList.toggle("is-locked", busyLocked);
  sel.title = ru
    ? `Смена сборок (квантов, файнтьюнов, расцензоров) ${baseMeta.label} на лету`
    : `Switch ${baseMeta.label} builds (quants, finetunes, uncensored) on the fly`;
}

async function ensureModelConfiguredOrPrompt(targetModelId, targetVariantId = "") {
  const configured = getConfiguredVariants();
  if (configured.some((v) => v && v.model_id === targetModelId)) return true;
  // Re-check disk once in case model files were restored without reloading UI
  try {
    const r = await fetch("/local-setup-state", { cache: "no-store" });
    if (r.ok) {
      const st = await r.json();
      if (st && window.PcSetupUI && typeof window.PcSetupUI.applyExternalState === "function") {
        window.PcSetupUI.applyExternalState(st);
      }
      syncTopbarModelSelect();
      const freshVars = (st && Array.isArray(st.configured_variants)) ? st.configured_variants : [];
      const freshModels = (st && Array.isArray(st.configured_models)) ? st.configured_models : [];
      if (freshVars.some((v) => v && v.model_id === targetModelId) || freshModels.some((m) => m && m.id === targetModelId)) {
        return true;
      }
    }
  } catch {}
  const meta = getModelMetaById(targetModelId);
  toast(
    isRu()
      ? `Модель ${meta.label} не найдена или не настроена – укажи путь к файлу или нажми Отмена`
      : `${meta.label} is missing or not configured — select its file or press Cancel`,
    "err"
  );
  if (window.PcSetupUI && typeof window.PcSetupUI.openModelsModal === "function") {
    window.PcSetupUI.openModelsModal(targetModelId, {
      variantId: targetVariantId || "",
      missingPrompt: { fromChat: true, modelId: targetModelId, variantId: targetVariantId || "" },
    });
  }
  return false;
}

async function ensureEngineReadyForModel(targetModelId, targetVariantId, setPhaseFn, signal) {
  const allVars = getConfiguredVariants();
  const sameCoreVars = allVars.filter((v) => v && v.model_id === targetModelId);
  let resolvedVid = "";
  if (targetVariantId && sameCoreVars.some((v) => v.id === targetVariantId)) {
    resolvedVid = targetVariantId;
  } else if (sameCoreVars.length) {
    resolvedVid = (sameCoreVars.find((v) => v.active) || sameCoreVars[0]).id;
  }
  const vMeta = getVariantMetaById(resolvedVid, targetModelId);
  const meta = getModelMetaById(targetModelId);
  const activeEngMid = getActiveEngineModelId();
  const activeEngVid = getActiveEngineVariantId();
  const liveMid = inferModelIdFromLiveName(serverModelName);
  const isOfflineOrStarting = (currentServerState === "offline" || currentServerState === "starting");
  const isUnloaded = (currentServerState === "unloaded");
  const needsSwitch = (targetModelId !== activeEngMid)
    || Boolean(resolvedVid && activeEngVid && resolvedVid !== activeEngVid)
    || (!isOfflineOrStarting && !isUnloaded && liveMid && liveMid !== targetModelId);
  if (!needsSwitch && !isOfflineOrStarting && !isUnloaded) return false;

  const mode = $("engine-mode-select")?.value || "coding";
  const niceLabel = (vMeta && vMeta.variant_name && sameCoreVars.length > 1)
    ? `${meta.short_label} (${vMeta.variant_name})`
    : meta.short_label;
  if (needsSwitch || isOfflineOrStarting) {
    setPhaseFn(
      needsSwitch
        ? (isRu() ? `Переключение на ${niceLabel}…` : `Switching to ${niceLabel}…`)
        : (isRu() ? `Загрузка ${niceLabel}…` : `Loading ${niceLabel}…`)
    );
    addLog("info", `Auto-loading engine model -> ${resolvedVid || targetModelId} (${mode})`);
    const sr = await fetch("/local-switch-model", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model_id: targetModelId,
        variant_id: resolvedVid,
        mode,
        restart_if_running: true,
        start_if_offline: true,
        force_restart: needsSwitch,
      }),
      signal,
    });
    const sj = await sr.json().catch(() => ({}));
    if (!sr.ok || !sj.ok) {
      if (sj.not_configured && window.PcSetupUI && typeof window.PcSetupUI.openModelsModal === "function") {
        window.PcSetupUI.openModelsModal(targetModelId, {
          variantId: resolvedVid,
          missingPrompt: { fromChat: true, modelId: targetModelId, variantId: resolvedVid },
        });
      }
      throw new Error((!isRu() && sj.error_en) || sj.error || "Failed to load model");
    }
    if (sj.state && window.PcSetupUI && typeof window.PcSetupUI.applyExternalState === "function") {
      window.PcSetupUI.applyExternalState(sj.state);
    }
    serverModelArch = meta.arch || serverModelArch;
    const modeCtx = sj.state && sj.state.context_controls && sj.state.context_controls[mode];
    if (modeCtx && modeCtx.current_ctx) serverMaxCtx = modeCtx.current_ctx;
    syncControls();
    renderSidebar();
  } else if (isUnloaded) {
    setPhaseFn(isRu() ? `Загрузка ${niceLabel}…` : `Loading ${niceLabel}…`);
    addLog("info", `Model unloaded — auto-loading ${vMeta.display_label || meta.label}…`);
    const lr = await fetch("/load", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
      signal,
    });
    if (!lr.ok) throw new Error(`Load failed (HTTP ${lr.status})`);
  }

  for (let w = 0; w < 90; w++) {
    if (signal && signal.aborted) throw Object.assign(new Error("aborted"), { name: "AbortError" });
    const st = await (await fetch("/local-engine/status", { cache: "no-store" })).json();
    const midOk = !st.model_id || st.model_id === targetModelId;
    const vidOk = !resolvedVid || !st.variant_id || st.variant_id === resolvedVid;
    const loadedOk = (st.loaded === undefined) ? true : !!st.loaded;
    if (st.ready && loadedOk && !st.starting && midOk && vidOk) break;
    if (!st.starting && st.error) throw new Error(st.error);
    setPhaseFn(
      isRu()
        ? `Загрузка ${niceLabel} (${st.mode || mode})… ${w + 1} с`
        : `Loading ${niceLabel} (${st.mode || mode})… ${w + 1}s`
    );
    await new Promise((res) => setTimeout(res, 1000));
  }
  await pollTelemetry();
  await Promise.allSettled([loadConfig(), loadMcp()]);
  return true;
}

$("model-select").addEventListener("change", async (e) => {
  const c = currentChat();
  const hasMsgs = Boolean(c && Array.isArray(c.messages) && c.messages.length > 0);
  const chatBaseMid = getChatModelId(c);
  if (abortCtrl || isSwitchingModel) {
    syncTopbarModelSelect();
    return;
  }
  const nextVal = e.target.value;
  if (nextVal === "__add_variant__") {
    syncTopbarModelSelect();
    if (window.PcSetupUI && typeof window.PcSetupUI.openModelsModal === "function") {
      window.PcSetupUI.openModelsModal(hasMsgs ? chatBaseMid : getChatModelId(c), { createNew: true });
    }
    return;
  }

  const nextVar = getConfiguredVariants().find((v) => v && v.id === nextVal);
  if (!nextVar) {
    syncTopbarModelSelect();
    return;
  }

  const prevDraftMid = draftSelectedModelId;
  const prevDraftVid = draftSelectedVariantId;
  const prevChatMid = c ? c.model_id : null;
  const prevChatVid = c ? c.variant_id : null;

  if (hasMsgs && c) {
    c.variant_id = nextVar.id;
    saveChats();
  } else {
    draftSelectedModelId = nextVar.model_id;
    draftSelectedVariantId = nextVar.id;
    saveLastNewChatModelPref(nextVar.model_id, nextVar.id);
    if (c && !c.messages.length) {
      c.model_id = nextVar.model_id;
      c.variant_id = nextVar.id;
    }
  }

  serverModelArch = nextVar.arch || serverModelArch;
  exactHeaderCtx = null;
  isSwitchingModel = true;
  syncTopbarModelSelect();
  syncControls();
  updateHeaderCtx(null);
  if (!hasMsgs) renderMessages();
  addLog("info", `Switching active build -> ${nextVar.display_label || nextVar.label} (${nextVar.id})`);
  try {
    const r = await fetch("/local-switch-model", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model_id: nextVar.model_id,
        variant_id: nextVar.id,
        mode: currentEngineMode(),
        restart_if_running: true,
        start_if_offline: false,
      }),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok || !data.ok) {
      if (hasMsgs && c) {
        c.variant_id = prevChatVid;
        saveChats();
      } else {
        draftSelectedModelId = prevDraftMid;
        draftSelectedVariantId = prevDraftVid;
        if (c && !c.messages.length) {
          c.model_id = prevChatMid || getActiveEngineModelId();
          c.variant_id = prevChatVid || getActiveEngineVariantId();
        }
      }
      toast((!isRu() && data.error_en) || data.error || (isRu() ? "Не удалось переключить сборку" : "Switch failed"), "err");
      if (data.not_configured && window.PcSetupUI && typeof window.PcSetupUI.openModelsModal === "function") {
        window.PcSetupUI.openModelsModal(nextVar.model_id, {
          variantId: nextVar.id,
          missingPrompt: { fromChat: true, modelId: nextVar.model_id, variantId: nextVar.id },
        });
      }
      return;
    }
    if (data.state && window.PcSetupUI && typeof window.PcSetupUI.applyExternalState === "function") {
      window.PcSetupUI.applyExternalState(data.state);
    }
    const mode = currentEngineMode();
    const cc = data.state && data.state.context_controls && data.state.context_controls[mode];
    if (cc && cc.current_ctx) serverMaxCtx = cc.current_ctx;
    const lbl = nextVar.display_label || nextVar.label;
    toast(
      data.restarted
        ? (isRu() ? `Переключение на ${lbl} – перезапуск движка…` : `Switching to ${lbl} — restarting engine…`)
        : (isRu() ? `Выбрана ${lbl} (загрузится при сообщении или по кнопке «Загрузить модель»)` : `Selected ${lbl} (loads on message or via «Load model»)`),
      "ok"
    );
    renderSidebar();
    pollTelemetry();
    setTimeout(() => { loadMcp(); loadConfig(); }, 1800);
  } catch (err) {
    if (hasMsgs && c) {
      c.variant_id = prevChatVid;
      saveChats();
    } else {
      draftSelectedModelId = prevDraftMid;
      draftSelectedVariantId = prevDraftVid;
      if (c && !c.messages.length) {
        c.model_id = prevChatMid || getActiveEngineModelId();
        c.variant_id = prevChatVid || getActiveEngineVariantId();
      }
    }
    toast((isRu() ? "Ошибка переключения: " : "Switch failed: ") + err.message, "err");
  } finally {
    isSwitchingModel = false;
    syncTopbarModelSelect();
    syncControls();
    updateHeaderCtx(null);
    if (!hasMsgs) renderMessages();
  }
});

const MCP_TEMPLATES = {
  blender: { name: "blender", cmd: "uvx", args: "mcp-for-blender --port 9877" },
  fetch:   { name: "fetch",   cmd: "uvx", args: "mcp-server-fetch" },
};
document.querySelectorAll("[data-mcp-tpl]").forEach((b) => {
  b.addEventListener("click", () => {
    const tpl = MCP_TEMPLATES[b.dataset.mcpTpl];
    if (!tpl) return;
    $("mcp-add-name").value = tpl.name;
    $("mcp-add-cmd").value = tpl.cmd;
    $("mcp-add-args").value = tpl.args;
  });
});

// Antigravity-style 0.7s delayed hover tooltip pill for [data-hover-tip-key] / [data-hover-tip]
(function initDelayedHoverTip() {
  const tipEl = $("poly-hover-tip");
  if (!tipEl) return;
  let tipTimer = null;
  let activeTarget = null;

  const hideTip = () => {
    clearTimeout(tipTimer);
    tipTimer = null;
    activeTarget = null;
    tipEl.hidden = true;
  };

  const showTipFor = (el) => {
    if (!el || !document.body.contains(el)) return;
    const key = el.getAttribute("data-hover-tip-key");
    const raw = key ? t(key) : (el.getAttribute("data-hover-tip") || "");
    if (!raw) return;
    tipEl.textContent = raw;
    tipEl.hidden = false;
    const rect = el.getBoundingClientRect();
    const tw = tipEl.offsetWidth || 240;
    const th = tipEl.offsetHeight || 40;
    let left = rect.left + rect.width / 2 - tw / 2;
    left = Math.max(12, Math.min(left, window.innerWidth - tw - 12));
    let top = rect.top - th - 8;
    if (top < 12) top = rect.bottom + 8;
    tipEl.style.left = `${Math.round(left)}px`;
    tipEl.style.top = `${Math.round(top)}px`;
  };

  document.addEventListener("mouseover", (e) => {
    const el = e.target && e.target.closest ? e.target.closest("[data-hover-tip-key], [data-hover-tip]") : null;
    if (el === activeTarget) return;
    hideTip();
    if (!el) return;
    activeTarget = el;
    tipTimer = setTimeout(() => {
      if (activeTarget === el) showTipFor(el);
    }, 700);
  });
  document.addEventListener("mouseout", (e) => {
    if (!activeTarget) return;
    const rel = e.relatedTarget;
    if (rel && activeTarget.contains(rel)) return;
    hideTip();
  });
  document.addEventListener("mousedown", hideTip, true);
  document.addEventListener("scroll", hideTip, true);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") hideTip(); });
})();

function renderBuiltinToolsGrid() {
  const grid = $("mcp-builtin-grid");
  if (!grid) return;
  const mode = ($("mcp-cfg-mode") && $("mcp-cfg-mode").value) || currentEngineMode();
  const mt = getModeTools(mode);
  const ru = isRu();
  const tokUnit = t("chat.tokShort");
  grid.innerHTML = BUILTIN_GROUP_META.map((g) => {
    const on = mt.builtin.includes(g.id);
    const tok = Number(perGroupTokCache.builtin?.[g.id]) || g.defaultTok;
    const chips = g.tools.map((tn) => `<span class="tool-chip">${esc(tn)}</span>`).join("");
    return `<div class="card builtin-card">
        <div class="builtin-card-head">
          <div style="min-width:0; flex:1;">
            <div style="display:flex; align-items:center; gap:7px; flex-wrap:wrap;">
              <strong style="font-size:13.5px;">${esc(ru ? g.labelRu : g.labelEn)}</strong>
              <span class="badge ${on ? "badge-ok" : ""}">${g.count} ${ru ? "инстр." : "tools"} · ~${fmt(tok)} ${esc(tokUnit)}</span>
            </div>
            <div style="font-size:12px; color:var(--ink-muted); margin-top:4px;">${esc(ru ? g.descRu : g.descEn)}</div>
          </div>
          <label class="poly-switch">
            <input type="checkbox" data-builtin-card-toggle="${esc(g.id)}"${on ? " checked" : ""}>
            <span class="poly-switch-track"></span>
          </label>
        </div>
        <div class="tool-chips">${chips}</div>
      </div>`;
  }).join("");
  grid.querySelectorAll("[data-builtin-card-toggle]").forEach((inp) => {
    inp.addEventListener("change", () => toggleBuiltinGroup(inp.dataset.builtinCardToggle, !!inp.checked, mode));
  });
}

async function loadMcpConfig() {
  renderBuiltinToolsGrid();
  try {
    const r = await fetch("/local-mcp-config", { cache: "no-store" });
    if (!r.ok) return;
    const all = await r.json();
    configuredMcpByMode = all || configuredMcpByMode;
    mcpConfigLoaded = true;
    // Prune stale/removed external MCP names (e.g. old git/memory) from saved localStorage prefs
    let prunedAny = false;
    for (const mk of ["coding", "blender3d"]) {
      const mt = getModeTools(mk);
      const enabledMap = (configuredMcpByMode[mk] && configuredMcpByMode[mk].enabled) || {};
      const cleaned = (mt.mcp || []).filter((nm) => Object.prototype.hasOwnProperty.call(enabledMap, nm));
      if (cleaned.length !== (mt.mcp || []).length) {
        mt.mcp = cleaned;
        prunedAny = true;
      }
    }
    if (prunedAny) savePrefs();
    const mode = $("mcp-cfg-mode").value || currentEngineMode();
    const cur = all[mode] || { enabled: {}, disabled: {} };
    const rows = [];
    for (const [name, spec] of Object.entries(cur.enabled || {})) {
      rows.push({ name, spec, on: true });
    }
    for (const [name, spec] of Object.entries(cur.disabled || {})) {
      rows.push({ name, spec, on: false });
    }
    if (!rows.length) {
      $("mcp-cfg-list").innerHTML = `<div class="card" style="color:var(--ink-muted); font-size:13px;">${isRu() ? `В профиле <code>${esc(mode)}</code> пока нет внешних MCP-серверов. Встроенные инструменты агента (Файлы, Терминал, Веб) работают выше без MCP.` : `No external MCP servers in <code>${esc(mode)}</code> yet. Built-in agent tools (Files, Terminal, Web) work natively above.`}</div>`;
      return;
    }
    $("mcp-cfg-list").innerHTML = rows.map((row) => {
      const cmdLine = row.spec.url
        ? `HTTP: ${row.spec.url}`
        : `${row.spec.command || ""} ${(row.spec.args || []).join(" ")}`.trim();
      return `<div class="card" style="display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap;">
          <div style="min-width:0; flex:1;">
            <div style="display:flex; align-items:center; gap:8px;">
              <span class="badge ${row.on ? "badge-ok" : ""}">${esc(row.on ? t("mcp.enabled") : t("mcp.disabled"))}</span>
              <strong>${esc(row.name)}</strong>
              <span style="font-size:12px; color:var(--ink-faint);">(${esc(mode)})</span>
            </div>
            <div style="font-family:var(--font-mono); font-size:12px; color:var(--ink-muted); margin-top:4px; overflow:hidden; text-overflow:ellipsis;">${esc(cmdLine)}</div>
          </div>
          <div style="display:flex; gap:6px;">
            <button type="button" class="btn" data-mcp-toggle="${esc(row.name)}">${esc(row.on ? t("mcp.btnDisable") : t("mcp.btnEnable"))}</button>
            <button type="button" class="btn btn-danger" data-mcp-del="${esc(row.name)}">${esc(t("mcp.btnRemove"))}</button>
          </div>
        </div>`;
    }).join("");
    syncControls();
  } catch {}
}

async function mutateMcpConfig(payload) {
  const r = await fetch("/local-mcp-config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const j = await r.json();
  if (!r.ok || !j.ok) throw new Error(j.error || "Failed");
  // Sync per-mode selection list cleanly
  const mode = payload.mode || currentEngineMode();
  const mt = getModeTools(mode);
  const enabledNames = Object.keys(j.enabled || {});
  if (payload.action === "add" && payload.name && !mt.mcp.includes(payload.name)) {
    mt.mcp = [...mt.mcp, payload.name].sort();
  } else if (payload.action === "delete") {
    mt.mcp = mt.mcp.filter((x) => x !== payload.name);
  } else if (payload.action === "toggle") {
    if (enabledNames.includes(payload.name)) {
      if (!mt.mcp.includes(payload.name)) mt.mcp = [...mt.mcp, payload.name].sort();
    } else {
      mt.mcp = mt.mcp.filter((x) => x !== payload.name);
    }
  }
  savePrefs();
  await loadMcpConfig();
  if (j.hot_reloaded) {
    toast(isRu() ? "Внешние MCP применены на горячую (GPU не перезапускался)" : "External MCP hot-reloaded (no GPU restart)", "ok");
    setTimeout(loadMcp, 400);
  } else {
    toast(isRu() ? "Конфиг MCP сохранён – нажми «Применить (без перезапуска GPU)»" : "MCP config saved — click 'Apply (No GPU Restart)'", "ok");
  }
  refreshAssembledPrompt(currentChat(), { force: true });
}

$("mcp-cfg-mode").addEventListener("change", loadMcpConfig);
$("mcp-add-btn").addEventListener("click", async () => {
  const mode = $("mcp-cfg-mode").value;
  const name = $("mcp-add-name").value.trim();
  const cmdOrUrl = $("mcp-add-cmd").value.trim();
  const argsRaw = $("mcp-add-args").value.trim();
  const isUrl = /^https?:\/\//i.test(cmdOrUrl);
  const args = argsRaw ? argsRaw.match(/(?:[^\s"]+|"[^"]*")+/g).map((s) => s.replace(/^"|"$/g, "")) : [];
  try {
    const payload = isUrl
      ? { mode, action: "add", name, url: cmdOrUrl }
      : { mode, action: "add", name, command: cmdOrUrl, args };
    await mutateMcpConfig(payload);
    $("mcp-add-name").value = ""; $("mcp-add-cmd").value = ""; $("mcp-add-args").value = "";
  } catch (e) { toast(e.message, "err"); }
});
$("mcp-cfg-list").addEventListener("click", async (e) => {
  const mode = $("mcp-cfg-mode").value;
  const tog = e.target.closest("[data-mcp-toggle]");
  if (tog) { try { await mutateMcpConfig({ mode, action: "toggle", name: tog.dataset.mcpToggle }); } catch (err) { toast(err.message, "err"); } return; }
  const del = e.target.closest("[data-mcp-del]");
  if (del) { try { await mutateMcpConfig({ mode, action: "delete", name: del.dataset.mcpDel }); } catch (err) { toast(err.message, "err"); } }
});
$("mcp-apply-restart-btn").addEventListener("click", async () => {
  const mode = $("mcp-cfg-mode").value;
  const activeMode = currentEngineMode();
  if (currentServerState !== "offline" && currentServerState !== "starting" && mode === activeMode) {
    try {
      const r = await fetch("/mcp/reload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j.ok) throw new Error(j.error?.message || j.error || ("HTTP " + r.status));
      toast(isRu() ? "Внешние MCP перезагружены на горячую (GPU остался в VRAM)" : "External MCP hot-reloaded (GPU stayed warm in VRAM)", "ok");
      addLog("mcp", `Hot-reloaded external MCP servers (${mode}) without GPU restart.`);
      setTimeout(() => { loadMcp(); requestExactHeaderCtx({ immediate: true, wantBreakdown: true }); }, 400);
      return;
    } catch (err) {
      toast(String(err.message || err), "err");
      return;
    }
  }
  $("engine-mode-select").value = mode;
  toast(isRu() ? `Запуск PolyStrata (${mode}) с обновлёнными MCP…` : `Starting PolyStrata (${mode}) with updated MCP…`);
  await fetch("/local-engine/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode }) });
  setTimeout(() => { pollTelemetry(); loadMcp(); }, 3000);
});

async function loadMcp() {
  loadMcpConfig();
  clearTimeout(mcpRetryTimer);
  try {
    const r = await fetch("/mcp");
    if (!r.ok) throw new Error("no mcp");
    const d = await r.json();
    const allServers = d.servers || [];
    const extServers = Array.isArray(d.external_servers)
      ? d.external_servers
      : allServers.filter((s) => !s.builtin);
    liveMcpServers = extServers;
    mcpToolCount = d.tools || countActiveToolSchemas();
    mcpStarting = extServers.some((s) => s.status === "starting");
    mcpAvailable = true;
    if (mcpStarting) {
      mcpRetryTimer = setTimeout(loadMcp, 2000);
    }
    if (!$("engine-mode-select").dataset.userPicked && extServers.length) {
      const hasBlender = extServers.some((s) => String(s.name || "").toLowerCase() === "blender");
      if (hasBlender && $("engine-mode-select").value !== "blender3d") {
        $("engine-mode-select").value = "blender3d";
        $("mcp-cfg-mode").value = "blender3d";
        refreshAssembledPrompt(currentChat(), { force: true });
      }
    }
    syncControls();
    renderBuiltinToolsGrid();
    if ($("tools-popover") && !$("tools-popover").hidden) renderToolsPopover();
    requestExactHeaderCtx({ immediate: true, wantBreakdown: true });

    const activeCnt = countActiveToolSchemas();
    const readyExt = extServers.filter((s) => s.status === "ready").length;
    if (!extServers.length) {
      $("mcp-summary").textContent = isRu()
        ? `Активно встроенных инструментов: ${activeCnt} · внешних MCP в этой сессии нет`
        : `Built-in tools active: ${activeCnt} · no external MCP servers in this session`;
      $("mcp-list").innerHTML = "";
      return;
    }
    $("mcp-summary").textContent = isRu()
      ? `Активно инструментов: ${activeCnt} · внешние MCP: ${readyExt} из ${extServers.length} подключено`
      : `Active tools: ${activeCnt} · external MCP: ${readyExt} of ${extServers.length} connected`;
    $("mcp-list").innerHTML = extServers.map((s) => {
      const cls = s.status === "ready" ? "badge-ok" : s.status === "failed" ? "badge-err" : "badge-warn";
      const tools = (s.tools || []).map((t) => `<span class="tool-chip" title="${esc(t.description || "")}">${esc(t.tool)}</span>`).join("");
      return `<div class="card mcp-card">
          <div class="mcp-head">
            <span class="badge ${cls}">Live: ${esc(s.status)}</span>
            <strong>${esc(s.name)}</strong>
            <span style="font-size:12.5px; color:var(--ink-muted);">${esc(s.transport || "")} · ${(s.tools || []).length} tools</span>
          </div>
          ${s.error ? `<div style="color:var(--err); font-size:12.5px;">${esc(s.error)}</div>` : ""}
          <div class="tool-chips">${tools}</div>
        </div>`;
    }).join("");
  } catch {
    liveMcpServers = [];
    mcpStarting = false;
    mcpAvailable = true; // Built-in tools remain selectable even when engine is offline!
    syncControls();
    renderBuiltinToolsGrid();
    $("mcp-summary").textContent = isRu()
      ? `Встроенные инструменты готовы (${countActiveToolSchemas()}) · движок офлайн (внешние MCP подключатся при старте)`
      : `Built-in tools ready (${countActiveToolSchemas()}) · engine offline (external MCPs connect on start)`;
    $("mcp-list").innerHTML = "";
  }
}
$("mcp-refresh-btn").addEventListener("click", loadMcp);

let cfgKeys = [];
async function loadConfig() {
  try {
    const r = await fetch("/config");
    if (!r.ok) throw new Error("HTTP " + r.status);
    const c = await r.json();
    cfgKeys = c.keys || [];
    updateServerSamplingFromKeys(cfgKeys);
    $("cfg-file-label").textContent = c.file ? `Active config: ${c.file}` : "PolyStrata run config";
    $("cfg-form").innerHTML = cfgKeys.map((k, i) => {
      const id = `cfg-field-${i}`, v = k.value;
      let ctrl;
      if (k.kind === "bool" || k.kind === "enum") {
        const opts = k.kind === "bool" ? [["true", "on"], ["false", "off"]] : (k.choices || []).map((x) => [x, x]);
        const cur = v == null ? "" : String(v);
        ctrl = `<select class="soft-select" id="${id}"><option value=""${cur === "" ? " selected" : ""}>default</option>` +
          opts.map(([val, lbl]) => `<option value="${esc(val)}"${cur === val ? " selected" : ""}>${esc(lbl)}</option>`).join("") + `</select>`;
      } else {
        const val = v == null ? "" : Array.isArray(v) ? v.join(", ") : String(v);
        ctrl = `<input class="soft-input" id="${id}" ${k.kind === "number" ? 'type="number" step="any" min="0"' : 'type="text"'} value="${esc(val)}" placeholder="default" autocomplete="off">`;
      }
      return `<label for="${id}"><span>${esc(k.help)}</span><code>${esc(k.key)}</code></label>${ctrl}`;
    }).join("");
  } catch {
    $("cfg-form").innerHTML = `<div style="color:var(--ink-muted);">Start PolyStrata first to inspect and edit its run config.</div>`;
  }
}
$("cfg-reload-btn").addEventListener("click", loadConfig);
$("cfg-save-btn").addEventListener("click", async () => {
  const set = {};
  cfgKeys.forEach((k, i) => {
    const el = $(`cfg-field-${i}`);
    if (!el) return;
    const raw = el.value.trim();
    const next = raw === "" ? null : (k.kind === "bool" ? raw === "true" : k.kind === "number" ? Number(raw) : raw);
    const old = Array.isArray(k.value) ? k.value.join(", ") : (k.value ?? null);
    if (JSON.stringify(next) !== JSON.stringify(old)) set[k.key] = next;
  });
  if (!Object.keys(set).length) { $("cfg-status").textContent = "No changes."; return; }
  try {
    const r = await fetch("/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ set }) });
    const b = await r.json();
    if (!r.ok) throw new Error(b.error?.message || "HTTP " + r.status);
    $("cfg-status").textContent = `Saved: ${(b.changed || []).join(", ")} (restart PolyStrata to apply).`;
    toast("PolyStrata config saved", "ok");
    addLog("info", `Saved config keys: ${(b.changed || []).join(", ")}`);
    loadConfig();
  } catch (e) {
    toast("Save failed: " + e.message, "err");
  }
});
