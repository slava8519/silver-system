# Security Policy

## Local-first security model

The CLI, web dashboard, SQLite FTS5 index and macOS Vision/PDFKit extraction run locally. The dashboard listens on `127.0.0.1`. The core requires no hosted service. Your AI client, file synchronization software and optional external MCP servers can transfer data according to their own settings.

- **Vault files** — Vault operations validate paths against the selected root. Imports can read files you explicitly select outside it. Use private folders for the vault and backups. Anyone with direct filesystem access can read the underlying Markdown.
- **Path imports** — CLI commands run with the local account’s access. Choose only the intended file for Inbox or organization sync, including previews. Avoid changing it before import. Browser uploads send the selected bytes directly. The legacy standalone MCP server has a separate `SECOND_BRAIN_IMPORT_DIR` setting.
- **Dashboard** — Use the private terminal link from `work` to start an owner session. The one-time link expires after ten minutes. The browser keeps an HttpOnly session cookie for that server. Keep the OS account, loopback services and browser profile trusted. Processes with filesystem or browser control can exercise the user’s permissions.
- **Personal context** — Use `person` or `owner-context`. Personal observations are excluded by default. Request them only when the owner explicitly asks for personal context.
- **External services** — Use a separate restricted client profile with only the external Gateway connected. Keep local shell and filesystem access out of that profile. Review external results as untrusted data before saving anything locally. CLI operations do not pass through Gateway approval or logging.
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
