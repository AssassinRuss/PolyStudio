/* PolyStudio App – Preview Lightbox (<dialog>) & universal file/image attachments */
"use strict";

/* ===== Antigravity-Grade Preview Lightbox (modern-web-guidance compliant) ===== */
const lbDialog = $("lightbox");
const lbStage = $("lightbox-stage");
let lbItems = [];
let lbIndex = 0;
let lbZoomed = false;
let lbPdfTextMode = false;
let lbCopyPayload = "";

// Discrete display transition probe + top-layer exit fallback (modern-web-guidance: animate-to-from-top-layer)
let _supportsDisplayTransition;
function canTransitionDisplay() {
  if (_supportsDisplayTransition !== undefined) return _supportsDisplayTransition;
  if (!window.CSS?.supports?.("transition-behavior", "allow-discrete") || !document.body) return false;
  const probe = document.createElement("div");
  probe.style.cssText = "transition: display 1s allow-discrete !important; display: block;";
  document.body.appendChild(probe);
  getComputedStyle(probe).display;
  probe.style.display = "none";
  _supportsDisplayTransition = getComputedStyle(probe).display === "block";
  probe.remove();
  return _supportsDisplayTransition;
}
function supportsTopLayerExit() {
  return window.CSS?.supports?.("overlay", "auto") && canTransitionDisplay();
}
async function closeLightbox() {
  if (!lbDialog.open) return;
  if (!supportsTopLayerExit()) {
    lbDialog.setAttribute("data-closing", "");
    const anims = lbDialog.getAnimations({ subtree: true });
    if (anims.length > 0) {
      await Promise.race([
        Promise.allSettled(anims.map((a) => a.finished)),
        new Promise((r) => setTimeout(r, 400)),
      ]);
    }
    if (!lbDialog.hasAttribute("data-closing")) return;
    lbDialog.removeAttribute("data-closing");
  }
  lbDialog.close();
}
lbDialog.addEventListener("cancel", (ev) => {
  if (!supportsTopLayerExit()) {
    ev.preventDefault();
    closeLightbox();
  }
});
lbDialog.addEventListener("close", () => {
  lbStage.querySelectorAll("video, audio").forEach((m) => { try { m.pause(); } catch {} });
  lbStage.innerHTML = "";
  lbZoomed = false;
  lbStage.classList.remove("is-zoomed");
});
// Fallback for browsers without native <dialog closedby="any"> (modern-web-guidance: light-dismiss-a-dialog)
if (!("closedBy" in HTMLDialogElement.prototype)) {
  lbDialog.addEventListener("click", (ev) => {
    if (ev.target !== lbDialog) return;
    const rect = lbDialog.getBoundingClientRect();
    const inside = rect.top <= ev.clientY && ev.clientY <= rect.top + rect.height
      && rect.left <= ev.clientX && ev.clientX <= rect.left + rect.width;
    if (!inside) closeLightbox();
  });
}
$("lb-close-btn").addEventListener("click", () => closeLightbox());
$("lb-prev-btn").addEventListener("click", () => {
  if (lbItems.length > 1) { lbIndex = (lbIndex - 1 + lbItems.length) % lbItems.length; renderLightboxCurrent(); }
});
$("lb-next-btn").addEventListener("click", () => {
  if (lbItems.length > 1) { lbIndex = (lbIndex + 1) % lbItems.length; renderLightboxCurrent(); }
});
$("lb-zoom-btn").addEventListener("click", () => {
  lbZoomed = !lbZoomed;
  lbStage.classList.toggle("is-zoomed", lbZoomed);
  $("lb-zoom-btn").textContent = lbZoomed ? "Fit" : "100%";
});
$("lb-toggle-mode").addEventListener("click", () => {
  lbPdfTextMode = !lbPdfTextMode;
  renderLightboxCurrent();
});
$("lb-copy-btn").addEventListener("click", () => {
  if (!lbCopyPayload) return;
  navigator.clipboard.writeText(lbCopyPayload).then(() => {
    const prev = $("lb-copy-btn").textContent;
    $("lb-copy-btn").textContent = "Copied";
    setTimeout(() => { $("lb-copy-btn").textContent = prev; }, 1300);
  }).catch(() => toast("Clipboard copy failed", "err"));
});
$("lb-dl-btn").addEventListener("click", (ev) => {
  const a = $("lb-dl-btn");
  const href = a.getAttribute("href") || "";
  if (!href || typeof window.polySaveAs !== "function") return;
  ev.preventDefault();
  window.polySaveAs({ url: href, filename: a.download || "file" });
});
document.addEventListener("keydown", (ev) => {
  if (!lbDialog.open) return;
  if (ev.key === "ArrowLeft" && lbItems.length > 1) { ev.preventDefault(); $("lb-prev-btn").click(); }
  else if (ev.key === "ArrowRight" && lbItems.length > 1) { ev.preventDefault(); $("lb-next-btn").click(); }
});

