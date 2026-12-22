/* PolyStudio App – Smart context compaction (/compact + auto), mid-run steer queue & streaming send */
"use strict";

/* ===== Smart Context Compaction (/compact + Auto-compact) ===== */
function buildUserApiContent(text, images = [], attachments = []) {
  const parts = [];
  const textBlocks = [];

  for (const u of (images || [])) {
    if (typeof u === "string" && u) parts.push({ type: "image_url", image_url: { url: u } });
  }

  const isVisionUrl = (s) => typeof s === "string" && (
    s.startsWith("data:image/") || s.startsWith("/local-chat-media/") || s.startsWith("/local-upload/")
  );

  const uploadedImagePaths = [];
  let anyLargeImage = false;
  for (const a of (attachments || [])) {
    if (!a) continue;
    if (a.kind === "image" && !a.is_svg) {
      const src = a.dataUrl || a.url;
      if (isVisionUrl(src)) parts.push({ type: "image_url", image_url: { url: src } });
      if (a.path) {
        const dims = (a.width && a.height) ? ` (${a.width}x${a.height})` : "";
        if (a.width && a.height && Math.max(a.width, a.height) > 1024) anyLargeImage = true;
        uploadedImagePaths.push(`${a.name || "image"}${dims} -> ${a.path}`);
      }
      continue;
    }
    if (a.kind === "video") {
      const frames = Array.isArray(a.keyframes) ? a.keyframes : [];
      for (const fr of frames) {
        if (isVisionUrl(fr)) {
          parts.push({ type: "image_url", image_url: { url: fr } });
        }
      }
      const tsInfo = a.keyframe_ts?.length ? ` Keyframes attached above at: ${a.keyframe_ts.join(", ")} (visual frames only, no audio).` : "";
      textBlocks.push(
        `[Attached video: ${a.name} (${a.summary || a.size_fmt || ""}) | disk path: ${a.path || "n/a"}.${tsInfo}` +
        (a.path ? ` Call read_file(path="${a.path}", start_sec=..., end_sec=..., frames=4) to inspect any specific moment closer.]` : "]")
      );
      continue;
    }
    if (a.kind === "pdf" || a.kind === "office") {
      const visPages = Array.isArray(a.visual_pages) ? a.visual_pages : [];
      let attachedVis = 0;
      for (const vp of visPages) {
        if (isVisionUrl(vp)) {
          parts.push({ type: "image_url", image_url: { url: vp } });
          attachedVis += 1;
        }
      }
      const visLabels = Array.isArray(a.visual_labels) && a.visual_labels.length ? a.visual_labels.join(", ") : "";
      const visTotal = Number(a.visual_total || a.pages || attachedVis || 0);
      if (attachedVis > 0) {
        if (a.kind === "pdf") {
          const morePages = visTotal > attachedVis ? ` (${attachedVis} of ${visTotal} pages rendered; call read_file(path="${a.path || ""}", pages="4-7") for more pages)` : "";
          textBlocks.push(
            `[Visual PDF page image(s) attached above for "${a.name}": ${visLabels || `${attachedVis} page(s)`}${morePages}.` +
            (a.path ? ` To zoom into fine CAD dimensions, title blocks, stamps, or small text at high DPI, call read_file(path="${a.path}", page=N, region=[x1,y1,x2,y2]) with normalized 0..1 coordinates.]` : "]")
          );
        } else {
          const moreImgs = visTotal > attachedVis ? ` (showing ${attachedVis} of ${visTotal}; call read_file(path="${a.path || ""}", image_index=N) for others)` : "";
          textBlocks.push(
            `[Embedded document image(s) attached above for "${a.name}": ${visLabels || `${attachedVis} image(s)`}${moreImgs}.` +
            (a.path ? ` Pass region=[x1,y1,x2,y2] (0..1) to read_file(path="${a.path}", image_index=N, region=...) to zoom into details.]` : "]")
          );
        }
      }
      const body = a.inline_text || "";
      const hint = a.truncated && a.path
        ? `\n... [truncated — full file saved at ${a.path}; use read_file(path="${a.path}", start_line=...) or grep_search to read more]`
        : "";
      if (body) {
        textBlocks.push(`<attached_file name="${a.name}" kind="${a.kind}" path="${a.path || ""}" meta="${a.summary || ""}">\n${body}${hint}\n</attached_file>`);
      } else if (!attachedVis) {
        textBlocks.push(`[Attached ${a.kind} file: ${a.name} (${a.summary || a.size_fmt || ""}) | disk path: ${a.path || "n/a"} — use read_file to inspect.]`);
      }
      continue;
    }
    if (a.kind === "text" || a.kind === "archive" || a.is_svg) {
      const body = a.inline_text || "";
      const hint = a.truncated && a.path
        ? `\n... [truncated — full file saved at ${a.path}; use read_file(path="${a.path}", start_line=...) or grep_search to read more]`
        : "";
      if (body) {
        textBlocks.push(`<attached_file name="${a.name}" kind="${a.kind}" path="${a.path || ""}" meta="${a.summary || ""}">\n${body}${hint}\n</attached_file>`);
      } else {
        textBlocks.push(`[Attached ${a.kind} file: ${a.name} (${a.summary || a.size_fmt || ""}) | disk path: ${a.path || "n/a"} — use read_file to inspect.]`);
      }
      continue;
    }
    if (a.kind === "audio") {
      textBlocks.push(
        `[Attached audio: ${a.name} (${a.summary || a.size_fmt || ""}) | disk path: ${a.path || "n/a"}. Local Vision mmproj is visual-only; inspect/process via shell/ffmpeg if needed.]`
      );
      continue;
    }
    if (a.kind === "model3d") {
      textBlocks.push(
        `[Attached 3D model: ${a.name} (${a.summary || a.size_fmt || ""}) | disk path: ${a.path || "n/a"} — can be opened/imported directly in Blender or inspected via scripts.]`
      );
      continue;
    }
    textBlocks.push(`[Attached file: ${a.name} (${a.summary || a.size_fmt || ""}, ${a.mime || ""}) | disk path: ${a.path || "n/a"}]`);
  }

  if (uploadedImagePaths.length) {
    const zoomHint = anyLargeImage ? " — call read_file(path=..., region=[x1,y1,x2,y2]) with 0..1 coords to zoom into small text/details" : "";
    textBlocks.push(`[Attached image file path(s) on disk: ${uploadedImagePaths.join("; ")}${zoomHint}]`);
  }

  const combinedText = [text || "", ...textBlocks].filter(Boolean).join("\n\n").trim();
  if (parts.length) {
    if (combinedText) parts.push({ type: "text", text: combinedText });
    return parts;
  }
  return combinedText;
}

const MAX_TURN_TOOL_HISTORY_TOKENS = 8192;
const _PATH_LIKE_ARG_KEYS = new Set([
  "path", "file_path", "filepath", "target_file", "cwd", "dir", "directory",
  "left_path", "right_path", "output_path", "save_path", "url", "uri", "source", "dest",
]);
const _BULKY_BODY_ARG_KEYS = new Set([
  "content", "replacement", "target", "old_text", "new_text", "old_string", "new_string",
  "code", "script", "edits", "html", "body", "data",
]);

function compactToolCallArgsForHistory(toolName, rawArgs) {
  if (!rawArgs || typeof rawArgs !== "object" || Array.isArray(rawArgs)) return {};
  const out = {};
  for (const [k, v] of Object.entries(rawArgs)) {
    if (v === undefined || v === null) continue;
    if (k.startsWith("_")) continue;
    if (_PATH_LIKE_ARG_KEYS.has(k)) {
      // NEVER truncate or shorten file paths / URLs.
      out[k] = v;
      continue;
    }
    if (_BULKY_BODY_ARG_KEYS.has(k)) {
      // Keep short inline edits/snippets verbatim; omit huge file/code bodies so history stays lean
      // without injecting fake placeholder strings that the model might imitate in future calls.
      const serialized = typeof v === "string" ? v : JSON.stringify(v);
      if (serialized.length <= 320) out[k] = v;
      continue;
    }
    if (typeof v === "string") {
      if (k === "command" && v.length > 600) {
        out[k] = v.slice(0, 580) + " ...";
      } else if (v.length > 600) {
        out[k] = v.slice(0, 580) + " ...";
      } else {
        out[k] = v;
      }
    } else if (typeof v === "number" || typeof v === "boolean") {
      out[k] = v;
    } else {
      try {
        const s = JSON.stringify(v);
        if (s.length <= 320) out[k] = v;
      } catch {}
    }
  }
  return out;
}

function compactToolResultForHistory(ev) {
  const raw = String(ev?.text || "").replace(/\r\n/g, "\n").trim();
  const chars = Number(ev?.chars || raw.length || 0);
  const imgCount = Array.isArray(ev?.images) ? ev.images.length : 0;
  const imgNote = imgCount ? ` (+${imgCount} image${imgCount > 1 ? "s" : ""} omitted)` : "";
  const fmtSize = chars >= 1024 ? `${(chars / 1024).toFixed(1)} KB` : `${chars} chars`;

  if (ev?.denied) {
    const first = raw.split("\n").map((l) => l.trim()).filter(Boolean).slice(0, 2).join(" | ");
    const txt = first ? (first.length > 360 ? first.slice(0, 357) + "..." : first) : "Blocked by access policy";
    return txt.toLowerCase().includes("blocked") ? txt : `Blocked by policy: ${txt}`;
  }

  const isErr = ev?.ok === false || ev?.status === "error";
  if (isErr) {
    if (raw && raw.length <= 380) return raw + imgNote;
    const lines = raw.split("\n").map((l) => l.trim()).filter(Boolean);
    const picked = [];
    for (const ln of lines) {
      if (/^cwd:\s*/i.test(ln) || /^STDERR:?$/i.test(ln) || /^STDOUT:?$/i.test(ln)) continue;
      picked.push(ln);
      if (picked.join(" | ").length >= 260 || picked.length >= 3) break;
    }
    const head = picked.join(" | ").slice(0, 320) || "Tool execution failed";
    return `${head} [error output compacted, ${fmtSize}${imgNote}; see transcript.jsonl]`;
  }

  // Short successful results (e.g. write_file/edit_file confirmations with +N -M) stay verbatim!
  if (raw && raw.length <= 260) {
    return raw + imgNote;
  }

  // Larger successful results: preserve informative header line(s) + size pointer to transcript.jsonl.
  const lines = raw.split("\n").map((l) => l.trim()).filter(Boolean);
  let head = "";
  for (const ln of lines) {
    if (/^cwd:\s*/i.test(ln) || /^STDOUT:?$/i.test(ln) || /^STDERR:?$/i.test(ln)) continue;
    if (/^exit_code:\s*0$/i.test(ln)) {
      head = "exit_code: 0";
      continue;
    }
    head = head ? `${head} | ${ln}` : ln;
    break;
  }
  if (head.length > 200) head = head.slice(0, 197) + "...";
  const msNote = Number.isFinite(ev?.ms) && ev.ms >= 1000 ? `, ${(ev.ms / 1000).toFixed(1)}s` : "";
  const prefix = head ? `ok (${head}; ` : "ok (";
  return `${prefix}${fmtSize}${msNote}${imgNote}; output omitted from history - see transcript.jsonl or re-read if needed)`;
}

