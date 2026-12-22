/* PolyStudio Pane – Pure stateless helpers, SVG icons, tool/stream parsers & syntax highlighter */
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
    "server", "tool",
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
    let args = (ev.arguments && typeof ev.arguments === "object")
      ? ev.arguments
      : ((ev._streamArgs && typeof ev._streamArgs === "object") ? ev._streamArgs : {});
    if (tool === "mcp_call") {
      if (typeof args.server === "string" && args.server.trim()) server = args.server.trim().toLowerCase();
      if (typeof args.tool === "string" && args.tool.trim()) tool = args.tool.trim();
      if (args.arguments && typeof args.arguments === "object" && !Array.isArray(args.arguments)) {
        args = args.arguments;
      }
    }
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
    } else if (tool === "mcp_get_schema") {
      category = "explore";
      verb = isRu() ? "Схема MCP" : "MCP schema";
      const srvLbl = typeof args.server === "string" ? args.server.trim() : server;
      const tls = Array.isArray(args.tools) ? args.tools.filter((x) => typeof x === "string" && x).slice(0, 3).join(", ") : "";
      target = tls ? `${srvLbl || "mcp"} · ${tls}` : (srvLbl || "mcp");
      ico = { cls: "ag-ico-file", txt: "MCP" };
      svgKind = "search";
      clickKind = "detail";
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

  function cleanProjectPath(raw) {
    return String(raw || "").trim().replace(/^["']+|["']+$/g, "").trim();
  }
  function sanitizeProjectList(list) {
    return Array.isArray(list)
      ? list.map((p) => (p && typeof p === "object" ? { ...p, path: cleanProjectPath(p.path) } : p))
      : [];
  }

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

  function taskStatusSvg(status) {
    if (status === "running") {
      return `<span class="ag-task-st-ico is-run"><span class="ag-spin"></span></span>`;
    }
    if (status === "error" || status === "killed" || status === "timeout") {
      return `<span class="ag-task-st-ico is-err"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg></span>`;
    }
    return `<span class="ag-task-st-ico is-ok"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><polyline points="8 10 11 12.5 8 15"/><line x1="13" y1="15" x2="16.5" y2="15"/></svg></span>`;
  }

  function normFsPath(p) {
    return String(p || "").trim().replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();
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

  window.AgPaneHelpers = {
    STORAGE_PROJECTS,
    STORAGE_AUX,
    DIFF_RE,
    ABS_FILE_RE,
    DEFAULT_PROJECTS,
    t,
    isRu,
    pluralRu,
    FOLDER_SVG,
    FOLDER_OPEN_SVG,
    esc,
    baseName,
    extOf,
    fmtAge,
    iconForFile,
    STREAM_PREVIEW_STR_KEYS,
    STREAM_PREVIEW_NUM_KEYS,
    STREAM_PREVIEW_BOOL_KEYS,
    extractStreamingArgsPreview,
    parseToolInfo,
    summarizeActionGroup,
    cleanProjectPath,
    sanitizeProjectList,
    svgIcon,
    fileSvgKind,
    isAbsWinPath,
    taskStatusSvg,
    normFsPath,
    renderDiffTableHtml,
    highlightCodeLine,
    takeTailWords,
    takeHeadWords,
    extractBeforeAfterFromRange,
    refineLineRangeInSource,
  };
})();
