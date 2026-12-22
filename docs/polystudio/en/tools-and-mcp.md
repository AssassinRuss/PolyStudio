# Built-In Tools, Vision, Side Pane, and MCP

English | [Русский](../ru/tools-and-mcp.md) | [Back to README](../../../README.md)

PolyStudio's built-in tools (16 tools across 3 groups) run directly inside the application with no extra background processes. Each group can be toggled on the fly per conversation from the **Tools** button in the composer or in **Tools & MCP** on the left sidebar — no GPU model reload required.

## 1. Files & Visual Compare Group (6 Tools)

- **`read_file`** — reads text files (with `start_line`/`end_line` ranges), images, PDFs, Office documents, ebooks, ZIP archives, and video frames.
- **`list_dir`** — inspects directory trees with file sizes while filtering out common build/cache noise.
- **`grep_search`** — recursive content search (substring or regular expression) with optional filename glob filtering.
- **`write_file`** — creates or overwrites a file, automatically saving a "before" snapshot for diff viewing and rollback.
- **`edit_file`** — replaces a targeted text block without rewriting the whole file.
- **`compare_images`** — stitches two images side by side (`LEFT | RIGHT`) for visual before/after inspection.

Every file edit displays a compact diff badge (`+N -M`) in chat that opens the full diff in the side pane on click. File deletion goes through `run_command` under the active access policy.

## 2. Terminal & Verification Group (4 Tools)

- **`run_command`** — executes commands in **Windows PowerShell 5.1** (default, UTF-8 encoded so Unicode output stays clean) or **`cmd.exe`** (`shell="cmd"`):
  - automatically puts the bundled Python 3.12 and `pip` on `PATH`;
  - filters noisy PowerShell CLIXML progress bars from `stderr` while keeping real errors intact;
  - terminates the entire child process tree on timeout;
  - shows active commands live in the **Background Tasks** tab of the side pane with a stop button.
- **`verify_code`** — fast local syntax check for `.py`, `.js`/`.mjs`, `.html` (including inline `<script>` blocks), `.json`, and `.c`/`.cpp`.
- **`preview_html`** — renders a local HTML file or `localhost` URL in headless Chrome/Edge using CPU SwiftShader (0 MB VRAM), returning a screenshot plus console, JS, and network errors.
- **`capture_screen`** — captures the desktop or a specific Windows window (0 MB VRAM) straight into Vision.

## 3. Web Search & Fetch Group (6 Tools)

The entire group can be turned off with a single toggle when you want a strictly offline chat:

- **`web_search`** — web and news (`topic="news"`) search.
- **`web_fetch`** — downloads a web page, extracts its main text, and lists images found on the page.
- **`web_image_search`** — searches for online images to inspect via Vision.
- **`web_view_image`** — loads an image or PDF directly from a URL, with optional zoomed cropping (`region`).
- **`web_download`** — downloads files over `http(s)` into an allowed directory (150 MB cap, with optional safe `.zip` extraction).
- **`web_api_request`** — sends HTTP requests (`GET`, `HEAD`, `POST`) to external APIs and JSON endpoints.

> While `/grill-me` is active, a temporary **`ask_question`** tool is also enabled so the agent can display interactive multiple-choice question cards.

## 4. Vision and Document Parsing

- **Screenshots and images:** paste directly from the clipboard with **`Ctrl+V`** (independent of keyboard layout) or drag and drop into the chat window.
- **PDFs (including scans, diagrams, and drawings):** text is extracted via `pypdf` while pages render at high resolution via `pypdfium2`. For fine labels, tables, or drawing dimensions, the agent can request a zoomed crop of any page region (`region`).
- **Office documents, ebooks, and archives:** the built-in parser extracts text and forwards embedded images to Vision from `.docx`, `.pptx`, `.xlsx`, `.odt`, `.ods`, `.odp`, `.epub`, `.fb2`, and reads `.zip` contents.
- **Video:** when `ffmpeg` is available on `PATH`, `read_file` extracts up to 4 keyframes for visual inspection.
- **Offline viewing and saving:** Vision snapshots (Blender viewports, `preview_html` captures, screen captures) are served directly from disk, so they remain viewable and downloadable even when the model is unloaded or you switch between `Coding` and `Blender 3D` profiles.
- On GPUs with under 24 GB VRAM (including 16 GB cards), Vision defaults to CPU execution and uses 0 MB of VRAM.

## 5. Side Pane and Native File Saving

The right-hand side pane can be toggled, expanded, and resized. It provides 5 built-in tabs plus dynamic tabs for open files:

- **Overview:** quick links, active background tasks, modified files, attached artifacts, and Vision snapshots.
- **Review:** full diff view for all edits the agent made in the conversation.
- **Files:** chat or project directory tree, plus viewers for code, Markdown, images, `.docx`, and PDFs with inline line commenting.
- **Terminal:** interactive user PowerShell terminal (persists working directory across commands, with bundled Python 3.12 on `PATH`).
- **Background Tasks:** live log of agent-launched commands with stop and clear controls.

Downloading any file, image, Vision snapshot, or `.md` chat export opens the standard Windows **Save As** dialog rather than a browser download popup.

## 6. External MCP Servers (Lazy MCP)

In **Tools & MCP**, you can connect any external **stdio** (`uvx`, `npx`, local scripts) or **HTTP** (`https://.../mcp`) MCP server:

- **On-demand schemas (Lazy MCP):** instead of injecting multi-kilobyte JSON schemas for every external server into every prompt, PolyStudio exposes two compact gateway tools — **`mcp_get_schema`** and **`mcp_call`** — along with a short index of connected servers and tool names. Every external tool remains callable: when needed, the agent reads the exact schema directly from memory via `mcp_get_schema` and invokes the tool via `mcp_call`. Even a large toolset like Blender MCP takes ~260 prompt tokens instead of ~9,000.
- **Live argument streaming:** while the model writes an `mcp_call`, nested arguments (such as Blender Python scripts) stream live into the tool card as tokens arrive.
- Enter a name, command or URL, and arguments; servers toggle on/off individually and apply **via hot-reload without restarting the GPU**.
- Environment variables (`env`) and execution limits (`timeout_s`, `max_result_chars`, `max_rounds`) can be edited directly in `terminal/strata-qwen4-*.json`.
- Changing hardware parameters in `YourPC` preserves your custom MCP server list.

**Optional Blender 3D profile:** switching the top-bar profile to **Blender 3D** connects `mcp-for-blender` (port `9877`) when `uvx` is installed, allocates extra VRAM headroom for Blender's viewport, and feeds viewport captures into Vision.
