import {uiLocale, uiText} from "../shared/i18n.js";
import {renderConflictAction} from "../shared/conflict.js";
import {rememberFocus, restoreFocus} from "../shared/dom.js";

const statuses = {
  open: uiText("Нужен ответ"), deferred: uiText("Отложено"), ready: uiText("Ответ сохранён"),
  stale: uiText("Нужна сверка"), resolved: uiText("Завершено")
};
const actions = {
  ask: uiText("Вопрос задан"), defer: uiText("Вопрос отложен"), resume: uiText("Вопрос возвращён"),
  answer: uiText("Ответ сохранён"), correct: uiText("Ответ исправлен"), review: uiText("Нужна сверка"),
  close: uiText("Закрыто без правок"), brief: uiText("Сводка обновлена"), forecast: uiText("Прогноз изменён"),
  append: uiText("Уточнение добавлено"), keep: uiText("Без изменений"), stale: uiText("Основания устарели")
};
const changes = {
  brief: uiText("Обновить «Коротко»"), forecast: uiText("Изменить прогноз"),
  clear: uiText("Снять прогноз"), append: uiText("Добавить уточнение")
};

function control({button}, action, label, handler) {
  const result = button(label, "button button-secondary", handler);
  result.dataset.action = action;
  return result;
}

function sourcePair({node, link, recordURL}, sources) {
  const pair = node("div", "card-question-sources");
  for (const source of sources) {
    const {id, type, title, path, revision, quote, changed} = source;
    const line = changed ? source.currentLine : source.line;
    const ref = changed ? source.currentRef : source.ref;
    const url = type === "task"
      ? "/source/" + encodeURIComponent(id) + "?" + new URLSearchParams({kind: "task", line, ref}) + "#cited-line"
      : recordURL(id, changed ? undefined : {line, revision});
    const box = node("div", "card-question-source");
    box.append(link(line ? title + uiText(" · строка ") + line : title, url, "text-link"),
      node("div", "record-path", path));
    if (changed) box.append(node("div", "muted", uiText("До правки · строка ") + source.line));
    box.append(node("blockquote", "intake-quote", quote));
    pair.append(box);
  }
  return pair;
}

function questionHistory(node, item, hidden) {
  const details = node("details", "card-question-history");
  const list = node("ol");
  for (const entry of item.history) {
    const row = node("li");
    const actor = entry.actor === "owner" ? uiText("Владелец") : uiText("ИИ");
    const date = new Date(entry.at).toLocaleString(uiLocale, {dateStyle: "medium", timeStyle: "short"});
    row.append(node("strong", "", actions[entry.action]), node("span", "muted", " · " + actor + " · " + date));
    if (!hidden && entry.text) row.append(node("p", "", resultText(item, entry)));
    if (!hidden && entry.change) row.append(node("p", "", describeChange(item.sources, entry.change)));
    list.append(row);
  }
  details.append(node("summary", "text-link", uiText("История вопроса")), list);
  return details;
}

function resultText(item, entry) {
  return entry.action === "forecast" && item.change?.value === null ? uiText("Прогноз снят") : entry.text;
}

function changeAction(change) {
  return change.action === "forecast" && change.value === null ? "clear" : change.action;
}

function targetLabel(sources, target) {
  const source = sources.find(entry => entry.id === target);
  if (!source) return target;
  return sources.some(entry => entry.id !== target && entry.title === source.title) ? source.path : source.title;
}

function describeChange(sources, change) {
  const label = changes[changeAction(change)] + " — " + targetLabel(sources, change.target);
  return change.value ? label + " · " + change.value : label;
}

