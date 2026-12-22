/* PolyStudio App – State, PACE v2 context math, chat/draft/model persistence & tool schemas */
"use strict";

/* ===== State & PACE v2 Context Math ===== */
const PACE_MIN_CTX = 65536;
const PACE_CUSTOM_STEP = 1024;
const PACE_CUSTOM_MIN = 16384;
const PACE_BUDGET_OPTIONS = [4096, 8192, 12288, 16384, 32768, 65536, 131072];
const PACE_BUDGET_MIN_CTX = {
  4096: 65536, 8192: 65536, 12288: 65536, 16384: 65536, 32768: 131072, 65536: 262144, 131072: 524288,
};
function paceMaxReasoningBudget(ctx) {
  const c = Math.max(PACE_MIN_CTX, Number(ctx) || 131072);
  if (c < 131072) return 16384;
  if (c < 262144) return 32768;
  if (c < 524288) return 65536;
  return 131072;
}
function paceCompactSummaryCap(ctx) {
  const c = Math.max(PACE_MIN_CTX, Number(ctx) || 131072);
  if (c < 131072) return 2304;
  return 2816;
}
function paceEffectiveBudget(ctx, effort, rawBudget) {
  if (String(effort || "").toLowerCase() === "off") return 0;
  const bMax = paceMaxReasoningBudget(ctx);
  const n = Number(rawBudget);
  if (!n || n <= 0) return Math.min(12288, bMax);
  return Math.min(n, bMax);
}
function paceMaxCustomCompactLimit(ctx, bEff) {
  const c = Math.max(PACE_MIN_CTX, Number(ctx) || 131072);
  const b = Math.max(0, Math.min(Number(bEff) || 0, paceMaxReasoningBudget(c)));
  const rComp = 512 + paceCompactSummaryCap(c);
  const thinkNeed = b > 0 ? (b + 32 + 512) : 0;
  const thetaMax = Math.max(4096, c - Math.max(thinkNeed, rComp) - 8);
  return Math.max(4096, Math.floor(thetaMax / PACE_CUSTOM_STEP) * PACE_CUSTOM_STEP);
}
function paceSnapCustomCompactLimit(raw, ctx, bEff) {
  const c = Math.max(PACE_MIN_CTX, Number(ctx) || 131072);
  const maxLim = paceMaxCustomCompactLimit(c, bEff);
  const minLim = Math.min(PACE_CUSTOM_MIN, maxLim);
  const num = Number(raw);
  if (!Number.isFinite(num) || num <= 0) {
    const def = Math.round((0.75 * c) / PACE_CUSTOM_STEP) * PACE_CUSTOM_STEP;
    return Math.max(minLim, Math.min(maxLim, def));
  }
  const snapped = Math.round(num / PACE_CUSTOM_STEP) * PACE_CUSTOM_STEP;
  return Math.max(minLim, Math.min(maxLim, snapped));
}
function paceCompactionThreshold(ctx, bEff, policy = "auto", customLimit = null) {
  const c = Math.max(PACE_MIN_CTX, Number(ctx) || 131072);
  const b = Math.max(0, Math.min(Number(bEff) || 0, paceMaxReasoningBudget(c)));
  const rComp = 512 + paceCompactSummaryCap(c);
  const thinkNeed = b > 0 ? (b + 32 + 512) : 0;
  const thetaMax = Math.max(4096, c - Math.max(thinkNeed, rComp) - 8);
  const p = String(policy || "auto").trim().toLowerCase();
  const cm = p.match(/^custom:(\d+)$/);
  if (cm) {
    return paceSnapCustomCompactLimit(Number(cm[1]), c, b);
  }
  if (p === "custom") {
    return paceSnapCustomCompactLimit(customLimit, c, b);
  }
  if (p === "balanced") return Math.min(Math.floor(0.80 * c), thetaMax);
  if (p === "vram") return Math.min(Math.floor(0.65 * c), thetaMax);
  return thetaMax;
}
function formatCompactPolicyForApi(policy, customLimit, ctx, bEff) {
  const p = String(policy || "auto").trim().toLowerCase();
  const cm = p.match(/^custom:(\d+)$/);
  if (cm) {
    return `custom:${paceSnapCustomCompactLimit(Number(cm[1]), ctx, bEff)}`;
  }
  if (p === "custom") {
    return `custom:${paceSnapCustomCompactLimit(customLimit, ctx, bEff)}`;
  }
  return ["auto", "balanced", "vram"].includes(p) ? p : "auto";
}

let prefs = {
  effort: "high",
  budget: "12288",
  compactPolicy: "auto",
  systemPreset: "auto",
  toolsByMode: JSON.parse(JSON.stringify(DEFAULT_TOOLS_BY_MODE)),
};
try {
  const saved = JSON.parse(localStorage.getItem(STORAGE_PREFS) || "{}");
  Object.assign(prefs, saved);
  delete prefs.maxTokens;
  delete prefs.systemPrompt;
  // Migrate legacy numeric autoCompact / empty or unlimited budget cleanly
  if (!["auto", "balanced", "vram", "custom"].includes(String(prefs.compactPolicy || ""))) {
    const oldAc = String(saved.autoCompact || "");
    prefs.compactPolicy = ["auto", "balanced", "vram", "custom"].includes(oldAc) ? oldAc : "auto";
  }
  delete prefs.autoCompact;
  const bNum = Number(prefs.budget);
  if (!PACE_BUDGET_OPTIONS.includes(bNum)) {
    prefs.budget = "12288";
  } else {
    prefs.budget = String(bNum);
  }
  if (!["auto", "none", "coding", "blender"].includes(String(prefs.systemPreset || ""))) {
    prefs.systemPreset = "auto";
  }
  if (!prefs.toolsByMode || typeof prefs.toolsByMode !== "object") {
    prefs.toolsByMode = JSON.parse(JSON.stringify(DEFAULT_TOOLS_BY_MODE));
  }
  for (const mk of ["coding", "blender3d"]) {
    const def = DEFAULT_TOOLS_BY_MODE[mk];
    const cur = prefs.toolsByMode[mk];
    if (!cur || typeof cur !== "object") {
      prefs.toolsByMode[mk] = { builtin: def.builtin.slice(), mcp: def.mcp.slice() };
    } else {
      cur.builtin = Array.isArray(cur.builtin)
        ? cur.builtin.filter((g) => BUILTIN_GROUP_IDS.includes(g))
        : def.builtin.slice();
      cur.mcp = Array.isArray(cur.mcp)
        ? cur.mcp.map((s) => String(s).trim()).filter(Boolean)
        : def.mcp.slice();
    }
  }
} catch {}

