# YourPC Configurator and Hardware Tuning

English | [Русский](../ru/hardware-and-yourpc.md) | [Back to README](../../../README.md)

The **YourPC** tab in the left sidebar scans your PC, manages saved `Qwen4-35B-A3B` builds, and lets you manually adjust the VRAM reserve, context window length, KV cache format, and model paths. Working defaults are applied automatically, and every parameter can be overridden to fit your workload.

## 1. Lazy Startup and Multiple Model Builds

### On-Demand Model Loading (0 MB VRAM at Startup)

PolyStudio no longer fills VRAM the moment you open the window. Right after launch the app uses 0 MB VRAM, so you can read old conversations, view Vision snapshots, edit rules, or adjust hardware settings without touching the GPU. The active build loads automatically when you send a message or click **Load model** in the top bar, and you can release VRAM anytime with **Unload**.

### Multiple `Qwen4-35B-A3B` Builds

Inside `YourPC`, you can save multiple `Qwen4-35B-A3B` builds — for example a fast `IQ3_XXS`, a higher-precision `Q4_K_M`, and an uncensored fine-tune:

- Each saved build stores its own GGUF file paths, KV cache format, VRAM reserve, and context length.
- You can switch between saved builds directly from the top bar, including **mid-conversation**.
- New chats default to whichever build you selected last time in a new chat.
- If a model file is moved or deleted on disk, PolyStudio flags the broken paths so you can relink or remove that entry. At least one valid build is required to run inference.

## 2. What YourPC Scans

On first launch and whenever you click **Rescan PC**, PolyStudio collects system details and caches them in `chats/hw_snapshot.json`:

- **NVIDIA GPU:** model name, architecture family, nominal and usable VRAM, Windows DXGI process budget, PCIe link width/gen, and driver version.
- **Display routing:** detects whether your monitors are driven by integrated graphics (iGPU) or the discrete NVIDIA GPU (dGPU). A lightweight check also runs on every startup in case a laptop is plugged into an external monitor wired directly to the dGPU.
- **RAM:** total capacity, memory type (`DDR4` / `DDR5` / `LPDDR5`), speed, and channel count (`1ch` / `2ch`), which directly govern cold-expert streaming speed.
- **CPU:** physical core count, thread count, and `AVX2` support.
- **Storage:** drive type (NVMe SSD / SATA SSD / HDD) for both the installation directory and the actual GGUF paths. A warning is shown if model weights or the N-gram table are stored on an HDD.

If you move the PolyStudio folder to another machine or upgrade your hardware, the system fingerprint automatically flags that a rescan is recommended.

## 3. Supported GPU Families and CUDA Branches

| GPU Family | CUDA Branch | Min Driver | Default KV Cache |
|---|---|---|---|
| RTX 50-series (Blackwell) | CUDA 13 | >= 580 | `nvfp4` (or `q8_0` with large VRAM headroom on 24–32 GB) |
| RTX 40-series (Ada Lovelace) | CUDA 13 | >= 580 | `nvfp4` (or `q8_0` with large VRAM headroom on 24–32 GB) |
| RTX 30-series (Ampere) | CUDA 13 | >= 580 | `nvfp4` (or `q8_0` with large VRAM headroom on 24–32 GB) |
| RTX 20-series (Turing) | CUDA 13 | >= 580 | `q8_0` |
| GTX 16-series (Turing) | CUDA 13 | >= 580 | `q8_0` |
| GTX 10-series (Pascal) | CUDA 12 | >= 528 (>= 576 rec.) | `q8_0` |

Notes:
- KV cache selection lives inside **Model Configuration** and is stored per build. Exact bytes per token are calculated from the attention geometry in the GGUF header.
- **`nvfp4`** is supported by the engine only on RTX 30 and newer (Ampere, `SM 8.0+`). On 24–32 GB cards where the entire model and KV cache fit in VRAM with generous headroom, the auto-configurator picks `q8_0`.
- **`q8_0`** works on every supported card, including GTX 10, GTX 16, and RTX 20.
- **`fp16`** is available for manual selection, at nearly double the VRAM cost of `q8_0`.
- `q4_0` KV cache is intentionally disabled for Qwen4 due to noticeable quality degradation on long contexts.
- GTX 16-series cards (like GTX 10) lack hardware Tensor Cores, but their Turing architecture (`sm_75`) runs on the CUDA 13 branch.
- Next-layer prefetch (`--stage-next`) is enabled on CUDA 13 cards only when effective usable VRAM is >= 8 GB and more than 1 GB of experts spill into RAM.

