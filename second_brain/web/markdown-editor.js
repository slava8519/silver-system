import {uiText} from "./workspace-language.js";
import {formatMarkdown} from "./markdown-format.js";
import {reportDocument} from "./report-document.js";

let sequence = 0;

const groups = [
  [uiText("Начертание"), true, [
    ["bold", uiText("Полужирный"), uiText("**текст**")],
    ["italic", uiText("Курсив"), uiText("*текст*")],
    ["strike", uiText("Зачёркнутый"), uiText("~~текст~~")],
    ["highlight", uiText("Выделить маркером"), uiText("==текст==")],
    ["code", uiText("Код в строке"), uiText("`код`")],
  ]],
  [uiText("Структура"), false, [
    ["h1", uiText("Заголовок 1"), uiText("# Текст")],
    ["h2", uiText("Заголовок 2"), uiText("## Текст")],
    ["h3", uiText("Заголовок 3"), uiText("### Текст")],
    ["bullet", uiText("Маркированный список"), uiText("- Пункт")],
    ["ordered", uiText("Нумерованный список"), uiText("1. Пункт")],
    ["task", uiText("Список задач"), uiText("- [ ] Дело")],
    ["quote", uiText("Цитата"), uiText("> Текст")],
  ]],
  [uiText("Вставка"), false, [
    ["link", uiText("Вставить ссылку"), uiText("[текст](адрес)")],
    ["wiki", uiText("Ссылка на заметку"), uiText("[[Заметка]]")],
    ["fence", uiText("Блок кода"), "```"],
    ["table", uiText("Таблица"), uiText("| А | Б |")],
    ["divider", uiText("Разделитель"), "---"],
  ]],
];

const quickSymbols = {bold:"B", italic:"I", highlight:uiText("А"), link:"", task:""};
const shortcuts = {bold:"B", italic:"I", link:"K"};

