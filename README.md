# PolyStudio

English | [Русский](README.ru.md)

**PolyStudio** is a local agentic environment for Windows 10/11 built to run Qwen4-35B-A3B on a regular PC with an NVIDIA GPU (6 GB+ VRAM) and 16 GB+ RAM, based on the [PolyStrata](https://github.com/simplexai-labs/PolyStrata) engine.

## Benchmarks

Benchmarks below were run with `IQ3_XXS` from [ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF), `Qwen4-35B-A3B-ngram-Q8_0` from SSD, and `mmproj-Qwen4-35B-A3B-BF16` on CPU. PolyStudio is not tied to these specific builds and works with any `Qwen4-35B-A3B` GGUF quantization.

| Hardware | CUDA / KV | Prefill | Generation |
|---|---|---|---|
| Desktop: RTX 3060 12 GB + 16 GB DDR4 (dual-channel, display on dGPU, SATA SSD) | CUDA 13 / `nvfp4` | 400–650 tok/s | **up to 105 tok/s** |
| Laptop: RTX 5050 Laptop 8 GB + 16 GB DDR5 (single-channel, display on iGPU, NVMe SSD) | CUDA 13 / `nvfp4` | 550–900 tok/s | **up to 98 tok/s** |
| Desktop: GTX 1070 8 GB + 16 GB DDR4 (dual-channel, display on dGPU, SATA SSD) | CUDA 12 / `q8_0` | 90–122 tok/s | **up to 30 tok/s** |

Notes:
- On 16–24+ GB GPUs, the main weights (depending on quantization) fit completely in VRAM without RAM spillover, leaving only the N-gram table on disk.
- GTX 10-series (Pascal) cards lack Tensor Cores, so prefill is much slower, though warm generation still reaches up to 30 tok/s.

## Features

- **Native Windows app (`PolyStudio.exe`):** Edge WebView2 window with GPU rendering disabled (0 MB VRAM) and lazy startup — the app opens immediately and loads the model into VRAM on your first message or via **Load model**. Includes a right-side pane for files, diffs, background tasks, and PowerShell, a native Windows Save-As dialog, built-in updates (`Restart to Update →`), light/dark themes, and English/Russian UI.
- **`YourPC` configurator and multi-build models:** Scans your hardware on first launch and calculates VRAM reserve, KV cache, and context length directly from GGUF headers. You can save multiple `Qwen4-35B-A3B` builds (different quants or fine-tunes) with their own settings and switch between them right from the top bar, even mid-conversation.
- **Tools, Vision, and Lazy MCP:** Built-in tool groups toggle per chat without reloading the GPU. The agent works with local files, runs PowerShell or `cmd`, reads screenshots, images, and documents via Vision (snapshots stay viewable and downloadable offline), and connects external MCP servers with on-demand schemas (`mcp_get_schema` / `mcp_call`) so large toolsets barely touch the prompt budget.
- **2-axis access control:** Working scope (`Chat`, `Project`, `Desktop`) and confirmation mode (`Read-Only (Deny)`, `Read-Only (Ask)`, `Ask`, `Turbo`) are independent and switch on the fly without resetting the KV cache. Critical Windows directories and dangerous commands stay blocked in every mode.
- **Chat workflow, rules, and skills:** Slash commands `/compact`, `/plan`, `/grill-me`, and rule/skill creation from chat. Supports global, project, and per-chat rules along with loadable skills. You can quote selected text into the reply box, leave comments on files open in the right pane, and roll back to any earlier message while optionally reverting file edits on disk.
- **Context compaction and reasoning levels:** Long conversations are automatically summarized while keeping recent turns and the KV cache intact so the model retains context. Reasoning depth switches between `off`, `low`, `high`, and `xhigh`, with live per-phase token counters for thinking, tool calls, and replies.

## System Requirements

| Component | Minimum | Recommended |
|---|---|---|
| OS | Windows 10 x64 (with Edge WebView2 Runtime) | Windows 11 x64 |
| GPU | NVIDIA GTX 10-series, 6 GB+ VRAM | NVIDIA RTX 30/40/50 series, 8 GB+ VRAM |
| NVIDIA Driver | >= 528 (GTX 10-series), >= 580 (GTX 16 / RTX 20–50) | Current Game Ready or Studio Driver |
| RAM | 16 GB | 32 GB dual-channel DDR4/DDR5 |

Limitations: Windows x64 and NVIDIA GPUs (GTX 10-series and newer) only. Maxwell (GTX 900), Kepler (GTX 700/600), AMD, and Intel GPUs are not supported.

## Installation

### Windows Installer

1. Download `PolyStudio-Setup.exe` from the **Releases** page of this repository.
2. Run the installer. If Windows SmartScreen warns about an unsigned binary, click *More info -> Run anyway*.
3. The installer detects your NVIDIA GPU and picks CUDA 13 (GTX 16 / RTX 20–50) or CUDA 12 (GTX 10-series).
4. Download any compatible `Qwen4-35B-A3B` GGUF weights (for example [ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF) or another build on [Hugging Face](https://huggingface.co/models?search=Qwen4-35B-A3B+GGUF) — weights are not bundled with the installer) and launch **PolyStudio**. The first-run wizard scans your PC and asks for your model folder.
5. Starting from **v1.1.0**, PolyStudio checks GitHub Releases automatically, verifies downloads by SHA-256, and offers one-click updates in the sidebar.

### Running from Source

See [Running and Building from Source](docs/polystudio/en/installation.md#5-running-and-building-from-source).

## Documentation

| Topic | Guide |
|---|---|
| Installation, model weights, updates, source setup | [installation.md](docs/polystudio/en/installation.md) |
| `YourPC` configurator, VRAM, RAM, context, and GPU tuning | [hardware-and-yourpc.md](docs/polystudio/en/hardware-and-yourpc.md) |
| 2-axis access control and command safety | [access-control.md](docs/polystudio/en/access-control.md) |
| Slash commands, rules, skills, quotes, file comments, rollback | [commands-rules-skills.md](docs/polystudio/en/commands-rules-skills.md) |
| Built-in tools and MCP | [tools-and-mcp.md](docs/polystudio/en/tools-and-mcp.md) |
| Context compaction, KV cache, architecture, troubleshooting | [context-and-troubleshooting.md](docs/polystudio/en/context-and-troubleshooting.md) |

Upstream PolyStrata engine docs are in `docs/` (see [docs/README.md](docs/README.md)).

## Repository Layout

```text
chat_ui/          Desktop client, modular server/, config/, updater, UI assets, tools, and access policy
terminal/serve/   Local API server, Lazy MCP hub, streaming parser, and context compaction
engine/           PolyStrata C++/CUDA inference engine source
installer/        Native PolyStudio.exe launcher, staging script, and Inno Setup script
docs/polystudio/  PolyStudio documentation (EN / RU)
```

## License and Credits

- **PolyStudio** (combined distribution, all PolyStudio files, and modifications in `terminal/serve/server.py`, `terminal/serve/mcp.py`, and `terminal/serve/frontend.py`) — **GNU AGPLv3**, see [LICENSE](LICENSE) and [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md). Copyright (c) 2026 Akim Khokhlov.
- **PolyStrata engine base** (`engine/` and `terminal/`) — **MIT License**, see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md). Upstream: [simplexai-labs/PolyStrata](https://github.com/simplexai-labs/PolyStrata).