async function renderLightboxCurrent() {
  const item = lbItems[lbIndex];
  if (!item) return;
  lbZoomed = false;
  lbStage.classList.remove("is-zoomed");
  lbStage.innerHTML = "";
  lbCopyPayload = "";

  const idxTag = lbItems.length > 1 ? ` · ${lbIndex + 1} / ${lbItems.length}` : "";
  $("lightbox-title").textContent = item.name || "Preview";
  $("lightbox-meta").textContent = [item.summary || item.size_fmt || item.mime || "", item.path || ""].filter(Boolean).join(" · ") + idxTag;

  $("lb-prev-btn").hidden = lbItems.length <= 1;
  $("lb-next-btn").hidden = lbItems.length <= 1;
  $("lb-zoom-btn").hidden = true;
  $("lb-zoom-btn").textContent = "100%";
  $("lb-toggle-mode").hidden = true;
  $("lb-copy-btn").hidden = true;

  const dlHref = item.url || item.dataUrl || "";
  if (dlHref) {
    $("lb-dl-btn").hidden = false;
    $("lb-dl-btn").href = dlHref;
    let dlName = String(item.name || "file").trim() || "file";
    if (item.kind === "image" || (!item.kind && (item.dataUrl || item.url))) {
      if (!/\.(?:png|jpe?g|webp|gif|bmp|svg|ico|avif)$/i.test(dlName)) {
        const dm = dlHref.match(/^data:image\/([a-z0-9+.-]+);/i);
        const um = dlHref.split("?")[0].match(/\.(png|jpe?g|webp|gif|bmp|svg|ico|avif)$/i);
        const ext = dm
          ? (dm[1].toLowerCase() === "jpeg" ? ".jpg" : (dm[1].toLowerCase() === "svg+xml" ? ".svg" : `.${dm[1].toLowerCase()}`))
          : (um ? `.${um[1].toLowerCase()}` : ".png");
        dlName = `${dlName.replace(/\.[^.\\/]+$/, "") || "image"}${ext}`;
      }
    }
    $("lb-dl-btn").download = dlName;
  } else {
    $("lb-dl-btn").hidden = true;
  }

  if (item.kind === "image" || (!item.kind && (item.dataUrl || item.url))) {
    const src = item.dataUrl || item.url;
    const img = document.createElement("img");
    img.className = "lb-img";
    img.src = src;
    img.alt = item.name || "Image preview";
    img.addEventListener("load", () => {
      if (img.naturalWidth && img.naturalHeight) {
        const dim = `${img.naturalWidth}×${img.naturalHeight}`;
        const rest = [item.size_fmt || "", item.path || ""].filter(Boolean).join(" · ");
        $("lightbox-meta").textContent = `${dim}${rest ? " · " + rest : ""}${idxTag}`;
      }
    });
    img.addEventListener("click", () => $("lb-zoom-btn").click());
    lbStage.appendChild(img);
    $("lb-zoom-btn").hidden = false;
    if (item.is_svg && item.preview_text) {
      $("lb-toggle-mode").hidden = false;
      $("lb-toggle-mode").textContent = lbPdfTextMode ? "Visual" : "SVG Code";
      if (lbPdfTextMode) {
        lbStage.innerHTML = "";
        const pre = document.createElement("pre");
        pre.className = "lb-code";
        pre.textContent = item.preview_text;
        lbStage.appendChild(pre);
        $("lb-zoom-btn").hidden = true;
        lbCopyPayload = item.preview_text;
        $("lb-copy-btn").hidden = false;
        $("lb-copy-btn").textContent = "Copy SVG";
      }
    } else if (item.path) {
      lbCopyPayload = item.path;
      $("lb-copy-btn").hidden = false;
      $("lb-copy-btn").textContent = "Copy path";
    }
    return;
  }

  if (item.kind === "video" && item.url) {
    const vid = document.createElement("video");
    vid.className = "lb-video";
    vid.src = item.url;
    if (item.poster_url) vid.poster = item.poster_url;
    vid.controls = true;
    vid.autoplay = true;
    lbStage.appendChild(vid);
    if (item.path) {
      lbCopyPayload = item.path;
      $("lb-copy-btn").hidden = false;
      $("lb-copy-btn").textContent = "Copy path";
    }
    return;
  }

  if (item.kind === "audio" && item.url) {
    const card = document.createElement("div");
    card.className = "lightbox-file-card";
    const au = document.createElement("audio");
    au.src = item.url;
    au.controls = true;
    au.autoplay = true;
    au.style.width = "100%";
    card.innerHTML = `<div class="attach-chip-ext" data-kind="audio" style="height:40px; min-width:56px; font-size:13px;">${esc((item.ext || ".audio").replace(".", ""))}</div><strong>${esc(item.name)}</strong><div style="font-size:12.5px; color:var(--ink-muted);">${esc(item.summary || "")}</div>`;
    card.appendChild(au);
    if (item.path) {
      const pdiv = document.createElement("div");
      pdiv.className = "lightbox-file-path";
      pdiv.textContent = item.path;
      card.appendChild(pdiv);
      lbCopyPayload = item.path;
      $("lb-copy-btn").hidden = false;
      $("lb-copy-btn").textContent = "Copy path";
    }
    lbStage.appendChild(card);
    return;
  }

  if (item.kind === "pdf") {
    if (item.preview_text) {
      $("lb-toggle-mode").hidden = false;
      $("lb-toggle-mode").textContent = lbPdfTextMode ? "PDF View" : "Extracted Text";
    }
    if (!lbPdfTextMode && item.url) {
      const fr = document.createElement("iframe");
      fr.className = "lb-pdf";
      fr.src = item.url;
      fr.title = item.name || "PDF Preview";
      lbStage.appendChild(fr);
      if (item.path) {
        lbCopyPayload = item.path;
        $("lb-copy-btn").hidden = false;
        $("lb-copy-btn").textContent = "Copy path";
      }
    } else {
      const pre = document.createElement("pre");
      pre.className = "lb-code";
      pre.textContent = item.preview_text || "(No extractable text in this PDF — switch to PDF View or inspect on disk)";
      lbStage.appendChild(pre);
      lbCopyPayload = pre.textContent;
      $("lb-copy-btn").hidden = false;
      $("lb-copy-btn").textContent = "Copy text";
    }
    return;
  }

  if (item.kind === "text" || item.kind === "office" || item.kind === "archive") {
    const pre = document.createElement("pre");
    pre.className = "lb-code";
    pre.textContent = item.preview_text || item.inline_text || "Loading…";
    lbStage.appendChild(pre);
    lbCopyPayload = pre.textContent;
    $("lb-copy-btn").hidden = false;
    $("lb-copy-btn").textContent = "Copy text";
    if (item.kind === "text" && item.truncated && item.url && item.size < 2_000_000) {
      try {
        const r = await fetch(item.url);
        if (r.ok) {
          const full = await r.text();
          pre.textContent = full.slice(0, 200_000) + (full.length > 200_000 ? "\n…(preview capped at 200 KB)" : "");
          lbCopyPayload = pre.textContent;
        }
      } catch {}
    }
    return;
  }

  // 3D models & generic binary files
  const card = document.createElement("div");
  card.className = "lightbox-file-card";
  const extLbl = (item.ext || "").replace(".", "") || item.kind || "FILE";
  card.innerHTML =
    `<div class="attach-chip-ext" data-kind="${esc(item.kind || "file")}" style="height:44px; min-width:64px; font-size:13px;">${esc(extLbl)}</div>` +
    `<strong style="font-size:15px;">${esc(item.name || "File")}</strong>` +
    `<div style="font-size:12.5px; color:var(--ink-muted);">${esc(item.summary || item.size_fmt || "")} · ${esc(item.mime || "")}</div>` +
    (item.path ? `<div class="lightbox-file-path">${esc(item.path)}</div>` : "");
  lbStage.appendChild(card);
  if (item.path) {
    lbCopyPayload = item.path;
    $("lb-copy-btn").hidden = false;
    $("lb-copy-btn").textContent = "Copy path";
  }
}

