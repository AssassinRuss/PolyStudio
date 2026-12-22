# Two-Axis Access Control (Scope × Mode)

English | [Русский](../ru/access-control.md) | [Back to README](../../../README.md)

PolyStudio separates agent permissions into two independent axes: **where** the agent is allowed to work (**Scope**) and **what** it may do without asking (**Mode**).

The switcher sits in the chat composer (for example, `Desktop · Ask` or `Project · Turbo`). You can change the combination on the fly — even while an approval card is open — without resetting the KV cache.

## 1. Axis 1 — Working Scope

| Scope | Perimeter | When to Use |
|---|---|---|
| **Chat** | Current conversation folder (`scratch/`, `uploads/`, `plans/`, `rules/`, `skills/`) | One-off scripts, inspecting attached files, or experiments isolated from the rest of your disk |
| **Project** | Active project folder + current conversation folder | Everyday work on a specific codebase (disabled in chats without an assigned project) |
| **Desktop** | Entire user filesystem (excluding critical Windows system directories) | System tasks, environment setup, or working across multiple repositories at once |

> If you paste a quoted folder path from Windows Explorer when adding a project, PolyStudio strips the surrounding quotes automatically so the `Project` perimeter resolves cleanly.

**Perimeter rule:** any attempt to cross outside the active scope (`Chat` or `Project`) — reading outside files, editing them, running a command with an outside working directory, or previewing an outside HTML file — triggers an **Ask** approval card in `Read-Only (Ask)`, `Ask`, and `Turbo`, and is immediately rejected (**Deny**) in `Read-Only (Deny)`.

**Read exceptions:**
- Global rules, skills, and base prompt directories (`chats/rules/`, `chats/skills/`, `chat_ui/prompts/`) are always readable by the agent regardless of scope.
- Read-only program probe commands (`Test-Path`, `Get-Command`, `where`, `dir`, `Get-ChildItem`, `Get-Item`) targeting standard Windows install directories (`Program Files`, `Program Files (x86)`, `%LOCALAPPDATA%\Programs`, `ProgramData\chocolatey\bin`) are allowed without prompting in `Chat` and `Project` scopes so the agent can check whether tools like Blender or FFmpeg are installed. Any write to those directories remains `dangerous`.

## 2. Axis 2 — Action Mode

The table below applies **inside the active scope** (leaving the scope always escalates under the perimeter rule above):

| Mode | Read, Search, Screenshots | File Write & Edit | Safe Read Commands | Grey / Mutating Commands | Web Search, Fetch, HTTP GET | Downloads & HTTP POST | External MCP |
|---|---|---|---|---|---|---|---|
| **Read-Only (Deny)** | Auto | Deny | Auto | Deny | Auto | Deny | Read: Auto; other: Deny |
| **Read-Only (Ask)** | Auto | Deny | Auto | Grey: Ask; Mutating: Deny | Auto | Deny | Read: Auto; Mutating: Deny; other: Ask |
| **Ask** *(default)* | Auto | Ask | Auto | Ask | Auto | Ask | Read: Auto; other: Ask |
| **Turbo** | Auto | Auto | Auto | Auto *(dangerous in Chat/Project: Ask)* | Auto | Download: Auto; POST in Chat/Project: Ask, in Desktop: Auto | Read: Auto; other in Chat/Project: Ask, in Desktop: Auto |

Additional rules:
- **Default combination:** `Desktop · Ask` (configurable in **Settings -> Appearance**). Each conversation remembers its own selected pair.
- **`verify_code`:** denied in `Read-Only (Deny)`, prompts with Ask in `Read-Only (Ask)` and `Ask`, runs automatically inside scope in `Turbo`.
- **Secret files** (`.env`, private keys such as `id_rsa`/`*.pem`/`*.key`): blocked even for reading in `Read-Only (Deny)`, and require Ask in every mode except `Desktop · Turbo`.
- **`mcp_get_schema`:** inspecting the schema of a connected MCP server is treated as read-only and runs automatically; actual execution via `mcp_call` is checked against the rules for the target tool.

