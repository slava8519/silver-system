import {uiLocale, uiText} from "../shared/i18n.js";
import {renderPager} from "../shared/pager.js";
import {icon} from "../shared/icons.js";
import {inboxNavigation} from "./inbox-nav.js";

const pageSize = 10;
const historyURL = (scope = {}, offset = 0) => "#inbox?" + new URLSearchParams({
  view: "history", ...scope, ...(offset ? {offset: String(offset)} : {})
});

const kinds = {
  project_event: uiText("Событие проекта"), direction_event: uiText("Событие направления"),
  direction_desk: uiText("На столе"), context: uiText("Контекст источника"),
  triage: uiText("Вопрос при разборе"), clarification: uiText("Уточнение"),
  sync: uiText("Сверка карточек"), fact: uiText("Сверка карточек"), date: uiText("Дата события"),
  route: uiText("Связь с исходным событием"),
  promotion: uiText("Авторство записи"), copy: uiText("Связь с исходным событием"),
  project: uiText("Проект"), direction: uiText("Направление"), task: uiText("Задача"),
  plan: uiText("План"), group: uiText("Группа плана"), key_result: uiText("Ключевой результат"),
  objective: uiText("Цель")
};

const changes = {
  added: uiText("Событие добавлено"), existing: uiText("Уже в истории"),
  linked: uiText("Видно через работу"), closed: uiText("План закрыт"),
  needs_review: uiText("Нужна сверка"), not_permitted: uiText("Запись запрещена правилами"),
  updated: uiText("Сводка обновлена"), manual_preserved: uiText("Сохранена ручная сводка"),
  newer_preserved: uiText("Сохранена текущая сводка")
};

function receiptLookup({node, button, labelled, go}, request) {
  const form = node("form", "work-tools history-lookup");
  const input = node("input");
  input.name = "request_id";
  input.required = true;
  input.maxLength = 128;
  input.value = request || "";
  const submit = button(uiText("Открыть квитанцию"), "button button-secondary");
  submit.type = "submit";
  form.append(labelled(uiText("ID запроса на исправление"), input), submit);
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (input.value.trim()) go(historyURL({request_id: input.value.trim()}));
  });
  return form;
}

function sourceRow({node, link}, item) {
  const row = link("", historyURL({source_id: item.sourceId}), "list-row record-row");
  const copy = node("div", "record-main");
  const title = item.path?.split("/").pop() || item.sourceId.slice(0, 16);
  const state = item.damaged ? uiText("Нужна сверка") : item.remaining ? uiText("Разбор продолжается") : uiText("Разбор завершён");
  const counts = [uiText("Событий · ") + item.events, uiText("Строк контекста · ") + item.context,
    uiText("Вопросов · ") + item.questions];
  copy.append(node("strong", "row-title", title), node("span", "record-path", counts.join("   ")));
  const badge = node("span", "type-icon type-note");
  badge.append(icon("file"));
  row.append(badge, copy, node("span", "record-side", state));
  row.title = item.sourceId;
  return row;
}

function cardStatus({node, link, recordURL}, item) {
  const row = node("li");
  const label = (kinds[item.kind] || item.kind) + " · " + item.id;
  const card = ["project", "direction"].includes(item.kind)
    ? link(label, recordURL(item.id), "text-link") : node("span", "", label);
  const status = [...new Set([changes[item.history], changes[item.summary]].filter(Boolean))];
  if (item.sources_added) status.push(uiText("Добавлено оснований · ") + item.sources_added);
  row.append(card, node("span", "record-path", status.join(" · ")));
  if (item.reason) row.append(node("p", "muted", item.reason));
  if (item.review?.summary) row.append(node("p", "", item.review.summary));
  return row;
}

