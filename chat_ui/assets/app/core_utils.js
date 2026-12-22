/* PolyStudio App – Core constants, utilities, i18n helpers, event logger, error reporting & Markdown renderer */
"use strict";

const $ = (id) => document.getElementById(id);
const STORAGE_CHATS = "polystrata_soft_chats_v1";
const STORAGE_PREFS = "polystrata_soft_prefs_v1";

// Minimal emergency fallback only if /local-customizations/preview has not settled yet.
// Source of truth lives in chat_ui/prompts/*.md + chats/rules/*.md + project rules + skills!
const FALLBACK_PRESETS = {
  none: "",
  coding: "You are an autonomous senior software engineering agent with Vision and local workspace tools. Keep <think> and code in English; reply concisely in the user's language.",
  blender: "You are an autonomous Blender 5.x technical artist with Vision and workspace tools. Keep <think> in English; reply concisely in the user's language.",
};

const BUILTIN_GROUP_META = [
  {
    id: "files",
    count: 6,
    defaultTok: 1256,
    labelRu: "Файлы и сравнение",
    labelEn: "Files & Visual Compare",
    descRu: "Чтение/правка файлов, поиск по коду, просмотр папок и сравнение картинок",
    descEn: "Read/edit/write files, grep search, directory listing & side-by-side compare",
    tools: ["read_file", "list_dir", "grep_search", "write_file", "edit_file", "compare_images"],
  },
  {
    id: "terminal",
    count: 4,
    defaultTok: 900,
    labelRu: "Терминал и проверка",
    labelEn: "Terminal & Verification",
    descRu: "PowerShell/cmd команды, проверка синтаксиса, рендер HTML в Chrome и скриншот экрана",
    descEn: "PowerShell/cmd execution, instant syntax verification, headless HTML preview & screen capture",
    tools: ["run_command", "verify_code", "preview_html", "capture_screen"],
  },
  {
    id: "web",
    count: 6,
    defaultTok: 1040,
    labelRu: "Веб-поиск и сеть",
    labelEn: "Web Search & Fetch",
    descRu: "Поиск в сети и новостях, загрузка страниц, поиск/просмотр картинок, скачивание и HTTP API",
    descEn: "Web & news search, page fetch, image search/view, safe downloads & HTTP API requests",
    tools: ["web_search", "web_fetch", "web_image_search", "web_view_image", "web_download", "web_api_request"],
  },
];
const BUILTIN_GROUP_IDS = BUILTIN_GROUP_META.map((g) => g.id);
const DEFAULT_TOOLS_BY_MODE = {
  coding:    { builtin: ["files", "terminal", "web"], mcp: [] },
  blender3d: { builtin: ["files", "web"], mcp: ["blender"] },
};