const STORAGE_DRAFT = "polystrata_draft_state_v1";
const STORAGE_LAST_NEW_CHAT_MODEL = "polystrata_last_new_chat_model_v1";
const VALID_EFFORTS = ["off", "low", "high", "xhigh"];
const VALID_COMPACT_POLICIES = ["auto", "balanced", "vram", "custom"];
const VALID_SYSTEM_PRESETS = ["auto", "none", "coding", "blender"];
const VALID_ACCESS_SCOPES = ["chat", "project", "desktop"];
const VALID_ACCESS_MODES = ["read-only-deny", "read-only-ask", "ask", "turbo"];
const ACCESS_SCOPE_META = {
  "chat": {
    shortRu: "Чат", shortEn: "Chat",
    titleRu: "Чат", titleEn: "Chat",
    descRu: "Только папка этого чата (scratch, файлы, планы). Выход наружу не рекомендуется и идёт через подтверждение.",
    descEn: "Current chat folder only (scratch, uploads, plans). Out-of-scope access is discouraged and asks approval.",
  },
  "project": {
    shortRu: "Проект", shortEn: "Project",
    titleRu: "Проект", titleEn: "Project",
    descRu: "Папка активного проекта + папка чата. Выход наружу не рекомендуется и идёт через подтверждение.",
    descEn: "Active project folder + chat folder. Out-of-scope access is discouraged and asks approval.",
  },
  "desktop": {
    shortRu: "ПК", shortEn: "Desktop",
    titleRu: "ПК", titleEn: "Desktop",
    descRu: "Весь компьютер (с нерушимой защитой от уничтожения ОС и диска).",
    descEn: "Entire PC (still guarded by unbypassable OS/disk destruction protection).",
  },
};
const ACCESS_MODE_META = {
  "read-only-deny": {
    shortRu: "RO (Deny)", shortEn: "RO (Deny)",
    titleRu: () => "Read-Only (Deny)",
    titleEn: () => "Read-Only (Deny)",
    descRu: (sc) => sc === "desktop"
      ? "Только чтение, скриншоты и безопасные команды. Всё остальное сразу блокируется без вопросов."
      : "Только чтение и безопасные команды внутри зоны. Правки и выход наружу сразу блокируются.",
    descEn: (sc) => sc === "desktop"
      ? "Reads, screenshots & safe commands only. Everything else is immediately denied."
      : "Reads & safe commands inside scope only. Edits and outside-scope access are denied.",
    dot: () => "var(--accent)",
  },
  "read-only-ask": {
    shortRu: "RO (Ask)", shortEn: "RO (Ask)",
    titleRu: () => "Read-Only (Ask)",
    titleEn: () => "Read-Only (Ask)",
    descRu: (sc) => sc === "desktop"
      ? "Правки файлов запрещены, чтение и скриншоты свободны, спорные команды – через подтверждение."
      : "Правки запрещены, чтение внутри зоны свободно, спорные команды и выход наружу – через подтверждение.",
    descEn: (sc) => sc === "desktop"
      ? "Edits denied, reads & screenshots allowed, uncertain commands pause for your approval."
      : "Edits denied, in-scope reads allowed, uncertain commands & outside reads ask approval.",
    dot: () => "var(--accent)",
  },
  "ask": {
    shortRu: "Ask", shortEn: "Ask",
    titleRu: () => "Ask (Подтверждение)",
    titleEn: () => "Ask (Review)",
    descRu: (sc) => sc === "desktop"
      ? "Чтение свободно; спрашивает перед каждой правкой, командой, скачиванием и внешним MCP."
      : "Чтение внутри зоны свободно; правки, команды, скачивания, MCP и выход наружу – через подтверждение.",
    descEn: (sc) => sc === "desktop"
      ? "Reads allowed; prompts before edits, mutating commands, downloads, POST & external MCP."
      : "In-scope reads allowed; edits, commands, downloads, MCP & outside-scope access ask approval.",
    dot: () => "#3b82f6",
  },
  "turbo": {
    shortRu: "Turbo", shortEn: "Turbo",
    titleRu: (sc) => sc === "desktop" ? "Turbo (Полный авто)" : "Turbo (Авто в зоне)",
    titleEn: (sc) => sc === "desktop" ? "Turbo (Full Auto)" : "Turbo (Auto in scope)",
    descRu: (sc) => sc === "desktop"
      ? "Всё без подтверждений по всему ПК (кроме нерушимой защиты от уничтожения ОС/диска)."
      : (sc === "chat"
        ? "Авто внутри папки чата. Спрашивает выход наружу, конфиги PolyStudio, опасные команды и MCP."
        : "Авто внутри проекта и чата. Спрашивает выход наружу, .git/.env, конфиги, опасные команды и MCP."),
    descEn: (sc) => sc === "desktop"
      ? "No prompts across the PC (still protected by unbypassable OS/disk destruction guard)."
      : (sc === "chat"
        ? "Autonomous inside chat folder. Prompts on outside paths, dangerous commands & external MCP."
        : "Autonomous inside project & chat. Prompts on outside paths, .git/.env, dangerous commands & MCP."),
    dot: (sc) => sc === "desktop" ? "var(--err)" : "var(--ok)",
  },
};

function normalizeToolsEntry(raw) {
  if (!raw || typeof raw !== "object") return null;
  const builtin = Array.isArray(raw.builtin)
    ? BUILTIN_GROUP_IDS.filter((g) => raw.builtin.includes(g))
    : BUILTIN_GROUP_IDS.slice();
  const mcp = Array.isArray(raw.mcp)
    ? Array.from(new Set(raw.mcp.map((s) => String(s || "").trim()).filter(Boolean))).sort()
    : [];
  return { builtin, mcp };
}
function normalizeToolsOverrideMap(raw) {
  if (!raw || typeof raw !== "object") return null;
  const out = {};
  for (const mk of ["coding", "blender3d"]) {
    if (raw[mk] && typeof raw[mk] === "object") {
      out[mk] = normalizeToolsEntry(raw[mk]);
    }
  }
  return Object.keys(out).length ? out : null;
}
function normalizeComposerDraft(raw, fallbackText = "") {
  const segs = [];
  if (raw && typeof raw === "object" && Array.isArray(raw.segments)) {
    for (const s of raw.segments) {
      if (!s || typeof s !== "object") continue;
      if (s.type === "text") {
        const t = String(s.text ?? "");
        if (t) segs.push({ type: "text", text: t });
      } else if (s.type === "quote" && String(s.fullText || "").trim()) {
        segs.push({
          type: "quote",
          id: String(s.id || genShortId()),
          preview: String(s.preview || makeQuotePreview(s.fullText)),
          fullText: String(s.fullText),
          msgRole: String(s.msgRole || "assistant"),
        });
      } else if (s.type === "cmd" && String(s.cmdId || "").trim()) {
        segs.push({
          type: "cmd",
          cmdId: String(s.cmdId),
          label: String(s.label || ("/" + s.cmdId)),
          kind: s.kind === "skill" ? "skill" : "command",
          skillName: String(s.skillName || ""),
          skillPath: String(s.skillPath || ""),
          scope: String(s.scope || ""),
        });
      }
    }
  } else if (fallbackText) {
    segs.push({ type: "text", text: String(fallbackText) });
  }
  const comments = [];
  if (raw && typeof raw === "object" && Array.isArray(raw.comments)) {
    for (const cm of raw.comments) {
      if (!cm || typeof cm !== "object" || !String(cm.comment || "").trim()) continue;
      comments.push({
        id: String(cm.id || genShortId()),
        path: String(cm.path || ""),
        name: String(cm.name || ""),
        startLine: Number(cm.startLine) || 0,
        endLine: Number(cm.endLine) || 0,
        before: String(cm.before || ""),
        selection: String(cm.selection || ""),
        after: String(cm.after || ""),
        comment: String(cm.comment || ""),
      });
    }
  }
  return { segments: segs, comments };
}
function genShortId() {
  return (Date.now().toString(36) + Math.random().toString(36).slice(2, 6)).slice(-8);
}
function makeQuotePreview(txt) {
  const clean = String(txt || "").replace(/\s+/g, " ").trim();
  if (!clean) return "";
  return clean.length > 42 ? clean.slice(0, 40) + "…" : clean;
}
function composerSegmentsToPlain(segs) {
  if (!Array.isArray(segs)) return "";
  return segs.map((s) => {
    if (!s) return "";
    if (s.type === "text") return s.text || "";
    if (s.type === "cmd") return s.label || ("/" + (s.cmdId || ""));
    if (s.type === "quote") return `«${s.preview || makeQuotePreview(s.fullText)}»`;
    return "";
  }).join("");
}
function defaultDraftState() {
  return {
    effort: "high",
    budget: "12288",
    compactPolicy: "auto",
    compactCustomLimit: null,
    systemPreset: "auto",
    draftText: "",
    draftComposer: { segments: [], comments: [] },
    chatAddendum: "",
    projectId: null,
    toolsOverride: null,
    accessMode: "",
    accessScope: "",
    lastNewChatModelId: "",
    lastNewChatVariantId: "",
    updatedAt: 0,
  };
}
function normalizeDraftStateObj(raw) {
  const d = defaultDraftState();
  if (!raw || typeof raw !== "object") return d;
  if (VALID_EFFORTS.includes(String(raw.effort || ""))) d.effort = String(raw.effort);
  const bNum = Number(raw.budget);
  if (PACE_BUDGET_OPTIONS.includes(bNum)) d.budget = String(bNum);
  const cp = String(raw.compactPolicy || "").trim().toLowerCase();
  const cm = cp.match(/^custom:(\d+)$/);
  if (cm) {
    d.compactPolicy = "custom";
    d.compactCustomLimit = Number(cm[1]) || null;
  } else if (VALID_COMPACT_POLICIES.includes(cp)) {
    d.compactPolicy = cp;
  }
  if (Number(raw.compactCustomLimit) > 0) d.compactCustomLimit = Math.round(Number(raw.compactCustomLimit));
  if (VALID_SYSTEM_PRESETS.includes(String(raw.systemPreset || ""))) d.systemPreset = String(raw.systemPreset);
  d.draftText = typeof raw.draftText === "string" ? raw.draftText : "";
  d.draftComposer = normalizeComposerDraft(raw.draftComposer, d.draftText);
  d.chatAddendum = typeof raw.chatAddendum === "string" ? raw.chatAddendum : "";
  d.projectId = raw.projectId ? String(raw.projectId) : null;
  d.toolsOverride = normalizeToolsOverrideMap(raw.toolsOverride);
  const am = String(raw.accessMode || "").trim().toLowerCase();
  const as = String(raw.accessScope || "").trim().toLowerCase();
  if (am === "project-turbo") {
    d.accessMode = "turbo";
    d.accessScope = VALID_ACCESS_SCOPES.includes(as) ? as : "project";
  } else {
    d.accessMode = VALID_ACCESS_MODES.includes(am) ? am : "";
    d.accessScope = VALID_ACCESS_SCOPES.includes(as) ? as : "";
  }
  d.lastNewChatModelId = typeof raw.lastNewChatModelId === "string" ? raw.lastNewChatModelId : "";
  d.lastNewChatVariantId = typeof raw.lastNewChatVariantId === "string" ? raw.lastNewChatVariantId : "";
  d.updatedAt = Number(raw.updatedAt) || 0;
  return d;
}