function eventRow(helpers, item, sourceId) {
  const {node, link, recordURL} = helpers;
  const row = node("article", "work-panel batch-card");
  const head = node("div", "batch-source");
  head.append(node("strong", "", kinds[item.kind] || uiText("Запись истории")));
  if (sourceId && item.line > 0) {
    head.append(link(uiText("Оригинал · строка ") + item.line,
      "/original/" + encodeURIComponent(sourceId) + "?start=" + encodeURIComponent(item.line), "text-link"));
  }
  if (item.cardId) head.append(link(uiText("Открыть карточку"), recordURL(item.cardId), "text-link"));
  row.append(head);
  if (Object.hasOwn(item, "initialDate")) {
    row.append(node("p", "muted", item.initialDate ? uiText("Дата при разборе · ") + item.initialDate
      : uiText("При разборе дата не указана")));
  }
  if (item.date && item.date !== item.initialDate) {
    row.append(node("p", "", uiText("Дата события") + " · " + item.date));
  }
  if (item.kind === "date") row.append(node("p", "", (item.before || "—") + " → " + item.after));
  if (item.kind === "clarification" && item.author) {
    if (item.corrected) row.append(node("p", "muted", uiText("Авторство исправлено")));
    if (item.eligible) row.append(node("p", "muted", uiText("Авторство требует проверки")));
    else if (item.author === "ai") row.append(node("p", "muted", uiText("Уточнение ИИ")));
  }
  if (item.status === "needs_review") row.append(node("strong", "", changes.needs_review));
  if (item.reason) row.append(node("p", "batch-instructions", item.reason));
  if (item.items?.length) {
    const list = node("ul", "history-targets");
    for (const card of item.items) list.append(cardStatus(helpers, card));
    row.append(list);
  }
  return row;
}

function receiptStatus({node, link}, data) {
  const box = node("div", "batch-source");
  const undone = data.status === "undone";
  const status = undone ? uiText("Исправление отменено") : data.changed ? uiText("Исправление применено") : uiText("Без изменений");
  box.append(node("strong", "", status), node("span", "muted", new Date(undone ? data.undoneAt : data.at).toLocaleString(uiLocale)));
  for (const request of data.previous || []) {
    box.append(link(uiText("Предыдущая квитанция · ") + request, historyURL({request_id: request}), "text-link"));
  }
  return box;
}

export async function showIntakeHistory(helpers, view, vault, binding, params) {
  const {node, link, section, api, pageHead, notice} = helpers;
  const request = params.get("request_id");
  const source = request ? null : params.get("source_id");
  const scope = request ? {request_id: request} : source ? {source_id: source} : {};
  const raw = Number(params.get("offset"));
  const offset = Number.isSafeInteger(raw) && raw >= 0 ? raw : 0;
  const detail = request || source;
  const actions = detail ? [link(uiText("К списку источников"), historyURL(), "button button-secondary")] : [];
  view.append(pageHead(vault + uiText(" · Входящие"), uiText("История разбора"), ...actions), inboxNavigation(helpers, "history"));
  if (!source) {
    const lookup = node("details", "history-lookup-panel");
    lookup.open = Boolean(request);
    lookup.append(node("summary", "text-link", uiText("Найти квитанцию по ID")), receiptLookup(helpers, request));
    view.append(lookup);
  }
  const query = new URLSearchParams({
    action: request ? "history_receipt" : "history_sources", ...scope, offset: String(offset), limit: String(pageSize)
  });
  let data;
  try {
    data = await api("inbox/history?" + query, undefined, binding);
  } catch (error) {
    view.append(notice(error.message));
    return;
  }
  if (request) view.append(receiptStatus(helpers, data));
  if (source) view.append(node("code", "record-path", source));
  if (!data.items.length) {
    const empty = section(offset ? uiText("Страница пуста") : uiText("Записей пока нет"));
    if (offset) empty.append(link(uiText("К началу списка"), historyURL(scope), "text-link"));
    view.append(empty);
    return;
  }
  if (detail) {
    for (const item of data.items) view.append(eventRow(helpers, item, source));
  } else {
    const panel = section(uiText("Обработанные источники"));
    for (const item of data.items) panel.append(sourceRow(helpers, item));
    view.append(panel);
  }
  const pager = renderPager({
    offset, limit: pageSize, total: data.total, shown: data.items.length, truncated: data.truncated,
    prevHref: historyURL(scope, Math.max(0, offset - pageSize)),
    nextHref: historyURL(scope, data.nextOffset), nodeFn: node, linkFn: link
  });
  if (pager) view.append(pager);
}
