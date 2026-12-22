/* PolyStudio App – Rich inline chip composer, quotes (Ctrl+L), / slash menu, file comments & ask_question dock */
"use strict";

/* ===== Rich Inline Chip Composer, Quote (Ctrl+L), Strict / Slash Menu, File Comments & ask_question Dock ===== */
let pendingFileComments = [];
let commentsPopoverOpen = false;
let slashMenuOpen = false;
let slashItemsCache = [];
let slashActiveIdx = 0;
let slashTriggerRange = null; // { node, start, end }
let activeQuotePopoverEl = null;
let activePendingQuestion = null; // { chatId, questionId, questions, stateByIdx }
let lastComposerSelectionRange = null;
let restoringComposerSelection = false;

function captureComposerCaret() {
  if (restoringComposerSelection) return;
  const inp = $("chat-input");
  const sel = window.getSelection();
  if (inp && document.activeElement === inp && sel && sel.rangeCount > 0) {
    const r = sel.getRangeAt(0);
    if (inp.contains(r.commonAncestorContainer)) {
      lastComposerSelectionRange = r.cloneRange();
    }
  }
}

function closeQuotePopover() {
  if (activeQuotePopoverEl) { activeQuotePopoverEl.remove(); activeQuotePopoverEl = null; }
}
function showQuotePopover(anchorEl, fullText) {
  closeQuotePopover();
  if (!fullText) return;
  const ru = isRu();
  const pop = document.createElement("div");
  pop.className = "quote-popover";
  pop.innerHTML =
    `<div class="quote-popover-head"><span>“ ${esc(ru ? "Цитата из переписки" : "Quoted message")}</span>` +
    `<button type="button" class="ag-icon-btn" data-close-qpop style="width:20px; height:20px; font-size:14px;">×</button></div>` +
    `<div class="quote-popover-body">${esc(fullText)}</div>`;
  document.body.appendChild(pop);
  activeQuotePopoverEl = pop;
  pop.querySelector("[data-close-qpop]").onclick = closeQuotePopover;
  const r = anchorEl.getBoundingClientRect();
  const pw = pop.offsetWidth || 340;
  const ph = pop.offsetHeight || 120;
  const left = Math.max(10, Math.min(window.innerWidth - pw - 10, r.left));
  const top = r.top > ph + 16 ? (r.top - ph - 8) : Math.min(window.innerHeight - ph - 10, r.bottom + 8);
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
}
document.addEventListener("mousedown", (e) => {
  if (activeQuotePopoverEl && !activeQuotePopoverEl.contains(e.target) && !e.target.closest(".sent-chip.is-quote")) {
    closeQuotePopover();
  }
  if (commentsPopoverOpen && !e.target.closest("#composer-comments-row")) {
    commentsPopoverOpen = false;
    renderCommentChipsRow();
  }
  if (slashMenuOpen && !e.target.closest("#slash-menu") && !e.target.closest("#chat-input")) {
    closeSlashMenu();
  }
});

function createInlineChipEl(seg) {
  const span = document.createElement("span");
  const kindCls = seg.type === "quote" ? "is-quote" : (seg.kind === "skill" ? "is-skill" : "is-cmd");
  span.className = `inline-chip ${kindCls}`;
  span.setAttribute("contenteditable", "false");
  span.dataset.chipType = seg.type;
  span._chipData = { ...seg };
  if (seg.type === "quote") {
    span.title = seg.fullText || "";
    span.innerHTML =
      `<span class="inline-chip-ico">“</span>` +
      `<span class="inline-chip-txt">${esc(seg.preview || makeQuotePreview(seg.fullText || ""))}</span>` +
      `<button type="button" class="inline-chip-rm" tabindex="-1" aria-label="Remove">×</button>`;
  } else {
    span.title = seg.kind === "skill" && seg.skillPath ? `${seg.label} (${seg.skillPath})` : (seg.label || "");
    span.innerHTML =
      `<span class="inline-chip-txt">${esc(seg.label || ("/" + (seg.cmdId || "")))}</span>` +
      `<button type="button" class="inline-chip-rm" tabindex="-1" aria-label="Remove">×</button>`;
  }
  span.querySelector(".inline-chip-rm").addEventListener("mousedown", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    span.remove();
    syncComposerAfterMutation();
    $("chat-input")?.focus();
  });
  return span;
}

function readComposerSegmentsFromDom() {
  const inp = $("chat-input");
  if (!inp) return [];
  const segs = [];
  const pushText = (t) => {
    if (!t) return;
    if (segs.length && segs[segs.length - 1].type === "text") segs[segs.length - 1].text += t;
    else segs.push({ type: "text", text: t });
  };
  const walk = (node, isTop = false) => {
    for (const ch of Array.from(node.childNodes)) {
      if (ch.nodeType === Node.TEXT_NODE) {
        pushText(ch.nodeValue || "");
      } else if (ch.nodeType === Node.ELEMENT_NODE) {
        if (ch.classList && ch.classList.contains("inline-chip") && ch._chipData) {
          segs.push({ ...ch._chipData });
        } else if (ch.tagName === "BR") {
          pushText("\n");
        } else if (ch.tagName === "DIV" || ch.tagName === "P") {
          if (segs.length) {
            const last = segs[segs.length - 1];
            if (!(last.type === "text" && last.text.endsWith("\n"))) pushText("\n");
          }
          walk(ch, false);
        } else {
          walk(ch, false);
        }
      }
    }
    if (isTop && segs.length === 1 && segs[0].type === "text" && segs[0].text === "\n") {
      segs.length = 0;
    }
  };
  walk(inp, true);
  return segs;
}

function readCurrentComposerModel() {
  return {
    segments: readComposerSegmentsFromDom(),
    comments: pendingFileComments.slice(),
  };
}

function isComposerInputEmpty() {
  const segs = readComposerSegmentsFromDom();
  for (const s of segs) {
    if (s.type === "quote" || s.type === "cmd") return false;
    if (s.type === "text" && String(s.text || "").trim()) return false;
  }
  return true;
}

function getComposerApiPreviewText() {
  const m = readCurrentComposerModel();
  const ser = serializeComposerSubmission(m, currentChat());
  return ser.apiText || "";
}

