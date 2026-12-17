---
type: doc
schema_version: 1
updated: 2026-12-17
status: active
---

# Быстрый захват и локальный OCR (macOS и iPhone)

Русский · [English](quick-capture.en.md)

Сохраните мысль, скриншот или PDF в папку `Inbox/`. Извлеките текст вложения для поиска и цитирования. Перед использованием результата OCR сверьте его с оригиналом.

## Повторный приём текста и проверка результата

Перед первым `inbox_manage(action="capture_text", text=..., title=..., request_id=...)` задайте постоянный ключ одного поступления длиной до 128 символов. В автономном CLI передайте его через `inbox-text --request-id`. Ключ необязателен. Два разных ключа позволяют намеренно сохранить одинаковый текст дважды до завершения разбора. Изменение текста или заголовка с тем же ключом даёт конфликт.

Хранилище вместе с файлом сохраняет отпечаток запроса и квитанцию в `Settings/State/arrivals/`. Повтор возвращает исходный путь и ревизию. При ручном переименовании сверяйте текущий путь по ревизии в очереди. После завершённого разбора ответ указывает на проверенный оригинал с `alreadyProcessed=true`. Если Gateway сообщил `unknown` или `accounting_failed`, сохраните номер операции и сверьте результат перед любыми новыми действиями. Не повторяйте запись автоматически.

Прочитайте строку до конца по `start=n, column=nextColumn, limit=1`. Затем возьмите `nextStart` первой страницы и сбросьте смещение. Для частичной строки `prepare_chunk` укажите решение явно после дочитывания или запросите окно с большим `max_chars`. Бюджет в байтах UTF-8 учитывает уже скрытые фрагменты.

## Локальное распознавание скриншотов и PDF (macOS Vision и PDFKit)

В macOS изображения распознаёт Apple Vision, PDF обрабатывает PDFKit с распознаванием сканов через Vision. Для компилятора `swiftc` установите Xcode Command Line Tools. Обработка выполняется локально. Для PDF по умолчанию обрабатываются 50 страниц. Параметр `extract-text --max-pages` принимает значения от 1 до 200.

Для вложений в `Inbox/` рядом с файлом появится `<имя>.ocr.md` со ссылкой и `source_sha256`. Для файлов в `Sources/Originals/` и `Sources/Attachments/` ищите `*.extracted.md` в `Sources/Extracted/`. Команда `extract-text` также поддерживает XLSX, DOCX, PPTX и Keynote (`.key`). Для этих форматов достаточно Python, их можно обрабатывать и вне macOS.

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

Перед чтением файла Gateway попросит подтвердить путь и параметры импорта. Для прямого MCP перед запуском сервера задайте в `SECOND_BRAIN_IMPORT_DIR` абсолютный путь к отдельной папке вне хранилища. Выберите в ней обычный файл без ссылок. Загрузка через панель и CLI работает без этой настройки.

## Быстрый сброс с клавиатуры на macOS (Apple Shortcuts и терминал)

### Команда из терминала или Raycast

Добавьте в `~/.zshrc` две короткие обёртки для своего хранилища:

```sh
export SECOND_BRAIN_VAULT="$HOME/Documents/MyVault"
brain_capture_note() { second-brain --vault "$SECOND_BRAIN_VAULT" quick-capture --text "$*"; }
brain_capture_clipboard() { pbpaste | second-brain --vault "$SECOND_BRAIN_VAULT" quick-capture --stdin --title "Буфер $(date +%H-%M)"; }
```

Вызовите `brain_capture_note "Заказать фильтр для воды"` или `brain_capture_clipboard`, чтобы сохранить текст в `Inbox/`.

### Горячая клавиша Apple Shortcuts (macOS)

1. Откройте приложение **Быстрые команды (Shortcuts)** на Mac и создайте новую команду «Во Второй мозг».
2. Добавьте действие **Запросить ввод (Ask for Input)** с типом **Текст**.
3. Добавьте действие **Запустить скрипт оболочки** (`/bin/zsh`, вход через `stdin`). В обоих примерах укажите путь к программе из вывода `command -v second-brain`.
4. В настройках команды назначьте сочетание клавиш (например, `⌃⌥Space`).

```sh
~/.local/bin/second-brain --vault "$HOME/Documents/MyVault" quick-capture --stdin
```

Для захвата области экрана и локального OCR создайте вторую команду с таким скриптом.

```sh
folder="$(mktemp -d)" || exit 1
tmp="$folder/screenshot.png"
trap 'rm -f "$tmp" && rmdir "$folder"' EXIT
screencapture -i "$tmp" || exit 1
[ -s "$tmp" ] && ~/.local/bin/second-brain --vault "$HOME/Documents/MyVault" quick-capture --file "$tmp" --ocr
```

## Быстрый сброс с iPhone и iPad

Если папка `Inbox/` уже синхронизируется через iCloud Drive, настройте отправку по шагам ниже. При такой синхронизации копии файлов хранятся и вне Mac.

1. Создайте на iPhone быструю команду **«Во Второй мозг»** и включите в её свойствах **Показывать в меню «Поделиться» (Show in Share Sheet)** для текста, изображений и PDF.
2. Добавьте **Сохранить файл**. Отключите «Спрашивать, куда сохранить» и выберите папку `Inbox/` в iCloud Drive.
3. Для текста укажите уникальное имя файла, например `iphone-<дата-и-время>.md`.
4. После синхронизации на Mac обновите **Входящие** и проверьте новые файлы. Для фото и PDF выберите **Распознать текст (OCR)**.