function changeField(helpers, item, form) {
  const {node, option, labelled} = helpers;
  const select = node("select");
  select.name = "change";
  select.append(option("", uiText("Только ответ, без правок")));
  const choices = new Map();
  const saved = item.change && changeAction(item.change) + ":" + item.change.target;
  for (const source of item.sources) {
    if (!source.action) continue;
    const options = source.action === "forecast" ? ["forecast", "clear"] : [source.action];
    for (const action of options) {
      const key = action + ":" + source.id;
      choices.set(key, {action, target: source.id});
      select.append(option(key, changes[action] + " — " + targetLabel(item.sources, source.id)));
    }
  }
  if (!choices.size) return () => null;
  const field = node("div", "card-question-value");
  let value;
  function showValue() {
    field.replaceChildren();
    const action = choices.get(select.value)?.action;
    if (!action || action === "clear") return;
    value = node("input");
    value.name = "value";
    value.type = action === "forecast" ? "date" : "text";
    value.required = true;
    if (value.type === "text") {
      value.maxLength = 600;
      value.pattern = ".*\\S.*";
    }
    if (select.value === saved) value.value = item.change.value;
    const label = action === "forecast" ? uiText("Дата прогноза") :
      action === "brief" ? uiText("Новый текст «Коротко»") : uiText("Текст нового абзаца");
    field.append(labelled(label, value));
  }
  if (saved) select.value = saved;
  select.addEventListener("change", showValue);
  showValue();
  form.append(labelled(uiText("Что сделать при следующем разборе"), select), field);
  return () => {
    const choice = choices.get(select.value);
    if (!choice) return null;
    return choice.action === "clear" ? {action: "forecast", target: choice.target, value: null}
      : {...choice, value: value.value.trim()};
  };
}

function answerForm(helpers, item, submit, cancel) {
  const {node, labelled} = helpers;
  const form = node("form", "batch-answer");
  const input = node("input");
  input.name = "clarification";
  input.required = true;
  input.pattern = ".*\\S.*";
  input.maxLength = 1000;
  input.value = item.clarification || "";
  form.append(labelled(uiText("Ваш ответ"), input));
  const readChange = changeField(helpers, item, form);
  const buttons = node("div", "card-question-actions");
  const save = node("button", "button button-primary", cancel ? uiText("Сохранить исправление") : uiText("Сохранить ответ"));
  save.type = "submit";
  save.dataset.action = "answer";
  buttons.append(save);
  if (cancel) buttons.append(control(helpers, "cancel", uiText("Отменить"), cancel));
  else {
    const defer = control(helpers, "defer", uiText("Отложить"), () => submit("defer"));
    form.addEventListener("input", () => { defer.disabled = Boolean(input.value || form.elements.change?.value); });
    buttons.append(defer);
  }
  form.append(node("p", "muted", uiText("Карточки пока не изменятся. При запросе «Разбери всё новое» ИИ сверит источники и выполнит только выбранную правку.")), buttons);
  form.addEventListener("submit", event => {
    event.preventDefault();
    return submit("answer", {clarification: input.value.trim(), change: readChange()});
  });
  return form;
}

function savedAnswer({node}, item) {
  const box = node("div", "card-question-saved");
  box.append(node("strong", "", uiText("Ваш ответ")), node("p", "", item.clarification));
  if (item.status === "ready") box.append(node("p", "", item.change
    ? describeChange(item.sources, item.change) : uiText("Только ответ, без правок")));
  return box;
}

function outcomeBlock(node, item, hidden) {
  const box = node("div", "batch-reply card-question-outcome");
  const outcome = item.outcome;
  box.append(node("strong", "intake-success", actions[outcome.action]));
  if (!hidden) {
    if (outcome.targetId) box.append(node("p", "", targetLabel(item.sources, outcome.targetId)));
    if (outcome.text) box.append(node("p", "", resultText(item, outcome)));
  }
  return box;
}