/* ===== Utilities & i18n ===== */
const t = (k, vars) => (window.PolyI18n ? window.PolyI18n.t(k, vars) : k);
const isRu = () => (!window.PolyI18n || window.PolyI18n.getLang() === "ru");
const unitGib = () => (window.PolyI18n ? window.PolyI18n.unitGib() : "ГиБ");
const unitMib = () => (window.PolyI18n ? window.PolyI18n.unitMib() : "МиБ");
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmt(n, d = 0) {
  if (n == null || Number.isNaN(Number(n))) return "–";
  return Number(n).toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d });
}
function gb(bytes, d = 1) {
  return bytes == null ? "–" : (bytes / (1024 ** 3)).toFixed(d);
}
function estTokens(text) {
  if (!text) return 0;
  return Math.max(1, Math.round(text.length / 3.8));
}
function fmtK(n) {
  if (n >= 1000000) return (n / 1000000).toFixed(2) + "M";
  if (n >= 1000) return (n / 1000).toFixed(1) + "K";
  return String(Math.round(n || 0));
}
function isNearBottom(el, threshold = 64) {
  return (el.scrollHeight - el.scrollTop - el.clientHeight) <= threshold;
}
function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = msg;
  $("toast-box").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function polySaveAs({ path = "", url = "", dataUrl = "", contentText = null, filename = "" } = {}) {
  try {
    const payload = { filename: filename || "", title: isRu() ? "Сохранить файл" : "Save File" };
    if (path) payload.path = path;
    else if (dataUrl) payload.data_url = dataUrl;
    else if (url) {
      if (/^data:/i.test(url)) payload.data_url = url;
      else payload.url = url;
    } else if (contentText != null) {
      payload.content_text = String(contentText);
    } else {
      return false;
    }
    const r = await fetch("/local-fs/save-as", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const j = await r.json();
    if (!r.ok || !j.ok) throw new Error(j.error || `HTTP ${r.status}`);
    if (j.cancelled) return false;
    toast(
      isRu() ? `Сохранено: ${j.name || filename}` : `Saved: ${j.name || filename}`,
      "ok",
    );
    return true;
  } catch (err) {
    toast(
      isRu() ? `Не удалось сохранить: ${err.message}` : `Save failed: ${err.message}`,
      "err",
    );
    return false;
  }
}
window.polySaveAs = polySaveAs;

/* ===== Live Event Logger ===== */
const eventLog = [];
function addLog(tag, message) {
  const ts = new Date().toLocaleTimeString();
  eventLog.push({ ts, tag, message });
  if (eventLog.length > 400) eventLog.shift();
  $("log-tab-count").textContent = `(${eventLog.length})`;
  const box = $("log-box");
  const stick = isNearBottom(box, 50);
  const line = document.createElement("div");
  line.className = "log-line";
  line.innerHTML = `<span class="log-ts">${esc(ts)}</span><span class="log-tag ${esc(tag)}">[${esc(tag.toUpperCase())}]</span><span>${esc(message)}</span>`;
  box.appendChild(line);
  if (box.children.length > 400) box.firstChild.remove();
  if (stick) box.scrollTop = box.scrollHeight;
}
$("log-clear-btn").addEventListener("click", () => {
  eventLog.length = 0;
  $("log-box").innerHTML = "";
  $("log-tab-count").textContent = "";
});
$("log-copy-btn").addEventListener("click", () => {
  const txt = eventLog.map((e) => `${e.ts} [${e.tag.toUpperCase()}] ${e.message}`).join("\n");
  navigator.clipboard.writeText(txt);
  toast("Log copied to clipboard", "ok");
});


/* ===== Browser Error Reporting to webchat.log ===== */
function reportUiErr(type, message) {
  addLog("err", `${type}: ${message}`);
  try {
    fetch("/ui-log", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ type, message: String(message).slice(0, 1000) })
    }).catch(() => {});
  } catch {}
}
window.addEventListener("error", (e) => reportUiErr("window.error", `${e.message} (${e.filename}:${e.lineno})`));
window.addEventListener("unhandledrejection", (e) => reportUiErr("unhandledrejection", e.reason?.message || String(e.reason)));

/* ===== Theme Management (delegated to Antigravity-style PolySettingsUI) ===== */
$("theme-toggle").addEventListener("click", () => {
  if (window.PolySettingsUI && typeof window.PolySettingsUI.toggleQuickTheme === "function") {
    window.PolySettingsUI.toggleQuickTheme();
  }
});

