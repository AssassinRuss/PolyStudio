/* PolyStudio App – Application bootstrap, module wiring (AgUI/PcSetupUI/Settings/i18n) & native window chrome */
"use strict";

/* ===== Init ===== */
async function attachLocalFile(filePath, fileName) {
  try {
    const r = await fetch(`/local-fs/raw?path=${encodeURIComponent(filePath)}`, { cache: "no-store" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const blob = await r.blob();
    const file = new File([blob], fileName || filePath.split(/[\\/]/).pop() || "file", { type: blob.type || "application/octet-stream" });
    await addFilesToList([file], pendingAttachments, renderAttachments);
    toast(`Attached ${file.name} to chat`, "ok");
  } catch (err) {
    toast(`Could not attach file: ${err.message}`, "err");
  }
}

const safeInit = (label, fn) => {
  try { fn(); } catch (err) { reportUiErr("init." + label, err?.message || String(err)); }
};

syncControls();

safeInit("AgUI", () => {
  if (window.AgUI) {
    ag = window.AgUI.init({
      getChats: () => chats,
      getActiveChat: () => currentChat(),
      getDraftProjectId: () => draftState.projectId,
      onProjectsChanged: () => syncDraftProjectUi(),
      getChatDir: (c) => getChatDir(c !== undefined ? c : currentChat()),
      setChatsRoot: (p) => { if (typeof p === "string" && /^[A-Za-z]:\\/.test(p)) chatsRootPath = p; },
      setActiveChat: (id) => switchToChat(id),
      onFileSaved: (fpath) => {
        const low = String(fpath || "").toLowerCase();
        if (low.endsWith(".md") && (low.includes("prompts") || low.includes("rules") || low.includes("skills") || low.endsWith("agents.md") || low.endsWith("gemini.md"))) {
          customizationsRevision++;
          refreshAssembledPrompt(currentChat(), { force: true });
        }
      },
      createChat: (pid) => createNewChat(pid),
      deleteChat: (id) => deleteChatById(id),
      switchSection,
      saveChats,
      renderMessages,
      toast,
      openLightbox,
      attachLocalFile,
      addFileComment,
      isBusy: () => !!abortCtrl,
      getStreamingChatId: () => streamingChatId,
      formatMcpArguments,
      decodeStreamingJsonChunk,
      renderMarkdown,
      fmt,
    });
  }
});

safeInit("PcSetupUI", () => {
  if (window.PcSetupUI) {
    window.PcSetupUI.init({
      toast,
      isBusy: () => !!abortCtrl,
      isEngineLoaded: () => currentServerState !== "offline" && currentServerState !== "unloaded",
      onSetupLoaded: (st) => {
        const defSel = resolveDefaultNewChatSelection(st);
        if (defSel && defSel.model_id) draftSelectedModelId = defSel.model_id;
        if (defSel && defSel.variant_id) draftSelectedVariantId = defSel.variant_id;
        const viewMeta = getModelMetaById(getChatModelId(currentChat()));
        if (viewMeta && viewMeta.arch) {
          serverModelArch = viewMeta.arch;
        } else if (st && st.model_spec && st.model_spec.arch) {
          serverModelArch = st.model_spec.arch;
        }
        const mode = $("engine-mode-select")?.value || "coding";
        const cc = st && st.context_controls && st.context_controls[mode];
        if (cc && cc.current_ctx) {
          serverMaxCtx = cc.current_ctx;
        }
        syncTopbarModelSelect();
        syncControls();
        updateHeaderCtx(null);
        renderSidebar();
        const ccChat = currentChat();
        if (!ccChat || !ccChat.messages.length) renderMessages();
      },
      onSetupApplied: (st, didRestart, meta = {}) => {
        if (st && st.model_spec && st.model_spec.arch) {
          serverModelArch = st.model_spec.arch;
        }
        const cfgVars = (st && Array.isArray(st.configured_variants)) ? st.configured_variants : getConfiguredVariants();
        const curC = currentChat();
        const onNewChat = !curC || !Array.isArray(curC.messages) || curC.messages.length === 0;
        const activated = meta.activated !== false;
        if ((didRestart || (activated && onNewChat)) && st && st.active_model_id && st.active_variant_id) {
          draftSelectedModelId = st.active_model_id;
          draftSelectedVariantId = st.active_variant_id;
          if (onNewChat) saveLastNewChatModelPref(st.active_model_id, st.active_variant_id);
        } else if (!draftSelectedVariantId || !cfgVars.some((v) => v && v.id === draftSelectedVariantId)) {
          const defSel = resolveDefaultNewChatSelection(st);
          draftSelectedModelId = defSel.model_id || (st && st.active_model_id) || draftSelectedModelId;
          draftSelectedVariantId = defSel.variant_id || (st && st.active_variant_id) || "";
        }
        if (curC && Array.isArray(curC.messages) && curC.messages.length > 0) {
          const cMid = getChatModelId(curC);
          if (didRestart && st && st.active_model_id === cMid && st.active_variant_id) {
            curC.variant_id = st.active_variant_id;
            saveChats();
          } else if (curC.variant_id && !cfgVars.some((v) => v && v.id === curC.variant_id)) {
            const fbSame = cfgVars.find((v) => v && v.model_id === cMid);
            if (fbSame) {
              curC.variant_id = fbSame.id;
              saveChats();
            }
          }
        }
        if (didRestart && st && st.plan_coding && st.plan_coding.model_id) {
          serverModelName = st.plan_coding.model_id;
        }
        const mode = $("engine-mode-select")?.value || "coding";
        const cc = st && st.context_controls && st.context_controls[mode];
        if (cc && cc.current_ctx && cc.current_ctx !== serverMaxCtx) {
          serverMaxCtx = cc.current_ctx;
        }
        exactHeaderCtx = null;
        syncTopbarModelSelect();
        syncControls();
        updateHeaderCtx(null);
        renderSidebar();
        if (!curC || !curC.messages.length) renderMessages();
        pollTelemetry();
        setTimeout(() => { syncTopbarModelSelect(); loadMcp(); loadConfig(); }, 1800);
      },
    });
  }
});

safeInit("PolySettingsUI", () => {
  if (window.PolySettingsUI) {
    window.PolySettingsUI.init({
      switchSection,
      toast,
      renderMarkdown,
      onStepsModeChanged: () => {
        if (!abortCtrl) renderMessages();
      },
      onDefaultAccessModeChanged: () => {
        syncControls();
      },
      onEngineConfigLoaded: (keys) => updateServerSamplingFromKeys(keys),
      getCustomizationsContext: () => getCustomizationsContext(currentChat()),
      openFileInEditor: (fp) => {
        if (ag && typeof ag.openPathInPane === "function") {
          switchSection("chat");
          ag.openPathInPane(fp);
        }
      },
      onCustomizationsChanged: () => {
        customizationsRevision++;
        refreshAssembledPrompt(currentChat(), { force: true });
      },
    });
  }
});

safeInit("PolyUpdaterUI", () => {
  if (window.PolyUpdaterUI) {
    window.PolyUpdaterUI.init({
      toast,
      isBusy: () => !!abortCtrl,
    });
  }
});

safeInit("PolyI18n", () => {
  const syncStaticUnits = () => {
    const gu = window.PolyI18n ? window.PolyI18n.unitGib() : "ГиБ";
    const vt = $("m-vram-tot");
    const rt = $("m-ram-tot");
    if (vt && (vt.textContent === "ГиБ" || vt.textContent === "GiB")) vt.textContent = gu;
    if (rt && (rt.textContent === "ГиБ" || rt.textContent === "GiB")) rt.textContent = gu;
    const bMin = $("win-min-btn");
    const bMax = $("win-max-btn");
    const bClose = $("win-close-btn");
    if (bMin) bMin.title = t("top.winMin");
    if (bMax) bMax.title = document.body.classList.contains("win-maximized") ? t("top.winRestore") : t("top.winMax");
    if (bClose) bClose.title = t("top.winClose");
  };
  if (window.PolyI18n) {
    window.PolyI18n.applyDom(document);
    syncStaticUnits();
    window.PolyI18n.onChange(() => {
      window.PolyI18n.applyDom(document);
      syncStaticUnits();
      syncControls();
      syncDraftProjectUi();
      renderSidebar();
      if (!abortCtrl) renderMessages();
      pollTelemetry();
      loadMcpConfig();
      if (typeof loadMcp === "function") loadMcp();
      if (window.PolyUpdaterUI) window.PolyUpdaterUI.renderSidebarPill();
    });
  }
});

safeInit("nativeWindowChrome", () => {
  const winCtrls = $("win-controls");
  const btnMin = $("win-min-btn");
  const btnMax = $("win-max-btn");
  const btnClose = $("win-close-btn");
  let isNativeWin = false;

  const sendWinAction = (action, extra = {}) =>
    fetch("/local-ui/window", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, ...extra }),
    }).then((r) => r.json()).catch(() => null);

  const applyMaxState = (maxed) => {
    document.body.classList.toggle("win-maximized", !!maxed);
    if (btnMax) {
      const ru = isRu();
      btnMax.title = maxed ? (ru ? "Восстановить" : "Restore") : (ru ? "Развернуть" : "Maximize");
    }
    if (btnMin) btnMin.title = isRu() ? "Свернуть" : "Minimize";
    if (btnClose) btnClose.title = isRu() ? "Закрыть" : "Close";
  };

  const syncWinState = () => {
    fetch("/local-ui/window", { cache: "no-store" })
      .then((r) => r.json())
      .then((j) => {
        if (!j || !j.native) return;
        if (!isNativeWin) {
          isNativeWin = true;
          document.body.classList.add("is-native-app");
          if (winCtrls) winCtrls.hidden = false;
          // Create 8 subtle 5px resize hit strips along the window perimeter for windowed mode
          const edges = ["n", "s", "e", "w", "nw", "ne", "sw", "se"];
          for (const ed of edges) {
            const strip = document.createElement("div");
            strip.className = `win-resize-edge win-resize-${ed}`;
            strip.addEventListener("mousedown", (ev) => {
              if (ev.button !== 0 || document.body.classList.contains("win-maximized")) return;
              ev.preventDefault();
              sendWinAction("resize", { edge: ed });
            });
            document.body.appendChild(strip);
          }
        }
        applyMaxState(!!j.maximized);
      })
      .catch(() => {});
  };

  if (btnMin) btnMin.addEventListener("click", () => sendWinAction("minimize"));
  if (btnMax) btnMax.addEventListener("click", () => {
    sendWinAction("toggle_maximize").then((j) => { if (j && typeof j.maximized === "boolean") applyMaxState(j.maximized); });
  });
  if (btnClose) btnClose.addEventListener("click", () => sendWinAction("close"));

  // Drag & double-click maximize on unified topbar + sidebar top strip (Antigravity style)
  const isInteractiveTarget = (el) =>
    !!(el && el.closest("button, a, select, input, textarea, label, [role='button'], [role='tab'], .live-stat, .state-pill, .win-controls"));

  const bindDragStrip = (el) => {
    if (!el) return;
    el.addEventListener("mousedown", (ev) => {
      if (!isNativeWin || ev.button !== 0 || ev.detail > 1) return;
      if (isInteractiveTarget(ev.target)) return;
      ev.preventDefault();
      sendWinAction("drag");
    });
    el.addEventListener("dblclick", (ev) => {
      if (!isNativeWin) return;
      if (isInteractiveTarget(ev.target)) return;
      ev.preventDefault();
      sendWinAction("toggle_maximize").then((j) => { if (j && typeof j.maximized === "boolean") applyMaxState(j.maximized); });
    });
  };
  bindDragStrip(document.querySelector("header.topbar"));
  bindDragStrip(document.querySelector(".ag-sb-top"));

  let resizeSyncTmr = null;
  window.addEventListener("resize", () => {
    if (!isNativeWin) return;
    clearTimeout(resizeSyncTmr);
    resizeSyncTmr = setTimeout(syncWinState, 120);
  });
  syncWinState();
});

safeInit("renderSidebar", () => renderSidebar());
safeInit("renderMessages", () => renderMessages());
safeInit("applyInitialDraft", () => applyActiveChatToComposer({ refreshPrompt: false }));
safeInit("syncChatsFromDisk", () => {
  const p = syncChatsFromDisk();
  if (p && typeof p.catch === "function") p.catch((err) => reportUiErr("syncChatsFromDisk", err?.message || String(err)));
});
safeInit("syncDraftStateFromDisk", () => {
  const p = syncDraftStateFromDisk();
  if (p && typeof p.catch === "function") p.catch((err) => reportUiErr("syncDraftStateFromDisk", err?.message || String(err)));
});
pollTelemetry();
syncTopbarModelSelect();
loadMcp();
renderBuiltinToolsGrid();
refreshAssembledPrompt(currentChat(), { force: true });
setInterval(pollTelemetry, 1500);