function loadComposerModel(model) {
  const norm = normalizeComposerDraft(model, "");
  const inp = $("chat-input");
  if (inp) {
    inp.innerHTML = "";
    for (const s of norm.segments) {
      if (s.type === "text") {
        inp.appendChild(document.createTextNode(s.text || ""));
      } else {
        inp.appendChild(createInlineChipEl(s));
      }
    }
  }
  pendingFileComments = norm.comments.slice();
  commentsPopoverOpen = false;
  lastComposerSelectionRange = null;
  renderCommentChipsRow();
  resizeChatInputEl();
}

function setComposerPlainText(str) {
  const inp = $("chat-input");
  if (!inp) return;
  inp.innerHTML = "";
  if (str) inp.appendChild(document.createTextNode(String(str)));
  placeCaretAtEnd(inp);
  captureComposerCaret();
  syncComposerAfterMutation();
}

function clearComposerInput({ keepComments = false } = {}) {
  const inp = $("chat-input");
  if (inp) inp.innerHTML = "";
  lastComposerSelectionRange = null;
  if (!keepComments) {
    pendingFileComments = [];
    commentsPopoverOpen = false;
    renderCommentChipsRow();
  }
  closeSlashMenu();
  resizeChatInputEl();
}

function placeCaretAtEnd(el) {
  if (!el) return;
  const sel = window.getSelection();
  if (!sel) return;
  const r = document.createRange();
  r.selectNodeContents(el);
  r.collapse(false);
  sel.removeAllRanges();
  sel.addRange(r);
}

function clearSelectedChips() {
  const inp = $("chat-input");
  if (!inp) return;
  inp.querySelectorAll(".inline-chip.is-selected").forEach((x) => x.classList.remove("is-selected"));
}

function syncComposerAfterMutation({ immediate = false } = {}) {
  resizeChatInputEl();
  const model = readCurrentComposerModel();
  setChatDraftComposer(model, currentChat(), { immediate });
  requestExactHeaderCtx({ immediate: false });
}

function insertInlineChipAtCaret(chipData, replaceInfo = null) {
  const inp = $("chat-input");
  if (!inp) return;
  // CRITICAL: Resolve target range BEFORE calling inp.focus(), because focusing an unfocused
  // contenteditable with an empty selection synthesizes a caret at (inp, 0) (the very start!).
  const sel = window.getSelection();
  const wasFocused = document.activeElement === inp;
  let range = null;

  if (replaceInfo && replaceInfo.node && inp.contains(replaceInfo.node)) {
    range = document.createRange();
    range.setStart(replaceInfo.node, replaceInfo.start);
    range.setEnd(replaceInfo.node, replaceInfo.end);
  } else if (wasFocused && sel && sel.rangeCount > 0 && inp.contains(sel.getRangeAt(0).commonAncestorContainer)) {
    range = sel.getRangeAt(0).cloneRange();
  } else if (lastComposerSelectionRange && inp.contains(lastComposerSelectionRange.commonAncestorContainer)) {
    range = lastComposerSelectionRange.cloneRange();
  }

  restoringComposerSelection = true;
  try {
    inp.focus();
    clearSelectedChips();
    const chipEl = createInlineChipEl(chipData);
    const spaceNode = document.createTextNode(" ");

    if (range) {
      range.deleteContents();
      // Never insert inside an existing inline-chip
      const startEl = range.startContainer.nodeType === Node.ELEMENT_NODE
        ? range.startContainer
        : range.startContainer.parentElement;
      const parentChip = startEl?.closest?.(".inline-chip");
      if (parentChip && parentChip.parentNode) {
        parentChip.parentNode.insertBefore(chipEl, parentChip.nextSibling);
        parentChip.parentNode.insertBefore(spaceNode, chipEl.nextSibling);
      } else {
        range.insertNode(spaceNode);
        range.insertNode(chipEl);
      }
    } else {
      inp.appendChild(chipEl);
      inp.appendChild(spaceNode);
    }

    if (sel) {
      const nr = document.createRange();
      nr.setStart(spaceNode, 1);
      nr.collapse(true);
      sel.removeAllRanges();
      sel.addRange(nr);
      lastComposerSelectionRange = nr.cloneRange();
    }
  } finally {
    restoringComposerSelection = false;
  }
  syncComposerAfterMutation();
}

