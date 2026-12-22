/* PolyStudio – Settings Modal (Appearance, Language, Theme Engine)
 * Full live theming via CSS custom properties & color-mix(), RU/EN switching, contrast,
 * typography, dark/light curated presets + custom hex pickers, conversation steps density,
 * and native Windows 11 titlebar sync.
 */
(function () {
  "use strict";

  const STORAGE_KEY = "polystrata_appearance_v1";
  const mqDark = window.matchMedia("(prefers-color-scheme: dark)");

  const DARK_PRESETS = {
    polystrata_dark:  { label: "PolyStudio Dark",  bg: "#070708", fg: "#E6E6E6", accent: "#2F71E3", linkColor: "#6A9FCB" },
    polystrata_slate: { label: "PolyStudio Slate", bg: "#12141A", fg: "#DEE2EC", accent: "#5B88E5", linkColor: "#6A9FCB" },
    nordic_dusk:      { label: "Nordic Dusk",      bg: "#141923", fg: "#DCE4F2", accent: "#62A3D9", linkColor: "#6A9FCB" },
    warm_graphite:    { label: "Warm Graphite",    bg: "#171513", fg: "#E6E1D9", accent: "#CF9354", linkColor: "#6A9FCB" },
  };

  const LIGHT_PRESETS = {
    polystrata_daylight: { label: "PolyStudio Daylight", bg: "#F7F8FB", fg: "#1B202B", accent: "#3267C9", linkColor: "#2B6CB0" },
    warm_alabaster:      { label: "Warm Alabaster",      bg: "#F6F4EE", fg: "#211E18", accent: "#B5682A", linkColor: "#2B6CB0" },
    cloud_mist:          { label: "Cloud Mist",          bg: "#F1F5FA", fg: "#161D2A", accent: "#2963D4", linkColor: "#2B6CB0" },
    sage_paper:          { label: "Sage Paper",          bg: "#F2F6F4", fg: "#18221D", accent: "#2A7B61", linkColor: "#2B6CB0" },
  };

  const FONT_OPTIONS = [
    { id: "segoe",    label: "Segoe UI Variable", stack: '"Segoe UI Variable", "Segoe UI", -apple-system, BlinkMacSystemFont, sans-serif' },
    { id: "system",   label: "System Sans",       stack: '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif' },
    { id: "inter",    label: "Inter / Clean",     stack: '"Inter", "Segoe UI Variable", "Segoe UI", sans-serif' },
    { id: "aptos",    label: "Aptos / Modern",    stack: '"Aptos", "Calibri", "Segoe UI Variable", sans-serif' },
    { id: "mono",     label: "Cascadia / Mono",   stack: '"Cascadia Code", "JetBrains Mono", "Consolas", ui-monospace, monospace' },
  ];

  const FONT_SIZES = [12, 13, 14, 15, 16, 18];

  const DEFAULT_STATE = {
    theme: "dark", // "system" | "light" | "dark"
    contrast: "default", // "default" | "strong"
    font: "segoe",
    fontSize: 14,
    stepsMode: "default", // "default" | "verbose"
    defaultAccessScope: "desktop", // "chat" | "project" | "desktop"
    defaultAccessMode: "ask", // "read-only-deny" | "read-only-ask" | "ask" | "turbo"
    dark: { preset: "polystrata_dark", bg: "#070708", fg: "#E6E6E6", accent: "#2F71E3", linkColor: "#6A9FCB" },
    light: { preset: "polystrata_daylight", bg: "#F7F8FB", fg: "#1B202B", accent: "#3267C9", linkColor: "#2B6CB0" },
  };

  let state = loadState();
  let hostApi = null;
  let isOpen = false;
  let activeSection = "appearance"; // "appearance" | "customizations" | "engine" | "updates"
  let previewOpen = false;
  let lastSyncedDark = null;
  let engineCfgFile = "";
  let engineCfgKeys = [];
  let engineCfgErr = "";
  let engineCfgLoading = false;

  // Customizations tab state (modular .md prompts, global/project rules, skills & token usage)
  let custData = null;
  let custTokInfo = null;
  let custLoading = false;
  let custErr = "";
  let custExpanded = { prompts: false, tools: false, skills: false };
  let custCreateKind = null; // null | "global_rule" | "project_rule" | "global_skill" | "project_skill"
  let custCreateErr = "";
  let custEditor = null; // null | { path, title, content, origContent, loading, saving, editing, viewMode, err }
  const LATIN_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
  const SIDE_PANE_ICO_SVG = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="15" y1="3" x2="15" y2="21"/></svg>`;

  function isValidLatinName(raw) {
    let s = String(raw || "").trim();
    if (s.toLowerCase().endsWith(".md")) s = s.slice(0, -3).trim();
    if (!s || s === "." || s === ".." || s.includes("..")) return false;
    return LATIN_NAME_RE.test(s);
  }

  async function openCustInlineEditor(path, title, { startEditing = false } = {}) {
    if (!path) return;
    const base = String(path).split(/[\\/]/).pop() || title || "file.md";
    custEditor = {
      path,
      title: title || base,
      content: "",
      origContent: "",
      loading: true,
      saving: false,
      editing: !!startEditing,
      viewMode: "source", // "source" | "preview"
      err: "",
    };
    renderModal({ resetScroll: true });
    try {
      const r = await fetch(`/local-fs/read?path=${encodeURIComponent(path)}&start=1&end=5000`, { cache: "no-store" });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j.ok) throw new Error(j.error || ("HTTP " + r.status));
      if (!custEditor || custEditor.path !== path) return;
      const fullTxt = Array.isArray(j.lines) ? j.lines.join("\n") : "";
      custEditor.content = fullTxt;
      custEditor.origContent = fullTxt;
      custEditor.loading = false;
      custEditor.err = "";
    } catch (err) {
      if (!custEditor || custEditor.path !== path) return;
      custEditor.loading = false;
      custEditor.editing = false;
      custEditor.err = String(err && err.message ? err.message : err);
    }
    if (isOpen && activeSection === "customizations") {
      renderModal({ resetScroll: true });
      if (custEditor && custEditor.editing) {
        const ta = document.getElementById("cust-ed-ta");
        if (ta) ta.focus();
      }
    }
  }

  async function saveCustInlineEditor() {
    if (!custEditor || custEditor.saving) return;
    const ta = document.getElementById("cust-ed-ta");
    const nextTxt = ta ? ta.value : custEditor.content;
    custEditor.content = nextTxt;
    custEditor.saving = true;
    renderModal();
    try {
      const r = await fetch("/local-fs/write", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: custEditor.path, content: nextTxt }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j.ok) throw new Error(j.error || ("HTTP " + r.status));
      custEditor.origContent = nextTxt;
      custEditor.editing = false;
      custEditor.saving = false;
      const isRu = !(window.PolyI18n && window.PolyI18n.getLang() === "en");
      if (hostApi && hostApi.toast) {
        hostApi.toast(isRu ? `Сохранено: ${custEditor.title}` : `Saved: ${custEditor.title}`, "ok");
      }
      if (hostApi && typeof hostApi.onCustomizationsChanged === "function") {
        hostApi.onCustomizationsChanged();
      }
      fetchCustomizations({ keepEditor: true });
    } catch (err) {
      custEditor.saving = false;
      if (hostApi && hostApi.toast) hostApi.toast(String(err.message || err), "err");
      renderModal();
    }
  }

  function closeCustInlineEditor() {
    if (!custEditor) return true;
    const ta = document.getElementById("cust-ed-ta");
    const curVal = ta ? ta.value : custEditor.content;
    if (custEditor.editing && curVal !== custEditor.origContent) {
      if (!window.confirm(t("cust.unsavedConfirm"))) return false;
    }
    custEditor = null;
    fetchCustomizations();
    return true;
  }

  const t = (k, vars) => (window.PolyI18n ? window.PolyI18n.t(k, vars) : k);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function normalizeHex(val, fallback) {
    const s = String(val || "").trim();
    const m = s.match(/^#?([0-9a-fA-F]{6})$/);
    return m ? "#" + m[1].toUpperCase() : fallback;
  }

  function loadState() {
    const st = JSON.parse(JSON.stringify(DEFAULT_STATE));
    try {
      const legacyScheme = localStorage.getItem("color-scheme");
      if (legacyScheme === "light" || legacyScheme === "dark") st.theme = legacyScheme;
      const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
      if (raw && typeof raw === "object") {
        if (["system", "light", "dark"].includes(raw.theme)) st.theme = raw.theme;
        if (["default", "strong"].includes(raw.contrast)) st.contrast = raw.contrast;
        if (FONT_OPTIONS.some((f) => f.id === raw.font)) st.font = raw.font;
        if (FONT_SIZES.includes(Number(raw.fontSize))) st.fontSize = Number(raw.fontSize);
        if (["default", "verbose"].includes(raw.stepsMode)) st.stepsMode = raw.stepsMode;
        if (["chat", "project", "desktop"].includes(raw.defaultAccessScope)) {
          st.defaultAccessScope = raw.defaultAccessScope;
        }
        if (["read-only-deny", "read-only-ask", "ask", "turbo"].includes(raw.defaultAccessMode)) {
          st.defaultAccessMode = raw.defaultAccessMode;
        }
        if (raw.dark && typeof raw.dark === "object") {
          const dp = DARK_PRESETS[raw.dark.preset] ? raw.dark.preset : "polystrata_dark";
          const bg = normalizeHex(raw.dark.bg, DARK_PRESETS[dp].bg);
          const fg = normalizeHex(raw.dark.fg, DARK_PRESETS[dp].fg);
          const ac = normalizeHex(raw.dark.accent, DARK_PRESETS[dp].accent);
          const lk = normalizeHex(raw.dark.linkColor, DARK_PRESETS[dp].linkColor);
          const isDefDark = bg === "#070708" && fg === "#E6E6E6" && ac === "#2F71E3" && lk === "#6A9FCB";
          st.dark = {
            preset: isDefDark ? "polystrata_dark" : (raw.dark.preset === "custom" ? "custom" : dp),
            bg, fg, accent: ac, linkColor: lk,
          };
        }
        if (raw.light && typeof raw.light === "object") {
          const lp = LIGHT_PRESETS[raw.light.preset] ? raw.light.preset : "polystrata_daylight";
          st.light = {
            preset: raw.light.preset === "custom" ? "custom" : lp,
            bg: normalizeHex(raw.light.bg, LIGHT_PRESETS[lp].bg),
            fg: normalizeHex(raw.light.fg, LIGHT_PRESETS[lp].fg),
            accent: normalizeHex(raw.light.accent, LIGHT_PRESETS[lp].accent),
            linkColor: normalizeHex(raw.light.linkColor, LIGHT_PRESETS[lp].linkColor),
          };
        }
      }
    } catch {}
    return st;
  }

  function saveState() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
      if (state.theme === "light" || state.theme === "dark") {
        localStorage.setItem("color-scheme", state.theme);
      } else {
        localStorage.removeItem("color-scheme");
      }
    } catch {}
  }

  function getEffectiveMode() {
    if (state.theme === "light" || state.theme === "dark") return state.theme;
    return mqDark.matches ? "dark" : "light";
  }

  function syncWinTitlebar(isDark) {
    if (lastSyncedDark === isDark) return;
    lastSyncedDark = isDark;
    fetch("/local-ui/titlebar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dark: !!isDark }),
    }).catch(() => {});
  }

  function applyTheme() {
    const eff = getEffectiveMode();
    const isDark = eff === "dark";
    const strong = state.contrast === "strong";
    const pal = isDark ? state.dark : state.light;
    const bg = pal.bg;
    const fg = pal.fg;
    const ac = pal.accent;
    const lk = pal.linkColor || (isDark ? "#6A9FCB" : "#2B6CB0");

    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.content = state.theme === "system" ? "light dark" : state.theme;
    const root = document.documentElement;
    root.dataset.theme = eff;
    root.dataset.contrast = state.contrast;
    root.dataset.stepsMode = state.stepsMode;

    const fontObj = FONT_OPTIONS.find((f) => f.id === state.font) || FONT_OPTIONS[0];
    root.style.setProperty("--font-sans", fontObj.stack);
    root.style.setProperty("--ui-font-size", `${state.fontSize}px`);

    // Base & derived tokens via color-mix() for harmonious light & dark depth
    root.style.setProperty("--bg", bg);
    root.style.setProperty("--ink", fg);
    root.style.setProperty("--accent", ac);

    if (isDark) {
      root.style.setProperty("--bg-subtle",     `color-mix(in srgb, ${bg} 96%, ${fg} 4%)`);
      root.style.setProperty("--surface",       `color-mix(in srgb, ${bg} 93%, ${fg} 7%)`);
      root.style.setProperty("--surface-2",     `color-mix(in srgb, ${bg} 87.5%, ${fg} 12.5%)`);
      root.style.setProperty("--surface-hover", `color-mix(in srgb, ${bg} 83%, ${fg} 17%)`);
      root.style.setProperty("--code-bg",       `color-mix(in srgb, ${bg} 90%, #000000 10%)`);
      root.style.setProperty("--think-bg",      `color-mix(in srgb, ${bg} 95%, ${fg} 5%)`);
      root.style.setProperty("--user-bubble",   `color-mix(in srgb, ${bg} 89%, ${fg} 11%)`);
      root.style.setProperty("--ink-muted",     `color-mix(in srgb, ${fg} ${strong ? "78%" : "68%"}, ${bg})`);
      root.style.setProperty("--ink-faint",     `color-mix(in srgb, ${fg} ${strong ? "56%" : "45%"}, ${bg})`);
      root.style.setProperty("--border",        `color-mix(in srgb, ${fg} ${strong ? "17%" : "8.5%"}, transparent)`);
      root.style.setProperty("--border-strong", `color-mix(in srgb, ${fg} ${strong ? "28%" : "14.5%"}, transparent)`);
      root.style.setProperty("--accent-soft",   `color-mix(in srgb, ${ac} ${strong ? "20%" : "14%"}, transparent)`);
      root.style.setProperty("--accent-ink",    "#F6F8FC");
      root.style.setProperty("--inline-code-bg",     `color-mix(in srgb, ${ac} 13%, color-mix(in srgb, ${fg} 6%, ${bg}))`);
      root.style.setProperty("--inline-code-ink",    `color-mix(in srgb, ${ac} 58%, #FFFFFF 42%)`);
      root.style.setProperty("--file-link-ink",      lk);
      root.style.setProperty("--file-link-hover-bg", `color-mix(in srgb, ${lk} 14%, transparent)`);
      root.style.setProperty("--shadow-sm",     "0 1px 3px rgba(0, 0, 0, 0.28)");
      root.style.setProperty("--shadow-md",     "0 10px 30px rgba(0, 0, 0, 0.44)");
    } else {
      root.style.setProperty("--bg-subtle",     `color-mix(in srgb, ${bg} 94.5%, ${fg} 5.5%)`);
      root.style.setProperty("--surface",       `color-mix(in srgb, #FFFFFF 92%, ${bg} 8%)`);
      root.style.setProperty("--surface-2",     `color-mix(in srgb, ${bg} 91%, ${fg} 9%)`);
      root.style.setProperty("--surface-hover", `color-mix(in srgb, ${bg} 86.5%, ${fg} 13.5%)`);
      root.style.setProperty("--code-bg",       `color-mix(in srgb, ${bg} 95%, ${fg} 5%)`);
      root.style.setProperty("--think-bg",      `color-mix(in srgb, ${bg} 96%, ${fg} 4%)`);
      root.style.setProperty("--user-bubble",   `color-mix(in srgb, ${bg} 92.5%, ${fg} 7.5%)`);
      root.style.setProperty("--ink-muted",     `color-mix(in srgb, ${fg} ${strong ? "80%" : "66%"}, ${bg})`);
      root.style.setProperty("--ink-faint",     `color-mix(in srgb, ${fg} ${strong ? "58%" : "46%"}, ${bg})`);
      root.style.setProperty("--border",        `color-mix(in srgb, ${fg} ${strong ? "17%" : "9.5%"}, transparent)`);
      root.style.setProperty("--border-strong", `color-mix(in srgb, ${fg} ${strong ? "28%" : "16%"}, transparent)`);
      root.style.setProperty("--accent-soft",   `color-mix(in srgb, ${ac} ${strong ? "15%" : "10.5%"}, transparent)`);
      root.style.setProperty("--accent-ink",    "#FFFFFF");
      root.style.setProperty("--inline-code-bg",     `color-mix(in srgb, ${ac} 10%, ${bg})`);
      root.style.setProperty("--inline-code-ink",    `color-mix(in srgb, ${ac} 76%, ${fg} 24%)`);
      root.style.setProperty("--file-link-ink",      lk);
      root.style.setProperty("--file-link-hover-bg", `color-mix(in srgb, ${lk} 10%, transparent)`);
      root.style.setProperty("--shadow-sm",     "0 1px 2px rgba(15, 23, 42, 0.05)");
      root.style.setProperty("--shadow-md",     "0 10px 28px rgba(15, 23, 42, 0.09)");
    }

    syncWinTitlebar(isDark);
  }

  function ensureModalRoot() {
    let root = document.getElementById("ag-settings-root");
    if (!root) {
      root = document.createElement("div");
      root.id = "ag-settings-root";
      root.className = "set-modal-backdrop";
      root.hidden = true;
      document.body.appendChild(root);
    }
    return root;
  }

  function buildColorRowHtml(idKey, label, hexVal) {
    return `
      <div class="set-row">
        <div class="set-row-info">
          <div class="set-row-title">${esc(label)}</div>
        </div>
        <div class="set-color-pill">
          <label class="set-color-swatch" style="background:${esc(hexVal)};" title="${esc(label)}">
            <input type="color" class="set-color-native" data-color-key="${idKey}" value="${esc(hexVal)}">
          </label>
          <input type="text" class="set-color-hex" data-hex-key="${idKey}" value="${esc(hexVal)}" maxlength="7" spellcheck="false" aria-label="${esc(label)} HEX">
        </div>
      </div>`;
  }

  const CURATED_ENGINE_GROUPS = [
    {
      titleRu: "Сэмплинг (генерация)",
      titleEn: "Sampling",
      keys: ["sampling.temperature", "sampling.top_p", "sampling.top_k", "sampling.min_p"],
    },
    {
      titleRu: "Размышления и качество ответа",
      titleEn: "Reasoning & Output Quality",
      keys: ["script_filter", "thinking_max_codeblocks", "effort_position"],
    },
    {
      titleRu: "Контекст и стабильность",
      titleEn: "Context & Stability",
      keys: ["idle_unload_s", "engine_silence_s"],
    },
  ];
  const CURATED_ENGINE_KEY_SET = new Set(CURATED_ENGINE_GROUPS.flatMap((g) => g.keys));

  const ENGINE_KEY_HELP_RU = {
    "sampling.temperature": "Температура генерации в режиме с мышлением (по карточке Qwen4: 1.0; при выключенном мышлении off чат автоматически ставит 0.7, если здесь оставлена стандартная 1.0)",
    "sampling.top_p": "Порог вероятности top_p в режиме с мышлением (по карточке Qwen4: 0.95; при off чат автоматически ставит 0.80, если здесь 0.95)",
    "sampling.top_k": "Число лучших токенов-кандидатов top_k (по карточке Qwen4: 20; 0 = выкл, максимум движка 64)",
    "sampling.min_p": "Минимальная относительная вероятность min_p (по умолчанию 0; значения 0.01–0.05 могут уменьшить повторы)",
    "script_filter": "Фильтр случайных иероглифов и чужих алфавитов: off (выкл), auto или ban-cjk (рекомендуется для Qwen4)",
    "thinking_max_codeblocks": "Завершать фазу размышлений после такого числа блоков кода внутри <think> (0 или пусто = без лимита)",
    "effort_position": "Позиция маркера глубины мышления: start (по умолчанию) или end (сохраняет KV-кэш при смене low/high/xhigh посреди длинного чата)",
    "idle_unload_s": "Автовыгрузка модели из VRAM после стольких секунд простоя (0 или пусто = не выгружать)",
    "engine_silence_s": "Прерывать зависший запрос, если движок молчит дольше этого времени в секундах (по умолчанию 300, 0 = ждать без лимита)",
  };

  const ENGINE_KEY_HELP_EN = {
    "sampling.temperature": "Generation temperature in thinking mode (Qwen4 card: 1.0; when effort is off, chat auto-switches to 0.7 while this stays at 1.0)",
    "sampling.top_p": "Nucleus sampling top_p in thinking mode (Qwen4 card: 0.95; when effort is off, chat auto-switches to 0.80 while this stays at 0.95)",
    "sampling.top_k": "Top-K candidate cutoff (Qwen4 card: 20; 0 = off, engine max 64)",
    "sampling.min_p": "Minimum relative probability min_p (default 0; 0.01–0.05 can reduce repetition)",
    "script_filter": "Filter unprompted non-Latin scripts in replies: off, auto, or ban-cjk (recommended for Qwen4)",
    "thinking_max_codeblocks": "End thinking once it completes this many fenced code blocks inside <think> (0 or empty = no cap)",
    "effort_position": "Where reasoning effort marker goes: start (default) or end (preserves KV cache when toggling low/high/xhigh mid-chat)",
    "idle_unload_s": "Auto-unload model from VRAM after this many idle seconds (0 or empty = never unload)",
    "engine_silence_s": "Abort a stalled request if the engine produces nothing for this many seconds (default 300, 0 = no timeout)",
  };

  function getVisibleEngineKeys() {
    const byKey = new Map(engineCfgKeys.map((k) => [k.key, k]));
    const out = [];
    for (const grp of CURATED_ENGINE_GROUPS) {
      for (const name of grp.keys) {
        if (byKey.has(name)) out.push(byKey.get(name));
      }
    }
    return out;
  }

  async function fetchEngineConfig() {
    engineCfgLoading = true;
    engineCfgErr = "";
    renderModal();
    try {
      const r = await fetch("/config", { cache: "no-store" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      const c = await r.json();
      engineCfgFile = c.file || "";
      engineCfgKeys = Array.isArray(c.keys) ? c.keys : [];
      if (hostApi && typeof hostApi.onEngineConfigLoaded === "function") {
        hostApi.onEngineConfigLoaded(engineCfgKeys);
      }
    } catch {
      engineCfgKeys = [];
      engineCfgErr = window.PolyI18n && window.PolyI18n.getLang() === "en"
        ? "Start the PolyStrata engine first to inspect and edit its run config."
        : "Запусти движок PolyStrata, чтобы просматривать и редактировать его параметры.";
    } finally {
      engineCfgLoading = false;
      if (isOpen && activeSection === "engine") renderModal();
    }
  }

  async function saveEngineConfig(restartAfter = false) {
    const isEn = window.PolyI18n && window.PolyI18n.getLang() === "en";
    const visibleKeys = getVisibleEngineKeys();
    const set = {};
    for (let i = 0; i < visibleKeys.length; i++) {
      const k = visibleKeys[i];
      const el = document.getElementById(`set-cfg-field-${i}`);
      if (!el) continue;
      const raw = el.value.trim();
      let next;
      if (raw === "") {
        next = null;
      } else if (k.kind === "bool") {
        next = raw === "true";
      } else if (k.kind === "number") {
        next = Number(raw.replace(",", "."));
        if (Number.isNaN(next)) {
          if (hostApi && hostApi.toast) hostApi.toast(`${k.key}: ${isEn ? "invalid number" : "некорректное число"}`, "err");
          return;
        }
      } else {
        next = raw;
      }
      const prev = k.value == null ? null : (Array.isArray(k.value) ? k.value.join(", ") : k.value);
      if (next !== prev) set[k.key] = next;
    }
    if (!Object.keys(set).length) {
      if (hostApi && hostApi.toast) hostApi.toast(isEn ? "No changes to save" : "Изменений нет");
      return;
    }
    try {
      const r = await fetch("/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ set }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) {
        const errMsg = (j.error && (j.error.message || j.error)) || ("HTTP " + r.status);
        throw new Error(String(errMsg));
      }
      const changedList = Array.isArray(j.changed) ? j.changed : Object.keys(set);
      if (restartAfter) {
        const modeSel = document.getElementById("engine-mode-select");
        const mode = (modeSel && modeSel.value) || "coding";
        if (hostApi && hostApi.toast) {
          hostApi.toast(
            isEn
              ? `Saved (${changedList.join(", ")}) – restarting engine…`
              : `Сохранено (${changedList.join(", ")}) – перезапуск движка…`,
            "ok"
          );
        }
        await fetch("/local-engine/stop", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }).catch(() => {});
        await fetch("/local-engine/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mode }),
        }).catch(() => {});
      } else if (hostApi && hostApi.toast) {
        hostApi.toast(
          isEn
            ? `Saved (${changedList.join(", ")}) – restart engine to apply`
            : `Сохранено (${changedList.join(", ")}) – перезапусти движок для применения`,
          "ok"
        );
      }
      fetchEngineConfig();
    } catch (err) {
      if (hostApi && hostApi.toast) hostApi.toast(err.message, "err");
    }
  }

  function _getCustContext() {
    if (hostApi && typeof hostApi.getCustomizationsContext === "function") {
      return hostApi.getCustomizationsContext() || {};
    }
    return {
      mode: "coding",
      preset: "auto",
      builtin: ["files", "terminal", "web"],
      mcp: [],
      projectName: "",
      projectPath: "",
      chatDir: "",
      chatAddendum: "",
    };
  }

  async function fetchCustomizations(opts = {}) {
    const keepEditor = !!opts.keepEditor;
    custLoading = true;
    custErr = "";
    if (!keepEditor) renderModal();
    const ctx = _getCustContext();
    try {
      const r = await fetch("/local-customizations/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          preset: ctx.preset || "auto",
          mode: ctx.mode || "coding",
          builtin: Array.isArray(ctx.builtin) ? ctx.builtin : ["files", "terminal", "web"],
          mcp: Array.isArray(ctx.mcp) ? ctx.mcp : [],
          project_name: ctx.projectName || "",
          project_path: ctx.projectPath || "",
          chat_dir: ctx.chatDir || "",
          chat_addendum: ctx.chatAddendum || "",
        }),
      });
      if (!r.ok) throw new Error("HTTP " + r.status);
      custData = await r.json();

      // Best-effort exact Qwen4 tokenization when the engine is online
      const promptParts = {};
      const asmParts = (custData && custData.assembled && Array.isArray(custData.assembled.parts))
        ? custData.assembled.parts
        : [];
      for (const p of asmParts) {
        if (p && p.id && typeof p.text === "string") promptParts[p.id] = p.text;
      }
      for (const sk of (custData && Array.isArray(custData.skills) ? custData.skills : [])) {
        if (sk && sk.id && sk.catalog_line) promptParts[sk.id] = sk.catalog_line;
      }

      custTokInfo = null;
      try {
        const tr = await fetch("/v1/count_tokens", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            messages: [],
            strata_tools: {
              builtin: Array.isArray(ctx.builtin) ? ctx.builtin : ["files", "terminal", "web"],
              mcp: Array.isArray(ctx.mcp) ? ctx.mcp : [],
            },
            want_per_group: true,
            prompt_parts: promptParts,
          }),
        });
        if (tr.ok) {
          const tj = await tr.json();
          if (tj && !tj.error) custTokInfo = tj;
        }
      } catch {}
    } catch (err) {
      custErr = String(err && err.message ? err.message : err);
    } finally {
      custLoading = false;
      if (isOpen && activeSection === "customizations") renderModal();
    }
  }

  function _fmtTokNum(n) {
    const loc = (window.PolyI18n && window.PolyI18n.getLang() === "en") ? "en-US" : "ru-RU";
    return Math.max(0, Math.round(Number(n) || 0)).toLocaleString(loc);
  }

  function _estTok(chars) {
    return Math.max(0, Math.round((Number(chars) || 0) / 3.8));
  }

  function _tokForPart(id, fallbackChars) {
    const pt = custTokInfo && custTokInfo.part_tokens;
    if (pt && Object.prototype.hasOwnProperty.call(pt, id)) {
      return { n: Number(pt[id]) || 0, exact: true };
    }
    return { n: _estTok(fallbackChars), exact: false };
  }

  function buildCustInlineEditorHtml() {
    const isRu = !(window.PolyI18n && window.PolyI18n.getLang() === "en");
    const ed = custEditor;
    const hasMdRender = !!(hostApi && typeof hostApi.renderMarkdown === "function");
    const isDirty = ed.editing && ed.content !== ed.origContent;
    const lineCnt = ed.content ? ed.content.split(/\r?\n/).length : 0;
    const charCnt = ed.content ? ed.content.length : 0;

    let actionsHtml = "";
    if (!ed.loading && !ed.err) {
      if (ed.editing) {
        actionsHtml = `
          <button type="button" class="btn btn-sm" id="set-cust-ed-cancel"${ed.saving ? " disabled" : ""}>${esc(t("dlg.cancel"))}</button>
          <button type="button" class="btn btn-primary btn-sm" id="set-cust-ed-save"${ed.saving ? " disabled" : ""}>${esc(ed.saving ? (isRu ? "Сохранение…" : "Saving…") : t("cust.btnSave"))}</button>`;
      } else {
        actionsHtml = `
          ${hasMdRender ? `<div class="set-seg" role="group">
            <button type="button" class="set-seg-btn${ed.viewMode === "source" ? " active" : ""}" data-cust-ed-mode="source">${esc(t("cust.modeSource"))}</button>
            <button type="button" class="set-seg-btn${ed.viewMode === "preview" ? " active" : ""}" data-cust-ed-mode="preview">${esc(t("cust.modePreview"))}</button>
          </div>` : ""}
          <button type="button" class="btn btn-primary btn-sm" id="set-cust-ed-edit">${esc(t("cust.btnEdit"))}</button>
          <button type="button" class="cust-pane-btn" id="set-cust-ed-pane" title="${esc(t("cust.openSidePane"))}" aria-label="${esc(t("cust.openSidePane"))}">${SIDE_PANE_ICO_SVG}</button>`;
      }
    }

    let stageBody = "";
    if (ed.loading) {
      stageBody = `<div style="padding:18px; color:var(--ink-muted); font-size:13px;">${isRu ? "Загрузка файла…" : "Loading file…"}</div>`;
    } else if (ed.err) {
      stageBody = `<div style="padding:18px; color:var(--err); font-size:13px;">${esc(ed.err)}</div>`;
    } else if (ed.editing) {
      stageBody = `<textarea class="cust-editor-ta" id="cust-ed-ta" spellcheck="false">${esc(ed.content)}</textarea>`;
    } else if (ed.viewMode === "preview" && hasMdRender) {
      stageBody = `<div class="cust-editor-md msg-body">${hostApi.renderMarkdown(ed.content || "")}</div>`;
    } else {
      stageBody = `<pre class="cust-editor-pre" id="cust-ed-pre">${esc(ed.content || (isRu ? "(пустой файл)" : "(empty file)"))}</pre>`;
    }

    return `
      <header class="set-content-head">
        <div class="cust-editor-head-left">
          <button type="button" class="cust-editor-back" id="set-cust-ed-back" title="${esc(t("cust.backToList"))}">${esc(t("cust.backToList"))}</button>
          <div class="cust-editor-titles">
            <h2 id="set-modal-heading">${esc(ed.title)}</h2>
            <div class="cust-editor-path" title="${esc(ed.path)}">${esc(ed.path)}</div>
          </div>
        </div>
        <div class="set-head-actions">
          ${actionsHtml}
          <button type="button" class="ag-icon-btn" id="set-btn-close" title="${esc(t("dlg.close"))}" aria-label="${esc(t("dlg.close"))}">✕</button>
        </div>
      </header>
      <div class="cust-editor-wrap">
        <div class="cust-editor-stage">${stageBody}</div>
        <div class="cust-editor-foot">
          <span id="cust-ed-status">${ed.editing ? (isDirty ? (isRu ? "Есть несохранённые изменения · Ctrl+S" : "Unsaved changes · Ctrl+S") : (isRu ? "Режим редактирования · Ctrl+S для сохранения" : "Editing · Ctrl+S to save")) : (isRu ? "Двойной клик или «Редактировать» для правки" : "Double-click or press Edit to modify")}</span>
          <span>${lineCnt} ${isRu ? "стр." : "lines"} · ${charCnt} ${esc(t("chat.charsShort"))} · ~${_fmtTokNum(_estTok(charCnt))} ${esc(t("chat.tokShort"))}</span>
        </div>
      </div>`;
  }

  function buildCustomizationsSectionHtml() {
    if (custEditor) return buildCustInlineEditorHtml();
    const isRu = !(window.PolyI18n && window.PolyI18n.getLang() === "en");
    const ctx = _getCustContext();
    const tokUnit = t("chat.tokShort");
    const headHtml = `
      <header class="set-content-head">
        <div>
          <h2 id="set-modal-heading">${esc(t("cust.title"))}</h2>
          <div class="set-content-sub">${esc(t("cust.sub"))}</div>
        </div>
        <div class="set-head-actions">
          <button type="button" class="btn btn-sm" id="set-cust-reload">${esc(t("set.reload"))}</button>
          <button type="button" class="ag-icon-btn" id="set-btn-close" title="${esc(t("dlg.close"))}" aria-label="${esc(t("dlg.close"))}">✕</button>
        </div>
      </header>`;

    if (custLoading && !custData) {
      return `${headHtml}<div class="set-scroll"><div class="set-card"><div class="set-row"><div class="set-row-desc">${isRu ? "Загрузка кастомизаций…" : "Loading customizations…"}</div></div></div></div>`;
    }
    if (custErr) {
      return `${headHtml}<div class="set-scroll"><div class="set-card"><div class="set-row"><div class="set-row-desc">${esc(custErr)}</div></div></div></div>`;
    }

    const data = custData || {};
    const basePrompts = Array.isArray(data.base_prompts) ? data.base_prompts : [];
    const globalRules = Array.isArray(data.global_rules) ? data.global_rules : [];
    const projectRules = Array.isArray(data.project_rules) ? data.project_rules : [];
    const chatRules = Array.isArray(data.chat_rules) ? data.chat_rules : [];
    const skills = Array.isArray(data.skills) ? data.skills : [];
    const asm = data.assembled || {};
    const asmParts = Array.isArray(asm.parts) ? asm.parts : [];
    const activePartIds = new Set(asmParts.map((p) => p.id));
    const exactEngine = !!(custTokInfo && custTokInfo.part_tokens);
    const tilde = exactEngine ? "" : "~";

    // Compute exact / estimated token breakdown for the two top bars
    const promptRows = [];
    let tokBasePrompts = 0;
    let tokRules = 0;
    let tokSkillsCat = 0;
    for (const p of asmParts) {
      const tk = _tokForPart(p.id, p.chars);
      if (p.category === "system_base") {
        tokBasePrompts += tk.n;
        promptRows.push({ label: p.path || p.label, n: tk.n, color: "#5B88E5" });
      } else if (p.category === "rules") {
        tokRules += tk.n;
        promptRows.push({ label: p.path || p.label, n: tk.n, color: "#38BDF8" });
      } else if (p.category === "skills") {
        tokSkillsCat += tk.n;
      }
    }

    const BUILTIN_DEFAULTS = { files: 1170, terminal: 815, web: 955 };
    const BUILTIN_COUNTS = { files: 6, terminal: 4, web: 6 };
    const activeBuiltins = Array.isArray(ctx.builtin) ? ctx.builtin : [];
    const activeMcps = Array.isArray(ctx.mcp) ? ctx.mcp : [];
    const perB = (custTokInfo && custTokInfo.per_builtin_group) || null;
    const perM = (custTokInfo && custTokInfo.per_mcp_server) || null;

    let tokBuiltin = 0;
    let tokMcp = 0;
    const toolRows = [];
    for (const g of activeBuiltins) {
      const n = perB && perB[g] != null ? Number(perB[g]) : (BUILTIN_DEFAULTS[g] || 800);
      tokBuiltin += n;
      toolRows.push({
        label: `${isRu ? "Встроенные" : "Built-in"}: ${g} (${BUILTIN_COUNTS[g] || "?"})`,
        n,
        color: "#34D399",
      });
    }
    for (const s of activeMcps) {
      const n = perM && perM[s] != null ? Number(perM[s]) : 650;
      tokMcp += n;
      toolRows.push({ label: `MCP: ${s}`, n, color: "#A78BFA" });
    }

    const enabledSkills = skills.filter((s) => s.enabled);
    const skillRows = enabledSkills.map((s) => {
      const tk = _tokForPart(s.id, s.catalog_chars);
      return { label: `${s.name} (${s.scope})`, n: tk.n };
    });

    const BUDGET_PROMPTS = 12000;
    const BUDGET_TOOLS = 20000;
    const sumPrompts = tokBasePrompts + tokRules;
    const sumTools = tokBuiltin + tokMcp + tokSkillsCat;
    const pctP = Math.min(100, (sumPrompts / BUDGET_PROMPTS) * 100);
    const pctT = Math.min(100, (sumTools / BUDGET_TOOLS) * 100);

    const wBase = Math.min(100, (tokBasePrompts / BUDGET_PROMPTS) * 100);
    const wRules = Math.min(100 - wBase, (tokRules / BUDGET_PROMPTS) * 100);
    const wBuiltin = Math.min(100, (tokBuiltin / BUDGET_TOOLS) * 100);
    const wMcp = Math.min(100 - wBuiltin, (tokMcp / BUDGET_TOOLS) * 100);
    const wSk = Math.min(100 - wBuiltin - wMcp, (tokSkillsCat / BUDGET_TOOLS) * 100);

    const offlineNote = exactEngine
      ? ""
      : `<div style="font-size:11px;color:var(--ink-faint);">${esc(t("ctxpop.engineOffline"))}</div>`;

    const usageCardHtml = `
      <div class="set-card cust-usage-card">
        <div class="cust-bar-block">
          <div class="cust-bar-head">
            <strong>${esc(t("cust.usagePrompts"))}</strong>
            <span>${tilde}${_fmtTokNum(sumPrompts)} / ${_fmtTokNum(BUDGET_PROMPTS)} ${esc(tokUnit)} (${pctP.toFixed(1)}%)</span>
          </div>
          <div class="cust-bar-track">
            ${wBase > 0 ? `<div class="cust-bar-seg" style="width:${wBase.toFixed(2)}%;background:#5B88E5;"></div>` : ""}
            ${wRules > 0 ? `<div class="cust-bar-seg" style="width:${wRules.toFixed(2)}%;background:#38BDF8;"></div>` : ""}
          </div>
        </div>

        <div class="cust-bar-block">
          <div class="cust-bar-head">
            <strong>${esc(t("cust.usageTools"))}</strong>
            <span>${tilde}${_fmtTokNum(sumTools)} / ${_fmtTokNum(BUDGET_TOOLS)} ${esc(tokUnit)} (${pctT.toFixed(1)}%)</span>
          </div>
          <div class="cust-bar-track">
            ${wBuiltin > 0 ? `<div class="cust-bar-seg" style="width:${wBuiltin.toFixed(2)}%;background:#34D399;"></div>` : ""}
            ${wMcp > 0 ? `<div class="cust-bar-seg" style="width:${wMcp.toFixed(2)}%;background:#A78BFA;"></div>` : ""}
            ${wSk > 0 ? `<div class="cust-bar-seg" style="width:${wSk.toFixed(2)}%;background:#F59E0B;"></div>` : ""}
          </div>
        </div>

        <div class="cust-bd-group">
          <div class="cust-bd-head">
            <span class="cust-bd-head-left"><span class="ctx-dot" style="background:#5B88E5;"></span><span>${esc(t("cust.usagePrompts"))} (${tilde}${_fmtTokNum(sumPrompts)} ${esc(tokUnit)})</span></span>
            <button type="button" class="set-text-link" data-cust-expand="prompts">${esc(t(custExpanded.prompts ? "cust.hideBreakdown" : "cust.showBreakdown"))}</button>
          </div>
          ${custExpanded.prompts ? `<div class="cust-bd-items">${promptRows.length ? promptRows.map((r) => `
            <div class="cust-bd-row"><span class="cust-bd-path">${esc(r.label)}</span><span class="cust-bd-tok">${tilde}${_fmtTokNum(r.n)}</span></div>`).join("") : `<div class="cust-bd-row"><span>${isRu ? "Пустой пресет (Нет)" : "Empty preset (None)"}</span><span class="cust-bd-tok">0</span></div>`}</div>` : ""}
        </div>

        <div class="cust-bd-group">
          <div class="cust-bd-head">
            <span class="cust-bd-head-left"><span class="ctx-dot" style="background:#34D399;"></span><span>${isRu ? "Инструменты и MCP" : "Tools & MCP"} (${tilde}${_fmtTokNum(tokBuiltin + tokMcp)} ${esc(tokUnit)})</span></span>
            <button type="button" class="set-text-link" data-cust-expand="tools">${esc(t(custExpanded.tools ? "cust.hideBreakdown" : "cust.showBreakdown"))}</button>
          </div>
          ${custExpanded.tools ? `<div class="cust-bd-items">${toolRows.length ? toolRows.map((r) => `
            <div class="cust-bd-row"><span class="cust-bd-path">${esc(r.label)}</span><span class="cust-bd-tok">${tilde}${_fmtTokNum(r.n)}</span></div>`).join("") : `<div class="cust-bd-row"><span>${isRu ? "Инструменты выключены" : "No active tools"}</span><span class="cust-bd-tok">0</span></div>`}</div>` : ""}
        </div>

        <div class="cust-bd-group">
          <div class="cust-bd-head">
            <span class="cust-bd-head-left"><span class="ctx-dot" style="background:#F59E0B;"></span><span>${esc(t("cust.secSkills"))} (${tilde}${_fmtTokNum(tokSkillsCat)} ${esc(tokUnit)})</span></span>
            <button type="button" class="set-text-link" data-cust-expand="skills">${esc(t(custExpanded.skills ? "cust.hideBreakdown" : "cust.showBreakdown"))}</button>
          </div>
          ${custExpanded.skills ? `<div class="cust-bd-items">${skillRows.length ? skillRows.map((r) => `
            <div class="cust-bd-row"><span class="cust-bd-path">${esc(r.label)}</span><span class="cust-bd-tok">${tilde}${_fmtTokNum(r.n)}</span></div>`).join("") : `<div class="cust-bd-row"><span>${isRu ? "Нет активных навыков" : "No active skills"}</span><span class="cust-bd-tok">0</span></div>`}</div>` : ""}
        </div>
        ${offlineNote}
      </div>`;

    // Section 1: Base prompts
    const baseRowsHtml = basePrompts.map((m) => {
      const partId = `base:${m.id}`;
      const isAct = activePartIds.has(partId);
      const tk = _tokForPart(partId, m.chars);
      const lbl = isRu ? (m.label_ru || m.file) : (m.label_en || m.file);
      return `
        <div class="cust-item-row">
          <div class="cust-item-info">
            <div class="cust-item-title">
              <span>${esc(lbl)}</span>
              <span class="cust-pill">${esc(m.file)}</span>
              ${isAct ? `<span class="cust-pill is-accent">${esc(t("cust.activeTag"))}</span>` : ""}
            </div>
            <div class="cust-item-sub">${tk.exact ? "" : "~"}${_fmtTokNum(tk.n)} ${esc(tokUnit)} · ${m.chars} ${esc(t("chat.charsShort"))}</div>
          </div>
          <div class="cust-item-actions">
            <button type="button" class="btn btn-sm" data-cust-view="${esc(m.path)}" data-cust-title="${esc(m.file)}">${esc(t("cust.edit"))}</button>
            <button type="button" class="cust-pane-btn" data-cust-open-pane="${esc(m.path)}" title="${esc(t("cust.openSidePane"))}" aria-label="${esc(t("cust.openSidePane"))}">${SIDE_PANE_ICO_SVG}</button>
          </div>
        </div>`;
    }).join("");

    // Helper for inline creation form (Latin-only validation)
    const buildCreateBar = (kind) => {
      if (custCreateKind !== kind) return "";
      const isSkill = kind === "global_skill" || kind === "project_skill" || kind === "chat_skill";
      return `
        <div class="cust-create-bar">
          <input type="text" class="set-input${custCreateErr ? " cust-input-invalid" : ""}" id="cust-new-name" placeholder="${esc(isSkill ? (isRu ? "Латиницей (напр. win-debug)" : "Latin name (e.g. win-debug)") : (isRu ? "Латиницей (напр. my_style)" : "Latin name (e.g. my_style)"))}" autocomplete="off" spellcheck="false">
          ${isSkill ? `<input type="text" class="set-input" id="cust-new-desc" placeholder="${esc(isRu ? "Когда применять этот навык (1 фраза)" : "When should the agent use this skill (1 sentence)")}" autocomplete="off">` : ""}
          <button type="button" class="btn btn-primary btn-sm" id="cust-create-submit" data-create-kind="${esc(kind)}">${esc(t("dlg.create"))}</button>
          <button type="button" class="btn btn-sm" id="cust-create-cancel">${esc(t("dlg.cancel"))}</button>
          <div class="cust-create-err" id="cust-create-err"${custCreateErr ? "" : " hidden"}>${esc(custCreateErr)}</div>
        </div>`;
    };

    // Section 2: Global rules
    const globalRulesHtml = globalRules.length
      ? globalRules.map((r) => {
          const tk = _tokForPart(r.id, r.chars);
          const isDraft = !!r.is_draft;
          return `
            <div class="cust-item-row${isDraft ? " is-draft" : ""}">
              <div class="cust-item-info">
                <div class="cust-item-title">
                  <span>${esc(r.title || r.name)}</span>
                  <span class="cust-pill">${esc(r.name)}</span>
                  ${isDraft ? `<span class="cust-pill is-warn">${esc(t("cust.draftTag"))}</span>` : ""}
                </div>
                <div class="cust-item-sub">${tk.exact ? "" : "~"}${_fmtTokNum(tk.n)} ${esc(tokUnit)}${r.description ? " · " + esc(r.description) : ""}</div>
              </div>
              <div class="cust-item-actions">
                <button type="button" class="btn btn-sm" data-cust-view="${esc(r.path)}" data-cust-title="${esc(r.name)}">${esc(t("cust.edit"))}</button>
                <button type="button" class="cust-pane-btn" data-cust-open-pane="${esc(r.path)}" title="${esc(t("cust.openSidePane"))}" aria-label="${esc(t("cust.openSidePane"))}">${SIDE_PANE_ICO_SVG}</button>
                <label class="poly-switch" title="${esc(isDraft ? t("cust.draftTag") : (r.enabled ? t("mcp.btnDisable") : t("mcp.btnEnable")))}">
                  <input type="checkbox" data-cust-toggle="global_rule" data-cust-name="${esc(r.name)}"${r.enabled ? " checked" : ""}${isDraft ? " disabled" : ""}>
                  <span class="poly-switch-track"></span>
                </label>
                <button type="button" class="btn btn-sm" data-cust-del="global_rule" data-cust-path="${esc(r.path)}" title="${esc(t("dlg.delete"))}">✕</button>
              </div>
            </div>`;
        }).join("")
      : `<div class="set-row"><div class="set-row-desc">${esc(t("cust.noRules"))}</div></div>`;

    // Section 3: Project rules
    const hasProject = !!(ctx.projectPath && String(ctx.projectPath).trim());
    const hasChatDir = !!(ctx.chatDir && String(ctx.chatDir).trim());
    const projRulesHtml = !hasProject
      ? `<div class="set-row"><div class="set-row-desc">${esc(t("cust.noProject"))}</div></div>`
      : (projectRules.length
          ? projectRules.map((r) => {
              const tk = _tokForPart(r.id, r.chars);
              const isStd = r.kind === "std_file";
              const isDraft = !!r.is_draft;
              const toggleKind = isStd ? "project_std" : "project_rule";
              return `
                <div class="cust-item-row${isDraft ? " is-draft" : ""}">
                  <div class="cust-item-info">
                    <div class="cust-item-title">
                      <span>${esc(r.title || r.name)}</span>
                      <span class="cust-pill">${esc(r.name)}</span>
                      ${isDraft ? `<span class="cust-pill is-warn">${esc(t("cust.draftTag"))}</span>` : ""}
                      ${isStd ? `<span class="cust-pill is-warn">${esc(t("cust.optInTag"))}</span>` : ""}
                    </div>
                    <div class="cust-item-sub">${tk.exact ? "" : "~"}${_fmtTokNum(tk.n)} ${esc(tokUnit)}${r.description ? " · " + esc(r.description) : ""}</div>
                  </div>
                  <div class="cust-item-actions">
                    <button type="button" class="btn btn-sm" data-cust-view="${esc(r.path)}" data-cust-title="${esc(r.name)}">${esc(t("cust.edit"))}</button>
                    <button type="button" class="cust-pane-btn" data-cust-open-pane="${esc(r.path)}" title="${esc(t("cust.openSidePane"))}" aria-label="${esc(t("cust.openSidePane"))}">${SIDE_PANE_ICO_SVG}</button>
                    <label class="poly-switch">
                      <input type="checkbox" data-cust-toggle="${toggleKind}" data-cust-name="${esc(r.name)}"${r.enabled ? " checked" : ""}${isDraft ? " disabled" : ""}>
                      <span class="poly-switch-track"></span>
                    </label>
                    ${r.deletable ? `<button type="button" class="btn btn-sm" data-cust-del="project_rule" data-cust-path="${esc(r.path)}" title="${esc(t("dlg.delete"))}">✕</button>` : ""}
                  </div>
                </div>`;
            }).join("")
          : `<div class="set-row"><div class="set-row-desc">${esc(t("cust.noProjRules"))}</div></div>`);

    // Section 3b: Chat-only rules (available even without a project, clearly scoped ONLY to this chat)
    const chatRulesHtml = chatRules.length
      ? chatRules.map((r) => {
          const tk = _tokForPart(r.id, r.chars);
          const isDraft = !!r.is_draft;
          return `
            <div class="cust-item-row${isDraft ? " is-draft" : ""}">
              <div class="cust-item-info">
                <div class="cust-item-title">
                  <span>${esc(r.title || r.name)}</span>
                  <span class="cust-pill">${esc(r.name)}</span>
                  <span class="cust-pill is-chat">${esc(t("cust.chatOnlyTag"))}</span>
                  ${isDraft ? `<span class="cust-pill is-warn">${esc(t("cust.draftTag"))}</span>` : ""}
                </div>
                <div class="cust-item-sub">${tk.exact ? "" : "~"}${_fmtTokNum(tk.n)} ${esc(tokUnit)}${r.description ? " · " + esc(r.description) : ""}</div>
              </div>
              <div class="cust-item-actions">
                <button type="button" class="btn btn-sm" data-cust-view="${esc(r.path)}" data-cust-title="${esc(r.name)}">${esc(t("cust.edit"))}</button>
                <button type="button" class="cust-pane-btn" data-cust-open-pane="${esc(r.path)}" title="${esc(t("cust.openSidePane"))}" aria-label="${esc(t("cust.openSidePane"))}">${SIDE_PANE_ICO_SVG}</button>
                <label class="poly-switch">
                  <input type="checkbox" data-cust-toggle="chat_rule" data-cust-name="${esc(r.name)}"${r.enabled ? " checked" : ""}${isDraft ? " disabled" : ""}>
                  <span class="poly-switch-track"></span>
                </label>
                <button type="button" class="btn btn-sm" data-cust-del="chat_rule" data-cust-path="${esc(r.path)}" title="${esc(t("dlg.delete"))}">✕</button>
              </div>
            </div>`;
        }).join("")
      : `<div class="set-row"><div class="set-row-desc">${esc(t("cust.noChatRules"))}</div></div>`;

    // Section 4: Skills (Global + Project + This Chat)
    const skillsHtml = skills.length
      ? skills.map((s) => {
          const tk = _tokForPart(s.id, s.catalog_chars);
          const bodyEst = _estTok(s.body_chars);
          const isDraft = !!s.is_draft;
          const scopeBadge = s.scope === "project"
            ? `<span class="cust-pill is-accent">${esc(ctx.projectName || (isRu ? "Проект" : "Project"))}</span>`
            : (s.scope === "chat"
                ? `<span class="cust-pill is-chat">${esc(t("cust.chatOnlyTag"))}</span>`
                : `<span class="cust-pill">${esc(isRu ? "Глобальный" : "Global")}</span>`);
          return `
            <div class="cust-item-row${isDraft ? " is-draft" : ""}">
              <div class="cust-item-info">
                <div class="cust-item-title">
                  <span>${esc(s.name)}</span>
                  ${scopeBadge}
                  ${isDraft ? `<span class="cust-pill is-warn">${esc(t("cust.draftTag"))}</span>` : ""}
                </div>
                <div class="cust-item-sub">${esc(s.description)} · ${tk.exact ? "" : "~"}${_fmtTokNum(tk.n)} ${esc(tokUnit)} (${isRu ? "тело" : "body"} ~${_fmtTokNum(bodyEst)})</div>
              </div>
              <div class="cust-item-actions">
                <button type="button" class="btn btn-sm" data-cust-view="${esc(s.path)}" data-cust-title="${esc(s.name)} / SKILL.md">${esc(t("cust.edit"))}</button>
                <button type="button" class="cust-pane-btn" data-cust-open-pane="${esc(s.path)}" title="${esc(t("cust.openSidePane"))}" aria-label="${esc(t("cust.openSidePane"))}">${SIDE_PANE_ICO_SVG}</button>
                <label class="poly-switch">
                  <input type="checkbox" data-cust-toggle="skill" data-cust-name="${esc(s.key)}"${s.enabled ? " checked" : ""}${isDraft ? " disabled" : ""}>
                  <span class="poly-switch-track"></span>
                </label>
                <button type="button" class="btn btn-sm" data-cust-del="skill" data-cust-path="${esc(s.path)}" title="${esc(t("dlg.delete"))}">✕</button>
              </div>
            </div>`;
        }).join("")
      : `<div class="set-row"><div class="set-row-desc">${esc(t("cust.noSkills"))}</div></div>`;

    return `
      ${headHtml}
      <div class="set-scroll">
        ${usageCardHtml}

        <div class="set-group-head-row">
          <div class="set-group-label">${esc(t("cust.secBasePrompts"))}</div>
        </div>
        <div class="set-card">${baseRowsHtml}</div>

        <div class="set-group-head-row">
          <div class="set-group-label">${esc(t("cust.secGlobalRules"))}</div>
          <button type="button" class="set-text-link" data-cust-start-create="global_rule">${esc(t("cust.newRule"))}</button>
        </div>
        <div class="set-card">${globalRulesHtml}${buildCreateBar("global_rule")}</div>

        <div class="set-group-head-row">
          <div class="set-group-label">${esc(t("cust.secProjectRules"))}${hasProject ? ` (${esc(ctx.projectName || ctx.projectPath)})` : ""}</div>
          ${hasProject ? `<button type="button" class="set-text-link" data-cust-start-create="project_rule">${esc(t("cust.newProjRule"))}</button>` : ""}
        </div>
        <div class="set-card">${projRulesHtml}${buildCreateBar("project_rule")}</div>

        <div class="set-group-head-row">
          <div class="set-group-label">${esc(t("cust.secChatRules"))}</div>
          ${hasChatDir ? `<button type="button" class="set-text-link" data-cust-start-create="chat_rule">${esc(t("cust.newChatRule"))}</button>` : ""}
        </div>
        <div class="set-card">${chatRulesHtml}${buildCreateBar("chat_rule")}</div>

        <div class="set-group-head-row">
          <div class="set-group-label">${esc(t("cust.secSkills"))} (${skills.length})</div>
          <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
            <button type="button" class="set-text-link" data-cust-start-create="global_skill">${esc(t("cust.newSkill"))}</button>
            ${hasProject ? `<button type="button" class="set-text-link" data-cust-start-create="project_skill">${esc(isRu ? "+ Навык проекта" : "+ Project Skill")}</button>` : ""}
            ${hasChatDir ? `<button type="button" class="set-text-link" data-cust-start-create="chat_skill">${esc(t("cust.newChatSkill"))}</button>` : ""}
          </div>
        </div>
        <div class="set-card">${skillsHtml}${buildCreateBar("global_skill")}${buildCreateBar("project_skill")}${buildCreateBar("chat_skill")}</div>
      </div>`;
  }

  function buildEngineSectionHtml() {
    const curLang = window.PolyI18n ? window.PolyI18n.getLang() : "ru";
    const isRu = curLang !== "en";
    const sub = engineCfgFile
      ? (isRu ? `Активный конфиг: ${engineCfgFile} · изменения вступают в силу после перезапуска движка` : `Active config: ${engineCfgFile} · takes effect after engine restart`)
      : t("set.advancedSub");
    let bodyHtml = "";
    const visibleKeys = getVisibleEngineKeys();
    const byKey = new Map(visibleKeys.map((k, idx) => [k.key, { k, idx }]));
    if (engineCfgLoading) {
      bodyHtml = `<div class="set-card"><div class="set-row"><div class="set-row-desc">${isRu ? "Загрузка параметров движка…" : "Loading engine config…"}</div></div></div>`;
    } else if (engineCfgErr) {
      bodyHtml = `<div class="set-card"><div class="set-row"><div class="set-row-desc">${esc(engineCfgErr)}</div></div></div>`;
    } else if (!visibleKeys.length) {
      bodyHtml = `<div class="set-card"><div class="set-row"><div class="set-row-desc">${isRu ? "Нет доступных параметров конфига." : "No editable config keys returned."}</div></div></div>`;
    } else {
      const defLbl = isRu ? "по умолчанию" : "default";
      bodyHtml = CURATED_ENGINE_GROUPS.map((grp) => {
        const grpItems = grp.keys.map((name) => byKey.get(name)).filter(Boolean);
        if (!grpItems.length) return "";
        const rows = grpItems.map(({ k, idx }) => {
          const id = `set-cfg-field-${idx}`;
          const v = k.value;
          const helpText = isRu
            ? (ENGINE_KEY_HELP_RU[k.key] || k.help || k.key)
            : (ENGINE_KEY_HELP_EN[k.key] || k.help || k.key);
          let ctrl = "";
          if (k.kind === "bool" || k.kind === "enum") {
            const opts = k.kind === "bool"
              ? [["true", isRu ? "вкл" : "on"], ["false", isRu ? "выкл" : "off"]]
              : (k.choices || []).map((x) => [x, x]);
            const cur = v == null ? "" : String(v);
            ctrl = `<select class="set-select" id="${id}"><option value=""${cur === "" ? " selected" : ""}>${esc(defLbl)}</option>` +
              opts.map(([val, lbl]) => `<option value="${esc(val)}"${cur === val ? " selected" : ""}>${esc(lbl)}</option>`).join("") +
              `</select>`;
          } else {
            const val = v == null ? "" : Array.isArray(v) ? v.join(", ") : String(v);
            ctrl = `<input class="set-input" id="${id}" ${k.kind === "number" ? 'type="number" step="any" min="0"' : 'type="text"'} value="${esc(val)}" placeholder="${esc(defLbl)}" autocomplete="off">`;
          }
          return `<div class="set-row set-row-cfg">
            <div class="set-row-info">
              <div class="set-row-title">${esc(helpText)}</div>
              <div class="set-row-desc"><code>${esc(k.key)}</code></div>
            </div>
            ${ctrl}
          </div>`;
        }).join("");
        return `<div class="set-group-label">${esc(isRu ? grp.titleRu : grp.titleEn)}</div><div class="set-card">${rows}</div>`;
      }).join("");
    }

    return `
      <header class="set-content-head">
        <div>
          <h2 id="set-modal-heading">${esc(t("set.advancedTitle"))}</h2>
          <div class="set-content-sub">${esc(sub)}</div>
        </div>
        <div class="set-head-actions">
          <button type="button" class="btn btn-sm" id="set-cfg-reload">${esc(t("set.reload"))}</button>
          <button type="button" class="btn btn-sm" id="set-cfg-save"${engineCfgKeys.length ? "" : " disabled"}>${esc(t("set.saveConfig"))}</button>
          <button type="button" class="btn btn-primary btn-sm" id="set-cfg-save-restart"${engineCfgKeys.length ? "" : " disabled"}>${esc(isRu ? "Сохранить и перезапустить" : "Save & Restart")}</button>
          <button type="button" class="ag-icon-btn" id="set-btn-close" title="${esc(t("dlg.close"))}" aria-label="${esc(t("dlg.close"))}">✕</button>
        </div>
      </header>
      <div class="set-scroll">
        <div class="set-yourpc-callout">
          <div class="set-callout-text">
            <strong>${esc(t("set.yourpcHintTitle"))}</strong>
            <span>${esc(t("set.yourpcHintBody"))}</span>
          </div>
          <button type="button" class="btn btn-primary btn-sm" id="set-btn-goto-yourpc">${esc(t("set.openYourpc"))}</button>
        </div>
        ${bodyHtml}
      </div>`;
  }

  function renderModal(opts = {}) {
    const root = ensureModalRoot();
    if (!isOpen) {
      root.hidden = true;
      root.innerHTML = "";
      return;
    }
    const prevScroll = root.querySelector(".set-scroll")?.scrollTop || 0;
    root.hidden = false;

    const eff = getEffectiveMode();
    const isDark = eff === "dark";
    const pal = isDark ? state.dark : state.light;
    const presets = isDark ? DARK_PRESETS : LIGHT_PRESETS;
    const curLang = window.PolyI18n ? window.PolyI18n.getLang() : "ru";

    const presetOptions = Object.entries(presets)
      .map(([id, obj]) => `<option value="${id}"${pal.preset === id ? " selected" : ""}>${esc(obj.label)}</option>`)
      .join("") + (pal.preset === "custom" ? `<option value="custom" selected>${curLang === "ru" ? "Свой" : "Custom"}</option>` : "");

    const fontOpts = FONT_OPTIONS
      .map((f) => `<option value="${f.id}"${state.font === f.id ? " selected" : ""}>${esc(f.label)}</option>`)
      .join("");

    const sizeOpts = FONT_SIZES
      .map((sz) => `<option value="${sz}"${state.fontSize === sz ? " selected" : ""}>${sz}px</option>`)
      .join("");

    const defaultPresetObj = presets[isDark ? "polystrata_dark" : "polystrata_daylight"];
    const isCustomColors =
      pal.bg !== defaultPresetObj.bg ||
      pal.fg !== defaultPresetObj.fg ||
      pal.accent !== defaultPresetObj.accent ||
      pal.linkColor !== defaultPresetObj.linkColor;

    const appearanceHtml = `
      <header class="set-content-head">
        <div>
          <h2 id="set-modal-heading">${esc(t("set.heading"))}</h2>
          <div class="set-content-sub">${esc(t("set.subtitle"))}</div>
        </div>
        <button type="button" class="ag-icon-btn" id="set-btn-close" title="${esc(t("dlg.close"))}" aria-label="${esc(t("dlg.close"))}">✕</button>
      </header>

      <div class="set-scroll">
        <div class="set-yourpc-callout">
          <div class="set-callout-text">
            <strong>${esc(t("set.yourpcHintTitle"))}</strong>
            <span>${esc(t("set.yourpcHintBody"))}</span>
          </div>
          <button type="button" class="btn btn-primary btn-sm" id="set-btn-goto-yourpc">${esc(t("set.openYourpc"))}</button>
        </div>

        <div class="set-group-label">${esc(t("set.secChat"))}</div>
        <div class="set-card">
          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${esc(t("set.langLabel"))}</div>
              <div class="set-row-desc">${esc(t("set.langDesc"))}</div>
            </div>
            <div class="set-seg" role="group" aria-label="${esc(t("set.langLabel"))}">
              <button type="button" class="set-seg-btn${curLang === "ru" ? " active" : ""}" data-lang="ru">Русский</button>
              <button type="button" class="set-seg-btn${curLang === "en" ? " active" : ""}" data-lang="en">English</button>
            </div>
          </div>
          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${esc(t("set.stepsLabel"))}</div>
              <div class="set-row-desc">${esc(t("set.stepsDesc"))}</div>
            </div>
            <div class="set-seg" role="group" aria-label="${esc(t("set.stepsLabel"))}">
              <button type="button" class="set-seg-btn${state.stepsMode === "default" ? " active" : ""}" data-steps="default">${esc(t("set.stepsDefault"))}</button>
              <button type="button" class="set-seg-btn${state.stepsMode === "verbose" ? " active" : ""}" data-steps="verbose">${esc(t("set.stepsVerbose"))}</button>
            </div>
          </div>
          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${curLang === "ru" ? "Зона доступа по умолчанию" : "Default Access Scope"}</div>
              <div class="set-row-desc">${curLang === "ru" ? "Где агент работает в новых чатах (без проекта «Проект» автоматически сужается до «Чат»)" : "Working perimeter for new chats (Project falls back to Chat when no project is attached)"}</div>
            </div>
            <select class="soft-select" id="set-access-scope-select" style="min-width:170px;">
              <option value="desktop"${state.defaultAccessScope === "desktop" ? " selected" : ""}>${curLang === "ru" ? "ПК (Весь компьютер)" : "Desktop (PC-wide)"}</option>
              <option value="project"${state.defaultAccessScope === "project" ? " selected" : ""}>${curLang === "ru" ? "Проект (или Чат)" : "Project (or Chat)"}</option>
              <option value="chat"${state.defaultAccessScope === "chat" ? " selected" : ""}>${curLang === "ru" ? "Чат (только папка чата)" : "Chat (chat folder only)"}</option>
            </select>
          </div>
          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${curLang === "ru" ? "Режим действий по умолчанию" : "Default Action Mode"}</div>
              <div class="set-row-desc">${curLang === "ru" ? "Поведение агента внутри выбранной зоны (переключается в каждом чате на лету)" : "Agent autonomy inside the selected scope (override anytime per chat)"}</div>
            </div>
            <select class="soft-select" id="set-access-mode-select" style="min-width:170px;">
              <option value="read-only-deny"${state.defaultAccessMode === "read-only-deny" ? " selected" : ""}>Read-Only (Deny)</option>
              <option value="read-only-ask"${state.defaultAccessMode === "read-only-ask" ? " selected" : ""}>Read-Only (Ask)</option>
              <option value="ask"${state.defaultAccessMode === "ask" ? " selected" : ""}>${curLang === "ru" ? "Ask (Подтверждение)" : "Ask (Review)"}</option>
              <option value="turbo"${state.defaultAccessMode === "turbo" ? " selected" : ""}>${curLang === "ru" ? "Turbo (Авто в зоне)" : "Turbo (Auto in scope)"}</option>
            </select>
          </div>
        </div>

        <div class="set-group-label">${esc(t("set.secAppearance"))}</div>
        <div class="set-card">
          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${esc(t("set.themeLabel"))}</div>
            </div>
            <div class="set-seg" role="group" aria-label="${esc(t("set.themeLabel"))}">
              <button type="button" class="set-seg-btn set-seg-ico${state.theme === "system" ? " active" : ""}" data-theme="system" title="${esc(t("set.themeSystem"))}" aria-label="${esc(t("set.themeSystem"))}">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>
              </button>
              <button type="button" class="set-seg-btn set-seg-ico${state.theme === "light" ? " active" : ""}" data-theme="light" title="${esc(t("set.themeLight"))}" aria-label="${esc(t("set.themeLight"))}">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32l1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32l1.41-1.41"/></svg>
              </button>
              <button type="button" class="set-seg-btn set-seg-ico${state.theme === "dark" ? " active" : ""}" data-theme="dark" title="${esc(t("set.themeDark"))}" aria-label="${esc(t("set.themeDark"))}">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>
              </button>
            </div>
          </div>

          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${esc(t("set.contrastLabel"))}</div>
            </div>
            <div class="set-seg" role="group" aria-label="${esc(t("set.contrastLabel"))}">
              <button type="button" class="set-seg-btn${state.contrast === "default" ? " active" : ""}" data-contrast="default">${esc(t("set.contrastDefault"))}</button>
              <button type="button" class="set-seg-btn${state.contrast === "strong" ? " active" : ""}" data-contrast="strong">${esc(t("set.contrastStrong"))}</button>
            </div>
          </div>

          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${esc(t("set.fontLabel"))}</div>
            </div>
            <select class="set-select" id="set-sel-font" aria-label="${esc(t("set.fontLabel"))}">${fontOpts}</select>
          </div>

          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${esc(t("set.fontSizeLabel"))}</div>
            </div>
            <select class="set-select set-select-sm" id="set-sel-fontsize" aria-label="${esc(t("set.fontSizeLabel"))}">${sizeOpts}</select>
          </div>
        </div>

        <div class="set-group-head-row">
          <div class="set-group-label">${esc(t(isDark ? "set.secDarkTheme" : "set.secLightTheme"))}</div>
          ${isCustomColors ? `<button type="button" class="set-text-link" id="set-btn-reset-colors">${esc(t("set.resetColors"))}</button>` : ""}
        </div>
        <div class="set-card">
          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${esc(t("set.presetLabel"))}</div>
            </div>
            <select class="set-select" id="set-sel-preset" aria-label="${esc(t("set.presetLabel"))}">${presetOptions}</select>
          </div>

          ${buildColorRowHtml("bg", t("set.bgLabel"), pal.bg)}
          ${buildColorRowHtml("fg", t("set.fgLabel"), pal.fg)}
          ${buildColorRowHtml("accent", t("set.accentLabel"), pal.accent)}
          ${buildColorRowHtml("linkColor", t("set.linkColorLabel"), pal.linkColor || (isDark ? "#6A9FCB" : "#2B6CB0"))}

          <div class="set-preview-wrap">
            <button type="button" class="set-preview-toggle" id="set-btn-preview">
              <span>${esc(t("set.codePreview"))}</span>
              <span class="set-chev">${previewOpen ? "⌄" : "›"}</span>
            </button>
            ${previewOpen ? `
            <div class="set-preview-stage msg-body">
              <p style="margin:0 0 8px;">${curLang === "ru" ? "Обновлены параметры" : "Updated settings in"} <button type="button" class="md-file-pill" tabindex="-1"><span class="md-file-ico"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" style="color:#c7b16b;"><path d="M8 3H7a2 2 0 0 0-2 2v5a2 2 0 0 1-2 2 2 2 0 0 1 2 2v5a2 2 0 0 0 2 2h1"/><path d="M16 3h1a2 2 0 0 1 2 2v5a2 2 0 0 0 2 2 2 2 0 0 0-2 2v5a2 2 0 0 1-2 2h-1"/></svg></span><span>app_version.json</span></button> ${curLang === "ru" ? "с резервом" : "with reserve"} <code>768 ${window.PolyI18n ? window.PolyI18n.unitMib() : "MiB"}</code>.</p>
              <pre style="margin:0; padding:8px 10px; border-radius:8px; background:var(--code-bg); border:1px solid var(--border); font-family:var(--font-mono); font-size:12px;"><code><span class="tok-kw">def</span> <span class="tok-key">apply_theme</span>(mode: <span class="tok-str">"${eff}"</span>):
    <span class="tok-kw">return</span> {<span class="tok-str">"accent"</span>: <span class="tok-str">"${pal.accent}"</span>, <span class="tok-str">"vram_mib"</span>: <span class="tok-num">768</span>}</code></pre>
            </div>` : ""}
          </div>
        </div>

        <div class="set-footer-links">
          <button type="button" class="set-text-link" id="set-btn-advanced">${esc(t("set.advancedLink"))} ›</button>
        </div>
      </div>`;

  function buildUpdatesSectionHtml() {
    const upd = window.PolyUpdaterUI ? window.PolyUpdaterUI.getState() : {
      status: "idle",
      current_version: "1.1.0",
      engine_version: "",
      runtime_version: "",
      latest_version: "",
      kind: "",
      size_bytes: 0,
      downloaded_bytes: 0,
      progress_pct: 0,
      release_notes: "",
      release_url: "https://github.com/AssassinRuss/PolyStudio/releases",
      error: "",
      auto_check: true,
      auto_download_app_zip: true,
      is_dev_repo: false,
    };
    const fmtB = (n) => (window.PolyUpdaterUI && typeof window.PolyUpdaterUI.fmtBytes === "function")
      ? window.PolyUpdaterUI.fmtBytes(n)
      : `${n || 0} B`;

    const st = upd.status || "idle";
    const curVer = upd.current_version || "1.1.0";
    const latestVer = upd.latest_version || "";
    const sizeStr = fmtB(upd.size_bytes);
    const pct = Math.max(0, Math.min(100, Number(upd.progress_pct) || 0));

    let bannerCls = "";
    let statusTitle = t("upd.statusIdle");
    let statusSub = `v${curVer}`;

    if (st === "checking") {
      statusTitle = t("upd.statusChecking");
      statusSub = `v${curVer}`;
    } else if (st === "up_to_date") {
      statusTitle = t("upd.statusUpToDate");
      statusSub = `PolyStudio v${curVer}`;
    } else if (st === "available") {
      bannerCls = "is-ready";
      statusTitle = `PolyStudio v${latestVer}`;
      if (upd.kind === "app_zip") {
        statusSub = t("upd.statusAvailableApp", { ver: latestVer, size: sizeStr });
      } else if (upd.kind === "setup_exe") {
        statusSub = t("upd.statusAvailableSetup", { ver: latestVer, size: sizeStr });
      } else {
        statusSub = t("upd.statusAvailableManual", { ver: latestVer });
      }
    } else if (st === "downloading") {
      bannerCls = "is-ready";
      statusTitle = `PolyStudio v${latestVer}`;
      statusSub = t("upd.statusDownloading", {
        ver: latestVer,
        pct,
        got: fmtB(upd.downloaded_bytes),
        total: sizeStr,
      });
    } else if (st === "ready") {
      bannerCls = "is-ready";
      statusTitle = `PolyStudio v${latestVer}`;
      statusSub = t("upd.statusReady", { ver: latestVer });
    } else if (st === "applying") {
      bannerCls = "is-ready";
      statusTitle = `PolyStudio v${latestVer}`;
      statusSub = t("upd.statusApplying");
    } else if (st === "error") {
      bannerCls = "is-error";
      statusTitle = t("upd.statusError", { err: upd.error || "error" });
      statusSub = `PolyStudio v${curVer}`;
    }

    let actionBtns = "";
    if (st === "ready") {
      actionBtns += `<button type="button" class="upd-btn-pill-blue" id="set-upd-apply"${upd.is_dev_repo ? " disabled" : ""}>${esc(t("upd.btnRestart"))} →</button>`;
    } else if (st === "available" && upd.kind && upd.kind !== "manual") {
      const dlLbl = upd.kind === "setup_exe"
        ? t("upd.btnDownloadSetup", { size: sizeStr })
        : t("upd.btnDownload", { ver: latestVer });
      actionBtns += `<button type="button" class="upd-btn-pill-blue" id="set-upd-download">${esc(dlLbl)}</button>`;
    }
    actionBtns += `<button type="button" class="btn btn-ghost btn-sm" id="set-upd-check"${(st === "checking" || st === "downloading" || st === "applying") ? " disabled" : ""}>${esc(st === "checking" ? t("upd.btnChecking") : t("upd.btnCheck"))}</button>`;
    if (upd.release_url && /^https:\/\/github\.com\//i.test(String(upd.release_url).trim())) {
      actionBtns += `<a class="btn btn-ghost btn-sm" href="${esc(upd.release_url)}" target="_blank" rel="noopener" style="text-decoration:none;">${esc(t("upd.btnOpenRelease"))}</a>`;
    }

    const notesHtml = upd.release_notes
      ? ((hostApi && typeof hostApi.renderMarkdown === "function")
          ? hostApi.renderMarkdown(upd.release_notes)
          : `<pre style="white-space:pre-wrap;margin:0;font-family:inherit;">${esc(upd.release_notes)}</pre>`)
      : "";

    const engRtText = [
      upd.engine_version ? `strata-poly ${upd.engine_version}` : "",
      upd.runtime_version ? `Python ${upd.runtime_version}` : "",
    ].filter(Boolean).join(" · ") || "—";

    return `
      <header class="set-content-head">
        <div>
          <h2 id="set-modal-heading">${esc(t("upd.heading"))}</h2>
          <div class="set-content-sub">${esc(t("upd.subtitle"))}</div>
        </div>
        <button type="button" class="ag-icon-btn" id="set-btn-close" title="${esc(t("dlg.close"))}" aria-label="${esc(t("dlg.close"))}">✕</button>
      </header>

      <div class="set-scroll">
        <div class="upd-status-banner ${bannerCls}">
          <div class="upd-status-text" style="flex:1;">
            <div class="upd-status-title">${esc(statusTitle)}</div>
            <div class="upd-status-sub">${esc(statusSub)}</div>
            ${st === "downloading" ? `<div class="upd-progress-track"><div class="upd-progress-fill" style="width:${pct}%;"></div></div>` : ""}
          </div>
          <div class="upd-actions-row">${actionBtns}</div>
        </div>

        ${upd.is_dev_repo ? `<div class="upd-dev-notice">${esc(t("upd.devRepoNotice"))}</div>` : ""}

        <div class="set-group-label">${esc(t("upd.secStatus"))}</div>
        <div class="set-card">
          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${esc(t("upd.appVersion"))}</div>
            </div>
            <span class="upd-mono-pill">v${esc(curVer)}</span>
          </div>
          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${esc(t("upd.engineRuntime"))}</div>
            </div>
            <span class="upd-mono-pill">${esc(engRtText)}</span>
          </div>
        </div>

        <div class="set-group-label">${esc(t("upd.secPrefs"))}</div>
        <div class="set-card">
          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${esc(t("upd.autoCheckLabel"))}</div>
              <div class="set-row-desc">${esc(t("upd.autoCheckDesc"))}</div>
            </div>
            <div class="set-seg" role="group">
              <button type="button" class="set-seg-btn${upd.auto_check ? " active" : ""}" data-upd-pref="auto_check" data-upd-val="1">${esc(t("upd.on"))}</button>
              <button type="button" class="set-seg-btn${!upd.auto_check ? " active" : ""}" data-upd-pref="auto_check" data-upd-val="0">${esc(t("upd.off"))}</button>
            </div>
          </div>
          <div class="set-row">
            <div class="set-row-info">
              <div class="set-row-title">${esc(t("upd.autoDlLabel"))}</div>
              <div class="set-row-desc">${esc(t("upd.autoDlDesc"))}</div>
            </div>
            <div class="set-seg" role="group">
              <button type="button" class="set-seg-btn${upd.auto_download_app_zip ? " active" : ""}" data-upd-pref="auto_download_app_zip" data-upd-val="1">${esc(t("upd.on"))}</button>
              <button type="button" class="set-seg-btn${!upd.auto_download_app_zip ? " active" : ""}" data-upd-pref="auto_download_app_zip" data-upd-val="0">${esc(t("upd.off"))}</button>
            </div>
          </div>
        </div>

        ${notesHtml && latestVer ? `
          <div class="set-group-label">${esc(t("upd.secNotes", { ver: latestVer }))}</div>
          <div class="upd-notes-box msg-body">${notesHtml}</div>
        ` : ""}
      </div>`;
  }

    root.innerHTML = `
      <div class="set-modal-shell" role="dialog" aria-modal="true" aria-labelledby="set-modal-heading">
        <aside class="set-nav">
          <div class="set-nav-head">${esc(t("set.title"))}</div>
          <button type="button" class="set-nav-item${activeSection === "appearance" ? " active" : ""}" data-set-section="appearance">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 3v18"/><path d="M12 8l6.5 4L12 16"/></svg>
            <span>${esc(t("set.navAppearance"))}</span>
          </button>
          <button type="button" class="set-nav-item${activeSection === "customizations" ? " active" : ""}" data-set-section="customizations">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>
            <span>${esc(t("set.navCustomizations"))}</span>
          </button>
          <button type="button" class="set-nav-item${activeSection === "engine" ? " active" : ""}" data-set-section="engine">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>
            <span>${esc(t("set.advancedLink"))}</span>
          </button>
          <button type="button" class="set-nav-item${activeSection === "updates" ? " active" : ""}" data-set-section="updates" id="set-nav-updates">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg>
            <span>${esc(t("set.navUpdates"))}</span>
            ${(window.PolyUpdaterUI && window.PolyUpdaterUI.hasBadge()) ? `<span class="set-nav-dot" aria-hidden="true"></span>` : ""}
          </button>
          <div class="set-nav-spacer"></div>
          <button type="button" class="set-nav-shortcut" id="set-nav-yourpc">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>
            <span>${esc(t("set.navYourPcShortcut"))}</span>
          </button>
        </aside>

        <main class="set-content">
          ${activeSection === "engine"
            ? buildEngineSectionHtml()
            : activeSection === "customizations"
              ? buildCustomizationsSectionHtml()
              : activeSection === "updates"
                ? buildUpdatesSectionHtml()
                : appearanceHtml}
        </main>
      </div>`;

    bindEvents(root);
    const sc = root.querySelector(".set-scroll");
    if (sc && !opts.resetScroll) {
      sc.scrollTop = prevScroll;
      if (opts.scrollPreviewIntoView) {
        const pv = root.querySelector(".set-preview-wrap");
        if (pv) pv.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
    }
  }

  function bindEvents(root) {
    root.onclick = (e) => {
      if (e.target === root) close();
    };
    const btnClose = document.getElementById("set-btn-close");
    if (btnClose) btnClose.addEventListener("click", close);

    const goYourPc = () => {
      close();
      if (hostApi && typeof hostApi.switchSection === "function") hostApi.switchSection("monitor");
    };
    const b1 = document.getElementById("set-btn-goto-yourpc");
    const b2 = document.getElementById("set-nav-yourpc");
    if (b1) b1.addEventListener("click", goYourPc);
    if (b2) b2.addEventListener("click", goYourPc);

    root.querySelectorAll("[data-set-section]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const sec = btn.dataset.setSection;
        if (!sec || sec === activeSection) return;
        if (custEditor && !closeCustInlineEditor()) return;
        activeSection = sec;
        custCreateKind = null;
        custCreateErr = "";
        custEditor = null;
        if (sec === "engine") fetchEngineConfig();
        else if (sec === "customizations") fetchCustomizations();
        else if (sec === "updates") {
          renderModal();
          if (window.PolyUpdaterUI) window.PolyUpdaterUI.refresh({ silent: true });
        } else renderModal();
      });
    });

    // Inline .md editor inside Settings -> Customizations
    const btnEdBack = document.getElementById("set-cust-ed-back");
    if (btnEdBack) btnEdBack.addEventListener("click", () => closeCustInlineEditor());
    const btnEdEdit = document.getElementById("set-cust-ed-edit");
    if (btnEdEdit) {
      btnEdEdit.addEventListener("click", () => {
        if (!custEditor) return;
        custEditor.editing = true;
        renderModal();
        const ta = document.getElementById("cust-ed-ta");
        if (ta) ta.focus();
      });
    }
    const preEd = document.getElementById("cust-ed-pre");
    if (preEd) {
      preEd.addEventListener("dblclick", () => {
        if (!custEditor || custEditor.editing) return;
        custEditor.editing = true;
        renderModal();
        const ta = document.getElementById("cust-ed-ta");
        if (ta) ta.focus();
      });
    }
    const btnEdCancel = document.getElementById("set-cust-ed-cancel");
    if (btnEdCancel) {
      btnEdCancel.addEventListener("click", () => {
        if (!custEditor) return;
        custEditor.content = custEditor.origContent;
        custEditor.editing = false;
        renderModal();
      });
    }
    const btnEdSave = document.getElementById("set-cust-ed-save");
    if (btnEdSave) btnEdSave.addEventListener("click", () => saveCustInlineEditor());
    const btnEdPane = document.getElementById("set-cust-ed-pane");
    if (btnEdPane) {
      btnEdPane.addEventListener("click", () => {
        if (!custEditor) return;
        const fp = custEditor.path;
        custEditor = null;
        close();
        if (hostApi && typeof hostApi.openFileInEditor === "function") hostApi.openFileInEditor(fp);
      });
    }
    root.querySelectorAll("[data-cust-ed-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!custEditor) return;
        custEditor.viewMode = btn.dataset.custEdMode === "preview" ? "preview" : "source";
        renderModal();
      });
    });
    const edTa = document.getElementById("cust-ed-ta");
    if (edTa) {
      edTa.addEventListener("input", () => {
        if (!custEditor) return;
        custEditor.content = edTa.value;
        const stEl = document.getElementById("cust-ed-status");
        if (stEl) {
          const isRu = !(window.PolyI18n && window.PolyI18n.getLang() === "en");
          const dirty = custEditor.content !== custEditor.origContent;
          stEl.textContent = dirty
            ? (isRu ? "Есть несохранённые изменения · Ctrl+S" : "Unsaved changes · Ctrl+S")
            : (isRu ? "Режим редактирования · Ctrl+S для сохранения" : "Editing · Ctrl+S to save");
        }
      });
      edTa.addEventListener("keydown", (ke) => {
        if ((ke.ctrlKey || ke.metaKey) && ke.key.toLowerCase() === "s") {
          ke.preventDefault();
          saveCustInlineEditor();
        } else if (ke.key === "Tab") {
          ke.preventDefault();
          const s = edTa.selectionStart;
          const e = edTa.selectionEnd;
          edTa.value = edTa.value.slice(0, s) + "  " + edTa.value.slice(e);
          edTa.selectionStart = edTa.selectionEnd = s + 2;
          if (custEditor) custEditor.content = edTa.value;
        }
      });
    }

    // Customizations tab event handlers
    const btnCustReload = document.getElementById("set-cust-reload");
    if (btnCustReload) btnCustReload.addEventListener("click", () => fetchCustomizations());

    root.querySelectorAll("[data-cust-expand]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const k = btn.dataset.custExpand;
        if (k && Object.prototype.hasOwnProperty.call(custExpanded, k)) {
          custExpanded[k] = !custExpanded[k];
          renderModal();
        }
      });
    });

    root.querySelectorAll("[data-cust-view]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const fp = btn.dataset.custView;
        const title = btn.dataset.custTitle || "";
        if (fp) openCustInlineEditor(fp, title, { startEditing: false });
      });
    });

    root.querySelectorAll("[data-cust-open-pane]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const fp = btn.dataset.custOpenPane;
        if (!fp) return;
        close();
        if (hostApi && typeof hostApi.openFileInEditor === "function") {
          hostApi.openFileInEditor(fp);
        }
      });
    });

    root.querySelectorAll("[data-cust-toggle]").forEach((inp) => {
      inp.addEventListener("change", async () => {
        const kind = inp.dataset.custToggle;
        const name = inp.dataset.custName;
        const enabled = !!inp.checked;
        const ctx = _getCustContext();
        try {
          const r = await fetch("/local-customizations/toggle", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ kind, name, enabled, project_path: ctx.projectPath || "", chat_dir: ctx.chatDir || "" }),
          });
          if (!r.ok) throw new Error("HTTP " + r.status);
          if (hostApi && typeof hostApi.onCustomizationsChanged === "function") {
            hostApi.onCustomizationsChanged();
          }
          fetchCustomizations();
        } catch (err) {
          inp.checked = !enabled;
          if (hostApi && hostApi.toast) hostApi.toast(String(err.message || err), "err");
        }
      });
    });

    root.querySelectorAll("[data-cust-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const kind = btn.dataset.custDel;
        const path = btn.dataset.custPath;
        if (!path) return;
        const isRu = !(window.PolyI18n && window.PolyI18n.getLang() === "en");
        if (!window.confirm(isRu ? `Удалить файл?\n${path}` : `Delete file?\n${path}`)) return;
        const ctx = _getCustContext();
        try {
          const r = await fetch("/local-customizations/delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ kind, path, project_path: ctx.projectPath || "", chat_dir: ctx.chatDir || "" }),
          });
          const j = await r.json().catch(() => ({}));
          if (!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status));
          if (hostApi && typeof hostApi.onCustomizationsChanged === "function") {
            hostApi.onCustomizationsChanged();
          }
          fetchCustomizations();
        } catch (err) {
          if (hostApi && hostApi.toast) hostApi.toast(String(err.message || err), "err");
        }
      });
    });

    root.querySelectorAll("[data-cust-start-create]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const k = btn.dataset.custStartCreate;
        custCreateKind = custCreateKind === k ? null : k;
        custCreateErr = "";
        renderModal();
        const inp = document.getElementById("cust-new-name");
        if (inp) inp.focus();
      });
    });

    const btnCreateCancel = document.getElementById("cust-create-cancel");
    if (btnCreateCancel) {
      btnCreateCancel.addEventListener("click", () => {
        custCreateKind = null;
        custCreateErr = "";
        renderModal();
      });
    }

    const btnCreateSubmit = document.getElementById("cust-create-submit");
    if (btnCreateSubmit) {
      const nameEl = document.getElementById("cust-new-name");
      const errEl = document.getElementById("cust-create-err");
      const showNameErr = (msg) => {
        custCreateErr = msg || "";
        if (nameEl) nameEl.classList.toggle("cust-input-invalid", !!custCreateErr);
        if (errEl) {
          errEl.textContent = custCreateErr;
          errEl.hidden = !custCreateErr;
        }
      };
      if (nameEl) {
        nameEl.addEventListener("input", () => {
          const val = nameEl.value.trim();
          if (!val || isValidLatinName(val)) showNameErr("");
          else showNameErr(t("cust.latinOnlyErr"));
        });
      }
      const doCreate = async () => {
        const kind = btnCreateSubmit.dataset.createKind;
        const descEl = document.getElementById("cust-new-desc");
        const name = (nameEl && nameEl.value || "").trim();
        const description = (descEl && descEl.value || "").trim();
        if (!name || !isValidLatinName(name)) {
          showNameErr(t("cust.latinOnlyErr"));
          if (nameEl) nameEl.focus();
          return;
        }
        const ctx = _getCustContext();
        try {
          const r = await fetch("/local-customizations/create", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ kind, name, description, project_path: ctx.projectPath || "", chat_dir: ctx.chatDir || "" }),
          });
          const j = await r.json().catch(() => ({}));
          if (!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status));
          custCreateKind = null;
          custCreateErr = "";
          if (hostApi && typeof hostApi.onCustomizationsChanged === "function") {
            hostApi.onCustomizationsChanged();
          }
          if (j.path) {
            const title = (kind === "global_skill" || kind === "project_skill" || kind === "chat_skill") ? `${j.name || name} / SKILL.md` : (j.name || name);
            fetchCustomizations({ keepEditor: true });
            openCustInlineEditor(j.path, title, { startEditing: true });
          } else {
            fetchCustomizations();
          }
        } catch (err) {
          showNameErr(String(err.message || err));
          if (hostApi && hostApi.toast) hostApi.toast(String(err.message || err), "err");
        }
      };
      btnCreateSubmit.addEventListener("click", doCreate);
      if (nameEl) nameEl.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); doCreate(); } });
    }

    const btnAdv = document.getElementById("set-btn-advanced");
    if (btnAdv) {
      btnAdv.addEventListener("click", () => {
        activeSection = "engine";
        fetchEngineConfig();
      });
    }

    const btnCfgReload = document.getElementById("set-cfg-reload");
    if (btnCfgReload) btnCfgReload.addEventListener("click", fetchEngineConfig);
    const btnCfgSave = document.getElementById("set-cfg-save");
    if (btnCfgSave) btnCfgSave.addEventListener("click", () => saveEngineConfig(false));
    const btnCfgSaveRestart = document.getElementById("set-cfg-save-restart");
    if (btnCfgSaveRestart) btnCfgSaveRestart.addEventListener("click", () => saveEngineConfig(true));

    root.querySelectorAll("[data-lang]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (window.PolyI18n) window.PolyI18n.setLang(btn.dataset.lang);
      });
    });

    root.querySelectorAll("[data-steps]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.stepsMode = btn.dataset.steps;
        saveState();
        applyTheme();
        if (hostApi && typeof hostApi.onStepsModeChanged === "function") {
          hostApi.onStepsModeChanged(state.stepsMode);
        }
        renderModal();
      });
    });

    const asSel = root.querySelector("#set-access-scope-select");
    if (asSel) {
      asSel.addEventListener("change", () => {
        const v = String(asSel.value || "desktop");
        if (["chat", "project", "desktop"].includes(v)) {
          state.defaultAccessScope = v;
          saveState();
          if (hostApi && typeof hostApi.onDefaultAccessModeChanged === "function") {
            hostApi.onDefaultAccessModeChanged(state.defaultAccessMode, v);
          }
        }
      });
    }

    const amSel = root.querySelector("#set-access-mode-select");
    if (amSel) {
      amSel.addEventListener("change", () => {
        const v = String(amSel.value || "ask");
        if (["read-only-deny", "read-only-ask", "ask", "turbo"].includes(v)) {
          state.defaultAccessMode = v;
          saveState();
          if (hostApi && typeof hostApi.onDefaultAccessModeChanged === "function") {
            hostApi.onDefaultAccessModeChanged(v, state.defaultAccessScope);
          }
        }
      });
    }

    root.querySelectorAll("[data-theme]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.theme = btn.dataset.theme;
        saveState();
        applyTheme();
        renderModal();
      });
    });

    root.querySelectorAll("[data-contrast]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.contrast = btn.dataset.contrast;
        saveState();
        applyTheme();
        renderModal();
      });
    });

    const selFont = document.getElementById("set-sel-font");
    if (selFont) {
      selFont.addEventListener("change", () => {
        state.font = selFont.value;
        saveState();
        applyTheme();
      });
    }

    const selSize = document.getElementById("set-sel-fontsize");
    if (selSize) {
      selSize.addEventListener("change", () => {
        state.fontSize = Number(selSize.value) || 14;
        saveState();
        applyTheme();
      });
    }

    const selPreset = document.getElementById("set-sel-preset");
    if (selPreset) {
      selPreset.addEventListener("change", () => {
        const eff = getEffectiveMode();
        const presets = eff === "dark" ? DARK_PRESETS : LIGHT_PRESETS;
        const p = presets[selPreset.value];
        if (!p) return;
        state[eff] = { preset: selPreset.value, bg: p.bg, fg: p.fg, accent: p.accent, linkColor: p.linkColor };
        saveState();
        applyTheme();
        renderModal();
      });
    }

    root.querySelectorAll("[data-color-key]").forEach((inp) => {
      inp.addEventListener("input", () => {
        const eff = getEffectiveMode();
        const key = inp.dataset.colorKey;
        const hex = inp.value.toUpperCase();
        state[eff][key] = hex;
        state[eff].preset = "custom";
        const hexEl = root.querySelector(`[data-hex-key="${key}"]`);
        if (hexEl) hexEl.value = hex;
        if (inp.parentElement) inp.parentElement.style.background = hex;
        saveState();
        applyTheme();
      });
      inp.addEventListener("change", () => renderModal());
    });

    root.querySelectorAll("[data-hex-key]").forEach((inp) => {
      const commit = () => {
        const eff = getEffectiveMode();
        const key = inp.dataset.hexKey;
        const norm = normalizeHex(inp.value, state[eff][key]);
        state[eff][key] = norm;
        state[eff].preset = "custom";
        saveState();
        applyTheme();
        renderModal();
      };
      inp.addEventListener("blur", commit);
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); commit(); }
      });
    });

    const btnReset = document.getElementById("set-btn-reset-colors");
    if (btnReset) {
      btnReset.addEventListener("click", () => {
        const eff = getEffectiveMode();
        const defId = eff === "dark" ? "polystrata_dark" : "polystrata_daylight";
        const p = (eff === "dark" ? DARK_PRESETS : LIGHT_PRESETS)[defId];
        state[eff] = { preset: defId, bg: p.bg, fg: p.fg, accent: p.accent, linkColor: p.linkColor };
        saveState();
        applyTheme();
        renderModal();
      });
    }

    const btnPrev = document.getElementById("set-btn-preview");
    if (btnPrev) {
      btnPrev.addEventListener("click", () => {
        previewOpen = !previewOpen;
        renderModal({ scrollPreviewIntoView: previewOpen });
      });
    }

    // Settings -> Updates handlers
    const btnUpdCheck = document.getElementById("set-upd-check");
    if (btnUpdCheck) {
      btnUpdCheck.addEventListener("click", () => {
        if (window.PolyUpdaterUI) window.PolyUpdaterUI.checkNow({ showToast: true });
      });
    }
    const btnUpdDl = document.getElementById("set-upd-download");
    if (btnUpdDl) {
      btnUpdDl.addEventListener("click", () => {
        if (window.PolyUpdaterUI) window.PolyUpdaterUI.downloadNow();
      });
    }
    const btnUpdApply = document.getElementById("set-upd-apply");
    if (btnUpdApply) {
      btnUpdApply.addEventListener("click", () => {
        if (window.PolyUpdaterUI) window.PolyUpdaterUI.applyNow();
      });
    }
    root.querySelectorAll("[data-upd-pref]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.dataset.updPref;
        const val = btn.dataset.updVal === "1";
        if (key && window.PolyUpdaterUI) {
          window.PolyUpdaterUI.setPrefs({ [key]: val });
        }
      });
    });
  }

  function open(section = "appearance") {
    activeSection = section === "engine"
      ? "engine"
      : (section === "customizations"
          ? "customizations"
          : (section === "updates" ? "updates" : "appearance"));
    custCreateKind = null;
    custCreateErr = "";
    custEditor = null;
    isOpen = true;
    if (activeSection === "engine") fetchEngineConfig();
    else if (activeSection === "customizations") fetchCustomizations();
    else if (activeSection === "updates") {
      renderModal();
      if (window.PolyUpdaterUI) window.PolyUpdaterUI.refresh({ silent: true });
    } else renderModal();
  }

  function close() {
    if (custEditor) {
      const ta = document.getElementById("cust-ed-ta");
      const curVal = ta ? ta.value : custEditor.content;
      if (custEditor.editing && curVal !== custEditor.origContent) {
        if (!window.confirm(t("cust.unsavedConfirm"))) return;
      }
      custEditor = null;
    }
    isOpen = false;
    renderModal();
  }

  function toggleQuickTheme() {
    const target = getEffectiveMode() === "dark" ? "light" : "dark";
    state.theme = target;
    saveState();
    applyTheme();
    if (isOpen) renderModal();
  }

  function init(api) {
    hostApi = api || {};
    applyTheme();

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && isOpen) {
        if (activeSection === "customizations" && custEditor) {
          if (custEditor.editing) {
            const ta = document.getElementById("cust-ed-ta");
            const curVal = ta ? ta.value : custEditor.content;
            if (curVal !== custEditor.origContent && !window.confirm(t("cust.unsavedConfirm"))) return;
            custEditor.content = custEditor.origContent;
            custEditor.editing = false;
            renderModal();
            return;
          }
          closeCustInlineEditor();
          return;
        }
        close();
      }
    });
    mqDark.addEventListener("change", () => {
      if (state.theme === "system") {
        applyTheme();
        if (isOpen) renderModal();
      }
    });
    if (window.PolyI18n) {
      window.PolyI18n.onChange(() => {
        if (isOpen) renderModal();
      });
    }
    if (window.PolyUpdaterUI && typeof window.PolyUpdaterUI.onChange === "function") {
      window.PolyUpdaterUI.onChange(() => {
        if (!isOpen) return;
        if (activeSection === "updates") {
          renderModal();
        } else {
          const navBtn = document.getElementById("set-nav-updates");
          if (navBtn) {
            const hasDot = !!navBtn.querySelector(".set-nav-dot");
            const wantDot = window.PolyUpdaterUI.hasBadge();
            if (wantDot && !hasDot) {
              const dot = document.createElement("span");
              dot.className = "set-nav-dot";
              dot.setAttribute("aria-hidden", "true");
              navBtn.appendChild(dot);
            } else if (!wantDot && hasDot) {
              navBtn.querySelector(".set-nav-dot").remove();
            }
          }
        }
      });
    }
  }

  window.PolySettingsUI = {
    init,
    open,
    close,
    toggleQuickTheme,
    applyTheme,
    getState: () => state,
    getStepsMode: () => state.stepsMode,
    getDefaultAccessScope: () => state.defaultAccessScope || "desktop",
    getDefaultAccessMode: () => state.defaultAccessMode || "ask",
  };

  // Apply immediately on script load to eliminate flash of wrong theme/font
  applyTheme();
})();
