/* PolyStudio App – Tabs, popovers, modular .md prompt assembly & composer controls */
"use strict";

/* ===== Tabs, Sidebar & Composer Popover ===== */
const SEND_ICON_SVG = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><line x1="5" y1="12" x2="19" y2="12"/><polyline points="12 5 19 12 12 19"/></svg>`;
function setSendBtnMode(mode) {
  const b = $("send-btn");
  if (!b) return;
  if (mode === "queue") {
    b.hidden = false;
    b.classList.add("is-queue");
    b.textContent = "Queue";
    b.title = "Queue message to deliver right before the next CoT without resetting MCP context";
  } else {
    b.hidden = false;
    b.classList.remove("is-queue");
    b.innerHTML = SEND_ICON_SVG;
    b.title = "Send (Enter)";
  }
}

function syncStreamingUi() {
  const banner = $("bg-stream-banner");
  const prefillBar = $("prefill-bar");
  const stopBtn = $("stop-btn");
  const sendBtn = $("send-btn");
  const isRunning = !!abortCtrl;
  const isHere = isRunning && activeChatId === streamingChatId;

  if (!isRunning) {
    if (banner) banner.hidden = true;
    if (prefillBar) prefillBar.hidden = true;
    if (stopBtn) stopBtn.hidden = true;
    setSendBtnMode("send");
    renderSteerQueue();
    syncTopbarModelSelect();
    return;
  }

  if (isHere) {
    if (banner) banner.hidden = true;
    if (stopBtn) stopBtn.hidden = false;
    if (activeRunAcceptsSteer) setSendBtnMode("queue");
    else if (sendBtn) sendBtn.hidden = true;
    if (prefillBar) {
      prefillBar.hidden = !streamingPrefill.visible;
      if (streamingPrefill.visible) {
        $("prefill-text").textContent = streamingPrefill.text || "Reading prompt…";
        $("prefill-fill").style.width = (streamingPrefill.pct || 0) + "%";
      }
    }
    renderSteerQueue();
  } else {
    const sc = chats.find((x) => x.id === streamingChatId);
    const title = sc ? (sc.title || "New chat") : "another chat";
    const phase = activeStreamDom?.livePhaseSpan?.textContent || "";
    if (banner) {
      banner.hidden = false;
      const txtEl = $("bg-stream-txt");
      if (txtEl) {
        const mShort = activeModelShortName(sc);
        txtEl.textContent = phase
          ? t("chat.bgActive", { model: mShort, title, phase })
          : (isRu() ? `${mShort} отвечает в «${title}»…` : `${mShort} is replying in «${title}»…`);
      }
    }
    if (prefillBar) prefillBar.hidden = true;
    if (stopBtn) stopBtn.hidden = true;
    setSendBtnMode("send");
    const steerBar = $("steer-queue-bar");
    if (steerBar) steerBar.hidden = true;
  }
}

function setPrefillState(visible, text = "", pct = 0) {
  streamingPrefill = { visible: !!visible, text: text || streamingPrefill.text, pct: pct ?? streamingPrefill.pct };
  const bar = $("prefill-bar");
  if (!bar) return;
  if (!streamingPrefill.visible || activeChatId !== streamingChatId) {
    bar.hidden = true;
    return;
  }
  bar.hidden = false;
  $("prefill-text").textContent = streamingPrefill.text || "Reading prompt…";
  $("prefill-fill").style.width = (streamingPrefill.pct || 0) + "%";
}

$("bg-stream-go")?.addEventListener("click", () => {
  if (!streamingChatId) return;
  switchSection("chat");
  switchToChat(streamingChatId);
});
$("bg-stream-stop")?.addEventListener("click", () => {
  if (abortCtrl) {
    addLog("info", "User clicked Stop from background banner — aborting stream.");
    clearServerSteerQueue();
    abortCtrl.abort();
  }
});

function switchSection(target) {
  if (target === "settings") {
    if (window.PolySettingsUI && typeof window.PolySettingsUI.open === "function") {
      window.PolySettingsUI.open("appearance");
      return;
    }
  }
  document.querySelectorAll(".nav-tab").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === target ? "true" : "false"));
  ["chat", "monitor", "mcp", "log", "settings"].forEach((s) => { $("view-" + s).hidden = s !== target; });
  if (target === "mcp") loadMcp();
  if (target === "settings") loadConfig();
}
document.querySelectorAll(".nav-tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    const target = btn.dataset.tab;
    const isAlready = btn.getAttribute("aria-selected") === "true";
    switchSection(isAlready ? "chat" : target);
  });
});
$("open-settings-btn")?.addEventListener("click", () => {
  if (window.PolySettingsUI && typeof window.PolySettingsUI.open === "function") {
    window.PolySettingsUI.open("appearance");
  } else {
    switchSection("settings");
  }
});

function setSidebarCollapsed(collapsed) {
  $("sidebar").classList.toggle("collapsed", !!collapsed);
  if ($("sidebar-reopen-btn")) $("sidebar-reopen-btn").hidden = !collapsed;
}
$("sidebar-btn").addEventListener("click", () => setSidebarCollapsed(true));
if ($("sidebar-reopen-btn")) $("sidebar-reopen-btn").addEventListener("click", () => setSidebarCollapsed(false));

function toggleParamsPopover(forceOpen = null) {
  const pop = $("params-popover");
  const btn = $("params-toggle-btn");
  if (!pop) return;
  const next = forceOpen != null ? forceOpen : pop.hidden;
  if (next) {
    toggleToolsPopover(false);
    toggleAccessPopover(false);
  }
  pop.hidden = !next;
  if (btn) btn.classList.toggle("is-open", next);
}
function toggleToolsPopover(forceOpen = null) {
  const pop = $("tools-popover");
  const btn = $("mcp-toggle");
  if (!pop) return;
  const next = forceOpen != null ? forceOpen : pop.hidden;
  if (next) {
    toggleParamsPopover(false);
    toggleAccessPopover(false);
    renderToolsPopover();
  }
  pop.hidden = !next;
  if (btn) btn.classList.toggle("is-open", next);
}
function toggleAccessPopover(forceOpen = null) {
  const pop = $("access-popover");
  const btn = $("access-mode-btn");
  if (!pop) return;
  const next = forceOpen != null ? forceOpen : pop.hidden;
  if (next) {
    toggleParamsPopover(false);
    toggleToolsPopover(false);
    renderAccessPopover();
  }
  pop.hidden = !next;
  if (btn) btn.classList.toggle("is-open", next);
}
if ($("access-mode-btn")) $("access-mode-btn").addEventListener("click", (e) => { e.stopPropagation(); toggleAccessPopover(); });
if ($("params-toggle-btn")) $("params-toggle-btn").addEventListener("click", (e) => { e.stopPropagation(); toggleParamsPopover(); });
document.addEventListener("click", (e) => {
  const pop = $("params-popover");
  if (pop && !pop.hidden && !e.target.closest("#params-popover, #params-toggle-btn")) {
    toggleParamsPopover(false);
  }
  const tpop = $("tools-popover");
  if (tpop && !tpop.hidden && !e.target.closest("#tools-popover, #mcp-toggle")) {
    toggleToolsPopover(false);
  }
  const apop = $("access-popover");
  if (apop && !apop.hidden && !e.target.closest("#access-popover, #access-mode-btn")) {
    toggleAccessPopover(false);
  }
});

/* ===== Modular .md Prompt Assembly & Per-Chat Addendum ===== */
function resolvedPresetKey(modeOverride = null, c = currentChat()) {
  const p = getChatSystemPreset(c);
  if (p === "auto") {
    const m = modeOverride || currentEngineMode();
    return m === "coding" ? "coding" : "blender";
  }
  return p;
}
function getActiveChatAddendum(c = currentChat()) {
  return c ? String(c.chatAddendum || "") : String(draftState.chatAddendum || "");
}
function getActiveProjectObj(c = currentChat()) {
  if (!ag || typeof ag.getProjectForChat !== "function") return null;
  const target = c || { id: draftId, projectId: draftState.projectId };
  return ag.getProjectForChat(target) || null;
}
function getCustomizationsContext(c = currentChat()) {
  const mode = currentEngineMode();
  const tools = buildActiveToolsPayload(mode, c);
  const proj = getActiveProjectObj(c);
  const target = c || { id: draftId, projectId: draftState.projectId };
  return {
    mode,
    preset: getChatSystemPreset(c),
    builtin: tools.builtin,
    mcp: tools.mcp,
    projectName: proj ? (proj.name || "") : "",
    projectPath: proj ? (proj.path || "") : "",
    chatDir: typeof getChatDir === "function" ? getChatDir(target) : "",
    chatAddendum: getActiveChatAddendum(c),
  };
}
function custContextSig(ctx) {
  return [
    customizationsRevision,
    ctx.mode,
    ctx.preset,
    (ctx.builtin || []).join(","),
    (ctx.mcp || []).join(","),
    ctx.projectPath || "",
    ctx.chatDir || "",
    ctx.chatAddendum || "",
  ].join("|");
}
function getAssembledSystemPrompt(c = currentChat()) {
  const ctx = getCustomizationsContext(c);
  if (resolvedPresetKey(ctx.mode) === "none") {
    return String(ctx.chatAddendum || "").trim();
  }
  if (assembledPromptState.loaded && assembledPromptState.sig === custContextSig(ctx)) {
    return assembledPromptState.systemPrompt || "";
  }
  if (assembledPromptState.loaded && assembledPromptState.effectivePreset === resolvedPresetKey(ctx.mode) && assembledPromptState.systemPrompt) {
    return assembledPromptState.systemPrompt;
  }
  const base = FALLBACK_PRESETS[resolvedPresetKey(ctx.mode)] || "";
  const add = String(ctx.chatAddendum || "").trim();
  return add ? (base ? `${base}\n\n[Additional instructions for this conversation]\n${add}` : add) : base;
}
function renderSysSummaryBar() {
  const el = $("sys-summary-bar");
  if (!el) return;
  const eff = resolvedPresetKey();
  const ru = isRu();
  if (eff === "none") {
    const addLen = getActiveChatAddendum().trim().length;
    el.textContent = ru
      ? (addLen ? `Чистый режим (Нет) · только доп. инструкции этого чата (~${estTokens(getActiveChatAddendum())} ток.)` : "Чистый режим (Нет) – 0 системных токенов, никаких скрытых вставок")
      : (addLen ? `Clean mode (None) · chat addendum only (~${estTokens(getActiveChatAddendum())} tok)` : "Clean mode (None) – 0 system tokens, zero hidden injections");
    return;
  }
  const baseName = eff === "blender" ? "Blender 3D" : "Coding";
  const rulesCnt = (assembledPromptState.globalRulesEnabled || 0) + (assembledPromptState.projectRulesEnabled || 0) + (assembledPromptState.chatRulesEnabled || 0);
  const skCnt = assembledPromptState.skillsEnabled || 0;
  const pTok = estTokens(assembledPromptState.systemPrompt || "");
  const bits = [
    `${ru ? "База" : "Base"}: ${baseName} (.md)`,
    `${ru ? "Правила" : "Rules"}: ${rulesCnt}`,
    `${ru ? "Навыки" : "Skills"}: ${skCnt}`,
    `~${fmt(pTok)} ${t("chat.tokShort")}`,
  ];
  el.textContent = bits.join(" · ");
}
let addendumRefreshTmr = null;
async function refreshAssembledPrompt(c = currentChat(), { force = false, silent = false } = {}) {
  const ctx = getCustomizationsContext(c);
  const sig = custContextSig(ctx);
  if (!force && assembledPromptState.loaded && assembledPromptState.sig === sig) {
    renderSysSummaryBar();
    return assembledPromptState;
  }
  const seq = ++assembledFetchSeq;
  const p = (async () => {
    try {
      const r = await fetch("/local-customizations/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          preset: ctx.preset,
          mode: ctx.mode,
          builtin: ctx.builtin,
          mcp: ctx.mcp,
          project_name: ctx.projectName,
          project_path: ctx.projectPath,
          chat_dir: ctx.chatDir,
          chat_addendum: ctx.chatAddendum,
        }),
      });
      if (!r.ok) return assembledPromptState;
      const j = await r.json();
      if (seq !== assembledFetchSeq) return assembledPromptState;
      const asm = j.assembled || {};
      assembledPromptState = {
        sig,
        effectivePreset: asm.effective_preset || resolvedPresetKey(ctx.mode),
        systemPrompt: String(asm.system_prompt || ""),
        parts: Array.isArray(asm.parts) ? asm.parts : [],
        globalRulesEnabled: (j.global_rules || []).filter((x) => x.enabled && !x.is_draft).length,
        projectRulesEnabled: (j.project_rules || []).filter((x) => x.enabled && !x.is_draft).length,
        chatRulesEnabled: (j.chat_rules || []).filter((x) => x.enabled && !x.is_draft).length,
        skillsEnabled: (j.skills || []).filter((x) => x.enabled && !x.is_draft).length,
        skills: Array.isArray(j.skills) ? j.skills : [],
        globalRulesDir: String(j.global_rules_dir || ""),
        globalSkillsDir: String(j.global_skills_dir || ""),
        chatRulesDir: String(j.chat_rules_dir || ""),
        chatSkillsDir: String(j.chat_skills_dir || ""),
        skillsTruncated: !!asm.skills_truncated,
        loaded: true,
      };
      renderSysSummaryBar();
      if (!silent) {
        exactHeaderCtx = null;
        updateHeaderCtx(null);
        requestExactHeaderCtx({ immediate: true, wantBreakdown: true });
      }
    } catch {}
    return assembledPromptState;
  })();
  assembledFetchPromise = p;
  return p;
}
async function ensureAssembledPrompt(c = currentChat()) {
  const ctx = getCustomizationsContext(c);
  const sig = custContextSig(ctx);
  if (assembledPromptState.loaded && assembledPromptState.sig === sig) return assembledPromptState;
  if (assembledFetchPromise) {
    try { await assembledFetchPromise; } catch {}
  }
  if (assembledPromptState.loaded && assembledPromptState.sig === sig) return assembledPromptState;
  return refreshAssembledPrompt(c, { force: true, silent: true });
}

function getKnownExternalMcps(mode = currentEngineMode(), includeAll = false) {
  const mk = mode === "blender3d" ? "blender3d" : "coding";
  const otherMk = mk === "blender3d" ? "coding" : "blender3d";
  const map = new Map();
  const cfg = configuredMcpByMode[mk] || { enabled: {}, disabled: {} };
  for (const [name, spec] of Object.entries(cfg.enabled || {})) {
    map.set(name, { name, status: "configured", toolsCount: null, enabledInCfg: true, source: "default", fromMode: mk, spec });
  }
  if (includeAll) {
    for (const [name, spec] of Object.entries(cfg.disabled || {})) {
      if (!map.has(name)) {
        map.set(name, { name, status: "disabled", toolsCount: null, enabledInCfg: false, source: "disabled", fromMode: mk, spec });
      }
    }
    const otherCfg = configuredMcpByMode[otherMk] || { enabled: {}, disabled: {} };
    for (const [name, spec] of Object.entries(otherCfg.enabled || {})) {
      if (!map.has(name)) {
        map.set(name, { name, status: "other", toolsCount: null, enabledInCfg: false, source: "other", fromMode: otherMk, spec });
      }
    }
    for (const [name, spec] of Object.entries(otherCfg.disabled || {})) {
      if (!map.has(name)) {
        map.set(name, { name, status: "other", toolsCount: null, enabledInCfg: false, source: "other", fromMode: otherMk, spec });
      }
    }
  }
  for (const s of liveMcpServers) {
    if (!s || !s.name || s.builtin) continue;
    const prev = map.get(s.name) || { name: s.name, enabledInCfg: true, source: "live", fromMode: mk };
    map.set(s.name, {
      ...prev,
      status: s.status || "ready",
      toolsCount: Array.isArray(s.tools) ? s.tools.length : (prev.toolsCount || 0),
      error: s.error || "",
    });
  }
  return Array.from(map.values()).sort((a, b) => a.name.localeCompare(b.name));
}

function countActiveToolSchemas(mode = currentEngineMode(), c = currentChat()) {
  const mt = getChatEffectiveTools(c, mode);
  let cnt = 0;
  for (const g of BUILTIN_GROUP_META) {
    if (mt.builtin.includes(g.id)) cnt += g.count;
  }
  const extList = getKnownExternalMcps(mode, true);
  for (const s of extList) {
    if (mt.mcp.includes(s.name)) {
      cnt += (typeof s.toolsCount === "number" && s.toolsCount > 0) ? s.toolsCount : 0;
    }
  }
  return cnt;
}

function toggleBuiltinGroup(groupId, enabled, mode = currentEngineMode()) {
  const mt = getModeTools(mode);
  const set = new Set(mt.builtin || []);
  if (enabled) set.add(groupId);
  else set.delete(groupId);
  mt.builtin = BUILTIN_GROUP_IDS.filter((id) => set.has(id));
  savePrefs();
  syncControls();
  renderBuiltinToolsGrid();
  if ($("tools-popover") && !$("tools-popover").hidden) renderToolsPopover();
  refreshAssembledPrompt(currentChat(), { force: true });
}

function toggleChatBuiltinGroup(groupId, enabled, mode = currentEngineMode()) {
  const c = currentChat();
  const eff = getChatEffectiveTools(c, mode);
  const set = new Set(eff.builtin || []);
  if (enabled) set.add(groupId);
  else set.delete(groupId);
  setChatToolsOverride({
    builtin: BUILTIN_GROUP_IDS.filter((id) => set.has(id)),
    mcp: eff.mcp.slice(),
  }, mode, c);
  syncControls();
  if ($("tools-popover") && !$("tools-popover").hidden) renderToolsPopover();
  refreshAssembledPrompt(c, { force: true });
}

async function toggleChatExternalMcp(serverName, enabled, mode = currentEngineMode()) {
  const c = currentChat();
  const eff = getChatEffectiveTools(c, mode);
  const set = new Set(eff.mcp || []);
  if (enabled) set.add(serverName);
  else set.delete(serverName);
  setChatToolsOverride({
    builtin: eff.builtin.slice(),
    mcp: Array.from(set).sort(),
  }, mode, c);
  syncControls();
  if ($("tools-popover") && !$("tools-popover").hidden) renderToolsPopover();
  refreshAssembledPrompt(c, { force: true });

  if (enabled) {
    const liveSrv = liveMcpServers.find((s) => s && s.name === serverName && (s.status === "ready" || s.status === "starting"));
    if (!liveSrv) {
      if (currentServerState !== "offline" && currentServerState !== "starting") {
        try {
          const r = await fetch("/local-mcp-runtime", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: serverName }),
          });
          const j = await r.json().catch(() => ({}));
          if (r.ok && j.ok) {
            if (!j.already_running) {
              toast(
                isRu()
                  ? `MCP «${serverName}» подключён для этого чата (без перезапуска GPU)`
                  : `MCP "${serverName}" hot-attached for this chat (no GPU restart)`,
                "ok",
              );
              addLog("mcp", `Runtime hot-attached MCP "${serverName}" for chat without touching default profile.`);
            }
            setTimeout(() => {
              loadMcp();
              if ($("tools-popover") && !$("tools-popover").hidden) renderToolsPopover();
              requestExactHeaderCtx({ immediate: true, wantBreakdown: true });
            }, 450);
          } else if (j && j.error && !j.offline) {
            toast(String(j.error), "err");
          }
        } catch (err) {
          toast(String(err?.message || err), "err");
        }
      } else {
        toast(
          isRu()
            ? `MCP «${serverName}» подключится автоматически при запуске движка`
            : `MCP "${serverName}" will auto-attach when the engine starts`,
          "ok",
        );
      }
    }
  }
}

function renderToolsPopover() {
  const pop = $("tools-popover");
  if (!pop) return;
  const mode = currentEngineMode();
  const c = currentChat();
  const eff = getChatEffectiveTools(c, mode);
  const ru = isRu();
  const tokUnit = t("chat.tokShort");

  const bRows = BUILTIN_GROUP_META.map((g) => {
    const on = eff.builtin.includes(g.id);
    const tok = (perGroupTokCache.builtin && perGroupTokCache.builtin[g.id]) || g.defaultTok;
    return `<label class="tools-pop-row">
        <span class="tools-pop-info">
          <span class="tools-pop-name">${esc(ru ? g.labelRu : g.labelEn)}</span>
          <span class="tools-pop-meta">${g.count} ${ru ? "инстр." : "tools"} · ~${fmt(tok)} ${esc(tokUnit)}</span>
        </span>
        <span class="poly-switch">
          <input type="checkbox" data-tpop-builtin="${esc(g.id)}"${on ? " checked" : ""}>
          <span class="poly-switch-track"></span>
        </span>
      </label>`;
  }).join("");

  const extList = getKnownExternalMcps(mode, true);
  const eRows = extList.length
    ? extList.map((s) => {
        const on = eff.mcp.includes(s.name);
        const tok = (perGroupTokCache.mcp && perGroupTokCache.mcp[s.name]) || 0;
        const dotColor = s.status === "ready" ? "var(--ok)" : s.status === "failed" ? "var(--err)" : s.status === "starting" ? "var(--warn)" : "var(--ink-faint)";
        const statusLbl = s.status === "ready"
          ? (ru ? "подключён" : "ready")
          : s.status === "starting"
            ? (ru ? "запуск…" : "starting…")
            : s.status === "failed"
              ? (ru ? "ошибка" : "failed")
              : s.source === "other"
                ? (ru ? "по запросу" : "on-demand")
                : s.source === "disabled"
                  ? (ru ? "выкл. по умолч." : "off by default")
                  : (ru ? "в конфиге" : "configured");
        const srcTag = s.source === "other"
          ? `<span class="tools-pop-tag">${esc(ru ? `из ${s.fromMode === "blender3d" ? "Blender 3D" : "Coding"}` : `from ${s.fromMode === "blender3d" ? "Blender 3D" : "Coding"}`)}</span>`
          : "";
        const metaBits = [
          statusLbl,
          s.toolsCount != null ? `${s.toolsCount} ${ru ? "инстр." : "tools"}` : "",
          tok > 0 ? `~${fmt(tok)} ${tokUnit}` : "",
        ].filter(Boolean).join(" · ");
        return `<label class="tools-pop-row">
            <span class="tools-pop-info">
              <span class="tools-pop-name"><span class="ctx-dot" style="background:${dotColor};"></span>${esc(s.name)}${srcTag}</span>
              <span class="tools-pop-meta">${esc(metaBits)}</span>
            </span>
            <span class="poly-switch">
              <input type="checkbox" data-tpop-mcp="${esc(s.name)}"${on ? " checked" : ""}>
              <span class="poly-switch-track"></span>
            </span>
          </label>`;
      }).join("")
    : `<div style="font-size:11.5px; color:var(--ink-faint); padding:4px 2px;">${ru ? "Внешних MCP-серверов пока нет" : "No external MCP servers configured yet"}</div>`;

  const customBadge = eff.isOverride
    ? `<span class="tools-pop-badge">${ru ? "Индивидуально" : "Custom"}</span>`
    : "";
  const resetBtn = eff.isOverride
    ? `<button type="button" class="set-text-link" id="tpop-reset-btn">${ru ? "Сбросить к дефолту" : "Reset to default"}</button>`
    : `<span></span>`;

  pop.innerHTML = `
      <div class="tools-pop-head">
        <span style="display:inline-flex;align-items:center;gap:6px;">${esc(t("chat.toolsPill"))} (${esc(mode === "blender3d" ? "Blender 3D" : "Coding")}) ${customBadge}</span>
        <span style="font-size:11px; color:var(--ink-faint); font-weight:400;">${countActiveToolSchemas(mode, c)} ${ru ? "активн." : "active"}</span>
      </div>
      <div class="tools-pop-sec-lbl">${ru ? "Встроенные группы (этот чат)" : "Built-in Groups (this chat)"}</div>
      <div class="tools-pop-list">${bRows}</div>
      <div class="tools-pop-sec-lbl">${ru ? "Внешние MCP (этот чат)" : "External MCP (this chat)"}</div>
      <div class="tools-pop-list">${eRows}</div>
      <div class="tools-pop-foot">
        ${resetBtn}
        <button type="button" class="set-text-link" id="tpop-manage-btn">${ru ? "По умолчанию →" : "Defaults →"}</button>
      </div>`;

  pop.querySelectorAll("[data-tpop-builtin]").forEach((inp) => {
    inp.addEventListener("change", () => toggleChatBuiltinGroup(inp.dataset.tpopBuiltin, !!inp.checked, mode));
  });
  pop.querySelectorAll("[data-tpop-mcp]").forEach((inp) => {
    inp.addEventListener("change", () => toggleChatExternalMcp(inp.dataset.tpopMcp, !!inp.checked, mode));
  });
  const rBtn = $("tpop-reset-btn");
  if (rBtn) {
    rBtn.addEventListener("click", () => {
      resetChatToolsOverride(mode, currentChat());
      syncControls();
      renderToolsPopover();
      refreshAssembledPrompt(currentChat(), { force: true });
    });
  }
  const mBtn = $("tpop-manage-btn");
  if (mBtn) {
    mBtn.addEventListener("click", () => {
      toggleToolsPopover(false);
      switchSection("mcp");
    });
  }
}

function pushLiveCompactPolicy(c = currentChat()) {
  if (!abortCtrl) return;
  const cid = streamingChatId || "";
  if (!cid || (c && c.id !== cid) || (!c && activeChatId !== cid)) return;
  const ctx = getEffectiveMaxCtx(c);
  const effB = paceEffectiveBudget(ctx, getChatEffort(c), getChatBudget(c));
  const apiPol = getChatEffectiveCompactPolicyApi(c, ctx, effB);
  const newThr = paceCompactionThreshold(ctx, effB, apiPol);
  fetch("/v1/compact-policy", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Chat-Id": cid },
    body: JSON.stringify({ policy: apiPol, chat_id: cid }),
  })
    .then((r) => (r.ok ? r.json() : null))
    .then((j) => {
      if (j && j.ok) {
        toast(
          isRu()
            ? `Порог сжатия обновлён на лету: ${fmtK(newThr)}`
            : `Compaction threshold updated live: ${fmtK(newThr)}`,
          "ok",
        );
        addLog("phase", `Live compaction policy -> ${apiPol} (threshold ${fmt(newThr)} tok)`);
      }
    })
    .catch(() => {});
}

function syncControls() {
  const c = currentChat();
  const curEffort = getChatEffort(c);
  let curBudget = getChatBudget(c);
  const curPolicy = getChatCompactPolicy(c);
  const curCustomRaw = getChatCompactCustomLimit(c);
  const curPreset = getChatSystemPreset(c);

  document.querySelectorAll(".effort-btn").forEach((b) => b.classList.toggle("active", b.dataset.effort === curEffort));

  const ctx = getEffectiveMaxCtx(c);
  const bMax = paceMaxReasoningBudget(ctx);
  const isOff = curEffort === "off";

  // Sync thinking budget selector against B_max(C) <= C/4 ladder
  const bSel = $("budget-select");
  if (bSel) {
    const allowed = PACE_BUDGET_OPTIONS.filter((v) => v <= bMax);
    let reqB = Number(curBudget) || 12288;
    if (reqB > bMax) {
      reqB = allowed[allowed.length - 1] || 4096;
      curBudget = String(reqB);
    }
    Array.from(bSel.options).forEach((opt) => {
      const val = Number(opt.value);
      const over = val > bMax;
      opt.disabled = over;
      const baseLbl = fmt(val);
      opt.textContent = over
        ? `${baseLbl} (≥ ${fmt(PACE_BUDGET_MIN_CTX[val] || val * 4)})`
        : baseLbl;
    });
    bSel.value = String(reqB);
    bSel.disabled = isOff;
  }

  const effB = paceEffectiveBudget(ctx, curEffort, curBudget);
  const maxCustom = paceMaxCustomCompactLimit(ctx, effB);
  const minCustom = Math.min(PACE_CUSTOM_MIN, maxCustom);
  const effCustom = paceSnapCustomCompactLimit(curCustomRaw, ctx, effB);

  const acSel = $("auto-compact-select");
  if (acSel) {
    const thrAuto = paceCompactionThreshold(ctx, effB, "auto");
    const thrBal = paceCompactionThreshold(ctx, effB, "balanced");
    const thrVram = paceCompactionThreshold(ctx, effB, "vram");
    Array.from(acSel.options).forEach((opt) => {
      if (opt.value === "auto") {
        opt.textContent = `${t("chat.polAuto")} · ${fmtK(thrAuto)}`;
      } else if (opt.value === "balanced") {
        opt.textContent = `${t("chat.polBalanced")} · ${fmtK(thrBal)}`;
      } else if (opt.value === "vram") {
        opt.disabled = false;
        opt.textContent = `${t("chat.polVram")} · ${fmtK(thrVram)}`;
      } else if (opt.value === "custom") {
        opt.textContent = curPolicy === "custom"
          ? `${t("chat.polCustom")} · ${fmtK(effCustom)}`
          : `${t("chat.polCustom")}…`;
      }
    });
    acSel.value = curPolicy;
  }

  const customRow = $("custom-compact-row");
  const customInp = $("custom-compact-input");
  const customHint = $("custom-compact-hint");
  if (customRow) customRow.hidden = curPolicy !== "custom";
  if (customInp) {
    customInp.min = String(minCustom);
    customInp.max = String(maxCustom);
    customInp.step = String(PACE_CUSTOM_STEP);
    if (document.activeElement !== customInp) {
      customInp.value = String(effCustom);
    }
  }
  if (customHint) {
    customHint.textContent = t("chat.customCompactHint", {
      min: fmt(minCustom),
      max: fmt(maxCustom),
    });
  }

  const strip = $("params-ctx-strip");
  if (strip) {
    const curThr = paceCompactionThreshold(ctx, effB, curPolicy, effCustom);
    const pct = ((curThr / ctx) * 100).toFixed(1);
    strip.textContent = t("chat.ctxStrip", {
      win: fmt(ctx),
      thr: fmt(curThr),
      pct,
      bmax: fmt(bMax),
    });
  }

  const addInp = $("chat-addendum-input");
  if (addInp) {
    const curAdd = getActiveChatAddendum(c);
    if (addInp.value !== curAdd) addInp.value = curAdd;
  }
  const scopeEl = $("sys-addendum-scope");
  if (scopeEl) {
    scopeEl.textContent = c
      ? (isRu() ? `только этот чат` : `this chat only`)
      : (isRu() ? `черновик нового чата` : `new chat draft`);
  }
  renderSysSummaryBar();

  const sp = curPreset;
  syncAccessPill(c);

  if ($("params-pill-label")) {
    const mShort = activeModelShortName(c);
    $("params-pill-label").textContent = isOff
      ? `${mShort} · off`
      : `${mShort} · ${curEffort} · ${fmtK(effB)} ${t("chat.thinkShort")}`;
  }
  const chatInpEl = $("chat-input");
  if (chatInpEl) {
    const mShort = activeModelShortName(c);
    const ph = isRu()
      ? `Напиши ${mShort}… (/ для команд, Ctrl+L для цитаты, Ctrl+V для файлов)`
      : `Message ${mShort}… (/ for commands, Ctrl+L to quote, Ctrl+V for files)`;
    chatInpEl.setAttribute("data-placeholder", ph);
  }
  syncTopbarModelSelect();
  document.querySelectorAll("[data-preset]").forEach((b) => {
    b.classList.toggle("btn-primary", b.dataset.preset === sp);
  });

  const btn = $("mcp-toggle");
  const activeCount = countActiveToolSchemas(currentEngineMode(), c);
  const anyOn = hasAnyActiveTools(currentEngineMode(), c);
  const effTools = getChatEffectiveTools(c, currentEngineMode());
  btn.classList.remove("na");
  btn.classList.toggle("active", anyOn);
  if (mcpStarting && effTools.mcp.length > 0) {
    $("mcp-toggle-text").textContent = `(${activeCount}…)`;
  } else if (!anyOn) {
    $("mcp-toggle-text").textContent = `(${t("chat.mcpOff")})`;
  } else {
    $("mcp-toggle-text").textContent = `(${activeCount})`;
  }
  const tabCnt = $("mcp-tab-count");
  if (tabCnt) tabCnt.textContent = activeCount > 0 ? `(${activeCount})` : "";
}
$("effort-group")?.addEventListener("click", (e) => {
  const b = e.target && e.target.closest ? e.target.closest(".effort-btn") : null;
  if (!b || !b.dataset.effort) return;
  setChatEffort(b.dataset.effort);
  syncControls();
  updateHeaderCtx(null);
  requestExactHeaderCtx({ immediate: true });
  if (window.PcSetupUI && window.PcSetupUI.refreshContextPreview) window.PcSetupUI.refreshContextPreview();
});
$("budget-select").addEventListener("change", (e) => {
  setChatBudget(e.target.value);
  syncControls();
  updateHeaderCtx(null);
  if (window.PcSetupUI && window.PcSetupUI.refreshContextPreview) window.PcSetupUI.refreshContextPreview();
});
$("auto-compact-select").addEventListener("change", (e) => {
  const c = currentChat();
  const prevPol = getChatCompactPolicy(c);
  const prevCustom = getChatCompactCustomLimit(c);
  const nextPol = e.target.value;
  const ctx = getEffectiveMaxCtx(c);
  const effB = paceEffectiveBudget(ctx, getChatEffort(c), getChatBudget(c));
  if (nextPol === "custom" && !prevCustom) {
    const startLim = paceSnapCustomCompactLimit(paceCompactionThreshold(ctx, effB, prevPol), ctx, effB);
    setChatCompactCustomLimit(startLim, c);
  }
  setChatCompactPolicy(nextPol, c);
  syncControls();
  updateHeaderCtx(null);
  if (window.PcSetupUI && window.PcSetupUI.refreshContextPreview) window.PcSetupUI.refreshContextPreview();
  if (nextPol === "custom") {
    const inp = $("custom-compact-input");
    if (inp) {
      inp.focus();
      inp.select();
    }
  }
  pushLiveCompactPolicy(c);
});
function commitCustomCompactInput() {
  const inp = $("custom-compact-input");
  if (!inp) return;
  const c = currentChat();
  const ctx = getEffectiveMaxCtx(c);
  const effB = paceEffectiveBudget(ctx, getChatEffort(c), getChatBudget(c));
  const rawNum = Number(inp.value);
  const snapped = paceSnapCustomCompactLimit(rawNum, ctx, effB);
  inp.value = String(snapped);
  setChatCompactCustomLimit(snapped, c);
  if (getChatCompactPolicy(c) !== "custom") setChatCompactPolicy("custom", c);
  if (Number.isFinite(rawNum) && rawNum > 0 && Math.round(rawNum) !== snapped) {
    toast(
      isRu()
        ? `Подстроено под шаг 1 024: ${fmt(snapped)} ток.`
        : `Snapped to 1,024 step: ${fmt(snapped)} tok`,
      "ok",
    );
  }
  syncControls();
  updateHeaderCtx(null);
  if (window.PcSetupUI && window.PcSetupUI.refreshContextPreview) window.PcSetupUI.refreshContextPreview();
  pushLiveCompactPolicy(c);
}
$("custom-compact-input")?.addEventListener("change", commitCustomCompactInput);
$("custom-compact-input")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    e.stopPropagation();
    commitCustomCompactInput();
    e.target.blur();
  }
});
$("compact-now-btn").addEventListener("click", () => {
  if (abortCtrl) return;
  toggleParamsPopover(false);
  compactChat({ mode: "manual", focus: "" });
});
$("mcp-toggle").addEventListener("click", (e) => {
  e.stopPropagation();
  toggleToolsPopover();
});
$("sys-open-cust-btn")?.addEventListener("click", () => {
  toggleParamsPopover(false);
  if (window.PolySettingsUI && typeof window.PolySettingsUI.open === "function") {
    window.PolySettingsUI.open("customizations");
  }
});
$("chat-addendum-input").addEventListener("input", (e) => {
  const val = e.target.value;
  const c = currentChat();
  if (c) {
    patchChatMeta(c, { chatAddendum: val });
  } else {
    draftState.chatAddendum = val;
    saveDraftState();
  }
  syncControls();
  exactHeaderCtx = null;
  updateHeaderCtx(null);
  clearTimeout(addendumRefreshTmr);
  addendumRefreshTmr = setTimeout(() => {
    refreshAssembledPrompt(currentChat(), { force: true });
  }, 280);
});
document.querySelectorAll("[data-preset]").forEach((b) => {
  b.addEventListener("click", () => {
    setChatSystemPreset(b.dataset.preset);
    syncControls();
    refreshAssembledPrompt(currentChat(), { force: true });
  });
});