/* ----- Queued File Comments UI ([💬 N комментариев]) ----- */
function renderCommentChipsRow() {
  const row = $("composer-comments-row");
  if (!row) return;
  if (!pendingFileComments.length) {
    row.hidden = true;
    row.innerHTML = "";
    commentsPopoverOpen = false;
    return;
  }
  row.hidden = false;
  const ru = isRu();
  const n = pendingFileComments.length;
  const lbl = ru
    ? `${n} ${n === 1 ? "комментарий" : (n < 5 ? "комментария" : "комментариев")}`
    : `${n} ${n === 1 ? "Comment" : "Comments"}`;
  const popHtml = commentsPopoverOpen
    ? `<div class="comments-review-pop" id="comments-review-pop">` +
      `<div style="display:flex; align-items:center; justify-content:space-between; padding:2px 4px 4px; font-size:11.5px; color:var(--ink-muted);">` +
      `<span>${esc(ru ? "Прикреплённые комментарии к файлам" : "Queued file comments")}</span>` +
      `<button type="button" class="btn btn-ghost" id="comments-clear-all" style="padding:2px 7px; font-size:11px; color:var(--err);">${esc(ru ? "Очистить все" : "Clear all")}</button>` +
      `</div>` +
      pendingFileComments.map((cm, idx) => {
        const lRange = cm.startLine ? (cm.endLine && cm.endLine !== cm.startLine ? `L${cm.startLine}–L${cm.endLine}` : `L${cm.startLine}`) : "";
        return `<div class="comments-review-item" data-cm-idx="${idx}">` +
          `<div class="comments-review-head">` +
          `<span class="comments-review-file" data-cm-jump="${idx}">${esc(cm.name || String(cm.path || "").split(/[\\/]/).pop() || "file")}</span>` +
          (lRange ? `<span class="comments-review-lines">${esc(lRange)}</span>` : "") +
          `<span class="spacer"></span>` +
          `<button type="button" class="ag-icon-btn" data-cm-rm="${idx}" style="width:20px; height:20px; font-size:13px;" title="${esc(ru ? "Удалить" : "Remove")}">×</button>` +
          `</div>` +
          (cm.selection ? `<div class="comments-review-sel">${esc(cm.selection.slice(0, 200))}</div>` : "") +
          `<textarea class="file-comment-pop-ta" data-cm-edit="${idx}" style="min-height:42px; font-size:12px;">${esc(cm.comment || "")}</textarea>` +
          `</div>`;
      }).join("") +
      `</div>`
    : "";
  row.innerHTML =
    `<button type="button" class="comments-summary-pill" id="comments-summary-pill">` +
    `<span>💬</span><span>${esc(lbl)}</span></button>` + popHtml;

  $("comments-summary-pill").onclick = () => {
    commentsPopoverOpen = !commentsPopoverOpen;
    renderCommentChipsRow();
  };
  const clearAll = $("comments-clear-all");
  if (clearAll) {
    clearAll.onclick = () => {
      pendingFileComments = [];
      commentsPopoverOpen = false;
      renderCommentChipsRow();
      syncComposerAfterMutation({ immediate: true });
    };
  }
  row.querySelectorAll("[data-cm-jump]").forEach((el) => {
    el.onclick = () => {
      const cm = pendingFileComments[Number(el.dataset.cmJump)];
      if (cm && cm.path && ag) ag.openPathInPane(cm.path, cm.startLine || null, cm.endLine || null);
    };
  });
  row.querySelectorAll("[data-cm-rm]").forEach((el) => {
    el.onclick = () => {
      const idx = Number(el.dataset.cmRm);
      if (!Number.isNaN(idx)) {
        pendingFileComments.splice(idx, 1);
        renderCommentChipsRow();
        syncComposerAfterMutation({ immediate: true });
      }
    };
  });
  row.querySelectorAll("[data-cm-edit]").forEach((ta) => {
    ta.addEventListener("input", () => {
      const idx = Number(ta.dataset.cmEdit);
      if (!Number.isNaN(idx) && pendingFileComments[idx]) {
        pendingFileComments[idx].comment = ta.value;
        syncComposerAfterMutation();
      }
    });
  });
}

function addFileComment(item) {
  if (!item || !String(item.comment || "").trim()) return;
  pendingFileComments.push({
    id: genShortId(),
    path: String(item.path || ""),
    name: String(item.name || String(item.path || "").split(/[\\/]/).pop() || "file"),
    startLine: Number(item.startLine) || 0,
    endLine: Number(item.endLine) || 0,
    before: String(item.before || ""),
    selection: String(item.selection || ""),
    after: String(item.after || ""),
    comment: String(item.comment || "").trim(),
  });
  renderCommentChipsRow();
  syncComposerAfterMutation({ immediate: true });
  const lTag = item.startLine ? (item.endLine && item.endLine !== item.startLine ? ` L${item.startLine}–L${item.endLine}` : ` L${item.startLine}`) : "";
  toast((isRu() ? "Комментарий добавлен · " : "Comment added · ") + (item.name || "file") + lTag, "ok");
}

/* ----- Quote (Ctrl+L) on Chat Messages ONLY (NEVER on right pane files!) ----- */
let pendingChatQuoteSelection = null; // { text, msgRole }
function hideChatQuotePill() {
  const pill = $("chat-quote-pill");
  if (pill) pill.hidden = true;
  pendingChatQuoteSelection = null;
}
function getValidChatMessageSelection() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) return null;
  const rawText = String(sel.toString() || "").trim();
  if (!rawText) return null;
  const messagesInner = $("messages-inner");
  const auxPane = $("aux-pane");
  const chatInput = $("chat-input");
  if (!messagesInner) return null;
  const range = sel.getRangeAt(0);
  const anc = range.commonAncestorContainer;
  const ancEl = anc.nodeType === Node.ELEMENT_NODE ? anc : anc.parentElement;
  if (!ancEl || !messagesInner.contains(ancEl)) return null;
  if ((auxPane && auxPane.contains(ancEl)) || (chatInput && chatInput.contains(ancEl))) return null;
  if (ancEl.closest("input, textarea, button, .edit-box")) return null;
  const msgRow = ancEl.closest(".msg");
  const msgRole = msgRow?.classList.contains("msg-user") ? "user" : "assistant";
  return { text: rawText, msgRole, rect: range.getBoundingClientRect() };
}
function updateChatQuotePill() {
  const info = getValidChatMessageSelection();
  const pill = $("chat-quote-pill");
  if (!pill) return;
  if (!info || (!info.rect.width && !info.rect.height)) {
    hideChatQuotePill();
    return;
  }
  pendingChatQuoteSelection = { text: info.text, msgRole: info.msgRole };
  const lbl = $("chat-quote-pill-lbl");
  if (lbl) lbl.textContent = isRu() ? "Цитата" : "Quote";
  pill.hidden = false;
  const pw = pill.offsetWidth || 130;
  const ph = pill.offsetHeight || 30;
  const left = Math.max(10, Math.min(window.innerWidth - pw - 10, info.rect.left + info.rect.width / 2 - pw / 2));
  const top = info.rect.top > ph + 14 ? (info.rect.top - ph - 8) : Math.min(window.innerHeight - ph - 10, info.rect.bottom + 8);
  pill.style.left = `${Math.round(left)}px`;
  pill.style.top = `${Math.round(top)}px`;
}
function insertQuoteFromChatSelection() {
  const info = pendingChatQuoteSelection || getValidChatMessageSelection();
  if (!info || !info.text) return false;
  const chip = {
    type: "quote",
    id: genShortId(),
    preview: makeQuotePreview(info.text),
    fullText: info.text,
    msgRole: info.msgRole || "assistant",
  };
  window.getSelection()?.removeAllRanges();
  hideChatQuotePill();
  insertInlineChipAtCaret(chip);
  return true;
}
$("chat-quote-pill").addEventListener("mousedown", (e) => {
  e.preventDefault();
  e.stopPropagation();
  insertQuoteFromChatSelection();
});
document.addEventListener("mouseup", () => { captureComposerCaret(); setTimeout(updateChatQuotePill, 10); });
document.addEventListener("selectionchange", () => {
  captureComposerCaret();
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed) hideChatQuotePill();
});
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && (e.code === "KeyL" || e.key.toLowerCase() === "l")) {
    const info = getValidChatMessageSelection();
    if (info) {
      e.preventDefault();
      pendingChatQuoteSelection = { text: info.text, msgRole: info.msgRole };
      insertQuoteFromChatSelection();
    }
  }
});