function buildAssistantHistoryMessages(m, afterCompactionOnly = false, msgIdx = 0) {
  if (!m) return [];
  const srcBlocks = afterCompactionOnly
    ? extractBlocksAfterCompaction(m)
    : (Array.isArray(m.blocks) ? m.blocks : []);

  // Legacy / simple turns without structured blocks -> single assistant message.
  const hasStructuredRounds = srcBlocks.some(
    (b) => b && (
      (b.type === "mcp" && b.ev && b.ev.event !== "limit" && !b.ev.skipped && (b.ev.tool || b.ev.name))
      || (b.type === "steer" && String(b.text || "").trim())
    )
  );
  if (!hasStructuredRounds) {
    const cleanContent = extractAssistantContent(m, afterCompactionOnly);
    const baseThink = extractAssistantReasoning(m, afterCompactionOnly);
    if (!cleanContent && !baseThink) return [];
    const obj = { role: "assistant", content: cleanContent };
    if (baseThink) obj.reasoning_content = baseThink;
    return [obj];
  }

  // Parse blocks chronologically into native rounds:
  //   each round = { thinks[], texts[], tools[{ id, name, argsJson, resultText, estTok }] }
  //   interleaved with { kind: "steer", text } items at their exact chronological positions.
  const items = [];
  let cur = { kind: "round", thinks: [], texts: [], tools: [] };
  let toolSeq = 0;

  const flushCur = () => {
    if (cur.thinks.length || cur.texts.length || cur.tools.length) {
      items.push(cur);
      cur = { kind: "round", thinks: [], texts: [], tools: [] };
    }
  };

  for (const b of srcBlocks) {
    if (!b) continue;
    if (b.type === "think") {
      const t = String(b.text || "").trim();
      if (!t) continue;
      if (cur.tools.length) flushCur();
      cur.thinks.push(t);
    } else if (b.type === "text") {
      const t = stripFakeActionTags(b.text || "");
      if (!t) continue;
      if (cur.tools.length) flushCur();
      cur.texts.push(t);
    } else if (b.type === "mcp" && b.ev) {
      const ev = b.ev;
      if (ev.event === "limit" || ev.skipped) continue;
      const nm = String(ev.tool || ev.name || "").trim();
      if (!nm) continue;
      const rawArgs = (ev.arguments && typeof ev.arguments === "object")
        ? ev.arguments
        : ((ev._streamArgs && typeof ev._streamArgs === "object") ? ev._streamArgs : {});
      const cleanArgs = compactToolCallArgsForHistory(nm, rawArgs);
      let argsJson = "{}";
      try { argsJson = JSON.stringify(cleanArgs); } catch {}
      const resultText = compactToolResultForHistory(ev);
      const callId = String(ev.id || `call_h_${msgIdx}_${toolSeq}`);
      toolSeq += 1;
      const tokCost = Math.ceil((nm.length + argsJson.length + resultText.length) / 3) + 18;
      cur.tools.push({ id: callId, name: nm, argsJson, resultText, estTok: tokCost });
    } else if (b.type === "steer") {
      const st = String(b.text || "").trim();
      if (!st) continue;
      flushCur();
      items.push({ kind: "steer", text: st });
    }
  }
  flushCur();

  // Apply 8,192-token budget to archived tool_call + tool pairs in this turn,
  // trimming from the BEGINNING (oldest rounds first) while preserving the entire tail
  // and keeping ALL thinking & text blocks intact!
  let usedToolTok = 0;
  let omittedToolCount = 0;
  const keepToolsForRound = new Set();
  for (let idx = items.length - 1; idx >= 0; idx--) {
    const it = items[idx];
    if (it.kind !== "round" || !it.tools.length) continue;
    const roundToolTok = it.tools.reduce((s, t) => s + t.estTok, 0);
    if (usedToolTok + roundToolTok <= MAX_TURN_TOOL_HISTORY_TOKENS) {
      usedToolTok += roundToolTok;
      keepToolsForRound.add(idx);
    } else {
      omittedToolCount += it.tools.length;
    }
  }

  const out = [];
  let omitNoteInjected = false;
  for (let idx = 0; idx < items.length; idx++) {
    const it = items[idx];
    if (it.kind === "steer") {
      out.push({ role: "user", content: it.text });
      continue;
    }
    const keepTools = keepToolsForRound.has(idx);
    let thinkTxt = it.thinks.join("\n\n");
    const contentTxt = it.texts.join("\n\n");
    if (omittedToolCount > 0 && !omitNoteInjected && !keepTools && it.tools.length) {
      const note = `[Note: ${omittedToolCount} earliest tool calls in this turn omitted to stay within the ${MAX_TURN_TOOL_HISTORY_TOKENS}-token tool history budget; full records are in transcript.jsonl]`;
      thinkTxt = thinkTxt ? `${note}\n\n${thinkTxt}` : note;
      omitNoteInjected = true;
    }
    if (keepTools && it.tools.length) {
      const asst = {
        role: "assistant",
        content: contentTxt,
        tool_calls: it.tools.map((t) => ({
          id: t.id,
          type: "function",
          function: { name: t.name, arguments: t.argsJson },
        })),
      };
      if (thinkTxt) asst.reasoning_content = thinkTxt;
      out.push(asst);
      for (const t of it.tools) {
        out.push({ role: "tool", tool_call_id: t.id, content: t.resultText });
      }
    } else if (thinkTxt || contentTxt) {
      // Merge consecutive plain assistant blocks (e.g. when oldest rounds had their tools trimmed)
      const prev = out.length ? out[out.length - 1] : null;
      if (prev && prev.role === "assistant" && !prev.tool_calls) {
        if (thinkTxt) {
          prev.reasoning_content = prev.reasoning_content
            ? `${prev.reasoning_content}\n\n${thinkTxt}`
            : thinkTxt;
        }
        if (contentTxt) {
          prev.content = prev.content ? `${prev.content}\n\n${contentTxt}` : contentTxt;
        }
      } else {
        const asst = { role: "assistant", content: contentTxt };
        if (thinkTxt) asst.reasoning_content = thinkTxt;
        out.push(asst);
      }
    }
  }
  return out;
}

function buildTurnActionDigest(m, afterCompactionOnly = false) {
  if (!m || !Array.isArray(m.blocks) || !m.blocks.length) return "";
  const srcBlocks = afterCompactionOnly ? extractBlocksAfterCompaction(m) : m.blocks;
  const parts = [];
  for (const b of srcBlocks) {
    if (b.type === "steer") {
      const stTxt = String(b.text || "").trim().replace(/\s+/g, " ");
      if (stTxt) parts.push(`user_steer("${stTxt}")`);
      continue;
    }
    if (b.type !== "mcp" || !b.ev) continue;
    const ev = b.ev;
    if (ev.event === "limit" || ev.skipped) continue;
    const nm = ev.tool || ev.name || "";
    if (!nm) continue;
    const rawArgs = (ev.arguments && typeof ev.arguments === "object")
      ? ev.arguments
      : ((ev._streamArgs && typeof ev._streamArgs === "object") ? ev._streamArgs : null);
    let keyArg = "";
    if (rawArgs) {
      for (const k of [
        "path", "file_path", "filepath", "target_file", "summary", "command",
        "query", "url", "user_prompt", "target", "shading", "left_path", "window_title"
      ]) {
        if (typeof rawArgs[k] === "string" && rawArgs[k].trim()) {
          const val = rawArgs[k].trim().replace(/\s+/g, " ");
          keyArg = _PATH_LIKE_ARG_KEYS.has(k) ? val : (val.length > 240 ? val.slice(0, 237) + "..." : val);
          break;
        }
      }
    }
    const st = ev.denied ? "denied" : (ev.ok === false ? "err" : "ok");
    parts.push(keyArg ? `${nm}(${keyArg})->${st}` : `${nm}->${st}`);
  }
  if (!parts.length) return "";
  // Keep up to 8192 tokens (~24576 chars), trimming from the START so recent actions survive.
  const maxChars = MAX_TURN_TOOL_HISTORY_TOKENS * 3;
  const kept = [];
  let totalLen = 0;
  for (let i = parts.length - 1; i >= 0; i--) {
    const seg = parts[i];
    if (totalLen + seg.length + 2 > maxChars && kept.length) break;
    kept.push(seg);
    totalLen += seg.length + 2;
  }
  kept.reverse();
  const omitted = parts.length - kept.length;
  const prefix = omitted > 0 ? `...(${omitted} earlier omitted); ` : "";
  return `[Executed actions in this turn: ${prefix}${kept.join("; ")}]`;
}

function stripFakeActionTags(txt) {
  if (!txt) return "";
  return String(txt).replace(/\n*\[(?:Executed\s+)?Actions in this turn:[^\]]*\]\s*/gi, "\n").trim();
}

const LEGACY_ACCESS_MODE_HINTS = {
  "read-only-deny": "[Access mode: read-only-deny - strictly read-only (reads, screenshots, web read, read-only commands); edits, downloads, and mutating commands are denied.]",
  "read-only-ask": "[Access mode: read-only-ask - reads, screenshots, and read-only commands allowed; file edits are denied; uncertain commands ask the user.]",
  "ask": "[Access mode: ask - safe reads & screenshots allowed; user approval is requested before file edits, mutating commands, downloads, POST, or external MCP.]",
  "project-turbo": "[Access mode: project-turbo - autonomous edits & normal commands inside active project/chat; asks user for external paths, protected configs, dangerous/Win32 commands, or external MCP.]",
  "turbo": "[Access mode: turbo - full autonomy without prompts (only catastrophic OS/disk destruction is blocked).]",
};

function buildAccessHint(mode, scope) {
  const sc = VALID_ACCESS_SCOPES.includes(scope) ? scope : "desktop";
  const m = VALID_ACCESS_MODES.includes(mode) ? mode : "ask";
  const scopeNote = {
    chat: "scope=chat (stay inside this chat folder; avoid going outside unless needed or requested — outside actions ask user)",
    project: "scope=project (stay inside active project & chat folder; avoid going outside unless needed or requested — outside actions ask user)",
    desktop: "scope=desktop (PC-wide access)",
  }[sc];
  if (m === "read-only-deny") {
    const outNote = sc !== "desktop"
      ? "outside-scope access, edits, downloads, and mutating commands are denied"
      : "edits, downloads, and mutating commands are denied";
    return `[Access: ${scopeNote}, mode=read-only-deny — strictly read-only; ${outNote}.]`;
  }
  if (m === "read-only-ask") {
    return `[Access: ${scopeNote}, mode=read-only-ask — reads & screenshots inside scope allowed; file edits are denied; uncertain commands or out-of-scope reads ask user.]`;
  }
  if (m === "ask") {
    return `[Access: ${scopeNote}, mode=ask — reads & screenshots inside scope allowed; edits, mutating commands, downloads, POST, external MCP, and out-of-scope access ask user.]`;
  }
  if (m === "turbo") {
    if (sc === "desktop") {
      return "[Access: scope=desktop, mode=turbo — full autonomy across the PC (only catastrophic OS/disk destruction is blocked).]";
    }
    return `[Access: ${scopeNote}, mode=turbo — autonomous edits & normal commands inside this scope; asks user for external paths, protected configs, dangerous/Win32 commands, or external MCP.]`;
  }
  return "";
}

