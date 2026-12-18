import {uiText, uiLocale} from "../shared/i18n.js";
import {node} from "../shared/dom.js";
import {journal, stat} from "./status.js";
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

export function localPanel(state, context, save) {
  const local = state.local;
  const panel = node("article", "work-panel gateway-detail gateway-local");
  const head = node("header", "gateway-detail-head");
  head.append(node("h2", "work-heading", uiText("Журнал прежнего подключения")));
  panel.append(head, node("p", "muted",
    uiText("Здесь доступны история и сверка старых запросов. Для работы с хранилищем используйте локальный CLI и веб.")));
  const latest = local.latest;
  if (latest) {
    panel.append(node("p", "muted", uiText("Последний успешный вызов · ") + latest.tool + " · "
      + new Date(latest.time).toLocaleString(uiLocale) + " · " + latest.durationMs + uiText(" мс")));
  }
  const respond = payload => save({...payload, revision:state.revision});
  if (local.pending.length || local.unknown.length) {
    panel.append(reviewQueue(local, respond, result => context.apply(result, "refresh")));
  }
  panel.append(metrics(local.operations));
  if (local.operations.length) panel.append(details(local.operations));
  panel.append(journal(local.events));
  return panel;
}