/* ----- Strict / Slash Command Menu (Antigravity mechanism: ONLY selected chips execute!) ----- */
function getSlashMenuItems() {
  const ru = isRu();
  const hasProj = !!(getActiveProjectObj(currentChat())?.path);
  const items = [
    {
      group: ru ? "Команды" : "Commands",
      cmdId: "compact",
      label: "/compact",
      kind: "command",
      ico: "✂",
      desc: ru ? "Сжать контекст сейчас (можно дописать задачу после чипа)" : "Compact conversation context now (optional task after chip)",
    },
    {
      group: ru ? "Команды" : "Commands",
      cmdId: "plan",
      label: "/plan",
      kind: "command",
      ico: "▤",
      desc: ru ? "План в Read-Only режиме (выкатит .md-план без правок проекта)" : "Read-Only planning mode (writes .md plan without editing project)",
    },
    {
      group: ru ? "Команды" : "Commands",
      cmdId: "grill-me",
      label: "/grill-me",
      kind: "command",
      ico: "?",
      desc: ru ? "Интервью по задаче (вопросы по одному через карточки с вариантами)" : "Interactive design interview (one question at a time via option cards)",
    },
    {
      group: ru ? "Правила и навыки (через черновик)" : "Rules & Skills (draft → confirm)",
      cmdId: "makeglobalrule",
      label: "/makeglobalrule",
      kind: "command",
      ico: "R",
      isMake: true,
      scopeBadge: ru ? "Глобально" : "Global",
      desc: ru ? "Создать глобальное правило для всех чатов" : "Create a global rule active in all chats",
    },
    {
      group: ru ? "Правила и навыки (через черновик)" : "Rules & Skills (draft → confirm)",
      cmdId: "makeglobalskill",
      label: "/makeglobalskill",
      kind: "command",
      ico: "S",
      isMake: true,
      scopeBadge: ru ? "Глобально" : "Global",
      desc: ru ? "Создать глобальный навык (SKILL.md) для всех чатов" : "Create a global skill (SKILL.md) for all chats",
    },
    {
      group: ru ? "Правила и навыки (через черновик)" : "Rules & Skills (draft → confirm)",
      cmdId: "makechatrule",
      label: "/makechatrule",
      kind: "command",
      ico: "R",
      isMake: true,
      scopeBadge: ru ? "Этот чат" : "This chat",
      scopeCls: "is-chat",
      desc: ru ? "Создать правило только для этого чата" : "Create a rule scoped ONLY to this chat",
    },
    {
      group: ru ? "Правила и навыки (через черновик)" : "Rules & Skills (draft → confirm)",
      cmdId: "makechatskill",
      label: "/makechatskill",
      kind: "command",
      ico: "S",
      isMake: true,
      scopeBadge: ru ? "Этот чат" : "This chat",
      scopeCls: "is-chat",
      desc: ru ? "Создать навык (SKILL.md) только для этого чата" : "Create a skill (SKILL.md) scoped ONLY to this chat",
    },
  ];
  if (hasProj) {
    items.push(
      {
        group: ru ? "Правила и навыки (через черновик)" : "Rules & Skills (draft → confirm)",
        cmdId: "makeprojectrule",
        label: "/makeprojectrule",
        kind: "command",
        ico: "R",
        isMake: true,
        scopeBadge: ru ? "Проект" : "Project",
        scopeCls: "is-project",
        desc: ru ? "Создать правило для текущего проекта" : "Create a rule for the active project",
      },
      {
        group: ru ? "Правила и навыки (через черновик)" : "Rules & Skills (draft → confirm)",
        cmdId: "makeprojectskill",
        label: "/makeprojectskill",
        kind: "command",
        ico: "S",
        isMake: true,
        scopeBadge: ru ? "Проект" : "Project",
        scopeCls: "is-project",
        desc: ru ? "Создать навык (SKILL.md) для текущего проекта" : "Create a skill (SKILL.md) for the active project",
      }
    );
  }
  const activeSkills = (assembledPromptState.skills || []).filter((sk) => sk && sk.enabled && !sk.is_draft);
  for (const sk of activeSkills) {
    const sc = sk.scope || "global";
    const scopeBadge = sc === "chat"
      ? (ru ? "Этот чат" : "This chat")
      : (sc === "project" ? (ru ? "Проект" : "Project") : (ru ? "Глобально" : "Global"));
    items.push({
      group: ru ? "Активные навыки (Skills)" : "Active Skills",
      cmdId: `skill:${sk.name}`,
      label: `/${sk.name}`,
      kind: "skill",
      ico: "★",
      skillName: sk.name,
      skillPath: sk.path || "",
      scope: sc,
      scopeBadge,
      scopeCls: sc === "chat" ? "is-chat" : (sc === "project" ? "is-project" : ""),
      desc: sk.description || "",
    });
  }
  return items;
}

function detectSlashTrigger() {
  const inp = $("chat-input");
  const sel = window.getSelection();
  if (!inp || !sel || !sel.isCollapsed || sel.rangeCount === 0) return null;
  const range = sel.getRangeAt(0);
  if (!inp.contains(range.startContainer)) return null;
  if (range.startContainer.nodeType !== Node.TEXT_NODE) return null;
  const txt = range.startContainer.nodeValue || "";
  const before = txt.slice(0, range.startOffset);
  const m = before.match(/(?:^|\s)(\/[^\s/]*)$/);
  if (!m) return null;
  const token = m[1];
  const start = range.startOffset - token.length;
  return {
    query: token.slice(1).toLowerCase(),
    node: range.startContainer,
    start,
    end: range.startOffset,
  };
}

