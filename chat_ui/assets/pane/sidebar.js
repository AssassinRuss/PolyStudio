/* PolyStudio Pane – Projects, Back/Forward nav, left sidebar, turn minimap & clickable file links */
(() => {
  "use strict";

  window.AgPaneSidebar = {
    create(deps) {
      const H = window.AgPaneHelpers;
      const {
        STORAGE_PROJECTS, DEFAULT_PROJECTS, ABS_FILE_RE,
        t, isRu, FOLDER_SVG, FOLDER_OPEN_SVG,
        esc, baseName, extOf, fmtAge, parseToolInfo,
        cleanProjectPath, sanitizeProjectList, svgIcon, fileSvgKind,
      } = H;
      const {
        $, ctx, auxState, saveAuxState,
        getDefaultDirForChat, onActiveChatChanged,
        openOrFocusDynTab, openCodeTab, openImageTab, openFilesAt,
      } = deps;

      let projects = [];
      let openProjects = new Set();
      let searchQuery = "";
      let navHistory = [];
      let navCursor = -1;
      let skipNextNavPush = false;

      try {
        const savedProj = JSON.parse(localStorage.getItem(STORAGE_PROJECTS) || "null");
        if (Array.isArray(savedProj)) projects = sanitizeProjectList(savedProj);
        else projects = [...DEFAULT_PROJECTS];
      } catch {
        projects = [...DEFAULT_PROJECTS];
      }

      function pushNav(chatId) {
        if (!chatId) return;
        if (skipNextNavPush) { skipNextNavPush = false; syncNavButtons(); return; }
        if (navHistory[navCursor] === chatId) { syncNavButtons(); return; }
        navHistory = navHistory.slice(0, navCursor + 1);
        navHistory.push(chatId);
        if (navHistory.length > 40) navHistory.shift();
        navCursor = navHistory.length - 1;
        syncNavButtons();
      }
      function syncNavButtons() {
        const back = $("sb-back-btn");
        const fwd = $("sb-fwd-btn");
        if (back) back.disabled = navCursor <= 0;
        if (fwd) fwd.disabled = navCursor < 0 || navCursor >= navHistory.length - 1;
      }
      if ($("sb-back-btn")) {
        $("sb-back-btn").addEventListener("click", () => {
          if (navCursor <= 0) return;
          navCursor--;
          const targetId = navHistory[navCursor];
          if (ctx.getChats().some((c) => c.id === targetId)) {
            skipNextNavPush = true;
            ctx.setActiveChat(targetId, true);
          }
          syncNavButtons();
        });
      }
      if ($("sb-fwd-btn")) {
        $("sb-fwd-btn").addEventListener("click", () => {
          if (navCursor >= navHistory.length - 1) return;
          navCursor++;
          const targetId = navHistory[navCursor];
          if (ctx.getChats().some((c) => c.id === targetId)) {
            skipNextNavPush = true;
            ctx.setActiveChat(targetId, true);
          }
          syncNavButtons();
        });
      }

      function saveProjects() {
        try { localStorage.setItem(STORAGE_PROJECTS, JSON.stringify(projects)); } catch {}
        fetch("/local-projects", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(projects),
        }).catch(() => {});
      }
      async function syncProjects() {
        try {
          const r = await fetch("/local-projects", { cache: "no-store" });
          if (r.ok) {
            const list = await r.json();
            if (Array.isArray(list)) {
              projects = sanitizeProjectList(list);
              try { localStorage.setItem(STORAGE_PROJECTS, JSON.stringify(projects)); } catch {}
              renderSidebar();
              updateBreadcrumb();
            }
          }
        } catch {}
      }

      let onProjectCreatedCb = null;
      function openNewProjectModal(cb = null) {
        onProjectCreatedCb = typeof cb === "function" ? cb : null;
        $("project-modal")?.showModal();
        $("proj-name-input")?.focus();
      }
      function getProject(pid) { return projects.find((p) => p.id === pid) || null; }
      function getProjectForChat(c) {
        if (c && c.projectId) return getProject(c.projectId);
        if (!c && ctx.getDraftProjectId) {
          const dpid = ctx.getDraftProjectId();
          if (dpid) return getProject(dpid);
        }
        return null;
      }
      function getProjectSystemNote(c) {
        const p = getProjectForChat(c);
        const cdir = ctx.getChatDir ? ctx.getChatDir(c) : "";
        const scratch = cdir ? `${cdir}\\scratch` : "";
        if (p && scratch) {
          return `\n\n[Active Project: "${p.name}" | Workspace root: ${p.path} | Chat scratch dir: ${scratch}. Save real deliverables and project files inside the workspace root unless the user specifies another path; put one-off helper scripts, throwaway tests, and temporary dumps inside the chat scratch dir so the workspace stays clean.]`;
        }
        if (p) {
          return `\n\n[Active Project: "${p.name}" | Workspace root: ${p.path}. Default to reading/writing project files inside this directory unless the user specifies another path.]`;
        }
        if (scratch) {
          return `\n\n[Chat scratch dir: ${scratch}. Put one-off helper scripts, throwaway tests, and temporary dumps inside this directory unless the user specifies another path.]`;
        }
        return "";
      }

      function updateBreadcrumb() {
        const el = $("chat-breadcrumb");
        if (!el) return;
        const c = ctx.getActiveChat();
        const p = getProjectForChat(c);
        const rawTitle = (!c || !c.title || c.title === "New chat") ? t("chat.newTitle") : c.title;
        if (p) {
          el.innerHTML = `<span class="chat-breadcrumb-proj" title="${esc(p.path)}">${esc(p.name)}</span><span class="chat-breadcrumb-sep">/</span><span class="chat-breadcrumb-title">${esc(rawTitle)}</span>`;
        } else {
          el.innerHTML = `<span class="chat-breadcrumb-title">${esc(rawTitle)}</span>`;
        }
      }

      /* ===== Sidebar: Projects + Conversations + Search Toggle ===== */
      const searchBox = $("sb-search-box");
      const searchInput = $("sidebar-search");
      function toggleSearch(forceOpen = null) {
        if (!searchBox) return;
        const next = forceOpen != null ? forceOpen : searchBox.hidden;
        searchBox.hidden = !next;
        if ($("sb-search-btn")) $("sb-search-btn").classList.toggle("active", next);
        if (next) {
          searchInput?.focus();
          searchInput?.select();
        } else if (searchQuery) {
          searchQuery = "";
          if (searchInput) searchInput.value = "";
          renderSidebar();
        }
      }
      if ($("sb-search-btn")) $("sb-search-btn").addEventListener("click", () => toggleSearch());
      if (searchInput) {
        searchInput.addEventListener("input", (e) => { searchQuery = e.target.value || ""; renderSidebar(); });
        searchInput.addEventListener("keydown", (e) => { if (e.key === "Escape") toggleSearch(false); });
      }
      document.addEventListener("keydown", (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
          e.preventDefault();
          const sb = $("sidebar");
          if (sb && sb.classList.contains("collapsed")) sb.classList.remove("collapsed");
          toggleSearch(true);
        }
      });

      function renderChatItemHtml(c, activeId) {
        const age = fmtAge(c.updatedAt || c.createdAt);
        const isStreaming = ctx.getStreamingChatId && ctx.getStreamingChatId() === c.id;
        const rawTitle = (!c.title || c.title === "New chat") ? t("chat.newTitle") : c.title;
        return (
          `<div class="chat-item${c.id === activeId ? " active" : ""}${isStreaming ? " is-streaming" : ""}" data-cid="${esc(c.id)}">` +
          `<span class="chat-item-title">${esc(rawTitle)}</span>` +
          (isStreaming
            ? `<span class="chat-item-spin" title="${esc(t("top.busy"))}"></span>`
            : (age ? `<span class="chat-item-age">${esc(age)}</span>` : "")) +
          `<button type="button" class="chat-item-move" data-move-chat="${esc(c.id)}" title="${esc(t("sb.moveToProject"))}">⇄</button>` +
          `<button type="button" class="chat-item-del" data-del="${esc(c.id)}" title="${esc(t("sb.deleteChat"))}">×</button>` +
          `</div>`
        );
      }

      function renderSidebar() {
        const container = $("chat-list");
        if (!container) return;
        const chats = ctx.getChats();
        const active = ctx.getActiveChat();
        const activeId = active?.id;
        pushNav(activeId);
        const q = searchQuery.trim().toLowerCase();
        const filtered = q ? chats.filter((c) => (c.title || "").toLowerCase().includes(q)) : chats;

        if (active?.projectId) openProjects.add(active.projectId);

        const byProj = new Map();
        const general = [];
        for (const c of filtered) {
          if (c.projectId && getProject(c.projectId)) {
            if (!byProj.has(c.projectId)) byProj.set(c.projectId, []);
            byProj.get(c.projectId).push(c);
          } else {
            general.push(c);
          }
        }

        const projHtml = projects.map((p) => {
          const pChats = byProj.get(p.id) || [];
          const isOpen = openProjects.has(p.id) || (q && pChats.length > 0);
          const isActiveProj = active?.projectId === p.id;
          return (
            `<div class="project-group${isOpen ? " open" : ""}" data-pid="${esc(p.id)}">` +
            `<div class="project-row${isActiveProj ? " is-active" : ""}" data-proj-toggle="${esc(p.id)}" title="${esc(p.path)}">` +
            `<span class="project-folder-ico" aria-hidden="true">${isOpen ? FOLDER_OPEN_SVG : FOLDER_SVG}</span>` +
            `<span class="project-name">${esc(p.name)}</span>` +
            `<span class="project-actions">` +
            `<button type="button" class="project-act-btn" data-proj-files="${esc(p.id)}" title="${esc(t("aux.files"))}">▤</button>` +
            `<button type="button" class="project-act-btn" data-proj-newchat="${esc(p.id)}" title="${esc(t("sb.newChat"))}: ${esc(p.name)}">+</button>` +
            `<button type="button" class="project-act-btn del" data-proj-del="${esc(p.id)}" title="${esc(t("sb.deleteProject"))}">×</button>` +
            `</span></div>` +
            `<div class="project-chats">${pChats.length ? pChats.map((c) => renderChatItemHtml(c, activeId)).join("") : `<div style="font-size:11.5px; color:var(--ink-faint); padding:3px 8px;">${esc(t("sb.emptyProject"))}</div>`}</div>` +
            `</div>`
          );
        }).join("");

        container.innerHTML =
          `<div class="sidebar-section-head"><span>${esc(t("sb.projects"))}</span><button type="button" class="sidebar-section-btn" id="add-project-btn" title="${esc(t("sb.newProjectTitle"))}">+</button></div>` +
          `<div style="display:flex; flex-direction:column; gap:1px;">${projHtml}</div>` +
          `<div class="sidebar-section-head" style="margin-top:6px;"><span>${esc(t("sb.conversations"))}</span><button type="button" class="sidebar-section-btn" id="add-conv-btn" title="${esc(t("sb.newConvTitle"))}">+</button></div>` +
          `<div style="display:flex; flex-direction:column; gap:1px;">${general.map((c) => renderChatItemHtml(c, activeId)).join("") || `<div style="font-size:12px; color:var(--ink-faint); padding:4px 8px;">${esc(q ? t("sb.noMatches") : t("sb.noConversations"))}</div>`}</div>`;

        updateBreadcrumb();
      }

      // Modals (light-dismiss fallback)
      for (const mid of ["project-modal", "move-project-modal"]) {
        const dlg = $(mid);
        if (dlg && !("closedBy" in HTMLDialogElement.prototype)) {
          dlg.addEventListener("click", (ev) => {
            if (ev.target !== dlg) return;
            const r = dlg.getBoundingClientRect();
            if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) dlg.close();
          });
        }
      }
      if ($("project-form")) {
        $("project-form").addEventListener("submit", (e) => {
          e.preventDefault();
          const name = ($("proj-name-input").value || "").trim();
          const path = cleanProjectPath($("proj-path-input").value || "");
          if (!name || !path) return;
          const id = "proj_" + Date.now().toString(36);
          projects.push({ id, name, path });
          openProjects.add(id);
          saveProjects();
          $("project-modal").close();
          $("proj-name-input").value = "";
          $("proj-path-input").value = "";
          renderSidebar();
          const cb = onProjectCreatedCb;
          onProjectCreatedCb = null;
          if (cb) cb(id);
          if (ctx.onProjectsChanged) ctx.onProjectsChanged();
          ctx.toast(`Project "${name}" created`, "ok");
        });
      }
      if ($("proj-cancel-btn")) $("proj-cancel-btn").addEventListener("click", () => $("project-modal")?.close());

      let moveTargetChatId = null;
      function openMoveModal(chatId) {
        moveTargetChatId = chatId;
        const sel = $("move-proj-select");
        if (!sel || !$("move-project-modal")) return;
        const c = ctx.getChats().find((x) => x.id === chatId);
        sel.innerHTML = `<option value="">${esc(isRu() ? "(Без проекта – общий список)" : "(Unassigned – Conversations)")}</option>` +
          projects.map((p) => `<option value="${esc(p.id)}"${c?.projectId === p.id ? " selected" : ""}>${esc(p.name)} (${esc(p.path)})</option>`).join("");
        $("move-project-modal").showModal();
      }
      if ($("move-project-form")) {
        $("move-project-form").addEventListener("submit", (e) => {
          e.preventDefault();
          const c = ctx.getChats().find((x) => x.id === moveTargetChatId);
          if (c) {
            const val = $("move-proj-select").value || null;
            c.projectId = val;
            if (val) openProjects.add(val);
            ctx.saveChats();
            renderSidebar();
            updateBreadcrumb();
          }
          $("move-project-modal")?.close();
        });
      }
      if ($("move-cancel-btn")) $("move-cancel-btn").addEventListener("click", () => $("move-project-modal")?.close());

      $("chat-list").addEventListener("click", (e) => {
        if (e.target.closest("#add-project-btn")) {
          openNewProjectModal(null);
          return;
        }
        if (e.target.closest("#add-conv-btn")) {
          ctx.switchSection("chat");
          ctx.createChat(null);
          return;
        }
        const pf = e.target.closest("[data-proj-files]");
        if (pf) {
          e.stopPropagation();
          ctx.switchSection("chat");
          const p = getProject(pf.dataset.projFiles);
          if (p) openFilesAt(p.path);
          return;
        }
        const pn = e.target.closest("[data-proj-newchat]");
        if (pn) {
          e.stopPropagation();
          ctx.switchSection("chat");
          const pid = pn.dataset.projNewchat;
          openProjects.add(pid);
          ctx.createChat(pid);
          const p = getProject(pid);
          if (p) { auxState.fsPath = p.path; saveAuxState(); }
          return;
        }
        const pd = e.target.closest("[data-proj-del]");
        if (pd) {
          e.stopPropagation();
          const pid = pd.dataset.projDel;
          projects = projects.filter((p) => p.id !== pid);
          for (const c of ctx.getChats()) { if (c.projectId === pid) c.projectId = null; }
          saveProjects(); ctx.saveChats(); renderSidebar();
          if (ctx.onProjectsChanged) ctx.onProjectsChanged();
          return;
        }
        const pt = e.target.closest("[data-proj-toggle]");
        if (pt) {
          const pid = pt.dataset.projToggle;
          if (openProjects.has(pid)) openProjects.delete(pid);
          else openProjects.add(pid);
          renderSidebar();
          return;
        }
        const mv = e.target.closest("[data-move-chat]");
        if (mv) { e.stopPropagation(); openMoveModal(mv.dataset.moveChat); return; }
        const del = e.target.closest("[data-del]");
        if (del) { e.stopPropagation(); ctx.deleteChat(del.dataset.del); return; }
        const item = e.target.closest("[data-cid]");
        if (item) {
          ctx.switchSection("chat");
          ctx.setActiveChat(item.dataset.cid, false);
          onActiveChatChanged();
        }
      });

      /* ===== Turn Minimap Dots (Antigravity left margin navigator) ===== */
      function renderMinimap() {
        const mm = $("ag-minimap");
        const wrap = $("messages-wrap");
        if (!mm || !wrap) return;
        const userRows = Array.from(wrap.querySelectorAll(".msg-user"));
        if (userRows.length < 2) { mm.innerHTML = ""; return; }
        mm.innerHTML = userRows.map((row, i) => {
          const txt = (row.querySelector(".msg-bubble")?.textContent || `Turn ${i + 1}`).trim().slice(0, 60);
          return `<button type="button" class="ag-mm-dot" data-mm-idx="${i}" title="${esc(txt)}" aria-label="Jump to message ${i + 1}"></button>`;
        }).join("");
        updateMinimapActive();
      }
      function updateMinimapActive() {
        const mm = $("ag-minimap");
        const wrap = $("messages-wrap");
        if (!mm || !wrap || !mm.children.length) return;
        const userRows = Array.from(wrap.querySelectorAll(".msg-user"));
        const mid = wrap.scrollTop + wrap.clientHeight * 0.4;
        let best = 0;
        for (let i = 0; i < userRows.length; i++) {
          if (userRows[i].offsetTop <= mid) best = i;
        }
        Array.from(mm.children).forEach((d, idx) => d.classList.toggle("is-active", idx === best));
      }
      if ($("ag-minimap")) {
        $("ag-minimap").addEventListener("click", (e) => {
          const dot = e.target.closest("[data-mm-idx]");
          if (!dot) return;
          const wrap = $("messages-wrap");
          const userRows = wrap?.querySelectorAll(".msg-user");
          const target = userRows?.[Number(dot.dataset.mmIdx)];
          if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
        });
      }
      if ($("messages-wrap")) {
        $("messages-wrap").addEventListener("scroll", updateMinimapActive, { passive: true });
      }

      /* ===== Clickable File Paths inside Markdown Replies ===== */
      function collectKnownChatPaths() {
        const byBase = new Map(); // basename -> full path
        const c = ctx.getActiveChat();
        const proj = getProjectForChat(c);
        for (const m of (c?.messages || [])) {
          for (const a of (m.attachments || [])) {
            if (a?.path) byBase.set(baseName(a.path).toLowerCase(), a.path);
          }
          for (const b of (m.blocks || [])) {
            if (b.type === "mcp" && b.ev) {
              const info = parseToolInfo(b.ev);
              if (info.path) byBase.set(baseName(info.path).toLowerCase(), info.path);
            }
          }
        }
        return { byBase, projPath: proj?.path || getDefaultDirForChat(c) || "" };
      }

      function enhanceFileLinks(rootEl) {
        if (!rootEl) return;
        const { byBase } = collectKnownChatPaths();
        const codes = rootEl.querySelectorAll("code:not(pre code)");
        for (const codeEl of codes) {
          if (codeEl.dataset.fileEnhanced) continue;
          codeEl.dataset.fileEnhanced = "1";
          const raw = (codeEl.textContent || "").trim();
          if (!raw || raw.length > 260) continue;
          let fullPath = "";
          let lineS = null;
          let lineE = null;
          if (ABS_FILE_RE.test(raw)) {
            const lm = raw.match(/^(.*?)#L(\d+)(?:-(\d+))?$/);
            fullPath = lm ? lm[1] : raw;
            if (lm) { lineS = Number(lm[2]); lineE = lm[3] ? Number(lm[3]) : null; }
          } else if (/^[A-Za-z0-9._-]+\.[A-Za-z0-9]{1,8}$/.test(raw) && byBase.has(raw.toLowerCase())) {
            fullPath = byBase.get(raw.toLowerCase());
          }
          if (!fullPath) continue;
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "md-file-pill";
          btn.dataset.openFilePath = fullPath;
          if (lineS) btn.dataset.openFileStart = String(lineS);
          if (lineE) btn.dataset.openFileEnd = String(lineE);
          btn.title = t("chat.openInPane", { path: fullPath });
          btn.innerHTML = `<span class="md-file-ico">${svgIcon(fileSvgKind(fullPath), 14)}</span><span class="md-file-name">${esc(baseName(fullPath))}${lineS ? `#L${lineS}${lineE ? "-" + lineE : ""}` : ""}</span>`;
          codeEl.replaceWith(btn);
        }
      }

      function openPathInPane(fullPath, startLine = null, endLine = null) {
        if (!fullPath) return;
        const ext = extOf(fullPath);
        if ([".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".tiff", ".tif", ".ico", ".svg"].includes(ext)) {
          openImageTab(`/local-fs/raw?path=${encodeURIComponent(fullPath)}`, baseName(fullPath), fullPath);
        } else if (ext === ".pdf") {
          openOrFocusDynTab({ id: `doc:${fullPath}`, kind: "pdf", title: baseName(fullPath), data: { path: fullPath } });
        } else if (ext === ".docx") {
          openOrFocusDynTab({ id: `doc:${fullPath}`, kind: "docx", title: baseName(fullPath), data: { path: fullPath, zoom: 100 } });
        } else if ([".xlsx", ".csv", ".tsv"].includes(ext)) {
          openOrFocusDynTab({ id: `doc:${fullPath}`, kind: "table", title: baseName(fullPath), data: { path: fullPath, sheetIdx: 0 } });
        } else if (ext === ".pptx") {
          openOrFocusDynTab({ id: `doc:${fullPath}`, kind: "pptx", title: baseName(fullPath), data: { path: fullPath } });
        } else if ([".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v", ".ogv"].includes(ext)) {
          openOrFocusDynTab({ id: `media:${fullPath}`, kind: "video", title: baseName(fullPath), data: { path: fullPath } });
        } else if ([".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac", ".opus"].includes(ext)) {
          openOrFocusDynTab({ id: `media:${fullPath}`, kind: "audio", title: baseName(fullPath), data: { path: fullPath } });
        } else if (ext === ".zip") {
          openOrFocusDynTab({ id: `doc:${fullPath}`, kind: "zip", title: baseName(fullPath), data: { path: fullPath } });
        } else if ([".md", ".markdown"].includes(ext)) {
          openOrFocusDynTab({ id: `code:${fullPath}`, kind: "code", title: baseName(fullPath), data: { path: fullPath, startLine, endLine, viewMode: "preview" } });
        } else if ([".html", ".htm"].includes(ext)) {
          openOrFocusDynTab({ id: `code:${fullPath}`, kind: "code", title: baseName(fullPath), data: { path: fullPath, startLine, endLine, viewMode: startLine ? "source" : "preview" } });
        } else {
          openCodeTab(fullPath, startLine, endLine);
        }
      }

      return {
        pushNav,
        syncNavButtons,
        syncProjects,
        openNewProjectModal,
        getProjects: () => projects.slice(),
        getProject,
        getProjectForChat,
        getProjectSystemNote,
        updateBreadcrumb,
        renderSidebar,
        renderMinimap,
        enhanceFileLinks,
        openPathInPane,
      };
    },
  };
})();
