(() => {
  "use strict";

  const STORAGE_PROJECTS = "polystrata_projects_v1";
  const STORAGE_AUX = "polystrata_aux_state_v1";
  const DIFF_RE = /\(\+(\d+)\s+-(\d+)\)(?:\s+\[diff:([a-zA-Z0-9_-]+)\])?/;
  const ABS_FILE_RE = /^[A-Za-z]:\\[^\r\n"'<>|*?]+?\.[A-Za-z0-9]{1,8}(?:#L\d+(?:-\d+)?)?$/;
  const DEFAULT_PROJECTS = [];

  const t = (k, vars) => (window.PolyI18n ? window.PolyI18n.t(k, vars) : k);
  const isRu = () => (!window.PolyI18n || window.PolyI18n.getLang() === "ru");
  const pluralRu = (n, one, few, many) => (window.PolyI18n ? window.PolyI18n.pluralRu(n, one, few, many) : (n === 1 ? one : many));

  const FOLDER_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>`;
  const FOLDER_OPEN_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M2 6a2 2 0 0 1 2-2h5l2 2h9a2 2 0 0 1 2 2v2H2V6z"/><path d="M2 10h20l-2 9a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2l-2-9z"/></svg>`;

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function baseName(p) {
    if (!p) return "";
    return String(p).replace(/[\\/]+$/, "").split(/[\\/]/).pop() || String(p);
  }
  function extOf(p) {
    const b = baseName(p);
    const i = b.lastIndexOf(".");
    return i > 0 ? b.slice(i).toLowerCase() : "";
  }
  function fmtAge(ts) {
    if (!ts) return "";
    const diff = Math.max(0, Math.floor((Date.now() - ts) / 1000));
    const ru = isRu();
    if (diff < 60) return ru ? "сейчас" : "now";
    if (diff < 3600) return `${Math.floor(diff / 60)}${ru ? "м" : "m"}`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}${ru ? "ч" : "h"}`;
    return `${Math.floor(diff / 86400)}${ru ? "д" : "d"}`;
  }
  function iconForFile(pathOrExt, fallbackKind = "file") {
    const raw = typeof pathOrExt === "string" ? pathOrExt : "";
    const ext = raw.includes(".") ? extOf(raw) : raw.toLowerCase();
    if ([".py", ".pyw", ".ipynb"].includes(ext)) return { cls: "ag-ico-py", txt: "PY" };
    if ([".html", ".htm", ".css", ".scss", ".js", ".mjs", ".ts", ".tsx", ".jsx"].includes(ext)) return { cls: "ag-ico-web", txt: "</>" };
    if ([".json", ".jsonl", ".yaml", ".yml", ".toml", ".xml"].includes(ext)) return { cls: "ag-ico-json", txt: "{}" };
    if ([".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".tiff", ".svg", ".mp4", ".mkv", ".webm", ".mov"].includes(ext)) return { cls: "ag-ico-img", txt: "IMG" };
    if ([".blend", ".stl", ".obj", ".fbx", ".glb", ".gltf", ".3mf"].includes(ext)) return { cls: "ag-ico-bl", txt: "3D" };
    if (fallbackKind === "cmd") return { cls: "ag-ico-cmd", txt: ">_" };
    if (fallbackKind === "web") return { cls: "ag-ico-web", txt: "W" };
    if (fallbackKind === "blender") return { cls: "ag-ico-bl", txt: "BL" };
    if (fallbackKind === "img") return { cls: "ag-ico-img", txt: "IMG" };
    const clean = ext.replace(/^\./, "").slice(0, 3).toUpperCase();
    return { cls: "ag-ico-file", txt: clean || "F" };
  }

  const STREAM_PREVIEW_STR_KEYS = new Set([
    "path", "file_path", "filepath", "target_file", "target",
    "left_path", "command", "query", "url", "window_title",
  ]);
  const STREAM_PREVIEW_NUM_KEYS = new Set(["start_line", "end_line", "start_sec"]);
  const STREAM_PREVIEW_BOOL_KEYS = new Set(["list_windows"]);

  function extractStreamingArgsPreview(raw) {
    if (!raw || typeof raw !== "string") return null;
    const s = raw;
    const n = s.length;
    let i = 0;
    while (i < n && s[i] !== "{") i++;
    if (i >= n) return null;

    const out = {};
    let foundAny = false;
    let depth = 0;
    let expectKey = false;
    let curKey = null;

    const readJsonString = () => {
      const start = i;
      i++;
      while (i < n) {
        const ch = s[i];
        if (ch === "\\") {
          i += 2;
          continue;
        }
        if (ch === '"') {
          i++;
          try {
            return { ok: true, val: JSON.parse(s.slice(start, i)) };
          } catch {
            return { ok: true, val: s.slice(start + 1, i - 1) };
          }
        }
        i++;
      }
      return { ok: false, val: null };
    };

    while (i < n) {
      const ch = s[i];
      if (ch === " " || ch === "\t" || ch === "\r" || ch === "\n") { i++; continue; }
      if (ch === "{") {
        if (depth === 1) curKey = null;
        depth++;
        if (depth === 1) { expectKey = true; curKey = null; }
        i++;
        continue;
      }
      if (ch === "}") {
        if (depth === 1) break;
        depth = Math.max(0, depth - 1);
        i++;
        continue;
      }
      if (ch === "[") {
        if (depth === 1) curKey = null;
        depth++;
        i++;
        continue;
      }
      if (ch === "]") {
        depth = Math.max(0, depth - 1);
        i++;
        continue;
      }
      if (ch === ",") {
        if (depth === 1) { expectKey = true; curKey = null; }
        i++;
        continue;
      }
      if (ch === ":") {
        if (depth === 1) expectKey = false;
        i++;
        continue;
      }
      if (ch === '"') {
        const strRes = readJsonString();
        if (!strRes.ok) break;
        if (depth === 1) {
          if (expectKey) {
            curKey = strRes.val;
            expectKey = false;
          } else if (curKey != null) {
            if (STREAM_PREVIEW_STR_KEYS.has(curKey) && typeof strRes.val === "string" && strRes.val.trim()) {
              out[curKey] = strRes.val;
              foundAny = true;
            }
            curKey = null;
          }
        }
        continue;
      }
      const start = i;
      while (i < n && !/[\s,}\]]/.test(s[i])) i++;
      const tok = s.slice(start, i);
      const terminated = i < n;
      if (depth === 1 && !expectKey && curKey != null && terminated) {
        if (STREAM_PREVIEW_NUM_KEYS.has(curKey)) {
          const num = Number(tok);
          if (Number.isFinite(num)) { out[curKey] = num; foundAny = true; }
        } else if (STREAM_PREVIEW_BOOL_KEYS.has(curKey)) {
          if (tok === "true") { out[curKey] = true; foundAny = true; }
          else if (tok === "false") { out[curKey] = false; foundAny = true; }
        }
        curKey = null;
      }
    }
    return foundAny ? out : null;
  }

  function parseToolInfo(ev) {
    const rawName = String(ev.name || ev.tool || "");
    let server = String(ev.server || "").toLowerCase();
    let tool = String(ev.tool || "");
    if (!tool && rawName.includes("__")) {
      const idx = rawName.indexOf("__");
      server = server || rawName.slice(0, idx).toLowerCase();
      tool = rawName.slice(idx + 2);
    } else if (!tool) {
      tool = rawName;
    }
    const args = (ev.arguments && typeof ev.arguments === "object")
      ? ev.arguments
      : ((ev._streamArgs && typeof ev._streamArgs === "object") ? ev._streamArgs : {});
    const txt = String(ev.text || "");
    const dm = txt.match(DIFF_RE);
    const diff = dm ? { added: Number(dm[1]), removed: Number(dm[2]), id: dm[3] || "" } : null;
    const isReadyWait = !!(ev._argsReady && ev.event === "start" && ev.ok === undefined);
    const isRunning = ev.ok === undefined && (isReadyWait || String(ev.status || "").includes("…"));
    const isDenied = !!ev.denied;
    const isErr = ev.ok === false && !ev.skipped && !isDenied;
    const dur = ev.ms != null ? `${(ev.ms / 1000).toFixed(1)}s` : "";

    const isStr = (v) => typeof v === "string" && v.trim().length > 0;
    const isBlenderTool = server === "blender" || tool === "look" || tool === "execute_blender_code" || tool === "get_scene_info";
    const path = isStr(args.path)
      ? args.path
      : (isStr(args.file_path) ? args.file_path
        : (isStr(args.filepath) ? args.filepath
          : (isStr(args.target_file) ? args.target_file
            : (!isBlenderTool && isStr(args.target) ? args.target : (isStr(args.left_path) ? args.left_path : "")))));
    const bname = baseName(path);
    const images = (ev.images || []).map((im) => (typeof im === "string" ? im : (im.url || im.src || ""))).filter(Boolean);

    let verb = tool;
    let target = bname || "";
    let range = "";
    let ico = iconForFile(path || "", server === "blender" ? "blender" : server === "web" ? "web" : "file");
    let svgKind = path ? "" : (server === "blender" ? "model3d" : server === "web" ? "web" : "file");
    let category = "other";
    let clickKind = "detail";

    if (tool === "read_file") {
      category = "explore";
      verb = isRunning ? t("act.reading") : t("act.analyzed");
      const isImg = [".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".tiff", ".tif", ".ico"].includes(extOf(path)) || images.length > 0;
      if (args.start_line || args.end_line) range = `#L${args.start_line || 1}${args.end_line ? "-" + args.end_line : ""}`;
      else if (args.start_sec != null) range = `@${args.start_sec}s`;
      clickKind = isImg ? "image" : "code";
    } else if (tool === "list_dir") {
      category = "explore";
      verb = isRunning ? t("act.listing") : t("act.listed");
      target = bname || path || (isRu() ? "папка" : "directory");
      ico = { cls: "ag-ico-file", txt: "DIR" };
      svgKind = "folder";
    } else if (tool === "grep_search") {
      category = "explore";
      verb = isRunning ? t("act.searching") : t("act.searched");
      target = args.query ? `"${args.query}"${bname ? (isRu() ? " в " : " in ") + bname : ""}` : (bname || "workspace");
      ico = { cls: "ag-ico-file", txt: "FF" };
      svgKind = "search";
    } else if (tool === "edit_file") {
      category = "edit";
      verb = isRunning ? t("act.editing") : t("act.edited");
      clickKind = diff?.id ? "diff" : "code";
    } else if (tool === "write_file") {
      category = "edit";
      const created = txt.startsWith("Created ");
      verb = isRunning ? t("act.writingFile") : (created ? t("act.created") : t("act.updated"));
      clickKind = diff?.id ? "diff" : "code";
    } else if (tool === "run_command") {
      category = "cmd";
      verb = isRunning ? t("act.runningCmd") : t("act.ranCmd");
      const cmd = String(args.command || "").trim().replace(/\s+/g, " ");
      target = cmd ? (cmd.length > 64 ? cmd.slice(0, 64) + "…" : cmd) : "shell";
      ico = iconForFile("", "cmd");
      svgKind = "cmd";
    } else if (tool === "verify_code") {
      category = "verify";
      verb = isRunning ? t("act.verifying") : t("act.verified");
      ico = { cls: "ag-ico-cmd", txt: "✓" };
      svgKind = "check";
      clickKind = "detail";
    } else if (tool === "preview_html") {
      category = "vision";
      verb = isRunning ? t("act.rendering") : t("act.previewed");
      target = bname || String(args.target || "HTML");
      ico = iconForFile("", "img");
      svgKind = "image";
      clickKind = images.length ? "image" : "detail";
    } else if (tool === "capture_screen") {
      category = "vision";
      verb = isRunning ? t("act.capturing") : t("act.captured");
      target = args.list_windows ? (isRu() ? "список окон" : "window list") : (args.window_title ? `"${args.window_title}"` : (isRu() ? "экран" : "desktop screen"));
      ico = iconForFile("", "img");
      svgKind = "image";
      clickKind = images.length ? "image" : "detail";
    } else if (tool === "compare_images" || tool === "compare_side_by_side") {
      category = "vision";
      verb = isRunning ? t("act.comparing") : t("act.compared");
      target = bname || (isRu() ? "сравнение изображений" : "side-by-side images");
      ico = iconForFile("", "img");
      svgKind = "image";
      clickKind = images.length ? "image" : "detail";
    } else if (server === "web" || tool.startsWith("search_") || tool.startsWith("web_") || tool === "fetch_webpage" || tool === "inspect_image") {
      category = "web";
      verb = (tool === "inspect_image" || tool === "web_view_image") ? (isRunning ? t("act.inspecting") : t("act.inspected"))
        : (tool === "fetch_webpage" || tool === "web_fetch") ? (isRunning ? t("act.fetching") : t("act.fetched"))
        : tool === "web_image_search" ? t("act.searchImg")
        : tool === "web_news" ? t("act.searchNews")
        : tool === "web_download" ? (isRunning ? t("act.downloading") : t("act.downloaded"))
        : tool === "web_api_request" ? t("act.apiReq")
        : t("act.searchWeb");
      target = String(args.query || args.url || "");
      if (target.length > 62) target = target.slice(0, 62) + "…";
      ico = (tool === "inspect_image" || tool === "web_view_image") ? iconForFile("", "img") : iconForFile("", "web");
      svgKind = (tool === "inspect_image" || tool === "web_view_image") ? "image" : "web";
      clickKind = images.length ? "image" : "detail";
    } else if (server === "blender" || tool === "look" || tool === "execute_blender_code" || tool === "get_scene_info") {
      category = tool === "look" ? "vision" : "blender";
      verb = tool === "look" ? t("act.lookedAt") : tool === "execute_blender_code" ? t("act.blenderScript") : tool;
      const lookTargets = Array.isArray(args.target)
        ? args.target.filter((x) => typeof x === "string" && x).slice(0, 3).join(", ")
        : (typeof args.target === "string" ? args.target : "");
      target = tool === "look"
        ? (args.shading
            ? `viewport (${args.shading}${lookTargets ? ": " + lookTargets : ""})`
            : (lookTargets ? `viewport (${lookTargets})` : "Blender viewport"))
        : "";
      ico = tool === "look" ? iconForFile("", "img") : iconForFile("", "blender");
      svgKind = tool === "look" ? "image" : "model3d";
      clickKind = images.length ? "image" : "detail";
    }

    if (isDenied) {
      category = "denied";
      verb = isRu() ? "Заблокировано" : "Blocked";
      clickKind = "detail";
    }
    return {
      server, tool, args, txt, diff, isRunning, isReadyWait, isDenied, isErr, dur, path, bname, images,
      verb, target, range, ico, svgKind, category, clickKind,
    };
  }

  function summarizeActionGroup(events) {
    const counts = { explore: 0, edit: 0, cmd: 0, verify: 0, vision: 0, web: 0, blender: 0, denied: 0, other: 0 };
    const uniqFiles = { explore: new Set(), edit: new Set(), verify: new Set() };
    for (const ev of events) {
      const info = parseToolInfo(ev);
      counts[info.category] = (counts[info.category] || 0) + 1;
      if (uniqFiles[info.category]) {
        const key = String(info.path || info.bname || "").trim().replace(/\//g, "\\").toLowerCase();
        uniqFiles[info.category].add(key || `__anon_${counts[info.category]}`);
      }
    }
    const parts = [];
    const expN = uniqFiles.explore.size || counts.explore;
    const editN = uniqFiles.edit.size || counts.edit;
    const verN = uniqFiles.verify.size || counts.verify;
    if (isRu()) {
      if (counts.explore) {
        const v = expN === 1 ? "изучен" : "изучено";
        parts.push(`${v} ${expN} ${pluralRu(expN, "файл", "файла", "файлов")}`);
      }
      if (counts.edit) {
        const v = editN === 1 ? "изменён" : "изменено";
        const extra = counts.edit > editN ? ` (${counts.edit} ${pluralRu(counts.edit, "правка", "правки", "правок")})` : "";
        parts.push(`${v} ${editN} ${pluralRu(editN, "файл", "файла", "файлов")}${extra}`);
      }
      if (counts.cmd) {
        const v = counts.cmd === 1 ? "выполнена" : "выполнено";
        parts.push(`${v} ${counts.cmd} ${pluralRu(counts.cmd, "команда", "команды", "команд")}`);
      }
      if (counts.verify) {
        const v = verN === 1 ? "проверен" : "проверено";
        parts.push(`${v} ${verN} ${pluralRu(verN, "файл", "файла", "файлов")}`);
      }
      if (counts.vision) parts.push(`осмотрено ${counts.vision} ${pluralRu(counts.vision, "кадр", "кадра", "кадров")}`);
      if (counts.web) parts.push(`${counts.web} ${pluralRu(counts.web, "веб-запрос", "веб-запроса", "веб-запросов")}`);
      if (counts.blender) parts.push(`${counts.blender} ${pluralRu(counts.blender, "шаг", "шага", "шагов")} Blender`);
      if (counts.denied) parts.push(`заблокировано ${counts.denied}`);
      if (counts.other && !parts.length) parts.push(`${counts.other} ${pluralRu(counts.other, "вызов", "вызова", "вызовов")}`);
    } else {
      if (counts.explore) parts.push(expN === 1 ? "explored 1 file" : `explored ${expN} files`);
      if (counts.edit) {
        const extra = counts.edit > editN ? ` (${counts.edit} edits)` : "";
        parts.push((editN === 1 ? "edited 1 file" : `edited ${editN} files`) + extra);
      }
      if (counts.cmd) parts.push(counts.cmd === 1 ? "ran 1 command" : `ran ${counts.cmd} commands`);
      if (counts.verify) parts.push(verN === 1 ? "verified 1 file" : `verified ${verN} files`);
      if (counts.vision) parts.push(counts.vision === 1 ? "inspected 1 view" : `inspected ${counts.vision} views`);
      if (counts.web) parts.push(counts.web === 1 ? "searched web" : `${counts.web} web calls`);
      if (counts.blender) parts.push(counts.blender === 1 ? "ran Blender action" : `${counts.blender} Blender actions`);
      if (counts.denied) parts.push(`${counts.denied} blocked`);
      if (counts.other && !parts.length) parts.push(`${counts.other} tool call${counts.other > 1 ? "s" : ""}`);
    }
    if (!parts.length) return t("act.agentActions");
    const s = parts.join(", ");
    return s.charAt(0).toUpperCase() + s.slice(1);
  }

  window.AgUI = {
    init(ctx) {
      const $ = (id) => document.getElementById(id);
      let projects = [];
      let openProjects = new Set();
      let searchQuery = "";
      let auxState = { open: false, width: 520, expanded: false, activeTab: "overview", fsPath: "", miniSidebar: false };
      let dynTabs = []; // dynamic open tabs: { id, kind, title, data }
      let openToolTabs = new Set(); // which built-in tool tabs ('review'|'files'|'terminal'|'tasks') are pinned open
      let diffCache = new Map();
      let termLog = []; // [{ cwd, cmd, stdout, stderr, ok }]
      let termHist = [];
      let termHistIdx = -1;
      let termCwd = "";
      let termChatId = "";
      let termRunning = false;
      let fsRootsCache = { home: "", chat_dir: "", quick: [] };
      let fsExpanded = new Set();
      let fsChildrenCache = new Map();
      let fsFilterText = "";
      let bgTasks = [];
      let bgTasksTimer = null;

      // Conversation navigation history (Back <- / Forward ->)
      let navHistory = [];
      let navCursor = -1;
      let skipNextNavPush = false;

      try {
        const savedAux = JSON.parse(localStorage.getItem(STORAGE_AUX) || "{}");
        if (savedAux && typeof savedAux === "object") {
          auxState.open = !!savedAux.open;
          if (savedAux.width) auxState.width = Math.max(292, Number(savedAux.width) || 520);
          auxState.expanded = !!savedAux.expanded;
          auxState.miniSidebar = !!savedAux.miniSidebar;
        }
      } catch {}
      try {
        const savedProj = JSON.parse(localStorage.getItem(STORAGE_PROJECTS) || "null");
        if (Array.isArray(savedProj)) projects = savedProj;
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

      function saveAuxState() {
        try { localStorage.setItem(STORAGE_AUX, JSON.stringify(auxState)); } catch {}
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
              projects = list;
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
          const path = ($("proj-path-input").value || "").trim();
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

      /* ===== Antigravity 2.0 Right Workspace Pane (Overview / Review / Files / Terminal / Tasks / Rich Viewers) ===== */
      const auxPane = $("aux-pane");
      const auxResizer = $("aux-resizer");
      const auxTablist = $("aux-tablist");
      const auxBody = $("aux-body");

      // Crisp Antigravity-style SVG icon set (zero clunky text boxes!)
      function svgIcon(kind, size = 15) {
        const s = `width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"`;
        switch (kind) {
          case "overview": return `<svg ${s}><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>`;
          case "review": return `<svg ${s}><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="9" y1="13" x2="15" y2="13"/><line x1="12" y1="10" x2="12" y2="16"/></svg>`;
          case "files": return `<svg ${s}><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>`;
          case "terminal": return `<svg ${s}><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>`;
          case "tasks": return `<svg ${s}><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 9h6"/><path d="M7 13h10"/><path d="M7 17h4"/></svg>`;
          case "folder": return `<svg ${s} style="color:#c9a66b;"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>`;
          case "folder-open": return `<svg ${s} style="color:#d6b479;"><path d="M2 6a2 2 0 0 1 2-2h5l2 2h9a2 2 0 0 1 2 2v2H2V6z"/><path d="M2 10h20l-2 9a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2l-2-9z"/></svg>`;
          case "pdf": return `<svg ${s} style="color:#d96c6c;"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><path d="M9 15h6"/><path d="M9 11h3"/></svg>`;
          case "docx": return `<svg ${s} style="color:#6b9be0;"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="14" y2="17"/></svg>`;
          case "table": return `<svg ${s} style="color:#6eb08c;"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="3" y1="9" x2="21" y2="9"/><line x1="3" y1="15" x2="21" y2="15"/><line x1="9" y1="3" x2="9" y2="21"/></svg>`;
          case "pptx": return `<svg ${s} style="color:#d4905c;"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>`;
          case "image": return `<svg ${s} style="color:#b492d9;"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>`;
          case "video": return `<svg ${s} style="color:#c787b8;"><rect x="2" y="4" width="20" height="16" rx="2"/><polygon points="10 9 15 12 10 15 10 9"/></svg>`;
          case "audio": return `<svg ${s} style="color:#d4a359;"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>`;
          case "zip": return `<svg ${s} style="color:#c7a86b;"><path d="M21 8v13H3V8"/><path d="M1 3h22v5H1z"/><path d="M10 12h4"/></svg>`;
          case "py": return `<svg ${s} style="color:#42b883;"><path d="M12 2c-3 0-4 1.3-4 3v2h5v1H7c-2 0-3.5 1.3-3.5 4s1.5 4 3.5 4h2v-2.5c0-1.6 1.3-2.5 3-2.5h4c1.5 0 2.5-1 2.5-2.5V5c0-1.7-1.5-3-4-3z"/><circle cx="10.2" cy="5.2" r="0.8" fill="currentColor"/><path d="M12 22c3 0 4-1.3 4-3v-2h-5v-1h6c2 0 3.5-1.3 3.5-4s-1.5-4-3.5-4h-2v2.5c0 1.6-1.3 2.5-3 2.5H8c-1.5 0-2.5 1-2.5 2.5V19c0 1.7 1.5 3 4 3z"/><circle cx="13.8" cy="18.8" r="0.8" fill="currentColor"/></svg>`;
          case "js": return `<svg ${s} style="color:#d9a94c;"><rect x="3" y="3" width="18" height="18" rx="3"/><path d="M10 15.5c0 1.2-.7 2-1.8 2-.8 0-1.4-.4-1.7-1"/><path d="M10 9v6.5"/><path d="M17.2 10.6c-.4-.7-1.1-1.1-2-1.1-1.2 0-2 .7-2 1.7 0 2.1 4.2 1.4 4.2 4.1 0 1.3-1 2.2-2.4 2.2-1.2 0-2.1-.6-2.5-1.5"/></svg>`;
          case "web": return `<svg ${s} style="color:#5c9be0;"><circle cx="12" cy="12" r="9"/><line x1="3" y1="12" x2="21" y2="12"/><path d="M12 3a13 13 0 0 1 0 18"/><path d="M12 3a13 13 0 0 0 0 18"/></svg>`;
          case "cmd": return `<svg ${s} style="color:#5eb88a;"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>`;
          case "check": return `<svg ${s} style="color:#5eb88a;"><polyline points="20 6 9 17 4 12"/></svg>`;
          case "code": return `<svg ${s} style="color:#7fa7e0;"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>`;
          case "md": return `<svg ${s} style="color:#8cb4e0;"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><path d="M8 13h8"/><path d="M8 17h5"/></svg>`;
          case "json": return `<svg ${s} style="color:#c7b16b;"><path d="M8 3H7a2 2 0 0 0-2 2v5a2 2 0 0 1-2 2 2 2 0 0 1 2 2v5a2 2 0 0 0 2 2h1"/><path d="M16 3h1a2 2 0 0 1 2 2v5a2 2 0 0 0 2 2 2 2 0 0 0-2 2v5a2 2 0 0 1-2 2h-1"/></svg>`;
          case "model3d": return `<svg ${s} style="color:#6bb8b8;"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/></svg>`;
          case "dots": return `<svg ${s}><circle cx="12" cy="5" r="1.3" fill="currentColor"/><circle cx="12" cy="12" r="1.3" fill="currentColor"/><circle cx="12" cy="19" r="1.3" fill="currentColor"/></svg>`;
          case "refresh": return `<svg ${s}><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>`;
          case "sidebar": return `<svg ${s}><line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/></svg>`;
          case "copy": return `<svg ${s}><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`;
          case "download": return `<svg ${s}><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>`;
          case "search": return `<svg ${s}><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>`;
          case "external": return `<svg ${s}><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>`;
          case "plus": return `<svg ${s}><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>`;
          case "chev": return `<svg ${s}><polyline points="9 18 15 12 9 6"/></svg>`;
          default: return `<svg ${s} style="color:var(--ink-muted);"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>`;
        }
      }

      function fileSvgKind(pathOrName, isDir = false, isOpen = false) {
        if (isDir) return isOpen ? "folder-open" : "folder";
        const ext = extOf(pathOrName || "");
        if (ext === ".pdf") return "pdf";
        if ([".docx", ".doc", ".odt", ".rtf"].includes(ext)) return "docx";
        if ([".xlsx", ".xls", ".csv", ".tsv"].includes(ext)) return "table";
        if ([".pptx", ".ppt"].includes(ext)) return "pptx";
        if ([".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".ico", ".avif"].includes(ext)) return "image";
        if ([".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"].includes(ext)) return "video";
        if ([".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac"].includes(ext)) return "audio";
        if ([".zip", ".7z", ".rar", ".tar", ".gz"].includes(ext)) return "zip";
        if ([".md", ".markdown"].includes(ext)) return "md";
        if ([".json", ".jsonl", ".yaml", ".yml", ".toml", ".xml"].includes(ext)) return "json";
        if ([".blend", ".stl", ".obj", ".fbx", ".glb", ".gltf", ".3mf"].includes(ext)) return "model3d";
        if ([".py", ".pyw", ".ipynb"].includes(ext)) return "py";
        if ([".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"].includes(ext)) return "js";
        if ([".html", ".htm", ".css", ".scss", ".less"].includes(ext)) return "web";
        if ([".c", ".cpp", ".h", ".hpp", ".cs", ".go", ".rs", ".java", ".ps1", ".sh", ".bat", ".sql"].includes(ext)) return "code";
        return "file";
      }

      function isAbsWinPath(p) {
        return typeof p === "string" && /^[A-Za-z]:\\/.test(p.trim());
      }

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
        if (cid !== termChatId) {
          termChatId = cid;
          termCwd = isAbsWinPath(defDir) ? defDir : "";
        }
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
          if (!isAbsWinPath(termCwd)) termCwd = resolved;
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
      function taskStatusSvg(status) {
        if (status === "running") {
          return `<span class="ag-task-st-ico is-run"><span class="ag-spin"></span></span>`;
        }
        if (status === "error" || status === "killed" || status === "timeout") {
          return `<span class="ag-task-st-ico is-err"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg></span>`;
        }
        return `<span class="ag-task-st-ico is-ok"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><polyline points="8 10 11 12.5 8 15"/><line x1="13" y1="15" x2="16.5" y2="15"/></svg></span>`;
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
      function normFsPath(p) {
        return String(p || "").trim().replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();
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

      function renderDiffTableHtml(rec) {
        const rowsHtml = (rec.rows || []).map((row) => {
          if (row.t === "sep") return `<tr class="diff-row-sep"><td colspan="3">+${row.n} more line${row.n === 1 ? "" : "s"}</td></tr>`;
          const cls = row.t === "add" ? "diff-row-add" : row.t === "del" ? "diff-row-del" : "";
          const sign = row.t === "add" ? "+" : row.t === "del" ? "-" : " ";
          const ln = row.n != null ? row.n : (row.o != null ? row.o : "");
          return `<tr class="${cls}" data-line-num="${ln}"><td class="diff-ln">${ln}</td><td class="diff-sign">${sign}</td><td>${esc(row.s)}</td></tr>`;
        }).join("");
        return `<table class="diff-table"><tbody>${rowsHtml || `<tr><td style="padding:12px; color:var(--ink-muted);">No line differences.</td></tr>`}</tbody></table>`;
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

      // Fast offline syntax highlighter (zero external CDN dependencies)
      function highlightCodeLine(rawLine, ext) {
        const escaped = esc(rawLine);
        if (!rawLine) return "";
        if ([".json", ".jsonl"].includes(ext)) {
          return escaped
            .replace(/(&quot;(?:\\.|[^&])*?&quot;)(\s*:)/g, '<span class="tok-key">$1</span>$2')
            .replace(/:\s*(&quot;(?:\\.|[^&])*?&quot;)/g, ': <span class="tok-str">$1</span>')
            .replace(/\b(true|false|null)\b/g, '<span class="tok-kw">$1</span>')
            .replace(/\b(-?\d+(?:\.\d+)?)\b/g, '<span class="tok-num">$1</span>');
        }
        if ([".html", ".htm", ".xml", ".svg"].includes(ext)) {
          return escaped
            .replace(/(&lt;!--[\s\S]*?--&gt;)/g, '<span class="tok-com">$1</span>')
            .replace(/(&lt;\/?[A-Za-z][A-Za-z0-9:-]*)/g, '<span class="tok-tag">$1</span>')
            .replace(/(&quot;[^&]*?&quot;)/g, '<span class="tok-str">$1</span>');
        }
        const isHashComment = [".py", ".sh", ".ps1", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf"].includes(ext);
        let codePart = escaped;
        let comPart = "";
        if (isHashComment) {
          const m = escaped.match(/(^|\s)(#.*)$/);
          if (m && !escaped.slice(0, m.index).includes("&quot;") && !escaped.slice(0, m.index).includes("&#39;")) {
            codePart = escaped.slice(0, m.index + m[1].length);
            comPart = `<span class="tok-com">${m[2]}</span>`;
          }
        } else {
          const idx = escaped.indexOf("//");
          if (idx >= 0 && !escaped.slice(0, idx).includes("://")) {
            codePart = escaped.slice(0, idx);
            comPart = `<span class="tok-com">${escaped.slice(idx)}</span>`;
          }
        }
        codePart = codePart
          .replace(/(&quot;(?:\\.|[^&])*?&quot;|&#39;(?:\\.|[^&])*?&#39;)/g, '<span class="tok-str">$1</span>')
          .replace(/\b(def|class|return|import|from|as|if|elif|else|for|while|try|except|finally|with|async|await|yield|pass|break|continue|lambda|True|False|None|function|const|let|var|new|switch|case|default|export|throw|catch|typeof|void|struct|enum|public|private|static|int|float|double|bool|char|auto|namespace|include|param|foreach)\b/g, '<span class="tok-kw">$1</span>')
          .replace(/\b(\d+(?:\.\d+)?)\b/g, '<span class="tok-num">$1</span>');
        return codePart + comPart;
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
      function downloadFilePath(path) {
        if (!path) return;
        const a = document.createElement("a");
        a.href = `/local-fs/download?path=${encodeURIComponent(path)}`;
        a.download = baseName(path);
        a.click();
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
      function buildDocShell({ path, title, iconKind, modeControlsHtml = "", onRefresh, onSearch, extraMenuItems = [] }) {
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
          if (cleanPath) menuItems.push({ icon: "download", label: t("dlg.download"), onClick: () => downloadFilePath(cleanPath) });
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
          stage.innerHTML = `<div class="ag-ov-empty" style="padding:12px 4px;">${esc(ru ? "Фоновых команд Qwen4 в этом чате пока нет." : "No Qwen4 background commands recorded in this chat yet.")}</div>`;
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
      function takeTailWords(str, maxWords = 9) {
        const clean = String(str || "").replace(/\s+/g, " ").trim();
        if (!clean) return "";
        const words = clean.split(" ");
        return words.length > maxWords ? "…" + words.slice(-maxWords).join(" ") : clean;
      }
      function takeHeadWords(str, maxWords = 9) {
        const clean = String(str || "").replace(/\s+/g, " ").trim();
        if (!clean) return "";
        const words = clean.split(" ");
        return words.length > maxWords ? words.slice(0, maxWords).join(" ") + "…" : clean;
      }
      function extractBeforeAfterFromRange(containerEl, range) {
        try {
          const rPre = document.createRange();
          rPre.selectNodeContents(containerEl);
          rPre.setEnd(range.startContainer, range.startOffset);
          const before = takeTailWords(rPre.toString(), 9);

          const rPost = document.createRange();
          rPost.selectNodeContents(containerEl);
          rPost.setStart(range.endContainer, range.endOffset);
          const after = takeHeadWords(rPost.toString(), 9);
          return { before, after };
        } catch {
          return { before: "", after: "" };
        }
      }
      function refineLineRangeInSource(lines, startLineOffset, minLine, maxLine, selText) {
        if (!Array.isArray(lines) || !lines.length) return { startLine: minLine, endLine: maxLine };
        const loIdx = Math.max(0, (minLine || startLineOffset) - startLineOffset);
        const hiIdx = Math.min(lines.length - 1, (maxLine || (startLineOffset + lines.length - 1)) - startLineOffset);
        if (hiIdx <= loIdx) return { startLine: startLineOffset + loIdx, endLine: startLineOffset + hiIdx };
        const selLines = String(selText || "").split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        if (!selLines.length) return { startLine: startLineOffset + loIdx, endLine: startLineOffset + hiIdx };
        const firstNeedle = selLines[0].slice(0, 60).toLowerCase();
        const lastNeedle = selLines[selLines.length - 1].slice(0, 60).toLowerCase();
        let foundStart = -1;
        let foundEnd = -1;
        for (let k = loIdx; k <= hiIdx; k++) {
          const rawLow = String(lines[k] || "").toLowerCase();
          if (foundStart < 0 && firstNeedle && rawLow.includes(firstNeedle)) foundStart = k;
          if (foundStart >= 0 && lastNeedle && rawLow.includes(lastNeedle)) foundEnd = k;
        }
        if (foundStart >= 0) {
          const endIdx = foundEnd >= foundStart ? foundEnd : foundStart;
          return { startLine: startLineOffset + foundStart, endLine: startLineOffset + endIdx };
        }
        return { startLine: startLineOffset + loIdx, endLine: startLineOffset + hiIdx };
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
          `<textarea class="file-comment-pop-ta" id="aux-cm-ta" placeholder="${esc(ru ? "Напиши комментарий или правку для Qwen4…" : "Write a comment or requested edit for Qwen4…")}"></textarea>` +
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

      async function renderAuxPane() {
        if (!auxPane || !auxState.open || !auxBody) return;
        activeCommentDoc = null;
        hideFileCommentPill();
        closeFileCommentPopover();
        renderAuxTabbar();
        const tid = auxState.activeTab;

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
            ) : `<div class="ag-ov-empty">${esc(ru ? "Фоновых команд Qwen4 в этом чате пока нет" : "No Qwen4 background commands in this chat yet")}</div>`) +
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
            activeCommentDoc = {
              containerEl: $("aux-diff-stage"),
              mode: "diff",
              path: tab.data.path,
              name: baseName(tab.data.path),
              lines: [],
              startLineOffset: 1,
            };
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
          const main = buildDocShell({
            path: d.path || "",
            title: d.name || "Image",
            iconKind: "image",
            modeControlsHtml: d.htmlPath ? `<button type="button" class="btn btn-ghost" id="aux-live-html" style="padding:2px 8px; font-size:11.5px;">Live HTML</button>` : "",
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
          $("img-lb").onclick = () => ctx.openLightbox([{ kind: "image", dataUrl: d.src, url: d.src, name: d.name || "Image", path: d.path || "" }], 0);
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
                activeCommentDoc = {
                  containerEl: mdInner,
                  mode: "md",
                  path: fpath,
                  name: j.name || baseName(fpath),
                  lines: j.lines || [],
                  startLineOffset: j.start_line || 1,
                };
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
              activeCommentDoc = {
                containerEl: stage,
                mode: "code",
                path: fpath,
                name: j.name || baseName(fpath),
                lines: j.lines || [],
                startLineOffset: j.start_line || 1,
              };
            };

            $("code-search-inp").oninput = (ev) => { findQuery = ev.target.value || ""; paintCode(); };
            $("code-search-close").onclick = () => { findQuery = ""; $("code-search-inp").value = ""; $("code-search-bar").hidden = true; paintCode(); };

            const editBtn = $("aux-code-edit");
            editBtn.onclick = async () => {
              if (!isEditing) {
                isEditing = true;
                activeCommentDoc = null;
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
        getProjects: () => projects.slice(),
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
