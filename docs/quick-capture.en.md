---
type: doc
schema_version: 1
updated: 2026-12-12
status: active
---

# Quick Capture and Local OCR (macOS & iPhone)

[Русский](quick-capture.md) · English

Save a thought, screenshot or PDF to `Inbox/`. Extract text from attachments to search and cite it. Review the original before relying on an OCR result.

## Local screenshot and PDF extraction (macOS Vision & PDFKit)

On macOS, images use Apple Vision and PDFs use PDFKit with Vision OCR for scanned pages. Install Xcode Command Line Tools for `swiftc`. Extraction runs locally. The PDF default is 50 pages. Set `extract-text --max-pages` from 1 to 200.

For Inbox attachments, the result is a nearby `<name>.ocr.md` file containing a link and `source_sha256`. For files in `Sources/Originals/` or `Sources/Attachments/`, look for `*.extracted.md` in `Sources/Extracted/`. Use `extract-text` for XLSX, DOCX, PPTX and Keynote (`.key`) too. These formats use Python and do not require macOS.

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

Gateway asks you to approve the exact path and options before reading the file. For direct MCP, set `SECOND_BRAIN_IMPORT_DIR` to the absolute path of a dedicated folder outside your vault before starting the server. Select an ordinary file in that folder. Browser uploads and the CLI work without this setting.

## Keyboard quick capture on macOS (Apple Shortcuts & terminal)

### Terminal or Raycast wrappers

Add two tiny shell helpers to `~/.zshrc`:

```sh
export SECOND_BRAIN_VAULT="$HOME/Documents/MyVault"
brain_capture_note() { second-brain --vault "$SECOND_BRAIN_VAULT" quick-capture --text "$*"; }
brain_capture_clipboard() { pbpaste | second-brain --vault "$SECOND_BRAIN_VAULT" quick-capture --stdin --title "Clip $(date +%H-%M)"; }
```

Run `brain_capture_note "Order a water filter"` or `brain_capture_clipboard` to save text to `Inbox/`.

### Apple Shortcuts hotkey (macOS)

1. Open **Shortcuts** on macOS and create a new shortcut named “Save to Second Brain”.
2. Add **Ask for Input** with type **Text**.
3. Add **Run Shell Script** (`/bin/zsh`, pass input to `stdin`). In both examples replace the executable path with the one from `command -v second-brain`.
4. Assign a keyboard shortcut in Shortcut Details (for example, `⌃⌥Space`).

```sh
~/.local/bin/second-brain --vault "$HOME/Documents/MyVault" quick-capture --stdin
```

For a screenshot with local OCR, create a second shortcut with this script.

```sh
folder="$(mktemp -d)" || exit 1
tmp="$folder/screenshot.png"
trap 'rm -f "$tmp" && rmdir "$folder"' EXIT
screencapture -i "$tmp" || exit 1
[ -s "$tmp" ] && ~/.local/bin/second-brain --vault "$HOME/Documents/MyVault" quick-capture --file "$tmp" --ocr
```

## Quick capture from iPhone and iPad

For an Inbox folder already synced between devices through iCloud Drive, use these steps. The synchronization service handles copies outside the Mac.

1. Create an iPhone shortcut named **“Save to Second Brain”** and enable **Show in Share Sheet** for Text, Images, and PDFs.
2. Add **Save File**. Turn off “Ask Where to Save” and select the vault’s `Inbox/` folder in iCloud Drive.
3. For text input use a unique filename such as `iphone-<date-and-time>.md`.
4. After the Mac syncs, refresh **Inbox** and check the new files. Select **Extract text (OCR)** for images or PDFs.
