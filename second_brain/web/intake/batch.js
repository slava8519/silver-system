import {uiText} from "../shared/i18n.js";
import {isConflictError} from "../shared/conflict.js";
import {rememberFocus, restoreFocus} from "../shared/dom.js";
import {renderPager} from "../shared/pager.js";
import {showToast} from "../shared/toast.js";
import {cardQuestion} from "./card-question.js";
import {inboxNavigation} from "./inbox-nav.js";

const projectFields = {
  status: uiText("Статус"), due: uiText("Срок"), next_step: uiText("Следующий шаг"),
  event: uiText("События проекта"), summary: uiText("Коротко по событиям проекта")
};
const directionFields = {
  event: uiText("События направления"), summary: uiText("Коротко по событиям направления"),
  desk: uiText("Пункты «На столе»"), next_step: uiText("Следующий шаг")
};
const personScopes = {shared: uiText("Для общего поиска"), personal: uiText("Личные сведения")};
const titles = {triage: uiText("Вопросы и технические проверки"), rules: uiText("Правила направлений")};
const pageSize = 10;

function isTechnicalTriage(item) {
  return item.triageKind === "technical" || (!item.triageKind && Boolean(item.reasonCode));
}

function describeRule(helpers, rule) {
  const {node, notice} = helpers;
  const summary = node("div", "batch-rule-text");
  if (rule.error) {
    summary.append(notice(rule.error), node("p", "muted", uiText("Исправьте файл правила в Obsidian и обновите страницу.")), node("code", "record-path", rule.path));
    return summary;
  }
  if (!rule.revision) {
    summary.append(node("p", "muted", uiText("Действуют настройки по умолчанию.")));
  }
  const values = node("dl", "batch-policy");
  for (const [label, keys, names, empty] of [
    [uiText("Проект"), rule.project_fields, projectFields, uiText("Обновления отключены")],
    [uiText("Направление"), rule.direction_fields || [], directionFields, uiText("Обновления отключены")],
    [uiText("Карточки людей"), rule.person_visibilities, personScopes, uiText("Запись отключена")]
  ]) {
    const row = node("div");
    row.append(node("dt", "", label), node("dd", "", keys.map(key => names[key] || key).join(", ") || empty));
    values.append(row);
  }
  const zeroRow = node("div");
  zeroRow.append(
    node("dt", "", uiText("Готовность 0% без данных")),
    node("dd", "", rule.allow_zero_without_data ? uiText("Разрешено") : uiText("Запрещено")),
  );
  values.append(zeroRow);
  summary.append(node("p", "batch-instructions", rule.instructions), values);
  return summary;
}

function checkboxGroup(node, label, name, labels, selected) {
  const box = node("fieldset", "batch-options");
  box.append(node("legend", "", label));
  for (const [key, caption] of Object.entries(labels)) {
    const check = node("input");
    check.type = "checkbox";
    check.name = name;
    check.value = key;
    check.checked = selected.includes(key);
    const choice = node("label");
    choice.append(check, caption);
    box.append(choice);
  }
  return box;
}