## 4. Display on iGPU vs. Display on Discrete GPU

How your displays are wired directly changes how much VRAM is safely available under Windows 10/11:

- **Hybrid graphics (displays on Intel/AMD iGPU):** the Windows desktop, browsers, and the PolyStudio window stay on the iGPU, leaving nearly all discrete NVIDIA VRAM free for CUDA. In this mode PolyStudio safely uses physical VRAM budgeting (`--vram-physical`), fitting noticeably more hot experts into VRAM than the conservative Windows DXGI budget allows.
- **Display connected to the discrete GPU (desktop PC or external monitor on dGPU):** Windows WDDM reserves part of VRAM for the desktop and open windows. Physical mode is disabled automatically, and the reserve is sized against the real DXGI budget to prevent VRAM from spilling into system RAM.

## 5. Manual VRAM Reserve and Context Length Controls

Inside `YourPC`, VRAM reserve and context length can be tuned separately per engine profile (`Coding` and `Blender 3D`) and per saved build:

### VRAM Reserve
The dropdown calculates the exact impact for your chosen model quantization:
- how many routed experts (count and percentage) fit in VRAM;
- how many spill into RAM and whether any remainder must be read from SSD;
- the expected speed zone (`Full model in VRAM`, `Optimal – high speed`, `Extra headroom – moderate slowdown`, `Max VRAM reserve – heavy slowdown`).

If you run games, 3D editors, or heavy browser windows on the same GPU alongside PolyStudio, raise the reserve by 1–2 steps. On 16+ GB GPUs, an additional VRAM fill cap (`50%` / `70%` / `80%`) is also available.

### Context Window Length (`--max-context`)
- Range: **65,536** to **1,048,576** tokens in steps of 1,024 (quick presets: `64K`, `128K`, `256K`, `512K`, `1M`).
- Automatic sizing uses the GGUF header's KV bytes/token and the VRAM pool above the dense model core, keeping full KV within a safe share of VRAM (up to ~36% of the pool when experts spill to RAM, or up to 80% of free surplus when the whole model fits in VRAM), capped at `262,144` for auto-defaults.
- When reopening **Model Configuration** for an existing build, you can choose **Keep current** (the default, so manual context edits are preserved) or switch to **Auto**, which shows the exact calculated token limit.
- KV cache pages are allocated dynamically as the conversation grows, gradually evicting cold experts into RAM. A larger limit therefore adds almost no overhead to short or medium chats, while consuming more VRAM as you approach the cap.

## 6. System RAM, CPU Threads, and Vision

- **N-gram PLE table:** required for Qwen4 and always read directly from SSD with a small hot-row cache in RAM and prefetching, so the model remains usable even on 16 GB RAM systems.
- **Cold-expert pool in RAM (`--ram-experts-mib`):**
  - **16 GB RAM:** capped (up to 4,608 MB in Coding mode) with a free-RAM safety floor so Windows does not thrash the pagefile.
  - **24 GB RAM:** up to 12,288 MB (or uncapped `-1` if total cold experts fit below the cap).
  - **32+ GB RAM:** uncapped (`-1`) whenever all cold experts fit after OS headroom; very large quants receive a safe ceiling.
- **CPU threads:** scaled by physical core count and memory channels (single-channel DDR4 up to 6 threads, dual-channel DDR4 / single-channel DDR5 up to 8, dual-channel DDR5 up to 14).
- **Vision (`strata-vision`):** runs on CPU on cards with under 24 GB VRAM (including 16 GB cards; 0 MB VRAM, with automatic unload after encoding on 16 GB RAM systems). On 24+ GB cards (CUDA 13) with enough free VRAM headroom, elastic GPU mode is enabled and occupies VRAM only while encoding an image.
- **Fine tuning:** key engine parameters (sampling, script filter, thinking code-block limit, `effort` position, idle/silence timeouts) can be adjusted directly in **Settings -> Engine Settings**, and all remaining JSON keys can be edited in `terminal/strata-qwen4-*.json`.