function buildApiMessages(c, sliceEnd = null) {
  const apiMsgs = [];
  // Honest assembled prompt from chat_ui/prompts/*.md + rules + skills + dynamic tail.
  // When preset === "none" and chatAddendum is empty, returns "" with ZERO hidden injections!
  const fullSys = getAssembledSystemPrompt(c).trim();
  if (fullSys) {
    apiMsgs.push({ role: "system", content: fullSys });
  }
  const msgs = c?.messages || [];
  const end = sliceEnd == null ? msgs.length : Math.min(sliceEnd, msgs.length);
  const inlineCompIdx = (c && c.compaction) ? isInlineAutoCompaction(c, c.compaction) : -1;
  const hasComp = !!(
    c && c.compaction
    && (c.compaction.fullCheckpoint || c.compaction.summary)
    && c.compaction.upToMsgIdx >= 0
    && c.compaction.upToMsgIdx <= end
    && (c.compaction.upToMsgIdx > 0 || inlineCompIdx >= 0)
  );
  const startIdx = hasComp ? c.compaction.upToMsgIdx : 0;
  if (hasComp) {
    if (c.compaction.fullCheckpoint) {
      apiMsgs.push({ role: "user", content: c.compaction.fullCheckpoint });
    } else {
      apiMsgs.push({
        role: "user",
        content: `<CONTEXT_SUMMARY>\n<summary>\n${c.compaction.summary.trim()}\n</summary>\n</CONTEXT_SUMMARY>`
      });
    }
  }
  // Prefix-cache-immutable 2-axis tagging: emit [Access: ...] on Turn 1 and ONLY when (scope, mode)
  // actually changes between turns. Frozen per-message accessMode/accessScope keeps earlier turns
  // 100% byte-identical across all future turns -> ~99.9% KV-cache reuse!
  let lastInjectedAccessKey = null;
  for (let i = startIdx; i < end; i++) {
    const m = msgs[i];
    if (!m) continue;
    if (m.role === "assistant") {
      const postOnly = !!(hasComp && i === inlineCompIdx && c.compaction.reason !== "pre_entry");
      const histMsgs = buildAssistantHistoryMessages(m, postOnly, i);
      for (const hm of histMsgs) apiMsgs.push(hm);
    } else if (m.role === "user") {
      let uText = m.apiText != null ? String(m.apiText) : String(m.content || "");
      const rawMode = String(m.accessMode || "").trim().toLowerCase();
      const rawScope = String(m.accessScope || "").trim().toLowerCase();
      const isPlanTurn = Array.isArray(m.commandScopes) && m.commandScopes.includes("plan");
      if (VALID_ACCESS_SCOPES.includes(rawScope)) {
        const mModeBase = VALID_ACCESS_MODES.includes(rawMode) ? rawMode : (rawMode === "project-turbo" ? "turbo" : "ask");
        const mMode = isPlanTurn
          ? (mModeBase === "read-only-deny" ? "read-only-deny" : "read-only-ask")
          : mModeBase;
        const aKey = `${rawScope}:${mMode}`;
        if (aKey !== lastInjectedAccessKey) {
          const hint = buildAccessHint(mMode, rawScope);
          if (hint && !uText.includes(hint)) {
            uText = uText ? `${uText}\n\n${hint}` : hint;
          }
          lastInjectedAccessKey = aKey;
        }
      } else if (rawMode && LEGACY_ACCESS_MODE_HINTS[rawMode]) {
        // Preserve exact legacy tag bytes for historical messages saved before 2-axis upgrade
        const mMode = isPlanTurn
          ? (rawMode === "read-only-deny" ? "read-only-deny" : "read-only-ask")
          : rawMode;
        const aKey = `legacy:${mMode}`;
        if (aKey !== lastInjectedAccessKey) {
          const hint = LEGACY_ACCESS_MODE_HINTS[mMode] || "";
          if (hint && !uText.includes(hint)) {
            uText = uText ? `${uText}\n\n${hint}` : hint;
          }
          lastInjectedAccessKey = aKey;
        }
      }
      apiMsgs.push({ role: "user", content: buildUserApiContent(uText, m.images || [], m.attachments || []) });
    } else {
      apiMsgs.push({ role: m.role, content: m.content || "" });
    }
  }
  return apiMsgs;
}

function extractDiskRefPaths(msgs) {
  const found = new Set();
  const rx = /[A-Za-z]:\\[^\s"'<>|*?\]\)]+\.(?:png|jpe?g|webp|gif|bmp|avif|tiff?|svg|pdf|docx|xlsx|pptx|mp4|mkv|webm|mov|mp3|wav|blend|stl|3mf|obj|fbx|glb|gltf|txt|md|py|js|ts|html|css|json|ya?ml|c|cpp|h|hpp|csv|zip)/gi;
  for (const m of msgs) {
    for (const a of (m.attachments || [])) {
      if (a?.path) found.add(a.path);
    }
    const t = (m.content || "") + "\n" + (m.blocks || []).map((b) => (b.text || "") + "\n" + (b.ev?.text || "")).join("\n");
    let match;
    while ((match = rx.exec(t)) !== null) {
      found.add(match[0].replace(/[.,;:\)]+$/, ""));
    }
  }
  return Array.from(found).slice(0, 40);
}

async function compactChat({ mode = "manual", focus = "", sliceEnd = null } = {}) {
  if (abortCtrl) return false;
  const c = currentChat();
  if (!c || !c.messages.length) {
    if (mode === "manual") toast(isRu() ? "В этом чате пока нечего сжимать." : "Nothing to compact yet.", "err");
    return false;
  }
  const targetEnd = sliceEnd == null ? c.messages.length : Math.min(sliceEnd, c.messages.length);
  const prevIdx = c.compaction?.upToMsgIdx || 0;
  if (targetEnd <= prevIdx || targetEnd < 2) {
    if (mode === "manual") toast(isRu() ? "Пока нет новых сообщений для сжатия (нужен хотя бы 1 завершённый ход)." : "Nothing new to compact yet (need at least 1 completed turn).", "err");
    return false;
  }

  const targetModelId = getChatModelId(c);
  const targetVariantId = getChatVariantId(c);
  const hasConfigured = await ensureModelConfiguredOrPrompt(targetModelId, targetVariantId);
  if (!hasConfigured) return false;

  await ensureAssembledPrompt(c);
  const beforeTokEst = Math.max(estimateSavedChatTokens(c), c.lastPromptTokens || 0);
  const apiMsgs = buildApiMessages(c, targetEnd);
  const toolsPayload = buildActiveToolsPayload(currentEngineMode(), c);
  const hasTools = (toolsPayload.builtin.length + toolsPayload.mcp.length) > 0;
  const activeProj = getActiveProjectObj(c);
  const compEffort = getChatEffort(c);
  const compBudget = getChatBudget(c);
  const compCtx = getEffectiveMaxCtx(c);
  const compEffB = paceEffectiveBudget(compCtx, compEffort, compBudget);
  const compPolicyApi = getChatEffectiveCompactPolicyApi(c, compCtx, compEffB);
  const body = {
    model: serverModelName || "strata",
    messages: apiMsgs,
    stream: false,
    strata_compact_only: true,
    strata_compact_focus: focus || "",
    strata_compact_policy: compPolicyApi,
    strata_mcp: hasTools,
    strata_tools: toolsPayload,
    reasoning_effort: compEffort,
    reasoning_budget_tokens: compEffB,
  };

  abortCtrl = new AbortController();
  streamingChatId = c.id;
  activeRunAcceptsSteer = false;
  setPrefillState(
    true,
    isRu() ? `Сжатие контекста (~${fmtK(beforeTokEst)} ток.)…` : `Compacting context (~${fmtK(beforeTokEst)} tok)…`,
    35
  );
  renderSidebar();
  syncStreamingUi();
  addLog("phase", `Manual context compaction started (${mode}, before ~${fmt(beforeTokEst)} tok, upTo=${targetEnd})`);

  const t0 = performance.now();
  try {
    await ensureEngineReadyForModel(targetModelId, targetVariantId, (txt) => setPrefillState(true, txt, 20), abortCtrl.signal);
    body.model = serverModelName || "strata";
    const postCtx = getEffectiveMaxCtx(c);
    const postEffB = paceEffectiveBudget(postCtx, compEffort, compBudget);
    body.reasoning_budget_tokens = postEffB;
    body.strata_compact_policy = getChatEffectiveCompactPolicyApi(c, postCtx, postEffB);
    const reqHeaders = { "Content-Type": "application/json", "X-Chat-Id": c.id };
    if (activeProj && activeProj.path) reqHeaders["X-Project-Path"] = activeProj.path;
    const resp = await fetch("/v1/chat/completions", {
      method: "POST",
      headers: reqHeaders,
      body: JSON.stringify(body),
      signal: abortCtrl.signal
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error?.message || `HTTP ${resp.status}`);
    }

    const dt = data.duration_s != null ? Number(data.duration_s).toFixed(1) : ((performance.now() - t0) / 1000).toFixed(1);
    if (c.compaction) {
      if (!Array.isArray(c.compactionHistory)) c.compactionHistory = [];
      c.compactionHistory.push(c.compaction);
      if (c.compactionHistory.length > 8) c.compactionHistory.shift();
    }
    c.compaction = {
      mode: "manual",
      reason: "manual",
      inlineInMsgIdx: null,
      upToMsgIdx: targetEnd,
      summary: data.summary || "",
      detFrame: data.det_frame || "",
      fullCheckpoint: data.full_checkpoint || "",
      beforeTok: data.before_tok || beforeTokEst,
      afterTok: data.after_tok || estTokens(data.full_checkpoint || data.summary || ""),
      reusedTok: data.reused_tok || 0,
      cacheHitPct: data.cache_hit_pct || 0,
      durationS: Number(dt),
      stage: data.stage || "stage1_cache_fork",
      createdAt: new Date().toISOString(),
      focus: focus || ""
    };
    c.lastPromptTokens = c.compaction.afterTok;
    saveChats();
    if (activeChatId === c.id) renderMessages();
    const hitStr = c.compaction.cacheHitPct > 0 ? ` · ${t("chat.compactCache", { pct: Number(c.compaction.cacheHitPct).toFixed(1) })}` : "";
    toast(
      isRu()
        ? `Контекст сжат за ${dt}с (${fmtK(c.compaction.beforeTok)} → ${fmtK(c.compaction.afterTok)}${hitStr})`
        : `Compacted in ${dt}s (${fmtK(c.compaction.beforeTok)} → ${fmtK(c.compaction.afterTok)}${hitStr})`,
      "ok"
    );
    addLog("info", `Compaction complete (${c.compaction.stage}) in ${dt}s: ${fmt(c.compaction.beforeTok)} -> ${fmt(c.compaction.afterTok)} tok (cache ${c.compaction.cacheHitPct}%).`);
    return true;
  } catch (err) {
    if (err.name === "AbortError") {
      toast(isRu() ? "Сжатие отменено." : "Compaction cancelled.", "err");
      addLog("info", "Compaction cancelled by user.");
    } else {
      toast((isRu() ? "Ошибка сжатия: " : "Compaction failed: ") + err.message, "err");
      addLog("err", "Compaction failed: " + err.message);
    }
    return false;
  } finally {
    abortCtrl = null;
    streamingChatId = null;
    streamLiveState = null;
    activeRunAcceptsSteer = false;
    queuedSteers = [];
    setPrefillState(false);
    renderSidebar();
    syncStreamingUi();
    exactHeaderCtx = null;
    updateHeaderCtx(null);
    requestExactHeaderCtx({ immediate: true });
  }
}

