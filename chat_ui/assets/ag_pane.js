/* PolyStudio – Antigravity Workspace UI Orchestrator (delegates to assets/pane/*.js) */
(() => {
  "use strict";

  window.AgUI = {
    init(ctx) {
      const H = window.AgPaneHelpers;
      const {
        STORAGE_AUX, t, isRu, pluralRu, esc, baseName, extOf,
        parseToolInfo, summarizeActionGroup, svgIcon, fileSvgKind, isAbsWinPath,
        taskStatusSvg, normFsPath,
      } = H;
      const $ = (id) => document.getElementById(id);

      let auxState = { open: false, width: 520, expanded: false, activeTab: "overview", fsPath: "", miniSidebar: false };
      let dynTabs = []; // dynamic open tabs: { id, kind, title, data }
      let openToolTabs = new Set(); // pinned built-in tool tabs ('review'|'files'|'terminal'|'tasks')
      let diffCache = new Map();
      let fsRootsCache = { home: "", chat_dir: "", quick: [] };
      let bgTasks = [];
      let bgTasksTimer = null;

      try {
        const savedAux = JSON.parse(localStorage.getItem(STORAGE_AUX) || "{}");
        if (savedAux && typeof savedAux === "object") {
          auxState.open = !!savedAux.open;
          if (savedAux.width) auxState.width = Math.max(292, Number(savedAux.width) || 520);
          auxState.expanded = !!savedAux.expanded;
          auxState.miniSidebar = !!savedAux.miniSidebar;
        }
      } catch {}

      function saveAuxState() {
        try { localStorage.setItem(STORAGE_AUX, JSON.stringify(auxState)); } catch {}
      }

      /* ===== Antigravity 2.0 Right Workspace Pane Core ===== */
      const auxPane = $("aux-pane");
      const auxResizer = $("aux-resizer");
      const auxTablist = $("aux-tablist");
      const auxBody = $("aux-body");

      // Wire modular sub-controllers (helpers/sidebar/actions/file_comments/tabs/viewers)
      const sidebarMod = window.AgPaneSidebar.create({
        $,
        ctx,
        auxState,
        saveAuxState,
        getDefaultDirForChat: (...a) => getDefaultDirForChat(...a),
        onActiveChatChanged: (...a) => onActiveChatChanged(...a),
        openOrFocusDynTab: (...a) => openOrFocusDynTab(...a),
        openCodeTab: (...a) => openCodeTab(...a),
        openImageTab: (...a) => openImageTab(...a),
        openFilesAt: (...a) => openFilesAt(...a),
      });
      const {
        pushNav, syncNavButtons, syncProjects, openNewProjectModal,
        getProjects, getProject, getProjectForChat, getProjectSystemNote,
        updateBreadcrumb, renderSidebar, renderMinimap, enhanceFileLinks, openPathInPane,
      } = sidebarMod;

      const actionsMod = window.AgPaneActions.create({
        ctx,
        openAuxTab: (...a) => openAuxTab(...a),
        openDiffTab: (...a) => openDiffTab(...a),
        openCodeTab: (...a) => openCodeTab(...a),
        openImageTab: (...a) => openImageTab(...a),
      });
      const {
        createActionItemEl, updateActionItemEl, appendActionStreamChunk,
        markActionStreamReady, clearActionStreamState, createActionGroupEl,
        collectChangedFilesFromMsg, createChangesBarEl,
      } = actionsMod;

      const commentsMod = window.AgPaneFileComments.create({ ctx });
      const {
        setActiveCommentDoc, hideFileCommentPill, closeFileCommentPopover,
      } = commentsMod;

      const tabsMod = window.AgPaneTabs.create({
        $,
        ctx,
        auxState,
        auxBody,
        saveAuxState,
        getBgTasks: () => bgTasks,
        getProjectForChat,
        openPathInPane,
        refreshFsRoots: (...a) => refreshFsRoots(...a),
        getDefaultDirForChat: (...a) => getDefaultDirForChat(...a),
        hideTaskTooltip: (...a) => hideTaskTooltip(...a),
        bindTaskRowHovers: (...a) => bindTaskRowHovers(...a),
        pollBgTasks: (...a) => pollBgTasks(...a),
        killBgTask: (...a) => killBgTask(...a),
        openTaskTab: (...a) => openTaskTab(...a),
        openAuxTab: (...a) => openAuxTab(...a),
        openDiffTab: (...a) => openDiffTab(...a),
        openImageTab: (...a) => openImageTab(...a),
        collectChatOverview: (...a) => collectChatOverview(...a),
        fetchDiffRecord: (...a) => fetchDiffRecord(...a),
        revealInExplorer: (...a) => revealInExplorer(...a),
        openInDefaultApp: (...a) => openInDefaultApp(...a),
        renderTasksStage: (...a) => renderTasksStage(...a),
        renderAuxPane: (...a) => renderAuxPane(...a),
      });

      const viewersMod = window.AgPaneViewers.create({
        $,
        ctx,
        auxBody,
        getDynTabs: () => dynTabs,
        getBgTasks: () => bgTasks,
        enhanceFileLinks,
        openPathInPane,
        hideTaskTooltip: (...a) => hideTaskTooltip(...a),
        bindTaskRowHovers: (...a) => bindTaskRowHovers(...a),
        killBgTask: (...a) => killBgTask(...a),
        openTaskTab: (...a) => openTaskTab(...a),
        openImageTab: (...a) => openImageTab(...a),
        fetchDiffRecord: (...a) => fetchDiffRecord(...a),
        revealInExplorer: (...a) => revealInExplorer(...a),
        openInDefaultApp: (...a) => openInDefaultApp(...a),
        downloadFilePath: (...a) => downloadFilePath(...a),
        downloadUrl: (...a) => downloadUrl(...a),
        buildDocShell: (...a) => buildDocShell(...a),
        setActiveCommentDoc,
        hideFileCommentPill,
        closeFileCommentPopover,
        renderAuxPane: (...a) => renderAuxPane(...a),
      });

      // Context-aware default directory: Project path if chat belongs to a project, otherwise THIS Chat Folder (or Home) — never a deleted project or relative "\id"!
      async function refreshFsRoots() {
        const c = ctx.getActiveChat();
        try {
          const r = await fetch(`/local-fs/roots?chat_id=${encodeURIComponent(c?.id || "")}`, { cache: "no-store" });
          if (r.ok) {
            const j = await r.json();
            if (j && j.ok) {
              fsRootsCache = j;
              if (j.chats_root && ctx.setChatsRoot) ctx.setChatsRoot(j.chats_root);
            }
          }
        } catch {}
        return fsRootsCache;
      }

      function getDefaultDirForChat(c = null) {
        const chat = c !== undefined ? c : ctx.getActiveChat();
        const proj = getProjectForChat(chat);
        if (proj && isAbsWinPath(proj.path)) return proj.path;
        if (chat) {
          const fromCtx = ctx.getChatDir ? ctx.getChatDir(chat) : "";
          if (isAbsWinPath(fromCtx)) return fromCtx;
          if (fsRootsCache.chat_dir && isAbsWinPath(fsRootsCache.chat_dir) && (!fsRootsCache.chat_id || fsRootsCache.chat_id === chat.id)) {
            return fsRootsCache.chat_dir;
          }
        }
        return isAbsWinPath(fsRootsCache.home) ? fsRootsCache.home : "";
      }

      function onActiveChatChanged() {
        const c = ctx.getActiveChat();
        const cid = c?.id || "";
        const defDir = getDefaultDirForChat(c);
        auxState.fsPath = isAbsWinPath(defDir) ? defDir : "";
        tabsMod.syncTerminalForChat(cid, defDir);
        // Drop dynamic task output tabs from a different chat so stale logs don't linger
        const hadTaskTabs = dynTabs.some((dt) => dt.kind === "task");
        if (hadTaskTabs) {
          dynTabs = dynTabs.filter((dt) => dt.kind !== "task");
          if (String(auxState.activeTab || "").startsWith("task:")) auxState.activeTab = "overview";
        }
        bgTasks = [];
        updateBreadcrumb();
        if (auxState.open) renderAuxTabbar();
        pollBgTasks();
        refreshFsRoots().then(() => {
          const cur = ctx.getActiveChat();
          if ((cur?.id || "") !== cid) return;
          const resolved = getDefaultDirForChat(c);
          if (!isAbsWinPath(auxState.fsPath)) auxState.fsPath = resolved;
          tabsMod.ensureTerminalCwd(resolved);
          if (auxState.open && ["overview", "review", "files", "terminal", "tasks"].includes(auxState.activeTab)) {
            renderAuxPane();
          }
        });
      }

      // Floating context menu helper (for '+' tab button and '⋮' document menu)
      let activePopover = null;
      function closePopoverMenu() {
        if (activePopover) { activePopover.remove(); activePopover = null; }
      }
      document.addEventListener("click", (e) => {
        if (activePopover && !activePopover.contains(e.target) && !e.target.closest("[data-popover-trigger]")) {
          closePopoverMenu();
        }
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && activePopover) closePopoverMenu();
      });

      function showPopoverMenu(anchorEl, items) {
        closePopoverMenu();
        const menu = document.createElement("div");
        menu.className = "aux-popover-menu";
        for (const it of items) {
          if (it.sep) {
            const sep = document.createElement("div");
            sep.className = "aux-menu-sep";
            menu.appendChild(sep);
            continue;
          }
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "aux-menu-item" + (it.danger ? " is-danger" : "");
          btn.innerHTML = `${it.icon ? svgIcon(it.icon, 14) : ""}<span>${esc(it.label)}</span>`;
          btn.addEventListener("click", () => {
            closePopoverMenu();
            it.onClick?.();
          });
          menu.appendChild(btn);
        }
        document.body.appendChild(menu);
        const rect = anchorEl.getBoundingClientRect();
        const mw = menu.offsetWidth || 210;
        const mh = menu.offsetHeight || 180;
        const left = Math.max(8, Math.min(window.innerWidth - mw - 8, rect.right - mw));
        const top = Math.max(8, Math.min(window.innerHeight - mh - 8, rect.bottom + 6));
        menu.style.left = `${left}px`;
        menu.style.top = `${top}px`;
        activePopover = menu;
      }

      // Antigravity hover tooltip for Background Tasks (shows full raw command on hover)
      let taskTooltipEl = null;
      function ensureTaskTooltip() {
        if (!taskTooltipEl) {
          taskTooltipEl = document.createElement("div");
          taskTooltipEl.className = "ag-task-tooltip";
          taskTooltipEl.hidden = true;
          document.body.appendChild(taskTooltipEl);
        }
        return taskTooltipEl;
      }
      function hideTaskTooltip() {
        if (taskTooltipEl) taskTooltipEl.hidden = true;
      }
      function showTaskTooltip(anchorEl, tk) {
        if (!anchorEl || !tk) return;
        const tip = ensureTaskTooltip();
        const meta = [
          tk.cwd || "",
          tk.status === "running" ? `${tk.elapsed_s ?? 0}s…` : (tk.duration_s != null ? `${tk.duration_s}s` : ""),
          tk.exit_code != null ? `exit ${tk.exit_code}` : "",
        ].filter(Boolean).join(" · ");
        tip.innerHTML = `<div class="ag-task-tooltip-cmd">${esc(tk.command || "")}</div>` +
          (meta ? `<div class="ag-task-tooltip-meta">${esc(meta)}</div>` : "");
        tip.hidden = false;
        const r = anchorEl.getBoundingClientRect();
        const tw = tip.offsetWidth || 340;
        const th = tip.offsetHeight || 64;
        let left = r.left - tw - 10;
        if (left < 12) left = Math.max(12, Math.min(window.innerWidth - tw - 12, r.left));
        let top = r.top - 4;
        if (top + th > window.innerHeight - 12) top = Math.max(12, window.innerHeight - th - 12);
        tip.style.left = `${Math.round(left)}px`;
        tip.style.top = `${Math.round(top)}px`;
      }
      function bindTaskRowHovers(container) {
        if (!container) return;
        container.addEventListener("mouseover", (e) => {
          const row = e.target.closest("[data-task-row]");
          if (!row) return;
          const tk = bgTasks.find((x) => x.id === row.dataset.taskRow);
          if (tk) showTaskTooltip(row, tk);
        });
        container.addEventListener("mouseout", (e) => {
          const row = e.target.closest("[data-task-row]");
          if (!row) return;
          if (e.relatedTarget && row.contains(e.relatedTarget)) return;
          hideTaskTooltip();
        });
        container.addEventListener("scroll", hideTaskTooltip, true);
      }

      // Background Tasks live poller (strictly scoped to active chat, agent run_command only)
      async function pollBgTasks() {
        const cid = ctx.getActiveChat()?.id || "";
        if (!cid) {
          if (bgTasks.length) {
            bgTasks = [];
            if (auxState.open) renderAuxPane();
          }
          return;
        }
        try {
          const r = await fetch(`/local-tasks?chat_id=${encodeURIComponent(cid)}`, { cache: "no-store" });
          if (r.ok) {
            const j = await r.json();
            if ((ctx.getActiveChat()?.id || "") !== cid) return;
            if (j && j.ok && Array.isArray(j.tasks)) {
              const prevSig = JSON.stringify(bgTasks.map((t) => [t.id, t.status, t.exit_code, (t.output || "").length]));
              bgTasks = j.tasks;
              const nextSig = JSON.stringify(bgTasks.map((t) => [t.id, t.status, t.exit_code, (t.output || "").length]));
              const hasRunning = bgTasks.some((t) => t.status === "running");
              const viewingTaskTab = String(auxState.activeTab || "").startsWith("task:");
              if (auxState.open && (auxState.activeTab === "tasks" || auxState.activeTab === "overview" || viewingTaskTab) && (prevSig !== nextSig || hasRunning)) {
                if (auxState.activeTab === "tasks") renderTasksStage();
                else renderAuxPane();
              } else if (auxState.open && prevSig !== nextSig) {
                renderAuxTabbar();
              }
            }
          }
        } catch {}
      }
      bgTasksTimer = setInterval(() => {
        if (auxState.open || ctx.isBusy() || bgTasks.some((t) => t.status === "running")) {
          pollBgTasks();
        }
      }, 2200);

      async function killBgTask(taskId = null, allRunning = false, killTerminal = false) {
        const cid = ctx.getActiveChat()?.id || "";
        try {
          const r = await fetch("/local-tasks/kill", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(
              killTerminal
                ? { terminal: true, chat_id: cid }
                : (allRunning ? { all_running: true, chat_id: cid } : { id: taskId, chat_id: cid })
            ),
          });
          const j = await r.json();
          if (j && j.ok) {
            ctx.toast(j.killed?.length ? `Killed ${j.killed.length} task(s)` : "No running tasks to kill", "ok");
            if (!killTerminal) {
              await pollBgTasks();
              if (auxState.open && (auxState.activeTab === "tasks" || auxState.activeTab === "overview" || String(auxState.activeTab || "").startsWith("task:"))) renderAuxPane();
            }
          }
        } catch (err) {
          ctx.toast(`Kill failed: ${err.message}`, "err");
        }
      }

      function openTaskTab(taskId) {
        hideTaskTooltip();
        const tk = bgTasks.find((x) => x.id === taskId);
        if (!tk) return;
        openOrFocusDynTab({
          id: `task:${tk.id}`,
          kind: "task",
          title: tk.summary || tk.command || "Task",
          data: { taskId: tk.id },
        });
      }

      const MIN_CHAT_COL_W = 350;
      function getMaxAuxPaneWidth() {
        const viewEl = $("view-chat");
        const avail = viewEl && viewEl.clientWidth > 0 ? viewEl.clientWidth : window.innerWidth;
        if (window.innerWidth <= 820) return Math.max(280, Math.round(window.innerWidth * 0.92));
        const resW = auxResizer ? (auxResizer.offsetWidth || 5) : 5;
        return Math.max(280, avail - MIN_CHAT_COL_W - resW);
      }

      // Apply pane open / compact / expanded classes with hard chat-column min-width clamp
      function syncPaneDimensions() {
        if (!auxPane) return;
        const isCompactOverview = auxState.activeTab === "overview" && !auxState.expanded && dynTabs.length === 0 && openToolTabs.size === 0;
        auxPane.classList.toggle("is-overview-compact", isCompactOverview);
        auxPane.classList.toggle("is-expanded", !!auxState.expanded);
        const maxW = getMaxAuxPaneWidth();
        if (auxState.expanded) {
          auxPane.style.width = `${Math.round(maxW)}px`;
        } else if (!isCompactOverview && auxState.width) {
          const clamped = Math.max(280, Math.min(maxW, auxState.width));
          auxPane.style.width = `${Math.round(clamped)}px`;
        } else if (isCompactOverview) {
          auxPane.style.width = `${Math.round(Math.min(292, maxW))}px`;
        }
      }

      if (typeof ResizeObserver === "function" && $("view-chat")) {
        new ResizeObserver(() => {
          if (auxState.open) syncPaneDimensions();
        }).observe($("view-chat"));
      }
      window.addEventListener("resize", () => {
        if (auxState.open) syncPaneDimensions();
      });

      function applyAuxOpen(open) {
        auxState.open = !!open;
        if (auxPane) auxPane.classList.toggle("collapsed", !auxState.open);
        if (auxResizer) auxResizer.classList.toggle("collapsed", !auxState.open);
        if ($("aux-toggle-btn")) $("aux-toggle-btn").classList.toggle("active", auxState.open);
        syncPaneDimensions();
        saveAuxState();
        if (auxState.open) {
          pollBgTasks();
          renderAuxPane();
        }
      }
      if ($("aux-toggle-btn")) $("aux-toggle-btn").addEventListener("click", () => applyAuxOpen(!auxState.open));
      if ($("aux-pane-close-btn")) $("aux-pane-close-btn").addEventListener("click", () => applyAuxOpen(false));
      if ($("aux-expand-btn")) {
        $("aux-expand-btn").addEventListener("click", () => {
          auxState.expanded = !auxState.expanded;
          $("aux-expand-btn").classList.toggle("active", auxState.expanded);
          syncPaneDimensions();
          saveAuxState();
        });
      }
      if ($("aux-add-btn")) {
        $("aux-add-btn").setAttribute("data-popover-trigger", "1");
        $("aux-add-btn").addEventListener("click", (e) => {
          e.stopPropagation();
          showPopoverMenu($("aux-add-btn"), [
            { icon: "overview", label: t("aux.overview"), onClick: () => openAuxTab("overview") },
            { icon: "review", label: t("aux.review"), onClick: () => openAuxTab("review") },
            { icon: "files", label: t("aux.files"), onClick: () => openAuxTab("files") },
            { icon: "terminal", label: t("aux.terminal"), onClick: () => openAuxTab("terminal") },
            { icon: "tasks", label: t("aux.tasks"), onClick: () => openAuxTab("tasks") },
          ]);
        });
      }

      if (auxResizer && auxPane) {
        let dragging = false;
        auxResizer.addEventListener("pointerdown", (ev) => {
          dragging = true;
          auxState.expanded = false;
          auxPane.classList.remove("is-expanded", "is-overview-compact");
          auxResizer.classList.add("dragging");
          auxResizer.setPointerCapture(ev.pointerId);
        });
        auxResizer.addEventListener("pointermove", (ev) => {
          if (!dragging) return;
          const viewEl = $("view-chat");
          const rightEdge = viewEl ? viewEl.getBoundingClientRect().right : window.innerWidth;
          const maxW = getMaxAuxPaneWidth();
          const w = Math.max(280, Math.min(maxW, rightEdge - ev.clientX));
          auxState.width = Math.round(w);
          auxPane.style.width = `${auxState.width}px`;
        });
        const stopDrag = () => { if (!dragging) return; dragging = false; auxResizer.classList.remove("dragging"); saveAuxState(); };
        auxResizer.addEventListener("pointerup", stopDrag);
        auxResizer.addEventListener("pointercancel", stopDrag);
      }

      function openAuxTab(tabId) {
        if (["review", "files", "terminal", "tasks"].includes(tabId)) openToolTabs.add(tabId);
        auxState.activeTab = tabId;
        applyAuxOpen(true);
      }
      function openOrFocusDynTab(tab) {
        const existing = dynTabs.find((t) => t.id === tab.id);
        if (existing) Object.assign(existing, tab);
        else dynTabs.push(tab);
        if (dynTabs.length > 12) dynTabs.shift();
        auxState.activeTab = tab.id;
        applyAuxOpen(true);
      }
      function openDiffTab(diffId, path, stats = null) {
        const name = baseName(path) || "diff";
        // Reuse an existing diff tab for the same file path so edits keep one clean live tab!
        const np = normFsPath(path);
        const existingSameFile = np ? dynTabs.find((t) => t.kind === "diff" && !t.data?.inlineRec && normFsPath(t.data?.path) === np) : null;
        if (existingSameFile) {
          existingSameFile.title = name;
          existingSameFile.data = { ...existingSameFile.data, diffId, path, stats, deletedNotice: false };
          auxState.activeTab = existingSameFile.id;
          applyAuxOpen(true);
          return;
        }
        openOrFocusDynTab({ id: `diff:${np || diffId}`, kind: "diff", title: `${name}`, data: { diffId, path, stats } });
      }
      function openInlineDiffTab(title, path, rec) {
        const name = title || baseName(path) || "diff";
        const np = normFsPath(path) || name;
        openOrFocusDynTab({ id: `revert-diff:${np}`, kind: "diff", title: `↩ ${name}`, data: { diffId: "", path, inlineRec: rec } });
      }
      function openCodeTab(path, startLine = null, endLine = null) {
        openOrFocusDynTab({ id: `code:${path}`, kind: "code", title: baseName(path) || "file", data: { path, startLine, endLine, viewMode: "source" } });
      }
      function openImageTab(src, name, path = "", htmlPath = "") {
        openOrFocusDynTab({ id: `img:${path || name}:${src.slice(0, 40)}`, kind: "image", title: name || "Image", data: { src, name, path, htmlPath, zoom: 100, rot: 0 } });
      }
      function openFilesAt(dirPath) {
        auxState.fsPath = dirPath;
        saveAuxState();
        openAuxTab("files");
      }

      function collectChatOverview() {
        const c = ctx.getActiveChat();
        const filesMap = new Map();
        const chatFiles = new Map();
        const visionItems = [];
        for (const m of (c?.messages || [])) {
          for (const a of (m.attachments || [])) {
            if (a?.path && !chatFiles.has(a.path.toLowerCase())) {
              chatFiles.set(a.path.toLowerCase(), { path: a.path, name: a.name || baseName(a.path), size_fmt: a.size_fmt || "" });
            }
          }
          if (m.role !== "assistant") continue;
          for (const ch of collectChangedFilesFromMsg(m)) {
            const prev = filesMap.get(ch.path);
            if (prev) {
              prev.added += ch.added;
              prev.removed += ch.removed;
              if (ch.diffId) { prev.diffId = ch.diffId; prev.diffIds.push(...ch.diffIds); }
            } else {
              filesMap.set(ch.path, { ...ch, diffIds: [...ch.diffIds] });
            }
            if (!chatFiles.has(ch.path.toLowerCase())) {
              chatFiles.set(ch.path.toLowerCase(), { path: ch.path, name: ch.name, size_fmt: "" });
            }
          }
          for (const b of (m.blocks || [])) {
            if (b.type === "mcp" && b.ev) {
              const info = parseToolInfo(b.ev);
              if (info.path && !chatFiles.has(info.path.toLowerCase())) {
                chatFiles.set(info.path.toLowerCase(), { path: info.path, name: info.bname || baseName(info.path), size_fmt: "" });
              }
              for (const src of info.images) {
                visionItems.push({ src, label: `${info.verb} ${info.target || info.tool}`, path: info.path || "", htmlPath: info.tool === "preview_html" ? info.path : "" });
              }
            }
          }
        }
        return {
          changedFiles: Array.from(filesMap.values()),
          chatFiles: Array.from(chatFiles.values()),
          visionItems,
        };
      }

      async function fetchDiffRecord(diffId) {
        if (!diffId) return null;
        if (diffCache.has(diffId)) return diffCache.get(diffId);
        const r = await fetch(`/local-diff/${encodeURIComponent(diffId)}`, { cache: "no-store" });
        if (!r.ok) return null;
        const rec = await r.json();
        diffCache.set(diffId, rec);
        return rec;
      }

      // Helper API actions (Reveal in File Explorer, Open in Default App, Download)
      async function revealInExplorer(path) {
        if (!path) return;
        try {
          const r = await fetch("/local-fs/reveal", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path }),
          });
          const j = await r.json();
          if (!r.ok || !j.ok) throw new Error(j.error || "Failed");
        } catch (err) {
          ctx.toast(`Reveal failed: ${err.message}`, "err");
        }
      }
      async function openInDefaultApp(path) {
        if (!path) return;
        try {
          const r = await fetch("/local-fs/open", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path }),
          });
          const j = await r.json();
          if (!r.ok || !j.ok) throw new Error(j.error || "Failed");
          ctx.toast(`Opened ${baseName(path)}`, "ok");
        } catch (err) {
          ctx.toast(`Open failed: ${err.message}`, "err");
        }
      }
      function downloadUrl(url, filename = "") {
        if (!url) return;
        if (typeof window.polySaveAs === "function") {
          window.polySaveAs({ url, filename });
          return;
        }
        const a = document.createElement("a");
        a.href = url;
        if (filename) a.download = filename;
        else a.setAttribute("download", "");
        a.style.display = "none";
        document.body.appendChild(a);
        a.click();
        a.remove();
      }
      function downloadFilePath(path) {
        if (!path) return;
        if (typeof window.polySaveAs === "function") {
          window.polySaveAs({ path, filename: baseName(path) });
          return;
        }
        downloadUrl(`/local-fs/download?path=${encodeURIComponent(path)}`, baseName(path));
      }

      function renderAuxTabbar() {
        if (!auxTablist) return;
        const { changedFiles } = collectChatOverview();
        const runningCount = bgTasks.filter((t) => t.status === "running").length;
        const tabs = [{ id: "overview", title: t("aux.overview"), ico: "overview", closable: false }];
        if (openToolTabs.has("review")) tabs.push({ id: "review", title: t("aux.review"), ico: "review", badge: changedFiles.length || "", closable: true });
        if (openToolTabs.has("files")) tabs.push({ id: "files", title: t("aux.files"), ico: "files", closable: true });
        if (openToolTabs.has("terminal")) tabs.push({ id: "terminal", title: t("aux.terminal"), ico: "terminal", closable: true });
        if (openToolTabs.has("tasks")) tabs.push({ id: "tasks", title: t("aux.tasks"), ico: "tasks", badge: runningCount ? `${runningCount}` : (bgTasks.length || ""), badgeLive: runningCount > 0, closable: true });

        for (const dt of dynTabs) {
          const ico = dt.kind === "diff" ? "review" : dt.kind === "image" ? "image" : dt.kind === "task" ? "terminal" : fileSvgKind(dt.data?.path || dt.title);
          tabs.push({ id: dt.id, title: dt.title, ico, closable: true });
        }

        if (!tabs.some((t) => t.id === auxState.activeTab)) auxState.activeTab = "overview";
        syncPaneDimensions();

        auxTablist.innerHTML = tabs.map((t) => {
          const sel = t.id === auxState.activeTab;
          const cls = "aux-tab" + (t.closable ? " is-closable" : " is-pinned");
          return (
            `<button type="button" class="${cls}" role="tab" aria-selected="${sel ? "true" : "false"}" data-aux-tab="${esc(t.id)}" title="${esc(t.title)}">` +
            `<span class="aux-tab-ico">${svgIcon(t.ico, 13)}</span>` +
            `<span class="aux-tab-lbl">${esc(t.title)}</span>` +
            (t.badge ? `<span class="aux-tab-badge${t.badgeLive ? " is-live" : ""}">${esc(t.badge)}</span>` : "") +
            (t.closable ? `<span class="aux-tab-close" data-aux-close="${esc(t.id)}" title="${esc(isRu() ? "Закрыть вкладку" : "Close tab")}">×</span>` : "") +
            `</button>`
          );
        }).join("");

        const activeBtn = auxTablist.querySelector('[aria-selected="true"]');
        if (activeBtn) {
          try { activeBtn.scrollIntoView({ block: "nearest", inline: "nearest" }); } catch {}
        }
      }

      function closeAuxTabById(cid) {
        if (!cid || cid === "overview") return;
        if (openToolTabs.has(cid)) openToolTabs.delete(cid);
        dynTabs = dynTabs.filter((t) => t.id !== cid);
        if (auxState.activeTab === cid) {
          const lastDyn = dynTabs[dynTabs.length - 1];
          const lastTool = Array.from(openToolTabs).pop();
          auxState.activeTab = lastDyn?.id || lastTool || "overview";
        }
        saveAuxState();
        renderAuxPane();
      }

      if (auxTablist) {
        auxTablist.addEventListener("click", (e) => {
          const cl = e.target.closest("[data-aux-close]");
          if (cl) {
            e.stopPropagation();
            closeAuxTabById(cl.dataset.auxClose);
            return;
          }
          const tb = e.target.closest("[data-aux-tab]");
          if (tb) { auxState.activeTab = tb.dataset.auxTab; saveAuxState(); renderAuxPane(); }
        });
        auxTablist.addEventListener("auxclick", (e) => {
          if (e.button !== 1) return;
          const tb = e.target.closest("[data-aux-tab]");
          if (tb && tb.dataset.auxTab && tb.dataset.auxTab !== "overview") {
            e.preventDefault();
            closeAuxTabById(tb.dataset.auxTab);
          }
        });
        auxTablist.addEventListener("wheel", (e) => {
          if (Math.abs(e.deltaY) > Math.abs(e.deltaX) && auxTablist.scrollWidth > auxTablist.clientWidth) {
            e.preventDefault();
            auxTablist.scrollLeft += e.deltaY;
          }
        }, { passive: false });
      }

      // Reusable Antigravity Document Shell (Breadcrumbs + Context Buttons + '⋮' Menu + Refresh + Collapsible Mini File Tree Sidebar!)
      function buildDocShell({ path, title, iconKind, modeControlsHtml = "", onRefresh, onSearch, onDownload = null, extraMenuItems = [] }) {
        const cleanPath = String(path || "");
        const parts = cleanPath ? cleanPath.replace(/\\/g, "/").split("/").filter(Boolean) : [];
        const fileName = parts.length ? parts[parts.length - 1] : (title || "Document");
        const parentDir = parts.length > 1 ? cleanPath.slice(0, cleanPath.length - fileName.length).replace(/[\\/]$/, "") : "";
        const parentName = parts.length > 1 ? parts[parts.length - 2] : "";

        auxBody.innerHTML =
          `<div class="aux-doc-bar">` +
          `<div class="aux-crumbs">` +
          (parentName ? `<span class="aux-crumb-sep">›</span><button type="button" class="aux-crumb-btn" id="aux-doc-parent" title="${esc(parentDir)}">${esc(parentName)}</button><span class="aux-crumb-sep">›</span>` : "") +
          `<span class="aux-crumb-cur" title="${esc(cleanPath)}">${svgIcon(iconKind || fileSvgKind(cleanPath), 14)}<span>${esc(fileName)}</span></span>` +
          `</div>` +
          `<div class="aux-doc-actions">` +
          modeControlsHtml +
          `<button type="button" class="ag-icon-btn" id="aux-doc-dots" data-popover-trigger="1" title="${esc(isRu() ? "Ещё действия" : "More actions")}">${svgIcon("dots", 15)}</button>` +
          `<button type="button" class="ag-icon-btn" id="aux-doc-refresh" title="${esc(t("mcp.refresh"))}">${svgIcon("refresh", 14)}</button>` +
          `<button type="button" class="ag-icon-btn${auxState.miniSidebar ? " active" : ""}" id="aux-doc-minisb-btn" title="${esc(isRu() ? "Показать / скрыть дерево файлов" : "Toggle sidebar")}">${svgIcon("sidebar", 15)}</button>` +
          `</div>` +
          `</div>` +
          `<div class="aux-doc-split">` +
          `<div class="aux-doc-main" id="aux-doc-main"></div>` +
          `<aside class="aux-mini-sb" id="aux-mini-sb"${auxState.miniSidebar ? "" : " hidden"}>` +
          `<div class="aux-mini-sb-head"><span id="aux-mini-sb-title">${esc(isRu() ? "Папка" : "Workspace")}</span><button type="button" class="ag-icon-btn" id="aux-mini-sb-openfiles" title="${esc(isRu() ? "Открыть проводник файлов" : "Open full Files explorer")}">${svgIcon("external", 13)}</button></div>` +
          `<div class="aux-mini-sb-tree" id="aux-mini-sb-tree"></div>` +
          `</aside>` +
          `</div>`;

        if ($("aux-doc-parent") && parentDir) {
          $("aux-doc-parent").onclick = () => openFilesAt(parentDir);
        }
        $("aux-doc-refresh").onclick = () => { if (onRefresh) onRefresh(); else renderAuxPane(); };

        $("aux-doc-dots").onclick = (e) => {
          e.stopPropagation();
          const ru = isRu();
          const menuItems = [];
          if (cleanPath) menuItems.push({ icon: "copy", label: ru ? "Скопировать путь" : "Copy Path", onClick: () => { navigator.clipboard.writeText(cleanPath); ctx.toast(ru ? "Путь скопирован" : "Path copied", "ok"); } });
          if (typeof onDownload === "function") menuItems.push({ icon: "download", label: t("dlg.download"), onClick: onDownload });
          else if (cleanPath) menuItems.push({ icon: "download", label: t("dlg.download"), onClick: () => downloadFilePath(cleanPath) });
          if (onSearch) menuItems.push({ icon: "search", label: ru ? "Поиск (Ctrl+F)" : "Search (Ctrl+F)", onClick: onSearch });
          if (cleanPath) menuItems.push({ icon: "files", label: ru ? "Показать в Проводнике" : "Show in File Explorer", onClick: () => revealInExplorer(cleanPath) });
          if (cleanPath) menuItems.push({ icon: "external", label: ru ? "Открыть в системном приложении" : "Open in Default App", onClick: () => openInDefaultApp(cleanPath) });
          if (cleanPath) {
            menuItems.push({ sep: true });
            menuItems.push({ icon: "plus", label: ru ? "Прикрепить к чату" : "Attach to Chat", onClick: () => ctx.attachLocalFile(cleanPath, fileName) });
          }
          if (extraMenuItems.length) {
            menuItems.push({ sep: true });
            menuItems.push(...extraMenuItems);
          }
          showPopoverMenu($("aux-doc-dots"), menuItems);
        };

        async function populateMiniSidebar() {
          const treeEl = $("aux-mini-sb-tree");
          if (!treeEl || !auxState.miniSidebar) return;
          const browseDir = parentDir || getDefaultDirForChat() || fsRootsCache.home;
          if (!browseDir) return;
          $("aux-mini-sb-title").textContent = baseName(browseDir) || "Workspace";
          $("aux-mini-sb-openfiles").onclick = () => openFilesAt(browseDir);
          treeEl.innerHTML = `<div style="font-size:12px; color:var(--ink-faint); padding:6px;">Loading…</div>`;
          try {
            const r = await fetch(`/local-fs/list?path=${encodeURIComponent(browseDir)}`, { cache: "no-store" });
            const j = await r.json();
            if (!r.ok || !j.ok) throw new Error(j.error || "Cannot list");
            treeEl.innerHTML = (j.entries || []).map((en) => {
              const isCur = cleanPath && en.path.toLowerCase() === cleanPath.toLowerCase();
              return `<div class="fs-row${isCur ? " is-active" : ""}" data-mini-path="${esc(en.path)}" data-mini-dir="${en.is_dir ? "1" : "0"}" title="${esc(en.path)}">` +
                `<span class="fs-ico">${svgIcon(fileSvgKind(en.name, en.is_dir), 14)}</span>` +
                `<span class="fs-name">${esc(en.name)}</span>` +
                `</div>`;
            }).join("") || `<div style="font-size:12px; color:var(--ink-faint); padding:6px;">Empty folder</div>`;
            treeEl.onclick = (ev) => {
              const row = ev.target.closest("[data-mini-path]");
              if (!row) return;
              if (row.dataset.miniDir === "1") openFilesAt(row.dataset.miniPath);
              else openPathInPane(row.dataset.miniPath);
            };
          } catch (err) {
            treeEl.innerHTML = `<div style="font-size:12px; color:var(--err); padding:6px;">${esc(err.message)}</div>`;
          }
        }

        $("aux-doc-minisb-btn").onclick = () => {
          auxState.miniSidebar = !auxState.miniSidebar;
          $("aux-doc-minisb-btn").classList.toggle("active", auxState.miniSidebar);
          $("aux-mini-sb").hidden = !auxState.miniSidebar;
          saveAuxState();
          if (auxState.miniSidebar) populateMiniSidebar();
        };
        if (auxState.miniSidebar) populateMiniSidebar();

        return $("aux-doc-main");
      }

      // Render Background Tasks stage (also refreshed live by poller!)
      function renderTasksStage() {
        const stage = $("aux-tasks-stage");
        if (!stage) return;
        const running = bgTasks.filter((t) => t.status === "running");
        const killAllBtn = $("aux-tasks-kill-all");
        if (killAllBtn) killAllBtn.hidden = running.length === 0;
        const ru = isRu();
        const subLbl = $("aux-tasks-sub");
        if (subLbl) subLbl.textContent = running.length
          ? `${running.length}/${bgTasks.length}`
          : String(bgTasks.length);

        if (!bgTasks.length) {
          stage.innerHTML = `<div class="ag-ov-empty" style="padding:12px 4px;">${esc(ru ? "Фоновых команд агента в этом чате пока нет." : "No background commands recorded in this chat yet.")}</div>`;
          return;
        }
        stage.innerHTML = `<div class="ag-ov-task-list">` + bgTasks.map((tk) => {
          const isRun = tk.status === "running";
          const title = tk.summary || tk.command || "Command";
          const dur = isRun ? `${tk.elapsed_s ?? 0}s…` : (tk.duration_s != null ? `${tk.duration_s}s` : "");
          return (
            `<button type="button" class="ag-ov-item ag-ov-task-row${isRun ? " is-running" : ""}" data-task-row="${esc(tk.id)}" data-open-task="${esc(tk.id)}">` +
            taskStatusSvg(tk.status) +
            `<span class="ag-ov-item-lbl">${esc(title)}</span>` +
            (isRun
              ? `<span class="ag-ov-task-kill" data-kill-tid="${esc(tk.id)}">${esc(ru ? "Стоп" : "Kill")}</span>`
              : (dur ? `<span style="font-size:11px; color:var(--ink-faint); flex-shrink:0;">${esc(dur)}</span>` : "")) +
            `</button>`
          );
        }).join("") + `</div>`;
      }

      async function renderAuxPane() {
        if (!auxPane || !auxState.open || !auxBody) return;
        setActiveCommentDoc(null);
        hideFileCommentPill();
        closeFileCommentPopover();
        renderAuxTabbar();
        const tid = auxState.activeTab;
        if (["overview", "tasks", "review", "files", "terminal"].includes(tid)) {
          await tabsMod.renderBuiltinTab(tid);
          return;
        }
        await viewersMod.renderDynamicTab(tid);
      }

      function refreshAuxPaneIfOpen() {
        if (auxState.open && ["overview", "review", "tasks", "files"].includes(auxState.activeTab)) renderAuxPane();
      }

      function onFilesMutated(items) {
        const list = Array.isArray(items) ? items : [];
        if (!list.length) return;
        const byNorm = new Map();
        for (const it of list) {
          if (!it || !it.path) continue;
          const np = normFsPath(it.path);
          if (np) byNorm.set(np, it);
        }
        if (!byNorm.size) return;

        let activeAffected = false;
        for (const t of dynTabs) {
          const tp = normFsPath(t.data?.path);
          if (!tp || !byNorm.has(tp)) continue;
          const info = byNorm.get(tp);
          if (t.kind === "diff" && !t.data?.inlineRec) {
            if (info.deleted) {
              t.data.deletedNotice = true;
            } else if (info.diffId) {
              t.data.deletedNotice = false;
              t.data.diffId = info.diffId;
              diffCache.delete(info.diffId);
            } else {
              // File was reverted/restored on disk -> switch to live code view so user sees exact restored file!
              t.kind = "code";
              t.data = { path: t.data.path, viewMode: "source" };
            }
          } else if (t.kind === "code" || t.kind === "html") {
            t.data.deletedNotice = !!info.deleted;
          }
          if (t.id === auxState.activeTab) activeAffected = true;
        }

        if (!auxState.open) return;
        // Never disrupt user while actively typing inside manual Edit textarea!
        if (activeAffected && $("aux-code-ta")) return;
        if (activeAffected || ["overview", "review", "tasks", "files"].includes(auxState.activeTab)) {
          const scrollEl = $("aux-code-stage") || $("aux-diff-stage") || auxBody?.querySelector(".md-doc-stage");
          const prevScroll = scrollEl ? scrollEl.scrollTop : 0;
          Promise.resolve(renderAuxPane()).then(() => {
            if (prevScroll > 0) {
              const nextScrollEl = $("aux-code-stage") || $("aux-diff-stage") || auxBody?.querySelector(".md-doc-stage");
              if (nextScrollEl) nextScrollEl.scrollTop = prevScroll;
            }
          });
        }
      }

      refreshFsRoots().then(() => {
        applyAuxOpen(auxState.open);
      });
      syncProjects();
      syncNavButtons();
      if (window.PolyI18n) {
        window.PolyI18n.onChange(() => {
          renderSidebar();
          updateBreadcrumb();
          if (auxState.open) renderAuxPane();
        });
      }

      return {
        renderSidebar,
        updateBreadcrumb,
        getProjects,
        getProject,
        getProjectForChat,
        openNewProjectModal,
        getProjectSystemNote,
        createActionGroupEl,
        createActionItemEl,
        updateActionItemEl,
        appendActionStreamChunk,
        markActionStreamReady,
        clearActionStreamState,
        summarizeActionGroup,
        createChangesBarEl,
        renderMinimap,
        enhanceFileLinks,
        openPathInPane,
        openTaskTab,
        refreshAuxPaneIfOpen,
        onFilesMutated,
        openInlineDiffTab,
        pollBgTasks,
        onActiveChatChanged,
        openAuxTab,
        openDiffTab,
        openCodeTab,
        openImageTab,
      };
    },
  };
})();
