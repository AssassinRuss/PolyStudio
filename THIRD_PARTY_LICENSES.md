# Licensing Scope and Third-Party Licenses

## 1. PolyStudio — GNU AGPLv3

The PolyStudio repository, modified derivative files, and installer distribution as a whole are licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)** (see the root [LICENSE](LICENSE) file).

Copyright (c) 2026 Akim Khokhlov

GNU AGPLv3 applies to:
- `chat_ui/` — Windows 10/11 desktop app, WebView2 UI, modular local proxy (`server/`), hybrid auto-updater (`updater.py`), chat/project storage, 2-axis access policy, built-in tools, `YourPC` configurator (`config/`), and rules/skills manager.
- `installer/` — Win32 C++ launcher (`PolyStudio.exe`), staging/release-manifest script, and Inno Setup installer script.
- `terminal/serve/compactor.py` — automatic context compaction module.
- `docs/polystudio/`, `README.md`, `README.ru.md`, `app_version.json`, and `start_qwen4_*.bat`.
- PolyStudio modifications and combined derivative versions of `terminal/serve/server.py`, `terminal/serve/mcp.py`, and `terminal/serve/frontend.py`.

## 2. PolyStrata Base — MIT License

PolyStudio is built on top of the **PolyStrata** inference engine. Upstream PolyStrata files in `engine/`, `terminal/`, and `docs/` (excluding `docs/polystudio/` and the PolyStudio files and modifications listed in Section 1) retain their original MIT License and copyright notices:

```text
MIT License

Copyright (c) 2026 Niko1221 and the Strata contributors
Copyright (c) 2026 VecSzn and the PolyStrata contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

Upstream repository: https://github.com/simplexai-labs/PolyStrata

## 3. Bundled Runtime & Third-Party Libraries (Windows Installer)

`PolyStudio-Setup.exe` bundles the following unmodified third-party runtimes and libraries so the application runs without requiring system Python or CUDA Toolkit installation (the lightweight `PolyStudio-App.zip` delta archive contains only PolyStudio application files and no third-party runtimes). Full license metadata (`*.dist-info`) is preserved inside `terminal\python\Lib\site-packages\`.

### Python Runtime & Packages
- **CPython 3.12 (standalone build)** & **`typing_extensions`** — Python Software Foundation License v2 (`PSF-2.0`)
- **`pywebview`**, **`pypdf`**, **`lxml`**, **`psutil`**, **`Jinja2`**, **`MarkupSafe`**, **`numpy`** (BSD-3-Clause / 0BSD / MIT / Zlib / CC0-1.0), **`click`**, **`colorama`**, **`idna`**, **`pycparser`** — BSD-3-Clause
- **`pythonnet`**, **`clr_loader`**, **`bottle`**, **`proxy_tools`**, **`PyYAML`**, **`beautifulsoup4`**, **`soupsieve`**, **`ddgs`**, **`primp`**, **`urllib3`**, **`charset-normalizer`**, **`truststore`**, **`cffi`** (MIT-0), **`pip`**, **`setuptools`** — MIT
- **`Pillow`** — MIT-CMU
- **`requests`** — Apache-2.0
- **`pypdfium2` & PDFium** — Apache-2.0 / BSD-3-Clause
- **`regex`** — Apache-2.0 / CNRI-Python
- **`packaging`** — Apache-2.0 / BSD-2-Clause
- **`certifi`** (MPL-2.0) and **`tqdm`** (MPL-2.0 / MIT) — included unmodified under the Mozilla Public License 2.0. Pursuant to MPL-2.0 Section 3.2, the corresponding upstream source code is publicly available at https://github.com/certifi/python-certifi and https://github.com/tqdm/tqdm.

### Proprietary GPU Runtime & System Components
- **NVIDIA CUDA 12 / CUDA 13 Redistributable Runtime Libraries** (`cudart64_12.dll`, `cublas64_12.dll`, `cublasLt64_12.dll`, `cudart64_13.dll`, `cublas64_13.dll`, `cublasLt64_13.dll`, `nvblas64_13.dll`) — proprietary software owned by NVIDIA Corporation, redistributed unmodified in object-code form under Attachment A of the **NVIDIA Software License Agreement / CUDA Toolkit EULA** (https://docs.nvidia.com/cuda/eula/index.html). These binaries must not be reverse engineered, decompiled, or disassembled. NVIDIA display drivers (`nvcuda.dll`) are **not** bundled and must be installed separately by the user.
- **Microsoft Edge WebView2 Runtime** — system component provided by Microsoft on Windows 10/11 (not bundled).

## 4. Model Weights

PolyStudio does **not** bundle any neural network weights. Users download compatible `Qwen4-35B-A3B` GGUF files separately under their respective upstream model licenses (such as Apache-2.0).