let draftState = (() => {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_DRAFT) || "null");
    if (saved && typeof saved === "object") return normalizeDraftStateObj(saved);
  } catch {}
  return defaultDraftState();
})();

let draftSaveTmr = null;
function persistDraftStateNow({ keepalive = false } = {}) {
  clearTimeout(draftSaveTmr);
  draftSaveTmr = null;
  const payload = {
    draftText: draftState.draftText || "",
    draftComposer: draftState.draftComposer || { segments: [], comments: [] },
    effort: draftState.effort || "high",
    budget: draftState.budget || "12288",
    compactPolicy: draftState.compactPolicy || "auto",
    compactCustomLimit: draftState.compactCustomLimit || null,
    systemPreset: draftState.systemPreset || "auto",
    chatAddendum: draftState.chatAddendum || "",
    projectId: draftState.projectId || null,
    toolsOverride: draftState.toolsOverride || null,
    accessMode: draftState.accessMode || "",
    accessScope: draftState.accessScope || "",
    lastNewChatModelId: draftState.lastNewChatModelId || "",
    lastNewChatVariantId: draftState.lastNewChatVariantId || "",
    updatedAt: draftState.updatedAt || Date.now(),
  };
  try { localStorage.setItem(STORAGE_DRAFT, JSON.stringify(payload)); } catch {}
  try {
    fetch("/local-draft-state", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      keepalive: !!keepalive,
    }).catch(() => {});
  } catch {}
}
function saveDraftState({ keepalive = false, immediate = false } = {}) {
  draftState.updatedAt = Date.now();
  try { localStorage.setItem(STORAGE_DRAFT, JSON.stringify(draftState)); } catch {}
  if (immediate || keepalive) {
    persistDraftStateNow({ keepalive });
  } else {
    clearTimeout(draftSaveTmr);
    draftSaveTmr = setTimeout(() => persistDraftStateNow({ keepalive: false }), 420);
  }
}
async function syncDraftStateFromDisk() {
  try {
    const r = await fetch("/local-draft-state", { cache: "no-store" });
    if (!r.ok) return;
    const disk = await r.json();
    if (!disk || typeof disk !== "object" || !Object.keys(disk).length) return;
    const norm = normalizeDraftStateObj(disk);
    if ((norm.updatedAt || 0) > (draftState.updatedAt || 0)) {
      draftState = norm;
      try { localStorage.setItem(STORAGE_DRAFT, JSON.stringify(draftState)); } catch {}
      if (norm.lastNewChatModelId || norm.lastNewChatVariantId) {
        try {
          if (!localStorage.getItem(STORAGE_LAST_NEW_CHAT_MODEL)) {
            localStorage.setItem(STORAGE_LAST_NEW_CHAT_MODEL, JSON.stringify({
              model_id: norm.lastNewChatModelId || "",
              variant_id: norm.lastNewChatVariantId || "",
            }));
          }
        } catch {}
      }
      if (!currentChat()) {
        const defSel = resolveDefaultNewChatSelection();
        if (defSel && defSel.model_id) draftSelectedModelId = defSel.model_id;
        if (defSel && defSel.variant_id) draftSelectedVariantId = defSel.variant_id;
        applyActiveChatToComposer({ refreshPrompt: true });
      }
    } else if ((draftState.updatedAt || 0) > (norm.updatedAt || 0)) {
      persistDraftStateNow({ keepalive: false });
    }
  } catch {}
}

let chatPatchTmr = null;
let pendingChatPatch = null; // { chatId, patch }
function flushChatPatchNow({ keepalive = false } = {}) {
  clearTimeout(chatPatchTmr);
  chatPatchTmr = null;
  if (!pendingChatPatch) return;
  const { chatId, patch } = pendingChatPatch;
  pendingChatPatch = null;
  try {
    fetch("/local-chat-patch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: chatId, patch }),
      keepalive: !!keepalive,
    }).catch(() => {});
  } catch {}
}
function patchChatMeta(c, patch, { immediate = false, keepalive = false } = {}) {
  if (!c || !c.id || !patch || typeof patch !== "object") return;
  Object.assign(c, patch);
  try { saveChatsLocalOnly(); } catch {}
  if (pendingChatPatch && pendingChatPatch.chatId === c.id) {
    Object.assign(pendingChatPatch.patch, patch);
  } else {
    if (pendingChatPatch) flushChatPatchNow({ keepalive: false });
    pendingChatPatch = { chatId: c.id, patch: { ...patch } };
  }
  if (immediate || keepalive) {
    flushChatPatchNow({ keepalive });
  } else {
    clearTimeout(chatPatchTmr);
    chatPatchTmr = setTimeout(() => flushChatPatchNow({ keepalive: false }), 450);
  }
}

function currentEngineMode() {
  return ($("engine-mode-select") && $("engine-mode-select").value) || "coding";
}
function getModeTools(mode = currentEngineMode()) {
  const mk = mode === "blender3d" ? "blender3d" : "coding";
  if (!prefs.toolsByMode[mk]) {
    const def = DEFAULT_TOOLS_BY_MODE[mk];
    prefs.toolsByMode[mk] = { builtin: def.builtin.slice(), mcp: def.mcp.slice() };
  }
  return prefs.toolsByMode[mk];
}
function getAllKnownMcpNames() {
  const set = new Set();
  for (const mk of ["coding", "blender3d"]) {
    const cfg = configuredMcpByMode[mk] || {};
    for (const nm of Object.keys(cfg.enabled || {})) set.add(nm);
    for (const nm of Object.keys(cfg.disabled || {})) set.add(nm);
  }
  for (const s of liveMcpServers) {
    if (s && s.name && !s.builtin) set.add(s.name);
  }
  return set;
}

