# Security Policy

## Local-first security model

The CLI, web dashboard, SQLite FTS5 index and macOS Vision/PDFKit extraction run locally. The dashboard listens on `127.0.0.1`. The core requires no hosted service. Your AI client, file synchronization software and optional external MCP servers can transfer data according to their own settings.

- **Vault files** — Vault operations validate paths against the selected root. Imports can read files you explicitly select outside it. Use private folders for the vault and backups. Anyone with direct filesystem access can read the underlying Markdown.
- **Path imports** — Gateway requires approval of the exact request before reading a file for Inbox or organization sync, including previews. A standalone MCP server denies path imports unless its operator sets `SECOND_BRAIN_IMPORT_DIR`. Use a dedicated folder outside the vault containing only intended files. The grant covers its descendants. Avoid changing files between approval and import. Protected paths, links and non-regular files are rejected. Browser uploads send the selected bytes directly.
- **Dashboard** — Use `open_web(open_browser=true)` or the private terminal link from `work` to start an owner session. The one-time link expires after ten minutes. The browser keeps an HttpOnly session cookie for that server. Reopen through the launcher after a restart. Gateway decisions, edits in a Gateway-bound dashboard, personal observations and personalization require this session. Ordinary local reads and direct dashboard edits remain available to trusted local clients. Keep the OS account, loopback services and browser profile trusted. Processes with filesystem or browser control can exercise the user's permissions.
- **Personal context** — Use `people_read` or the corresponding CLI commands. Personal observations are excluded by default. Request them only when the owner explicitly asks for personal context.
- **Concurrent edits** — Managed writes use locks and revision checks. Review conflicts before saving. Keep a complete backup before updating a vault.

## Environments and external tools

An environment note describes sources and scope. Credentials and connection settings belong in the trusted client or its secret store. The web dashboard prepares a prompt for the owner to review. Copying it can expose a local vault path, record IDs and the text entered in the form to the clipboard and the receiving client.

Use the [environment skill](.agents/skills/brain-environment/SKILL.md) with an approved client configuration. Check the selected project, tool permissions and external data scope before granting access. Client settings, a private tool profile and vault notes are updated separately. A [client configuration rollback](.agents/skills/brain-environment/references/clients.md) covers the selected client file only. Keep the [synthetic lab](lab/analyst/README.md) isolated from working credentials and data.

## Supported versions

Security fixes are applied to the latest release on the `main` branch (`0.2.x`).

## Reporting a vulnerability

If you discover a security issue (for example, path traversal, symlink escape, XSS in the local web dashboard, or privacy leakage of `personal` facts):

1. Please **do not** open a public issue with exploit details.
2. Report it privately using GitHub Security Advisories on [slava8519/silver-system](https://github.com/slava8519/silver-system/security/advisories).
3. Include steps to reproduce, affected file paths or endpoints, and potential impact.

We will acknowledge reports promptly and coordinate a fix before public disclosure.