function ruleCard(helpers, rule, pageOffset, saved = false) {
  const {node, link, button, labelled, notice, api, recordURL} = helpers;
  const card = node("article", "work-panel batch-card");
  const heading = node("h2", "work-heading");
  heading.append(link(rule.title, recordURL(rule.direction), "batch-heading-link"));
  card.append(heading, describeRule(helpers, rule));
  if (rule.error) return card;
  const details = node("details", "batch-editor");
  const toggle = node("summary", "text-link", rule.revision ? uiText("Изменить правило") : uiText("Настроить правило"));
  const form = node("form", "fact-correction");
  const instructions = node("textarea");
  instructions.name = "instructions";
  instructions.rows = 3;
  instructions.required = true;
  instructions.value = rule.instructions;
  const fields = checkboxGroup(node, uiText("Что можно записать в проект"), "project_fields", projectFields, rule.project_fields);
  const eventCheck = fields.querySelector('input[value="event"]');
  const summaryCheck = fields.querySelector('input[value="summary"]');
  summaryCheck.addEventListener("change", () => {
    if (summaryCheck.checked) eventCheck.checked = true;
  });
  eventCheck.addEventListener("change", () => {
    if (!eventCheck.checked) summaryCheck.checked = false;
  });
  const dirFields = checkboxGroup(node, uiText("Что можно записать в направление"), "direction_fields", directionFields, rule.direction_fields || []);
  const dirEventCheck = dirFields.querySelector('input[value="event"]');
  const dirSummaryCheck = dirFields.querySelector('input[value="summary"]');
  dirSummaryCheck.addEventListener("change", () => {
    if (dirSummaryCheck.checked) dirEventCheck.checked = true;
  });
  dirEventCheck.addEventListener("change", () => {
    if (!dirEventCheck.checked) dirSummaryCheck.checked = false;
  });
  const scopes = checkboxGroup(node, uiText("Что можно сохранить о людях"), "person_visibilities", personScopes, rule.person_visibilities);
  const allowZeroBox = node("fieldset", "batch-options");
  allowZeroBox.append(node("legend", "", uiText("Оценка готовности")));
  const allowZeroCheck = node("input");
  allowZeroCheck.type = "checkbox";
  allowZeroCheck.name = "allow_zero_without_data";
  allowZeroCheck.value = "true";
  allowZeroCheck.checked = Boolean(rule.allow_zero_without_data);
  const allowZeroLabel = node("label");
  allowZeroLabel.append(allowZeroCheck, uiText("Разрешать 0% готовности без данных о работе"));
  allowZeroBox.append(allowZeroLabel);
  const save = node("button", "button button-primary", uiText("Сохранить правило"));
  save.type = "submit";
  const feedback = node("div", "editor-feedback");
  feedback.setAttribute("aria-live", "polite");
  form.append(labelled(uiText("Как распознать и разобрать материал"), instructions), fields, dirFields, scopes, allowZeroBox, feedback, save);
  details.append(toggle, form);
  card.append(details);
  if (saved) {
    const message = node("p", "intake-success", uiText("Правило сохранено."));
    message.setAttribute("role", "status");
    card.append(message);
    showToast(uiText("Правило сохранено."), {kind: "ok", doc: card.ownerDocument || globalThis.document});
  }
  let revision = rule.revision;
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (save.disabled) return;
    const data = new FormData(form);
    const previousFocus = rememberFocus(form);
    form.inert = save.disabled = true;
    feedback.replaceChildren();
    try {
      const result = await api("inbox/rule", {direction: rule.direction, instructions: instructions.value.trim(),
        project_fields: data.getAll("project_fields"), direction_fields: data.getAll("direction_fields"),
        person_visibilities: data.getAll("person_visibilities"), allow_zero_without_data: Boolean(allowZeroCheck.checked),
        expected_revision: revision});
      const updated = ruleCard(helpers, result, pageOffset, true);
      card.replaceWith(updated);
      restoreFocus(updated.querySelector("summary"), {container: updated, afterFrame: true});
    } catch (error) {
      feedback.append(notice(error.message));
      if (!isConflictError(error)) { save.disabled = false; return; }
      try {
        const result = await api("inbox/rules?offset=" + pageOffset + "&limit=" + pageSize);
        const latest = result.items.find(row => row.direction === rule.direction);
        if (!latest) {
          feedback.append(node("p", "muted", uiText("Направление больше не находится на этой странице. Откройте список правил заново.")));
          return;
        }
        feedback.append(node("strong", "", uiText("Текущие правила в файле")), describeRule(helpers, latest),
          button(uiText("Сверил с файлом — продолжить"), "button button-secondary", () => {
            revision = latest.revision;
            feedback.replaceChildren(node("p", "muted", uiText("Проверьте текст и разрешения перед сохранением.")));
            save.disabled = false;
            instructions.focus();
          }));
      } catch (readError) { feedback.append(notice(readError.message)); save.disabled = false; }
    } finally {
      form.inert = false;
      if (form.isConnected) {
        feedback.scrollIntoView?.({block: "nearest"});
        restoreFocus(previousFocus, {container: form, fallback: () => feedback.querySelector("button") || instructions});
      }
    }
  });
  return card;
}