/* ===== Safe Markdown Renderer (Handles Unclosed Streaming Fences & Optional Invisible Source Line Map!) ===== */
function renderMarkdown(raw, opts = null) {
  if (!raw) return "";
  const track = !!(opts && opts.sourceLines);
  const baseLine = Math.max(1, Number(opts && opts.baseLine) || 1);
  const srcAttr = (s, e) => (track ? ` data-src-start="${baseLine + s}" data-src-end="${baseLine + e}"` : "");

  const fmtInline = (rawSeg) => {
    let s = esc(rawSeg);
    const inlines = [];
    s = s.replace(/`([^`\n]+)`/g, (_, c) => {
        const idx = inlines.length;
        inlines.push(`<code>${c}</code>`);
        return `\u0000INL_${idx}\u0000`;
      });
      return s
        .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
        .replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>")
        .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener" style="color:var(--accent)">$1</a>')
        .replace(/\u0000INL_(\d+)\u0000/g, (_, k) => inlines[Number(k)] || "");
    };

    const rawLines = String(raw).split(/\r?\n/);
    const out = [];
    let i = 0;

    while (i < rawLines.length) {
      const ln = rawLines[i];
      if (!ln.trim()) { i++; continue; }

      // Fenced code block (complete or streaming unclosed)
      const fm = ln.match(/^\s*```([a-zA-Z0-9_+#.-]*)\s*$/);
    if (fm) {
      const startI = i;
      const lang = fm[1] || "";
      i++;
      const codeLines = [];
      let closed = false;
      while (i < rawLines.length) {
        if (/^\s*```\s*$/.test(rawLines[i])) { closed = true; break; }
          codeLines.push(rawLines[i]);
          i++;
        }
        const endI = closed ? i : (rawLines.length - 1);
        if (closed) i++;
        const label = (lang ? esc(lang) : "code") + (closed ? "" : " (streaming…)");
        out.push(
          `<div class="code-wrap"${srcAttr(startI, endI)}><div class="code-head"><span>${label}</span>` +
          `<button type="button" class="btn btn-ghost copy-code-btn" style="padding:2px 7px; font-size:11.5px;">${esc(t("chat.copy"))}</button></div>` +
          `<pre><code>${esc(codeLines.join("\n"))}</code></pre></div>`
        );
        continue;
      }

      const hm = ln.match(/^(#{1,4})\s+(.*)$/);
      if (hm) {
        out.push(`<h${hm[1].length}${srcAttr(i, i)}>${fmtInline(hm[2])}</h${hm[1].length}>`);
        i++;
        continue;
      }

      if (ln.includes("|") && i + 1 < rawLines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(rawLines[i + 1])) {
        const parseRow = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
        const tStart = i;
        const head = parseRow(ln);
        i += 2;
        const rows = [];
        while (i < rawLines.length && rawLines[i].includes("|") && rawLines[i].trim()) {
          rows.push({ idx: i, cells: parseRow(rawLines[i]) });
          i++;
        }
        const tEnd = Math.max(tStart + 1, i - 1);
        out.push(
          `<table${srcAttr(tStart, tEnd)}><thead><tr${srcAttr(tStart, tStart)}>${head.map((c) => `<th>${fmtInline(c)}</th>`).join("")}</tr></thead>` +
          `<tbody>${rows.map((r) => `<tr${srcAttr(r.idx, r.idx)}>${r.cells.map((c) => `<td>${fmtInline(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`
        );
        continue;
      }

      if (/^\s*>/.test(ln)) {
        const qStart = i;
        const q = [];
        while (i < rawLines.length && /^\s*>/.test(rawLines[i])) {
          const body = fmtInline(rawLines[i].replace(/^\s*>\s?/, ""));
          q.push(track ? `<span${srcAttr(i, i)}>${body}</span>` : body);
          i++;
        }
        out.push(`<blockquote${srcAttr(qStart, i - 1)}>${q.join("<br>")}</blockquote>`);
        continue;
      }

      if (/^\s*[-*]\s+/.test(ln)) {
        const lStart = i;
        const items = [];
        while (i < rawLines.length && /^\s*[-*]\s+/.test(rawLines[i])) {
          items.push(`<li${srcAttr(i, i)}>${fmtInline(rawLines[i].replace(/^\s*[-*]\s+/, ""))}</li>`);
          i++;
        }
        out.push(`<ul${srcAttr(lStart, i - 1)}>${items.join("")}</ul>`);
        continue;
      }

      if (/^\s*\d+\.\s+/.test(ln)) {
        const lStart = i;
        const items = [];
        while (i < rawLines.length && /^\s*\d+\.\s+/.test(rawLines[i])) {
          items.push(`<li${srcAttr(i, i)}>${fmtInline(rawLines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
          i++;
        }
        out.push(`<ol${srcAttr(lStart, i - 1)}>${items.join("")}</ol>`);
        continue;
      }

      const pStart = i;
      const p = [];
      while (
        i < rawLines.length
        && rawLines[i].trim()
        && !/^\s*```/.test(rawLines[i])
      && !/^(#{1,4}\s|\s*>|\s*[-*]\s+|\s*\d+\.\s+)/.test(rawLines[i])
      && !(rawLines[i].includes("|") && i + 1 < rawLines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(rawLines[i + 1]))
    ) {
      const lineHtml = fmtInline(rawLines[i]);
      p.push(track ? `<span${srcAttr(i, i)}>${lineHtml}</span>` : lineHtml);
      i++;
    }
    if (p.length) {
      out.push(`<p${srcAttr(pStart, i - 1)}>${p.join("<br>")}</p>`);
    } else {
      i++;
    }
  }

  return out.join("");
}