function getChatEffort(c = currentChat()) {
  const src = c ? c.effort : draftState.effort;
  return VALID_EFFORTS.includes(String(src || "")) ? String(src) : "high";
}
function setChatEffort(val, c = currentChat()) {
  const v = VALID_EFFORTS.includes(String(val || "")) ? String(val) : "high";
  if (c) {
    patchChatMeta(c, { effort: v }, { immediate: true });
  } else {
    draftState.effort = v;
    saveDraftState({ immediate: true });
  }
}
function getChatBudget(c = currentChat()) {
  const src = c ? c.budget : draftState.budget;
  const n = Number(src);
  return PACE_BUDGET_OPTIONS.includes(n) ? String(n) : "12288";
}
function setChatBudget(val, c = currentChat()) {
  const n = Number(val);
  const v = PACE_BUDGET_OPTIONS.includes(n) ? String(n) : "12288";
  if (c) {
    patchChatMeta(c, { budget: v }, { immediate: true });
  } else {
    draftState.budget = v;
    saveDraftState({ immediate: true });
  }
}
function getChatCompactPolicy(c = currentChat()) {
  const raw = String((c ? c.compactPolicy : draftState.compactPolicy) || "auto").trim().toLowerCase();
  if (/^custom:\d+$/.test(raw)) return "custom";
  return VALID_COMPACT_POLICIES.includes(raw) ? raw : "auto";
}
function setChatCompactPolicy(val, c = currentChat()) {
  const v = VALID_COMPACT_POLICIES.includes(String(val || "")) ? String(val) : "auto";
  if (c) {
    patchChatMeta(c, { compactPolicy: v }, { immediate: true });
  } else {
    draftState.compactPolicy = v;
    saveDraftState({ immediate: true });
  }
}
function getChatCompactCustomLimit(c = currentChat()) {
  const rawPolicy = String((c ? c.compactPolicy : draftState.compactPolicy) || "").trim().toLowerCase();
  const cm = rawPolicy.match(/^custom:(\d+)$/);
  if (cm && Number(cm[1]) > 0) return Number(cm[1]);
  const val = Number(c ? c.compactCustomLimit : draftState.compactCustomLimit);
  return Number.isFinite(val) && val > 0 ? Math.round(val) : null;
}
function setChatCompactCustomLimit(val, c = currentChat()) {
  const n = Number(val);
  const clean = (Number.isFinite(n) && n > 0) ? Math.round(n) : null;
  if (c) {
    patchChatMeta(c, { compactCustomLimit: clean }, { immediate: true });
  } else {
    draftState.compactCustomLimit = clean;
    saveDraftState({ immediate: true });
  }
}
function getChatEffectiveCompactPolicyApi(c = currentChat(), ctx = serverMaxCtx, effB = null) {
  const cVal = Math.max(PACE_MIN_CTX, Number(ctx) || 262144);
  const bVal = effB != null ? effB : paceEffectiveBudget(cVal, getChatEffort(c), getChatBudget(c));
  return formatCompactPolicyForApi(getChatCompactPolicy(c), getChatCompactCustomLimit(c), cVal, bVal);
}
function getChatSystemPreset(c = currentChat()) {
  const src = c ? c.systemPreset : draftState.systemPreset;
  return VALID_SYSTEM_PRESETS.includes(String(src || "")) ? String(src) : "auto";
}
function getDefaultAccessScope() {
  const s = window.PolySettingsUI && typeof window.PolySettingsUI.getDefaultAccessScope === "function"
    ? String(window.PolySettingsUI.getDefaultAccessScope() || "")
    : "";
  return VALID_ACCESS_SCOPES.includes(s) ? s : "desktop";
}
function getDefaultAccessMode() {
  const m = window.PolySettingsUI && typeof window.PolySettingsUI.getDefaultAccessMode === "function"
    ? String(window.PolySettingsUI.getDefaultAccessMode() || "")
    : "";
  return VALID_ACCESS_MODES.includes(m) ? m : "ask";
}
function getChatAccessPair(c = currentChat()) {
  const hasProj = !!getActiveProjectObj(c);
  const rawMode = String((c ? c.accessMode : draftState.accessMode) || "").trim().toLowerCase();
  const rawScope = String((c ? c.accessScope : draftState.accessScope) || "").trim().toLowerCase();
  let mode;
  let scope;
  if (rawMode === "project-turbo") {
    mode = "turbo";
    scope = VALID_ACCESS_SCOPES.includes(rawScope) ? rawScope : (hasProj ? "project" : "chat");
  } else if (rawMode === "turbo" && !VALID_ACCESS_SCOPES.includes(rawScope)) {
    mode = "turbo";
    scope = "desktop";
  } else {
    mode = VALID_ACCESS_MODES.includes(rawMode) ? rawMode : getDefaultAccessMode();
    scope = VALID_ACCESS_SCOPES.includes(rawScope) ? rawScope : getDefaultAccessScope();
  }
  if (scope === "project" && !hasProj) {
    scope = "chat";
  }
  return { mode, scope, hasProj };
}
function getChatAccessMode(c = currentChat()) {
  return getChatAccessPair(c).mode;
}
function getChatAccessScope(c = currentChat()) {
  return getChatAccessPair(c).scope;
}
function setChatAccessMode(val, c = currentChat()) {
  const pair = getChatAccessPair(c);
  const v = VALID_ACCESS_MODES.includes(String(val || "")) ? String(val) : getDefaultAccessMode();
  if (c) {
    patchChatMeta(c, { accessMode: v, accessScope: pair.scope }, { immediate: true });
  } else {
    draftState.accessMode = v;
    draftState.accessScope = pair.scope;
    saveDraftState({ immediate: true });
  }
  syncAccessPill(c);
  pushLiveAccessMode(c);
}
function setChatAccessScope(val, c = currentChat()) {
  const pair = getChatAccessPair(c);
  let s = VALID_ACCESS_SCOPES.includes(String(val || "")) ? String(val) : getDefaultAccessScope();
  if (s === "project" && !pair.hasProj) s = "chat";
  if (c) {
    patchChatMeta(c, { accessScope: s, accessMode: pair.mode }, { immediate: true });
  } else {
    draftState.accessScope = s;
    draftState.accessMode = pair.mode;
    saveDraftState({ immediate: true });
  }
  syncAccessPill(c);
  pushLiveAccessMode(c);
}
function pushLiveAccessMode(c = currentChat()) {
  if (!abortCtrl) return;
  const cid = streamingChatId || "";
  if (!cid || (c && c.id !== cid) || (!c && activeChatId !== cid)) return;
  const { mode, scope } = getChatAccessPair(c);
  fetch("/v1/access-mode", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Chat-Id": cid },
    body: JSON.stringify({ mode, scope, chat_id: cid }),
  })
    .then((r) => (r.ok ? r.json() : null))
    .then((j) => {
      if (j && j.ok) {
        const sMeta = ACCESS_SCOPE_META[scope] || ACCESS_SCOPE_META["desktop"];
        const mMeta = ACCESS_MODE_META[mode] || ACCESS_MODE_META["ask"];
        const ru = isRu();
        const sLbl = ru ? sMeta.shortRu : sMeta.shortEn;
        const mLbl = ru ? mMeta.shortRu : mMeta.shortEn;
        toast(
          ru ? `Доступ обновлён на лету: ${sLbl} · ${mLbl}` : `Access updated live: ${sLbl} · ${mLbl}`,
          "ok",
        );
        addLog("phase", `Live access -> ${scope} / ${mode}`);
      }
    })
    .catch(() => {});
}
function syncAccessPill(c = currentChat()) {
  const btn = $("access-mode-btn");
  const lbl = $("access-mode-label");
  if (!btn || !lbl) return;
  const { mode, scope } = getChatAccessPair(c);
  const sMeta = ACCESS_SCOPE_META[scope] || ACCESS_SCOPE_META["desktop"];
  const mMeta = ACCESS_MODE_META[mode] || ACCESS_MODE_META["ask"];
  const ru = isRu();
  const sShort = ru ? sMeta.shortRu : sMeta.shortEn;
  const mShort = ru ? mMeta.shortRu : mMeta.shortEn;
  const mTitle = ru ? mMeta.titleRu(scope) : mMeta.titleEn(scope);
  const mDesc = ru ? mMeta.descRu(scope) : mMeta.descEn(scope);
  btn.dataset.mode = mode;
  btn.dataset.scope = scope;
  lbl.textContent = `${sShort} · ${mShort}`;
  btn.title = ru
    ? `Зона: ${sMeta.titleRu} · Режим: ${mTitle} – ${mDesc}`
    : `Scope: ${sMeta.titleEn} · Mode: ${mTitle} – ${mDesc}`;
}
function renderAccessPopover() {
  const pop = $("access-popover");
  if (!pop) return;
  const c = currentChat();
  const { mode: curMode, scope: curScope, hasProj } = getChatAccessPair(c);
  const ru = isRu();
  const head = `<div class="access-pop-head"><span>${ru ? "Права доступа агента" : "Agent Access Control"}</span><span style="font-size:11px; color:var(--ink-faint); font-weight:400;">${c ? (ru ? "этот чат" : "this chat") : (ru ? "новый чат" : "new chat")}</span></div>`;

  const scopeSection = `<div class="access-section-lbl">${ru ? "Зона работы" : "Access Scope"}</div>` +
    `<div class="access-scope-seg" role="group" aria-label="${ru ? "Зона работы" : "Access Scope"}">` +
    VALID_ACCESS_SCOPES.map((sc) => {
      const sm = ACCESS_SCOPE_META[sc];
      const active = sc === curScope;
      const disabled = sc === "project" && !hasProj;
      const titleAttr = disabled
        ? (ru ? "Доступно только в чатах, привязанных к проекту" : "Available only in chats attached to a project")
        : (ru ? sm.descRu : sm.descEn);
      return `<button type="button" class="access-scope-btn${active ? " is-active" : ""}" data-access-scope="${sc}"${disabled ? " disabled" : ""} title="${esc(titleAttr)}">${esc(ru ? sm.shortRu : sm.shortEn)}</button>`;
    }).join("") +
    `</div>` +
    `<div class="access-scope-hint">${esc(ru ? ACCESS_SCOPE_META[curScope].descRu : ACCESS_SCOPE_META[curScope].descEn)}</div>`;

  const modeSection = `<div class="access-section-lbl">${ru ? "Режим действий" : "Action Mode"}</div>` +
    VALID_ACCESS_MODES.map((m) => {
      const meta = ACCESS_MODE_META[m];
      const active = m === curMode;
      return `<button type="button" class="access-pop-item${active ? " is-active" : ""}" data-access-mode="${m}">
          <span class="access-pop-dot" style="background:${meta.dot(curScope)};"></span>
          <span class="access-pop-body">
            <span class="access-pop-title">${esc(ru ? meta.titleRu(curScope) : meta.titleEn(curScope))}</span>
            <span class="access-pop-desc">${esc(ru ? meta.descRu(curScope) : meta.descEn(curScope))}</span>
          </span>
          ${active ? '<span class="access-pop-check">✓</span>' : ""}
        </button>`;
    }).join("");

  const foot = `<div class="access-pop-foot">${ru ? "Меняется на лету без потери KV-кэша · запоминается отдельно для каждого чата." : "Switches live without invalidating KV cache · saved per chat."}</div>`;
  pop.innerHTML = head + scopeSection + modeSection + foot;

  pop.querySelectorAll("[data-access-scope]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (btn.disabled) return;
      setChatAccessScope(btn.dataset.accessScope, currentChat());
      renderAccessPopover();
    });
  });
  pop.querySelectorAll("[data-access-mode]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      setChatAccessMode(btn.dataset.accessMode, currentChat());
      toggleAccessPopover(false);
    });
  });
}
function setChatSystemPreset(val, c = currentChat()) {
  const v = VALID_SYSTEM_PRESETS.includes(String(val || "")) ? String(val) : "auto";
  if (c) {
    patchChatMeta(c, { systemPreset: v }, { immediate: true });
  } else {
    draftState.systemPreset = v;
    saveDraftState({ immediate: true });
  }
}
function getChatDraftText(c = currentChat()) {
  return c ? String(c.draftText || "") : String(draftState.draftText || "");
}
function getChatDraftComposer(c = currentChat()) {
  const raw = c ? c.draftComposer : draftState.draftComposer;
  const fb = c ? String(c.draftText || "") : String(draftState.draftText || "");
  return normalizeComposerDraft(raw, fb);
}
function setChatDraftComposer(model, c = currentChat(), { immediate = false, keepalive = false } = {}) {
  const norm = normalizeComposerDraft(model, "");
  const plain = composerSegmentsToPlain(norm.segments);
  const sig = JSON.stringify(norm);
  if (c) {
    const prevSig = JSON.stringify(normalizeComposerDraft(c.draftComposer, c.draftText || ""));
    if (prevSig === sig && (c.draftText || "") === plain && !immediate && !keepalive) return;
    patchChatMeta(c, { draftText: plain, draftComposer: norm }, { immediate, keepalive });
  } else {
    const prevSig = JSON.stringify(normalizeComposerDraft(draftState.draftComposer, draftState.draftText || ""));
    if (prevSig === sig && (draftState.draftText || "") === plain && !immediate && !keepalive) return;
    draftState.draftText = plain;
    draftState.draftComposer = norm;
    saveDraftState({ immediate, keepalive });
  }
}
function setChatDraftText(val, c = currentChat(), { immediate = false, keepalive = false } = {}) {
  const s = typeof val === "string" ? val : "";
  const cur = getChatDraftComposer(c);
  setChatDraftComposer({ segments: s ? [{ type: "text", text: s }] : [], comments: cur.comments || [] }, c, { immediate, keepalive });
}
function getChatToolsOverride(c = currentChat(), mode = currentEngineMode()) {
  const mk = mode === "blender3d" ? "blender3d" : "coding";
  const ovMap = c ? c.toolsOverride : draftState.toolsOverride;
  if (ovMap && typeof ovMap === "object" && ovMap[mk] && typeof ovMap[mk] === "object") {
    return normalizeToolsEntry(ovMap[mk]);
  }
  return null;
}
function getChatEffectiveTools(c = currentChat(), mode = currentEngineMode()) {
  const mk = mode === "blender3d" ? "blender3d" : "coding";
  const ov = getChatToolsOverride(c, mk);
  if (ov) {
    let mcpList = ov.mcp.slice();
    if (mcpConfigLoaded) {
      const known = getAllKnownMcpNames();
      mcpList = mcpList.filter((nm) => known.has(nm));
    }
    return { builtin: ov.builtin.slice(), mcp: mcpList, isOverride: true };
  }
  const mt = getModeTools(mk);
  let mcpList = Array.isArray(mt.mcp) ? mt.mcp.slice() : [];
  if (mcpConfigLoaded) {
    const enabledMap = (configuredMcpByMode[mk] && configuredMcpByMode[mk].enabled) || {};
    mcpList = mcpList.filter((name) => Object.prototype.hasOwnProperty.call(enabledMap, name));
  }
  return {
    builtin: Array.isArray(mt.builtin) ? mt.builtin.slice() : [],
    mcp: mcpList,
    isOverride: false,
  };
}
function setChatToolsOverride(entry, mode = currentEngineMode(), c = currentChat()) {
  const mk = mode === "blender3d" ? "blender3d" : "coding";
  const prevMap = (c ? c.toolsOverride : draftState.toolsOverride) || {};
  const nextMap = normalizeToolsOverrideMap(prevMap) || {};
  if (entry) {
    nextMap[mk] = normalizeToolsEntry(entry);
  } else {
    delete nextMap[mk];
  }
  const finalMap = Object.keys(nextMap).length ? nextMap : null;
  if (c) {
    patchChatMeta(c, { toolsOverride: finalMap }, { immediate: true });
  } else {
    draftState.toolsOverride = finalMap;
    saveDraftState({ immediate: true });
  }
}
function resetChatToolsOverride(mode = currentEngineMode(), c = currentChat()) {
  setChatToolsOverride(null, mode, c);
}
function buildActiveToolsPayload(mode = currentEngineMode(), c = currentChat()) {
  const eff = getChatEffectiveTools(c, mode);
  return {
    builtin: eff.builtin.slice(),
    mcp: eff.mcp.slice(),
  };
}
function hasAnyActiveTools(mode = currentEngineMode(), c = currentChat()) {
  const p = buildActiveToolsPayload(mode, c);
  return (p.builtin.length + p.mcp.length) > 0;
}
window.PolyActiveChatSettings = () => {
  const c = currentChat();
  return {
    effort: getChatEffort(c),
    budget: getChatBudget(c),
    compactPolicy: getChatEffectiveCompactPolicyApi(c),
  };
};