function triageCard(helpers, item) {
  const {node, link, button, labelled, notice, api} = helpers;
  const card = node("article", "work-panel batch-card");
  const location = node("div", "batch-source");
  location.append(node("span", "record-path", item.path));
  if (item.line > 0) {
    const orig = "/original/" + encodeURIComponent(item.revision) + "?start=" + encodeURIComponent(item.line);
    location.append(link(uiText("Оригинал · строка ") + item.line, orig, "text-link"));
  } else if (item.source_path && !/\.(?:md|txt)$/i.test(item.source_path)) {
    location.append(link(uiText("Скачать исходный файл"), "/attachment/" + encodeURIComponent(item.revision), "text-link"));
  } else if (item.source_path) {
    location.append(node("span", "record-path", item.source_path));
  }
  card.append(location, node("h2", "work-heading", item.reason));
  if (item.quote) card.append(node("blockquote", "intake-quote", item.quote));
  if (item.status === "damaged") {
    card.append(node("p", "muted", uiText("Проверьте квитанцию разбора в Obsidian и обновите страницу.")), node("code", "record-path", item.receipt_path));
    return card;
  }
  if (isTechnicalTriage(item)) {
    card.append(node("strong", "", uiText("Техническая проверка ИИ")));
    if (item.reasonCode) card.append(node("code", "record-path", item.reasonCode));
    const message = item.applying
      ? uiText("Повтор записи начат.")
      : item.retryStopped
        ? uiText("Повтор остановлен после повторяющихся сбоев. Попросите ИИ пересмотреть шаг.")
        : item.retryable === false
          ? uiText("Автоматический повтор невозможен. Уточнение владельца не требуется.")
          : uiText("Попросите ИИ сверить фрагмент и повторить запись. Уточнение владельца не требуется.");
    card.append(node("p", "muted", message));
    return card;
  }
  const answer = node("div", "batch-reply");
  card.append(answer);

  function show(saved, focus = false) {
    const state = node("p", "intake-success", saved.applying ? uiText("Разбор начат") : uiText("Уточнение для следующего разбора"));
    state.setAttribute("role", "status");
    answer.replaceChildren(state, node("p", "", saved.clarification));
    if (!saved.applying) {
      const edit = button(uiText("Исправить уточнение"), "button button-secondary", () => editAnswer(saved));
      answer.append(edit);
      if (focus) restoreFocus(edit, {container: answer, afterFrame: true});
    } else if (focus) {
      state.tabIndex = -1;
      restoreFocus(state, {container: card, afterFrame: true});
    }
  }
  function editAnswer(saved) {
    const form = node("form", "batch-answer");
    const input = node("input");
    input.name = "clarification";
    input.value = saved?.clarification || "";
    input.required = true;
    const save = node("button", "button button-secondary", saved ? uiText("Сохранить исправление") : uiText("Передать уточнение"));
    save.type = "submit";
    const feedback = node("div", "editor-feedback");
    feedback.setAttribute("aria-live", "polite");
    form.append(labelled(uiText("Ваше уточнение"), input), feedback, save);
    const cancel = saved && button(uiText("Отменить"), "button button-secondary", () => show(saved, true));
    if (cancel) form.append(cancel);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (save.disabled) return;
      const clarification = input.value.trim();
      if (!clarification) { feedback.replaceChildren(notice(uiText("Введите уточнение."))); input.focus(); return; }
      const previousFocus = rememberFocus(form);
      form.inert = input.readOnly = save.disabled = true;
      if (cancel) cancel.disabled = true;
      feedback.replaceChildren();
      try {
        const result = await api("inbox/resolve", {id: item.id, clarification, revision: saved?.clarification_revision});
        show(result, true);
      } catch (error) {
        feedback.append(notice(error.message));
        feedback.scrollIntoView?.({block: "nearest"});
      } finally {
        form.inert = input.readOnly = save.disabled = false;
        if (cancel) cancel.disabled = false;
        if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: input});
      }
    });
    answer.replaceChildren(form);
    if (saved) input.focus();
  }
  if (item.status === "ready") show(item);
  else editAnswer();
  return card;
}

