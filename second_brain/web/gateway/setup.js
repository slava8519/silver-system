import {uiText} from "../shared/i18n.js";
import {node, button, notice} from "../shared/dom.js";
import {icon} from "../shared/icons.js";
import {preparePlan} from "./actions.js";
import {openPromptCopyDialog} from "../shared/clipboard.js";
import {renderDiagnostics} from "./diagnostics.js";

async function setup(trigger, context) {
  const content = node("div", "dialog-form gateway-dialog");
  const summary = node("div", "", uiText("Проверяем файлы проекта…"));
  summary.setAttribute("role", "status");
  content.append(summary);
  const dialog = openPromptCopyDialog({
    title: uiText("Проверить установку"), content, trigger, rows: 5,
    text: "$brain-gateway " + uiText("Проверь установку Gateway и профиль внешних источников. Подготовь план для отдельного клиента с доступом только к разрешённым чтениям. Покажи ограничения и откат. Не подключай хранилище, не обращайся к внешним MCP и ничего не меняй."),
    initialFocus: d => d.close,
  });
  if (!dialog) return;
  try {
    const result = await context.api("gateway?inspect=1", undefined, context.vault.binding);
    summary.replaceChildren(renderDiagnostics(result));
  } catch (reason) {
    summary.replaceChildren(notice(reason.message));
  }
}

export function checkButton(context) {
  const action = button(uiText("Проверить установку"), "button button-secondary", () => setup(action, context));
  action.dataset.action = "check-gateway";
  return action;
}

export function setupButton(context) {
  const add = button(uiText("Добавить источник"), "button button-primary", () => preparePlan(add, context));
  add.prepend(icon("plus", 17));
  return add;
}

export function firstRun(setup, context, bindingRequired) {
  const panel = node("section", "work-panel gateway-empty");
  const guide = node("div");
  const actions = node("div", "work-tools");
  actions.append(setup, checkButton(context));
  guide.append(icon("plug", 26), node("h2", "work-heading", uiText("Внешние источники через Gateway")),
    node("p", "", bindingRequired
      ? uiText("Привязка потеряна. Проверьте путь к исходному хранилищу и повторно активируйте проверенную ревизию.")
      : uiText("Подключите метрики, журналы или репозитории для расследований. Заметки, планы и отчёты доступны локально через CLI и веб без Gateway.")), actions);
  const steps = node("ol", "gateway-steps");
  for (const [title, body] of [
    [uiText("Выберите источник"), uiText("Укажите ключ и тип данных. Адреса и секреты оставьте вне чата.")],
    [uiText("Проверьте правила"), uiText("Сверьте разрешённые чтения, ограничения и маскирование данных.")],
    [uiText("Подключите отдельный клиент"), uiText("Включите Gateway в сеансе расследования. Сохраните квитанцию для отката.")],
  ]) {
    const row = node("li");
    row.append(node("strong", "", title), node("p", "muted", body));
    steps.append(row);
  }
  panel.append(guide, steps);
  return panel;
}