function genChatId() {
  return String(Date.now()) + Math.random().toString(16).slice(2, 6);
}
let chats = [];
try { chats = JSON.parse(localStorage.getItem(STORAGE_CHATS) || "[]"); } catch {}
if (!Array.isArray(chats)) chats = [];
chats = chats.filter((c) => c && Array.isArray(c.messages) && c.messages.length > 0);
// Antigravity-style lazy draft mode: activeChatId=null shows the welcome screen without adding an empty row to the sidebar
let activeChatId = null;
let draftId = genChatId();
let ag = null;
let pendingAttachments = [];
let queuedSteers = [];
let abortCtrl = null;
let activeRunAcceptsSteer = false;
let streamingChatId = null;
let streamingRowEl = null;
let streamingPrefill = { visible: false, text: "", pct: 0 };
let serverModelName = "strata";
let serverModelArch = "qwen4exp";
let currentServerState = "offline";
function loadLastNewChatModelPref() {
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_LAST_NEW_CHAT_MODEL) || "null");
    if (raw && typeof raw === "object" && (raw.model_id || raw.variant_id)) {
      return {
        model_id: String(raw.model_id || ""),
        variant_id: String(raw.variant_id || ""),
      };
    }
  } catch {}
  if (draftState && (draftState.lastNewChatModelId || draftState.lastNewChatVariantId)) {
    return {
      model_id: String(draftState.lastNewChatModelId || ""),
      variant_id: String(draftState.lastNewChatVariantId || ""),
    };
  }
  return null;
}
function saveLastNewChatModelPref(modelId, variantId) {
  const mid = String(modelId || "").trim();
  const vid = String(variantId || "").trim();
  if (!mid && !vid) return;
  try {
    localStorage.setItem(STORAGE_LAST_NEW_CHAT_MODEL, JSON.stringify({ model_id: mid, variant_id: vid }));
  } catch {}
  if (draftState && (draftState.lastNewChatModelId !== mid || draftState.lastNewChatVariantId !== vid)) {
    draftState.lastNewChatModelId = mid;
    draftState.lastNewChatVariantId = vid;
    saveDraftState({ immediate: false });
  }
}
function resolveDefaultNewChatSelection(stateOverride = null) {
  const st = stateOverride || getSetupStateSafe();
  const vars = (st && Array.isArray(st.configured_variants)) ? st.configured_variants : getConfiguredVariants();
  const pref = loadLastNewChatModelPref();
  if (vars.length) {
    if (pref && pref.variant_id) {
      const exact = vars.find((v) => v && v.id === pref.variant_id);
      if (exact) return { model_id: exact.model_id, variant_id: exact.id };
    }
    if (pref && pref.model_id) {
      const sameCore = vars.filter((v) => v && v.model_id === pref.model_id);
      if (sameCore.length) {
        const pick = sameCore.find((v) => v.active) || sameCore[0];
        return { model_id: pick.model_id, variant_id: pick.id };
      }
    }
    const actVid = (st && st.active_variant_id) || getActiveEngineVariantId();
    if (actVid) {
      const act = vars.find((v) => v && v.id === actVid);
      if (act) return { model_id: act.model_id, variant_id: act.id };
    }
    return { model_id: vars[0].model_id, variant_id: vars[0].id };
  }
  if (pref && pref.model_id) return pref;
  return {
    model_id: (st && st.active_model_id) || getActiveEngineModelId(),
    variant_id: (st && st.active_variant_id) || "",
  };
}
const _initNewChatPref = loadLastNewChatModelPref();
let draftSelectedModelId = (_initNewChatPref && _initNewChatPref.model_id) || null;
let draftSelectedVariantId = (_initNewChatPref && _initNewChatPref.variant_id) || null;
let isSwitchingModel = false;
let serverMaxCtx = 262144;

