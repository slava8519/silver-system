---
type: doc
schema_version: 1
updated: 2026-12-05
status: active
---

# Quick Capture and Local OCR (macOS & iPhone)

[Русский](quick-capture.md) · English

A second brain only compounds when capturing a thought, chat screenshot, or PDF into `Inbox/` takes seconds — and every line becomes searchable via `⌘K` or your AI assistant right away.

## Local screenshot and PDF extraction (macOS Vision & PDFKit)

On macOS, Second Brain extracts text from images (`.png`, `.jpg`, `.webp`, `.heic`, `.tiff`) using Apple’s native Vision framework (`ru-RU` + `en-US`) and from `.pdf` files using `PDFKit` (automatically falling back to Vision OCR on scanned pages). No external Python packages are required, and files never leave your computer.

The extracted text is saved alongside the attachment as `Inbox/<name>.ocr.md` — ordinary Markdown linking back to the original file and its `source_sha256`. It is immediately indexed in `search.sqlite3`, searchable via `⌘K` / `vault_search`, and citable by line number.

### In the web dashboard

1. Open **Inbox** (`#inbox`), paste a screenshot from the clipboard (`⌘V`), or drop photos/PDFs.
2. Choose **Extract text (OCR)** on the upload receipt or on any image/PDF row in the Inbox list.

### Via CLI and MCP

```sh
# Save a screenshot or PDF and extract its text immediately
second-brain --vault ~/Documents/MyVault quick-capture --file ~/Desktop/screenshot.png --ocr

# Extract text from an attachment already in Inbox
second-brain --vault ~/Documents/MyVault extract-text "Inbox/contract.pdf"
```

Over MCP, call `inbox_manage(action="capture_file", file_path="/path/to/file.png", ocr=true)` or `inbox_manage(action="extract_text", path="Inbox/file.png")`.

## Keyboard quick capture on macOS (Apple Shortcuts & terminal)

### Terminal or Raycast wrappers

Add two tiny shell helpers to `~/.zshrc`:

```sh
export SECOND_BRAIN_VAULT="$HOME/Documents/MyVault"
sb() { second-brain --vault "$SECOND_BRAIN_VAULT" quick-capture --text "$*"; }
sb-clip() { pbpaste | second-brain --vault "$SECOND_BRAIN_VAULT" quick-capture --stdin --title "Clip $(date +%H-%M)"; }
```

Now `sb "Order water filter for kitchen"` or `sb-clip` captures straight into `Inbox/` in under a second.

### Apple Shortcuts hotkey (macOS)

1. Open **Shortcuts** on macOS and create a new shortcut named “Save to Second Brain”.
2. Add **Ask for Input** with type **Text**.
3. Add **Run Shell Script** (`/bin/zsh`, pass input to `stdin`):
   ```sh
   ~/.local/bin/second-brain --vault "$HOME/Documents/MyVault" quick-capture --stdin
   ```
4. Assign a global keyboard shortcut in Shortcut Details (for example, `⌃⌥Space`).

For one-hotkey area screenshot capture with instant OCR, create a second shortcut running:

```sh
tmp="$(mktemp /tmp/sb-shot-XXXXXX.png)"
screencapture -i "$tmp" && [ -s "$tmp" ] && ~/.local/bin/second-brain --vault "$HOME/Documents/MyVault" quick-capture --file "$tmp" --ocr
rm -f "$tmp"
```

## Quick capture from iPhone and iPad

When your vault syncs between Mac and iPhone via **iCloud Drive** or **Syncthing** (for example, `iCloud Drive/MyVault/Inbox/`):

1. Create an iPhone shortcut named **“Save to Second Brain”** and enable **Show in Share Sheet** for Text, Images, and PDFs.
2. Add **Save File**:
   - turn off “Ask Where to Save”;
   - choose your vault’s `Inbox` folder in iCloud Drive;
   - for text input, name the file `iphone-<Current Date>.md`.
3. As soon as your Mac syncs, new items appear in `Inbox/` and the **Needs attention** widget. Extract text from synced photos/PDFs in one click (**Extract text (OCR)**) or ask your AI assistant to extract and triage everything new in Inbox.
