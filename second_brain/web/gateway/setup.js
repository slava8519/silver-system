import {uiText} from "../shared/i18n.js";
import {node, button, labelled, notice} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {copyText} from "../shared/clipboard.js";

const labels = new Map([
  ["direct", uiText("Есть прямое подключение. Подготовьте его отключение в том же файле.")],
  ["stale", uiText("Устаревшая ревизия. Подготовьте обновление подключения.")],
  ["gateway", uiText("Ревизия Gateway совпадает")],
  ["absent", uiText("Подключения Second Brain в проекте нет")],
  ["unchecked", uiText("Нужна ручная проверка")]
]);

function checks(result) {
  const block = node("section", "gateway-checks");
  block.append(node("p", result.onPath ? "" : "gateway-warning", result.onPath
    ? uiText("Команда Gateway есть в PATH. Сверьте версии через second-brain-gateway doctor.")
    : uiText("В PATH панели нет команды Gateway. Проверьте путь к программе или установите оба пакета в окружение Python 3.11+.")));
  for (const [client, state] of Object.entries(result.project)) {
    const row = node("p", ["stale", "direct"].includes(state) ? "gateway-warning" : "");
    row.append(node("strong", "", client + " · "), labels.get(state));
    block.append(row);
  }
  block.append(node("p", "muted", uiText("Проверены только стандартные файлы проекта. Сверьте доверие, личные настройки, плагины и список серверов в новом сеансе.")));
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
  prompt.value = "$brain-gateway " + uiText("Проверь установку обоих пакетов и профиль Gateway для этого хранилища. Подготовь повседневный доступ с чтением, записью и вебом без внешних MCP. Покажи план перехода на один Gateway и откат, сохрани остальные подключения. Пока ничего не меняй.");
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

export function checkButton(context, primary = false) {
  const action = button(primary ? uiText("Подключить это хранилище") : uiText("Проверить установку"),
    primary ? "button button-primary" : "button button-secondary", () => setup(action, context));
  action.dataset.action = "check-gateway";
  return action;
}