## 3. Shell Command Classification

Every `run_command` call is parsed by the PowerShell / CMD analyzer (unwrapping pipelines `|`, command chains `;`, nested PowerShell invocations, and output redirections `>`, `>>`):

1. **Read-only (`read_only`):** `Get-ChildItem`, `dir`, `ls`, `Get-Content`, `Select-String`, `git status`, `git diff`, `git log`, `nvidia-smi`, `where`, `python --version`, and similar non-modifying commands.
2. **Grey (`grey`):** `python -c ...`, non-writing network calls like `curl`/`iwr`, and commands outside the read-only allowlist (such as `pytest`, `cmake`, `cargo`). Prompt for Ask in `Read-Only (Ask)` and blocked in `Read-Only (Deny)`.
3. **Mutating (`mutating`):** `Set-Content`, `Out-File`, `Copy-Item`, `Move-Item`, `New-Item`, `Remove-Item`, `git commit`, `pip install`, running scripts (`python script.py`, `node script.js`, `npm run`), and output redirection `>` / `>>`.
4. **Dangerous / protected (`dangerous`):**
   - writing to protected paths (`.git`, `.env`, key files, PolyStudio's own application files, other conversations, `AppData\Roaming`, `Program Files`);
   - killing external processes (the agent may still terminate its own hung child processes in the current chat);
   - system administration and destructive Git commands (`reg`, `sc`, `netsh`, `schtasks`, `icacls`, `Invoke-Expression`, `-EncodedCommand`, `git push --force`, `git reset --hard`, `git clean -f`).
   Always requires Ask in `Chat · Turbo` and `Project · Turbo`; allowed in `Desktop · Turbo` (except the hard OS guardrails below).
5. **Hard OS block (`suicide`):** blocked in all 12 combinations, including `Desktop · Turbo`:
   - writing or deleting in `C:\Windows\System32`, `SysWOW64`, `Boot`, `WinSxS`, `servicing`, drive roots (`C:\`), plus `System Volume Information`, `Recovery`, `$Recycle.Bin`, and `EFI` for file tools;
   - killing critical Windows system processes (`csrss`, `lsass`, `wininit`, `smss`, `winlogon`, `services`, `ntoskrnl`);
   - running `format`, `diskpart`, `cipher /w`, modifying the bootloader (`bcdedit /set`, `/delete`), deleting shadow copies (`vssadmin delete shadows`), or shutting down / restarting the PC (`shutdown`, `Restart-Computer`).

## 4. Approval Cards (Ask)

When an action requires confirmation, an inline card appears in the chat showing the reason, target path or command, and three actions:

- **Allow once** — approves only this single tool call.
- **Allow in this chat** — grants a temporary session allowance for that folder or command category for the rest of this chat. Narrowing the scope or tightening the mode (such as switching to `Read-Only`) automatically invalidates prior session grants.
- **Deny** — returns `User denied tool call` to the model so it recognizes the rejection and takes another approach.

If you switch the scope or mode in the composer while an approval card is waiting (for example, changing `Ask` to `Turbo`), PolyStudio immediately re-evaluates the pending call and continues without needing another click.

## 5. Slash-Command Exceptions

- **`/plan`:** temporarily switches the mode to `Read-Only (Ask)` (or keeps `Read-Only (Deny)` if already active) while still allowing the agent to write the `.md` plan file inside the current chat's `plans/` folder. The original mode is restored after the reply finishes.
- **`/makeglobalrule`, `/makeprojectrule`, `/makechatrule`, `/makeglobalskill`, `/makeprojectskill`, `/makechatskill`:** even in `Read-Only` modes, the agent is allowed (via Ask confirmation) to create a draft (`*_draft.md`) and rename the finalized file strictly inside the target rules or skills directory.