function getSetupStateSafe() {
  try {
    return (window.PcSetupUI && typeof window.PcSetupUI.getState === "function") ? window.PcSetupUI.getState() : null;
  } catch { return null; }
}
function getConfiguredModels() {
  const st = getSetupStateSafe();
  return (st && Array.isArray(st.configured_models)) ? st.configured_models : [];
}
function getConfiguredVariants() {
  const st = getSetupStateSafe();
  if (st && Array.isArray(st.configured_variants)) {
    return st.configured_variants;
  }
  // Backwards-compatible fallback when UI reloads before backend server restarts
  return getConfiguredModels().map((m) => ({
    ...m,
    id: m.variant_id || m.id,
    model_id: m.id,
    variant_name: m.variant_name || m.quant || "",
    display_label: m.display_label || m.label,
  }));
}
function getCatalogModels() {
  const st = getSetupStateSafe();
  return (st && Array.isArray(st.model_catalog)) ? st.model_catalog : [];
}
function inferModelIdFromLiveName(nm) {
  const s = String(nm || "").toLowerCase();
  if (!s || s === "strata") return "";
  if (s.includes("qwen4") || s.includes("qwen-4")) return "qwen4-35b-a3b";
  return "";
}
function getActiveEngineModelId() {
  const st = getSetupStateSafe();
  return (st && st.active_model_id) || "qwen4-35b-a3b";
}
function getActiveEngineVariantId() {
  const st = getSetupStateSafe();
  if (st && st.active_variant_id) return st.active_variant_id;
  const act = getConfiguredVariants().find((v) => v && v.active);
  return (act && act.id) || "";
}
function getModelMetaById(mid) {
  const id = mid || getActiveEngineModelId();
  const cfg = getConfiguredModels().find((m) => m && m.id === id);
  if (cfg) return cfg;
  const cat = getCatalogModels().find((m) => m && m.id === id);
  if (cat) return cat;
  return { id: "qwen4-35b-a3b", label: "Qwen4-35B-A3B", short_label: "Qwen4", arch: "qwen4exp", ctx_coding: 262144, ctx_blender: 262144 };
}
function getVariantMetaById(vid, fallbackMid = "") {
  const vars = getConfiguredVariants();
  if (vid) {
    const exact = vars.find((v) => v && v.id === vid);
    if (exact) return exact;
  }
  const mid = fallbackMid || getActiveEngineModelId();
  const sameCore = vars.filter((v) => v && v.model_id === mid);
  if (sameCore.length) {
    return sameCore.find((v) => v.active) || sameCore[0];
  }
  const m = getModelMetaById(mid);
  return {
    ...m,
    id: vid || mid,
    model_id: m.id,
    variant_name: m.variant_name || m.quant || "",
    display_label: m.display_label || m.label,
  };
}
function getChatModelId() {
  return "qwen4-35b-a3b";
}
function getChatVariantId(c = currentChat()) {
  const baseMid = getChatModelId(c);
  const allVars = getConfiguredVariants();
  const sameCore = allVars.filter((v) => v && v.model_id === baseMid);
  const activeEngVid = getActiveEngineVariantId();
  const hasMsgs = Boolean(c && Array.isArray(c.messages) && c.messages.length > 0);
  if (hasMsgs) {
    if (c.variant_id && sameCore.some((v) => v.id === c.variant_id)) return c.variant_id;
    if (activeEngVid && sameCore.some((v) => v.id === activeEngVid)) return activeEngVid;
    if (sameCore.length) return sameCore[0].id;
    return c.variant_id || "";
  }
  if (c && c.variant_id && sameCore.some((v) => v.id === c.variant_id)) return c.variant_id;
  if (draftSelectedVariantId && sameCore.some((v) => v.id === draftSelectedVariantId)) return draftSelectedVariantId;
  if (activeEngVid && sameCore.some((v) => v.id === activeEngVid)) return activeEngVid;
  return sameCore.length ? sameCore[0].id : (draftSelectedVariantId || "");
}
function activeEngineModelShortName() {
  const meta = getModelMetaById(getActiveEngineModelId());
  return (meta && meta.short_label) || "Qwen4";
}
function activeModelShortName(c = currentChat()) {
  const meta = getModelMetaById(getChatModelId(c));
  return (meta && meta.short_label) || "Qwen4";
}
function activeMessageModelLabel(c = currentChat()) {
  const baseMid = getChatModelId(c);
  const shortLbl = activeModelShortName(c);
  const sameCore = getConfiguredVariants().filter((v) => v && v.model_id === baseMid);
  if (sameCore.length > 1) {
    const vm = getVariantMetaById(getChatVariantId(c), baseMid);
    if (vm && vm.variant_name) return `${shortLbl} · ${vm.variant_name}`;
  }
  return shortLbl;
}
function activeModelFullName(c = currentChat()) {
  const meta = getModelMetaById(getChatModelId(c));
  return (meta && meta.label) || "Qwen4-35B-A3B";
}
function getEffectiveMaxCtx(c = currentChat()) {
  const targetMid = getChatModelId(c);
  const targetVid = getChatVariantId(c);
  const activeMid = getActiveEngineModelId();
  const activeVid = getActiveEngineVariantId();
  const mode = currentEngineMode();
  const vMeta = getVariantMetaById(targetVid, targetMid);
  const sameRunningVariant = (targetMid === activeMid) && (!targetVid || !activeVid || targetVid === activeVid);
  if (sameRunningVariant) {
    if (currentServerState !== "offline" && currentServerState !== "starting" && Number(serverMaxCtx) >= PACE_MIN_CTX) {
      return Math.max(PACE_MIN_CTX, Number(serverMaxCtx));
    }
    const st = getSetupStateSafe();
    const ctrl = st && st.context_controls && st.context_controls[mode];
    if (ctrl && Number(ctrl.current_ctx) >= PACE_MIN_CTX) {
      return Math.max(PACE_MIN_CTX, Number(ctrl.current_ctx));
    }
  }
  if (vMeta) {
    const mCtx = mode === "blender3d" ? (vMeta.ctx_blender || vMeta.ctx_coding) : vMeta.ctx_coding;
    if (Number(mCtx) >= PACE_MIN_CTX) return Math.max(PACE_MIN_CTX, Number(mCtx));
  }
  return Math.max(PACE_MIN_CTX, Number(serverMaxCtx) || 262144);
}
let serverSamplingCfg = { temperature: 1.0, top_p: 0.95, top_k: 20, min_p: 0.0 };
function updateServerSamplingFromKeys(keys) {
  if (!Array.isArray(keys)) return;
  for (const k of keys) {
    if (!k || !k.key) continue;
    if (k.key === "sampling.temperature") serverSamplingCfg.temperature = k.value == null ? 1.0 : Number(k.value);
    else if (k.key === "sampling.top_p") serverSamplingCfg.top_p = k.value == null ? 0.95 : Number(k.value);
    else if (k.key === "sampling.top_k") serverSamplingCfg.top_k = k.value == null ? 20 : Number(k.value);
    else if (k.key === "sampling.min_p") serverSamplingCfg.min_p = k.value == null ? 0.0 : Number(k.value);
  }
}
let mcpToolCount = 16;
let mcpAvailable = true;
let mcpStarting = false;
let mcpRetryTimer = null;
let liveMcpServers = []; // external MCP servers from GET /mcp
let configuredMcpByMode = { coding: { enabled: {}, disabled: {} }, blender3d: { enabled: {}, disabled: {} } };
let mcpConfigLoaded = false;
const STORAGE_GROUP_TOK_CACHE = "polystrata_group_tok_cache_v2";
let perGroupTokCache = (() => {
  const def = { builtin: { files: 1256, terminal: 900, web: 1040 }, mcp: {} };
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_GROUP_TOK_CACHE) || "null");
    if (raw && typeof raw === "object") {
      return {
        builtin: { ...def.builtin, ...(raw.builtin || {}) },
        mcp: { ...(raw.mcp || {}) },
      };
    }
  } catch {}
  return def;
})();
function savePerGroupTokCache(perB, perM) {
  let changed = false;
  if (perB && typeof perB === "object") {
    for (const [k, v] of Object.entries(perB)) {
      const n = Number(v);
      if (n > 0 && perGroupTokCache.builtin[k] !== n) {
        perGroupTokCache.builtin[k] = n;
        changed = true;
      }
    }
  }
  if (perM && typeof perM === "object") {
    for (const [k, v] of Object.entries(perM)) {
      const n = Number(v);
      if (n > 0 && perGroupTokCache.mcp[k] !== n) {
        perGroupTokCache.mcp[k] = n;
        changed = true;
      }
    }
  }
  if (changed) {
    try { localStorage.setItem(STORAGE_GROUP_TOK_CACHE, JSON.stringify(perGroupTokCache)); } catch {}
  }
}
let customizationsRevision = 0;
let assembledPromptState = {
  sig: "",
  effectivePreset: "coding",
  systemPrompt: "",
  parts: [],
  globalRulesEnabled: 0,
  projectRulesEnabled: 0,
  chatRulesEnabled: 0,
  skillsEnabled: 0,
  skills: [],
  globalRulesDir: "",
  globalSkillsDir: "",
  chatRulesDir: "",
  chatSkillsDir: "",
  skillsTruncated: false,
  loaded: false,
};
let assembledFetchPromise = null;
let assembledFetchSeq = 0;
let lastLoggedPhase = "";

