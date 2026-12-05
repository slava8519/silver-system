---
type: doc
schema_version: 1
updated: 2026-12-05
status: active
---

# Быстрый захват и локальный OCR (macOS и iPhone)

Русский · [English](quick-capture.en.md)

Вся ценность второго мозга держится на том, насколько легко положить мысль, скриншот переписки или PDF во `Inbox/` в момент появления — и потом найти любую строку через `⌘K` или ИИ.

## Локальное распознавание скриншотов и PDF (macOS Vision и PDFKit)

На macOS «Второй мозг» умеет извлекать текст из изображений (`.png`, `.jpg`, `.webp`, `.heic`, `.tiff`) через системный фреймворк Apple Vision (`ru-RU` + `en-US`) и из `.pdf` через `PDFKit` (с автоматическим Vision OCR на отсканированных страницах). Внешние Python-пакеты не требуются; файлы не покидают компьютер.

Результат сохраняется рядом в `Inbox/<имя>.ocr.md` как обычный Markdown со ссылкой на исходный файл и его `source_sha256`. После сохранения текст сразу попадает в единый индекс `search.sqlite3`, ищется через `⌘K` / `vault_search` и цитируется по номерам строк.

### В веб-оболочке

1. Откройте **Входящие** (`#inbox`), вставьте скриншот из буфера (`⌘V`) или перетащите фото/PDF.
2. Нажмите **Распознать текст (OCR)** на квитанции загрузки или на строке вложения в списке входящих.

### Через CLI и MCP

```sh
# Сохранить скриншот или PDF и сразу распознать текст
second-brain --vault ~/Documents/MyVault quick-capture --file ~/Desktop/screenshot.png --ocr

# Распознать уже лежащий во входящих файл
second-brain --vault ~/Documents/MyVault extract-text "Inbox/contract.pdf"
```

В ИИ-клиенте через MCP используйте `inbox_manage(action="capture_file", file_path="/путь/к/файлу.png", ocr=true)` или `inbox_manage(action="extract_text", path="Inbox/файл.png")`.

## Быстрый сброс с клавиатуры на macOS (Apple Shortcuts и терминал)

### Команда из терминала или Raycast

Добавьте в `~/.zshrc` две короткие обёртки для своего хранилища:

```sh
export SECOND_BRAIN_VAULT="$HOME/Documents/MyVault"
sb() { second-brain --vault "$SECOND_BRAIN_VAULT" quick-capture --text "$*"; }
sb-clip() { pbpaste | second-brain --vault "$SECOND_BRAIN_VAULT" quick-capture --stdin --title "Буфер $(date +%H-%M)"; }
```

Теперь `sb "Заказать фильтр для воды на кухню"` или `sb-clip` сохраняют запись в `Inbox/` за доли секунды.

### Горячая клавиша Apple Shortcuts (macOS)

1. Откройте приложение **Быстрые команды (Shortcuts)** на Mac и создайте новую команду «Во Второй мозг».
2. Добавьте действие **Запросить ввод (Ask for Input)** с типом **Текст**.
3. Добавьте действие **Запустить скрипт оболочки (Run Shell Script)** (`/bin/zsh`, вход через `stdin`):
   ```sh
   ~/.local/bin/second-brain --vault "$HOME/Documents/MyVault" quick-capture --stdin
   ```
4. В настройках команды назначьте глобальное сочетание клавиш (например, `⌃⌥Space`).

Чтобы аналогично захватывать скриншот области экрана с мгновенным OCR, создайте вторую быструю команду со скриптом:

```sh
tmp="$(mktemp /tmp/sb-shot-XXXXXX.png)"
screencapture -i "$tmp" && [ -s "$tmp" ] && ~/.local/bin/second-brain --vault "$HOME/Documents/MyVault" quick-capture --file "$tmp" --ocr
rm -f "$tmp"
```

## Быстрый сброс с iPhone и iPad

Если папка вашего хранилища синхронизируется между Mac и iPhone через **iCloud Drive** или **Syncthing** (например, в `iCloud Drive/MyVault/Inbox/`):

1. Создайте на iPhone быструю команду **«Во Второй мозг»** и включите в её свойствах **Показывать в меню «Поделиться» (Show in Share Sheet)** для текста, изображений и PDF.
2. Добавьте действие **Сохранить файл (Save File)**:
   - отключите «Спрашивать, куда сохранить»;
   - укажите папку `Inbox` вашего хранилища в iCloud Drive;
   - для текста сохраняйте в файл с именем `iphone-<Текущая дата>.md`.
3. Когда вы откроете Mac, новые заметки сразу попадут в `Inbox/` и виджет **Требует внимания**, а фото и PDF можно распознать одним кликом (**Распознать текст (OCR)**) или попросить ИИ: «Распознай и разбери всё новое во входящих».
