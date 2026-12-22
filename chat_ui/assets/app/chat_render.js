/* PolyStudio App – Message/block DOM builders, incremental streaming render & header context popover */
"use strict";

/* ===== DOM Builders for Blocks (Incremental & Full) ===== */
const MCP_STREAM_MAX_CHARS = 65536;

function decodeStreamingJsonChunk(raw) {
  // Make raw streamed JSON tool arguments readable line-by-line (decode \n, \t, \", \\)
  let out = "";
  for (let i = 0; i < raw.length; i++) {
    const ch = raw[i];
    if (ch === "\\" && i + 1 < raw.length) {
      const nx = raw[i + 1];
      if (nx === "n") { out += "\n"; i++; continue; }
      if (nx === "r") { i++; continue; }
      if (nx === "t") { out += "\t"; i++; continue; }
      if (nx === '"') { out += '"'; i++; continue; }
      if (nx === "\\") { out += "\\"; i++; continue; }
      if (nx === "/") { out += "/"; i++; continue; }
    }
    out += ch;
  }
  return out;
}

function formatMcpArguments(args) {
  if (args == null) return "";
  if (typeof args === "string") return args.slice(0, 12000) + (args.length > 12000 ? "\n…(truncated)" : "");
  if (typeof args === "object" && !Array.isArray(args)) {
    const entries = Object.entries(args);
    const hasMultiline = entries.some(([, v]) => typeof v === "string" && (v.includes("\n") || v.length > 160));
    if (hasMultiline) {
      const parts = [];
      for (const [k, v] of entries) {
        if (typeof v === "string" && (v.includes("\n") || v.length > 160)) {
          const capped = v.length > 12000 ? (v.slice(0, 12000) + `\n…(truncated, ${fmt(v.length)} chars total)`) : v;
          parts.push(`${k} (${fmt(v.length)} chars):\n${capped}`);
        } else {
          parts.push(`${k}: ${JSON.stringify(v)}`);
        }
      }
      return parts.join("\n\n");
    }
  }
  const s = JSON.stringify(args, null, 2);
  return s.length > 12000 ? (s.slice(0, 12000) + "\n…(truncated)") : s;
}

function flushMcpStreamBody(detailsEl) {
  const st = detailsEl._streamState;
  if (!st || !detailsEl.open) return;
  const bodyEl = detailsEl.querySelector(":scope > .mcp-event-body");
  if (!bodyEl) return;
  const prefix = st.trimmed ? `…(showing last ${fmt(st.buf.length)} of ${fmt(st.totalChars)} chars)\n` : "";
  const text = st.buf ? ("Writing arguments:\n" + prefix + st.buf) : "Waiting for tool…";
  if (!st.textNode || st.textNode.parentNode !== bodyEl) {
    bodyEl.textContent = "";
    st.textNode = document.createTextNode(text);
    bodyEl.appendChild(st.textNode);
  } else {
    st.textNode.data = text;
  }
  st.dirty = false;
  if (st.autoFollow) bodyEl.scrollTop = bodyEl.scrollHeight;
}

function fillMcpCardElement(detailsEl, ev) {
  const title = ev.tool ? `${ev.server ? ev.server + " / " : ""}${ev.tool}` : (ev.name || "MCP Tool");
  const status = ev.status || "running…";
  const dur = ev.ms != null ? ` · ${(ev.ms / 1000).toFixed(1)}s` : "";
  const color = ev.ok === false ? "var(--err)" : ev.ok === true ? "var(--ok)" : "var(--accent)";
  const sum = detailsEl.querySelector(":scope > summary");
  const st = detailsEl._streamState;
  const liveChars = (st && ev.arguments == null && st.totalChars > 0) ? ` · ${fmt(st.totalChars)} chars` : "";
  sum.innerHTML = `MCP · ${esc(title)} <span style="color:${color}; font-weight:500;">(${esc(status)}${esc(dur)}${esc(liveChars)})</span>`;

  // While tool arguments are actively streaming, only touch DOM if the user opened this <details> card!
  if (st && ev.arguments == null && ev.text == null && !(ev.images && ev.images.length)) {
    if (detailsEl.open) flushMcpStreamBody(detailsEl);
    return;
  }

  const sections = [];
  if (ev.arguments != null) {
    sections.push("Arguments:\n" + formatMcpArguments(ev.arguments));
  }
  if (ev.text != null) {
    sections.push("Result:\n" + String(ev.text).slice(0, 4000) + (ev.truncated ? "\n…(truncated)" : ""));
  }
  const bodyEl = detailsEl.querySelector(":scope > .mcp-event-body");
  const wasNear = isNearBottom(bodyEl, 36);
  const media = [];
  for (const im of (ev.images || [])) {
    const src = typeof im === "string" ? im : (im.url || im.src || "");
    if (src && /^(\/tool-media\/|data:image\/|https?:\/\/)/.test(src)) {
      media.push(`<img class="mcp-media-img" src="${esc(src)}" alt="MCP tool image">`);
    }
  }
  bodyEl.innerHTML = esc(sections.join("\n\n") || "Waiting for tool…") + media.join("");
  if (media.length && !detailsEl.dataset.userToggled) detailsEl.open = true;
  if (wasNear) bodyEl.scrollTop = bodyEl.scrollHeight;
}

let exactHeaderCtx = null;
let exactCountTimer = null;
let exactCountMaxTimer = null;
let exactCountAbort = null;
let exactCountSeq = 0;
let streamLiveState = null;

function extractBlocksAfterCompaction(m) {
  if (!m || !Array.isArray(m.blocks)) return [];
  let lastComp = -1;
  for (let i = m.blocks.length - 1; i >= 0; i--) {
    if (m.blocks[i] && m.blocks[i].type === "compaction") {
      lastComp = i;
      break;
    }
  }
  return lastComp >= 0 ? m.blocks.slice(lastComp + 1) : m.blocks;
}

function extractAssistantReasoning(m, afterCompactionOnly = false) {
  if (!m) return "";
  const srcBlocks = afterCompactionOnly ? extractBlocksAfterCompaction(m) : (Array.isArray(m.blocks) ? m.blocks : []);
  const thinks = srcBlocks
    .filter((b) => b && b.type === "think" && b.text && b.text.trim())
    .map((b) => b.text.trim());
  if (thinks.length) return thinks.join("\n\n");
  if (afterCompactionOnly) return "";
  return (m.reasoning || "").trim();
}

function extractAssistantContent(m, afterCompactionOnly = false) {
  if (!m) return "";
  if (afterCompactionOnly && Array.isArray(m.blocks) && m.blocks.length) {
    const texts = extractBlocksAfterCompaction(m)
      .filter((b) => b && b.type === "text" && b.text)
      .map((b) => b.text);
    return stripFakeActionTags(texts.join(""));
  }
  return stripFakeActionTags(m.content || "");
}

function isInlineAutoCompaction(c, comp) {
  if (!c || !comp || comp.mode === "manual") return -1;
  const msgs = c.messages || [];
  if (Number.isInteger(comp.inlineInMsgIdx) && comp.inlineInMsgIdx >= 0 && comp.inlineInMsgIdx < msgs.length) {
    const m = msgs[comp.inlineInMsgIdx];
    if (m && Array.isArray(m.blocks) && m.blocks.some((b) => b && b.type === "compaction")) {
      return comp.inlineInMsgIdx;
    }
  }
  // Backward compatibility with chats saved before inlineInMsgIdx existed
  if (Number.isInteger(comp.upToMsgIdx) && comp.upToMsgIdx >= 0 && comp.upToMsgIdx < msgs.length) {
    const m = msgs[comp.upToMsgIdx];
    if (m && Array.isArray(m.blocks) && m.blocks.some((b) => b && b.type === "compaction")) {
      return comp.upToMsgIdx;
    }
  }
  return -1;
}

