# Slash Commands, Rules, Skills, Quotes, and Rollback

English | [Русский](../ru/commands-rules-skills.md) | [Back to README](../../../README.md)

## 1. Slash Commands (`/command`)

Type `/` in the chat input box to open the command menu. Activate a command by selecting it with **`Tab`**, **`Enter`**, or a mouse click — it is inserted into the composer as a command chip.

> Typing `/plan` followed by a space sends it as ordinary text without triggering the command, so mentioning slash commands in conversation never fires them by accident.

### Built-In Commands

| Command | Availability | Behavior |
|---|---|---|
| `/compact` | Any chat | Immediately compacts conversation history while preserving recent turns and the KV cache |
| `/plan` | Any chat | Temporarily switches the agent to `Read-Only` to inspect the task and write a `.md` plan in the chat's `plans/` folder |
| `/grill-me` | Any chat | Runs a structured requirements interview: the agent asks clarifying questions one by one via interactive multiple-choice cards |
| `/makeglobalrule` | Any chat | Creates a persistent global rule (`chats/rules/<name>.md`) active in every chat |
| `/makeprojectrule` | Project chats only | Creates a rule for the active project (`<project>/.polystudio/rules/<name>.md`) |
| `/makechatrule` | Any chat | Creates a rule scoped strictly to the current chat (`<chat_dir>/rules/<name>.md`) |
| `/makeglobalskill` | Any chat | Creates a global skill (`chats/skills/<name>/SKILL.md`) |
| `/makeprojectskill` | Project chats only | Creates a project skill (`<project>/.polystudio/skills/<name>/SKILL.md`) |
| `/makechatskill` | Any chat | Creates a skill scoped strictly to the current chat (`<chat_dir>/skills/<name>/SKILL.md`) |
| `/<skill_name>` | Where skill is active | Explicitly invokes any active global, project, or chat skill |

`/makeprojectrule` and `/makeprojectskill` are automatically hidden in chats that have no project assigned.

### Rule & Skill Creation Flow (`draft -> confirm`)

When you run any `/make*` command:
1. If the chat history does not yet make the rule or skill clear, the agent asks for details first.
2. The agent writes a draft file with a `_draft` suffix (for example `code_style_draft.md`) — drafts are never loaded into the system prompt automatically.
3. You can discuss and revise the draft over as many turns as you like.
4. Only after your explicit confirmation does the agent drop `_draft` from the filename, activating the rule or skill.

## 2. Rules and Skills

All rules, skills, and base prompt modules are managed in **Settings -> Customizations**, which includes a built-in Markdown editor, a Source / Preview toggle, and `Ctrl+S` saving.

### Three Rule Tiers

1. **Global rules** (`chats/rules/*.md`) — apply to every conversation in PolyStudio and are preserved across updates.
2. **Project rules** — apply to conversations attached to a project folder:
   - `<project>/.polystudio/rules/*.md` (legacy `<project>/.polystrata/rules/*.md` files are also picked up automatically) — enabled by default, each with its own toggle;
   - `<project>/AGENTS.md` and `<project>/GEMINI.md` — discovered automatically, but **disabled by default** (opt-in via checkbox) so instructions from third-party repositories are never injected silently.
3. **Chat rules** (`<chat_dir>/rules/*.md`) — apply only inside that single conversation (including chats without a project).

Rule and skill filenames accept Latin letters, digits, `-`, and `_` only.

### Skills (`SKILL.md`)

Unlike rules, skills load on demand:
- Only a compact index (name, path to `SKILL.md`, and the one-line description from YAML frontmatter) is placed in the system prompt.
- When a task matches the description (or you invoke `/<skill_name>`), the agent reads the full `SKILL.md` with `read_file`.
- Skills live in `chats/skills/<name>/SKILL.md` (global), `<project>/.polystudio/skills/<name>/SKILL.md` (project), and `<chat_dir>/skills/<name>/SKILL.md` (chat).

### System Prompt Assembly Order

The system prompt is always assembled in a fixed static-to-dynamic order:
1. Agent role (`Coding` or optional `Blender 3D` profile).
2. Instructions for enabled built-in tool groups.
3. Base operating guidelines (`core.md`).
4. Active global and project rules.
5. Compact index of global and project skills.
6. Current date (`YYYY-MM-DD`, without hours or minutes) and workspace paths.
7. Chat-only rules, chat-only skill index, and optional per-chat extra instructions.

Keeping chat-specific rules and skills at the very end allows other conversations to fully reuse the shared prefix in the KV cache.

## 3. Quoting Text (`Ctrl+L`)

Select any snippet in an assistant reply or your own message and press **`Ctrl+L`** (or click **Quote** in the selection popup). The quote chip is inserted right at your cursor position in the input box, making it easy to respond to several specific points in one turn.

## 4. Inline Comments on Files in the Side Pane

Open any text file, Markdown preview, or diff in the right side pane:
1. Select the target text or line range with your mouse and click the floating **Comment** button (or press **`C`**).
2. Write your comment and save — it appears as a chip above the chat composer linked to the line range (such as `L42–L48`).
3. When you send the message, PolyStudio passes the file path, line numbers, selected text, and your comment to the model.
4. Once the agent updates the file on disk, the open tab in the side pane refreshes automatically.

## 5. Rolling Back Messages and File Edits

Every past message offers an **Undo** button:
- Clicking it opens **Confirm Undo**, listing every file the agent modified after that message along with a **Revert file changes** checkbox.
- With the box checked, PolyStudio restores modified files from snapshots (and removes files created after the rollback point) while truncating the chat history.
- Unchecking the box rolls back only the conversation history and leaves files on disk untouched.