async function renderBatchPage(helpers, view, vault, mode, params) {
  const {node, link, section, api, pageHead} = helpers;
  const raw = Number(params.get("offset"));
  const offset = Number.isSafeInteger(raw) && raw >= 0 ? raw : 0;
  const archive = mode === "triage" && params.get("resolved") === "1";
  const filter = archive ? "&resolved=1" : "";
  const queueURL = (start = 0) => "#inbox?view=" + mode + filter + (start ? "&offset=" + start : "");
  const title = archive ? uiText("Завершённые вопросы") : titles[mode];
  view.append(pageHead(vault + uiText(" · Входящие"), title), inboxNavigation(helpers, mode));
  const {items, total, truncated, resolvedTotal} = await api("inbox/" + mode + "?offset=" + offset + "&limit=" + pageSize + filter);
  const completed = link(uiText("Завершённые вопросы"), "#inbox?view=triage&resolved=1", "text-link");
  if (archive) view.append(link(uiText("К текущим вопросам"), "#inbox?view=triage", "text-link"));
  else if (mode === "triage" && (resolvedTotal || items.some(item => item.kind === "card_question"))) {
    completed.hidden = !resolvedTotal;
    view.append(completed);
  }
  if (mode === "triage" && items.some(item => item.kind !== "card_question" && !isTechnicalTriage(item) && item.status !== "damaged")) {
    view.append(node("p", "batch-lede", uiText("Откройте исходную строку и добавьте недостающие сведения. Codex учтёт ваш ответ в следующий раз, когда вы попросите разобрать всё новое.")));
  }
  for (const item of items) {
    if (item.kind === "card_question") view.append(cardQuestion(helpers, item, () => { completed.hidden = false; }));
    else view.append(mode === "triage" ? triageCard(helpers, item) : ruleCard(helpers, item, offset));
  }
  if (!items.length) {
    const empty = section(offset ? uiText("Страница пуста") : archive ? uiText("Нет завершённых вопросов")
      : mode === "triage" ? uiText("Нет открытых вопросов по материалам") : uiText("Пока нет направлений"));
    if (offset) empty.append(link(uiText("К началу списка"), queueURL(), "text-link"));
    else if (mode === "rules") empty.append(link(uiText("Создать направление"), "#new/direction", "text-link"));
    else if (!archive) empty.append(node("p", "muted", uiText("Здесь появятся вопросы по входящим материалам и расхождениям между карточками.")));
    view.append(empty);
  }
  if (items.length && (offset || truncated)) {
    const nav = renderPager({
      offset,
      limit: pageSize,
      total,
      shown: items.length,
      hasPrev: offset > 0,
      hasNext: truncated,
      prevLabel: uiText("Предыдущая страница"),
      nextLabel: uiText("Следующая страница"),
      prevHref: queueURL(Math.max(0, offset - pageSize)),
      nextHref: queueURL(offset + items.length),
      rangeText: (offset + 1) + "–" + (offset + items.length) + uiText(" из ") + total,
      navClass: "pager",
      buttonClass: "text-link",
      rangeClass: "pager-range",
      nodeFn: node,
      linkFn: link
    });
    if (nav) view.append(nav);
  }
}

export function batchViews(helpers) {
  return {page: (view, vault, mode, params) => renderBatchPage(helpers, view, vault, mode, params)};
}