/* ===== Mid-run Steer Queue (Antigravity-style, zero context reset) ===== */
function renderSteerQueue() {
  const bar = $("steer-queue-bar");
  if (!queuedSteers.length || (abortCtrl && activeChatId !== streamingChatId)) {
    bar.hidden = true;
    bar.innerHTML = "";
    return;
  }
  bar.hidden = false;
  bar.innerHTML = queuedSteers.map((q) =>
    `<div class="steer-queue-item" data-steer-id="${esc(q.id)}">` +
    `<span class="steer-tag">Queued for next CoT</span>` +
    `<span class="steer-txt">${esc(q.text || "[attachment]")}${q.attachments?.length ? ` (+${q.attachments.length} file${q.attachments.length > 1 ? "s" : ""})` : (q.images?.length ? ` (+${q.images.length} img)` : "")}</span>` +
    `<button type="button" class="btn btn-ghost steer-cancel-btn" data-steer-id="${esc(q.id)}" style="padding:1px 6px; font-size:11px;" title="Remove queued message">×</button>` +
    `</div>`
  ).join("");
}
$("steer-queue-bar").addEventListener("click", async (e) => {
  const btn = e.target.closest(".steer-cancel-btn");
  if (!btn) return;
  const id = btn.dataset.steerId;
  queuedSteers = queuedSteers.filter((q) => q.id !== id);
  renderSteerQueue();
  try {
    await fetch("/v1/steer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "cancel", id })
    });
  } catch {}
});
async function clearServerSteerQueue() {
  queuedSteers = [];
  renderSteerQueue();
  try {
    await fetch("/v1/steer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "clear" })
    });
  } catch {}
}

/* ===== Incremental Streaming Send ===== */
$("chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  closeSlashMenu();
  if (pendingAttachments.some((a) => a.uploading)) {
    toast("Wait a moment for file upload to finish…", "err");
    return;
  }
  const model = readCurrentComposerModel();
  const hasContent = !isComposerInputEmpty() || model.comments.length > 0 || pendingAttachments.length > 0;
  if (!hasContent) return;

  const previewSer = serializeComposerSubmission(model, currentChat());

  // Mid-run message queueing (exactly like Antigravity: injected before next CoT WITHOUT resetting MCP context!)
  if (abortCtrl) {
    if (activeChatId !== streamingChatId) {
      toast(t("chat.bgBusyToast"), "err");
      return;
    }
    if (!activeRunAcceptsSteer) {
      toast("Mid-run queue works when MCP is active (not during compaction or non-MCP reply).", "err");
      return;
    }
    const atts = pendingAttachments.map(serializeAttachmentForDisk).filter(Boolean);
    const id = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now())).slice(0, 12);
    const contentPayload = buildUserApiContent(previewSer.apiText || previewSer.displayText, [], atts);
    const labelTxt = previewSer.displayText || (previewSer.fileComments.length ? `[${previewSer.fileComments.length} comments]` : (atts.length ? `[${atts.map((a) => a.name).join(", ")}]` : "[attachment]"));
    try {
      const resp = await fetch("/v1/steer", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Chat-Id": streamingChatId || currentChat()?.id || "" },
        body: JSON.stringify({ action: "enqueue", id, text: labelTxt, content: contentPayload })
      });
      if (!resp.ok) {
        toast("Restart PolyStrata (Unload → Start) once to activate mid-run Queue.", "err");
        return;
      }
      queuedSteers.push({ id, text: labelTxt, attachments: atts });
      clearComposerInput();
      setChatDraftComposer({ segments: [], comments: [] }, currentChat(), { immediate: true });
      pendingAttachments = [];
      renderAttachments();
      renderSteerQueue();
      addLog("info", `Queued mid-run message (${id}) — will inject before next CoT without resetting context.`);
    } catch (err) {
      toast("Failed to queue message: " + err.message, "err");
    }
    return;
  }

  // Strict /compact activation ONLY via selected /compact chip (plain typed "/compact" sends as text!)
  if (previewSer.compactChip) {
    const taskArg = (previewSer.baseInline || "").trim();
    const nonCompactSegs = model.segments.filter((s) => !(s && s.type === "cmd" && s.cmdId === "compact"));
    const contModel = { segments: nonCompactSegs, comments: model.comments.slice() };
    const attsForCont = pendingAttachments.map(serializeAttachmentForDisk).filter(Boolean);
    clearComposerInput();
    setChatDraftComposer({ segments: [], comments: [] }, currentChat(), { immediate: true });
    pendingAttachments = [];
    renderAttachments();
    const ok = await compactChat({ mode: "manual", focus: taskArg });
    if (ok && (taskArg || contModel.comments.length || attsForCont.length || nonCompactSegs.some((s) => s.type === "quote" || s.type === "cmd"))) {
      const cAfter = currentChat();
      if (cAfter) {
        const contSer = serializeComposerSubmission(contModel, cAfter);
        cAfter.updatedAt = Date.now();
        cAfter.messages.push({
          role: "user",
          content: contSer.displayText,
          apiText: contSer.apiText,
          segments: contSer.segments,
          quotes: contSer.quotes,
          commands: contSer.commands,
          commandScopes: contSer.commandScopes,
          fileComments: contSer.fileComments,
          images: [],
          attachments: attsForCont,
          accessMode: getChatAccessMode(cAfter),
          accessScope: getChatAccessScope(cAfter),
        });
        renderSidebar(); renderMessages(); syncDraftProjectUi();
        await saveChats();
        sendToModel();
      }
    }
    return;
  }

  const targetSubmitMid = getChatModelId(currentChat());
  const targetSubmitVid = getChatVariantId(currentChat());
  if (!(await ensureModelConfiguredOrPrompt(targetSubmitMid, targetSubmitVid))) {
    return;
  }

  const atts = pendingAttachments.map(serializeAttachmentForDisk).filter(Boolean);
  const firstTitle = (previewSer.displayText || (previewSer.fileComments[0]?.name ? `Comment: ${previewSer.fileComments[0].name}` : "") || atts[0]?.name || "Attachment").slice(0, 44);
  const wasDraft = !currentChat();
  const c = currentChat() || materializeDraftChat(firstTitle);
  if (!c.model_id) c.model_id = targetSubmitMid;
  if (!c.variant_id && targetSubmitVid) c.variant_id = targetSubmitVid;
  const finalSer = serializeComposerSubmission(model, c);
  if (!c.messages.length && (finalSer.displayText || atts.length || finalSer.fileComments.length)) {
    c.title = firstTitle;
  }
  c.draftText = "";
  c.draftComposer = { segments: [], comments: [] };
  c.updatedAt = Date.now();
  // Track active /make* scope across multi-turn draft -> discussion -> approval -> rename
  const makeScopeHit = finalSer.commandScopes.find((s) => s.startsWith("make"));
  if (makeScopeHit) {
    c.activeMakeScope = { scope: makeScopeHit, msgCount: c.messages.length + 1 };
  }
  c.messages.push({
    role: "user",
    content: finalSer.displayText,
    apiText: finalSer.apiText,
    segments: finalSer.segments,
    quotes: finalSer.quotes,
    commands: finalSer.commands,
    commandScopes: finalSer.commandScopes,
    fileComments: finalSer.fileComments,
    images: [],
    attachments: atts,
    accessMode: getChatAccessMode(c),
    accessScope: getChatAccessScope(c),
  });
  clearComposerInput();
  pendingAttachments = [];
  renderAttachments();
  renderSidebar(); renderMessages(); syncControls(); syncDraftProjectUi();
  if (wasDraft && ag && ag.onActiveChatChanged) ag.onActiveChatChanged();
  await saveChats();

  // Auto-compaction (pre-entry, mid-turn, and mid-response) runs server-side via PACE v2 with exact token counts!
  sendToModel();
});

$("stop-btn").addEventListener("click", () => {
  if (abortCtrl) {
    addLog("info", "User clicked Stop — aborting stream.");
    clearServerSteerQueue();
    abortCtrl.abort();
  }
});

