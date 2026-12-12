import {uiText, uiLocale} from "../shared/i18n.js";
import {node, button} from "../shared/dom.js";
import {confirmToggle} from "./actions.js";
import {journal, stat} from "./status.js";
import {checkButton} from "./setup.js";
import {reviewQueue} from "./review.js";

const classes = new Map([
  ["read", uiText("Чтение")], ["write", uiText("Запись")],
  ["extension", uiText("Протокол")], ["web", uiText("Веб")],
]);
const measures = [
  ["allowed", uiText("Разрешено")], ["sent", uiText("Отправлено")], ["completed", uiText("Успех")],
  ["denied", uiText("Отклонено")], ["refused", uiText("Отказ операции")], ["errors", uiText("С ошибкой")],
  ["pending", uiText("В работе")], ["unknown", uiText("Исход неизвестен")], ["reviewed", uiText("Сверено")],
];

function modeTitle(mode) {
  return mode === "daily" ? uiText("Повседневная работа") : uiText("Расследование");
}

function metrics(operations) {
  const box = node("section", "gateway-activity");
  const values = node("dl");
  for (const [key, caption] of measures) {
    const total = operations.reduce((sum, row) => sum + row[key], 0);
    if (total || ["allowed", "sent", "completed"].includes(key)) values.append(stat(caption, total));
  }
  box.append(node("h3", "", uiText("За 24 часа")), values);
  return box;
}

function details(operations) {
  const block = node("details", "gateway-section");
  block.append(node("summary", "text-link", uiText("По операциям за сутки")),
    node("p", "muted", uiText("Разрешение проверяется до очереди и перед отправкой. p95 указан для групп с 20 и более успешными ответами.")));
  const list = node("ul", "gateway-rules");
  for (const operation of operations) {
    const row = node("li");
    const name = node("div");
    name.append(node("code", "", operation.tool), node("p", "muted", modeTitle(operation.mode)
      + " · " + (classes.get(operation.effect) || "—")));
    const data = node("dl");
    for (const [key, caption] of measures) {
      if (operation[key]) data.append(stat(caption, operation[key]));
    }
    data.append(stat("p95", operation.p95Ms === null ? "—" : operation.p95Ms + uiText(" мс")));
    row.append(name, data);
    list.append(row);
  }
  block.append(list);
  return block;
}

function permissions(local) {
  const block = node("details", "gateway-section");
  block.append(node("summary", "text-link", uiText("Инструменты профиля") + " · " + local.tools.length),
    node("p", "", uiText("Повседневная работа")), node("code", "", local.tools.join(" · ")));
  if (local.modes.includes("investigation")) {
    block.append(node("p", "", uiText("Расследование · только record_get по согласованному ID и ключу источника.")));
  }
  return block;
}

function sessionInfo(local) {
  const body = node("div", "gateway-session");
  const modes = node("ul");
  for (const mode of local.modes) {
    const row = node("li");
    row.append(node("strong", "", modeTitle(mode)),
      node("span", "", mode === "daily" ? uiText("Чтение, запись и веб") : uiText("Ограниченное чтение")),
      node("span", "muted", uiText("Сеансы · ") + (local.sessions[mode] || 0)));
    modes.append(row);
  }
  const latest = local.latest;
  body.append(modes, node("p", "muted", latest
    ? uiText("Последний успешный вызов · ") + latest.tool + " · " + new Date(latest.time).toLocaleString(uiLocale)
      + " · " + latest.durationMs + uiText(" мс")
    : uiText("За сутки вызовов с успешным ответом ещё нет. Проверьте подключение в новом сеансе.")));
  const failure = local.events.find(item => ["ok", "error"].includes(item.outcome));
  if (failure?.outcome === "error") {
    body.append(node("p", "gateway-warning", uiText("Сбой последнего обращения. Проверьте установку и перезапустите сеанс.")));
  }
  body.append(node("p", "muted", uiText("Сеанс учитывается до 90 секунд после последнего сигнала. Приложение и другие пути доступа не проверены.")));
  return body;
}

export function localPanel(state, context, save) {
  const local = state.local;
  const panel = node("article", "work-panel gateway-detail gateway-local");
  const head = node("header", "gateway-detail-head");
  const name = node("div", "work-tools");
  const status = local.paused ? uiText("Приостановлен") : local.latest ? uiText("Подключение проверено") : uiText("Профиль готов");
  const badge = node("span", "gateway-badge" + (local.paused ? " is-held" : ""), status);
  name.append(node("h2", "work-heading", uiText("Локальное хранилище")), badge);
  const controls = node("div", "work-tools");
  const action = button(local.paused ? uiText("Возобновить") : uiText("Приостановить"), "button button-secondary",
    () => confirmToggle(action, {id:"Second Brain", paused:local.paused},
      paused => save({source:"@local", paused, revision:state.revision}), result => context.apply(result, "toggle-local")));
  action.dataset.action = "toggle-local";
  controls.append(checkButton(context), action);
  head.append(name, controls);
  panel.append(head, sessionInfo(local));
  const respond = payload => save({...payload, revision:state.revision});
  if (local.pending.length || local.unknown.length) {
    panel.append(reviewQueue(local, respond, result => context.apply(result, "refresh")));
  }
  panel.append(metrics(local.operations), permissions(local));
  if (local.operations.length) panel.append(details(local.operations));
  panel.append(journal(local.events));
  return panel;
}
