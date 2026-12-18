import {uiText} from "../shared/i18n.js";
import {node, button, labelled, notice} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {icon} from "../shared/icons.js";
import {preparePlan} from "./actions.js";
import {copyText} from "../shared/clipboard.js";

const labels = new Map([
  ["direct", uiText("Есть прямое подключение к Second Brain. Для локального CLI оно не требуется.")],
  ["legacy", uiText("Старый профиль с доступом к хранилищу. Нужен отдельный профиль внешних источников.")],
  ["stale", uiText("Устаревшая ревизия. Сверьте профиль внешних источников.")],
  ["gateway", uiText("Ревизия Gateway совпадает")],
  ["absent", uiText("В проекте нет подключения Gateway. Для локальной работы достаточно CLI.")],
  ["unchecked", uiText("Нужна ручная проверка")]
]);

function checks(result) {
  const block = node("section", "gateway-checks");
  block.append(node("p", result.onPath ? "" : "gateway-warning", result.onPath
    ? uiText("Команда Gateway доступна в PATH панели. Доступ к внешним источникам проверяется отдельно.")
    : uiText("В PATH панели нет команды Gateway. Для внешних MCP проверьте путь или установите Gateway в окружение Python 3.11+.")));
  for (const [client, state] of Object.entries(result.project)) {
    const row = node("p", ["stale", "direct", "legacy"].includes(state) ? "gateway-warning" : "");
    row.append(node("strong", "", client + " · "), labels.get(state));
    block.append(row);
  }
  block.append(node("p", "muted", uiText("Проверены только файлы проекта в хранилище. Отдельно сверьте серверы, плагины и права в клиенте для расследований.")));
  return block;
}

async function setup(trigger, context) {
  if (editorDialogOpen()) return;
  const content = node("div", "dialog-form gateway-dialog");
  const summary = node("div", "", uiText("Проверяем файлы проекта…"));
  summary.setAttribute("role", "status");
  const prompt = node("textarea");
  prompt.readOnly = true;
  prompt.rows = 5;
  prompt.value = "$brain-gateway " + uiText("Проверь установку Gateway и профиль внешних источников. Подготовь план для отдельного клиента с доступом только к разрешённым чтениям. Покажи ограничения и откат. Не подключай хранилище, не обращайся к внешним MCP и ничего не меняй.");
  const status = node("p", "muted");
  status.setAttribute("role", "status");
  const actions = node("div", "work-tools");
  const copy = button(uiText("Скопировать для чата"), "button button-primary", async () => {
    const {ok} = await copyText(prompt.value, {focusTarget:copy});
    status.textContent = ok ? uiText("Скопировано. Вставьте запрос в ИИ-клиент.") : uiText("Скопируйте выделенный текст.");
    if (!ok) prompt.select();
  });
  const close = button(uiText("Закрыть"), "button button-secondary", () => session.close());
  actions.append(copy, close);
  content.append(summary, labelled(uiText("Текст для ИИ-клиента"), prompt), actions, status);
  const session = openEditorDialog({title:uiText("Проверить установку"), content, trigger, size:"compact", initialFocus:close});
  try {
    const result = await context.api("gateway?inspect=1", undefined, context.vault.binding);
    summary.replaceChildren(checks(result));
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
