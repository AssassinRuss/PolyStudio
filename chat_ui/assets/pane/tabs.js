/* PolyStudio Pane – Built-in right-pane tabs (Overview, Tasks, Review, Files & Terminal) */
(() => {
  "use strict";

  window.AgPaneTabs = {
    create(deps) {
      const H = window.AgPaneHelpers;
      const {
        t, isRu, esc, baseName, svgIcon, fileSvgKind,
        isAbsWinPath, taskStatusSvg, renderDiffTableHtml,
      } = H;
      const {
        $, ctx, auxState, auxBody, saveAuxState,
        getBgTasks, getProjectForChat, openPathInPane,
        refreshFsRoots, getDefaultDirForChat, hideTaskTooltip,
        bindTaskRowHovers, pollBgTasks, killBgTask, openTaskTab,
        openAuxTab, openDiffTab, openImageTab, collectChatOverview,
        fetchDiffRecord, revealInExplorer, openInDefaultApp,
        renderTasksStage, renderAuxPane,
      } = deps;

      let termLog = [];
      let termHist = [];
      let termHistIdx = -1;
      let termCwd = "";
      let termChatId = "";
      let termRunning = false;
      let fsExpanded = new Set();
      let fsChildrenCache = new Map();
      let fsFilterText = "";

      function syncTerminalForChat(cid, defDir) {
        if (cid !== termChatId) {
          termChatId = cid;
          termCwd = isAbsWinPath(defDir) ? defDir : "";
        }
      }
      function ensureTerminalCwd(resolved) {
        if (!isAbsWinPath(termCwd)) termCwd = resolved;
      }

      async function renderBuiltinTab(tid) {
        const bgTasks = getBgTasks();

        /* ---------- 1. OVERVIEW (Antigravity compact layout with inline Background Tasks list) ---------- */
        if (tid === "overview") {
          hideTaskTooltip();
          const { changedFiles, chatFiles, visionItems } = collectChatOverview();
          const c = ctx.getActiveChat();
          const proj = getProjectForChat(c);
          const runningTasks = bgTasks.filter((t) => t.status === "running");
          const ru = isRu();

          const wrap = document.createElement("div");
          wrap.className = "ag-ov-wrap";
          wrap.innerHTML =
            `<div class="ag-ov-card">` +
            `<div class="ag-ov-head"><span>${esc(t("aux.overview"))}</span></div>` +
            `<button type="button" class="ag-ov-item" data-jump-tab="review">${svgIcon("review", 15)}<span class="ag-ov-item-lbl">${esc(t("aux.review"))}</span>${changedFiles.length ? `<span class="ag-ov-pill">${changedFiles.length}</span>` : ""}</button>` +
            `<button type="button" class="ag-ov-item" data-jump-tab="files">${svgIcon("files", 15)}<span class="ag-ov-item-lbl">${esc(t("aux.files"))}</span><span style="font-size:11px; color:var(--ink-faint);">${esc(proj ? proj.name : (c ? t("aux.chatFolder") : "Home"))}</span></button>` +
            `<button type="button" class="ag-ov-item" data-jump-tab="terminal">${svgIcon("terminal", 15)}<span class="ag-ov-item-lbl">${esc(t("aux.terminal"))}</span><span style="font-size:11px; color:var(--ink-faint);">PS</span></button>` +
            `</div>` +

            `<div class="ag-ov-sec">` +
            `<div class="ag-ov-sec-head">` +
            `<span>${esc(t("aux.tasks"))}</span>` +
            `<span class="ag-ov-pill${runningTasks.length ? " is-live" : ""}">${bgTasks.length}</span>` +
            `<span class="spacer"></span>` +
            (runningTasks.length ? `<button type="button" class="btn btn-danger" id="ov-kill-all" style="padding:1px 7px; font-size:11px; border-radius:6px;">${esc(t("aux.killAll"))}</button>` : "") +
            (bgTasks.length && !runningTasks.length ? `<button type="button" class="ag-ov-mini-btn" id="ov-clear-tasks" title="${esc(t("aux.clearDone"))}">${esc(ru ? "Очистить" : "Clear")}</button>` : "") +
            `</div>` +
            (bgTasks.length ? (
              `<div class="ag-ov-task-list">` +
              bgTasks.slice(0, 30).map((tk) => {
                const isRun = tk.status === "running";
                const title = tk.summary || tk.command || "Command";
                return (
                  `<button type="button" class="ag-ov-item ag-ov-task-row${isRun ? " is-running" : ""}" data-task-row="${esc(tk.id)}" data-open-task="${esc(tk.id)}">` +
                  taskStatusSvg(tk.status) +
                  `<span class="ag-ov-item-lbl">${esc(title)}</span>` +
                  (isRun ? `<span class="ag-ov-task-kill" data-ov-kill="${esc(tk.id)}" title="${esc(ru ? "Остановить" : "Kill")}">${esc(ru ? "Стоп" : "Kill")}</span>` : "") +
                  `</button>`
                );
              }).join("") +
              `</div>`
            ) : `<div class="ag-ov-empty">${esc(ru ? "Фоновых команд агента в этом чате пока нет" : "No background commands in this chat yet")}</div>`) +
            `</div>` +

            `<div class="ag-ov-sec">` +
            `<div class="ag-ov-sec-head"><span>${esc(t("aux.changedFiles"))}</span><span class="ag-ov-pill">${changedFiles.length}</span></div>` +
            (changedFiles.length ? changedFiles.map((f) =>
              `<button type="button" class="ag-ov-item" data-ov-diff="${esc(f.diffId)}" data-ov-path="${esc(f.path)}" title="${esc(f.path)}">` +
              svgIcon(fileSvgKind(f.path), 14) +
              `<span class="ag-ov-item-lbl">${esc(f.name)}</span>` +
              `<span class="ag-diff-add" style="font-size:11px;">+${f.added}</span><span class="ag-diff-del" style="font-size:11px;">-${f.removed}</span>` +
              `</button>`
            ).join("") : `<div class="ag-ov-empty">${esc(t("aux.noChangedFiles"))}</div>`) +
            `</div>` +

            `<div class="ag-ov-sec">` +
            `<div class="ag-ov-sec-head"><span>${esc(t("aux.filesArtifacts"))}</span><span class="ag-ov-pill">${chatFiles.length}</span></div>` +
            (chatFiles.length ? chatFiles.slice(0, 12).map((f) =>
              `<button type="button" class="ag-ov-item" data-ov-open="${esc(f.path)}" title="${esc(f.path)}">` +
              svgIcon(fileSvgKind(f.path), 14) +
              `<span class="ag-ov-item-lbl">${esc(f.name)}</span>` +
              (f.size_fmt ? `<span style="font-size:11px; color:var(--ink-faint);">${esc(f.size_fmt)}</span>` : "") +
              `</button>`
            ).join("") : `<div class="ag-ov-empty">${esc(t("aux.noFilesYet"))}</div>`) +
            `</div>` +

            (visionItems.length ? (
              `<div class="ag-ov-sec">` +
              `<div class="ag-ov-sec-head"><span>${esc(t("aux.visionShots"))}</span><span class="ag-ov-pill">${visionItems.length}</span></div>` +
              `<div class="aux-vision-grid">${visionItems.slice().reverse().map((v, k) =>
                `<div class="aux-vision-card" data-vis-idx="${visionItems.length - 1 - k}">` +
                `<img src="${esc(v.src)}" alt="${esc(v.label)}">` +
                `<div class="aux-vision-cap" title="${esc(v.label)}">${esc(v.label)}</div></div>`
              ).join("")}</div></div>`
            ) : "");

          bindTaskRowHovers(wrap);
          wrap.addEventListener("click", async (e) => {
            if (e.target.closest("#ov-kill-all")) { killBgTask(null, true); return; }
            if (e.target.closest("#ov-clear-tasks")) {
              const cid = ctx.getActiveChat()?.id || "";
              await fetch("/local-tasks/clear", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ chat_id: cid }),
              }).catch(() => {});
              await pollBgTasks();
              renderAuxPane();
              return;
            }
            const kb = e.target.closest("[data-ov-kill]");
            if (kb) { e.stopPropagation(); killBgTask(kb.dataset.ovKill, false); return; }
            const ot = e.target.closest("[data-open-task]");
            if (ot) { openTaskTab(ot.dataset.openTask); return; }
            const jt = e.target.closest("[data-jump-tab]");
            if (jt) { openAuxTab(jt.dataset.jumpTab); return; }
            const df = e.target.closest("[data-ov-path]");
            if (df) {
              if (df.dataset.ovDiff) openDiffTab(df.dataset.ovDiff, df.dataset.ovPath);
              else openPathInPane(df.dataset.ovPath);
              return;
            }
            const op = e.target.closest("[data-ov-open]");
            if (op) { openPathInPane(op.dataset.ovOpen); return; }
            const vc = e.target.closest("[data-vis-idx]");
            if (vc) {
              const item = visionItems[Number(vc.dataset.visIdx)];
              if (item) openImageTab(item.src, item.label, item.path, item.htmlPath);
            }
          });
          auxBody.innerHTML = "";
          auxBody.appendChild(wrap);
          return;
        }

        /* ---------- 2. BACKGROUND TASKS MANAGER ---------- */
        if (tid === "tasks") {
          auxBody.innerHTML =
            `<div class="aux-doc-bar">` +
            `<div class="aux-crumbs"><span class="aux-crumb-cur">${svgIcon("tasks", 14)}<span>${esc(t("aux.tasks"))}</span></span><span id="aux-tasks-sub" style="font-size:11.5px; color:var(--ink-faint); margin-left:6px;"></span></div>` +
            `<div class="aux-doc-actions">` +
            `<button type="button" class="btn btn-danger" id="aux-tasks-kill-all" style="padding:3px 9px; font-size:11.5px; border-radius:7px;" hidden>${esc(t("aux.killAll"))}</button>` +
            `<button type="button" class="btn btn-ghost" id="aux-tasks-clear" style="padding:3px 8px; font-size:11.5px;">${esc(t("aux.clearDone"))}</button>` +
            `<button type="button" class="ag-icon-btn" id="aux-tasks-ref" title="${esc(t("mcp.refresh"))}">${svgIcon("refresh", 14)}</button>` +
            `</div></div>` +
            `<div class="aux-scroll" id="aux-tasks-stage"></div>`;

          $("aux-tasks-kill-all").onclick = () => killBgTask(null, true);
          $("aux-tasks-ref").onclick = () => pollBgTasks().then(() => renderTasksStage());
          $("aux-tasks-clear").onclick = async () => {
            const cid = ctx.getActiveChat()?.id || "";
            await fetch("/local-tasks/clear", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ chat_id: cid }),
            }).catch(() => {});
            await pollBgTasks();
            renderTasksStage();
          };
          const stageEl = $("aux-tasks-stage");
          bindTaskRowHovers(stageEl);
          stageEl.addEventListener("click", (e) => {
            const kb = e.target.closest("[data-kill-tid]");
            if (kb) { e.stopPropagation(); killBgTask(kb.dataset.killTid, false); return; }
            const ot = e.target.closest("[data-open-task]");
            if (ot) openTaskTab(ot.dataset.openTask);
          });
          await pollBgTasks();
          renderTasksStage();
          return;
        }

        /* ---------- 3. REVIEW CHANGES ---------- */
        if (tid === "review") {
          const ru = isRu();
          const { changedFiles } = collectChatOverview();
          const totAdd = changedFiles.reduce((a, f) => a + f.added, 0);
          const totDel = changedFiles.reduce((a, f) => a + f.removed, 0);
          const cntTxt = ru
            ? `${changedFiles.length} ${pluralRu(changedFiles.length, "файл", "файла", "файлов")}`
            : `${changedFiles.length} file${changedFiles.length === 1 ? "" : "s"}`;
          auxBody.innerHTML =
            `<div class="aux-doc-bar">` +
            `<div class="aux-crumbs"><span class="aux-crumb-cur">${svgIcon("review", 14)}<span>${esc(t("aux.review"))}</span></span>` +
            `<span style="margin-left:6px; font-size:12px;">${esc(cntTxt)}</span>` +
            `<span class="ag-diff-add" style="margin-left:4px;">+${totAdd}</span><span class="ag-diff-del" style="margin-left:3px;">-${totDel}</span></div>` +
            `<div class="aux-doc-actions"><button type="button" class="ag-icon-btn" id="aux-rev-ref" title="${esc(t("mcp.refresh"))}">${svgIcon("refresh", 14)}</button></div>` +
            `</div><div class="aux-scroll" id="aux-review-stage"></div>`;
          $("aux-rev-ref").onclick = () => renderAuxPane();
          const stage = $("aux-review-stage");
          if (!changedFiles.length) {
            stage.innerHTML = `<div class="ag-ov-empty" style="padding:12px 4px;">${ru ? "В этом чате пока нет изменённых файлов. Правки через <code>edit_file</code> и <code>write_file</code> появятся здесь с diff." : "No file edits recorded in this conversation yet. Edits made via <code>edit_file</code> or <code>write_file</code> appear here with unified diffs."}</div>`;
            return;
          }
          for (const f of changedFiles) {
            const card = document.createElement("div");
            card.className = "diff-file-card";
            card.innerHTML =
              `<div class="diff-file-head">` +
              svgIcon(fileSvgKind(f.path), 14) +
              `<span class="fs-name" title="${esc(f.path)}">${esc(f.name)}</span>` +
              `<span class="ag-diff-add">+${f.added}</span><span class="ag-diff-del">-${f.removed}</span>` +
              `<button type="button" class="btn btn-ghost" data-rev-full="${esc(f.path)}" style="padding:2px 8px; font-size:11.5px;">${esc(ru ? "Открыть" : "Open")}</button>` +
              `</div><div class="diff-file-body" style="overflow-x:auto;"><div style="padding:10px; color:var(--ink-faint); font-size:12px;">${esc(ru ? "Загрузка diff…" : "Loading diff…")}</div></div>`;
            stage.appendChild(card);
            const bodyEl = card.querySelector(".diff-file-body");
            if (f.diffId) {
              fetchDiffRecord(f.diffId).then((rec) => {
                if (rec) bodyEl.innerHTML = renderDiffTableHtml(rec);
                else bodyEl.innerHTML = `<div style="padding:10px; color:var(--ink-faint); font-size:12px;">Diff snapshot expired — click Open to inspect current file.</div>`;
              });
            } else {
              bodyEl.innerHTML = `<div style="padding:10px; color:var(--ink-faint); font-size:12px;">Click Open to inspect ${esc(f.name)}.</div>`;
            }
          }
          stage.addEventListener("click", (e) => {
            const ff = e.target.closest("[data-rev-full]");
            if (ff) { e.stopPropagation(); openPathInPane(ff.dataset.revFull); }
          });
          return;
        }

        /* ---------- 4. GRAPHICAL FILE EXPLORER (Tree View, Context-Scoped!) ---------- */
        if (tid === "files") {
          const roots = await refreshFsRoots();
          const c = ctx.getActiveChat();
          const defDir = getDefaultDirForChat(c);
          // Validate current fsPath — if empty or pointing to a deleted project, snap to active chat's real root!
          const quickPaths = (roots.quick || []).map((q) => q.path.toLowerCase());
          const curLow = (auxState.fsPath || "").toLowerCase();
          const isInsideKnownRoot = isAbsWinPath(auxState.fsPath) && curLow && (
            quickPaths.some((qp) => curLow === qp || curLow.startsWith(qp + "\\")) ||
            (roots.home && curLow.startsWith(roots.home.toLowerCase()))
          );
          if (!isAbsWinPath(auxState.fsPath) || !isInsideKnownRoot) {
            auxState.fsPath = defDir || roots.chat_dir || roots.home || "";
          }

          const ru = isRu();
          auxBody.innerHTML =
            `<div class="aux-files-bar">` +
            `<select class="soft-select" id="aux-fs-root" style="max-inline-size:165px; font-size:12px; padding:4px 8px;"></select>` +
            `<button type="button" class="ag-icon-btn" id="aux-fs-up" title="${esc(ru ? "На уровень выше" : "Up one folder")}"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><polyline points="18 15 12 9 6 15"/></svg></button>` +
            `<div class="aux-crumbs" id="aux-fs-crumbs"></div>` +
            `<button type="button" class="ag-icon-btn" id="aux-fs-mkdir" title="${esc(ru ? "Новая папка" : "New folder")}">${svgIcon("plus", 14)}</button>` +
            `<button type="button" class="ag-icon-btn" id="aux-fs-reveal" title="${esc(ru ? "Показать в Проводнике" : "Show in File Explorer")}">${svgIcon("external", 14)}</button>` +
            `<button type="button" class="ag-icon-btn" id="aux-fs-ref" title="${esc(t("mcp.refresh"))}">${svgIcon("refresh", 14)}</button>` +
            `</div>` +
            `<div class="aux-files-filter-wrap">` +
            `${svgIcon("search", 13)}` +
            `<input type="search" class="aux-files-filter" id="aux-fs-filter" placeholder="${esc(ru ? "Фильтр файлов в текущей папке…" : "Filter files in current folder…")}" value="${esc(fsFilterText)}">` +
            `</div>` +
            `<div class="fs-tree" id="aux-fs-tree"><div style="color:var(--ink-faint); font-size:12px; padding:10px;">${esc(ru ? "Загрузка…" : "Loading…")}</div></div>`;

          const rootSel = $("aux-fs-root");
          const quickOpts = roots.quick || [];
          rootSel.innerHTML = quickOpts.map((q) => {
            const sel = auxState.fsPath.toLowerCase() === q.path.toLowerCase() || auxState.fsPath.toLowerCase().startsWith(q.path.toLowerCase() + "\\");
            return `<option value="${esc(q.path)}"${sel ? " selected" : ""}>${esc(q.label)}</option>`;
          }).join("");
          rootSel.onchange = () => {
            auxState.fsPath = rootSel.value;
            fsExpanded.clear();
            fsChildrenCache.clear();
            saveAuxState();
            renderAuxPane();
          };
          $("aux-fs-ref").onclick = () => { fsChildrenCache.clear(); renderAuxPane(); };
          $("aux-fs-reveal").onclick = () => revealInExplorer(auxState.fsPath);
          $("aux-fs-mkdir").onclick = async () => {
            const name = window.prompt("New folder name:");
            if (!name || !name.trim()) return;
            try {
              const r = await fetch("/local-fs/mkdir", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ parent: auxState.fsPath, name: name.trim() }),
              });
              const j = await r.json();
              if (!r.ok || !j.ok) throw new Error(j.error || "Failed");
              fsChildrenCache.clear();
              renderAuxPane();
            } catch (err) { ctx.toast(err.message, "err"); }
          };

          async function fetchDirEntries(dirPath) {
            const key = dirPath.toLowerCase();
            if (fsChildrenCache.has(key)) return fsChildrenCache.get(key);
            const r = await fetch(`/local-fs/list?path=${encodeURIComponent(dirPath)}`, { cache: "no-store" });
            const j = await r.json();
            if (!r.ok || !j.ok) throw new Error(j.error || "Failed to list directory");
            fsChildrenCache.set(key, j);
            return j;
          }

          function renderCrumbs(fullPath) {
            const el = $("aux-fs-crumbs");
            if (!el) return;
            const norm = String(fullPath || "").replace(/\\/g, "/");
            const segs = norm.split("/").filter(Boolean);
            const tail = segs.slice(-3);
            const prefixCount = segs.length - tail.length;
            el.innerHTML = (prefixCount > 0 ? `<span class="aux-crumb-sep">…</span>` : "") + tail.map((seg, idx) => {
              const fullSegPath = segs.slice(0, prefixCount + idx + 1).join("\\") + (prefixCount + idx === 0 ? "\\" : "");
              const isLast = idx === tail.length - 1;
              return `${idx > 0 || prefixCount > 0 ? `<span class="aux-crumb-sep">›</span>` : ""}` +
                (isLast
                  ? `<span class="aux-crumb-cur" title="${esc(fullPath)}">${esc(seg)}</span>`
                  : `<button type="button" class="aux-crumb-btn" data-crumb-dir="${esc(fullSegPath)}" title="${esc(fullSegPath)}">${esc(seg)}</button>`);
            }).join("");
            el.onclick = (ev) => {
              const b = ev.target.closest("[data-crumb-dir]");
              if (b) { auxState.fsPath = b.dataset.crumbDir; fsExpanded.clear(); saveAuxState(); renderAuxPane(); }
            };
          }

          function renderTreeNodesHtml(entries, depth = 0) {
            const fq = fsFilterText.trim().toLowerCase();
            const list = fq && depth === 0 ? entries.filter((e) => e.name.toLowerCase().includes(fq)) : entries;
            let html = "";
            for (const en of list) {
              const isOpen = en.is_dir && fsExpanded.has(en.path.toLowerCase());
              const pad = 8 + depth * 16;
              html +=
                `<div class="fs-row" style="padding-left:${pad}px;" data-fs-path="${esc(en.path)}" data-fs-dir="${en.is_dir ? "1" : "0"}" data-fs-name="${esc(en.name)}" title="${esc(en.path)}">` +
                `<span class="fs-chev${en.is_dir ? (isOpen ? " is-open" : "") : " is-leaf"}" data-fs-toggle="${esc(en.path)}">${svgIcon("chev", 12)}</span>` +
                `<span class="fs-ico">${svgIcon(fileSvgKind(en.name, en.is_dir, isOpen), 15)}</span>` +
                `<span class="fs-name">${esc(en.name)}</span>` +
                (!en.is_dir && en.size_fmt ? `<span class="fs-meta">${esc(en.size_fmt)}</span>` : "") +
                `<span class="fs-acts">` +
                (!en.is_dir ? `<button type="button" class="fs-act-btn" data-fs-attach="${esc(en.path)}" data-fs-aname="${esc(en.name)}" title="Attach to chat">${svgIcon("plus", 13)}</button>` : "") +
                `<button type="button" class="fs-act-btn" data-fs-rev="${esc(en.path)}" title="Show in File Explorer">${svgIcon("files", 13)}</button>` +
                (!en.is_dir ? `<button type="button" class="fs-act-btn" data-fs-ext="${esc(en.path)}" title="Open in Default App">${svgIcon("external", 13)}</button>` : "") +
                `</span></div>`;
              if (isOpen) {
                const sub = fsChildrenCache.get(en.path.toLowerCase());
                if (sub && Array.isArray(sub.entries)) {
                  html += sub.entries.length
                    ? renderTreeNodesHtml(sub.entries, depth + 1)
                    : `<div style="padding:3px 8px 3px ${pad + 24}px; font-size:11.5px; color:var(--ink-faint);">Empty folder</div>`;
                }
              }
            }
            return html;
          }

          try {
            const rootData = await fetchDirEntries(auxState.fsPath);
            auxState.fsPath = rootData.path;
            renderCrumbs(rootData.path);
            $("aux-fs-up").disabled = !rootData.parent;
            $("aux-fs-up").onclick = () => { if (rootData.parent) { auxState.fsPath = rootData.parent; fsExpanded.clear(); saveAuxState(); renderAuxPane(); } };

            const treeEl = $("aux-fs-tree");
            const paintTree = () => {
              treeEl.innerHTML = renderTreeNodesHtml(rootData.entries || [], 0) ||
                `<div class="ag-ov-empty" style="padding:12px;">${fsFilterText ? "No matching files." : "Empty folder."}</div>`;
            };
            paintTree();

            $("aux-fs-filter").oninput = (ev) => { fsFilterText = ev.target.value || ""; paintTree(); };
            treeEl.onclick = async (ev) => {
              const att = ev.target.closest("[data-fs-attach]");
              if (att) { ev.stopPropagation(); ctx.attachLocalFile(att.dataset.fsAttach, att.dataset.fsAname); return; }
              const rev = ev.target.closest("[data-fs-rev]");
              if (rev) { ev.stopPropagation(); revealInExplorer(rev.dataset.fsRev); return; }
              const ext = ev.target.closest("[data-fs-ext]");
              if (ext) { ev.stopPropagation(); openInDefaultApp(ext.dataset.fsExt); return; }
              const row = ev.target.closest("[data-fs-path]");
              if (!row) return;
              const p = row.dataset.fsPath;
              if (row.dataset.fsDir === "1") {
                const k = p.toLowerCase();
                if (fsExpanded.has(k)) {
                  fsExpanded.delete(k);
                  paintTree();
                } else {
                  try {
                    await fetchDirEntries(p);
                    fsExpanded.add(k);
                    paintTree();
                  } catch (err) { ctx.toast(err.message, "err"); }
                }
              } else {
                openPathInPane(p);
              }
            };
            treeEl.ondblclick = (ev) => {
              const row = ev.target.closest("[data-fs-path]");
              if (row && row.dataset.fsDir === "1") {
                auxState.fsPath = row.dataset.fsPath;
                fsExpanded.clear();
                saveAuxState();
                renderAuxPane();
              }
            };
          } catch (err) {
            $("aux-fs-tree").innerHTML = `<div style="color:var(--err); font-size:12.5px; padding:12px;">${esc(err.message)}</div>`;
          }
          return;
        }

        /* ---------- 5. INTERACTIVE TERMINAL (Antigravity PowerShell style, context-scoped!) ---------- */
        if (tid === "terminal") {
          const roots = await refreshFsRoots();
          const c = ctx.getActiveChat();
          if (!isAbsWinPath(termCwd) || termChatId !== (c?.id || "")) {
            termChatId = c?.id || "";
            termCwd = getDefaultDirForChat(c) || roots.chat_dir || roots.home || "";
          }
          const quickOpts = roots.quick || [];

          auxBody.innerHTML =
            `<div class="aux-doc-bar">` +
            `<div class="aux-crumbs"><span class="aux-crumb-cur" title="Windows PowerShell 5.1 (${esc(termCwd)})">${svgIcon("terminal", 14)}<span>PowerShell 5.1</span></span></div>` +
            `<div class="aux-doc-actions">` +
            `<select class="soft-select" id="aux-term-dir" style="max-inline-size:128px; font-size:11.5px; padding:2px 6px;" title="${esc(isRu() ? "Перейти в папку" : "Jump terminal folder")}"></select>` +
            `<button type="button" class="ag-icon-btn" id="aux-term-clear" title="${esc(isRu() ? "Очистить терминал (Ctrl+L)" : "Clear terminal (Ctrl+L)")}">${svgIcon("refresh", 14)}</button>` +
            `</div></div>` +
            `<div class="ag-term-canvas" id="ag-term-canvas"></div>`;

          const dirSel = $("aux-term-dir");
          dirSel.innerHTML = `<option value="">${esc(isRu() ? "папка…" : "cd to…")}</option>` + quickOpts.map((q) =>
            `<option value="${esc(q.path)}">${esc(q.label)}</option>`
          ).join("");
          dirSel.onchange = () => {
            if (dirSel.value) {
              termCwd = dirSel.value;
              dirSel.value = "";
              paintTerminal();
            }
          };

          const canvas = $("ag-term-canvas");
          const paintTerminal = () => {
            const historyHtml = termLog.map((en) =>
              `<div class="ag-term-block">` +
              `<div class="ag-term-cmdline"><span class="ag-term-ps">PS ${esc(en.cwd)}&gt;</span> ${esc(en.cmd)}</div>` +
              (en.running
                ? `<div class="ag-term-out" style="color:var(--accent); display:flex; align-items:center; gap:8px;"><span class="ag-spin"></span><span>Running…</span><button type="button" class="btn btn-danger" id="term-inline-kill" style="padding:1px 7px; font-size:11px; border-radius:6px;">Kill</button></div>`
                : `${en.stdout ? `<div class="ag-term-out">${esc(en.stdout)}</div>` : ""}${en.stderr ? `<div class="ag-term-err">${esc(en.stderr)}</div>` : ""}`) +
              `</div>`
            ).join("");

            canvas.innerHTML =
              `<div class="ag-term-banner">Windows PowerShell 5.1 (PolyStudio CPython 3.12 on PATH)\nType any command — \`cd\` persists across commands, \`cls\` clears.</div>` +
              historyHtml +
              (termRunning ? "" :
                `<div class="ag-term-prompt-row">` +
                `<span class="ag-term-ps">PS ${esc(termCwd)}&gt;</span>` +
                `<input type="text" class="ag-term-live-input" id="ag-term-live-input" autocomplete="off" spellcheck="false" aria-label="PowerShell command">` +
                `</div>`);

            const killBtn = $("term-inline-kill");
            if (killBtn) killBtn.onclick = () => killBgTask(null, false, true);

            const liveInp = $("ag-term-live-input");
            if (liveInp) {
              liveInp.addEventListener("keydown", async (ke) => {
                if ((ke.ctrlKey || ke.metaKey) && ke.key.toLowerCase() === "l") {
                  ke.preventDefault(); termLog = []; paintTerminal(); return;
                }
                if (ke.key === "ArrowUp" && termHist.length) {
                  ke.preventDefault();
                  termHistIdx = termHistIdx < 0 ? termHist.length - 1 : Math.max(0, termHistIdx - 1);
                  liveInp.value = termHist[termHistIdx] || "";
                  return;
                }
                if (ke.key === "ArrowDown" && termHistIdx >= 0) {
                  ke.preventDefault();
                  termHistIdx++;
                  liveInp.value = termHistIdx < termHist.length ? termHist[termHistIdx] : "";
                  if (termHistIdx >= termHist.length) termHistIdx = -1;
                  return;
                }
                if (ke.key === "Enter") {
                  ke.preventDefault();
                  const cmd = liveInp.value.trim();
                  if (!cmd) {
                    termLog.push({ cwd: termCwd, cmd: "", stdout: "", stderr: "", ok: true });
                    paintTerminal();
                    return;
                  }
                  if (/^(cls|clear)$/i.test(cmd)) {
                    termLog = [];
                    paintTerminal();
                    return;
                  }
                  termHist.push(cmd);
                  termHistIdx = -1;
                  const entry = { cwd: termCwd, cmd, stdout: "", stderr: "", ok: true, running: true };
                  termLog.push(entry);
                  termRunning = true;
                  paintTerminal();
                  try {
                    const r = await fetch("/local-terminal", {
                      method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ command: cmd, cwd: termCwd, chat_id: c?.id || "", timeout_sec: 45 }),
                    });
                    const j = await r.json();
                    entry.running = false;
                    entry.ok = !!j.ok;
                    entry.stdout = j.stdout || "";
                    entry.stderr = j.stderr || (j.ok ? "" : (j.error || ""));
                    if (j.cwd) termCwd = j.cwd;
                  } catch (err) {
                    entry.running = false;
                    entry.ok = false;
                    entry.stderr = err.message;
                  } finally {
                    termRunning = false;
                    paintTerminal();
                  }
                }
              });
              liveInp.focus();
            }
            canvas.scrollTop = canvas.scrollHeight;
          };

          canvas.addEventListener("click", () => {
            if (window.getSelection()?.toString()) return;
            $("ag-term-live-input")?.focus();
          });
          $("aux-term-clear").onclick = () => { termLog = []; paintTerminal(); };
          paintTerminal();
          return;
        }
        return false;
      }

      return {
        renderBuiltinTab,
        syncTerminalForChat,
        ensureTerminalCwd,
      };
    },
  };
})();
