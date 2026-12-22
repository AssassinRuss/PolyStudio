/* PolyStudio App – Scroll tracking, sidebar/project picker, export, delete & rewind/undo modal */
"use strict";

/* ===== Scroll Tracking (No Scroll-Teleportation!) ===== */
const msgWrap = $("messages-wrap");
let mainAutoFollow = true;
function updateJumpBtn() {
  $("jump-bottom-btn").hidden = isNearBottom(msgWrap, 120);
}
msgWrap.addEventListener("wheel", (ev) => {
  if (ev.deltaY < 0 && !ev.target.closest(".think-body, .mcp-event-body")) mainAutoFollow = false;
}, { passive: true });
msgWrap.addEventListener("scroll", () => {
  if (isNearBottom(msgWrap, 16)) mainAutoFollow = true;
  else if (!isNearBottom(msgWrap, 48)) mainAutoFollow = false;
  updateJumpBtn();
}, { passive: true });
$("jump-bottom-btn").addEventListener("click", () => {
  mainAutoFollow = true;
  msgWrap.scrollTop = msgWrap.scrollHeight;
  updateJumpBtn();
});

/* ===== Sidebar, Draft Project Picker & Export (delegated to Antigravity-style AgUI) ===== */
let draftProjMenuEl = null;
const FOLDER_ICO_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>`;
const NO_FOLDER_ICO_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M2 5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2v8"/><path d="M2 5v14a2 2 0 0 0 2 2h13"/><line x1="2" y1="2" x2="22" y2="22"/></svg>`;
const NEW_FOLDER_ICO_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/><line x1="12" y1="11" x2="12" y2="17"/><line x1="9" y1="14" x2="15" y2="14"/></svg>`;

function closeDraftProjectMenu() {
  if (draftProjMenuEl) { draftProjMenuEl.remove(); draftProjMenuEl = null; }
  const btn = $("draft-proj-btn");
  if (btn) btn.setAttribute("aria-expanded", "false");
}

function syncDraftProjectUi() {
  const bar = $("draft-ctx-bar");
  const btn = $("draft-proj-btn");
  const ico = $("draft-proj-ico");
  const lbl = $("draft-proj-lbl");
  if (!bar || !btn || !ico || !lbl) return;
  const isDraft = !currentChat();
  bar.hidden = !isDraft;
  if (!isDraft) {
    closeDraftProjectMenu();
    syncAccessPill(currentChat());
    if ($("access-popover") && !$("access-popover").hidden) renderAccessPopover();
    return;
  }
  const proj = (draftState.projectId && ag && ag.getProject) ? ag.getProject(draftState.projectId) : null;
  if (!proj && draftState.projectId) { draftState.projectId = null; saveDraftState(); }
  if (proj) {
    btn.classList.add("has-project");
    btn.title = proj.path || proj.name;
    ico.innerHTML = FOLDER_ICO_SVG;
    lbl.textContent = proj.name;
  } else {
    btn.classList.remove("has-project");
    btn.title = isRu() ? "Привязать новый чат к проекту (по умолчанию – без проекта)" : "Attach new chat to a project (default: No Project)";
    ico.innerHTML = NO_FOLDER_ICO_SVG;
    lbl.textContent = isRu() ? "Без проекта" : "No Project";
  }
  syncAccessPill(currentChat());
  if ($("access-popover") && !$("access-popover").hidden) renderAccessPopover();
  if (typeof refreshAssembledPrompt === "function") refreshAssembledPrompt(currentChat(), { force: true });
  else if (typeof requestExactHeaderCtx === "function") requestExactHeaderCtx({ immediate: true });
}

function openDraftProjectMenu() {
  if (draftProjMenuEl) { closeDraftProjectMenu(); return; }
  const btn = $("draft-proj-btn");
  if (!btn) return;
  const ru = isRu();
  const menu = document.createElement("div");
  menu.className = "draft-proj-menu";
  menu.setAttribute("role", "menu");
  menu.innerHTML =
    `<div class="draft-proj-search-wrap">` +
    `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>` +
    `<input type="search" class="draft-proj-search" id="draft-proj-search" placeholder="${esc(ru ? "Поиск проектов…" : "Search Projects…")}">` +
    `</div>` +
    `<div class="draft-proj-list" id="draft-proj-list"></div>` +
    `<div class="draft-proj-sep"></div>` +
    `<button type="button" class="draft-proj-item" id="draft-proj-new">${NEW_FOLDER_ICO_SVG}<span class="draft-proj-item-name">${esc(ru ? "Новый проект" : "New Project")}</span></button>` +
    `<button type="button" class="draft-proj-item${!draftState.projectId ? " is-selected" : ""}" id="draft-proj-none">${NO_FOLDER_ICO_SVG}<span class="draft-proj-item-name">${esc(ru ? "Без проекта" : "No Project")}</span>${!draftState.projectId ? `<span class="draft-proj-item-chk">✓</span>` : ""}</button>`;

  document.body.appendChild(menu);
  draftProjMenuEl = menu;
  btn.setAttribute("aria-expanded", "true");

  const listEl = menu.querySelector("#draft-proj-list");
  const searchEl = menu.querySelector("#draft-proj-search");
  const paintList = () => {
    const q = (searchEl.value || "").trim().toLowerCase();
    const all = (ag && ag.getProjects) ? ag.getProjects() : [];
    const filtered = q ? all.filter((p) => (p.name || "").toLowerCase().includes(q) || (p.path || "").toLowerCase().includes(q)) : all;
    if (!filtered.length) {
      listEl.innerHTML = `<div style="font-size:12px; color:var(--ink-faint); padding:6px 10px;">${esc(all.length ? (ru ? "Ничего не найдено" : "No matches") : (ru ? "Проектов пока нет" : "No projects yet"))}</div>`;
      return;
    }
    listEl.innerHTML = filtered.map((p) => {
      const sel = draftState.projectId === p.id;
      return `<button type="button" class="draft-proj-item${sel ? " is-selected" : ""}" data-pick-proj="${esc(p.id)}" title="${esc(p.path || p.name)}">` +
        `${FOLDER_ICO_SVG}<span class="draft-proj-item-name">${esc(p.name)}</span>` +
        `${sel ? `<span class="draft-proj-item-chk">✓</span>` : ""}</button>`;
    }).join("");
  };
  paintList();

  const positionMenu = () => {
    const r = btn.getBoundingClientRect();
    const mw = menu.offsetWidth || 268;
    const mh = menu.offsetHeight || 220;
    const left = Math.max(10, Math.min(window.innerWidth - mw - 10, r.left));
    const top = Math.max(10, r.top - mh - 8);
    menu.style.left = `${Math.round(left)}px`;
    menu.style.top = `${Math.round(top)}px`;
  };
  positionMenu();

  searchEl.addEventListener("input", () => { paintList(); positionMenu(); });
  listEl.addEventListener("click", (e) => {
    const item = e.target.closest("[data-pick-proj]");
    if (!item) return;
    draftState.projectId = item.dataset.pickProj || null;
    saveDraftState({ immediate: true });
    closeDraftProjectMenu();
    syncDraftProjectUi();
    if (ag) { ag.updateBreadcrumb(); ag.onActiveChatChanged(); }
  });
  menu.querySelector("#draft-proj-none").addEventListener("click", () => {
    draftState.projectId = null;
    saveDraftState({ immediate: true });
    closeDraftProjectMenu();
    syncDraftProjectUi();
    if (ag) { ag.updateBreadcrumb(); ag.onActiveChatChanged(); }
  });
  menu.querySelector("#draft-proj-new").addEventListener("click", () => {
    closeDraftProjectMenu();
    if (ag && ag.openNewProjectModal) {
      ag.openNewProjectModal((newPid) => {
        draftState.projectId = newPid || null;
        saveDraftState({ immediate: true });
        syncDraftProjectUi();
        if (ag) { ag.updateBreadcrumb(); ag.onActiveChatChanged(); }
      });
    }
  });
  setTimeout(() => searchEl.focus(), 10);
}

if ($("draft-proj-btn")) {
  $("draft-proj-btn").addEventListener("click", (e) => {
    e.stopPropagation();
    openDraftProjectMenu();
  });
}
document.addEventListener("click", (e) => {
  if (draftProjMenuEl && !draftProjMenuEl.contains(e.target) && !e.target.closest("#draft-proj-btn")) {
    closeDraftProjectMenu();
  }
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && draftProjMenuEl) closeDraftProjectMenu();
});

function createNewChat(projectId = null) {
  stashCurrentComposerDraft();
  activeChatId = null;
  if (!draftId) draftId = genChatId();
  const defSel = resolveDefaultNewChatSelection();
  if (defSel && defSel.model_id) draftSelectedModelId = defSel.model_id;
  if (defSel && defSel.variant_id) draftSelectedVariantId = defSel.variant_id;
  if (projectId !== null && projectId !== undefined) {
    draftState.projectId = projectId || null;
    saveDraftState({ immediate: true });
  }
  exactHeaderCtx = null;
  renderSidebar();
  renderMessages();
  applyActiveChatToComposer({ refreshPrompt: true });
  if (ag && ag.onActiveChatChanged) ag.onActiveChatChanged();
  $("chat-input").focus();
}

let pendingDeleteChatId = null;
function performDeleteChatById(id) {
  if (!id) return;
  if (abortCtrl && id === streamingChatId) {
    toast("Stop the active generation before deleting this chat.", "err");
    return;
  }
  if (pendingChatPatch && pendingChatPatch.chatId === id) {
    clearTimeout(chatPatchTmr);
    chatPatchTmr = null;
    pendingChatPatch = null;
  }
  chats = chats.filter((c) => c.id !== id);
  if (activeChatId === id) {
    activeChatId = chats[0]?.id || null;
    if (!activeChatId) { draftId = genChatId(); }
  }
  renderSidebar();
  renderMessages();
  applyActiveChatToComposer({ refreshPrompt: true });
  if (ag && ag.onActiveChatChanged) ag.onActiveChatChanged();
  fetch(`/local-chats/${encodeURIComponent(id)}`, { method: "DELETE" })
    .then((r) => r.json())
    .then((j) => {
      if (j && j.ok && j.freed_bytes > 0) toast(`Chat deleted · freed ${j.freed_fmt}`, "ok");
    })
    .catch(() => {})
    .finally(() => saveChats());
}
function deleteChatById(id) {
  if (abortCtrl && id === streamingChatId) {
    toast("Stop the active generation before deleting this chat.", "err");
    return;
  }
  const dlg = $("delete-chat-modal");
  if (!dlg) { performDeleteChatById(id); return; }
  pendingDeleteChatId = id;
  const c = chats.find((x) => x.id === id);
  const bodyEl = $("del-chat-body");
  if (bodyEl) {
    const isDefaultTitle = !c || !c.title || c.title === "New chat" || c.title === "Новый чат";
    bodyEl.textContent = !isDefaultTitle
      ? (isRu()
          ? `Точно удалить «${c.title}»? Действие нельзя отменить.`
          : `Are you sure you want to delete «${c.title}»? This action cannot be undone.`)
      : t("dlg.deleteBody");
  }
  dlg.showModal();
}
$("del-chat-cancel")?.addEventListener("click", () => { pendingDeleteChatId = null; $("delete-chat-modal")?.close(); });
$("del-chat-x")?.addEventListener("click", () => { pendingDeleteChatId = null; $("delete-chat-modal")?.close(); });
$("del-chat-confirm")?.addEventListener("click", () => {
  const id = pendingDeleteChatId;
  pendingDeleteChatId = null;
  $("delete-chat-modal")?.close();
  if (id) performDeleteChatById(id);
});

/* ===== Antigravity-style Rewind + Confirm Undo Modal (with Revert file changes) ===== */
let pendingUndoCtx = null; // { chat, idx, diffIds, items }

function collectDiffIdsFromMsgIndex(c, startIdx) {
  const ids = [];
  const seen = new Set();
  const msgs = c?.messages || [];
  const pushFromText = (txt) => {
    if (!txt) return;
    const re = /\[diff:([a-zA-Z0-9_-]+)\]/g;
    let m;
    while ((m = re.exec(String(txt))) !== null) {
      if (m[1] && !seen.has(m[1])) { seen.add(m[1]); ids.push(m[1]); }
    }
  };
  for (let i = Math.max(0, startIdx); i < msgs.length; i++) {
    const m = msgs[i];
    if (!m || m.role !== "assistant") continue;
    for (const b of (m.blocks || [])) {
      if (b && b.type === "mcp" && b.ev && b.ev.ok !== false && !b.ev.denied) {
        pushFromText(b.ev.text || "");
      }
    }
    for (const ev of (m.mcpEvents || [])) {
      if (ev && ev.ok !== false && !ev.denied) pushFromText(ev.text || "");
    }
  }
  return ids;
}

function performRewindToIdx(c, idx) {
  if (!c || !c.messages || !c.messages[idx]) return;
  const m = c.messages[idx];
  const restoredModel = normalizeComposerDraft(
    {
      segments: Array.isArray(m.segments) && m.segments.length ? m.segments : (m.content ? [{ type: "text", text: m.content }] : []),
      comments: Array.isArray(m.fileComments) ? m.fileComments : [],
    },
    m.content || ""
  );
  loadComposerModel(restoredModel);
  pendingAttachments = normalizeMsgAttachments(m.images, m.attachments);
  renderAttachments();
  c.messages = c.messages.slice(0, idx);
  rollbackCompactionToMsgCount(c, idx);
  c.lastPromptTokens = 0;
  if (!c.messages.length) {
    const oldId = c.id;
    chats = chats.filter((x) => x.id !== oldId);
    activeChatId = null;
    draftId = oldId;
    draftState = {
      effort: getChatEffort(c),
      budget: getChatBudget(c),
      compactPolicy: getChatCompactPolicy(c),
      compactCustomLimit: getChatCompactCustomLimit(c),
      systemPreset: getChatSystemPreset(c),
      draftText: composerSegmentsToPlain(restoredModel.segments),
      draftComposer: restoredModel,
      chatAddendum: String(c.chatAddendum || ""),
      projectId: c.projectId || null,
      toolsOverride: c.toolsOverride ? normalizeToolsOverrideMap(c.toolsOverride) : null,
      accessMode: getChatAccessMode(c),
      accessScope: getChatAccessScope(c),
      updatedAt: Date.now(),
    };
    saveDraftState({ immediate: true });
  } else {
    c.draftText = composerSegmentsToPlain(restoredModel.segments);
    c.draftComposer = restoredModel;
  }
  saveChats(); renderSidebar(); renderMessages(); syncControls(); syncDraftProjectUi();
  if (ag && ag.refreshAuxPaneIfOpen) ag.refreshAuxPaneIfOpen();
  $("chat-input")?.focus();
}

function renderUndoModalState() {
  const chk = $("undo-revert-chk");
  const sub = $("undo-modal-sub");
  const list = $("undo-file-list");
  const ru = isRu();
  const revertOn = !!(chk && chk.checked);
  if (sub) {
    sub.textContent = revertOn
      ? (ru ? "Подтверждение отката применит следующие изменения:" : "Confirming this undo action will make the following changes:")
      : (ru ? "Будет откачена только переписка; ваши файлы останутся без изменений." : "Only the conversation will be rewound; your files will be left as-is.");
  }
  if (list) list.classList.toggle("is-dimmed", !revertOn);
}

async function startRewindFlow(c, idx) {
  if (!c || !c.messages?.[idx]) return;
  const diffIds = collectDiffIdsFromMsgIndex(c, idx);
  const dlg = $("undo-confirm-modal");
  if (!diffIds.length || !dlg) {
    performRewindToIdx(c, idx);
    return;
  }
  let items = [];
  try {
    const r = await fetch("/local-revert/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: c.id, diff_ids: diffIds }),
    });
    if (r.ok) {
      const j = await r.json();
      if (j && j.ok && Array.isArray(j.items)) items = j.items;
    }
  } catch {}
  if (!items.length) {
    performRewindToIdx(c, idx);
    return;
  }

  const ru = isRu();
  pendingUndoCtx = { chat: c, idx, diffIds, items };
  $("undo-modal-title").textContent = ru ? "Подтвердить откат" : "Confirm Undo";
  $("undo-revert-lbl").textContent = ru ? "Откатить изменения файлов" : "Revert file changes";
  $("undo-cancel-btn").textContent = ru ? "Отмена" : "Cancel";
  $("undo-confirm-btn").textContent = ru ? "Подтвердить ↵" : "Confirm ↵";
  const chk = $("undo-revert-chk");
  if (chk) chk.checked = true;

  const listEl = $("undo-file-list");
  listEl.innerHTML = items.map((it, i) => {
    const isDel = it.action === "delete";
    const isNa = it.action === "unavailable";
    const statHtml = isDel
      ? `<span class="undo-del-tag">${esc(ru ? "Удалить" : "Delete")}</span>`
      : isNa
        ? `<span class="undo-na-tag">${esc(ru ? "нет снимка" : "no snapshot")}</span>`
        : `<span class="undo-file-stats"><span class="undo-stat-add">+${it.added || 0}</span><span class="undo-stat-del">-${it.removed || 0}</span></span>`;
    const diffBtnHtml = (!isNa && it.preview_rec)
      ? `<button type="button" class="undo-view-diff-btn" data-undo-diff="${i}">${esc(ru ? "Посмотреть diff" : "View Diff")}</button>`
      : "";
    return `<div class="undo-file-row" title="${esc(it.path || "")}">` +
      `<span class="undo-file-name">${esc(it.name || it.path || "file")}</span>` +
      statHtml +
      diffBtnHtml +
      `</div>`;
  }).join("");

  listEl.querySelectorAll("[data-undo-diff]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const item = items[Number(btn.dataset.undoDiff)];
      if (item && item.preview_rec && ag && typeof ag.openInlineDiffTab === "function") {
        dlg.close();
        ag.openInlineDiffTab(item.name || "diff", item.path || "", item.preview_rec);
      }
    });
  });

  renderUndoModalState();
  dlg.showModal();
}

$("undo-revert-chk")?.addEventListener("change", renderUndoModalState);
$("undo-cancel-btn")?.addEventListener("click", () => { pendingUndoCtx = null; $("undo-confirm-modal")?.close(); });
$("undo-modal-x")?.addEventListener("click", () => { pendingUndoCtx = null; $("undo-confirm-modal")?.close(); });
$("undo-confirm-btn")?.addEventListener("click", async () => {
  const ctxObj = pendingUndoCtx;
  pendingUndoCtx = null;
  const dlg = $("undo-confirm-modal");
  const shouldRevert = !!($("undo-revert-chk")?.checked);
  const confirmBtn = $("undo-confirm-btn");
  if (confirmBtn) confirmBtn.disabled = true;
  try {
    if (ctxObj && shouldRevert && ctxObj.diffIds.length) {
      const r = await fetch("/local-revert/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ chat_id: ctxObj.chat.id, diff_ids: ctxObj.diffIds }),
      });
      const j = await r.json().catch(() => ({}));
      if (r.ok && j && Array.isArray(j.reverted)) {
        if (j.reverted.length) {
          toast(isRu() ? `Откачено файлов: ${j.reverted.length}` : `Reverted ${j.reverted.length} file(s)`, "ok");
          if (ag && typeof ag.onFilesMutated === "function") {
            ag.onFilesMutated(j.reverted.map((rv) => ({ path: rv.path, diffId: "", deleted: !!rv.deleted })));
          }
        }
        if (Array.isArray(j.errors) && j.errors.length) {
          toast((isRu() ? "Часть файлов не удалось откатить: " : "Some files could not be reverted: ") + j.errors.map((e) => e.path).join(", "), "err");
        }
      }
    }
    if (dlg && dlg.open) dlg.close();
    if (ctxObj) performRewindToIdx(ctxObj.chat, ctxObj.idx);
  } finally {
    if (confirmBtn) confirmBtn.disabled = false;
  }
});
$("undo-confirm-modal")?.addEventListener("keydown", (ke) => {
  if (ke.key === "Enter" && pendingUndoCtx) {
    ke.preventDefault();
    $("undo-confirm-btn")?.click();
  }
});
function renderSidebar() {
  if (ag) { ag.renderSidebar(); return; }
  $("chat-list").innerHTML = chats.map((c) =>
    `<div class="chat-item${c.id === activeChatId ? " active" : ""}" data-cid="${esc(c.id)}">` +
    `<span class="chat-item-title">${esc(c.title || "New chat")}</span>` +
    `<button type="button" class="chat-item-del" data-del="${esc(c.id)}" title="Delete chat">×</button></div>`
  ).join("");
}
$("new-chat-btn").addEventListener("click", () => {
  switchSection("chat");
  createNewChat(null);
});
let clearArmed = false;
let clearArmedTimer = null;
const clearBtnDefaultHtml = $("clear-all-btn").innerHTML;
$("clear-all-btn").addEventListener("click", () => {
  const c = currentChat();
  if (!c || !c.messages.length) return;
  if (abortCtrl && c.id === streamingChatId) {
    toast(isRu() ? "Сначала останови генерацию в этом чате." : "Stop the active generation before clearing this chat.", "err");
    return;
  }
  if (!clearArmed) {
    clearArmed = true;
    $("clear-all-btn").style.color = "var(--err)";
    toast(isRu() ? "Нажми на корзину ещё раз в течение 3 сек., чтобы очистить чат." : "Click Clear again within 3s to clear this chat.");
    clearTimeout(clearArmedTimer);
    clearArmedTimer = setTimeout(() => {
      clearArmed = false;
      $("clear-all-btn").style.color = "";
      $("clear-all-btn").innerHTML = clearBtnDefaultHtml;
    }, 3000);
    return;
  }
  clearArmed = false;
  clearTimeout(clearArmedTimer);
  $("clear-all-btn").style.color = "";
  $("clear-all-btn").innerHTML = clearBtnDefaultHtml;
  const oldId = c.id;
  const oldProj = c.projectId || null;
  if (pendingChatPatch && pendingChatPatch.chatId === oldId) {
    clearTimeout(chatPatchTmr);
    chatPatchTmr = null;
    pendingChatPatch = null;
  }
  chats = chats.filter((x) => x.id !== oldId);
  activeChatId = null;
  draftId = genChatId();
  draftState = { ...defaultDraftState(), projectId: oldProj };
  saveDraftState({ immediate: true });
  saveChats(); renderSidebar(); renderMessages(); applyActiveChatToComposer({ refreshPrompt: true });
  if (ag && ag.onActiveChatChanged) ag.onActiveChatChanged();
  fetch(`/local-chats/${encodeURIComponent(oldId)}`, { method: "DELETE" }).catch(() => {});
});
$("export-md-btn").addEventListener("click", () => {
  const c = currentChat();
  if (!c || !c.messages.length) {
    toast(isRu() ? "В этом чате пока нечего экспортировать." : "Nothing to export in this chat yet.");
    return;
  }
  const md = c.messages.map((m) => {
    if (m.role === "user") {
      const attNames = (m.attachments || []).map((a) => a.name).filter(Boolean);
      const attLine = attNames.length ? `_Attachments: ${attNames.join(", ")}_\n\n` : "";
      return `## User\n\n${attLine}${m.content || ""}`;
    }
    const parts = [];
    if (Array.isArray(m.blocks) && m.blocks.length) {
      for (const b of m.blocks) {
        if (b.type === "think") parts.push(`<details><summary>Thought process</summary>\n\n${b.text}\n</details>`);
        else if (b.type === "mcp") parts.push(`> **MCP \`${b.ev.tool || b.ev.name || "tool"}\`** (${b.ev.status || "done"})`);
        else if (b.type === "steer") parts.push(`> **Queued mid-run message (context preserved):**\n>\n> ${String(b.text || "").replace(/\n/g, "\n> ")}`);
        else if (b.type === "text") parts.push(b.text);
      }
    } else {
      if (m.reasoning) parts.push(`<details><summary>Thought process</summary>\n\n${m.reasoning}\n</details>`);
      if (m.content) parts.push(m.content);
    }
    return `## Assistant\n\n${parts.join("\n\n")}`;
  }).join("\n\n---\n\n");
  const mdFileName = `${(c.title || "chat").replace(/[^a-zA-Z0-9_-]+/g, "_").slice(0, 40)}.md`;
  if (typeof window.polySaveAs === "function") {
    window.polySaveAs({ contentText: md, filename: mdFileName });
    return;
  }
  const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
  const blobUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = blobUrl;
  a.download = mdFileName;
  a.style.display = "none";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
});