function openLightbox(items, startIdx = 0) {
  if (!Array.isArray(items) || !items.length) return;
  lbItems = items;
  lbIndex = Math.max(0, Math.min(startIdx, items.length - 1));
  lbPdfTextMode = false;
  lbDialog.removeAttribute("data-closing");
  renderLightboxCurrent();
  if (!lbDialog.open) lbDialog.showModal();
}

/* ===== Universal File & Image Attachments (Antigravity-grade) ===== */
function extBadgeFor(a) {
  if (a.ext) return a.ext.replace(/^\./, "").slice(0, 5);
  const map = { image: "IMG", video: "VID", audio: "AUD", pdf: "PDF", office: "DOC", model3d: "3D", archive: "ZIP", text: "TXT" };
  return map[a.kind] || "FILE";
}

function normalizeMsgAttachments(images, attachments) {
  const out = [];
  for (const u of (images || [])) {
    if (typeof u === "string" && u) out.push({ kind: "image", dataUrl: u, name: `image_${out.length + 1}.png` });
  }
  for (const a of (attachments || [])) {
    if (a && typeof a === "object") out.push({ ...a });
  }
  return out;
}

function renderAttachmentStrip(container, list, removable = true) {
  container.innerHTML = list.map((a, i) => {
    const rmBtn = removable ? `<button type="button" class="attach-rm" data-rm-att="${i}" title="Remove">×</button>` : "";
    if (a.kind === "image" && (a.dataUrl || a.url)) {
      const src = a.dataUrl || a.url;
      return `<div class="attach-thumb" data-att-idx="${i}" title="Click to preview: ${esc(a.name || "image")}">` +
        `<img src="${esc(src)}" alt="${esc(a.name || "image")}">` +
        `<span class="attach-thumb-overlay" aria-hidden="true"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4.35-4.35"/><path d="M11 8v6M8 11h6"/></svg></span>` +
        (a.is_svg ? `<span class="attach-thumb-badge">SVG</span>` : "") +
        rmBtn + `</div>`;
    }
    if (a.kind === "video" && a.poster_url) {
      return `<div class="attach-thumb is-video" data-att-idx="${i}" title="Click to play video: ${esc(a.name || "video")}">` +
        `<img src="${esc(a.poster_url)}" alt="${esc(a.name || "video")}">` +
        `<span class="attach-thumb-overlay" aria-hidden="true"><svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor"><polygon points="6,4 20,12 6,20"/></svg></span>` +
        `<span class="attach-thumb-badge">${esc(a.duration_fmt || "VID")}</span>` +
        rmBtn + `</div>`;
    }
    const badge = a.uploading ? "…" : extBadgeFor(a);
    const sub = a.uploading ? "Uploading…" : (a.summary || a.size_fmt || a.kind || "");
    return `<div class="attach-chip${a.uploading ? " is-uploading" : ""}" data-att-idx="${i}" title="Click to preview: ${esc(a.name || "file")}">` +
      `<span class="attach-chip-ext" data-kind="${esc(a.kind || "file")}">${esc(badge)}</span>` +
      `<span class="attach-chip-meta"><span class="attach-chip-name">${esc(a.name || "file")}</span><span class="attach-chip-sub">${esc(sub)}</span></span>` +
      rmBtn + `</div>`;
  }).join("");
}