// Active incremental stream DOM references (zero full-page innerHTML wipes!)
let activeStreamDom = null;

function serializeAttachmentForDisk(a) {
  if (!a) return null;
  const out = {
    id: a.id || "",
    kind: a.kind || "file",
    name: a.name || "attachment",
    path: a.path || "",
    url: a.url || "",
    mime: a.mime || "",
    size: a.size || 0,
    size_fmt: a.size_fmt || "",
    ext: a.ext || "",
    summary: a.summary || "",
    width: a.width || null,
    height: a.height || null,
    duration_fmt: a.duration_fmt || "",
    pages: a.pages || 0,
    lines: a.lines || 0,
    is_svg: !!a.is_svg,
    poster_url: a.poster_url || "",
    keyframe_ts: Array.isArray(a.keyframe_ts) ? a.keyframe_ts : [],
    visual_labels: Array.isArray(a.visual_labels) ? a.visual_labels.slice(0, 8) : [],
    visual_total: a.visual_total || 0,
    garbled_text: !!a.garbled_text,
    truncated: !!a.truncated,
  };
  if (a.dataUrl && a.dataUrl.length < 4_000_000) out.dataUrl = a.dataUrl;
  if (Array.isArray(a.keyframes) && a.keyframes.length) {
    out.keyframes = a.keyframes.filter((k) => typeof k === "string" && k.length < 1_000_000).slice(0, 4);
  }
  if (Array.isArray(a.visual_pages) && a.visual_pages.length) {
    out.visual_pages = a.visual_pages.filter((k) => typeof k === "string" && k.length < 1_000_000).slice(0, 4);
  }
  if (a.inline_text) out.inline_text = String(a.inline_text).slice(0, 24_000);
  if (a.preview_text) out.preview_text = String(a.preview_text).slice(0, 24_000);
  return out;
}

