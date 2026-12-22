/* PolyStudio Pane – Right-pane file commenting (Comment C) for Markdown, Source & Diff */
(() => {
  "use strict";

  window.AgPaneFileComments = {
    create(deps) {
      const H = window.AgPaneHelpers;
      const {
        isRu, esc, takeTailWords, takeHeadWords,
        extractBeforeAfterFromRange, refineLineRangeInSource,
      } = H;
      const { ctx } = deps;

      /* ----- File Commenting (Comment C) in Right Pane: Markdown Preview, Source & Diff (NO Quote on files!) ----- */
      let activeCommentDoc = null; // { containerEl, mode, path, name, lines, startLineOffset }
      let fileCommentPillEl = null;
      let fileCommentPopoverEl = null;
      let pendingFileSelection = null;

      function hideFileCommentPill() {
        if (fileCommentPillEl) fileCommentPillEl.hidden = true;
        pendingFileSelection = null;
      }
      function closeFileCommentPopover() {
        if (fileCommentPopoverEl) { fileCommentPopoverEl.remove(); fileCommentPopoverEl = null; }
      }
      function ensureFileCommentPill() {
        if (fileCommentPillEl) return fileCommentPillEl;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "floating-sel-pill";
        btn.id = "aux-comment-pill";
        btn.hidden = true;
        btn.innerHTML = `<span>💬</span><span class="aux-cm-pill-lbl">Комментировать</span><kbd>C</kbd>`;
        btn.addEventListener("mousedown", (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          if (pendingFileSelection) openFileCommentPopover(pendingFileSelection);
        });
        document.body.appendChild(btn);
        fileCommentPillEl = btn;
        return btn;
      }
      function getRightPaneSelectionInfo() {
        if (!activeCommentDoc || !activeCommentDoc.containerEl || !document.body.contains(activeCommentDoc.containerEl)) return null;
        if (fileCommentPopoverEl) return null;
        const sel = window.getSelection();
        if (!sel || sel.isCollapsed || sel.rangeCount === 0) return null;
        const selText = String(sel.toString() || "").trim();
        if (!selText) return null;
        const range = sel.getRangeAt(0);
        const cEl = activeCommentDoc.containerEl;
        const anc = range.commonAncestorContainer;
        const ancEl = anc.nodeType === Node.ELEMENT_NODE ? anc : anc.parentElement;
        if (!ancEl || !cEl.contains(ancEl)) return null;
        if (ancEl.closest("input, textarea, button")) return null;

        let startLine = 0;
        let endLine = 0;
        const sNode = range.startContainer.nodeType === Node.ELEMENT_NODE ? range.startContainer : range.startContainer.parentElement;
        const eNode = range.endContainer.nodeType === Node.ELEMENT_NODE ? range.endContainer : range.endContainer.parentElement;

        if (activeCommentDoc.mode === "code" || activeCommentDoc.mode === "diff") {
          const sTr = sNode?.closest?.("tr[data-line-num]");
          const eTr = eNode?.closest?.("tr[data-line-num]");
          const sNum = Number(sTr?.dataset?.lineNum) || 0;
          const eNum = Number(eTr?.dataset?.lineNum) || sNum;
          startLine = sNum && eNum ? Math.min(sNum, eNum) : (sNum || eNum);
          endLine = sNum && eNum ? Math.max(sNum, eNum) : (eNum || sNum);
        } else if (activeCommentDoc.mode === "md") {
          const sHost = sNode?.closest?.("[data-src-start]");
          const eHost = eNode?.closest?.("[data-src-end]") || eNode?.closest?.("[data-src-start]");
          const sMin = Number(sHost?.dataset?.srcStart) || 0;
          const eMax = Number(eHost?.dataset?.srcEnd || eHost?.dataset?.srcStart) || sMin;
          if (sMin) {
            const ref = refineLineRangeInSource(
              activeCommentDoc.lines,
              activeCommentDoc.startLineOffset || 1,
              Math.min(sMin, eMax || sMin),
              Math.max(sMin, eMax || sMin),
              selText
            );
            startLine = ref.startLine;
            endLine = ref.endLine;
          }
        }

        let { before, after } = extractBeforeAfterFromRange(cEl, range);
        if (!before && startLine > 1 && Array.isArray(activeCommentDoc.lines) && activeCommentDoc.lines.length) {
          const prevIdx = startLine - (activeCommentDoc.startLineOffset || 1) - 1;
          if (prevIdx >= 0 && prevIdx < activeCommentDoc.lines.length) {
            before = takeTailWords(activeCommentDoc.lines[prevIdx], 9);
          }
        }
        if (!after && endLine > 0 && Array.isArray(activeCommentDoc.lines) && activeCommentDoc.lines.length) {
          const nextIdx = endLine - (activeCommentDoc.startLineOffset || 1) + 1;
          if (nextIdx >= 0 && nextIdx < activeCommentDoc.lines.length) {
            after = takeHeadWords(activeCommentDoc.lines[nextIdx], 9);
          }
        }
        return {
          path: activeCommentDoc.path,
          name: activeCommentDoc.name,
          startLine,
          endLine,
          before,
          selection: selText,
          after,
          rect: range.getBoundingClientRect(),
        };
      }
      function updateFileCommentPill() {
        const info = getRightPaneSelectionInfo();
        if (!info || (!info.rect.width && !info.rect.height)) {
          hideFileCommentPill();
          return;
        }
        pendingFileSelection = info;
        const pill = ensureFileCommentPill();
        const lbl = pill.querySelector(".aux-cm-pill-lbl");
        if (lbl) lbl.textContent = isRu() ? "Комментировать" : "Comment";
        pill.hidden = false;
        const pw = pill.offsetWidth || 156;
        const ph = pill.offsetHeight || 30;
        const left = Math.max(10, Math.min(window.innerWidth - pw - 10, info.rect.left + info.rect.width / 2 - pw / 2));
        const top = info.rect.top > ph + 14 ? (info.rect.top - ph - 8) : Math.min(window.innerHeight - ph - 10, info.rect.bottom + 8);
        pill.style.left = `${Math.round(left)}px`;
        pill.style.top = `${Math.round(top)}px`;
      }
      function openFileCommentPopover(info) {
        closeFileCommentPopover();
        hideFileCommentPill();
        if (!info) return;
        const ru = isRu();
        const lTag = info.startLine
          ? (info.endLine && info.endLine !== info.startLine ? `L${info.startLine}–L${info.endLine}` : `L${info.startLine}`)
          : "";
        const pop = document.createElement("div");
        pop.className = "file-comment-popover";
        pop.innerHTML =
          `<div class="file-comment-pop-head">` +
          `<span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${esc(info.name || "file")}</span>` +
          (lTag ? `<span class="file-comment-pop-loc">${esc(lTag)}</span>` : "") +
          `</div>` +
          `<div class="file-comment-pop-quote">${esc(info.selection.slice(0, 260))}${info.selection.length > 260 ? "…" : ""}</div>` +
          `<textarea class="file-comment-pop-ta" id="aux-cm-ta" placeholder="${esc(ru ? "Напиши комментарий или правку для агента…" : "Write a comment or requested edit for the agent…")}"></textarea>` +
          `<div class="file-comment-pop-actions">` +
          `<button type="button" class="btn btn-ghost" id="aux-cm-cancel" style="padding:4px 10px; font-size:12px;">${esc(ru ? "Отмена" : "Cancel")}</button>` +
          `<button type="button" class="btn btn-primary" id="aux-cm-save" style="padding:4px 11px; font-size:12px;">${esc(ru ? "Добавить ↵" : "Add ↵")}</button>` +
          `</div>`;
        document.body.appendChild(pop);
        fileCommentPopoverEl = pop;

        const r = info.rect || { left: window.innerWidth - 420, bottom: 160, top: 140 };
        const pw = pop.offsetWidth || 380;
        const ph = pop.offsetHeight || 200;
        const left = Math.max(10, Math.min(window.innerWidth - pw - 10, r.left));
        const top = (r.bottom + ph + 14 < window.innerHeight) ? (r.bottom + 8) : Math.max(10, r.top - ph - 8);
        pop.style.left = `${Math.round(left)}px`;
        pop.style.top = `${Math.round(top)}px`;

        const ta = pop.querySelector("#aux-cm-ta");
        const submit = () => {
          const val = (ta.value || "").trim();
          if (!val) { ta.focus(); return; }
          if (typeof ctx.addFileComment === "function") {
            ctx.addFileComment({
              path: info.path,
              name: info.name,
              startLine: info.startLine,
              endLine: info.endLine,
              before: info.before,
              selection: info.selection,
              after: info.after,
              comment: val,
            });
          }
          window.getSelection()?.removeAllRanges();
          closeFileCommentPopover();
        };
        pop.querySelector("#aux-cm-cancel").onclick = closeFileCommentPopover;
        pop.querySelector("#aux-cm-save").onclick = submit;
        ta.addEventListener("keydown", (ke) => {
          if (ke.key === "Escape") { ke.preventDefault(); closeFileCommentPopover(); }
          else if (ke.key === "Enter" && (!ke.shiftKey || ke.ctrlKey || ke.metaKey)) {
            ke.preventDefault();
            submit();
          }
        });
        setTimeout(() => ta.focus(), 10);
      }
      document.addEventListener("mouseup", () => { setTimeout(updateFileCommentPill, 12); });
      document.addEventListener("selectionchange", () => {
        const sel = window.getSelection();
        if (!sel || sel.isCollapsed) hideFileCommentPill();
      });
      document.addEventListener("mousedown", (ev) => {
        if (fileCommentPopoverEl && !fileCommentPopoverEl.contains(ev.target)) {
          closeFileCommentPopover();
        }
      });
      document.addEventListener("keydown", (ev) => {
        if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
        const tag = (ev.target && ev.target.tagName) ? ev.target.tagName.toUpperCase() : "";
        if (tag === "INPUT" || tag === "TEXTAREA" || ev.target?.isContentEditable) return;
        if (ev.code === "KeyC" && !fileCommentPopoverEl) {
          const info = pendingFileSelection || getRightPaneSelectionInfo();
          if (info) {
            ev.preventDefault();
            openFileCommentPopover(info);
          }
        }
      });

      return {
        setActiveCommentDoc: (doc) => { activeCommentDoc = doc; },
        getActiveCommentDoc: () => activeCommentDoc,
        hideFileCommentPill,
        closeFileCommentPopover,
        updateFileCommentPill,
      };
    },
  };
})();
