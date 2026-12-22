# Context Compaction, KV Cache, Architecture, and Troubleshooting

English | [Русский](../ru/context-and-troubleshooting.md) | [Back to README](../../../README.md)

## 1. Automatic Context Compaction

In long agentic sessions, source files and terminal logs fill the context window quickly. Instead of simply dropping older turns, PolyStudio includes built-in context compaction that preserves task continuity while avoiding expensive re-prefills:

- **Compaction threshold** is calculated automatically from the active context window and thinking token budget so the model always has room to finish its reply without truncation.
- **Compaction policies** (selectable in the chat settings popover):
  - `Auto (max)` — compacts as late as safely possible right before the context limit;
  - `Balanced (80%)` — compacts when the window reaches 80% full;
  - `Save VRAM (65%)` — compacts earlier so the KV cache does not push experts out of VRAM on 6–8 GB cards;
  - `Custom` — user-defined threshold in tokens (starting from `16,384` in steps of `1,024`).
- **Manual trigger:** `/compact` summarizes history on demand at any point.
- **KV cache and recent-turn preservation:** summarization runs under the same system prompt and tool definitions, reusing 95–99% of the existing KV cache. Recent turns and the active reasoning chain carry over verbatim. If a single large tool result spikes the prompt over the limit, fallback compaction passes step in so the session does not error out.
- **Full archive on disk:** every conversation is logged in parallel to `chats/<model>/<chat_id>/transcript.jsonl` (compact log) and `transcript_full.jsonl` (unabridged log), allowing the model to look up archived details when needed.

## 2. Reasoning Levels, Live Phase Counter, and KV Cache

`Qwen4-35B-A3B` reasoning depth switches from the chat composer across four levels:
- **`off`** — no reasoning, fast direct response;
- **`low`** — brief reasoning;
- **`high`** — primary working mode for coding and analysis;
- **`xhigh`** — maximum reasoning depth for tough debugging and architecture design.

During generation, the live activity pill at the bottom of the chat counts tokens independently for each phase — thinking, each tool call, and the final answer — while the top-bar context badge tracks the full prompt + generated total.

### When the KV Cache Is Reused vs. Re-Prefilled

- **Within a chat and across agentic tool loops:** 95–99.9% of context is reused — only the newly added message or tool output tokens are processed.
- **Switching access scope or mode (`Ask` / `Turbo` / `Read-Only`):** does not invalidate the cache.
- **Switching between chats using the same `effort`:** the shared system prompt (~1,500 text tokens, or ~4,700–4,800 tokens including all 16 built-in tool schemas) is served from the shared prefix cache. Connected external MCP servers use Lazy MCP (`mcp_get_schema` / `mcp_call`) and add only ~260 tokens instead of thousands.
- **When the prefix is re-prefilled from scratch:**
  1. The very first request after loading or restarting the engine.
  2. Changing the reasoning level (`off` / `low` / `high` / `xhigh`) mid-conversation.
  3. Switching to another saved build (quant or fine-tune) or switching engine profiles (`Coding` / `Blender 3D`).
  4. Toggling tool groups, external MCP servers, or editing global/project rules.

## 3. Architecture Overview

```text
PolyStudio.exe (native Windows launcher)
  -> Edge WebView2 desktop window (0 MB VRAM, single-instance guard)
       -> local web UI & proxy (chat_ui/server/, 127.0.0.1:8081, chats, projects, auto-updater)
       -> hardware & model configurator (chat_ui/config/, GGUF header parsing, VRAM & KV sizing)
       -> modular frontend (chat_ui/assets/app/, pane/, css/)
            -> local inference API server (terminal/serve/, 127.0.0.1:8080, tool loop, Lazy MCP, compaction)
                 -> strata-poly.exe (PolyStrata C++/CUDA engine)
                 -> strata-vision.exe (CPU / GPU Vision)
```

## 4. Troubleshooting

### Top bar shows "Not loaded" after launch
This is expected starting in v1.1.0: PolyStudio opens at 0 MB VRAM and leaves the GPU idle until needed. Send a message in chat or click **Load model** in the top-right corner.

### Windows SmartScreen warns when running `PolyStudio-Setup.exe`
The installer is not signed with a commercial certificate. See [installation.md](installation.md#1-installing-with-polystudio-setupexe) for checksum verification and launch steps.

### In-app update button is disabled with a `.git` notice
When PolyStudio runs directly from a local git clone, auto-apply is intentionally disabled so source edits are not overwritten. Update that checkout with `git pull`.

### Engine fails to start or exits immediately
1. Check the last 20 lines of `terminal/strata-qwen4-coding.log` (or `terminal/strata-qwen4-blender3d.log` for Blender 3D mode).
2. Confirm your NVIDIA driver version and selected CUDA branch in [hardware-and-yourpc.md](hardware-and-yourpc.md#3-supported-gpu-families-and-cuda-branches).
3. Open `YourPC` and verify that the active Qwen4 build's files (main GGUF and N-gram PLE table) have not been moved and pass header validation.

### Slow first-message prefill on GTX 10-series (Pascal)
GTX 10 cards have no Tensor Cores, so the initial prefill of the system prompt and tool schemas (~4,700–4,800 tokens) takes noticeably longer than on RTX cards.
- Avoid toggling `high <-> xhigh` unnecessarily inside the same chat, since changing reasoning depth forces a full prefix re-prefill.
- Subsequent turns reuse the cache, cutting the pause to a few seconds while warm generation reaches up to 30 tok/s.

### Low generation speed (< 5–8 tok/s) on an RTX card
1. Check **YourPC** to make sure the model weights and N-gram table are not sitting on a mechanical HDD — move them to an NVMe or SATA SSD.
2. Close games, 3D editors, or heavy browser tabs sharing the same GPU, or increase the VRAM reserve in `YourPC`.
3. On a laptop, make sure AC power is plugged in and you are not on a low-wattage battery/silent GPU power profile.

### Window does not open on Windows 10
Install **Microsoft Edge WebView2 Runtime** (Evergreen Standalone Installer x64) from Microsoft.

### Port 8080 or 8081 is already in use
- The UI port (`8081`) auto-selects a free local port if `8081` is taken.
- If engine port `8080` is occupied, stop the conflicting local service or launch PolyStudio on another port:
  ```powershell
  .\PolyStudio.exe --port 8085
  ```
  (or `.\terminal\python\python.exe .\chat_ui\polystrata_app.py --port 8085`).

### What to include in a GitHub bug report
Check that the files contain no secrets or personal data before uploading, then attach:
1. `terminal/strata-qwen4-coding.log` (or `terminal/strata-qwen4-blender3d.log`);
2. `chat_ui/webchat.log` (and `chat_ui/updater.log` for update issues);
3. `chats/hw_snapshot.json` and the active `terminal/strata-qwen4-*.json`.