function isCompactionValidForLen(c, comp, keptLen) {
  if (!comp || !(comp.fullCheckpoint || comp.summary)) return false;
  if (comp.mode === "manual") {
    return Number.isInteger(comp.upToMsgIdx) && comp.upToMsgIdx > 0 && comp.upToMsgIdx <= keptLen;
  }
  const inlineIdx = Number.isInteger(comp.inlineInMsgIdx) ? comp.inlineInMsgIdx : comp.upToMsgIdx;
  return Number.isInteger(inlineIdx) && inlineIdx >= 0 && inlineIdx < keptLen && (comp.upToMsgIdx || 0) <= keptLen;
}

function rollbackCompactionToMsgCount(c, keptLen) {
  if (!c) return;
  if (!Array.isArray(c.compactionHistory)) c.compactionHistory = [];
  while (c.compaction && !isCompactionValidForLen(c, c.compaction, keptLen)) {
    c.compaction = c.compactionHistory.length ? c.compactionHistory.pop() : null;
  }
  c.compactionHistory = c.compactionHistory.filter((h) => isCompactionValidForLen(c, h, keptLen));
}

function getEstimatedToolTokens(mode = currentEngineMode(), c = currentChat()) {
  const mt = buildActiveToolsPayload(mode, c);
  let builtinTok = 0;
  for (const g of mt.builtin) {
    const meta = BUILTIN_GROUP_META.find((x) => x.id === g);
    builtinTok += Number(perGroupTokCache.builtin?.[g]) || (meta ? meta.defaultTok : 900);
  }
  let mcpTok = 0;
  const extList = getKnownExternalMcps(mode, true);
  const liveMap = new Map(extList.map((s) => [s.name, s]));
  let addedLazyGatewayEst = false;
  for (const s of mt.mcp) {
    if (perGroupTokCache.mcp?.[s] > 0) {
      mcpTok += Number(perGroupTokCache.mcp[s]);
    } else {
      const info = liveMap.get(s);
      const cnt = (info && info.toolsCount > 0) ? info.toolsCount : 12;
      mcpTok += (addedLazyGatewayEst ? 0 : 165) + cnt * 6;
      addedLazyGatewayEst = true;
    }
  }
  return { builtinTok, mcpTok };
}

function activeHeaderCtxKey(c = currentChat()) {
  const mode = currentEngineMode();
  const draft = typeof getComposerApiPreviewText === "function" ? getComposerApiPreviewText() : "";
  const attSig = (pendingAttachments || []).map((a) => `${a.name || ""}:${a.size || 0}:${a.uploading ? 1 : 0}`).join(",");
  const msgCount = c ? (c.messages || []).length : 0;
  const compUpTo = c?.compaction?.upToMsgIdx || 0;
  const tools = buildActiveToolsPayload(mode, c);
  const sysTxt = getAssembledSystemPrompt(c);
  return [
    c ? c.id : `draft:${draftState.projectId || ""}`,
    msgCount,
    compUpTo,
    mode,
    tools.builtin.join(","),
    tools.mcp.join(","),
    getChatEffort(c) || "",
    getChatSystemPreset(c) || "",
    customizationsRevision,
    sysTxt.length,
    draft.length,
    attSig,
  ].join("|");
}

function getEstimatedBreakdown(c = currentChat()) {
  const sysTxt = getAssembledSystemPrompt(c);
  let sysBaseTok = 0;
  let rulesSkillsTok = 0;
  if (assembledPromptState.loaded && assembledPromptState.parts.length && sysTxt) {
    for (const p of assembledPromptState.parts) {
      const tk = estTokens(p.text || "");
      if (p.category === "rules" || p.category === "skills") rulesSkillsTok += tk;
      else sysBaseTok += tk;
    }
  } else if (sysTxt) {
    sysBaseTok = estTokens(sysTxt);
  }

  const { builtinTok, mcpTok } = getEstimatedToolTokens(currentEngineMode(), c);
  let compactTok = 0;
  let historyTok = 0;
  let imagesTok = 0;
  let draftTok = 0;
  const templateTok = 16;

  const msgsAll = c?.messages || [];
  const inlineCompIdx = (c && c.compaction) ? isInlineAutoCompaction(c, c.compaction) : -1;
  const hasComp = !!(
    c && c.compaction
    && (c.compaction.fullCheckpoint || c.compaction.summary)
    && c.compaction.upToMsgIdx >= 0
    && c.compaction.upToMsgIdx <= msgsAll.length
    && (c.compaction.upToMsgIdx > 0 || inlineCompIdx >= 0)
  );
  const startIdx = hasComp ? Math.min(c.compaction.upToMsgIdx, msgsAll.length) : 0;
  if (hasComp) {
    compactTok = estTokens(c.compaction.fullCheckpoint || c.compaction.summary) + 24;
  }
  for (let i = startIdx; i < msgsAll.length; i++) {
    const m = msgsAll[i];
    if (!m) continue;
    if (m.role === "assistant") {
      const postOnly = !!(hasComp && i === inlineCompIdx && c.compaction.reason !== "pre_entry");
      const histMsgs = buildAssistantHistoryMessages(m, postOnly, i);
      for (const hm of histMsgs) {
        if (hm.reasoning_content) historyTok += estTokens(hm.reasoning_content) + 4;
        if (hm.content) historyTok += estTokens(hm.content) + 6;
        if (Array.isArray(hm.tool_calls) && hm.tool_calls.length) {
          for (const tc of hm.tool_calls) {
            historyTok += estTokens((tc.function?.name || "") + (tc.function?.arguments || "")) + 10;
          }
        }
      }
    } else {
      historyTok += estTokens(m.content || "") + 6;
      imagesTok += (m.images || []).length * 1026;
      for (const a of (m.attachments || [])) {
        if (a.kind === "image" && !a.is_svg) imagesTok += 1026;
        else if (a.kind === "video") { imagesTok += ((a.keyframes || []).length || 1) * 1026; historyTok += 80; }
        else {
          if (Array.isArray(a.visual_pages) && a.visual_pages.length) imagesTok += a.visual_pages.length * 1026;
          if (a.inline_text) historyTok += estTokens(a.inline_text) + 40;
          else historyTok += 40;
        }
      }
    }
  }
  const viewingActiveStream = !!(abortCtrl && streamingChatId && activeChatId === streamingChatId);
  if (!viewingActiveStream) {
    const draftTxt = (typeof getComposerApiPreviewText === "function" ? getComposerApiPreviewText() : "").trim();
    const draftAtts = (pendingAttachments || []).filter((a) => a && !a.uploading);
    if (draftTxt || draftAtts.length) {
      draftTok += estTokens(draftTxt) + 6;
      for (const a of draftAtts) {
        if (a.kind === "image" && !a.is_svg) imagesTok += 1026;
        else if (a.kind === "video") { imagesTok += ((a.keyframes || []).length || 1) * 1026; draftTok += 80; }
        else {
          if (Array.isArray(a.visual_pages) && a.visual_pages.length) imagesTok += a.visual_pages.length * 1026;
          if (a.inline_text) draftTok += estTokens(a.inline_text) + 40;
          else draftTok += 40;
        }
      }
    }
  }
  const total = templateTok + sysBaseTok + rulesSkillsTok + builtinTok + mcpTok + compactTok + historyTok + imagesTok + draftTok;
  return {
    exact: false,
    total,
    system: sysBaseTok,
    rules: rulesSkillsTok,
    builtin_tools: builtinTok,
    external_mcp: mcpTok,
    compaction: compactTok,
    history: historyTok,
    images: imagesTok,
    draft: draftTok,
    template: templateTok,
  };
}

function estimateSavedChatTokens(c = currentChat()) {
  return getEstimatedBreakdown(c).total;
}

function stripImagesForCount(msgs) {
  let imgCount = 0;
  const lite = [];
  for (const m of msgs) {
    if (!m || typeof m !== "object") continue;
    if (Array.isArray(m.content)) {
      const texts = [];
      for (const part of m.content) {
        if (!part || typeof part !== "object") continue;
        if (part.type === "image_url") {
          imgCount += 1;
        } else if (part.type === "text" && part.text) {
          texts.push(String(part.text));
        }
      }
      const copy = { ...m, content: texts.join("\n") };
      lite.push(copy);
    } else {
      lite.push(m);
    }
  }
  return { lite, imgCount };
}

