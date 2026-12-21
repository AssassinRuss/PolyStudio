# Security Policy

## Reporting a Vulnerability

Please report security vulnerabilities privately through GitHub Security Advisories:
https://github.com/AssassinRuss/PolyStudio/security/advisories/new

Include reproduction steps, affected component or tool, PolyStudio version, and impact. For non-sensitive hardening ideas, open a public issue at https://github.com/AssassinRuss/PolyStudio/issues.

Security fixes target the latest release.

## Security Model

- **Local-only by default:** The local UI proxy (`127.0.0.1:8081`) and inference server (`127.0.0.1:8080`) bind to loopback only and are not exposed to the network unless explicitly configured.
- **2-axis access control (`Scope × Mode`):** File reads/writes, shell commands, web requests, and external MCP calls are governed by `chat_ui/access_policy.py`. Critical Windows system directories, destructive commands, and critical OS processes stay blocked in every mode, including `Desktop · Turbo`.
- **Untrusted project rules:** `AGENTS.md` and `GEMINI.md` files inside opened project folders are discovered automatically but stay **disabled by default** (opt-in) to prevent silent prompt injection from third-party repositories.
- **External MCP servers:** Only servers explicitly configured by the user are started; they run under the current Windows user account.
- **Installer integrity:** Every release publishes `SHA256SUMS.txt` alongside `PolyStudio-Setup.exe`.

For full access control details, see [docs/polystudio/en/access-control.md](docs/polystudio/en/access-control.md).
