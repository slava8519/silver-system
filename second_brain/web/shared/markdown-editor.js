import {uiText} from "./i18n.js";
import {markdownLive} from "./markdown-live.js";
import {keepCaretVisible} from "./markdown-live-selection.js";
import {icon} from "./icons.js";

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

export function markdownEditor(ui, field, {label, inlineOnly = false, minHeading = 1}) {
  const {node, button} = ui;
  const editor = node("div", "markdown-editor");
  field.id ||= "markdown-source-" + ++sequence;
  field.classList.add("markdown-source");
  const caption = node("label", "markdown-label", label);
  caption.htmlFor = field.id;

  const bar = node("div", "markdown-bar");
  const tools = node("div", "markdown-tools");
  const formatting = node("div", "markdown-format");
  formatting.setAttribute("role", "group");
  formatting.setAttribute("aria-label", uiText("Форматирование Markdown"));
  const toggle = button(uiText("Форматирование"), "markdown-format-toggle", () => setPalette(palette.hidden));
  toggle.setAttribute("aria-label", uiText("Форматирование"));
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
    if (document.activeElement === live.root) keepCaretVisible(live.root);
  }

  const modifier = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl+";
  function historyAction(name, symbol, shortcut, forward) {
    const action = button("", "markdown-history", () => live.undo(forward));
    action.title = name + " (" + modifier + shortcut + ")";
    action.setAttribute("aria-label", name);
    action.append(icon(symbol));
    return action;
  }
  const undo = historyAction(uiText("Отменить действие"), "undo", "Z", false);
  const redo = historyAction(uiText("Повторить действие"), "redo", "Shift+Z", true);
  const live = markdownLive(field, caption, feedback, inlineOnly, (noUndo, noRedo) => {
    undo.disabled = noUndo;
    redo.disabled = noRedo;
  });
  const apply = live.format;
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
  // Keep the live selection in place while using the mouse.
  editor.addEventListener("pointerdown", event => {
    if (event.pointerType === "mouse" && event.button === 0 && document.activeElement === live.root &&
        event.target.closest("button")) event.preventDefault();
  });
  live.root.addEventListener("keydown", event => {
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
  const history = node("div", "markdown-history-actions");
  history.append(undo, redo);
  bar.append(history, formatting);
  tools.append(bar, palette);
  editor.append(caption, tools, field, live.root, feedback);
  setPalette(false);
  return editor;
}