async function sendToModel() {
  const c = currentChat();
  const targetModelId = getChatModelId(c);
  const targetVariantId = getChatVariantId(c);
  if (!(await ensureModelConfiguredOrPrompt(targetModelId, targetVariantId))) {
    return;
  }
  const resolvedVariantId = getChatVariantId(c);
  let chatMetaDirty = false;
  if (!c.model_id) { c.model_id = targetModelId; chatMetaDirty = true; }
  if (resolvedVariantId && c.variant_id !== resolvedVariantId) { c.variant_id = resolvedVariantId; chatMetaDirty = true; }
  if (chatMetaDirty) saveChats();
  await ensureAssembledPrompt(c);
  // Keep last user message's accessMode/accessScope in sync (e.g. if user changed access and clicked Regenerate)
  const { mode: curModeNow, scope: curScopeNow } = getChatAccessPair(c);
  let lastUserMsg = null;
  for (let k = (c.messages || []).length - 1; k >= 0; k--) {
    if (c.messages[k] && c.messages[k].role === "user") {
      lastUserMsg = c.messages[k];
      if (c.messages[k].accessMode !== curModeNow || c.messages[k].accessScope !== curScopeNow) {
        c.messages[k].accessMode = curModeNow;
        c.messages[k].accessScope = curScopeNow;
        saveChats();
      }
      break;
    }
  }
  const turnScopes = Array.isArray(lastUserMsg?.commandScopes) ? lastUserMsg.commandScopes.slice() : [];
  // Carry forward active /make* scope for multi-turn draft discussion -> confirmation -> rename (max 12 messages)
  if (
    c.activeMakeScope && c.activeMakeScope.scope
    && !turnScopes.includes(c.activeMakeScope.scope)
    && ((c.messages || []).length - (c.activeMakeScope.msgCount || 0)) <= 12
  ) {
    turnScopes.push(c.activeMakeScope.scope);
  }
  const isPlanTurn = turnScopes.includes("plan");
  const planBadge = $("plan-mode-badge");
  if (planBadge) {
    planBadge.textContent = curModeNow === "read-only-deny"
      ? (isRu() ? "План · Read-Only (Deny)" : "Plan · Read-Only (Deny)")
      : (isRu() ? "План · Read-Only" : "Plan · Read-Only");
    planBadge.hidden = !isPlanTurn;
  }

  const apiMsgs = buildApiMessages(c);
  const toolsPayload = buildActiveToolsPayload(currentEngineMode(), c);
  const hasTools = (toolsPayload.builtin.length + toolsPayload.mcp.length) > 0 || turnScopes.includes("grill-me");
  const activeProj = getActiveProjectObj(c);

  const reqEffort = getChatEffort(c);
  const reqBudget = getChatBudget(c);
  let effCtx = getEffectiveMaxCtx(c);
  let effB = paceEffectiveBudget(effCtx, reqEffort, reqBudget);
  const reqCompactPolicy = getChatEffectiveCompactPolicyApi(c, effCtx, effB);
  const body = {
    model: serverModelName || "strata",
    messages: apiMsgs,
    stream: true,
    stream_options: { include_usage: true },
    return_progress: true,
    reasoning_effort: reqEffort,
    strata_mcp: hasTools,
    strata_tools: toolsPayload,
    strata_compact_policy: reqCompactPolicy,
    strata_access_mode: curModeNow,
    strata_access_scope: curScopeNow,
    strata_access_hint_embedded: true,
    strata_command_scopes: turnScopes,
    strata_ui_lang: isRu() ? "ru" : "en",
  };
  if (effB > 0) body.reasoning_budget_tokens = effB;

  let appliedOffCard = false;
  function applyQwen4OffCardIfNeeded() {
    appliedOffCard = false;
    delete body.temperature;
    delete body.top_p;
    delete body.presence_penalty;
    if (reqEffort === "off") {
      const cfgT = serverSamplingCfg.temperature;
      const cfgP = serverSamplingCfg.top_p;
      if (cfgT == null || Math.abs(cfgT - 1.0) < 1e-6) {
        body.temperature = 0.7;
        appliedOffCard = true;
      }
      if (cfgP == null || Math.abs(cfgP - 0.95) < 1e-6) {
        body.top_p = 0.8;
      }
      const effT = body.temperature !== undefined ? body.temperature : cfgT;
      if (effT == null || effT > 0) {
        body.presence_penalty = 1.5;
      }
    }
  }
  applyQwen4OffCardIfNeeded();

  const curModelLbl = activeMessageModelLabel(c);
  const assistantMsg = { role: "assistant", content: "", reasoning: "", blocks: [], streaming: true, stats: "", model_label: curModelLbl };
  const msgIdx = c.messages.push(assistantMsg) - 1;

  // Create ONE persistent DOM node for this streaming assistant turn (NO innerHTML wipes!)
  const box = $("messages-inner");
  const row = document.createElement("div");
  row.className = "msg msg-assistant";
  row.dataset.midx = String(msgIdx);
  const meta = document.createElement("div");
  meta.className = "msg-meta";
  meta.innerHTML = `<strong>${esc(curModelLbl)}</strong><span class="stream-stats"></span>`;
  const blocksWrap = document.createElement("div");
  blocksWrap.className = "msg-blocks";
  const livePill = document.createElement("div");
  livePill.className = "live-activity";
  livePill.innerHTML = `<span class="pulse"></span><span class="live-phase-txt">Connecting to PolyStrata…</span>`;
  row.append(meta, blocksWrap, livePill);
  box.appendChild(row);
  msgWrap.scrollTop = msgWrap.scrollHeight;

  const livePhaseSpan = livePill.querySelector(".live-phase-txt");
  activeStreamDom = { livePhaseSpan, chatId: c.id };
  streamingChatId = c.id;
  streamingRowEl = row;
  const isViewingStream = () => activeChatId === c.id;
  streamLiveState = {
    chatId: c.id,
    promptTok: (exactHeaderCtx && exactHeaderCtx.total > 0) ? exactHeaderCtx.total : estimateSavedChatTokens(c),
    metricsGenTok: 0,
    charsSinceMetrics: 0,
    lastPaintMs: 0,
  };
  if (isViewingStream() && streamLiveState.promptTok > 0) {
    updateHeaderCtx(streamLiveState.promptTok);
  }
  function bumpLiveStreamTokens(deltaChars = 0, forcePaint = false) {
    if (!streamLiveState || streamLiveState.chatId !== c.id) return;
    if (deltaChars > 0) streamLiveState.charsSinceMetrics += deltaChars;
    if (!isViewingStream()) return;
    const now = performance.now();
    if (!forcePaint && (now - streamLiveState.lastPaintMs) < 120) return;
    streamLiveState.lastPaintMs = now;
    const estGen = streamLiveState.metricsGenTok + Math.round(streamLiveState.charsSinceMetrics / 3.8);
    if (streamLiveState.promptTok > 0) {
      updateHeaderCtx(streamLiveState.promptTok + estGen);
    }
  }

  const blockDoms = []; // parallel to assistantMsg.blocks
  const mcpById = new Map(); // id -> { ev, el }
  let compactTimer = null;
  let compactStartMs = 0;
  let compactBaseTxt = "";

  function stopCompactTimer() {
    if (compactTimer) {
      clearInterval(compactTimer);
      compactTimer = null;
    }
  }

  function setPhaseText(txt) {
    livePhaseSpan.textContent = txt;
    if (!isViewingStream()) {
      const bTxt = $("bg-stream-txt");
      if (bTxt) bTxt.textContent = t("chat.bgActive", { model: curModelLbl, title: c.title || t("chat.newTitle"), phase: txt });
    }
  }

  function maybeFollowMain() {
    if (!isViewingStream()) return;
    if (mainAutoFollow) msgWrap.scrollTop = msgWrap.scrollHeight;
    updateJumpBtn();
  }

  function ensureTextOrThinkBlock(type, piece) {
    const lastB = assistantMsg.blocks[assistantMsg.blocks.length - 1];
    if (lastB && lastB.type === type) {
      lastB.text += piece;
      const dom = blockDoms[blockDoms.length - 1];
      if (type === "think") {
        dom.textNode.appendData(piece);
        dom.metaSpan.textContent = formatThinkMeta(lastB);
        if (dom.state.autoFollow) dom.body.scrollTop = dom.body.scrollHeight;
      } else {
        dom.dirty = true;
      }
    } else {
      // Close previous active think label if switching blocks
      const prevB = assistantMsg.blocks[assistantMsg.blocks.length - 1];
      const prevDom = blockDoms[blockDoms.length - 1];
      if (prevB && prevB.type === "think" && prevDom) {
        prevDom.labelSpan.textContent = "Thought process";
        if (!prevDom.el.dataset.userToggled) prevDom.el.open = false;
      }
      const nb = { type, text: piece };
      assistantMsg.blocks.push(nb);
      const dom = createBlockDom(nb, type === "think");
      dom.dirty = (type === "text");
      blockDoms.push(dom);
      blocksWrap.appendChild(dom.el);
    }
    maybeFollowMain();
  }

  function flushMarkdownBlocks() {
    let changed = false;
    for (let i = 0; i < assistantMsg.blocks.length; i++) {
      if (assistantMsg.blocks[i].type === "text" && blockDoms[i]?.dirty) {
        blockDoms[i].el.innerHTML = renderMarkdown(assistantMsg.blocks[i].text);
        blockDoms[i].dirty = false;
        changed = true;
      }
    }
    if (changed) {
      if (ag) ag.enhanceFileLinks(blocksWrap);
      maybeFollowMain();
    }
  }

  const mcpCounts = { blender: 0, fs: 0, shell: 0, web: 0, other: 0 };
  function mcpCountSummary() {
    const p = [];
    if (mcpCounts.blender) p.push(`Blender ${mcpCounts.blender}`);
    if (mcpCounts.fs) p.push(`Files ${mcpCounts.fs}`);
    if (mcpCounts.shell) p.push(`Shell ${mcpCounts.shell}`);
    if (mcpCounts.web) p.push(`Web ${mcpCounts.web}`);
    if (mcpCounts.other) p.push(`Other ${mcpCounts.other}`);
    return p.length ? ` [${p.join(" · ")}]` : "";
  }

  function handleMcpEvent(ev) {
    if (ev.event === "think_stats") {
      const exactTok = Number(ev.tokens) || 0;
      if (exactTok > 0) {
        for (let i = assistantMsg.blocks.length - 1; i >= 0; i--) {
          if (assistantMsg.blocks[i] && assistantMsg.blocks[i].type === "think") {
            assistantMsg.blocks[i].exactTokens = exactTok;
            const tDom = blockDoms[i];
            if (tDom && tDom.metaSpan) tDom.metaSpan.textContent = formatThinkMeta(assistantMsg.blocks[i]);
            break;
          }
        }
      }
      return;
    }

    // Close previous think block label
    const prevB = assistantMsg.blocks[assistantMsg.blocks.length - 1];
    const prevDom = blockDoms[blockDoms.length - 1];
    if (prevB && prevB.type === "think" && prevDom) {
      prevDom.labelSpan.textContent = "Thought process";
      if (!prevDom.el.dataset.userToggled) prevDom.el.open = false;
    }

    if (ev.event === "user_injected") {
      const qIdx = queuedSteers.findIndex((q) => q.id === ev.id);
      const qItem = qIdx >= 0 ? queuedSteers.splice(qIdx, 1)[0] : null;
      renderSteerQueue();
      const nb = { type: "steer", text: ev.text || qItem?.text || "", images: qItem?.images || [], attachments: qItem?.attachments || [] };
      assistantMsg.blocks.push(nb);
      const dom = createBlockDom(nb, false);
      blockDoms.push(dom);
      blocksWrap.appendChild(dom.el);
      livePhaseSpan.textContent = `Queued message delivered — starting next CoT…${mcpCountSummary()}`;
      addLog("info", `Injected queued user message (${ev.id || "ok"}) directly into active MCP context.`);
      maybeFollowMain();
      return;
    }

    if (ev.event === "compacting") {
      stopCompactTimer();
      compactStartMs = performance.now();
      const bTok = Number(ev.before_tok) || 0;
      const thrTok = Number(ev.threshold) || 0;
      if (bTok > 0) {
        if (streamLiveState && streamLiveState.chatId === c.id) {
          streamLiveState.promptTok = bTok;
          streamLiveState.metricsGenTok = 0;
          streamLiveState.charsSinceMetrics = 0;
        }
        if (isViewingStream()) updateHeaderCtx(bTok);
      }
      const rangeInfo = (bTok > 0 && thrTok > 0)
        ? (isRu() ? ` (${fmtK(bTok)} > порога ${fmtK(thrTok)})` : ` (${fmtK(bTok)} > ${fmtK(thrTok)})`)
        : (bTok > 0 ? ` (${fmtK(bTok)})` : "");
      compactBaseTxt = isRu() ? `Сжатие контекста${rangeInfo}…` : `Compacting context${rangeInfo}…`;
      const paintCompactTick = () => {
        const sec = Math.max(0, Math.floor((performance.now() - compactStartMs) / 1000));
        const lbl = `${compactBaseTxt} ${sec}${isRu() ? "с" : "s"}`;
        setPhaseText(lbl);
        setPrefillState(true, lbl, Math.min(92, 25 + sec * 2));
      };
      paintCompactTick();
      compactTimer = setInterval(paintCompactTick, 1000);
      addLog("phase", `Auto-compact started (${ev.reason || "auto"}): ${fmt(bTok)} tok (threshold ${fmt(thrTok)})`);
      maybeFollowMain();
      return;
    }

    if (ev.event === "compacted") {
      stopCompactTimer();
      setPrefillState(false);
      // Remove Undo button from any previous compaction cards so only the latest active card has Undo
      document.querySelectorAll("#messages-inner .compact-undo-btn").forEach((bEl) => bEl.remove());
      const hadPriorContent = assistantMsg.blocks.some((b) => b && (b.type === "think" || b.type === "text" || b.type === "mcp"));
      const isPreEntry = (ev.reason === "pre_entry") || (ev.reason === "emergency_overflow" && !hadPriorContent);
      const effUpTo = isPreEntry ? Math.max(0, msgIdx - 1) : msgIdx;
      const nb = { type: "compaction", ev };
      assistantMsg.blocks.push(nb);
      const dom = createBlockDom(nb, false, true);
      blockDoms.push(dom);
      blocksWrap.appendChild(dom.el);
      if (c.compaction) {
        if (!Array.isArray(c.compactionHistory)) c.compactionHistory = [];
        c.compactionHistory.push(c.compaction);
        if (c.compactionHistory.length > 8) c.compactionHistory.shift();
      }
      c.compaction = {
        mode: "auto",
        reason: ev.reason || "inter_round",
        inlineInMsgIdx: msgIdx,
        upToMsgIdx: effUpTo,
        summary: ev.summary || "",
        detFrame: ev.det_frame || "",
        fullCheckpoint: ev.full_checkpoint || "",
        beforeTok: ev.before_tok || 0,
        afterTok: ev.after_tok || 0,
        reusedTok: ev.reused_tok || 0,
        cacheHitPct: ev.cache_hit_pct || 0,
        durationS: ev.duration_s || 0,
        stage: ev.stage || "stage1_cache_fork",
        createdAt: new Date().toISOString(),
        focus: "",
      };
      if (ev.after_tok) {
        c.lastPromptTokens = ev.after_tok;
        if (streamLiveState && streamLiveState.chatId === c.id) {
          streamLiveState.promptTok = ev.after_tok;
          streamLiveState.metricsGenTok = 0;
          streamLiveState.charsSinceMetrics = 0;
        }
        if (isViewingStream()) updateHeaderCtx(ev.after_tok);
      }
      saveChats();
      setPhaseText(`${t("chat.compactDivTitle")} (${fmtK(ev.before_tok || 0)} → ${fmtK(ev.after_tok || 0)})…`);
      addLog("phase", `Auto-compact complete (${ev.reason || ev.stage}): ${fmt(ev.before_tok)} -> ${fmt(ev.after_tok)} tok (cache ${ev.cache_hit_pct || 0}%, ${ev.duration_s || 0}s)`);
      maybeFollowMain();
      return;
    }

    if (ev.event === "call_discarded") {
      const entry = ev.id ? mcpById.get(ev.id) : null;
      if (entry) {
        if (entry.isAg && ag) ag.clearActionStreamState(entry.el);
        entry.ev.status = t("chat.compactMoved");
        entry.ev.skipped = true;
        if (entry.isAg && ag) {
          ag.updateActionItemEl(entry.el, entry.ev);
          if (entry.grp) entry.grp._labelEl.textContent = ag.summarizeActionGroup(entry.grp._events);
        } else {
          fillMcpCardElement(entry.el, entry.ev);
        }
      }
      addLog("mcp", `CALL_DISCARDED ${ev.id || ""} (${ev.reason || "context_compacted"})`);
      return;
    }

    if (ev.event === "spilled") {
      const msgTxt = t("chat.compactSpilled", { tok: fmt(ev.orig_tokens || 0), path: ev.path || "disk" });
      addLog("info", msgTxt);
      if (ev.kind === "user") toast(msgTxt, "ok");
      return;
    }

    if (ev.event === "limit") {
      const nb = { type: "mcp", ev };
      assistantMsg.blocks.push(nb);
      const dom = createBlockDom(nb, false);
      blockDoms.push(dom);
      blocksWrap.appendChild(dom.el);
      livePhaseSpan.textContent = isRu()
        ? `Лимит шагов MCP (${ev.max_rounds}) – завершение…`
        : `MCP round limit (${ev.max_rounds}) — finalizing…`;
      addLog("mcp", `Round limit (${ev.max_rounds}) reached — finalizing answer.`);
      maybeFollowMain();
      return;
    }

    if (ev.event === "approval_required") {
      const aid = String(ev.approval_id || "");
      const ru = isRu();
      const card = document.createElement("div");
      card.className = `approval-card${ev.risk_level === "high" ? " is-high" : ""}`;
      card.dataset.approvalId = aid;

      const argsObj = ev.arguments && typeof ev.arguments === "object" ? ev.arguments : {};
      let previewTxt = "";
      if (ev.name === "run_command" && argsObj.command) {
        previewTxt = (argsObj.cwd ? `[cwd: ${argsObj.cwd}]\n` : "") + String(argsObj.command);
      } else if (argsObj.path) {
        previewTxt = String(argsObj.path);
      } else if (argsObj.url) {
        previewTxt = `${argsObj.method || "GET"} ${argsObj.url}`;
      } else {
        try { previewTxt = JSON.stringify(argsObj, null, 2); } catch { previewTxt = String(argsObj); }
      }
      if (previewTxt.length > 1800) previewTxt = previewTxt.slice(0, 1800) + "\n…";

      const scopeBtnHtml = ev.scope_key
        ? `<button type="button" class="btn" data-apr="allow_chat" title="${esc(ev.scope_label || "")}">${ru ? "Разрешить в этом чате" : "Allow in this chat"}</button>`
        : "";

      card.innerHTML = `
          <div class="approval-head">
            <div class="approval-head-left">
              <strong>${ru ? "Требуется подтверждение" : "Approval Required"}</strong>
              <span class="approval-tool-tag">${esc(ev.server ? `${ev.server}/${ev.tool || ev.name}` : (ev.name || "tool"))}</span>
              <span style="font-size:11px; color:var(--ink-faint);">${esc(ev.scope ? `${ev.scope} · ${ev.mode || ""}` : (ev.mode || ""))}</span>
            </div>
            <span class="approval-badge" data-apr-badge>${ru ? "Ожидает решения" : "Pending"}</span>
          </div>
          <div class="approval-body" data-apr-body>
            <div class="approval-reason">${esc(ev.reason || (ru ? "Действие требует подтверждения" : "Action requires approval"))}</div>
            ${previewTxt ? `<pre class="approval-cmd">${esc(previewTxt)}</pre>` : ""}
            <input type="text" class="approval-note-input" data-apr-note placeholder="${ru ? "Необязательный комментарий агенту при отказе (напр. «не трогай этот файл»)…" : "Optional note to agent if denying…"}">
            <div class="approval-actions">
              <button type="button" class="btn approval-btn-allow" data-apr="allow_once">${ru ? "Разрешить 1 раз" : "Allow once"}</button>
              ${scopeBtnHtml}
              <button type="button" class="btn btn-danger" data-apr="deny">${ru ? "Отклонить" : "Deny"}</button>
            </div>
          </div>
        `;

      const sendDecision = (decision) => {
        const noteEl = card.querySelector("[data-apr-note]");
        const note = noteEl ? noteEl.value.trim() : "";
        card.querySelectorAll("button[data-apr]").forEach((b) => { b.disabled = true; });
        if (noteEl) noteEl.disabled = true;
        fetch("/v1/access-approve", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Chat-Id": c.id },
          body: JSON.stringify({ approval_id: aid, decision, note }),
        }).catch(() => {});
      };
      card.querySelectorAll("button[data-apr]").forEach((b) => {
        b.addEventListener("click", () => sendDecision(b.dataset.apr));
      });
      const noteInp = card.querySelector("[data-apr-note]");
      if (noteInp) {
        noteInp.addEventListener("keydown", (ke) => {
          if (ke.key === "Enter") {
            ke.preventDefault();
            sendDecision("deny");
          }
        });
      }
      blocksWrap.appendChild(card);
      livePhaseSpan.textContent = ru
        ? `Ожидание подтверждения: ${ev.tool || ev.name}…${mcpCountSummary()}`
        : `Awaiting approval: ${ev.tool || ev.name}…${mcpCountSummary()}`;
      addLog("mcp", `ASK [${ev.mode || ""}] ${ev.tool || ev.name}: ${ev.reason || ""}`);
      // Gently flash Windows taskbar if minimized/unfocused (also triggered server-side in chat_server.py)
      fetch("/local-ui/window", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "flash", count: 5 }),
      }).catch(() => {});
      maybeFollowMain();
      return;
    }

    if (ev.event === "approval_resolved") {
      const aid = String(ev.approval_id || "");
      const card = aid ? blocksWrap.querySelector(`.approval-card[data-approval-id="${CSS.escape(aid)}"]`) : null;
      const ru = isRu();
      const dec = String(ev.decision || "deny");
      if (card) {
        card.classList.add("is-resolved");
        const badge = card.querySelector("[data-apr-badge]");
        if (badge) {
          if (dec === "allow_once" || dec === "allow_chat") {
            badge.classList.add("is-ok");
            badge.textContent = dec === "allow_chat"
              ? (ru ? "Разрешено в чате" : "Allowed in chat")
              : (ru ? "Разрешено (1 раз)" : "Allowed once");
          } else if (dec === "cancelled") {
            badge.classList.add("is-deny");
            badge.textContent = ru ? "Отменено" : "Cancelled";
          } else {
            badge.classList.add("is-deny");
            badge.textContent = ru ? "Отклонено" : "Denied";
          }
        }
        const bodyEl = card.querySelector("[data-apr-body]");
        if (bodyEl) bodyEl.hidden = true;
      }
      livePhaseSpan.textContent = (dec === "allow_once" || dec === "allow_chat")
        ? (ru ? `Выполняется после подтверждения…${mcpCountSummary()}` : `Executing approved tool…${mcpCountSummary()}`)
        : (ru ? `Обработка отказа…${mcpCountSummary()}` : `Handling denial…${mcpCountSummary()}`);
      addLog("mcp", `APPROVAL_RESOLVED ${aid} -> ${dec}`);
      return;
    }

    if (ev.event === "question_required") {
      const qid = String(ev.question_id || "");
      const qs = Array.isArray(ev.questions) ? ev.questions : [];
      const ru = isRu();
      activePendingQuestion = {
        chatId: c.id,
        questionId: qid,
        questions: qs,
        stateByIdx: {},
      };
      renderQuestionDock();
      livePhaseSpan.textContent = ru
        ? `Ожидание твоего ответа (${qs.length} вопр.)…`
        : `Waiting for your answer (${qs.length} question${qs.length === 1 ? "" : "s"})…`;
      addLog("mcp", `QUESTION_REQUIRED ${qid} (${qs.length} q)`);
      fetch("/local-ui/window", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "flash", count: 5 }),
      }).catch(() => {});
      maybeFollowMain();
      return;
    }

    if (ev.event === "question_resolved") {
      const qid = String(ev.question_id || "");
      const prevQs = (activePendingQuestion && activePendingQuestion.questionId === qid)
        ? activePendingQuestion.questions
        : [];
      if (activePendingQuestion && activePendingQuestion.questionId === qid) {
        clearQuestionDock();
      }
      const qBlock = {
        type: "question",
        ev: {
          question_id: qid,
          questions: prevQs,
          answers: Array.isArray(ev.answers) ? ev.answers : [],
          skipped: !!ev.skipped,
        },
      };
      assistantMsg.blocks.push(qBlock);
      const dom = createBlockDom(qBlock, false);
      blockDoms.push(dom);
      blocksWrap.appendChild(dom.el);
      const ru = isRu();
      livePhaseSpan.textContent = ev.skipped
        ? (ru ? "Вопрос пропущен – продолжаем…" : "Question skipped — continuing…")
        : (ru ? "Ответ получен – обдумываю…" : "Answer received — thinking…");
      addLog("mcp", `QUESTION_RESOLVED ${qid}${ev.skipped ? " (skipped)" : ""}`);
      maybeFollowMain();
      return;
    }

    let activeActionGrp = null;
    const lastBlockChild = blocksWrap.lastElementChild;
    if (lastBlockChild && lastBlockChild.classList.contains("ag-action-group")) {
      activeActionGrp = lastBlockChild;
    }
    const ensureActionGroup = () => {
      if (!activeActionGrp || activeActionGrp !== blocksWrap.lastElementChild) {
        activeActionGrp = ag.createActionGroupEl([]);
        blocksWrap.appendChild(activeActionGrp);
      }
      return activeActionGrp;
    };

    const markEarlierStreamingCallsReady = (exceptId) => {
      for (const [eid, ent] of mcpById.entries()) {
        if (eid === exceptId || !ent || !ent.ev) continue;
        if (ent.ev.event === "start" && ent.ev.ok === undefined && !ent.ev._argsReady) {
          ent.ev._argsReady = true;
          ent.ev.status = "ready";
          if (ent.isAg && ag && typeof ag.markActionStreamReady === "function") {
            ag.markActionStreamReady(ent.el);
          } else {
            const title = ent.ev.tool ? `${ent.ev.server ? ent.ev.server + " / " : ""}${ent.ev.tool}` : (ent.ev.name || "MCP Tool");
            const sum = ent.el && ent.el.querySelector ? ent.el.querySelector(":scope > summary") : null;
            const ch = ent.el && ent.el._streamState ? ent.el._streamState.totalChars : 0;
            if (sum) {
              sum.innerHTML = `MCP · ${esc(title)} <span style="color:var(--ink-muted); font-weight:500;">(${esc(isRu() ? "подготовлено" : "ready")}${ch > 0 ? " · " + esc(fmt(ch)) + " ch" : ""})</span>`;
            }
          }
        }
      }
    };

    if (ev.event === "args") {
      if (!ev.id || !ev.delta) return;
      bumpLiveStreamTokens(String(ev.delta).length, false);
      let entry = mcpById.get(ev.id);
      if (!entry) {
        markEarlierStreamingCallsReady(ev.id);
        const rec = { event: "start", id: ev.id, name: ev.name || "tool", status: "preparing…" };
        const nb = { type: "mcp", ev: rec };
        assistantMsg.blocks.push(nb);
        if (ag) {
          const grp = ensureActionGroup();
          const itemEl = ag.createActionItemEl(rec);
          grp._events.push(rec);
          grp._listEl.appendChild(itemEl);
          grp._labelEl.textContent = ag.summarizeActionGroup(grp._events);
          blockDoms.push({ el: itemEl, grp });
          entry = { ev: rec, el: itemEl, grp, isAg: true };
        } else {
          const dom = createBlockDom(nb, false);
          blockDoms.push(dom);
          blocksWrap.appendChild(dom.el);
          entry = { ev: rec, el: dom.el };
        }
        mcpById.set(ev.id, entry);
      }
      if (entry.isAg && ag) {
        ag.appendActionStreamChunk(entry.el, ev.delta);
        return;
      }
      const st = entry.el._streamState;
      if (st) {
        let chunk = String(ev.delta);
        if (st.pendingSlash) { chunk = "\\" + chunk; st.pendingSlash = false; }
        if (chunk.endsWith("\\")) { chunk = chunk.slice(0, -1); st.pendingSlash = true; }
        const decoded = decodeStreamingJsonChunk(chunk);
        st.totalChars += decoded.length;
        st.buf += decoded;
        if (st.buf.length > MCP_STREAM_MAX_CHARS) {
          st.buf = st.buf.slice(st.buf.length - MCP_STREAM_MAX_CHARS);
          st.trimmed = true;
        }
        st.dirty = true;
        const title = entry.ev.tool ? `${entry.ev.server ? entry.ev.server + " / " : ""}${entry.ev.tool}` : (entry.ev.name || "MCP Tool");
        const sum = entry.el.querySelector(":scope > summary");
        if (sum) {
          sum.innerHTML = `MCP · ${esc(title)} <span style="color:var(--accent); font-weight:500;">(preparing… · ${esc(fmt(st.totalChars))} chars)</span>`;
        }
        if (entry.el.open) flushMcpStreamBody(entry.el);
      }
      return;
    }

    if (ev.id && mcpById.has(ev.id)) {
      const entry = mcpById.get(ev.id);
      if (ev.event === "call") {
        markEarlierStreamingCallsReady(ev.id);
        delete entry.ev._argsReady;
      }
      Object.assign(entry.ev, ev);
      if (ev.event === "call") {
        if (entry.isAg && ag) ag.clearActionStreamState(entry.el);
        else if (entry.el._streamState) {
          entry.el._streamState.buf = "";
          entry.el._streamState.textNode = null;
          entry.el._streamState = null;
        }
        const srv = (ev.server || String(entry.ev.name || "").split("__")[0] || "").toLowerCase();
        if (srv === "blender") mcpCounts.blender++;
        else if (srv === "files" || srv === "fs") mcpCounts.fs++;
        else if (srv === "terminal" || srv === "shell") mcpCounts.shell++;
        else if (srv === "web") mcpCounts.web++;
        else mcpCounts.other++;
        entry.ev.status = `running (round ${ev.round || 1})…`;
        livePhaseSpan.textContent = `Running MCP: ${entry.ev.tool || entry.ev.name}…${mcpCountSummary()}`;
        addLog("mcp", `CALL [round ${ev.round || 1}] ${entry.ev.tool || entry.ev.name}`);
      } else if (ev.event === "result") {
        if (entry.isAg && ag) ag.clearActionStreamState(entry.el);
        else if (entry.el._streamState) {
          entry.el._streamState.buf = "";
          entry.el._streamState.textNode = null;
          entry.el._streamState = null;
        }
        entry.ev.status = ev.skipped ? "skipped" : ev.denied ? (isRu() ? "заблокировано" : "denied") : ev.ok ? "ok" : "error";
        livePhaseSpan.textContent = `Thinking on tool result…${mcpCountSummary()}`;
        addLog(ev.ok === false ? "err" : "mcp", `RESULT ${entry.ev.tool || entry.ev.name} -> ${entry.ev.status} (${ev.ms != null ? (ev.ms / 1000).toFixed(1) + "s" : "–"}, ${fmt(ev.chars)} chars${ev.images ? ", " + ev.images.length + " img" : ""})`);
      }
      if (entry.isAg && ag) {
        ag.updateActionItemEl(entry.el, entry.ev);
        if (entry.grp) entry.grp._labelEl.textContent = ag.summarizeActionGroup(entry.grp._events);
        if (ev.event === "result") {
          const tnm = String(entry.ev.tool || entry.ev.name || "").toLowerCase();
          const aObj = (entry.ev.arguments && typeof entry.ev.arguments === "object") ? entry.ev.arguments : {};
          const pVal = String(aObj.path || aObj.file_path || aObj.filepath || "").trim();
          const dm = String(ev.text || entry.ev.text || "").match(/\[diff:([a-zA-Z0-9_-]+)\]/);
          if (ev.ok !== false && !ev.denied && pVal && ["write_file", "edit_file"].includes(tnm) && typeof ag.onFilesMutated === "function") {
            ag.onFilesMutated([{ path: pVal, diffId: dm ? dm[1] : "", deleted: false }]);
          } else {
            ag.refreshAuxPaneIfOpen();
          }
        }
      } else {
        fillMcpCardElement(entry.el, entry.ev);
      }
    } else {
      if (ev.event === "start" || ev.event === "call") {
        markEarlierStreamingCallsReady(ev.id || "");
      }
      const rec = { ...ev, status: ev.event === "start" ? "preparing…" : ev.event === "call" ? "running…" : ev.ok ? "ok" : "working…" };
      const nb = { type: "mcp", ev: rec };
      assistantMsg.blocks.push(nb);
      if (ag) {
        const grp = ensureActionGroup();
        const itemEl = ag.createActionItemEl(rec);
        grp._events.push(rec);
        grp._listEl.appendChild(itemEl);
        grp._labelEl.textContent = ag.summarizeActionGroup(grp._events);
        blockDoms.push({ el: itemEl, grp });
        if (ev.id) mcpById.set(ev.id, { ev: rec, el: itemEl, grp, isAg: true });
      } else {
        const dom = createBlockDom(nb, false);
        blockDoms.push(dom);
        blocksWrap.appendChild(dom.el);
        if (ev.id) mcpById.set(ev.id, { ev: rec, el: dom.el });
      }
      livePhaseSpan.textContent = `MCP: ${rec.tool || rec.name || "tool"} (${rec.status})${mcpCountSummary()}`;
      addLog("mcp", `${(ev.event || "event").toUpperCase()} ${rec.tool || rec.name || "tool"}`);
    }
    maybeFollowMain();
  }

  abortCtrl = new AbortController();
  activeRunAcceptsSteer = !!body.strata_mcp;
  clearServerSteerQueue();
  setPrefillState(false);
  renderSidebar();
  syncStreamingUi();

  // Auto-start or auto-switch PolyStrata to this chat's core model & selected build!
  try {
    const didStartOrSwitch = await ensureEngineReadyForModel(targetModelId, resolvedVariantId || targetVariantId, setPhaseText, abortCtrl.signal);
    if (didStartOrSwitch) {
      body.model = serverModelName || "strata";
      effCtx = getEffectiveMaxCtx(c);
      effB = paceEffectiveBudget(effCtx, reqEffort, reqBudget);
      if (effB > 0) body.reasoning_budget_tokens = effB;
      else delete body.reasoning_budget_tokens;
      body.strata_compact_policy = getChatEffectiveCompactPolicyApi(c, effCtx, effB);
      applyQwen4OffCardIfNeeded();
      const refreshedTools = buildActiveToolsPayload(currentEngineMode(), c);
      body.strata_tools = refreshedTools;
      body.strata_mcp = (refreshedTools.builtin.length + refreshedTools.mcp.length) > 0 || turnScopes.includes("grill-me");
      activeRunAcceptsSteer = !!body.strata_mcp;
      syncStreamingUi();
      setPhaseText(isRu() ? `${curModelLbl} готова – отправляю запрос…` : `${curModelLbl} ready — sending prompt…`);
    }
  } catch (startErr) {
    if (startErr.name === "AbortError") {
      livePill.remove();
      assistantMsg.streaming = false;
      abortCtrl = null; streamingChatId = null; streamingRowEl = null; activeStreamDom = null; streamLiveState = null;
      renderSidebar(); syncStreamingUi(); updateHeaderCtx(null);
      return;
    }
    const note = `**Error:** ${startErr.message}`;
    assistantMsg.content = note;
    assistantMsg.streaming = false;
    ensureTextOrThinkBlock("text", note);
    flushMarkdownBlocks();
    toast(startErr.message, "err");
    addLog("err", startErr.message);
    livePill.remove();
    abortCtrl = null; streamingChatId = null; streamingRowEl = null; activeStreamDom = null; streamLiveState = null;
    renderSidebar(); syncStreamingUi(); updateHeaderCtx(null);
    return;
  }

  const sampNote = appliedOffCard ? `, T=${body.temperature}, top_p=${body.top_p ?? serverSamplingCfg.top_p}, presence_penalty=${body.presence_penalty ?? 0}` : "";
  addLog("info", `Request started (effort=${reqEffort}${sampNote}, think_cap=${effB || "off"}, policy=${body.strata_compact_policy}, mcp=${body.strata_mcp})`);

  const t0 = performance.now();
  let usage = null;
  let lastMdFlush = 0;

  try {
    const reqHeaders = { "Content-Type": "application/json", "X-Chat-Id": c.id };
    if (activeProj && activeProj.path) reqHeaders["X-Project-Path"] = activeProj.path;
    const resp = await fetch("/v1/chat/completions", {
      method: "POST",
      headers: reqHeaders,
      body: JSON.stringify(body),
      signal: abortCtrl.signal
    });
    if (!resp.ok) {
      let errTxt = `HTTP ${resp.status}`;
      try { const j = await resp.json(); errTxt = j.error?.message || errTxt; } catch {}
      throw new Error(errTxt);
    }

    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop() || "";

      for (const rawLine of lines) {
        const ln = rawLine.trim();
        if (!ln.startsWith("data:")) continue;
        const dataStr = ln.slice(5).trim();
        if (dataStr === "[DONE]") continue;
        let obj;
        try { obj = JSON.parse(dataStr); } catch { continue; }
        if (obj.error) {
          throw new Error(obj.error.message || obj.error.type || "Server error");
        }

        if (obj.prompt_progress) {
          const pp = obj.prompt_progress;
          const total = pp.total || pp.prompt_tokens || 0;
          const proc = pp.processed || pp.done || 0;
          if (total > 0) {
            if (streamLiveState && streamLiveState.chatId === c.id) {
              streamLiveState.promptTok = total;
              streamLiveState.metricsGenTok = 0;
              streamLiveState.charsSinceMetrics = 0;
              bumpLiveStreamTokens(0, true);
            }
            const pct = Math.min(100, Math.round((proc / total) * 100));
            setPrefillState(true, `Reading prompt: ${fmt(proc)} / ${fmt(total)} tokens (${pct}%)`, pct);
            setPhaseText(`Reading prompt (${pct}%)…`);
          }
        }
        if (obj.strata_mcp) {
          setPrefillState(false);
          handleMcpEvent(obj.strata_mcp);
        }
        if (obj.usage) {
          usage = obj.usage;
          if (streamLiveState && streamLiveState.chatId === c.id && usage.prompt_tokens > 0) {
            streamLiveState.promptTok = usage.prompt_tokens;
            streamLiveState.metricsGenTok = usage.completion_tokens || 0;
            streamLiveState.charsSinceMetrics = 0;
            bumpLiveStreamTokens(0, true);
          }
        }

        const delta = obj.choices?.[0]?.delta;
        if (delta) {
          if (delta.reasoning_content || delta.reasoning) {
            stopCompactTimer();
            setPrefillState(false);
            const piece = delta.reasoning_content || delta.reasoning;
            assistantMsg.reasoning += piece;
            ensureTextOrThinkBlock("think", piece);
            setPhaseText("Thinking…");
            bumpLiveStreamTokens(piece.length, false);
          }
          if (delta.content) {
            stopCompactTimer();
            setPrefillState(false);
            assistantMsg.content += delta.content;
            ensureTextOrThinkBlock("text", delta.content);
            setPhaseText("Writing reply…");
            bumpLiveStreamTokens(delta.content.length, false);
          }
        }
      }

      const now = performance.now();
      if (now - lastMdFlush > 70) {
        lastMdFlush = now;
        flushMarkdownBlocks();
      }
    }
    flushMarkdownBlocks();
  } catch (err) {
    if (err.name === "AbortError") {
      // Finalize any still-running MCP action rows so spinners don't stay stuck forever
      for (const [, entry] of mcpById.entries()) {
        if (entry && entry.ev && entry.ev.ok === undefined && (entry.ev.status || "").includes("…")) {
          entry.ev.status = "stopped";
          entry.ev.skipped = true;
          if (entry.isAg && ag) ag.updateActionItemEl(entry.el, entry.ev);
          else fillMcpCardElement(entry.el, entry.ev);
        }
      }
      const note = "*(generation stopped)*";
      assistantMsg.content += (assistantMsg.content ? "\n\n" : "") + note;
      ensureTextOrThinkBlock("text", (assistantMsg.content ? "\n\n" : "") + note);
      flushMarkdownBlocks();
      // Refresh Background Tasks in case an external process is still running so user can Kill it
      if (ag && ag.pollBgTasks) ag.pollBgTasks();
    } else {
      const note = `**Error:** ${err.message}`;
      assistantMsg.content = note;
      ensureTextOrThinkBlock("text", note);
      flushMarkdownBlocks();
      toast(err.message, "err");
      addLog("err", err.message);
    }
  } finally {
    stopCompactTimer();
    const dt = (performance.now() - t0) / 1000;
    assistantMsg.streaming = false;
    activeStreamDom = null;

    // Finalize last think block label if still marked "Thinking…" (and apply exact reasoning_tokens for non-MCP turns)
    const exactReasonTok = Number(usage?.completion_tokens_details?.reasoning_tokens) || 0;
    if (exactReasonTok > 0) {
      for (let i = assistantMsg.blocks.length - 1; i >= 0; i--) {
        const tb = assistantMsg.blocks[i];
        if (tb && tb.type === "think" && !tb.exactTokens) {
          tb.exactTokens = exactReasonTok;
          if (blockDoms[i] && blockDoms[i].metaSpan) blockDoms[i].metaSpan.textContent = formatThinkMeta(tb);
          break;
        }
      }
    }
    const lastB = assistantMsg.blocks[assistantMsg.blocks.length - 1];
    const lastDom = blockDoms[blockDoms.length - 1];
    if (lastB && lastB.type === "think" && lastDom) {
      lastDom.labelSpan.textContent = "Thought process";
    }

    const compTok = usage?.completion_tokens;
    const promptTok = usage?.prompt_tokens;
    if (promptTok && promptTok > 0) {
      // Track saved-chat prompt baseline (if MCP ran many rounds, estimateSavedChatTokens gives saved baseline)
      c.lastPromptTokens = Math.min(promptTok, Math.max(estimateSavedChatTokens(c) + 12000, 0));
    }
    const parts = [`${dt.toFixed(1)}s`];
    if (compTok) parts.push(`${fmt(compTok)} tok (${(compTok / Math.max(dt, 0.1)).toFixed(1)} t/s wall)`);
    if (promptTok) parts.push(`prompt ${fmt(promptTok)}`);
    parts.push(`effort: ${reqEffort}`);
    assistantMsg.stats = parts.join(" · ");
    meta.querySelector(".stream-stats").textContent = assistantMsg.stats;

    livePill.remove();
    if ($("plan-mode-badge")) $("plan-mode-badge").hidden = true;
    if (activePendingQuestion && activePendingQuestion.chatId === c.id) clearQuestionDock();

    // Detect created/updated Plan .md files & Rules/Skills changes in this turn!
    const chatPlansPrefix = getChatDir(c) ? (getChatDir(c).toLowerCase() + "\\plans\\") : "";
    const writtenPlanPaths = new Set();
    let touchedCustomizations = false;
    let finalizedNonDraftCustom = false;
    for (const b of (assistantMsg.blocks || [])) {
      if (!b || b.type !== "mcp" || !b.ev || b.ev.ok === false || b.ev.denied) continue;
      const tnm = String(b.ev.tool || b.ev.name || "").toLowerCase();
      const aObj = (b.ev.arguments && typeof b.ev.arguments === "object") ? b.ev.arguments : {};
      const pVal = String(aObj.path || aObj.file_path || aObj.filepath || "").trim();
      const pLow = pVal.toLowerCase();
      const cmdStr = String(aObj.command || "").toLowerCase();
      if (["write_file", "edit_file"].includes(tnm) && pVal) {
        if (chatPlansPrefix && pLow.startsWith(chatPlansPrefix) && pLow.endsWith(".md")) {
          writtenPlanPaths.add(pVal);
        }
        if (pLow.endsWith(".md") && (pLow.includes("\\rules\\") || pLow.includes("\\skills\\"))) {
          touchedCustomizations = true;
          if (!pLow.includes("_draft")) finalizedNonDraftCustom = true;
        }
      } else if (tnm === "run_command" && (cmdStr.includes("\\rules\\") || cmdStr.includes("\\skills\\") || cmdStr.includes("_draft"))) {
        touchedCustomizations = true;
        if (/rename-item|move-item/.test(cmdStr) && cmdStr.includes("_draft")) finalizedNonDraftCustom = true;
      }
    }
    for (const pp of writtenPlanPaths) {
      const pb = { type: "plan_card", path: pp, name: pp.split(/[\\/]/).pop() || "plan.md" };
      assistantMsg.blocks.push(pb);
      blocksWrap.appendChild(createBlockDom(pb, false).el);
    }
    if (finalizedNonDraftCustom && c.activeMakeScope) {
      delete c.activeMakeScope;
    }
    if (touchedCustomizations) {
      customizationsRevision++;
      refreshAssembledPrompt(c, { force: true });
    }

    if (ag) {
      const chBar = ag.createChangesBarEl(assistantMsg);
      if (chBar) blocksWrap.appendChild(chBar);
      ag.refreshAuxPaneIfOpen();
    }
    c.updatedAt = Date.now();
    const act = document.createElement("div");
    act.className = "msg-actions";
    act.innerHTML = `<button type="button" class="btn btn-ghost copy-msg-btn" data-midx="${msgIdx}">${esc(t("chat.copy"))}</button>` +
      `<button type="button" class="btn btn-ghost regen-btn">${esc(t("chat.regenerate"))}</button>`;
    row.appendChild(act);

    addLog("info", `Done in ${dt.toFixed(1)}s (${compTok ? compTok + " tok" : "no usage"})`);

    abortCtrl = null;
    const finishedInBg = !isViewingStream();
    streamingChatId = null;
    streamingRowEl = null;
    streamLiveState = null;
    activeRunAcceptsSteer = false;
    queuedSteers = [];
    setPrefillState(false);
    saveChats();
    renderSidebar();
    syncStreamingUi();
    if (ag) {
      ag.enhanceFileLinks(blocksWrap);
      if (!finishedInBg) ag.renderMinimap();
    }
    if (finishedInBg) {
      toast(t("chat.bgReadyToast", { title: c.title || t("chat.newTitle") }), "ok");
    }
    exactHeaderCtx = null;
    updateHeaderCtx(null);
    requestExactHeaderCtx({ immediate: true });
    updateJumpBtn();
  }
}