function closeSlashMenu() {
  slashMenuOpen = false;
  slashItemsCache = [];
  slashTriggerRange = null;
  const menu = $("slash-menu");
  if (menu) { menu.hidden = true; menu.innerHTML = ""; }
}

function renderSlashMenu(query, triggerRange) {
  const menu = $("slash-menu");
  if (!menu) return;
  const all = getSlashMenuItems();
  const q = String(query || "").trim().toLowerCase();
  const filtered = q
    ? all.filter((it) =>
        it.label.toLowerCase().includes(q)
        || it.cmdId.toLowerCase().includes(q)
        || (it.desc || "").toLowerCase().includes(q)
      )
    : all;
  if (!filtered.length) {
    closeSlashMenu();
    return;
  }
  slashItemsCache = filtered;
  slashTriggerRange = triggerRange;
  slashActiveIdx = Math.max(0, Math.min(slashActiveIdx, filtered.length - 1));
  slashMenuOpen = true;

  let lastGroup = "";
  const htmlParts = [];
  filtered.forEach((it, idx) => {
    if (it.group !== lastGroup) {
      lastGroup = it.group;
      htmlParts.push(`<div class="slash-group-hdr">${esc(it.group)}</div>`);
    }
    const icoCls = it.kind === "skill" ? "is-skill" : (it.isMake ? "is-make" : "");
    htmlParts.push(
      `<button type="button" class="slash-item${idx === slashActiveIdx ? " is-active" : ""}" role="option" data-slash-idx="${idx}">` +
      `<span class="slash-item-ico ${icoCls}">${esc(it.ico || "/")}</span>` +
      `<span class="slash-item-main">` +
      `<span class="slash-item-name">${esc(it.label)}</span>` +
      `<span class="slash-item-desc">${esc(it.desc || "")}</span>` +
      `</span>` +
      (it.scopeBadge ? `<span class="slash-badge ${it.scopeCls || ""}">${esc(it.scopeBadge)}</span>` : "") +
      `</button>`
    );
  });
  const ru = isRu();
  htmlParts.push(
    `<div class="slash-hint-foot">` +
    `<span>${esc(ru ? "↑↓ навигация · Tab / Enter выбрать · Esc закрыть" : "↑↓ navigate · Tab / Enter select · Esc dismiss")}</span>` +
    `<span>${esc(ru ? "Пробел – обычный текст" : "Space = plain text")}</span>` +
    `</div>`
  );
  menu.innerHTML = htmlParts.join("");
  menu.hidden = false;

  menu.querySelectorAll(".slash-item").forEach((btn) => {
    btn.addEventListener("mousedown", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      selectSlashMenuItem(Number(btn.dataset.slashIdx));
    });
  });
  const activeEl = menu.querySelector(".slash-item.is-active");
  if (activeEl) activeEl.scrollIntoView({ block: "nearest" });
}

function selectSlashMenuItem(idx) {
  const it = slashItemsCache[idx];
  const trig = slashTriggerRange;
  closeSlashMenu();
  if (!it) return;
  insertInlineChipAtCaret(
    {
      type: "cmd",
      cmdId: it.cmdId,
      label: it.label,
      kind: it.kind === "skill" ? "skill" : "command",
      skillName: it.skillName || "",
      skillPath: it.skillPath || "",
      scope: it.scope || "",
    },
    trig
  );
}

function refreshSlashMenuFromCaret() {
  const trig = detectSlashTrigger();
  if (!trig) {
    if (slashMenuOpen) closeSlashMenu();
    return;
  }
  slashActiveIdx = 0;
  renderSlashMenu(trig.query, trig);
}