function saveChatsLocalOnly() {
  const slim = chats
    .filter((c) => Array.isArray(c.messages) && c.messages.length > 0)
    .slice(0, 40)
    .map((c) => ({
      ...c,
      messages: c.messages.map((m) => ({
        ...m,
        streaming: false,
        images: (m.images || []).filter((u) => u.length < 200_000),
        attachments: (m.attachments || []).map((a) => ({
          ...a,
          dataUrl: a.dataUrl && a.dataUrl.length < 150_000 ? a.dataUrl : "",
          keyframes: [],
          visual_pages: Array.isArray(a.visual_pages) ? a.visual_pages.filter((u) => typeof u === "string" && !u.startsWith("data:")).slice(0, 4) : [],
          preview_text: a.preview_text ? a.preview_text.slice(0, 4000) : "",
          inline_text: a.inline_text ? a.inline_text.slice(0, 4000) : "",
        }))
      }))
    }));
  try {
    const s = JSON.stringify(slim);
    if (s.length < 3_800_000) localStorage.setItem(STORAGE_CHATS, s);
    else {
      const ultraSlim = slim.map((c) => ({
        ...c,
        messages: c.messages.map((m) => ({ ...m, images: [], attachments: (m.attachments || []).map((a) => ({ name: a.name, kind: a.kind, path: a.path, url: a.url, summary: a.summary })) }))
      }));
      localStorage.setItem(STORAGE_CHATS, JSON.stringify(ultraSlim));
    }
  } catch {}
}

function saveChats() {
  // Only persist non-empty conversations to disk so blank "New chat" drafts never spawn empty folders
  const diskPayload = chats
    .filter((c) => Array.isArray(c.messages) && c.messages.length > 0)
    .slice(0, 40)
    .map((c) => ({
      ...c,
      messages: c.messages.map((m) => ({
        ...m,
        streaming: false,
        images: (m.images || []).filter((u) => u.length < 4_000_000),
        attachments: (m.attachments || []).map(serializeAttachmentForDisk).filter(Boolean),
      }))
    }));
  let diskPromise = Promise.resolve();
  try {
    diskPromise = fetch("/local-chats", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(diskPayload)
    }).catch(() => {});
  } catch {}
  saveChatsLocalOnly();
  return diskPromise;
}

let chatsRootPath = "";
function safeChatDirName(id) {
  return String(id || "chat").trim().replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^[._-]+|[._-]+$/g, "").slice(0, 80) || "chat";
}
function getChatDir(c) {
  const id = typeof c === "string" ? c : c?.id;
  if (!chatsRootPath || !id) return "";
  return `${chatsRootPath}\\${safeChatDirName(id)}`;
}

async function syncChatsFromDisk() {
  try {
    const r = await fetch("/local-chats", { cache: "no-store" });
    if (!r.ok) return;
    const rootHdr = r.headers.get("X-Chats-Root");
    if (rootHdr) chatsRootPath = rootHdr;
    const diskChats = await r.json();
    if (Array.isArray(diskChats) && diskChats.length) {
      const prevActiveId = activeChatId;
      // Merge: if current browser had local chats not yet on disk, keep them and push to disk
      const byId = new Map(diskChats.map((c) => [c.id, c]));
      let mergedNew = false;
      for (const lc of chats) {
        if (lc.messages && lc.messages.length && !byId.has(lc.id)) {
          diskChats.unshift(lc);
          mergedNew = true;
        }
      }
      chats = diskChats.filter((c) => Array.isArray(c.messages) && c.messages.length > 0);
      if (prevActiveId !== null) {
        activeChatId = chats.some((c) => c.id === prevActiveId) ? prevActiveId : null;
      }
      renderSidebar();
      renderMessages();
      applyActiveChatToComposer({ refreshPrompt: false });
      if (ag && ag.onActiveChatChanged) ag.onActiveChatChanged();
      if (mergedNew) saveChats();
    } else if (chats.some((c) => c.messages && c.messages.length)) {
      saveChats();
    } else if (rootHdr && ag && ag.onActiveChatChanged) {
      ag.onActiveChatChanged();
    }
  } catch {}
}
function savePrefs() {
  try { localStorage.setItem(STORAGE_PREFS, JSON.stringify(prefs)); } catch {}
}
function currentChat() {
  return activeChatId ? (chats.find((c) => c.id === activeChatId) || null) : null;
}
function materializeDraftChat(initialTitle = "New chat") {
  const now = Date.now();
  const clonedTools = draftState.toolsOverride ? normalizeToolsOverrideMap(draftState.toolsOverride) : null;
  const chosenMid = draftSelectedModelId || getChatModelId(null);
  const chosenVid = draftSelectedVariantId || getChatVariantId(null);
  saveLastNewChatModelPref(chosenMid, chosenVid);
  const c = {
    id: draftId || genChatId(),
    title: initialTitle || "New chat",
    model_id: chosenMid,
    variant_id: chosenVid,
    projectId: draftState.projectId || null,
    chatAddendum: (draftState.chatAddendum || "").trim(),
    effort: getChatEffort(null),
    budget: getChatBudget(null),
    compactPolicy: getChatCompactPolicy(null),
    compactCustomLimit: getChatCompactCustomLimit(null),
    systemPreset: getChatSystemPreset(null),
    toolsOverride: clonedTools,
    accessMode: getChatAccessMode(null),
    accessScope: getChatAccessScope(null),
    draftText: "",
    draftComposer: { segments: [], comments: [] },
    createdAt: now,
    updatedAt: now,
    messages: [],
  };
  chats.unshift(c);
  activeChatId = c.id;
  draftId = genChatId();
  const preservedMid = draftState.lastNewChatModelId || chosenMid || "";
  const preservedVid = draftState.lastNewChatVariantId || chosenVid || "";
  draftState = defaultDraftState();
  draftState.lastNewChatModelId = preservedMid;
  draftState.lastNewChatVariantId = preservedVid;
  saveDraftState({ immediate: true });
  return c;
}

function resizeChatInputEl() {
  const el = $("chat-input");
  if (!el) return;
  const isEmpty = typeof isComposerInputEmpty === "function" ? isComposerInputEmpty() : !(el.textContent || "").trim();
  el.classList.toggle("is-empty", isEmpty);
}
function stashCurrentComposerDraft({ keepalive = false } = {}) {
  const inp = $("chat-input");
  if (!inp) return;
  const model = typeof readCurrentComposerModel === "function"
    ? readCurrentComposerModel()
    : { segments: [], comments: [] };
  const c = currentChat();
  setChatDraftComposer(model, c, { immediate: true, keepalive });
}
function applyActiveChatToComposer({ refreshPrompt = true } = {}) {
  const c = currentChat();
  const draftModel = getChatDraftComposer(c);
  if (typeof loadComposerModel === "function") {
    loadComposerModel(draftModel);
  }
  if (typeof syncQuestionDockVisibility === "function") syncQuestionDockVisibility();
  syncControls();
  syncDraftProjectUi();
  if ($("tools-popover") && !$("tools-popover").hidden) renderToolsPopover();
  if (refreshPrompt && typeof refreshAssembledPrompt === "function") {
    refreshAssembledPrompt(c, { force: true });
  } else if (typeof updateHeaderCtx === "function") {
    exactHeaderCtx = null;
    updateHeaderCtx(null);
    if (typeof requestExactHeaderCtx === "function") requestExactHeaderCtx({ immediate: true, wantBreakdown: true });
  }
  if (window.PcSetupUI && window.PcSetupUI.refreshContextPreview) window.PcSetupUI.refreshContextPreview();
}
function switchToChat(nextId) {
  const normalized = nextId || null;
  if (normalized === activeChatId) return;
  stashCurrentComposerDraft();
  activeChatId = normalized;
  renderSidebar();
  renderMessages();
  applyActiveChatToComposer({ refreshPrompt: true });
  if (ag && ag.onActiveChatChanged) ag.onActiveChatChanged();
}
window.addEventListener("pagehide", () => {
  stashCurrentComposerDraft({ keepalive: true });
  flushChatPatchNow({ keepalive: true });
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") {
    stashCurrentComposerDraft({ keepalive: true });
    flushChatPatchNow({ keepalive: true });
  }
});
