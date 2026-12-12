import {uiLocale, uiText} from "../shared/i18n.js";
import {obsidianOpenUrl} from "../shared/obsidian.js";

export const MAP_PAGE_SIZE = 5;
export const typeNames = {direction: uiText("Направление"), project: uiText("Проект"), note: uiText("Заметка"), task: uiText("Задача"), plan: uiText("План")};
export const countForms = {
  project: [uiText("проект"), uiText("проекта"), uiText("проектов")],
  note: [uiText("заметка"), uiText("заметки"), uiText("заметок")],
  task: [uiText("задача"), uiText("задачи"), uiText("задач")]
};
export const relationNumber = new Intl.NumberFormat(uiLocale);
export const pathWith = (path, params) => params.size ? path + "?" + params : path;
export const mapURL = fields => pathWith("#map", new URLSearchParams(fields));
export function cardType(card) {
  if (card.noteRole === "environment") return uiText("Окружение");
  if (card.noteRole === "analysis") return uiText("Разбор");
  return card.kind === "milestone" ? uiText("Веха") : typeNames[card.type] || card.type;
}

// Only these captions are emitted as relation/group types by the map API.
const relationCaptions = new Set([
  "Направления",
  "Проекты",
  "Заметки",
  "Проект",
  "Окружение",
  "Разбор",
  "Окружения",
  "Разборы",
  "Связанные проекты",
  "Задачи и вехи",
  "Планы",
  "Без направления",
  "Направление не найдено",
  "Проекты направления",
  "Заметки направления",
  "Работы направления",
  "Направление проекта",
  "Работы проекта",
  "Включён в планы",
  "Направление заметки",
  "В направлении",
  "В проекте",
  "Входит в планы",
  "Проекты плана",
  "Работы плана",
  "Работы на момент закрытия",
  "Проекты на момент закрытия",
  "В снимках закрытых планов",
  "Действующие и закрытые планы",
  "Относится к направлению",
  "В этом направлении",
  "Работа проекта",
  "В снимке плана",
  "Проект включён в план",
  "Работа включена в план",
]);

export function relationCaption(value) {
  return relationCaptions.has(value) ? uiText(value) : value;
}

// The vault writer escapes Markdown punctuation and HTML entities in link labels.
// Keep both the human-readable label and the original evidence as plain DOM text.
export function relationSourceLabel(line) {
  const match = /^\s*-\s+\[((?:\\.|[^\]\\])*)\]\(/.exec(line);
  if (!match) return "";
  const entities = {amp: "&", gt: ">", lt: "<"};
  return match[1].replace(/\\([\\\[\]*_`])/g, "$1").replace(/&(amp|gt|lt);/g, (_, name) => entities[name]);
}

export function relationCardURL(card, root) {
  const id = encodeURIComponent(card.id);
  const markdown = () => obsidianOpenUrl({root, path: card.path});
  if (card.type === "plan") return card.status === "unavailable" ? markdown() : "#plan/" + id;
  if (card.type !== "task") return "#record/" + id;
  const query = new URLSearchParams({task: card.id});
  if (card.projectId) return "#project-gantt/" + encodeURIComponent(card.projectId) + "?" + query;
  if (card.planId) return "#plan/" + encodeURIComponent(card.planId) + "?" + query;
  return markdown();
}

export function showMapProblem(ui, parent, error, retry) {
  const msg = ui.node("p", "rm-error", error.message);
  msg.setAttribute("role", "alert");
  parent.replaceChildren(msg, ui.button(uiText("Повторить"), "rm-action", retry));
}

export function showMapWarnings(ui, warnings, result) {
  const {node} = ui;
  warnings.replaceChildren();
  warnings.hidden = !result.warnings?.length;
  if (warnings.hidden) return;
  warnings.append(node("strong", "", uiText("Часть связей недоступна")));
  const list = node("ul");
  for (const item of result.warnings) {
    const li = node("li");
    li.append(node("code", "", item.path), " · ", item.message);
    list.append(li);
  }
  warnings.append(list);
  if (result.warningTotal > result.warnings.length) {
    warnings.append(node("small", "", uiText("Показано ") + result.warnings.length + uiText(" из ") + result.warningTotal + "."));
  }
}

export function createSourceDetails(ui, ref, onDraw) {
  const {node, button, api} = ui;
  const details = node("details", "rm-source");
  const summary = node("summary", "", uiText("Основание"));
  const body = node("div", "rm-evidence");
  details.append(summary, body);
  let version = 0;
  details.addEventListener("toggle", async () => {
    const token = ++version;
    if (!details.open) return;
    body.removeAttribute("role");
    body.textContent = uiText("Открываем строку…");
    const query = new URLSearchParams({id: ref.id, line: ref.line});
    if (ref.revision) query.set("revision", ref.revision);
    try {
      const result = await api("map/source?" + query);
      if (token !== version || !details.isConnected || !details.open) return;
      body.replaceChildren(node("small", "record-path", result.path + uiText(" · строка ") + result.line));
      const label = relationSourceLabel(result.text);
      const clipped = result.truncatedFields?.includes("text");
      const raw = node("code", "", result.text);
      if (label) {
        const markdown = node("details", "rm-original");
        markdown.append(node("summary", "", clipped ? uiText("Фрагмент строки Markdown") : uiText("Строка Markdown")), raw);
        body.append(node("p", "rm-source-title", label), markdown);
      } else {
        body.append(raw);
        if (clipped) body.append(node("small", "", uiText("Показан фрагмент строки.")));
      }
    } catch (error) {
      if (token === version && details.isConnected && details.open) {
        body.textContent = error.message;
        body.setAttribute("role", "alert");
        body.append(button(uiText("Обновить карту"), "rm-action", onDraw));
      }
    }
  });
  return details;
}
