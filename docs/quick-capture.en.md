---
type: doc
schema_version: 1
updated: 2026-12-17
status: active
---

# Quick Capture and Local OCR (macOS & iPhone)

[Русский](quick-capture.md) · English

Save a thought, screenshot or PDF to `Inbox/`. Extract text from attachments to search and cite it. Review the original before relying on an OCR result.

## Repeatable text capture and verification

To capture text, pass it on stdin to `inbox-text --request-id KEY`. Use a stable key of up to 128 characters for one arrival. The key is optional. Different keys permit two intentional arrivals of identical text before processing. Changing the title or text with the same key causes a conflict.

The file, request fingerprint and receipt in `Settings/State/arrivals/` are committed together. A replay returns the original path and revision. If someone renamed the file, locate it by revision in the queue. After verified processing the receipt points to the original with `alreadyProcessed=true`. Verify the receipt after interruption before repeating a write.

Finish a partial row with `--start N --column nextColumn --limit 1` until the column cursor disappears. Then resume at the initial page’s `nextStart` without a column offset. After reading the rest, provide an explicit decision for a partial `inbox-prepare-chunk` row or request a new complete window with a larger `--max-chars`. The UTF-8 budget applies after masking private text.

## Local screenshot and PDF extraction (macOS Vision & PDFKit)

On macOS, images use Apple Vision and PDFs use PDFKit with Vision OCR for scanned pages. Install Xcode Command Line Tools for `swiftc`. Extraction runs locally. The PDF default is 50 pages. Set `extract-text --max-pages` from 1 to 200.

For Inbox attachments, the result is a nearby `<name>.ocr.md` file containing a link and `source_sha256`. For files in `Sources/Originals/` or `Sources/Attachments/`, look for `*.extracted.md` in `Sources/Extracted/`. Use `extract-text` for XLSX, DOCX, PPTX and Keynote (`.key`) too. These formats use Python and do not require macOS.

### In the web dashboard

1. Open **Inbox** (`#inbox`), paste a screenshot from the clipboard (`⌘V`), or drop photos/PDFs.
2. Choose **Extract text (OCR)** on the upload receipt or on any image/PDF row in the Inbox list.

### Via CLI

```sh
# Save a screenshot or PDF and extract its text immediately
second-brain --vault ~/Documents/MyVault quick-capture --file ~/Desktop/screenshot.png --ocr

# Extract text from an attachment already in Inbox
second-brain --vault ~/Documents/MyVault extract-text "Inbox/contract.pdf"
```

Import only the selected ordinary file. You can also upload it in the local Inbox panel.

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
