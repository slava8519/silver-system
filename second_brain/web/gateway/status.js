import {uiLocale, uiText} from "../shared/i18n.js";
import {node, option} from "../shared/dom.js";

export function access(source) {
  if (source.paused) return uiText("Приостановлен");
  if (source.cooldown > 0) return uiText("Защитная пауза");
  return uiText("Включён");
}

export function badge(source) {
  const held = source.paused || source.cooldown > 0;
  return node("span", "gateway-badge" + (held ? " is-held" : ""), access(source));
}

export function stat(caption, value) {
  const pair = node("div");
  pair.append(node("dt", "", caption), node("dd", "", value.toLocaleString(uiLocale)));
  return pair;
}

export function activity(source) {
  const block = node("section", "gateway-activity");
  const values = node("dl");
  values.append(stat(uiText("Допущено"), source.allowed), stat(uiText("Отклонено"), source.denied),
    stat(uiText("С ошибкой"), source.errors));
  block.append(node("h3", "", uiText("За 24 часа")), values);
  return block;
}

function budget(label, value, limit) {
  const row = node("div", "gateway-meter");
  const meter = node("meter");
  meter.min = 0;
  meter.max = limit;
  meter.value = Math.min(value, limit);
  meter.setAttribute("aria-label", label);
  const caption = value.toLocaleString(uiLocale) + " / " + limit.toLocaleString(uiLocale);
  row.append(node("span", "", label), node("strong", value >= limit ? "gateway-warning" : "", caption), meter);
  return row;
}

export function groupLimits(group, members) {
  const block = node("section", "gateway-section");
  const heading = node("h3", "", uiText("Группа нагрузки"));
  heading.append(" ", node("code", "", group.id));
  const usage = node("div", "gateway-usage");
  usage.append(budget(uiText("В работе"), group.active, group.concurrency),
    budget(uiText("Запросы за минуту"), group.calls, group.perMinute),
    budget(uiText("Единицы за минуту"), group.units, group.unitsPerMinute));
  block.append(heading, usage, node("p", "muted", uiText("Общий лимит для всех сеансов · ") + members.join(", ")));
  if (group.active >= group.concurrency || group.calls >= group.perMinute || group.units >= group.unitsPerMinute) {
    block.append(node("p", "gateway-warning", uiText("Лимит группы достигнут. Новые запросы будут отклонены, пока не освободится ресурс.")));
  }
  return block;
}

function seconds(value) {
  if (!value) return "—";
  return value % 60 ? value + uiText(" с") : (value / 60) + uiText(" мин");
}

export function permissions(source) {
  const block = node("section", "gateway-section");
  const head = node("h3", "", uiText("Инструменты профиля") + " · " + source.tools.length);
  const list = node("ul", "gateway-rules");
  for (const item of source.tools) {
    const row = node("li");
    const facts = node("dl");
    facts.append(stat(uiText("Вес, ед."), item.cost), stat(uiText("Тайм-аут"), seconds(item.timeout)),
      stat(uiText("Окно"), seconds(item.maxWindow)), stat(uiText("Строки"), item.maxRows || "—"));
    row.append(node("code", "", source.id + "__" + item.name), facts);
    list.append(row);
  }
  block.append(head, list, node("p", "muted",
    uiText("Вес определяет расход бюджета на запрос. Прочерк означает, что отдельный предел не указан.")));
  return block;
}

const reasons = new Map([
  ["paused", uiText("Источник приостановлен")],
  ["cooldown", uiText("Защитная пауза")],
  ["concurrency", uiText("Все места заняты")],
  ["rate", uiText("Лимит запросов в минуту")],
  ["budget", uiText("Исчерпан бюджет")],
  ["session_budget", uiText("Исчерпан бюджет сеанса")],
  ["duplicate", uiText("Такой запрос уже выполняется")],
  ["retry_limit", uiText("Достигнут предел повторов")],
  ["policy", uiText("Запрещено правилами")],
  ["schema", uiText("Схема изменилась")],
  ["arguments", uiText("Недопустимые параметры")],
  ["window", uiText("Слишком большой интервал")],
  ["rows", uiText("Слишком много строк")],
  ["scope", uiText("Вне разрешённой области")],
  ["query", uiText("Недопустимое выражение")],
  ["upstream", uiText("Ошибка источника")],
  ["timeout", uiText("Время ожидания истекло")],
  ["response_size", uiText("Слишком большой ответ")],
  ["redaction", uiText("Не удалось скрыть данные")],
  ["cancelled", uiText("Запрос отменён")],
  ["confirmation_required", uiText("Требуется подтверждение")],
  ["confirmation_queue_full", uiText("Разберите ожидающие заявки на подтверждение")],
  ["queue_full", uiText("Очередь выполнения занята")],
  ["queue_timeout", uiText("Истекло ожидание в очереди")],
  ["conflict", uiText("Конфликт версий")],
  ["unavailable", uiText("Сеанс недоступен")],
  ["stale_profile", uiText("Профиль изменился")],
  ["cached", uiText("Ответ из кеша")]
]);
const outcomes = new Map([
  ["ok", uiText("Успех")], ["denied", uiText("Отклонено")], ["sent", uiText("Отправлено")],
  ["unknown", uiText("Исход неизвестен")], ["refused", uiText("Отказ операции")], ["reviewed", uiText("Сверено")],
  ["error", uiText("Ошибка")]
]);

function filterOutcomes(list, counts) {
  const control = node("select");
  control.setAttribute("aria-label", uiText("Результат операции"));
  control.append(option("", uiText("Все события") + " · " + list.childElementCount));
  for (const [key, count] of counts) control.append(option(key, outcomes.get(key) + " · " + count));
  control.addEventListener("change", () => {
    for (const row of list.children) row.hidden = Boolean(control.value && row.dataset.outcome !== control.value);
  });
  return control;
}

export function journal(events) {
  const block = node("section", "gateway-section");
  const heading = node("div", "gateway-log-head");
  heading.append(node("h3", "", uiText("Журнал источника")));
  block.append(heading, node("p", "muted",
    uiText("События среди последних 30 за сутки. Время местное. Параметры и ответы скрыты.")));
  if (!events.length) {
    block.append(node("p", "", uiText("Событий в этой выборке нет.")));
    return block;
  }
  const list = node("ol", "gateway-events");
  const counts = new Map();
  for (const event of events) {
    const row = node("li");
    const stamp = new Date(event.time);
    const time = node("time", "", stamp.toLocaleTimeString(uiLocale, {hour12:false}));
    time.dateTime = event.time;
    time.title = stamp.toLocaleString(uiLocale);
    const outcome = outcomes.has(event.outcome) ? event.outcome : "error";
    row.dataset.outcome = outcome;
    counts.set(outcome, (counts.get(outcome) || 0) + 1);
    const result = node("span", "gateway-result", outcomes.get(outcome));
    if (reasons.has(event.reason)) result.append(node("span", "", reasons.get(event.reason)));
    row.append(time, node("code", "", event.tool), result,
      node("span", "muted", event.durationMs + uiText(" мс")));
    list.append(row);
  }
  if (counts.size > 1) heading.append(filterOutcomes(list, counts));
  block.append(list);
  return block;
}