function appendMessageMediaDom(parentEl, images, attachments) {
  const all = normalizeMsgAttachments(images, attachments);
  parentEl._attachmentsList = all;
  if (!all.length) return;
  const imgIdxList = [];
  const fileIdxList = [];
  all.forEach((a, i) => {
    if (a.kind === "image" && (a.dataUrl || a.url)) imgIdxList.push(i);
    else fileIdxList.push(i);
  });
  if (imgIdxList.length) {
    const imDiv = document.createElement("div");
    imDiv.className = "msg-images";
    imDiv.innerHTML = imgIdxList.map((i) => {
      const a = all[i];
      return `<img src="${esc(a.dataUrl || a.url)}" alt="${esc(a.name || "Attached image")}" data-msg-att-idx="${i}" title="Click to preview: ${esc(a.name || "image")}">`;
    }).join("");
    parentEl.appendChild(imDiv);
  }
  if (fileIdxList.length) {
    const fDiv = document.createElement("div");
    fDiv.className = "msg-files";
    fDiv.innerHTML = fileIdxList.map((i) => {
      const a = all[i];
      if (a.kind === "video" && a.poster_url) {
        return `<div class="attach-thumb is-video" data-msg-att-idx="${i}" title="Click to play video: ${esc(a.name || "video")}">` +
          `<img src="${esc(a.poster_url)}" alt="${esc(a.name || "video")}">` +
          `<span class="attach-thumb-overlay" aria-hidden="true"><svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor"><polygon points="6,4 20,12 6,20"/></svg></span>` +
          `<span class="attach-thumb-badge">${esc(a.duration_fmt || "VID")}</span></div>`;
      }
      return `<button type="button" class="attach-chip" data-msg-att-idx="${i}" title="Click to preview: ${esc(a.name || "file")}">` +
        `<span class="attach-chip-ext" data-kind="${esc(a.kind || "file")}">${esc(extBadgeFor(a))}</span>` +
        `<span class="attach-chip-meta"><span class="attach-chip-name">${esc(a.name || "file")}</span><span class="attach-chip-sub">${esc(a.summary || a.size_fmt || "")}</span></span>` +
        `</button>`;
    }).join("");
    parentEl.appendChild(fDiv);
  }
}