function buildCountPayload(c = currentChat(), wantBreakdown = true, wantPerGroup = false) {
  const target = c || { id: draftId, projectId: draftState.projectId, messages: [] };
  const apiMsgs = buildApiMessages(target);
  const viewingActiveStream = !!(abortCtrl && streamingChatId && activeChatId === streamingChatId);
  let hasDraft = false;
  if (!viewingActiveStream) {
    const draftTxt = (typeof getComposerApiPreviewText === "function" ? getComposerApiPreviewText() : "").trim();
    const draftAtts = (pendingAttachments || []).filter((a) => a && !a.uploading);
    if (draftTxt || draftAtts.length) {
      hasDraft = true;
      apiMsgs.push({ role: "user", content: buildUserApiContent(draftTxt, [], draftAtts) });
    }
  }
  const { lite, imgCount } = stripImagesForCount(apiMsgs);
  const toolsPayload = buildActiveToolsPayload(currentEngineMode(), c);
  const hasTools = (toolsPayload.builtin.length + toolsPayload.mcp.length) > 0;
  const promptParts = {};
  if (wantBreakdown && assembledPromptState.loaded && assembledPromptState.parts.length) {
    const baseText = assembledPromptState.parts
      .filter((p) => p.category !== "rules" && p.category !== "skills")
      .map((p) => p.text || "")
      .filter(Boolean)
      .join("\n\n");
    const rulesText = assembledPromptState.parts
      .filter((p) => p.category === "rules" || p.category === "skills")
      .map((p) => p.text || "")
      .filter(Boolean)
      .join("\n\n");
    if (baseText) promptParts.system_base = baseText;
    if (rulesText) promptParts.rules_skills = rulesText;
  }
  const body = {
    model: serverModelName || "strata",
    messages: lite,
    reasoning_effort: getChatEffort(c),
    strata_mcp: hasTools,
    strata_tools: toolsPayload,
    image_count: imgCount,
    has_draft: hasDraft,
    want_breakdown: !!wantBreakdown,
    want_per_group: !!wantPerGroup,
  };
  if (Object.keys(promptParts).length) body.prompt_parts = promptParts;
  return { hasDraft, body };
}

let hasCachedPerGroupExact = false;
async function runExactHeaderCtxNow(wantBreakdown = true) {
  clearTimeout(exactCountTimer); exactCountTimer = null;
  clearTimeout(exactCountMaxTimer); exactCountMaxTimer = null;
  if (abortCtrl && streamingChatId && activeChatId === streamingChatId) return;
  if (currentServerState === "offline" || currentServerState === "starting") return;
  const c = currentChat();
  const key = activeHeaderCtxKey(c);
  const wantPerGroup = !hasCachedPerGroupExact || !!wantBreakdown;
  const { hasDraft, body } = buildCountPayload(c, true, wantPerGroup);
  if (exactCountAbort) {
    try { exactCountAbort.abort(); } catch {}
  }
  const ac = new AbortController();
  exactCountAbort = ac;
  const seq = ++exactCountSeq;
  const timeoutId = setTimeout(() => { try { ac.abort(); } catch {} }, 2500);
  try {
    const resp = await fetch("/v1/count_tokens", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: ac.signal,
    });
    if (!resp.ok) return;
    const d = await resp.json();
    if (seq !== exactCountSeq) return;
    if (typeof d.input_tokens !== "number") return;
    if (d.per_builtin_group || d.per_mcp_server) {
      hasCachedPerGroupExact = true;
      savePerGroupTokCache(d.per_builtin_group, d.per_mcp_server);
      if ($("tools-popover") && !$("tools-popover").hidden) renderToolsPopover();
      renderBuiltinToolsGrid();
    }
    // Split system tokens into Base System Prompt vs Rules & Skills using exact Qwen4 part_tokens
    const rawBd = d.breakdown && typeof d.breakdown === "object" ? { ...d.breakdown } : null;
    let bd = null;
    if (rawBd) {
      const sysTotal = Number(rawBd.system) || 0;
      const pt = d.part_tokens || {};
      let sysBase = sysTotal;
      let rulesSk = 0;
      if (typeof pt.rules_skills === "number" && pt.rules_skills > 0) {
        rulesSk = Math.min(sysTotal, pt.rules_skills);
        sysBase = Math.max(0, sysTotal - rulesSk);
      } else if (typeof pt.system_base === "number" && sysTotal > pt.system_base) {
        sysBase = pt.system_base;
        rulesSk = Math.max(0, sysTotal - sysBase);
      }
      bd = {
        exact: true,
        total: d.input_tokens,
        system: sysBase,
        rules: rulesSk,
        builtin_tools: Number(rawBd.builtin_tools) || 0,
        external_mcp: Number(rawBd.external_mcp) || 0,
        compaction: Number(rawBd.compaction) || 0,
        history: Number(rawBd.history) || 0,
        images: Number(rawBd.images) || 0,
        draft: Number(rawBd.draft) || 0,
        template: Number(rawBd.template) || 0,
      };
    }
    exactHeaderCtx = {
      key,
      total: d.input_tokens,
      text: d.text_tokens || 0,
      image: d.image_tokens || 0,
      mcpTools: d.mcp_tools_count || 0,
      mcpTok: typeof d.mcp_tokens === "number" ? d.mcp_tokens : 0,
      hasDraft,
      breakdown: bd,
    };
    if (!(abortCtrl && streamingChatId && activeChatId === streamingChatId)) {
      updateHeaderCtx(null);
    }
  } catch {
    // Server offline / aborted -> keep fallback cleanly
  } finally {
    clearTimeout(timeoutId);
    if (exactCountAbort === ac) exactCountAbort = null;
  }
}

function requestExactHeaderCtx({ immediate = false, wantBreakdown = true } = {}) {
  if (abortCtrl && streamingChatId && activeChatId === streamingChatId) return;
  if (currentServerState === "offline" || currentServerState === "starting" || getChatModelId(currentChat()) !== getActiveEngineModelId()) {
    exactHeaderCtx = null;
    updateHeaderCtx(null);
    return;
  }
  if (immediate) {
    runExactHeaderCtxNow(wantBreakdown);
    return;
  }
  clearTimeout(exactCountTimer);
  exactCountTimer = setTimeout(() => {
    runExactHeaderCtxNow(wantBreakdown);
  }, 350);
  if (!exactCountMaxTimer) {
    exactCountMaxTimer = setTimeout(() => {
      exactCountMaxTimer = null;
      runExactHeaderCtxNow(wantBreakdown);
    }, 1000);
  }
}

/* ===== Header Context Breakdown Popover (Horizontal Stacked Bar) ===== */
let ctxPopOpen = false;
let ctxPopHoverTmr = null;
let ctxPopLeaveTmr = null;
let ctxPopPinned = false;
let lastLiveHeaderCtx = null;

function getActiveContextBreakdown() {
  const isStreamingHere = !!(abortCtrl && streamingChatId && activeChatId === streamingChatId);
  const online = currentServerState !== "offline" && currentServerState !== "starting";
  if (exactHeaderCtx && exactHeaderCtx.breakdown && online && !isStreamingHere) {
    return exactHeaderCtx.breakdown;
  }
  const est = getEstimatedBreakdown(currentChat());
  if (isStreamingHere && lastLiveHeaderCtx && lastLiveHeaderCtx > 0) {
    const baseBd = (exactHeaderCtx && exactHeaderCtx.breakdown) ? { ...exactHeaderCtx.breakdown } : est;
    const fixedSum = (baseBd.system || 0) + (baseBd.rules || 0) + (baseBd.builtin_tools || 0) +
      (baseBd.external_mcp || 0) + (baseBd.compaction || 0) + (baseBd.images || 0) + (baseBd.template || 0);
    return {
      ...baseBd,
      exact: true,
      total: lastLiveHeaderCtx,
      draft: 0,
      history: Math.max(0, lastLiveHeaderCtx - fixedSum),
    };
  }
  return est;
}