/* ----- Command & Serialization Engine (Quotes + File Comments + Slash Commands) ----- */
function buildCommandDirective(cmd, chatObj) {
  const c = chatObj || currentChat() || { id: draftId, projectId: draftState.projectId };
  const chatDir = getChatDir(c);
  const activeProj = getActiveProjectObj(c);
  const projPath = activeProj?.path || "";
  const gRulesDir = assembledPromptState.globalRulesDir || (chatsRootPath ? `${chatsRootPath}\\rules` : "");
  const gSkillsDir = assembledPromptState.globalSkillsDir || (chatsRootPath ? `${chatsRootPath}\\skills` : "");
  const pRulesDir = projPath ? `${projPath}\\.polystudio\\rules` : "";
  const pSkillsDir = projPath ? `${projPath}\\.polystudio\\skills` : "";
  const cRulesDir = chatDir ? `${chatDir}\\rules` : "";
  const cSkillsDir = chatDir ? `${chatDir}\\skills` : "";

  if (cmd.kind === "skill") {
    return (
      `<skill_invocation name="${cmd.skillName || cmd.cmdId}" scope="${cmd.scope || "global"}" path="${cmd.skillPath || ""}">\n` +
      `The user explicitly invoked the skill "${cmd.skillName || cmd.cmdId}". Read its full SKILL.md via read_file(path="${cmd.skillPath || ""}") and follow its instructions carefully.\n` +
      `</skill_invocation>`
    );
  }

  const cid = String(cmd.cmdId || "").toLowerCase();
  if (cid === "plan") {
    const plansDir = chatDir ? `${chatDir}\\plans` : "<chat_dir>\\plans";
    return (
      `<command_instruction name="/plan">\n` +
      `PLANNING MODE ACTIVE (Read-Only for project files).\n` +
      `1. Thoroughly inspect the relevant files, code, and context using read-only tools. Do NOT modify project files during this turn.\n` +
      `2. Produce a clear, concrete, step-by-step implementation plan and save it as a Markdown file strictly inside: ${plansDir}\\<short_latin_slug>.md\n` +
      `3. Write the plan clearly in the user's language (no unnecessary fluff), including goals, exact files/steps, edge cases, and verification steps.\n` +
      `4. After writing the .md plan file, summarize the key points briefly in chat and invite the user to open the plan in the right pane and leave line comments or confirm before implementation.\n` +
      `</command_instruction>`
    );
  }

  if (cid === "grill-me") {
    return (
      `<command_instruction name="/grill-me">\n` +
      `INTERACTIVE DESIGN INTERVIEW MODE (/grill-me).\n` +
      `Interview the user relentlessly about every key aspect of this task/plan until you reach a shared understanding. Walk down each branch of the design tree, resolving dependencies between decisions one-by-one.\n` +
      `Rules:\n` +
      `- Use the \`ask_question\` tool to ask ONE focused question at a time (or at most 2 tightly coupled questions), with clear concrete options. Put your recommended option FIRST prefixed with "(Рекомендуется) " (or "(Recommended) " for English).\n` +
      `- If a question can be answered by exploring the project/files yourself, explore first with read-only tools instead of asking the user.\n` +
      `- Never dump a wall of 10 questions at once; adapt each next question based on the user's previous answer.\n` +
      `- Once all major ambiguities and trade-offs are resolved, stop calling \`ask_question\` and present a crisp final summary of the agreed specification.\n` +
      `</command_instruction>`
    );
  }

  const makeSpecs = {
    makeglobalrule: {
      kind: "rule",
      scopeLabel: "global (applies to ALL chats)",
      dir: gRulesDir,
      draftExample: "<latin_slug>_draft.md",
      finalExample: "<latin_slug>.md",
    },
    makeprojectrule: {
      kind: "rule",
      scopeLabel: `project-only (applies ONLY to project "${activeProj?.name || ""}")`,
      dir: pRulesDir,
      draftExample: "<latin_slug>_draft.md",
      finalExample: "<latin_slug>.md",
    },
    makechatrule: {
      kind: "rule",
      scopeLabel: "chat-only (applies ONLY to THIS single conversation)",
      dir: cRulesDir,
      draftExample: "<latin_slug>_draft.md",
      finalExample: "<latin_slug>.md",
    },
    makeglobalskill: {
      kind: "skill",
      scopeLabel: "global (available in ALL chats)",
      dir: gSkillsDir,
      draftExample: "<latin_slug>_draft\\SKILL.md",
      finalExample: "<latin_slug>\\SKILL.md",
    },
    makeprojectskill: {
      kind: "skill",
      scopeLabel: `project-only (available ONLY in project "${activeProj?.name || ""}")`,
      dir: pSkillsDir,
      draftExample: "<latin_slug>_draft\\SKILL.md",
      finalExample: "<latin_slug>\\SKILL.md",
    },
    makechatskill: {
      kind: "skill",
      scopeLabel: "chat-only (available ONLY in THIS single conversation)",
      dir: cSkillsDir,
      draftExample: "<latin_slug>_draft\\SKILL.md",
      finalExample: "<latin_slug>\\SKILL.md",
    },
  };
  const ms = makeSpecs[cid];
  if (ms) {
    const skillFmt = ms.kind === "skill"
      ? `Skill files MUST start with YAML frontmatter:\n---\nname: <latin_slug>\ndescription: <short 1-2 sentence description of when to use this skill>\n---\n`
      : "";
    return (
      `<command_instruction name="/${cid}">\n` +
      `CREATE ${ms.kind.toUpperCase()} WORKFLOW (${ms.scopeLabel}).\n` +
      `Target directory: ${ms.dir}\n` +
      `Naming rule: ASCII Latin slug only (a-z, 0-9, _ or -, max 64 chars).\n` +
      skillFmt +
      `STRICT 3-STEP PROCEDURE:\n` +
      `1. If the user's message does NOT yet make clear what exact ${ms.kind} to create (and the conversation context doesn't make it obvious), DO NOT write any file yet — ask the user what the ${ms.kind} should cover.\n` +
      `2. Once you understand what to capture, FIRST write a draft file with the "_draft" suffix: ${ms.dir}\\${ms.draftExample}. Files/folders ending with "_draft" are automatically excluded from active prompts until finalized. Show the user the draft content and tell them it is a draft (not active yet) that can be discussed over multiple turns or commented on in the right pane.\n` +
      `3. ONLY AFTER the user explicitly confirms/approves the draft, rename/move it from "_draft" to its final active path (${ms.dir}\\${ms.finalExample}) using a single clean PowerShell command (e.g. \`Rename-Item -LiteralPath "<draft_path>" -NewName "<final_name>"\` or \`Move-Item\`) and remove the old "_draft" file/folder so it immediately activates in Customizations.\n` +
      `</command_instruction>`
    );
  }
  return "";
}

