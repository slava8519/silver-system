# Security Policy

## Local-first security model

Second Brain is designed to keep all user notes, attachments, plans, and state strictly on the local filesystem:

- **No cloud telemetry or external API calls:** The CLI, local web dashboard, SQLite FTS5 index, and macOS Vision/PDFKit OCR run entirely locally.
- **Filesystem containment:** All vault reads, writes, attachments, and citations are strictly confined within the selected vault root; path traversal (`..`) and symlinks escaping the vault are rejected.
- **Privacy isolation for people facts:** Facts marked `visibility: "personal"` are excluded by default (`personal=False`) from search results, reports, review packets, and MCP read tools unless explicitly requested by the owner.
- **Localhost binding:** The local web dashboard binds exclusively to `127.0.0.1` (loopback).
- **Atomic writes & optimistic concurrency:** Vault mutations use write locks, staged file replacement, and composite revision checks to prevent silent overwrites or partial corruption.

## Supported versions

Security fixes are applied to the latest release on the `main` branch (`0.2.x`).

## Reporting a vulnerability

If you discover a security issue (for example, path traversal, symlink escape, XSS in the local web dashboard, or privacy leakage of `personal` facts):

1. Please **do not** open a public issue with exploit details.
2. Report it privately using GitHub Security Advisories on [slava8519/silver-system](https://github.com/slava8519/silver-system/security/advisories).
3. Include steps to reproduce, affected file paths or endpoints, and potential impact.

We will acknowledge reports promptly and coordinate a fix before public disclosure.