// Keep the original textarea, its selection, undo stack and form bindings in both modes.
export function markdownEditor(ui, field, {label, render = reportDocument, inlineOnly = false, minHeading = 1}) {
  const {node, button} = ui;
  const editor = node("div", "markdown-editor");
  field.id ||= "markdown-source-" + ++sequence;
  field.classList.add("markdown-source");
  const caption = node("label", "markdown-label", label);
  caption.htmlFor = field.id;

  const bar = node("div", "markdown-bar");
  const modes = node("div", "markdown-modes");
  modes.setAttribute("role", "group");
  modes.setAttribute("aria-label", uiText("Режим редактирования"));
  const source = button("Markdown", "markdown-mode", () => { show(false); field.focus(); });
  const preview = button(uiText("Предпросмотр"), "markdown-mode", () => { show(true); output.focus(); });
  modes.append(source, preview);
  const output = node("div", "markdown-preview");
  output.tabIndex = 0;
  output.setAttribute("role", "region");
  output.setAttribute("aria-label", uiText("Предпросмотр текста"));

  const formatting = node("div", "markdown-format");
  formatting.setAttribute("role", "group");
  formatting.setAttribute("aria-label", uiText("Форматирование Markdown"));
  const toggle = button(uiText("Форматирование"), "markdown-format-toggle", () => setPalette(palette.hidden));
  const palette = node("div", "markdown-palette");
  palette.id = field.id + "-formats";
  palette.setAttribute("role", "group");
  palette.setAttribute("aria-label", uiText("Команды и синтаксис Markdown"));
  toggle.setAttribute("aria-controls", palette.id);
  const feedback = node("div", "markdown-feedback");
  feedback.setAttribute("role", "status");

  function setPalette(open) {
    palette.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
  }

  function apply(id) {
    const edit = formatMarkdown(id, field.value, field.selectionStart, field.selectionEnd);
    field.focus({preventScroll:true});
    if (!edit) return;
    const {from, to, replacement, selectionStart, selectionEnd} = edit;
    if (field.maxLength >= 0 && field.value.length - (to - from) + replacement.length > field.maxLength) {
      feedback.textContent = uiText("Для этого формата не хватает места. Лимит поля — ") + field.maxLength + uiText(" символов.");
      return;
    }
    field.setSelectionRange(from, to);
    // insertText makes the entire command one native Undo step in Chromium and Obsidian.
    if (!document.execCommand?.("insertText", false, replacement)) {
      field.setRangeText(replacement, from, to, "end");
      field.dispatchEvent(new Event("input", {bubbles:true}));
    }
    field.setSelectionRange(selectionStart, selectionEnd);
  }

  const modifier = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl+";
  for (const [title, inlineGroup, formats] of groups) {
    const section = node("div", "markdown-format-section");
    const heading = node("h3", "", title);
    const choices = node("div", "markdown-format-choices");
    for (const [id, name, example] of formats) {
      if (inlineOnly && !inlineGroup && id !== "link" && id !== "wiki") continue;
      if (/^h[1-3]$/.test(id) && Number(id[1]) < minHeading) continue;
      const shortcut = shortcuts[id];
      const hint = shortcut ? name + " (" + modifier + shortcut + ")" : name;
      const choice = button("", "markdown-format-choice", () => apply(id));
      choice.dataset.format = id;
      choice.title = hint;
      const description = node("span", "markdown-choice-name", name);
      if (shortcut) description.append(node("kbd", "", modifier + shortcut));
      choice.append(description, node("code", "", example));
      choices.append(choice);
      if (Object.hasOwn(quickSymbols, id)) {
        const quick = button(quickSymbols[id], "markdown-format-button", () => apply(id));
        if (!quickSymbols[id]) quick.append(node("span", "markdown-" + id + "-icon"));
        quick.dataset.format = id;
        quick.title = hint;
        quick.setAttribute("aria-label", name);
        if (shortcut) quick.setAttribute("aria-keyshortcuts", "Control+" + shortcut + " Meta+" + shortcut);
        formatting.append(quick);
      }
    }
    if (choices.childElementCount) {
      section.append(heading, choices);
      palette.append(section);
    }
  }
  formatting.append(toggle);
  // Keep the textarea's native selection visible while using a command with the mouse.
  editor.addEventListener("pointerdown", event => {
    if (event.pointerType === "mouse" && event.button === 0 && document.activeElement === field &&
        event.target.closest("button[data-format], .markdown-format-toggle")) event.preventDefault();
  });
  field.addEventListener("keydown", event => {
    if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey || event.isComposing) return;
    // Physical keys keep the same shortcuts available with a Cyrillic keyboard layout.
    const letter = /^[a-z]$/i.test(event.key) ? event.key.toUpperCase() : event.code?.replace(/^Key/, "");
    const command = Object.keys(shortcuts).find(id => shortcuts[id] === letter);
    if (!command) return;
    event.preventDefault();
    if (!event.repeat) apply(command);
  });
  editor.addEventListener("keydown", event => {
    if (event.key !== "Escape" || palette.hidden) return;
    event.preventDefault();
    event.stopPropagation();
    setPalette(false);
    toggle.focus();
  });
  function drawPreview() {
    if (!output.hidden) output.replaceChildren(field.value.trim() ? render(field.value) : node("p", "muted", uiText("Текст пока пуст.")));
  }
  function show(read) {
    if (read) setPalette(false);
    field.hidden = read;
    formatting.hidden = read;
    output.hidden = !read;
    source.setAttribute("aria-pressed", String(!read));
    preview.setAttribute("aria-pressed", String(read));
    drawPreview();
  }
  field.addEventListener("invalid", () => show(false));
  field.addEventListener("input", () => { feedback.textContent = ""; drawPreview(); });
  bar.append(modes, formatting);
  editor.append(caption, bar, palette, field, output, feedback);
  setPalette(false);
  show(false);
  return editor;
}
