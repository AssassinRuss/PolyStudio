# Installation, Model Weights, and Updates

English | [Русский](../ru/installation.md) | [Back to README](../../../README.md)

## 1. Installing with PolyStudio-Setup.exe

This is the primary installation method for Windows 10 and Windows 11 (x64). The installer bundles an isolated Python 3.12 runtime with all required packages, both engine builds (`CUDA 13` and `CUDA 12`), and the redistributable NVIDIA CUDA Runtime / cuBLAS libraries — you do not need to install Python or the CUDA Toolkit separately.

### Installation Steps

1. Download `PolyStudio-Setup.exe` from the **Releases** page on GitHub. You can optionally verify the file hash in PowerShell (`Get-FileHash .\PolyStudio-Setup.exe -Algorithm SHA256`) against `SHA256SUMS.txt` from the same release.
2. Run `PolyStudio-Setup.exe`. If Windows SmartScreen warns about an unsigned binary, click **More info -> Run anyway**.
3. Installation runs per-user with no administrator privileges required — by default into `%LOCALAPPDATA%\PolyStudio` (you can pick any writable folder on an SSD, such as `C:\PolyStudio`).
4. On the hardware diagnostic screen, the installer queries `nvidia-smi`, checks your NVIDIA driver version and Microsoft Edge WebView2 Runtime, and selects the matching engine branch:
   - **CUDA 13** — for GTX 16-series and RTX 20 / 30 / 40 / 50 (requires NVIDIA driver >= 580).
   - **CUDA 12** — for GTX 10-series Pascal (requires NVIDIA driver >= 528, >= 576 recommended).
5. Click **Install**, then launch `PolyStudio.exe`.

> On Windows 11, Microsoft Edge WebView2 Runtime is already built in. If the window fails to open on Windows 10, install the WebView2 Runtime (Evergreen Standalone Installer x64) from Microsoft.

## 2. Model Weights (Downloaded Separately)

Model weights are not bundled with the installer. To run **Qwen4-35B-A3B**, place a compatible GGUF set on an SSD (NVMe or SATA):

| # | Role | Requirement | Purpose |
|---|---|---|---|
| 1 | Main model (Shard 1) | Required | Main `Qwen4-35B-A3B` weights and routed experts — **any** compatible GGUF quantization from `IQ2` to `Q8` or fine-tune works |
| 2 | N-gram PLE table (Shard 2) | Required | Per-layer n-gram embeddings for Qwen4 (streamed directly from SSD without loading the full table into RAM) |
| 3 | Vision projector (`mmproj`) | Optional | Vision encoder for screenshots, images, PDF pages, and embedded document illustrations |