function serializeComposerSubmission(model, chatObj = currentChat()) {
  const segs = Array.isArray(model?.segments) ? model.segments : [];
  const comments = Array.isArray(model?.comments) ? model.comments : [];
  const ru = isRu();
  const quotes = [];
  const commands = [];
  const commandScopes = [];
  const inlineParts = [];
  const displayParts = [];
  let compactChip = false;

  for (const s of segs) {
    if (!s) continue;
    if (s.type === "text") {
      inlineParts.push(s.text || "");
      displayParts.push(s.text || "");
    } else if (s.type === "quote") {
      const num = quotes.length + 1;
      quotes.push({ num, id: s.id, preview: s.preview, fullText: s.fullText, msgRole: s.msgRole });
      inlineParts.push(ru ? `[Цитата #${num}]` : `[Quote #${num}]`);
      displayParts.push(`«${s.preview || makeQuotePreview(s.fullText)}»`);
    } else if (s.type === "cmd") {
      if (s.kind === "command" && s.cmdId === "compact") {
        compactChip = true;
        continue;
      }
      commands.push({ ...s });
      if (s.kind === "command" && s.cmdId && !commandScopes.includes(s.cmdId)) {
        commandScopes.push(s.cmdId);
      }
      displayParts.push(s.label || ("/" + s.cmdId));
      inlineParts.push(s.label || ("/" + s.cmdId));
    }
  }

  const baseInline = inlineParts.join("").trim();
  const displayText = displayParts.join("").trim();
  const extraBlocks = [];

  if (quotes.length) {
    const qLines = [ru ? "[Прикреплённые цитаты из переписки]" : "[Quoted messages from conversation]"];
    for (const q of quotes) {
      const quotedBody = String(q.fullText || "").split(/\r?\n/).map((l) => `> ${l}`).join("\n");
      qLines.push(`${ru ? `[Цитата #${q.num}]` : `[Quote #${q.num}]`}:\n${quotedBody}`);
    }
    extraBlocks.push(qLines.join("\n\n"));
  }

  if (comments.length) {
    const byFile = new Map();
    for (const cm of comments) {
      const key = cm.path || cm.name || "file";
      if (!byFile.has(key)) byFile.set(key, []);
      byFile.get(key).push(cm);
    }
    const cBlocks = [ru ? "[Комментарии пользователя к файлам]" : "[User comments on files]"];
    for (const [fpath, list] of byFile.entries()) {
      const fLines = [`${ru ? "Файл" : "File"}: ${fpath}`];
      list.forEach((cm, idx) => {
        const lineTag = cm.startLine
          ? (cm.endLine && cm.endLine !== cm.startLine ? `L${cm.startLine}–L${cm.endLine}` : `L${cm.startLine}`)
          : "";
        const hdr = ru
          ? `Комментарий #${idx + 1}${lineTag ? ` (строки ${lineTag})` : ""}:`
          : `Comment #${idx + 1}${lineTag ? ` (lines ${lineTag})` : ""}:`;
        const lines = [hdr];
        if (cm.before) lines.push(`${ru ? "Текст до" : "Text before"}: ${cm.before}`);
        if (cm.selection) {
          const qSel = String(cm.selection).split(/\r?\n/).map((l) => `> ${l}`).join("\n");
          lines.push(`${ru ? "Выделенный фрагмент" : "Selected text"}:\n${qSel}`);
        }
        if (cm.after) lines.push(`${ru ? "Текст после" : "Text after"}: ${cm.after}`);
        lines.push(`${ru ? "Комментарий" : "Comment"}: ${cm.comment}`);
        fLines.push(lines.join("\n"));
      });
      cBlocks.push(fLines.join("\n\n"));
    }
    extraBlocks.push(cBlocks.join("\n\n"));
  }

  for (const cmd of commands) {
    const dir = buildCommandDirective(cmd, chatObj);
    if (dir) extraBlocks.push(dir);
  }

  const apiText = [baseInline, ...extraBlocks].filter(Boolean).join("\n\n").trim();
  return {
    displayText,
    baseInline,
    apiText,
    compactChip,
    commandScopes,
    quotes,
    commands,
    fileComments: comments.slice(),
    segments: segs.slice(),
  };
}

/* ----- Interactive ask_question Dock (ZERO option text truncation!) ----- */
function clearQuestionDock() {
  activePendingQuestion = null;
  const dock = $("question-dock");
  if (dock) { dock.hidden = true; dock.innerHTML = ""; }
}
function syncQuestionDockVisibility() {
  const dock = $("question-dock");
  if (!dock) return;
  if (!activePendingQuestion || activePendingQuestion.chatId !== activeChatId) {
    dock.hidden = true;
    return;
  }
  dock.hidden = false;
}
function renderQuestionDock() {
  const dock = $("question-dock");
  if (!dock) return;
  if (!activePendingQuestion || activePendingQuestion.chatId !== activeChatId) {
    dock.hidden = true;
    return;
  }
  const { questionId, questions, stateByIdx, chatId } = activePendingQuestion;
  const ru = isRu();
  dock.hidden = false;
  dock.innerHTML = "";

  const submitQuestion = (skipped) => {
    dock.querySelectorAll("button, input").forEach((el) => { el.disabled = true; });
    const answers = questions.map((q, qi) => {
      const st = stateByIdx[qi] || { selected: [], custom: "" };
      return {
        question: q.question,
        selected: skipped ? [] : st.selected.slice(),
        custom: skipped ? "" : String(st.custom || "").trim(),
      };
    });
    fetch("/v1/question-answer", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Chat-Id": chatId },
      body: JSON.stringify({ question_id: questionId, answers, skipped: !!skipped }),
    }).catch(() => {});
  };

  questions.forEach((q, qi) => {
    const st = stateByIdx[qi] || (stateByIdx[qi] = { selected: [], custom: "" });
    const multi = !!q.is_multi_select;

    const head = document.createElement("div");
    head.className = "question-dock-head";
    head.innerHTML =
      `<div>` +
      `<div class="question-dock-title">${esc(q.question || "")}</div>` +
      `<div class="question-dock-sub">${esc(multi ? (ru ? "Можно выбрать несколько вариантов" : "Select one or more options") : (ru ? "Выбери один вариант или напиши свой ответ" : "Choose one option or type your own answer"))}</div>` +
      `</div>`;
    dock.appendChild(head);

    const optsWrap = document.createElement("div");
    optsWrap.className = "question-dock-opts";
    (q.options || []).forEach((optText, oi) => {
      const rawOpt = String(optText || "");
      const recMatch = rawOpt.match(/^\((Recommended|Рекомендуется)\)\s*/i);
      const isRec = !!recMatch;
      const cleanBody = isRec ? rawOpt.slice(recMatch[0].length) : rawOpt;
      const isChosen = st.selected.includes(rawOpt);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `q-opt-btn${isChosen ? " is-chosen" : ""}`;
      btn.dataset.qi = String(qi);
      btn.dataset.oi = String(oi);
      btn.innerHTML =
        `<span class="q-opt-num">${oi + 1}</span>` +
        `<span class="q-opt-body">${isRec ? `<span class="q-opt-rec-tag">${esc(ru ? "Рекомендуется" : "Recommended")}</span>` : ""}${esc(cleanBody)}</span>`;
      btn.onclick = () => {
        if (multi) {
          const idx = st.selected.indexOf(rawOpt);
          if (idx >= 0) st.selected.splice(idx, 1);
          else st.selected.push(rawOpt);
        } else {
          st.selected = [rawOpt];
        }
        renderQuestionDock();
      };
      optsWrap.appendChild(btn);
    });
    dock.appendChild(optsWrap);

    const otherRow = document.createElement("div");
    otherRow.className = "q-other-row";
    const otherNum = document.createElement("span");
    otherNum.className = "q-opt-num";
    otherNum.textContent = String((q.options || []).length + 1);
    const otherInp = document.createElement("input");
    otherInp.type = "text";
    otherInp.className = "q-other-input";
    otherInp.value = st.custom || "";
    otherInp.placeholder = ru ? "Свой ответ (необязательно)…" : "Other (write your answer)…";
    otherInp.addEventListener("input", () => {
      st.custom = otherInp.value;
      if (!multi && st.custom.trim()) {
        st.selected = [];
        dock.querySelectorAll(`.q-opt-btn[data-qi="${qi}"].is-chosen`).forEach((b) => b.classList.remove("is-chosen"));
      }
    });
    otherInp.addEventListener("keydown", (ke) => {
      if (ke.key === "Enter" && !ke.shiftKey && questions.length === 1) {
        ke.preventDefault();
        submitQuestion(false);
      }
    });
    otherRow.append(otherNum, otherInp);
    dock.appendChild(otherRow);
  });

  const foot = document.createElement("div");
  foot.className = "question-dock-foot";
  const skipBtn = document.createElement("button");
  skipBtn.type = "button";
  skipBtn.className = "btn btn-ghost";
  skipBtn.textContent = ru ? "Пропустить" : "Skip";
  skipBtn.onclick = () => submitQuestion(true);
  const sendBtn = document.createElement("button");
  sendBtn.type = "button";
  sendBtn.className = "btn btn-primary";
  sendBtn.textContent = ru ? "Отправить ↵" : "Submit ↵";
  sendBtn.onclick = () => submitQuestion(false);
  foot.append(skipBtn, sendBtn);
  dock.appendChild(foot);
}

/* ----- Rich Composer Event Listeners (Paste, Drop, Smart Backspace, Slash Nav, IME-safe Enter) ----- */
$("chat-input").addEventListener("paste", (e) => {
  const files = extractClipboardFiles(e);
  if (files.length) {
    e.preventDefault();
    addFilesToList(files, pendingAttachments, renderAttachments);
    return;
  }
  const plain = e.clipboardData ? e.clipboardData.getData("text/plain") : "";
  if (plain != null) {
    e.preventDefault();
    clearSelectedChips();
    const sel = window.getSelection();
    if (sel && sel.rangeCount > 0) {
      const r = sel.getRangeAt(0);
      r.deleteContents();
      const tn = document.createTextNode(plain);
      r.insertNode(tn);
      const nr = document.createRange();
      nr.setStart(tn, tn.nodeValue.length);
      nr.collapse(true);
      sel.removeAllRanges();
      sel.addRange(nr);
    } else {
      $("chat-input").appendChild(document.createTextNode(plain));
    }
    syncComposerAfterMutation();
    refreshSlashMenuFromCaret();
  }
});
const shell = $("chat-form");
shell.addEventListener("dragover", (e) => { e.preventDefault(); shell.classList.add("dragover"); });
shell.addEventListener("dragleave", () => shell.classList.remove("dragover"));
shell.addEventListener("drop", (e) => {
  e.preventDefault(); shell.classList.remove("dragover");
  if (e.dataTransfer?.files?.length) addFilesToList(e.dataTransfer.files, pendingAttachments, renderAttachments);
});

function findChipImmediatelyBeforeCaret() {
  const inp = $("chat-input");
  const sel = window.getSelection();
  if (!inp || !sel || !sel.isCollapsed || sel.rangeCount === 0) return null;
  const r = sel.getRangeAt(0);
  if (!inp.contains(r.startContainer)) return null;
  if (r.startContainer === inp) {
    const prev = r.startOffset > 0 ? inp.childNodes[r.startOffset - 1] : null;
    return (prev && prev.nodeType === Node.ELEMENT_NODE && prev.classList.contains("inline-chip")) ? prev : null;
  }
  if (r.startContainer.nodeType === Node.TEXT_NODE && r.startOffset === 0) {
    let cur = r.startContainer;
    while (cur && cur !== inp) {
      if (cur.previousSibling) {
        const ps = cur.previousSibling;
        if (ps.nodeType === Node.ELEMENT_NODE && ps.classList.contains("inline-chip")) return ps;
        return null;
      }
      cur = cur.parentNode;
    }
  }
  return null;
}

$("chat-input").addEventListener("keydown", (event) => {
  if (slashMenuOpen) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      slashActiveIdx = (slashActiveIdx + 1) % slashItemsCache.length;
      renderSlashMenu(slashTriggerRange ? detectSlashTrigger()?.query || "" : "", slashTriggerRange);
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      slashActiveIdx = (slashActiveIdx - 1 + slashItemsCache.length) % slashItemsCache.length;
      renderSlashMenu(slashTriggerRange ? detectSlashTrigger()?.query || "" : "", slashTriggerRange);
      return;
    }
    if (event.key === "Tab" || (event.key === "Enter" && !event.shiftKey)) {
      event.preventDefault();
      if (event.isComposing || event.keyCode === 229) return;
      selectSlashMenuItem(slashActiveIdx);
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      closeSlashMenu();
      return;
    }
  }

  if (event.key === "Backspace") {
    const chip = findChipImmediatelyBeforeCaret();
    if (chip) {
      event.preventDefault();
      if (chip.classList.contains("is-selected")) {
        chip.remove();
        syncComposerAfterMutation();
      } else {
        clearSelectedChips();
        chip.classList.add("is-selected");
      }
      return;
    }
  } else if (event.key.length === 1 || event.key === "Enter" || event.key === "Delete") {
    clearSelectedChips();
  }

  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    if (event.isComposing || event.keyCode === 229) return;
    $("chat-form").requestSubmit();
  }
});
$("chat-input").addEventListener("input", () => {
  captureComposerCaret();
  syncComposerAfterMutation();
  refreshSlashMenuFromCaret();
});
$("chat-input").addEventListener("keyup", (e) => {
  captureComposerCaret();
  if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
    refreshSlashMenuFromCaret();
  }
});
$("chat-input").addEventListener("mouseup", () => captureComposerCaret());
