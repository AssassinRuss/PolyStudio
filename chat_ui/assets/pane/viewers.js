/* PolyStudio Pane – Dynamic document, code, diff, PDF, HTML, task & media viewers */
(() => {
  "use strict";

  window.AgPaneViewers = {
    create(deps) {
      const H = window.AgPaneHelpers;
      const {
        t, isRu, esc, baseName, extOf, svgIcon, fileSvgKind,
        taskStatusSvg, renderDiffTableHtml, highlightCodeLine,
      } = H;
      const {
        $, ctx, auxBody, getDynTabs, getBgTasks,
        enhanceFileLinks, openPathInPane, hideTaskTooltip,
        bindTaskRowHovers, killBgTask, openTaskTab, openImageTab,
        fetchDiffRecord, revealInExplorer, openInDefaultApp,
        downloadFilePath, downloadUrl,
        buildDocShell, setActiveCommentDoc, hideFileCommentPill,
        closeFileCommentPopover, renderAuxPane,
      } = deps;

      async function renderDynamicTab(tid) {
        const dynTabs = getDynTabs();
        const bgTasks = getBgTasks();

        /* ---------- 6. DYNAMIC DOCUMENT & MEDIA VIEWERS ---------- */
        const tab = dynTabs.find((t) => t.id === tid);
        if (!tab) return;

        // 6.0 BACKGROUND TASK OUTPUT (Antigravity editor-style output + right task sidebar)
        if (tab.kind === "task") {
          hideTaskTooltip();
          const ru = isRu();
          const tk = bgTasks.find((x) => x.id === tab.data.taskId) || null;
          if (!tk) {
            auxBody.innerHTML = `<div style="padding:16px; color:var(--ink-faint); font-size:13px;">${esc(ru ? "Задача не найдена или была очищена." : "Task not found or cleared.")}</div>`;
            return;
          }
          const isRun = tk.status === "running";
          const stKey = isRun ? "running" : (tk.status || "done");
          const dur = isRun ? `${tk.elapsed_s ?? 0}s…` : (tk.duration_s != null ? `${tk.duration_s}s` : "");
          const stLbl = ru
            ? ({ running: "Выполняется…", done: "Готово", killed: "Остановлено", error: "Ошибка", timeout: "Таймаут" }[stKey] || stKey)
            : ({ running: "Running…", done: "Done", killed: "Killed", error: "Error", timeout: "Timed out" }[stKey] || stKey);
          const outText = String(tk.output || "");
          const lines = outText ? outText.split(/\r?\n/) : [];
          const rowsHtml = lines.length
            ? lines.map((ln, idx) => `<tr class="code-view-row"><td class="diff-ln">${idx + 1}</td><td>${esc(ln) || " "}</td></tr>`).join("")
            : "";

          const sideHtml = bgTasks.map((item) => {
            const active = item.id === tk.id;
            const title = item.summary || item.command || "Command";
            return (
              `<button type="button" class="ag-ov-item ag-ov-task-row${active ? " is-active" : ""}${item.status === "running" ? " is-running" : ""}" data-task-row="${esc(item.id)}" data-switch-task="${esc(item.id)}">` +
              taskStatusSvg(item.status) +
              `<span class="ag-ov-item-lbl">${esc(title)}</span>` +
              `</button>`
            );
          }).join("");

          auxBody.innerHTML =
            `<div class="aux-doc-bar">` +
            `<div class="aux-crumbs"><span class="aux-crumb-cur">${esc(ru ? "Вывод фоновой задачи" : "Background Task Output")}</span></div>` +
            `<div class="aux-doc-actions">` +
            `<span class="ag-task-status-pill is-${esc(stKey)}">${esc(stLbl)}${dur ? ` · ${esc(dur)}` : ""}${tk.exit_code != null && tk.exit_code !== 0 ? ` (exit ${tk.exit_code})` : ""}</span>` +
            (isRun ? `<button type="button" class="btn btn-danger" id="task-view-kill" style="padding:2px 9px; font-size:11.5px; border-radius:6px;">${esc(ru ? "Стоп" : "Kill")}</button>` : "") +
            `<button type="button" class="ag-icon-btn" id="task-view-copy-out" title="${esc(ru ? "Копировать вывод" : "Copy output")}">${svgIcon("copy", 14)}</button>` +
            `</div></div>` +
            `<div class="ag-task-split">` +
            `<div class="ag-task-main">` +
            `<div class="ag-task-cmd-box">` +
            `<div class="ag-task-cmd-code">${esc(tk.command || "")}</div>` +
            `<button type="button" class="ag-icon-btn ag-task-cmd-copy" id="task-view-copy-cmd" title="${esc(ru ? "Копировать команду" : "Copy command")}">${svgIcon("copy", 14)}</button>` +
            `</div>` +
            (tk.cwd ? `<div class="ag-task-cwd-line"><span>cwd:</span> ${esc(tk.cwd)}</div>` : "") +
            `<div class="ag-task-out-scroll">` +
            (rowsHtml
              ? `<table class="code-view-table is-wrap"><tbody>${rowsHtml}</tbody></table>`
              : `<div class="ag-ov-empty" style="padding:14px;">${esc(isRun ? (ru ? "Ожидание вывода…" : "Waiting for output…") : (ru ? "(нет вывода)" : "(no output)"))}</div>`) +
            `</div></div>` +
            `<aside class="ag-task-side">` +
            `<div class="ag-task-side-head"><span>${esc(t("aux.tasks"))}</span><span class="ag-ov-pill">${bgTasks.length}</span></div>` +
            `<div class="ag-task-side-list" id="ag-task-side-list">${sideHtml}</div>` +
            `</aside></div>`;

          if ($("task-view-kill")) $("task-view-kill").onclick = () => killBgTask(tk.id, false);
          if ($("task-view-copy-cmd")) {
            $("task-view-copy-cmd").onclick = () => {
              navigator.clipboard?.writeText(tk.command || "").then(() => ctx.toast(ru ? "Команда скопирована" : "Command copied", "ok")).catch(() => {});
            };
          }
          if ($("task-view-copy-out")) {
            $("task-view-copy-out").onclick = () => {
              navigator.clipboard?.writeText(outText).then(() => ctx.toast(ru ? "Вывод скопирован" : "Output copied", "ok")).catch(() => {});
            };
          }
          const sideList = $("ag-task-side-list");
          if (sideList) {
            bindTaskRowHovers(sideList);
            sideList.addEventListener("click", (e) => {
              const btn = e.target.closest("[data-switch-task]");
              if (btn) openTaskTab(btn.dataset.switchTask);
            });
          }
          return;
        }

        // 6a. DIFF TAB
        if (tab.kind === "diff") {
          const main = buildDocShell({
            path: tab.data.path || "",
            title: tab.title,
            iconKind: "review",
            modeControlsHtml: `<button type="button" class="btn btn-ghost" id="aux-open-full" style="padding:2px 8px; font-size:11.5px;">Open File</button>`,
          });
          $("aux-open-full").onclick = () => { if (tab.data.path) openPathInPane(tab.data.path); };
          if (tab.data.deletedNotice) {
            main.innerHTML = `<div style="padding:16px; color:var(--ink-muted); font-size:13px;">${esc(isRu() ? "Файл был удалён (откат изменений)." : "File was deleted (changes reverted).")}</div>`;
            return;
          }
          main.innerHTML = `<div class="aux-scroll" id="aux-diff-stage" style="padding:0;"><div style="padding:14px; color:var(--ink-muted);">Loading diff…</div></div>`;
          const rec = tab.data.inlineRec || (await fetchDiffRecord(tab.data.diffId));
          $("aux-diff-stage").innerHTML = rec
            ? renderDiffTableHtml(rec)
            : `<div style="padding:14px; color:var(--err); font-size:12.5px;">Diff snapshot expired — click Open File.</div>`;
          if (rec && tab.data.path) {
            setActiveCommentDoc({
              containerEl: $("aux-diff-stage"),
              mode: "diff",
              path: tab.data.path,
              name: baseName(tab.data.path),
              lines: [],
              startLineOffset: 1,
            });
          }
          return;
        }

        // 6b. PDF VIEWER (Native PDFium render + Antigravity toolbar + Toggle sidebar!)
        if (tab.kind === "pdf") {
          const rawUrl = `/local-fs/raw?path=${encodeURIComponent(tab.data.path)}&_t=${Date.now()}#view=FitH`;
          const main = buildDocShell({
            path: tab.data.path,
            title: tab.title,
            iconKind: "pdf",
          });
          main.innerHTML = `<iframe class="aux-iframe" src="${esc(rawUrl)}"></iframe>`;
          return;
        }

        // 6c. DOCX VIEWER (Styled Word A4 sheet + Floating Antigravity Zoom Pill!)
        if (tab.kind === "docx") {
          const main = buildDocShell({
            path: tab.data.path,
            title: tab.title,
            iconKind: "docx",
            modeControlsHtml: `<button type="button" class="btn btn-ghost" id="aux-docx-word" style="padding:2px 8px; font-size:11.5px;">Open in Word</button>`,
          });
          $("aux-docx-word").onclick = () => openInDefaultApp(tab.data.path);
          main.innerHTML = `<div style="padding:16px; color:var(--ink-muted); font-size:13px;">Rendering document…</div>`;
          try {
            const r = await fetch(`/local-fs/preview?path=${encodeURIComponent(tab.data.path)}`, { cache: "no-store" });
            const j = await r.json();
            if (!r.ok || !j.ok) throw new Error(j.error || "Failed to preview DOCX");
            let zoom = tab.data.zoom || 100;
            main.innerHTML =
              `<div class="docx-canvas"><div class="docx-paper" id="docx-paper">${j.html || "<p><em>Empty document</em></p>"}</div></div>` +
              `<div class="aux-float-pill">` +
              `<button type="button" id="docx-zout" title="Zoom out">−</button>` +
              `<span class="aux-float-val" id="docx-zval">${zoom}%</span>` +
              `<button type="button" id="docx-zin" title="Zoom in">+</button>` +
              `<span class="aux-float-sep"></span>` +
              `<button type="button" id="docx-zfit" title="Reset 100%">Fit</button>` +
              `</div>`;
            const applyZ = () => {
              tab.data.zoom = zoom;
              $("docx-zval").textContent = `${zoom}%`;
              $("docx-paper").style.transform = `scale(${zoom / 100})`;
            };
            $("docx-zout").onclick = () => { zoom = Math.max(50, zoom - 10); applyZ(); };
            $("docx-zin").onclick = () => { zoom = Math.min(180, zoom + 10); applyZ(); };
            $("docx-zfit").onclick = () => { zoom = 100; applyZ(); };
            applyZ();
          } catch (err) {
            main.innerHTML = `<div style="padding:16px; color:var(--err);">${esc(err.message)}</div>`;
          }
          return;
        }

        // 6d. XLSX / CSV / TSV TABLE VIEWER
        if (tab.kind === "table") {
          let searchVisible = false;
          let filterVal = "";
          const main = buildDocShell({
            path: tab.data.path,
            title: tab.title,
            iconKind: "table",
            onSearch: () => {
              searchVisible = true;
              const sb = $("sheet-search-bar");
              if (sb) { sb.hidden = false; $("sheet-search-inp")?.focus(); }
            },
          });
          main.innerHTML = `<div style="padding:16px; color:var(--ink-muted); font-size:13px;">Loading table…</div>`;
          try {
            const r = await fetch(`/local-fs/preview?path=${encodeURIComponent(tab.data.path)}`, { cache: "no-store" });
            const j = await r.json();
            if (!r.ok || !j.ok) throw new Error(j.error || "Failed to parse table");
            const sheets = j.sheets || [];
            if (!sheets.length) { main.innerHTML = `<div style="padding:16px; color:var(--ink-faint);">Empty spreadsheet.</div>`; return; }
            let activeIdx = Math.min(tab.data.sheetIdx || 0, sheets.length - 1);
            main.innerHTML =
              `<div class="code-search-bar" id="sheet-search-bar" hidden>` +
              `<input type="search" class="code-search-inp" id="sheet-search-inp" placeholder="Filter table rows…">` +
              `<button type="button" class="ag-icon-btn" id="sheet-search-close">×</button>` +
              `</div>` +
              `<div class="sheet-wrap">` +
              (sheets.length > 1 ? `<div class="sheet-tabs" id="sheet-tabs"></div>` : "") +
              `<div class="sheet-scroll" id="sheet-scroll"></div>` +
              `</div>`;
            const paintSheet = () => {
              const sh = sheets[activeIdx] || { rows: [] };
              const rows = sh.rows || [];
              const head = rows[0] || [];
              const body = rows.slice(1);
              const q = filterVal.trim().toLowerCase();
              const filtered = q ? body.filter((r) => r.some((c) => String(c).toLowerCase().includes(q))) : body;
              $("sheet-scroll").innerHTML =
                `<table class="sheet-table"><thead><tr><th class="sheet-rn">#</th>${head.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead>` +
                `<tbody>${filtered.map((row, ri) =>
                  `<tr><td class="sheet-rn">${ri + 1}</td>${head.map((_, ci) => `<td title="${esc(row[ci] ?? "")}">${esc(row[ci] ?? "")}</td>`).join("")}</tr>`
                ).join("")}</tbody></table>`;
              if ($("sheet-tabs")) {
                $("sheet-tabs").innerHTML = sheets.map((s, si) =>
                  `<button type="button" class="sheet-tab${si === activeIdx ? " active" : ""}" data-sidx="${si}">${esc(s.name)}</button>`
                ).join("");
                $("sheet-tabs").onclick = (ev) => {
                  const b = ev.target.closest("[data-sidx]");
                  if (b) { activeIdx = Number(b.dataset.sidx); tab.data.sheetIdx = activeIdx; paintSheet(); }
                };
              }
            };
            $("sheet-search-inp").oninput = (ev) => { filterVal = ev.target.value || ""; paintSheet(); };
            $("sheet-search-close").onclick = () => { filterVal = ""; $("sheet-search-inp").value = ""; $("sheet-search-bar").hidden = true; paintSheet(); };
            paintSheet();
          } catch (err) {
            main.innerHTML = `<div style="padding:16px; color:var(--err);">${esc(err.message)}</div>`;
          }
          return;
        }

        // 6e. PPTX SLIDES VIEWER
        if (tab.kind === "pptx") {
          const main = buildDocShell({ path: tab.data.path, title: tab.title, iconKind: "pptx" });
          main.innerHTML = `<div style="padding:16px; color:var(--ink-muted);">Loading presentation…</div>`;
          try {
            const r = await fetch(`/local-fs/preview?path=${encodeURIComponent(tab.data.path)}`, { cache: "no-store" });
            const j = await r.json();
            if (!r.ok || !j.ok) throw new Error(j.error || "Failed");
            main.innerHTML = `<div class="pptx-stage">${(j.slides || []).map((s) =>
              `<div class="pptx-slide"><div class="pptx-slide-num">Slide ${s.num}</div>${(s.lines || []).map((ln, idx) =>
                idx === 0 ? `<h3 style="margin:0 0 8px; font-size:15.5px;">${esc(ln)}</h3>` : `<p style="margin:0 0 5px; font-size:13.5px; color:var(--ink-muted);">${esc(ln)}</p>`
              ).join("") || `<div style="color:var(--ink-faint); font-size:12px;">(visual / empty slide)</div>`}</div>`
            ).join("") || `<div class="ag-ov-empty">No slides found.</div>`}</div>`;
          } catch (err) {
            main.innerHTML = `<div style="padding:16px; color:var(--err);">${esc(err.message)}</div>`;
          }
          return;
        }

        // 6f. ZIP ARCHIVE VIEWER
        if (tab.kind === "zip") {
          const main = buildDocShell({ path: tab.data.path, title: tab.title, iconKind: "zip" });
          main.innerHTML = `<div style="padding:16px; color:var(--ink-muted);">Inspecting archive…</div>`;
          try {
            const r = await fetch(`/local-fs/preview?path=${encodeURIComponent(tab.data.path)}`, { cache: "no-store" });
            const j = await r.json();
            if (!r.ok || !j.ok) throw new Error(j.error || "Failed");
            const rows = (j.entries || []).map((en) =>
              `<tr><td>${svgIcon(fileSvgKind(en.name, en.is_dir), 13)} <span style="margin-left:5px;">${esc(en.name)}</span></td><td style="text-align:right;">${esc(en.size_fmt)}</td><td style="text-align:right; color:var(--ink-faint);">${esc(en.comp_fmt)}</td></tr>`
            ).join("");
            main.innerHTML = `<div class="sheet-scroll"><table class="sheet-table"><thead><tr><th>Archive entry (${(j.entries || []).length})</th><th style="text-align:right;">Size</th><th style="text-align:right;">Packed</th></tr></thead><tbody>${rows}</tbody></table></div>`;
          } catch (err) {
            main.innerHTML = `<div style="padding:16px; color:var(--err);">${esc(err.message)}</div>`;
          }
          return;
        }

        // 6g. VIDEO & AUDIO PLAYERS
        if (tab.kind === "video" || tab.kind === "audio") {
          const url = `/local-fs/raw?path=${encodeURIComponent(tab.data.path)}`;
          const main = buildDocShell({ path: tab.data.path, title: tab.title, iconKind: tab.kind });
          main.innerHTML = `<div class="aux-media-stage">` +
            (tab.kind === "video"
              ? `<video controls playsinline src="${esc(url)}"></video>`
              : `${svgIcon("audio", 42)}<div style="font-size:14px; font-weight:500;">${esc(baseName(tab.data.path))}</div><audio controls src="${esc(url)}"></audio>`) +
            `</div>`;
          return;
        }

        // 6h. IMAGE VIEWER (Checkerboard + Zoom / Rotate / Fit Floating Pill!)
        if (tab.kind === "image") {
          const d = tab.data;
          let zoom = d.zoom || 100;
          let rot = d.rot || 0;
          const imgExts = new Set([".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".ico", ".avif"]);
          const inferImgExt = (src) => {
            const s = String(src || "");
            const dm = s.match(/^data:image\/([a-z0-9+.-]+);/i);
            if (dm) {
              const sub = dm[1].toLowerCase();
              return sub === "jpeg" ? ".jpg" : (sub === "svg+xml" ? ".svg" : `.${sub}`);
            }
            const clean = s.split("?")[0].split("#")[0];
            const ex = extOf(clean);
            return imgExts.has(ex) ? ex : ".png";
          };
          const isDirectImgFile = !!(d.path && !d.htmlPath && imgExts.has(extOf(d.path)));
          const srcExt = inferImgExt(d.src);
          const rawLabel = (isDirectImgFile ? baseName(d.path) : (d.name || baseName(d.path) || "image")).trim();
          const curExt = extOf(rawLabel);
          const imgDownloadName = imgExts.has(curExt)
            ? rawLabel
            : `${rawLabel.replace(/\.[^.\\/]+$/, "") || "image"}${srcExt}`;
          const main = buildDocShell({
            path: d.path || "",
            title: d.name || "Image",
            iconKind: "image",
            modeControlsHtml: d.htmlPath ? `<button type="button" class="btn btn-ghost" id="aux-live-html" style="padding:2px 8px; font-size:11.5px;">Live HTML</button>` : "",
            onDownload: d.src || isDirectImgFile
              ? () => {
                  if (isDirectImgFile) downloadFilePath(d.path);
                  else downloadUrl(d.src, imgDownloadName);
                }
              : null,
          });
          if ($("aux-live-html")) $("aux-live-html").onclick = () => openPathInPane(d.htmlPath);
          main.innerHTML =
            `<div class="aux-img-stage" id="aux-img-stage"><img src="${esc(d.src)}" alt="${esc(d.name || "Preview")}" id="aux-img-el"></div>` +
            `<div class="aux-float-pill">` +
            `<button type="button" id="img-zout" title="Zoom out">−</button>` +
            `<span class="aux-float-val" id="img-zval">${zoom}%</span>` +
            `<button type="button" id="img-zin" title="Zoom in">+</button>` +
            `<span class="aux-float-sep"></span>` +
            `<button type="button" id="img-fit" title="Reset 100%">Fit</button>` +
            `<button type="button" id="img-rot" title="Rotate 90°">↻</button>` +
            `<button type="button" id="img-lb" title="Fullscreen">⛶</button>` +
            `</div>`;
          const imgEl = $("aux-img-el");
          const applyImgTf = () => {
            d.zoom = zoom; d.rot = rot;
            $("img-zval").textContent = `${zoom}%`;
            imgEl.style.transform = `scale(${zoom / 100}) rotate(${rot}deg)`;
          };
          $("img-zout").onclick = () => { zoom = Math.max(25, zoom - 20); applyImgTf(); };
          $("img-zin").onclick = () => { zoom = Math.min(400, zoom + 20); applyImgTf(); };
          $("img-fit").onclick = () => { zoom = 100; rot = 0; applyImgTf(); };
          $("img-rot").onclick = () => { rot = (rot + 90) % 360; applyImgTf(); };
          $("img-lb").onclick = () => ctx.openLightbox([{ kind: "image", dataUrl: d.src, url: d.src, name: imgDownloadName, path: d.path || "" }], 0);
          $("aux-img-stage").addEventListener("wheel", (we) => {
            if (!we.ctrlKey) return;
            we.preventDefault();
            zoom = Math.max(25, Math.min(400, zoom + (we.deltaY < 0 ? 15 : -15)));
            applyImgTf();
          }, { passive: false });
          applyImgTf();
          return;
        }

        // 6i. CODE / MARKDOWN / HTML / TEXT / BINARY FALLBACK VIEWER (Syntax + Ctrl+F + Wrap + Edit/Save!)
        if (tab.kind === "code" || tab.kind === "html") {
          const fpath = tab.data.path;
          const ext = extOf(fpath);
          const isMd = [".md", ".markdown"].includes(ext);
          const isHtml = [".html", ".htm"].includes(ext);
          let viewMode = tab.data.viewMode || ((isMd || isHtml) ? "preview" : "source");
          let isEditing = false;
          let wrapLines = tab.data.wrapLines !== false;
          let findQuery = "";

          const segHtml = (isMd || isHtml)
            ? `<div class="aux-seg-group"><button type="button" class="aux-seg-btn${viewMode === "preview" ? " active" : ""}" id="aux-mode-prev">${isHtml ? "Live" : "Preview"}</button><button type="button" class="aux-seg-btn${viewMode === "source" ? " active" : ""}" id="aux-mode-src">Source</button></div>`
            : "";
          const editBtnHtml = `<button type="button" class="btn btn-ghost" id="aux-code-edit" style="padding:2px 8px; font-size:11.5px;">Edit</button>`;

          const openSearch = () => {
            const sb = $("code-search-bar");
            if (sb) { sb.hidden = false; $("code-search-inp")?.focus(); $("code-search-inp")?.select(); }
          };

          const main = buildDocShell({
            path: fpath,
            title: tab.title,
            iconKind: fileSvgKind(fpath),
            modeControlsHtml: segHtml + editBtnHtml,
            onSearch: openSearch,
            extraMenuItems: [
              { icon: "code", label: wrapLines ? "Disable Word Wrap" : "Enable Word Wrap", onClick: () => { tab.data.wrapLines = !wrapLines; renderAuxPane(); } },
            ],
          });

          if ($("aux-mode-prev")) $("aux-mode-prev").onclick = () => { tab.data.viewMode = "preview"; renderAuxPane(); };
          if ($("aux-mode-src")) $("aux-mode-src").onclick = () => { tab.data.viewMode = "source"; renderAuxPane(); };

          if (isHtml && viewMode === "preview") {
            const url = `/local-fs/raw?path=${encodeURIComponent(fpath)}&_t=${Date.now()}`;
            main.innerHTML = `<iframe class="aux-iframe is-html" src="${esc(url)}"></iframe>`;
            $("aux-code-edit").onclick = () => { tab.data.viewMode = "source"; renderAuxPane(); };
            return;
          }

          main.innerHTML = `<div style="padding:14px; color:var(--ink-muted); font-size:13px;">Loading…</div>`;
          try {
            const st = tab.data.startLine || 1;
            const en = tab.data.endLine ? Math.max(tab.data.endLine + 80, st + 800) : st + 1500;
            const r = await fetch(`/local-fs/read?path=${encodeURIComponent(fpath)}&start=${st}&end=${en}`, { cache: "no-store" });
            const j = await r.json();
            if (!r.ok || !j.ok) throw new Error(j.error || "Failed to read file");

            if (j.kind === "image") { openImageTab(j.raw_url, j.name, j.path); return; }
            if (j.kind === "pdf") { tab.kind = "pdf"; renderAuxPane(); return; }
            if (j.binary) {
              $("aux-code-edit").hidden = true;
              main.innerHTML =
                `<div class="aux-media-stage"><div class="aux-bin-card">` +
                svgIcon(fileSvgKind(fpath), 36) +
                `<div style="font-size:14.5px; font-weight:600;">${esc(j.name)}</div>` +
                `<div style="font-size:12px; color:var(--ink-muted);">${esc(j.size_fmt)} · Binary file</div>` +
                `<div style="display:flex; gap:8px; flex-wrap:wrap; justify-content:center; margin-top:6px;">` +
                `<button type="button" class="btn btn-primary" id="bin-open-app">Open in Default App</button>` +
                `<button type="button" class="btn" id="bin-reveal">Show in Explorer</button>` +
                `</div></div></div>`;
              $("bin-open-app").onclick = () => openInDefaultApp(fpath);
              $("bin-reveal").onclick = () => revealInExplorer(fpath);
              return;
            }

            const fullText = (j.lines || []).join("\n");

            if (isMd && viewMode === "preview") {
              main.innerHTML = `<div class="md-doc-stage"><div class="md-doc-inner msg-body">${ctx.renderMarkdown ? ctx.renderMarkdown(fullText, { sourceLines: true, baseLine: j.start_line || 1 }) : esc(fullText)}</div></div>`;
              enhanceFileLinks(main);
              const mdInner = main.querySelector(".md-doc-inner");
              if (mdInner) {
                setActiveCommentDoc({
                  containerEl: mdInner,
                  mode: "md",
                  path: fpath,
                  name: j.name || baseName(fpath),
                  lines: j.lines || [],
                  startLineOffset: j.start_line || 1,
                });
              }
              $("aux-code-edit").onclick = () => { tab.data.viewMode = "source"; renderAuxPane(); };
              return;
            }

            main.innerHTML =
              `<div class="code-search-bar" id="code-search-bar" hidden>` +
              `<input type="search" class="code-search-inp" id="code-search-inp" placeholder="Find in file…">` +
              `<span id="code-search-cnt" style="color:var(--ink-faint); font-variant-numeric:tabular-nums;"></span>` +
              `<button type="button" class="ag-icon-btn" id="code-search-close">×</button>` +
              `</div>` +
              `<div class="aux-scroll" id="aux-code-stage" style="padding:0;"></div>`;

            const stage = $("aux-code-stage");
            const paintCode = () => {
              const hlS = tab.data.startLine || 0;
              const hlE = tab.data.endLine || 0;
              const q = findQuery.trim();
              const qRe = q ? new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi") : null;
              let hits = 0;
              const rows = (j.lines || []).map((ln, idx) => {
                const num = j.start_line + idx;
                const hl = hlS && num >= hlS && (!hlE || num <= hlE);
                let htmlLn = qRe
                  ? esc(ln).replace(qRe, (m) => { hits++; return `<mark class="find-hl">${m}</mark>`; })
                  : highlightCodeLine(ln, ext);
                return `<tr class="code-view-row${hl ? " is-hl" : ""}" data-line-num="${num}"><td class="diff-ln">${num}</td><td>${htmlLn || " "}</td></tr>`;
              }).join("");
              stage.innerHTML = `<table class="code-view-table${wrapLines ? " is-wrap" : ""}"><tbody>${rows}</tbody></table>` +
                (j.end_line < j.total_lines ? `<div style="padding:8px 12px; font-size:11.5px; color:var(--ink-faint); text-align:center;">Showing lines ${j.start_line}–${j.end_line} of ${j.total_lines}</div>` : "");
              if ($("code-search-cnt")) $("code-search-cnt").textContent = q ? `${hits} match${hits === 1 ? "" : "es"}` : "";
              setActiveCommentDoc({
                containerEl: stage,
                mode: "code",
                path: fpath,
                name: j.name || baseName(fpath),
                lines: j.lines || [],
                startLineOffset: j.start_line || 1,
              });
            };

            $("code-search-inp").oninput = (ev) => { findQuery = ev.target.value || ""; paintCode(); };
            $("code-search-close").onclick = () => { findQuery = ""; $("code-search-inp").value = ""; $("code-search-bar").hidden = true; paintCode(); };

            const editBtn = $("aux-code-edit");
            editBtn.onclick = async () => {
              if (!isEditing) {
                isEditing = true;
                setActiveCommentDoc(null);
                hideFileCommentPill();
                closeFileCommentPopover();
                editBtn.textContent = "Save";
                editBtn.classList.remove("btn-ghost");
                editBtn.classList.add("btn-primary");
                stage.innerHTML = `<textarea class="code-editor-ta" id="aux-code-ta" spellcheck="false"></textarea>`;
                const ta = $("aux-code-ta");
                ta.value = fullText;
                ta.addEventListener("keydown", (ke) => {
                  if ((ke.ctrlKey || ke.metaKey) && ke.key.toLowerCase() === "s") {
                    ke.preventDefault();
                    editBtn.click();
                  }
                });
                ta.focus();
              } else {
                const ta = $("aux-code-ta");
                const nextTxt = ta ? ta.value : fullText;
                try {
                  const wr = await fetch("/local-fs/write", {
                    method: "POST", headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ path: fpath, content: nextTxt }),
                  });
                  const wj = await wr.json();
                  if (!wr.ok || !wj.ok) throw new Error(wj.error || "Save failed");
                  ctx.toast(`Saved ${baseName(fpath)}`, "ok");
                  if (ctx.onFileSaved) ctx.onFileSaved(fpath);
                  renderAuxPane();
                } catch (err) {
                  ctx.toast(`Save error: ${err.message}`, "err");
                }
              }
            };
            paintCode();
          } catch (err) {
            main.innerHTML = `<div style="padding:14px; color:var(--err); font-size:12.5px;">${esc(err.message)}</div>`;
          }
          return;
        }
      }

      return { renderDynamicTab };
    },
  };
})();