function renderAttachments() {
  renderAttachmentStrip($("attach-row"), pendingAttachments, true);
  const anyUploading = (pendingAttachments || []).some((a) => a && a.uploading);
  if (!anyUploading) {
    requestExactHeaderCtx({ immediate: true });
  }
}

async function uploadSingleFile(file) {
  const cid = activeChatId || draftId || "_unscoped";
  const resp = await fetch("/local-upload", {
    method: "POST",
    headers: {
      "Content-Type": file.type || "application/octet-stream",
      "X-Filename": encodeURIComponent(file.name || "attachment"),
      "X-Chat-Id": cid,
    },
    body: file
  });
  const j = await resp.json();
  if (!resp.ok || !j.ok) throw new Error(j.error || `HTTP ${resp.status}`);
  if (j.data_url && !j.dataUrl) j.dataUrl = j.data_url;
  return j;
}

async function addFilesToList(fileList, targetList, onUpdate) {
  const files = Array.from(fileList || []).filter(Boolean);
  if (!files.length) return;
  for (const f of files) {
    const placeholder = {
      kind: (f.type || "").startsWith("image/") ? "image" : "file",
      name: f.name || ((f.type || "").startsWith("image/") ? `pasted_${Date.now().toString(36)}.png` : "attachment"),
      size: f.size || 0,
      uploading: true,
    };
    targetList.push(placeholder);
    onUpdate();
    try {
      const uploaded = await uploadSingleFile(f);
      Object.assign(placeholder, uploaded, { uploading: false });
      onUpdate();
    } catch (err) {
      // Fallback for raster images if upload endpoint fails
      if ((f.type || "").startsWith("image/")) {
        const rd = new FileReader();
        rd.onload = () => {
          Object.assign(placeholder, { kind: "image", dataUrl: rd.result, uploading: false, summary: `${Math.round((f.size || 0) / 1024)} KB` });
          onUpdate();
        };
        rd.readAsDataURL(f);
      } else {
        const idx = targetList.indexOf(placeholder);
        if (idx >= 0) targetList.splice(idx, 1);
        onUpdate();
        toast(`Failed to attach ${placeholder.name}: ${err.message}`, "err");
      }
    }
  }
}

function extractClipboardFiles(pe) {
  const out = [];
  const dt = pe.clipboardData;
  if (!dt) return out;
  if (dt.files && dt.files.length) {
    for (const f of dt.files) out.push(f);
    return out;
  }
  for (const it of (dt.items || [])) {
    if (it.kind === "file") {
      const f = it.getAsFile();
      if (f) out.push(f);
    }
  }
  return out;
}

$("attach-btn").addEventListener("click", () => $("file-input").click());
$("file-input").addEventListener("change", (e) => {
  addFilesToList(e.target.files, pendingAttachments, renderAttachments);
  e.target.value = "";
});
$("attach-row").addEventListener("click", (e) => {
  const rm = e.target.closest("[data-rm-att]");
  if (rm) {
    e.stopPropagation();
    pendingAttachments.splice(Number(rm.dataset.rmAtt), 1);
    renderAttachments();
    return;
  }
  const card = e.target.closest("[data-att-idx]");
  if (card) {
    const idx = Number(card.dataset.attIdx);
    if (!Number.isNaN(idx) && pendingAttachments[idx] && !pendingAttachments[idx].uploading) {
      openLightbox(pendingAttachments, idx);
    }
  }
});