function closeControl(helpers, submit) {
  const {node} = helpers;
  const area = node("div", "card-question-actions");
  const close = control(helpers, "close", uiText("Закрыть без правок"), () => {
    const cancel = control(helpers, "cancel", uiText("Отменить"), () => {
      area.replaceChildren(close);
      restoreFocus(close, {container: area});
    });
    area.replaceChildren(node("span", "", uiText("Закрыть вопрос и оставить обе карточки без изменений?")),
      control(helpers, "confirm-close", uiText("Закрыть вопрос"), () => submit("close")), cancel);
    restoreFocus(cancel, {container: area});
  });
  area.append(close);
  return area;
}

export function cardQuestion(helpers, item, onClosed) {
  const {node, api} = helpers;
  const card = node("article", "work-panel batch-card card-question");
  card.dataset.status = item.status;
  card.dataset.id = item.id;
  if (item.status === "damaged") {
    card.append(node("h2", "work-heading", uiText("Не удалось прочитать историю вопроса")),
      node("p", "muted", uiText("Проверьте журнал вопроса в Settings/State и обновите страницу.")),
      node("code", "record-path", item.id));
    return card;
  }
  const hidden = item.stale || item.status === "stale" || item.sources?.length !== 2;
  const resolved = item.status === "resolved";
  const status = node("div", "batch-source", uiText("Сверка карточек") + " · " + statuses[item.status]);
  status.tabIndex = -1;
  status.setAttribute("role", "status");
  const response = node("div", "batch-reply");
  const feedback = node("div", "editor-feedback");
  feedback.setAttribute("aria-live", "polite");
  async function submit(action, answer = {}) {
    if (card.inert) return;
    const previousFocus = rememberFocus(card);
    card.inert = true;
    feedback.replaceChildren();
    try {
      const saved = await api("inbox/resolve", {id: item.id, revision: item.revision, action, ...answer});
      const next = cardQuestion(helpers, saved, onClosed);
      card.replaceWith(next);
      restoreFocus(next.querySelector('[role="status"]'), {container: next, afterFrame: true});
      if (saved.status === "resolved") onClosed();
    } catch (error) {
      renderConflictAction(feedback, error, {
        onReload: () => location.reload(),
        noticeFn: helpers.notice,
        buttonFn: helpers.button,
      });
      feedback.scrollIntoView?.({block: "nearest"});
    } finally {
      card.inert = false;
      if (card.isConnected) {
        restoreFocus(previousFocus, {container: card, fallback: () => feedback.querySelector("button") || card.querySelector("input,button")});
      }
    }
  }
  function showSaved() {
    const edit = control(helpers, "edit", uiText("Исправить ответ"), () => {
      response.replaceChildren(answerForm(helpers, item, submit, showSaved));
      restoreFocus(response.querySelector("input"), {container: response});
    });
    response.replaceChildren(savedAnswer(helpers, item),
      node("p", "muted", uiText("Ответ ждёт разбора. Карточки пока не изменены. В чате напишите «Разбери всё новое».")), edit);
  }
  card.append(status);
  if (hidden) {
    card.append(node("h2", "work-heading", uiText("Основания устарели")),
      node("p", "muted", uiText("Карточки изменились или недоступны. Вопрос, выдержки и текст ответов скрыты.")));
  } else {
    card.append(node("h2", "work-heading", item.reason), sourcePair(helpers, item.sources));
    if (item.reviewReason && ["open", "deferred"].includes(item.status)) {
      card.append(node("p", "", uiText("Нужна сверка · ") + item.reviewReason));
    }
    if (item.status === "open") response.append(answerForm(helpers, item, submit, null));
    if (item.status === "ready") showSaved();
    if (item.status === "deferred") response.append(control(helpers, "resume", uiText("Вернуться к вопросу"), () => submit("resume")));
    if (resolved && item.clarification) response.append(savedAnswer(helpers, item));
    if (response.childElementCount) card.append(response);
  }
  if (resolved) card.append(outcomeBlock(node, item, hidden));
  else card.append(closeControl(helpers, submit));
  if (item.history?.length) card.append(questionHistory(node, item, hidden));
  card.append(feedback);
  return card;
}
