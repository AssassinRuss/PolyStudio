/* PolyStudio Pane – Semantic action rows, live streaming args preview & changed-files bar */
(() => {
  "use strict";

  window.AgPaneActions = {
    create(deps) {
      const H = window.AgPaneHelpers;
      const {
        t, isRu, pluralRu, esc, baseName, iconForFile,
        extractStreamingArgsPreview, parseToolInfo, summarizeActionGroup,
        svgIcon, fileSvgKind,
      } = H;
      const { ctx, openAuxTab, openDiffTab, openCodeTab, openImageTab } = deps;

      /* ===== Semantic Action Rows & Diff Summary ===== */
      function createActionItemEl(ev) {
        const item = document.createElement("div");
        item.className = "ag-action-item";
        const row = document.createElement("div");
        row.className = "ag-action-row";
        const thumbs = document.createElement("div");
        thumbs.className = "ag-action-thumbs";
        thumbs.hidden = true;
        const detail = document.createElement("div");
        detail.className = "ag-action-detail";
        const isVerbose = !!(window.PolySettingsUI && typeof window.PolySettingsUI.getStepsMode === "function" && window.PolySettingsUI.getStepsMode() === "verbose");
        detail.hidden = !isVerbose;
        item.append(row, thumbs, detail);

        item._ev = ev;
        item._streamState = { buf: "", rawBuf: "", previewKey: "", totalChars: 0, trimmed: false, pendingSlash: false, autoFollow: true, textNode: null, dirty: false };
        detail.addEventListener("wheel", (we) => { if (we.deltaY < 0 && item._streamState) item._streamState.autoFollow = false; }, { passive: true });
        detail.addEventListener("scroll", () => {
          if (!item._streamState) return;
          const near = (detail.scrollHeight - detail.scrollTop - detail.clientHeight) <= 18;
          if (near) item._streamState.autoFollow = true;
          else if ((detail.scrollHeight - detail.scrollTop - detail.clientHeight) > 36) item._streamState.autoFollow = false;
        }, { passive: true });

        row.addEventListener("click", () => {
          const curEv = item._ev;
          const info = parseToolInfo(curEv);
          if (item._streamState && curEv.arguments == null && curEv.text == null) {
            detail.hidden = !detail.hidden;
            if (!detail.hidden) flushActionStreamDetail(item);
            return;
          }
          if (info.clickKind === "diff" && info.diff?.id) {
            openDiffTab(info.diff.id, info.path || info.bname, info.diff);
            return;
          }
          if (info.clickKind === "code" && info.path) {
            openCodeTab(info.path, info.args.start_line || null, info.args.end_line || null);
            return;
          }
          if (info.clickKind === "image") {
            const src = info.images[0] || (info.path ? `/local-fs/raw?path=${encodeURIComponent(info.path)}` : "");
            if (src) {
              openImageTab(src, info.bname || info.target || "Vision view", info.path || "", info.tool === "preview_html" ? info.path : "");
              return;
            }
          }
          detail.hidden = !detail.hidden;
          if (!detail.hidden) renderActionDetailBody(item);
        });

        thumbs.addEventListener("click", (te) => {
          const im = te.target.closest("img");
          if (!im) return;
          const info = parseToolInfo(item._ev);
          openImageTab(im.src, info.bname || info.target || "Vision view", info.path || "", info.tool === "preview_html" ? info.path : "");
        });

        updateActionItemEl(item, ev);
        return item;
      }

      function flushActionStreamDetail(item) {
        const st = item._streamState;
        const detail = item.querySelector(":scope > .ag-action-detail");
        if (!st || !detail || detail.hidden) return;
        const prefix = st.trimmed ? `…(showing last ${ctx.fmt(st.buf.length)} of ${ctx.fmt(st.totalChars)} chars)\n` : "";
        const text = st.buf ? ("Streaming tool arguments:\n" + prefix + st.buf) : "Waiting for tool…";
        if (!st.textNode || st.textNode.parentNode !== detail) {
          detail.textContent = "";
          st.textNode = document.createTextNode(text);
          detail.appendChild(st.textNode);
        } else {
          st.textNode.data = text;
        }
        st.dirty = false;
        if (st.autoFollow) detail.scrollTop = detail.scrollHeight;
      }

      function renderActionDetailBody(item) {
        const ev = item._ev;
        const detail = item.querySelector(":scope > .ag-action-detail");
        if (!detail) return;
        const sections = [];
        if (ev.arguments != null) sections.push(`${t("act.args")}:\n` + ctx.formatMcpArguments(ev.arguments));
        if (ev.text != null) sections.push(`${t("act.result")}:\n` + String(ev.text).slice(0, 6000) + (ev.truncated ? "\n…(truncated)" : ""));
        detail.textContent = sections.join("\n\n") || t("act.waiting");
      }

      function updateActionItemEl(item, ev) {
        item._ev = ev;
        const info = parseToolInfo(ev);
        const row = item.querySelector(":scope > .ag-action-row");
        const thumbs = item.querySelector(":scope > .ag-action-thumbs");
        const detail = item.querySelector(":scope > .ag-action-detail");
        const st = item._streamState;

        let diffHtml = "";
        if (info.diff) diffHtml = `<span class="ag-diff-add">+${info.diff.added}</span><span class="ag-diff-del">-${info.diff.removed}</span>`;
        let statusHtml = "";
        if (info.isReadyWait) {
          const ch = (st && st.totalChars > 0) ? ` · ${ctx.fmt(st.totalChars)} ch` : "";
          statusHtml = `<span class="ag-action-status">${esc(isRu() ? "подготовлено" : "ready")}${esc(ch)}</span>`;
        } else if (info.isRunning) {
          if (ev.event === "start" && st && st.totalChars > 0) {
            statusHtml = `<span class="ag-action-status is-run"><span class="ag-spin"></span>writing… ${esc(ctx.fmt(st.totalChars))} ch</span>`;
          } else {
            const ch = (st && st.totalChars > 0) ? ` ${ctx.fmt(st.totalChars)}` : "";
            statusHtml = `<span class="ag-action-status is-run"><span class="ag-spin"></span>${esc(t("act.running"))}${esc(ch)}</span>`;
          }
        } else if (info.isDenied) {
          statusHtml = `<span class="ag-action-status is-err">${esc(isRu() ? "заблокировано" : "blocked")}</span>`;
        } else if (info.isErr) {
          statusHtml = `<span class="ag-action-status is-err">${esc(t("act.error"))}${info.dur ? " · " + esc(info.dur) : ""}</span>`;
        } else if (ev.skipped) {
          statusHtml = `<span class="ag-action-status">${esc(t("act.skipped"))}</span>`;
        } else {
          const arrow = info.clickKind !== "detail" ? " ›" : "";
          statusHtml = `<span class="ag-action-status">${esc(info.dur)}${arrow}</span>`;
        }

        const iconKind = info.svgKind || fileSvgKind(info.path || "");
        row.innerHTML =
          `<span class="ag-action-verb">${esc(info.verb)}</span>` +
          `<span class="ag-action-ico is-svg">${svgIcon(iconKind, 14)}</span>` +
          (info.target ? `<span class="ag-action-target" title="${esc(info.path || info.target)}">${esc(info.target)}</span>` : "") +
          (info.range ? `<span class="ag-action-range">${esc(info.range)}</span>` : "") +
          diffHtml + statusHtml;

        if (info.images.length) {
          thumbs.hidden = false;
          thumbs.innerHTML = info.images.map((src) => `<img class="ag-action-thumb" src="${esc(src)}" alt="Vision preview" title="Click to inspect in Right Pane">`).join("");
        } else {
          thumbs.hidden = true;
          thumbs.innerHTML = "";
        }

        if (!detail.hidden) {
          if (st && ev.arguments == null && ev.text == null) flushActionStreamDetail(item);
          else renderActionDetailBody(item);
        }
      }

      function appendActionStreamChunk(item, delta) {
        const st = item._streamState;
        if (!st || !delta) return;
        const rawDelta = String(delta);
        if (st.rawBuf.length < 65536) {
          st.rawBuf += rawDelta;
          if (st.rawBuf.length > 65536) st.rawBuf = st.rawBuf.slice(0, 65536);
        }
        let chunk = rawDelta;
        if (st.pendingSlash) { chunk = "\\" + chunk; st.pendingSlash = false; }
        if (chunk.endsWith("\\")) { chunk = chunk.slice(0, -1); st.pendingSlash = true; }
        const decoded = ctx.decodeStreamingJsonChunk(chunk);
        st.totalChars += decoded.length;
        st.buf += decoded;
        if (st.buf.length > 65536) { st.buf = st.buf.slice(st.buf.length - 65536); st.trimmed = true; }
        st.dirty = true;

        let updatedRow = false;
        if (item._ev && item._ev.arguments == null && (!st.previewKey || st.rawBuf.length <= 1024)) {
          const prev = extractStreamingArgsPreview(st.rawBuf);
          if (prev) {
            const pk = JSON.stringify(prev);
            if (pk !== st.previewKey) {
              st.previewKey = pk;
              item._ev._streamArgs = prev;
              updateActionItemEl(item, item._ev);
              updatedRow = true;
            }
          }
        }
        if (!updatedRow) {
          const statusEl = item.querySelector(".ag-action-status");
          if (statusEl) {
            statusEl.className = "ag-action-status is-run";
            statusEl.innerHTML = `<span class="ag-spin"></span>writing… ${esc(ctx.fmt(st.totalChars))} ch`;
          }
        }
        const detail = item.querySelector(":scope > .ag-action-detail");
        if (detail && !detail.hidden) flushActionStreamDetail(item);
      }

      function markActionStreamReady(item) {
        if (!item || !item._ev) return;
        if (item._ev.event !== "start" || item._ev.ok !== undefined) return;
        item._ev._argsReady = true;
        item._ev.status = "ready";
        updateActionItemEl(item, item._ev);
      }

      function clearActionStreamState(item) {
        if (item._ev) {
          delete item._ev._argsReady;
        }
        if (item._streamState) {
          item._streamState.buf = "";
          item._streamState.rawBuf = "";
          item._streamState.textNode = null;
          item._streamState = null;
        }
      }

      function createActionGroupEl(events) {
        const grp = document.createElement("div");
        grp.className = "ag-action-group";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "ag-group-toggle";
        const label = document.createElement("span");
        label.className = "ag-group-label";
        const chev = document.createElement("span");
        chev.className = "ag-group-chev";
        chev.innerHTML = `<svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 6l4 4 4-4"/></svg>`;
        btn.append(label, chev);
        btn.addEventListener("click", () => grp.classList.toggle("collapsed"));

        const list = document.createElement("div");
        list.className = "ag-action-list";
        grp.append(btn, list);
        grp._events = [];
        grp._labelEl = label;
        grp._listEl = list;
        for (const ev of (events || [])) {
          grp._events.push(ev);
          list.appendChild(createActionItemEl(ev));
        }
        label.textContent = summarizeActionGroup(grp._events);
        return grp;
      }

      function collectChangedFilesFromMsg(m) {
        const map = new Map();
        const blocks = Array.isArray(m?.blocks) ? m.blocks : [];
        for (const b of blocks) {
          if (b.type !== "mcp" || !b.ev) continue;
          const info = parseToolInfo(b.ev);
          if (info.category === "edit" && info.path && b.ev.ok !== false) {
            const prev = map.get(info.path) || { path: info.path, name: info.bname, added: 0, removed: 0, diffIds: [], diffId: "", action: info.verb };
            if (info.diff) {
              prev.added += info.diff.added;
              prev.removed += info.diff.removed;
              if (info.diff.id) { prev.diffId = info.diff.id; prev.diffIds.push(info.diff.id); }
            }
            map.set(info.path, prev);
          }
        }
        return Array.from(map.values());
      }

      function createChangesBarEl(m) {
        const changes = collectChangedFilesFromMsg(m);
        if (!changes.length) return null;
        const totAdd = changes.reduce((a, x) => a + x.added, 0);
        const totDel = changes.reduce((a, x) => a + x.removed, 0);
        const bar = document.createElement("div");
        bar.className = "ag-changes-bar";
        const chText = changes.length === 1
          ? t("act.filesChanged1")
          : t("act.filesChangedN", { n: changes.length, word: isRu() ? pluralRu(changes.length, "файл", "файла", "файлов") : "files" });
        bar.innerHTML =
          `<span class="ag-changes-summary">` +
          `<span>${esc(chText)}</span>` +
          (totAdd || totDel ? `<span class="ag-diff-add">+${totAdd}</span><span class="ag-diff-del">-${totDel}</span>` : "") +
          `<span style="color:var(--ink-faint);">›</span></span>` +
          `<span class="spacer"></span>` +
          `<button type="button" class="btn ag-review-btn">${esc(t("act.review"))}</button>`;
        const openRev = () => openAuxTab("review");
        bar.querySelector(".ag-changes-summary").addEventListener("click", openRev);
        bar.querySelector(".ag-review-btn").addEventListener("click", openRev);
        return bar;
      }

      return {
        createActionItemEl,
        updateActionItemEl,
        appendActionStreamChunk,
        markActionStreamReady,
        clearActionStreamState,
        createActionGroupEl,
        collectChangedFilesFromMsg,
        createChangesBarEl,
      };
    },
  };
})();
