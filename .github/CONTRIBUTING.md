# Contributing to PolyStudio

Thanks for helping improve PolyStudio.

## Reporting Bugs

Before opening an issue, check [Troubleshooting](../docs/polystudio/en/context-and-troubleshooting.md) ([Русский](../docs/polystudio/ru/context-and-troubleshooting.md)) and existing [issues](https://github.com/AssassinRuss/PolyStudio/issues).

When filing a bug report, include:
- Windows version, GPU model and VRAM, NVIDIA driver version, RAM size/channels, and GGUF quantization.
- Clear steps to reproduce, expected behavior, and observed behavior.
- Relevant logs with personal data and secrets removed:
  - `terminal/strata-qwen4-coding.log` (or `terminal/strata-qwen4-blender3d.log`)
  - `chat_ui/webchat.log`
  - `chats/hw_snapshot.json` and active `terminal/strata-qwen4-*.json`

## Pull Requests

- Keep each PR focused on one bug fix or feature.
- Test your changes locally before opening a PR:
  - Python syntax: `python -m py_compile <modified files>`
  - JS syntax: `node --check <modified files>`
  - Verify both English and Russian UI when adding or changing UI strings (`chat_ui/assets/i18n.js`).
- Never commit local runtime files (`chats/`, `packs/`, `.venv/`, `*.log`, `terminal/strata-qwen4-*.json`, or model weights).
- See [Running and Building from Source](../docs/polystudio/en/installation.md#5-running-and-building-from-source) for local setup.

## Licensing

PolyStudio is licensed under **GNU AGPLv3** (see [LICENSE](../LICENSE) and [THIRD_PARTY_LICENSES.md](../THIRD_PARTY_LICENSES.md)). Contributions to PolyStudio components are accepted under GNU AGPLv3; upstream engine fixes may also be submitted directly to [simplexai-labs/PolyStrata](https://github.com/simplexai-labs/PolyStrata).