Where to get weights: compatible builds are available on [Hugging Face](https://huggingface.co/models?search=Qwen4-35B-A3B+GGUF) (for example [ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF), used for the README benchmarks, or Unsloth builds).

### Quantization Guidelines

PolyStudio inspects the GGUF header of the file you choose and automatically recalculates the expert split across VRAM, RAM, and SSD, along with exact KV cache sizing:

- **6–8 GB VRAM + 16 GB RAM:** compact 2–3 bit quants (`IQ2_S`, `Q2_K_XL`, `IQ3_XXS`) keep a high share of hot experts in VRAM and minimize SSD reads.
- **12 GB VRAM + 16–32 GB RAM:** 3–4 bit quants (`IQ3_XXS`, `IQ3_S`, `IQ4_XS`) work well.
- **16–24+ GB VRAM:** smaller quants fit completely in VRAM, while `Q4_K_M`, `Q5_K_M`, or `Q6_K` offer higher precision headroom.

After downloading, point Step 2 of the wizard to your model folder and click **Select models folder (auto-detect)** — PolyStudio verifies GGUF headers and fills in the paths automatically so files cannot be mixed up or paired with an `mmproj` from a different model. In `YourPC`, you can save multiple `Qwen4-35B-A3B` builds and switch between them directly from the top bar.

## 3. First Launch

The first launch opens a 2-step setup wizard (you can switch the UI language between `RU / EN` right in the wizard header):

1. **Step 1 — PC Configuration:** runs a one-time hardware scan and shows your GPU, usable VRAM, display routing, RAM, CPU, and storage drives. Any setting can be adjusted manually.
2. **Step 2 — Model Configuration:** pick your GGUF folder or set each path manually, optionally adjust the KV cache format or a short display name for the build, then save the configuration.

Once configured, PolyStudio opens immediately at **0 MB VRAM** without loading the model automatically. Send any message in chat or click **Load model** in the top-right corner when you want to load weights onto the GPU.

## 4. Updating PolyStudio

### Built-In Auto-Updater (v1.1.0 and later)

Six seconds after launch and every 4 hours thereafter, PolyStudio quietly checks GitHub Releases for newer versions. All downloads are restricted to official GitHub hosts and verified by SHA-256 before anything is staged or applied.

Two update paths are supported:

- **Fast app update (`PolyStudio-App.zip`):** when the `strata-poly` engine and portable Python runtime have not changed, PolyStudio quietly downloads and SHA-256-verifies the lightweight app archive in the background and shows a blue **Restart to Update →** pill in the left sidebar between the `PolyStudio` header and **+ New Conversation**. Clicking it stops the engine, swaps updated files, removes obsolete managed files, and relaunches PolyStudio automatically.
- **Full update (`PolyStudio-Setup.exe`):** when the C++/CUDA engine or Python runtime changes, PolyStudio notifies you without silently downloading a 1 GB file — you can start the download with live progress and trigger a silent upgrade + relaunch from **Settings -> Updates**.

Auto-check and background download toggles live in **Settings -> Updates**. If PolyStudio is launched directly from a local git clone containing `.git`, in-app apply is intentionally disabled so your source files are never overwritten.

### Manual Update with `PolyStudio-Setup.exe` (including v1.0.0 -> v1.1.0)

Upgrading from v1.0.0 to v1.1.0 requires running the installer once; subsequent releases can use the built-in updater:

1. Download the new `PolyStudio-Setup.exe` and choose **the same folder** where PolyStudio is already installed.
2. The installer compares the versions of all four components (app, Python runtime, engine, CUDA libraries) and unchecks components that are already up to date.
3. User data is preserved across both update methods:
   - the `chats/` folder (conversation history, projects, PC profile, global rules and skills);
   - custom external MCP servers and manual edits in `terminal/strata-qwen4-*.json`.

When updating over an older `PolyStrata Studio` build, the installer replaces the launcher with `PolyStudio.exe` while keeping existing conversations and project rules (legacy `.polystrata/rules` and `.polystrata/skills` folders continue to be discovered automatically).

## 5. Running and Building from Source

1. Install **Python 3.12 (x64)** (using `uv` is the fastest option).
2. Create a virtual environment in `terminal\.venv` and install the engine requirements first, followed by the PolyStudio client packages:
   ```powershell
   uv venv --python 3.12 terminal\.venv
   uv pip install --python terminal\.venv\Scripts\python.exe -r terminal\requirements.txt
   uv pip install --python terminal\.venv\Scripts\python.exe pywebview pypdf pypdfium2 ddgs beautifulsoup4 lxml primp
   ```
3. Place the PolyStrata engine binaries (`strata-poly.exe`, `strata-vision.exe`, `BUILD.json`) in `terminal\engine-poly\` (CUDA 13) and/or `terminal\engine-poly-cuda12\` (CUDA 12), and place the CUDA Runtime DLLs (`cublas64_*.dll`, `cudart64_*.dll`, etc.) in `terminal\cuda13_libs\` or `terminal\cuda12_libs\` (for CUDA 13, installing the `nvidia-cublas` and `nvidia-cuda-runtime` wheels into `.venv` also works).
4. On first config save, PolyStudio automatically extracts the Qwen4 tokenizer from the selected GGUF file and loads the expert profile from `terminal\data\expert-profile-qwen4.txt`.
5. Launch the app:
   ```powershell
   .\start_qwen4_native_app.bat
   ```
   Or directly:
   ```powershell
   .\terminal\.venv\Scripts\python.exe .\chat_ui\polystrata_app.py --port 8080
   ```

### Building Your Own `PolyStudio.exe`, `PolyStudio-App.zip`, and `PolyStudio-Setup.exe`

Prerequisites:
- `g++` and `windres` (for example MSYS2 UCRT64);
- **Inno Setup 6** (`ISCC.exe`);
- standalone CPython 3.12 installed via `uv python install 3.12`;
- engine binaries and DLLs in `terminal\engine-poly\`, `terminal\engine-poly-cuda12\`, `terminal\cuda13_libs\` (or `.venv\Lib\site-packages\nvidia\cu13\bin\x86_64`), and `terminal\cuda12_libs\`.

```powershell
# 1. Build the native PolyStudio.exe launcher
windres installer\launcher.rc -O coff -o $env:TEMP\ps_res.o
g++ -O2 -s -municode -mwindows -static -static-libgcc -static-libstdc++ installer\launcher.cpp $env:TEMP\ps_res.o -o PolyStudio.exe -luser32 -lkernel32

# 2. Build a clean dist\stage\ tree and the delta archive dist\PolyStudio-App.zip
.\terminal\.venv\Scripts\python.exe installer\stage_installer.py

# 3. Compile dist\PolyStudio-Setup.exe
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" installer\polystudio.iss

# 4. Generate dist\release-manifest.json and dist\SHA256SUMS.txt
.\terminal\.venv\Scripts\python.exe installer\stage_installer.py --finalize
```
