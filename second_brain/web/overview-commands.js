import {uiText} from "./workspace-language.js";
import {copyWithManualFallback} from "./shared/clipboard.js";
import {button as domButton, node as domNode} from "./shared/dom.js";
const requests = [
  uiText("Обнови все сводки и истории"),
  uiText("Разбери всё новое в Inbox"),
  uiText("Покажи вопросы ко мне из Inbox"),
  uiText("Покажи состояние направлений и последние события"),
  uiText("Покажи ручные правки Ганта"),
  uiText("Прикинь готовность работ по последним встречам и укажи источники"),
  uiText("Покажи, по каким сериям отчётов пора подготовить следующий выпуск"),
  uiText("Пересобери поисковый индекс"),
  uiText("Проверь, безопасно ли обновить программу «Второй мозг», и при необходимости составь план обновления")
];

export function renderOverviewCommands(ui = {}, vaultPath) {
  const {node = domNode, button = domButton} = ui || {};
  const panel = node("section", "work-panel overview-commands");
  const heading = node("h2", "work-heading", uiText("Запросы для чата"));
  heading.id = "overview-commands-heading";
  panel.setAttribute("aria-labelledby", heading.id);
  const intro = node("p", "overview-command-intro", uiText("Скопируйте запрос с путём к хранилищу в Codex или Claude Code."));
  const list = node("ul", "overview-command-list");
  const visibleCount = 3;
  const additional = node("details", "overview-command-more");
  const extraList = node("ul", "overview-command-list");
  additional.append(node("summary", "text-link", uiText("Другие запросы · ") + (requests.length - visibleCount)), extraList);
  const manual = node("div", "overview-command-manual");
  manual.hidden = true;
  const status = node("p", "overview-command-status");
  status.setAttribute("role", "status");
  status.setAttribute("aria-atomic", "true");
  panel.append(heading, intro, list, additional, manual, status);

  let copying = false;
  let lastCopied;
  async function copy(request, control) {
    if (!hasPath || copying) return;
    copying = true;
    const text = request + uiText("\n\nПуть к хранилищу\n") + vaultPath;
    status.textContent = "";
    status.dataset.state = "";
    manual.hidden = true;
    manual.replaceChildren();
    if (lastCopied) lastCopied.textContent = uiText("Копировать");
    lastCopied = null;
    control.textContent = uiText("Копирование…");
    control.setAttribute("aria-busy", "true");
    try {
      const result = await copyWithManualFallback(text, {
        host: panel,
        manualHost: manual,
        control,
        fieldClass: "overview-command-path",
        ariaLabel: uiText("Запрос для ручного копирования"),
        nodeFn: node
      });
      if (result.method === "aborted") return;
      if (!result.ok) {
        status.dataset.state = "manual";
        status.textContent = uiText("Скопируйте выделенный запрос вручную.");
        return;
      }
      lastCopied = control;
      control.textContent = uiText("Скопировано");
      status.dataset.state = "copied";
      status.textContent = uiText("Запрос скопирован. Вставьте его в чат.");
    } finally {
      control.setAttribute("aria-busy", "false");
      if (!lastCopied) control.textContent = uiText("Копировать");
      copying = false;
    }
  }

  const hasPath = typeof vaultPath === "string" && vaultPath.trim().length > 0;
  for (const [index, request] of requests.entries()) {
    const row = node("li", "overview-command-row");
    const control = button(uiText("Копировать"), "overview-command-copy", () => copy(request, control));
    control.setAttribute("aria-label", uiText("Скопировать запрос «") + request + uiText("»"));
    control.disabled = !hasPath;
    row.append(node("span", "overview-command-text", request), control);
    (index < visibleCount ? list : extraList).append(row);
  }
  if (!hasPath) status.textContent = uiText("Обновите страницу, чтобы получить путь к хранилищу.");
  return panel;
}