function positionCtxPopover() {
  const pop = $("ctx-popover");
  const wrap = $("hdr-ctx-wrap");
  if (!pop || !wrap || pop.hidden) return;
  const rect = wrap.getBoundingClientRect();
  const popW = Math.min(370, window.innerWidth - 24);
  let left = rect.left + rect.width / 2 - popW / 2;
  left = Math.max(12, Math.min(left, window.innerWidth - popW - 12));
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(rect.bottom + 8)}px`;
}

function renderCtxPopover() {
  const pop = $("ctx-popover");
  if (!pop || !ctxPopOpen) return;
  const c = currentChat();
  const ctx = getEffectiveMaxCtx(c);
  const effB = paceEffectiveBudget(ctx, getChatEffort(c), getChatBudget(c));
  const curThr = paceCompactionThreshold(ctx, effB, getChatCompactPolicy(c), getChatCompactCustomLimit(c));
  const bd = getActiveContextBreakdown();
  const total = Math.max(0, Number(bd.total) || 0);
  const pct = ctx > 0 ? ((total / ctx) * 100) : 0;
  const thrPct = Math.min(99.5, Math.max(5, (curThr / ctx) * 100));
  const freeBefore = Math.max(0, curThr - total);
  const tilde = bd.exact ? "" : "~";
  const tokUnit = t("chat.tokShort");

  const segments = [
    { key: "system",        label: t("ctxpop.segSystem"),   val: bd.system || 0,        color: "#5B88E5" },
    { key: "rules",         label: t("ctxpop.segRules"),    val: bd.rules || 0,         color: "#38BDF8" },
    { key: "builtin_tools", label: t("ctxpop.segBuiltin"),  val: bd.builtin_tools || 0, color: "#34D399" },
    { key: "external_mcp",  label: t("ctxpop.segMcp"),      val: bd.external_mcp || 0,  color: "#A78BFA" },
    { key: "compaction",    label: t("ctxpop.segCompact"),  val: bd.compaction || 0,    color: "#F59E0B" },
    { key: "history",       label: t("ctxpop.segHistory"),  val: (bd.history || 0) + (bd.template || 0), color: "#94A3B8" },
    { key: "images",        label: t("ctxpop.segImages"),   val: bd.images || 0,        color: "#F472B6" },
    { key: "draft",         label: t("ctxpop.segDraft"),    val: bd.draft || 0,         color: "#FB923C" },
  ];
  const visibleSegs = segments.filter((s) => s.val > 0);
  const barSegsHtml = visibleSegs.map((s) => {
    const w = Math.max(0.5, (s.val / ctx) * 100);
    return `<div class="ctx-seg" style="width:${w.toFixed(2)}%; background:${s.color};" title="${esc(s.label)}: ${tilde}${fmt(s.val)} ${esc(tokUnit)}"></div>`;
  }).join("");

  const legendItems = visibleSegs.length ? visibleSegs : [segments[0]];
  const legendHtml = legendItems.map((s) => {
    const sp = ctx > 0 ? ((s.val / ctx) * 100) : 0;
    const pctTxt = sp >= 0.1 ? `${sp.toFixed(1)}%` : (s.val > 0 ? "<0.1%" : "0%");
    return `<div class="ctx-legend-item">
        <span class="ctx-dot" style="background:${s.color};"></span>
        <span class="ctx-legend-lbl">${esc(s.label)}</span>
        <span class="ctx-legend-val">${tilde}${fmt(s.val)} <span style="color:var(--ink-faint);font-weight:400;">(${pctTxt})</span></span>
      </div>`;
  }).join("");

  pop.innerHTML = `
      <div class="ctx-pop-head">
        <span class="ctx-pop-title">${esc(t("ctxpop.title"))}</span>
        <span class="ctx-pop-total">${tilde}${fmt(total)} / ${fmtK(ctx)} (${pct.toFixed(1)}%)</span>
      </div>
      <div class="ctx-stacked-wrap">
        <div class="ctx-stacked-bar">${barSegsHtml}</div>
        <div class="ctx-thr-tick" style="left:${thrPct.toFixed(1)}%;" title="${esc(t("ctxpop.threshold"))}: ${fmt(curThr)}"></div>
      </div>
      <div class="ctx-legend-grid">${legendHtml}</div>
      <div class="ctx-pop-foot">
        <span>${esc(t("ctxpop.threshold"))}: ${fmt(curThr)}</span>
        <span>${esc(t("ctxpop.freeBefore"))}: ${tilde}${fmt(freeBefore)} ${esc(tokUnit)}</span>
      </div>
      ${!bd.exact ? `<div style="font-size:10.8px; color:var(--ink-faint); margin-top:-4px;">${esc(t("ctxpop.engineOffline"))}</div>` : ""}`;
  positionCtxPopover();
}

function openCtxPopover({ pin = false } = {}) {
  const pop = $("ctx-popover");
  const wrap = $("hdr-ctx-wrap");
  if (!pop || !wrap) return;
  clearTimeout(ctxPopLeaveTmr);
  ctxPopOpen = true;
  if (pin) ctxPopPinned = true;
  pop.hidden = false;
  wrap.classList.add("is-open");
  wrap.setAttribute("aria-expanded", "true");
  renderCtxPopover();
}
function closeCtxPopover(force = false) {
  if (ctxPopPinned && !force) return;
  const pop = $("ctx-popover");
  const wrap = $("hdr-ctx-wrap");
  ctxPopOpen = false;
  ctxPopPinned = false;
  if (pop) pop.hidden = true;
  if (wrap) {
    wrap.classList.remove("is-open");
    wrap.setAttribute("aria-expanded", "false");
  }
}
(function bindCtxPopoverEvents() {
  const wrap = $("hdr-ctx-wrap");
  const pop = $("ctx-popover");
  if (!wrap || !pop) return;
  wrap.addEventListener("mouseenter", () => {
    clearTimeout(ctxPopLeaveTmr);
    clearTimeout(ctxPopHoverTmr);
    ctxPopHoverTmr = setTimeout(() => openCtxPopover({ pin: false }), 120);
  });
  wrap.addEventListener("mouseleave", () => {
    clearTimeout(ctxPopHoverTmr);
    if (!ctxPopPinned) {
      ctxPopLeaveTmr = setTimeout(() => closeCtxPopover(false), 220);
    }
  });
  pop.addEventListener("mouseenter", () => clearTimeout(ctxPopLeaveTmr));
  pop.addEventListener("mouseleave", () => {
    if (!ctxPopPinned) {
      ctxPopLeaveTmr = setTimeout(() => closeCtxPopover(false), 180);
    }
  });
  wrap.addEventListener("click", (e) => {
    e.stopPropagation();
    if (ctxPopOpen && ctxPopPinned) closeCtxPopover(true);
    else openCtxPopover({ pin: true });
  });
  wrap.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      if (ctxPopOpen && ctxPopPinned) closeCtxPopover(true);
      else openCtxPopover({ pin: true });
    }
  });
  document.addEventListener("click", (e) => {
    if (ctxPopOpen && !e.target.closest("#ctx-popover, #hdr-ctx-wrap")) closeCtxPopover(true);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && ctxPopOpen) closeCtxPopover(true);
  });
  window.addEventListener("resize", () => { if (ctxPopOpen) positionCtxPopover(); });
})();

function updateHeaderCtx(liveCtx = null) {
  const c = currentChat();
  const ctx = getEffectiveMaxCtx(c);
  const maxK = fmtK(ctx);
  const effB = paceEffectiveBudget(ctx, getChatEffort(c), getChatBudget(c));
  const curThr = paceCompactionThreshold(ctx, effB, getChatCompactPolicy(c), getChatCompactCustomLimit(c));
  const el = $("hdr-ctx");
  const wrap = $("hdr-ctx-wrap");
  if (!el || !wrap) return;
  el.classList.remove("ctx-pill-warn", "ctx-pill-crit");
  let usedVal = 0;
  lastLiveHeaderCtx = liveCtx;
  const sameModelAsEngine = getChatModelId(c) === getActiveEngineModelId();
  if (liveCtx != null && liveCtx > 0 && sameModelAsEngine) {
    usedVal = liveCtx;
    el.textContent = `${fmt(liveCtx)} / ${maxK}`;
    el.style.color = "var(--accent)";
  } else if (sameModelAsEngine && exactHeaderCtx && exactHeaderCtx.total >= 0 && currentServerState !== "offline" && currentServerState !== "starting") {
    usedVal = exactHeaderCtx.total;
    el.textContent = `${fmt(usedVal)} / ${maxK}`;
    el.style.color = "";
  } else {
    const saved = estimateSavedChatTokens();
    usedVal = saved;
    el.textContent = `~${fmt(saved)} / ${maxK}`;
    el.style.color = "";
  }
  if (usedVal >= curThr * 0.97) {
    el.classList.add("ctx-pill-crit");
  } else if ((curThr - usedVal) < ctx * 0.15) {
    el.classList.add("ctx-pill-warn");
  }
  if (ctxPopOpen) renderCtxPopover();
}

function formatThinkMeta(b) {
  const ch = (b && b.text ? b.text.length : 0);
  const ex = Number(b && b.exactTokens) || 0;
  if (ex > 0) {
    return `(${fmt(ex)} ${t("chat.tokShort")} · ${fmt(ch)} ${t("chat.charsShort")})`;
  }
  return `(~${fmt(estTokens(b && b.text ? b.text : ""))} ${t("chat.tokShort")} · ${fmt(ch)} ${t("chat.charsShort")})`;
}

function createBlockDom(b, isStreamingLast, showUndo = false) {
  if (b.type === "think") {
    const det = document.createElement("details");
    det.className = "soft-details";
    if (isStreamingLast) det.open = true;
    det.addEventListener("toggle", () => { det.dataset.userToggled = "1"; });
    const sum = document.createElement("summary");
    const labelSpan = document.createElement("span");
    labelSpan.textContent = isStreamingLast ? t("chat.thinkingNow") : t("chat.thoughtProcess");
    const metaSpan = document.createElement("span");
    metaSpan.style.cssText = "color:var(--ink-faint); font-weight:400;";
    metaSpan.textContent = formatThinkMeta(b);
    sum.append(labelSpan, metaSpan);
    const body = document.createElement("div");
    body.className = "think-body";
    const textNode = document.createTextNode(b.text);
    body.appendChild(textNode);
    const state = { autoFollow: isStreamingLast };
    body.addEventListener("wheel", (ev) => { if (ev.deltaY < 0) state.autoFollow = false; }, { passive: true });
    body.addEventListener("scroll", () => {
      if (isNearBottom(body, 10)) state.autoFollow = true;
      else if (!isNearBottom(body, 28)) state.autoFollow = false;
    }, { passive: true });
    det.append(sum, body);
    return { el: det, labelSpan, metaSpan, body, textNode, state };
  }
  if (b.type === "mcp") {
    if (b.ev.event === "limit") {
      const div = document.createElement("div");
      div.className = "live-activity";
      div.style.cssText = "background:var(--warn-soft); color:var(--warn);";
      div.textContent = isRu()
        ? `Достигнут лимит шагов MCP (${b.ev.max_rounds}) – формирую итоговый ответ…`
        : `MCP round limit reached (${b.ev.max_rounds}) — writing final reply…`;
      return { el: div };
    }
    const det = document.createElement("details");
    det.className = "soft-details";
    const sum = document.createElement("summary");
    const body = document.createElement("div");
    body.className = "mcp-event-body";
    det.append(sum, body);
    det._streamState = { buf: "", totalChars: 0, trimmed: false, pendingSlash: false, autoFollow: true, textNode: null, dirty: false };
    body.addEventListener("wheel", (ev) => {
      if (ev.deltaY < 0 && det._streamState) det._streamState.autoFollow = false;
    }, { passive: true });
    body.addEventListener("scroll", () => {
      if (!det._streamState) return;
      if (isNearBottom(body, 12)) det._streamState.autoFollow = true;
      else if (!isNearBottom(body, 32)) det._streamState.autoFollow = false;
    }, { passive: true });
    det.addEventListener("toggle", () => {
      det.dataset.userToggled = "1";
      if (det.open && det._streamState && det._streamState.dirty) {
        flushMcpStreamBody(det);
      }
    });
    fillMcpCardElement(det, b.ev);
    return { el: det };
  }
  if (b.type === "compaction") {
    const ev = b.ev || {};
    const wrap = document.createElement("div");
    wrap.className = "compact-divider";
    const statsParts = [];
    if (ev.before_tok && ev.after_tok) {
      statsParts.push(`${fmtK(ev.before_tok)} → ${fmtK(ev.after_tok)}`);
    }
    if (ev.cache_hit_pct != null && ev.cache_hit_pct > 0) {
      statsParts.push(t("chat.compactCache", { pct: Number(ev.cache_hit_pct).toFixed(1) }));
    }
    if (ev.duration_s != null) {
      statsParts.push(`${Number(ev.duration_s).toFixed(1)}s`);
    }
    wrap.innerHTML =
      `<div class="compact-divider-head">` +
      `<span class="pace-compact-badge">${esc(t("chat.compactDivTitle"))}</span>` +
      `<span class="pace-compact-stats">${esc(statsParts.join(" · "))}</span>` +
      `<span class="spacer"></span>` +
      `<button type="button" class="btn btn-ghost compact-toggle-btn" style="padding:2px 8px; font-size:11.5px;">${esc(t("chat.compactShow"))}</button>` +
      (showUndo ? `<button type="button" class="btn btn-ghost compact-undo-btn" style="padding:2px 8px; font-size:11.5px;" title="${esc(t("chat.compactUndo"))}">${esc(t("chat.undo"))}</button>` : "") +
      `</div>` +
      `<div class="compact-summary-body" hidden>${renderMarkdown(ev.summary || "")}</div>`;
    return { el: wrap };
  }
  if (b.type === "question") {
    const ev = b.ev || {};
    const qs = Array.isArray(ev.questions) ? ev.questions : [];
    const ans = Array.isArray(ev.answers) ? ev.answers : [];
    const ru = isRu();
    const card = document.createElement("div");
    card.className = "question-resolved-card";
    if (!qs.length) {
      card.textContent = ev.skipped ? (ru ? "Вопрос пропущен" : "Question skipped") : (ru ? "Ответ отправлен" : "Answer submitted");
      return { el: card };
    }
    qs.forEach((q, qi) => {
      const qEl = document.createElement("div");
      qEl.className = "question-resolved-q";
      qEl.textContent = q.question || "";
      card.appendChild(qEl);
      const aRec = ans[qi] || {};
      const aEl = document.createElement("div");
      aEl.className = "question-resolved-a";
      const parts = [];
      if (Array.isArray(aRec.selected)) parts.push(...aRec.selected.filter(Boolean));
      if (aRec.custom && String(aRec.custom).trim()) parts.push(String(aRec.custom).trim());
      aEl.textContent = ev.skipped
        ? (ru ? "Пропущено" : "Skipped")
        : (parts.length ? parts.join(" · ") : (ru ? "(без ответа)" : "(no answer)"));
      card.appendChild(aEl);
    });
    return { el: card };
  }
  if (b.type === "plan_card") {
    const ru = isRu();
    const card = document.createElement("div");
    card.className = "plan-artifact-card";
    const nm = b.name || String(b.path || "").split(/[\\/]/).pop() || "plan.md";
    card.innerHTML =
      `<div class="plan-artifact-meta">` +
      `<div class="plan-artifact-title">${esc(nm)}</div>` +
      `<div class="plan-artifact-sub">${esc(ru ? "План готов · открой справа, чтобы читать и оставлять комментарии к строкам" : "Plan ready · open on the right to review and comment on lines")}</div>` +
      `</div>` +
      `<button type="button" class="btn btn-primary open-plan-card-btn" data-plan-path="${esc(b.path || "")}" style="padding:5px 11px; font-size:12px; flex-shrink:0;">${esc(ru ? "Открыть план →" : "Open plan →")}</button>`;
    return { el: card };
  }
  if (b.type === "steer") {
    const div = document.createElement("div");
    div.className = "mid-user-block";
    const badge = document.createElement("span");
    badge.className = "mid-user-badge";
    badge.textContent = "Queued message delivered · MCP context preserved";
    div.appendChild(badge);
    appendMessageMediaDom(div, b.images || [], b.attachments || []);
    const txtNode = document.createElement("div");
    txtNode.textContent = b.text || "";
    div.appendChild(txtNode);
    return { el: div };
  }
  const div = document.createElement("div");
  div.className = "msg-body";
  div.innerHTML = renderMarkdown(b.text || "");
  return { el: div };
}

function renderMessages() {
  if (exactHeaderCtx && exactHeaderCtx.key !== activeHeaderCtxKey()) {
    exactHeaderCtx = null;
  }
  updateHeaderCtx();
  requestExactHeaderCtx({ immediate: true });
  const c = currentChat();
  const box = $("messages-inner");
  box.innerHTML = "";
  if (!abortCtrl) activeStreamDom = null;
  syncDraftProjectUi();

  if (!c || !c.messages.length) {
    const ru = isRu();
    const mFull = activeModelFullName(c);
    box.innerHTML = ru ? `
        <div class="empty-state">
          <h1>${esc(mFull)} · PolyStudio</h1>
          <p>Локальная агентная среда на движке PolyStrata. Вставляй скриншоты через Ctrl+V, переключай глубину размышлений на лету или подключай MCP-инструменты.</p>
          <div class="quick-chips">
            <button type="button" class="quick-chip" data-prompt="Проверь C-функцию на переполнение целых и ошибки работы с памятью.">Аудит C-кода (ИБ)</button>
            <button type="button" class="quick-chip" data-prompt="Напиши чистый Python-скрипт для замера последовательной и случайной скорости чтения локального NVMe.">Системный скрипт Python</button>
            <button type="button" class="quick-chip" data-prompt="Осмотри текущую сцену Blender через MCP и выведи список всех объектов с их размерами.">Осмотр сцены Blender (MCP)</button>
          </div>
        </div>` : `
        <div class="empty-state">
          <h1>${esc(mFull)} · PolyStudio</h1>
          <p>Local agentic workspace powered by the PolyStrata engine. Paste screenshots with Ctrl+V, switch thinking effort on the fly, or enable MCP for Blender & Coding.</p>
          <div class="quick-chips">
            <button type="button" class="quick-chip" data-prompt="Audit a C function for integer overflows and memory safety bugs.">Infosec C Audit</button>
            <button type="button" class="quick-chip" data-prompt="Write a clean Python script to benchmark my local NVMe sequential vs random read speed.">Python Systems Script</button>
            <button type="button" class="quick-chip" data-prompt="Inspect the current Blender scene via MCP and list all objects with their dimensions.">Inspect Blender Scene (MCP)</button>
          </div>
        </div>`;
    syncStreamingUi();
    updateJumpBtn();
    return;
  }

  function appendCompactionDivider(comp) {
    const div = document.createElement("div");
    div.className = "compact-divider";
    const parts = [];
    if (comp.beforeTok) {
      parts.push(`${fmtK(comp.beforeTok)} → ${fmtK(comp.afterTok || estTokens(comp.summary))}`);
    } else {
      parts.push(`~${fmt(estTokens(comp.summary))} ${t("chat.tokShort")}`);
    }
    if (comp.cacheHitPct != null && comp.cacheHitPct > 0) {
      parts.push(t("chat.compactCache", { pct: Number(comp.cacheHitPct).toFixed(1) }));
    }
    if (comp.durationS != null) {
      parts.push(`${Number(comp.durationS).toFixed(1)}s`);
    }
    const focusTag = comp.focus ? ` · ${esc(comp.focus)}` : "";
    div.innerHTML =
      `<div class="compact-divider-head">` +
      `<span class="pace-compact-badge">${esc(t("chat.compactDivManual"))}</span>` +
      `<span class="pace-compact-stats">${esc(parts.join(" · "))}${focusTag}</span>` +
      `<span class="spacer"></span>` +
      `<button type="button" class="btn btn-ghost compact-toggle-btn" style="padding:2px 8px; font-size:11.5px;">${esc(t("chat.compactShow"))}</button>` +
      `<button type="button" class="btn btn-ghost compact-undo-btn" style="padding:2px 8px; font-size:11.5px;" title="${esc(t("chat.compactUndo"))}">${esc(t("chat.undo"))}</button>` +
      `</div>` +
      `<div class="compact-summary-body" hidden>${renderMarkdown(comp.summary)}</div>`;
    box.appendChild(div);
  }

  const hasValidComp = !!(c.compaction && (c.compaction.fullCheckpoint || c.compaction.summary));
  const inlineCompMsgIdx = hasValidComp ? isInlineAutoCompaction(c, c.compaction) : -1;
  const compIdx = (hasValidComp && c.compaction.upToMsgIdx > 0)
    ? Math.min(c.compaction.upToMsgIdx, c.messages.length)
    : 0;
  const drawStandaloneDivider = hasValidComp && inlineCompMsgIdx < 0 && compIdx > 0;

  c.messages.forEach((m, idx) => {
    if (drawStandaloneDivider && idx === compIdx) appendCompactionDivider(c.compaction);
    const isDimmed = compIdx > 0 && idx < compIdx;
    if (m.role === "user") {
      const row = document.createElement("div");
      row.className = "msg msg-user" + (isDimmed ? " msg-compacted" : "");
      row.dataset.midx = String(idx);
      appendMessageMediaDom(row, m.images || [], m.attachments || []);
      if (Array.isArray(m.fileComments) && m.fileComments.length) {
        const ru = isRu();
        const cBar = document.createElement("div");
        cBar.className = "msg-comments-bar";
        const cnt = m.fileComments.length;
        const lbl = ru
          ? `${cnt} ${cnt === 1 ? "комментарий" : (cnt < 5 ? "комментария" : "комментариев")}`
          : `${cnt} ${cnt === 1 ? "Comment" : "Comments"}`;
        cBar.innerHTML =
          `<button type="button" class="msg-comments-pill" data-toggle-msg-comments>` +
          `<span>💬</span><span>${esc(lbl)}</span></button>` +
          `<div class="msg-comments-list" hidden>` +
          m.fileComments.map((cm) => {
            const lRange = cm.startLine ? (cm.endLine && cm.endLine !== cm.startLine ? `L${cm.startLine}–L${cm.endLine}` : `L${cm.startLine}`) : "";
            return `<div class="comments-review-item">` +
              `<div class="comments-review-head">` +
              `<span class="comments-review-file" data-jump-path="${esc(cm.path || "")}" data-jump-start="${cm.startLine || ""}" data-jump-end="${cm.endLine || ""}">${esc(cm.name || String(cm.path || "").split(/[\\/]/).pop() || "file")}</span>` +
              (lRange ? `<span class="comments-review-lines">${esc(lRange)}</span>` : "") +
              `</div>` +
              (cm.selection ? `<div class="comments-review-sel">${esc(cm.selection.slice(0, 220))}</div>` : "") +
              `<div class="comments-review-txt">${esc(cm.comment || "")}</div>` +
              `</div>`;
          }).join("") +
          `</div>`;
        row.appendChild(cBar);
      }
      const bub = document.createElement("div");
      bub.className = "msg-bubble";
      const hasRichSegs = Array.isArray(m.segments) && m.segments.some((s) => s && (s.type === "quote" || s.type === "cmd"));
      if (hasRichSegs) {
        for (const seg of m.segments) {
          if (!seg) continue;
          if (seg.type === "text") {
            bub.appendChild(document.createTextNode(seg.text || ""));
          } else if (seg.type === "quote") {
            const qBtn = document.createElement("button");
            qBtn.type = "button";
            qBtn.className = "sent-chip is-quote";
            qBtn.dataset.quoteFull = seg.fullText || "";
            qBtn.title = isRu() ? "Кликни, чтобы увидеть полный текст цитаты" : "Click to view full quoted text";
            qBtn.innerHTML = `<span class="inline-chip-ico">“</span><span class="sent-chip-txt">${esc(seg.preview || makeQuotePreview(seg.fullText || ""))}</span>`;
            bub.appendChild(qBtn);
          } else if (seg.type === "cmd") {
            const cSp = document.createElement("span");
            cSp.className = `sent-chip ${seg.kind === "skill" ? "is-skill" : "is-cmd"}`;
            cSp.textContent = seg.label || ("/" + (seg.cmdId || ""));
            bub.appendChild(cSp);
          }
        }
        row.appendChild(bub);
      } else {
        bub.textContent = m.content || (m.attachments?.length || m.images?.length ? "" : "");
        if (m.content) row.appendChild(bub);
      }
      const act = document.createElement("div");
      act.className = "msg-actions";
      act.innerHTML =
        `<button type="button" class="btn btn-ghost copy-msg-btn" data-midx="${idx}" title="${esc(t("chat.copy"))}">${esc(t("chat.copy"))}</button>` +
        `<button type="button" class="btn btn-ghost edit-user-btn" data-midx="${idx}" title="${esc(isRu() ? "Изменить сообщение и перезапустить отсюда" : "Edit message and re-run from here")}">${esc(isRu() ? "Изменить" : "Edit")}</button>` +
        `<button type="button" class="btn btn-ghost rewind-user-btn" data-midx="${idx}" title="${esc(isRu() ? "Откатить чат до этого сообщения" : "Rewind chat to here and put text back in composer")}">${esc(isRu() ? "↩ Откатить" : "↩ Rewind")}</button>`;
      row.appendChild(act);
      box.appendChild(row);
      return;
    }

    if (m.streaming && c.id === streamingChatId && streamingRowEl) {
      box.appendChild(streamingRowEl);
      return;
    }

    const row = document.createElement("div");
    row.className = "msg msg-assistant" + (isDimmed ? " msg-compacted" : "");
    row.dataset.midx = String(idx);

    const meta = document.createElement("div");
    meta.className = "msg-meta";
    meta.innerHTML = `<strong>${esc(m.model_label || activeModelShortName(c))}</strong>${m.stats ? `<span>${esc(m.stats)}</span>` : ""}`;
    row.appendChild(meta);

    const blocksWrap = document.createElement("div");
    blocksWrap.className = "msg-blocks";

    if (Array.isArray(m.blocks) && m.blocks.length) {
      let lastInlineCompBi = -1;
      if (idx === inlineCompMsgIdx) {
        for (let ci = m.blocks.length - 1; ci >= 0; ci--) {
          if (m.blocks[ci] && m.blocks[ci].type === "compaction") {
            lastInlineCompBi = ci;
            break;
          }
        }
      }
      let bi = 0;
      while (bi < m.blocks.length) {
        const b = m.blocks[bi];
        if (ag && b.type === "mcp" && b.ev && b.ev.event !== "limit") {
          const evs = [];
          while (bi < m.blocks.length && m.blocks[bi].type === "mcp" && m.blocks[bi].ev && m.blocks[bi].ev.event !== "limit") {
            evs.push(m.blocks[bi].ev);
            bi++;
          }
          blocksWrap.appendChild(ag.createActionGroupEl(evs));
          continue;
        }
        const isUndoTarget = (idx === inlineCompMsgIdx && bi === lastInlineCompBi);
        blocksWrap.appendChild(createBlockDom(b, m.streaming && bi === m.blocks.length - 1, isUndoTarget).el);
        bi++;
      }
    } else {
      if (m.reasoning) blocksWrap.appendChild(createBlockDom({ type: "think", text: m.reasoning }, false).el);
      if (m.mcpEvents && m.mcpEvents.length) {
        if (ag) blocksWrap.appendChild(ag.createActionGroupEl(m.mcpEvents));
        else m.mcpEvents.forEach((ev) => blocksWrap.appendChild(createBlockDom({ type: "mcp", ev }, false).el));
      }
      blocksWrap.appendChild(createBlockDom({ type: "text", text: m.content || (m.streaming ? "" : "*(empty response)*") }, false).el);
    }
    if (ag && !m.streaming) {
      const chBar = ag.createChangesBarEl(m);
      if (chBar) blocksWrap.appendChild(chBar);
    }
    row.appendChild(blocksWrap);

    if (!m.streaming) {
      const isLast = idx === c.messages.length - 1;
      const act = document.createElement("div");
      act.className = "msg-actions";
      act.innerHTML = `<button type="button" class="btn btn-ghost copy-msg-btn" data-midx="${idx}">${esc(t("chat.copy"))}</button>` +
        (isLast ? `<button type="button" class="btn btn-ghost regen-btn">${esc(t("chat.regenerate"))}</button>` : "");
      row.appendChild(act);
    }
    box.appendChild(row);
  });
  if (drawStandaloneDivider && compIdx >= c.messages.length) appendCompactionDivider(c.compaction);

  if (ag) {
    ag.enhanceFileLinks(box);
    ag.renderMinimap();
  }
  syncStreamingUi();
  msgWrap.scrollTop = msgWrap.scrollHeight;
  updateJumpBtn();
}

$("messages-inner").addEventListener("click", (e) => {
  const filePill = e.target.closest(".md-file-pill");
  if (filePill && ag) {
    const fp = filePill.dataset.openFilePath;
    const st = filePill.dataset.openFileStart ? Number(filePill.dataset.openFileStart) : null;
    const en = filePill.dataset.openFileEnd ? Number(filePill.dataset.openFileEnd) : null;
    if (fp) ag.openPathInPane(fp, st, en);
    return;
  }
  const planCardBtn = e.target.closest(".open-plan-card-btn");
  if (planCardBtn && ag) {
    const pp = planCardBtn.dataset.planPath;
    if (pp) ag.openPathInPane(pp);
    return;
  }
  const msgCmToggle = e.target.closest("[data-toggle-msg-comments]");
  if (msgCmToggle) {
    const list = msgCmToggle.closest(".msg-comments-bar")?.querySelector(".msg-comments-list");
    if (list) list.hidden = !list.hidden;
    return;
  }
  const jumpFile = e.target.closest(".comments-review-file[data-jump-path]");
  if (jumpFile && ag) {
    const jp = jumpFile.dataset.jumpPath;
    const js = jumpFile.dataset.jumpStart ? Number(jumpFile.dataset.jumpStart) : null;
    const je = jumpFile.dataset.jumpEnd ? Number(jumpFile.dataset.jumpEnd) : null;
    if (jp) ag.openPathInPane(jp, js, je);
    return;
  }
  const sentQuote = e.target.closest(".sent-chip.is-quote");
  if (sentQuote) {
    showQuotePopover(sentQuote, sentQuote.dataset.quoteFull || "");
    return;
  }
  const chip = e.target.closest(".quick-chip");
  if (chip) { setComposerPlainText(chip.dataset.prompt || ""); $("chat-input").focus(); requestExactHeaderCtx({ immediate: true }); return; }
  const copyCode = e.target.closest(".copy-code-btn");
  if (copyCode) {
    const codeEl = copyCode.closest(".code-wrap")?.querySelector("pre code");
    if (codeEl) {
      navigator.clipboard.writeText(codeEl.textContent);
      copyCode.textContent = t("chat.copied");
      setTimeout(() => { copyCode.textContent = t("chat.copy"); }, 1400);
    }
    return;
  }
  const copyMsg = e.target.closest(".copy-msg-btn");
  if (copyMsg) {
    const m = currentChat()?.messages?.[Number(copyMsg.dataset.midx)];
    if (m) {
      navigator.clipboard.writeText(m.content || "");
      copyMsg.textContent = t("chat.copied");
      setTimeout(() => { copyMsg.textContent = t("chat.copy"); }, 1400);
    }
    return;
  }
  const editBtn = e.target.closest(".edit-user-btn");
  if (editBtn && !abortCtrl) {
    const idx = Number(editBtn.dataset.midx);
    const c = currentChat();
    const m = c?.messages?.[idx];
    if (!m) return;
    const row = editBtn.closest(".msg-user");
    if (!row || row.querySelector(".edit-box")) return;
    const imgsRow = row.querySelector(".msg-images");
    const filesRow = row.querySelector(".msg-files");
    const bub = row.querySelector(".msg-bubble");
    const act = row.querySelector(".msg-actions");
    if (imgsRow) imgsRow.hidden = true;
    if (filesRow) filesRow.hidden = true;
    if (bub) bub.hidden = true;
    if (act) act.hidden = true;

    let editAttachments = normalizeMsgAttachments(m.images, m.attachments);

    const box = document.createElement("div");
    box.className = "edit-box";
    const thumbRow = document.createElement("div");
    thumbRow.className = "attach-row";
    const renderEditThumbs = () => renderAttachmentStrip(thumbRow, editAttachments, true);
    thumbRow.addEventListener("click", (ev) => {
      const rm = ev.target.closest("[data-rm-att]");
      if (rm) {
        ev.stopPropagation();
        editAttachments.splice(Number(rm.dataset.rmAtt), 1);
        renderEditThumbs();
        return;
      }
      const card = ev.target.closest("[data-att-idx]");
      if (card) {
        const k = Number(card.dataset.attIdx);
        if (!Number.isNaN(k) && editAttachments[k] && !editAttachments[k].uploading) {
          openLightbox(editAttachments, k);
        }
      }
    });
    renderEditThumbs();

    const ta = document.createElement("textarea");
    ta.value = m.content || "";
    ta.placeholder = "Edit message… (Ctrl+V or drop any files here)";
    ta.addEventListener("paste", (pe) => {
      const files = extractClipboardFiles(pe);
      if (files.length) addFilesToList(files, editAttachments, renderEditThumbs);
    });
    box.addEventListener("dragover", (de) => { de.preventDefault(); });
    box.addEventListener("drop", (de) => {
      de.preventDefault();
      if (de.dataTransfer?.files?.length) addFilesToList(de.dataTransfer.files, editAttachments, renderEditThumbs);
    });

    const fileInp = document.createElement("input");
    fileInp.type = "file"; fileInp.multiple = true; fileInp.hidden = true;
    fileInp.addEventListener("change", () => { addFilesToList(fileInp.files, editAttachments, renderEditThumbs); fileInp.value = ""; });

    const bar = document.createElement("div");
    bar.className = "edit-box-actions";
    bar.style.alignItems = "center";
    const addImgB = document.createElement("button");
    addImgB.type = "button"; addImgB.className = "btn btn-ghost"; addImgB.textContent = "+ File";
    addImgB.style.marginRight = "auto";
    addImgB.addEventListener("click", () => fileInp.click());

    const cancelB = document.createElement("button");
    cancelB.type = "button"; cancelB.className = "btn btn-ghost"; cancelB.textContent = "Cancel";
    const saveB = document.createElement("button");
    saveB.type = "button"; saveB.className = "btn btn-primary"; saveB.textContent = "Save & Resend";
    bar.append(addImgB, cancelB, saveB);
    box.append(fileInp, thumbRow, ta, bar);
    row.appendChild(box);
    ta.focus();
    ta.setSelectionRange(ta.value.length, ta.value.length);

    const doSave = async () => {
      if (editAttachments.some((a) => a.uploading)) {
        toast("Wait a moment for file upload to finish…", "err");
        return;
      }
      const nextText = ta.value.trim();
      if (!nextText && !editAttachments.length) return;
      m.content = nextText;
      m.images = [];
      m.attachments = editAttachments.map(serializeAttachmentForDisk).filter(Boolean);
      if (idx === 0 && (nextText || m.attachments.length)) {
        c.title = (nextText || m.attachments[0].name || "Attachment").slice(0, 44);
      }
      c.messages = c.messages.slice(0, idx + 1);
      rollbackCompactionToMsgCount(c, idx);
      c.lastPromptTokens = 0;
      renderSidebar(); renderMessages();
      await saveChats();
      sendToModel();
    };
    cancelB.addEventListener("click", () => {
      box.remove();
      if (imgsRow) imgsRow.hidden = false;
      if (filesRow) filesRow.hidden = false;
      if (bub) bub.hidden = false;
      if (act) act.hidden = false;
    });
    saveB.addEventListener("click", doSave);
    ta.addEventListener("keydown", (ke) => {
      if (ke.key === "Escape") { cancelB.click(); }
      else if (ke.key === "Enter" && !ke.shiftKey && !ke.isComposing && ke.keyCode !== 229) {
        ke.preventDefault(); doSave();
      }
    });
    return;
  }
  const rewindBtn = e.target.closest(".rewind-user-btn");
  if (rewindBtn && !abortCtrl) {
    const idx = Number(rewindBtn.dataset.midx);
    const c = currentChat();
    const m = c?.messages?.[idx];
    if (!m) return;
    startRewindFlow(c, idx);
    return;
  }
  const compToggle = e.target.closest(".compact-toggle-btn");
  if (compToggle) {
    const body = compToggle.closest(".compact-divider")?.querySelector(".compact-summary-body");
    if (body) {
      body.hidden = !body.hidden;
      compToggle.textContent = body.hidden ? t("chat.compactShow") : (isRu() ? "Скрыть сводку" : "Hide summary");
    }
    return;
  }
  if (e.target.closest(".compact-undo-btn") && !abortCtrl) {
    const c = currentChat();
    if (!c) return;
    const undoneInlineIdx = c.compaction ? isInlineAutoCompaction(c, c.compaction) : -1;
    if (undoneInlineIdx >= 0 && Array.isArray(c.messages[undoneInlineIdx]?.blocks)) {
      const blks = c.messages[undoneInlineIdx].blocks;
      for (let bi = blks.length - 1; bi >= 0; bi--) {
        if (blks[bi] && blks[bi].type === "compaction") {
          blks.splice(bi, 1);
          break;
        }
      }
    }
    if (Array.isArray(c.compactionHistory) && c.compactionHistory.length) {
      c.compaction = c.compactionHistory.pop();
    } else {
      c.compaction = null;
    }
    c.lastPromptTokens = 0;
    saveChats(); renderMessages();
    toast(isRu() ? "Сжатие отменено – предыдущая история возвращена в контекст" : "Compaction undone – previous history restored to context", "ok");
    addLog("info", "Compaction undone by user.");
    return;
  }
  if (e.target.closest(".regen-btn") && !abortCtrl) {
    const c = currentChat();
    const msgs = c?.messages || [];
    if (msgs.length && msgs[msgs.length - 1].role === "assistant") {
      msgs.pop();
      rollbackCompactionToMsgCount(c, msgs.length);
      c.lastPromptTokens = 0;
      renderMessages();
      saveChats().then(() => sendToModel());
    }
    return;
  }
  const mcpImg = e.target.closest(".mcp-media-img");
  if (mcpImg) {
    const siblings = Array.from(mcpImg.closest(".mcp-event-body")?.querySelectorAll(".mcp-media-img") || [mcpImg]);
    const items = siblings.map((im, k) => ({ kind: "image", dataUrl: im.src, url: im.src, name: `MCP image ${k + 1}` }));
    openLightbox(items, Math.max(0, siblings.indexOf(mcpImg)));
    return;
  }
  const msgMedia = e.target.closest("[data-msg-att-idx]");
  if (msgMedia) {
    const container = msgMedia.closest(".msg-user, .mid-user-block");
    const list = container?._attachmentsList || [];
    const k = Number(msgMedia.dataset.msgAttIdx);
    if (!Number.isNaN(k) && list[k]) openLightbox(list, k);
    return;
  }
  const img = e.target.closest(".msg-images img");
  if (img) {
    const siblings = Array.from(img.closest(".msg-images")?.querySelectorAll("img") || [img]);
    const items = siblings.map((im, k) => ({ kind: "image", dataUrl: im.src, url: im.src, name: im.alt || `Image ${k + 1}` }));
    openLightbox(items, Math.max(0, siblings.indexOf(img)));
  }
});
