# AGENTS.md — PolyStudio

**PolyStudio** is a local Windows 10/11 agentic environment for large MoE LLMs (currently `Qwen4-35B-A3B`), built on top of the [PolyStrata](https://github.com/simplexai-labs/PolyStrata) inference engine.

## Repository Layout

- `chat_ui/` — Desktop WebView2 app (`polystrata_app.py`), local HTTP/SSE proxy (`chat_server.py`), frontend (`index.html`, `assets/`), 16 built-in agent tools (`builtin_tools.py`, `workspace_fs_mcp.py`, `coding_shell_mcp.py`, `websearch_mcp.py`, `doc_vision.py`), 2-axis access policy (`access_policy.py`), `YourPC` configurator (`pc_config.py`, `hw_analyzer.py`), rules/skills manager (`customizations.py`), and modular prompts (`prompts/`).
- `terminal/serve/` — Local OpenAI/Anthropic inference API server (`server.py`), MCP hub (`mcp.py`), and automatic context compaction (`compactor.py`).
- `engine/` — PolyStrata C++/CUDA inference engine source (including CUDA 12 Pascal compatibility patches in `engine/src/poly/`).
- `installer/` — Win32 C++ launcher (`launcher.cpp`, `launcher.rc`), staging pipeline (`stage_installer.py`), and Inno Setup 6 installer script (`polystudio.iss`).
- `docs/polystudio/` — User documentation in English (`en/`) and Russian (`ru/`). Upstream PolyStrata engine docs live in `docs/`.

## Working Guidelines

- **Portability first:** Never hardcode user-specific paths, usernames, GPU models, or GGUF filenames. Hardware tuning belongs in `chat_ui/pc_config.py` and `chat_ui/hw_analyzer.py`.
- **Bilingual UI (EN / RU):** Keep `chat_ui/assets/i18n.js` symmetric between `en` and `ru`, and provide English fallbacks (`*_en`) for backend error/status strings surfaced to the UI.
- **Security invariants:** Never weaken hard OS guardrails (`suicide` blocks in `chat_ui/access_policy.py`) or expose local servers beyond `127.0.0.1` by default.
- **Verification before committing:**
  - Run `python -m py_compile` on modified Python modules.
  - Run `node --check` on modified JS files (and inline `<script>` blocks in `chat_ui/index.html`).
  - Confirm `git status` contains no runtime artifacts (`chats/`, `packs/`, `*.log`, `*.tmp`, `terminal/strata-qwen4-*.json`).
- **Licensing:** PolyStudio components, docs, and modifications in `terminal/serve/server.py` and `terminal/serve/mcp.py` are **GNU AGPLv3** (Copyright (c) 2026 Akim Khokhlov). Preserve original **MIT** notices on unmodified upstream PolyStrata files (see `THIRD_PARTY_LICENSES.md`).
