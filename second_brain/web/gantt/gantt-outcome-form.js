import {uiText} from "../shared/i18n.js";
import {editorDialogOpen, openEditorDialog, rememberFocus, restoreFocus} from "../shared/editor-dialog.js";
import {renderConflictAction} from "../shared/conflict.js";
import {isoDay, todayDay, dateText} from "./gantt-axis.js";
import {outcomeOwner, outcomeParts, quarterLabel, agreedDates, dueMoved, deliveryLabel} from "./gantt-outcomes.js";
import {evidence} from "./gantt-detail-facts.js";
import {customerFields, openTransfer} from "./delivery-transfer.js";
import {resultURL} from "./gantt-okr-values.js";

export function appendGroupOutcome(ui, facts, actions, group, settings, readOnly) {
  if (!["objective", "key_result"].includes(group.kind)) return;
  const key = (group.kind === "objective" ? "objective/" : "result/") + group.id;
  const owner = outcomeOwner(settings.plan, key);
  if (!owner) return;
  const outcome = owner.outcome;
  if (outcome) {
    const {label, status} = outcomeParts({...outcome, awaitingAcceptance:group.progress?.awaitingAcceptance}, null);
    const type = outcome.mode === "deadline" ? uiText("Сдача к сроку") : uiText("Метрика");
    facts.querySelector(".gantt-facts").append(ui.node("dt", "", uiText("Результат")),
      ui.node("dd", "", [type, label, status].filter(Boolean).join(" · ")));
  }
  if (readOnly || settings.presenting) return;
  const edit = ui.button(uiText("Тип результата и срок"), "gantt-action gantt-edit-outcome",
    () => openOutcome(ui, settings.plan, key, edit, settings.refresh));
  edit.setAttribute("aria-haspopup", "dialog");
  actions.prepend(edit);
}

function historyList(ui, form, outcome) {
  const rows = outcome.history || [];
  if (!rows.length) return;
  const history = ui.node("details", "gantt-metric-history");
  history.append(ui.node("summary", "", uiText("История результата") + " · " + rows.length));
  for (const entry of [...rows].reverse()) {
    const item = ui.node("article");
    const {label, status} = outcomeParts(entry, entry.changedOn);
    item.append(ui.node("strong", "", dateText(entry.changedOn) + " · " +
      (entry.mode === "metric" ? uiText("Метрика") : uiText("Сдача к сроку"))));
    if (label || status) item.append(ui.node("div", "", [label, status].filter(Boolean).join(" · ")));
    if (entry.reason) item.append(ui.node("p", "", entry.reason));
    if (entry.sources?.length) item.append(evidence(ui, null, entry));
    history.append(item);
  }
  form.append(history);
}

function dueInputs(ui, form, current, isResult) {
  const {node, option, labelled} = ui;
  const fields = node("div", "outcome-fields");
  const start = isResult ? node("input") : null;
  if (start) {
    start.type = "date";
    start.name = "start";
    start.value = current.start || "";
    fields.append(labelled(uiText("Плановое начало"), start));
  }
  const kind = node("select");
  kind.name = "precision";
  kind.append(option("date", uiText("Точная дата")), option("quarter", uiText("Квартал")));
  if (isResult) kind.append(option("month", uiText("Месяц сдачи")));
  kind.value = current.dueMonth ? "month" : current.dueQuarter ? "quarter" : "date";
  const month = node("input");
  month.type = "month";
  month.name = "dueMonth";
  month.value = current.dueMonth || current.proposedMonth || current.due?.slice(0,7) || "";
  const monthBox = labelled(uiText("Месяц сдачи"), month);
  const due = node("input");
  due.type = "date";
  due.name = "due";
  due.value = current.due || "";
  const year = node("input");
  year.type = "number";
  year.name = "year";
  year.min = "1";
  year.max = "9999";
  year.value = (current.dueQuarter || current.due || isoDay(todayDay())).slice(0, 4);
  const quarter = node("select");
  quarter.name = "quarter";
  quarter.append(option("", uiText("Выбрать")));
  for (let n = 1; n <= 4; n++) quarter.append(option("Q" + n, quarterLabel("2000-Q" + n).slice(0, -5)));
  quarter.value = current.dueQuarter?.slice(-2) || "";
  const calendar = labelled(uiText("Согласованный срок"), due);
  const y = labelled(uiText("Год"), year);
  const q = labelled(uiText("Квартал"), quarter);
  fields.append(labelled(uiText("Срок"), kind), calendar, q, y);
  if (isResult) fields.append(monthBox);
  form.append(fields);
  return () => {
    const period = kind.value === "quarter";
    const byMonth = kind.value === "month";
    month.disabled = monthBox.hidden = !byMonth;
    month.required = byMonth;
    year.required = quarter.required = period;
    calendar.hidden = due.disabled = period || byMonth;
    y.hidden = q.hidden = year.disabled = quarter.disabled = !period;
    const dueQuarter = period && quarter.value ? year.value.padStart(4, "0") + "-" + quarter.value : null;
    const dates = {due: due.disabled ? null : due.value || null, dueQuarter};
    if (byMonth) dates.dueMonth = month.value;
    else if (current.dueMonth && !dates.due && !dueQuarter) dates.clearDeadline = true;
    if (!start) return dates;
    const lastDay = {Q1:"03-31", Q2:"06-30", Q3:"09-30", Q4:"12-31"};
    start.max = dueQuarter ? dueQuarter.slice(0, 5) + lastDay[quarter.value] : dates.due || "";
    due.min = start.value;
    month.min = start.value.slice(0,7);
    return {...dates, start:start.value || null};
  };
}

function outcomeFields(ui, form, plan, key, current) {
  const {node, option, labelled} = ui;
  const mode = node("select");
  mode.name = "mode";
  mode.append(option("metric", uiText("Метрика")), option("deadline", uiText("Сдача к сроку")));
  mode.value = current.mode || (plan.metrics?.some(m => m.ownerKey === key) ? "metric" : "deadline");
  const hint = node("p", "gantt-form-hint");
  if (current.proposedMonth) {
    const suggested = node("div", "delivery-proposal");
    suggested.append(node("strong", "", uiText("На подтверждении") + " · " + deliveryLabel(current.proposedMonth)));
    if (current.proposalReason) suggested.append(node("p", "", current.proposalReason));
    if (current.proposalSources?.length) suggested.append(evidence(ui, null, {sources:current.proposalSources}));
    form.append(suggested);
  }
  form.append(labelled(uiText("Как оцениваем результат"), mode), hint);
  const readDue = dueInputs(ui, form, current, key.startsWith("result/"));
  const done = node("input");
  done.name = "completed";
  done.type = "date";
  done.max = isoDay(todayDay());
  done.value = current.completed || "";
  const flag = node("input");
  flag.type = "checkbox";
  flag.name = "confirmedOnTime";
  flag.checked = Boolean(current.confirmedOnTime);
  const confirm = node("label", "outcome-check");
  confirm.append(flag, node("span", "", uiText("Выполнение в срок подтверждено без точных дат")));
  const reason = node("input");
  reason.type = "text";
  reason.name = "reason";
  reason.maxLength = 600;
  const preview = node("p", "outcome-preview");
  preview.setAttribute("aria-live", "polite");
  const reasonBox = labelled(uiText("Основание"), reason);
  const doneBox = labelled(uiText("Дата выполнения"), done);
  form.append(doneBox, confirm, preview, reasonBox);
  const customer = key.startsWith("result/") ? customerFields(ui, form) : () => ({});
  function update() {
    const dates = readDue();
    const from = current.due || current.dueMonth || current.dueQuarter;
    const target = dates.due || dates.dueMonth || dates.dueQuarter;
    const shift = from && from !== target;
    const metric = mode.value === "metric";
    doneBox.hidden = done.disabled = metric;
    confirm.hidden = metric || Boolean(done.value);
    const values = {mode:mode.value, ...dates, completed:metric ? null : done.value || null,
      confirmedOnTime:!confirm.hidden && flag.checked};
    const next = {...values, previousDue:current.due, previousMonth:current.dueMonth, previousQuarter:current.dueQuarter};
    if (!dueMoved(next)) {
      next.previousDue = current.previousDue;
      next.previousMonth = current.previousMonth;
      next.previousQuarter = current.previousQuarter;
    }
    const today = isoDay(todayDay());
    hint.textContent = mode.value === "deadline" ? uiText("Срок и факт задаются отдельно от готовности работ. Замеры остаются видны.")
      : uiText("В отчёте видны замеры. Согласованный срок можно добавить отдельно.");
    if (metric && key.startsWith("objective/")) {
      hint.textContent += " " + uiText("Метрики отображаются под КР независимо от уровня расчёта.");
    }
    const decision = customer();
    if (current.due && dates.dueMonth) hint.textContent += " " + uiText("Точная дата останется в истории. Новый срок будет известен до месяца.");
    reason.required = Boolean(decision.customerDecision || (shift && !dates.dueMonth) || values.confirmedOnTime && !current.confirmedOnTime);
    reasonBox.querySelector("span").textContent = reason.required ? uiText("Основание изменения") : uiText("Основание (необязательно)");
    const display = outcomeParts(next, today);
    preview.hidden = !shift && !display.label && !display.status;
    preview.textContent = shift && !target ? uiText("Снять срок") + " · " + agreedDates({...current,previousDue:null,previousQuarter:null}, today)
      : [display.label, display.status].filter(Boolean).join(" · ");
    return {...values, ...decision, reason:reason.value.trim()};
  }
  form.addEventListener("change", update);
  form.addEventListener("input", update);
  update();
  return update;
}

export function openOutcome(ui, plan, key, trigger, onSave) {
  const owner = outcomeOwner(plan, key);
  if (!owner || plan.status === "closed" || editorDialogOpen()) return;
  const {node, button} = ui;
  const form = node("form", "gantt-form dialog-form gantt-metric-form outcome-form");
  const current = owner.outcome || {};
  const values = outcomeFields(ui, form, plan, key, current);
  if (current.proposedMonth) {
    const accept = button(uiText("Подтвердить месяц"), "button button-secondary", () => {
      form.elements.precision.value = "month";
      form.elements.dueMonth.value = current.proposedMonth;
      values();
      form.requestSubmit();
    });
    accept.dataset.control = "confirm-month";
    form.querySelector(".delivery-proposal").append(accept);
  }
  if (key.startsWith("result/")) {
    form.append(button(uiText("Перенести КР"), "gantt-action delivery-transfer", () =>
      dialog.requestClose(() => openTransfer(ui, plan, owner, trigger, onSave))));
    form.append(button(uiText("Критерии и замеры"), "gantt-action", () =>
      dialog.requestClose(() => ui.go(resultURL(owner.id, plan.id, "criteria")))));
  }
  historyList(ui, form, current);
  const errorBox = node("div");
  errorBox.setAttribute("role", "alert");
  const actions = node("div", "work-tools");
  const save = node("button", "button button-primary", uiText("Сохранить"));
  save.type = "submit";
  actions.append(save, button(uiText("Отмена"), "button button-secondary", () => dialog.requestClose()));
  form.append(errorBox, actions);
  const dialog = openEditorDialog({title:uiText("Тип результата и срок"), context:owner.title,
    trigger, content:form, size:"compact", isBusy:() => save.disabled});
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (save.disabled) return;
    const draft = values();
    if (!form.reportValidity()) return;
    if (!draft.reason && Object.entries(draft).every(([k, v]) => k === "reason" || v === (current[k] ?? null))) {
      dialog.close();
      return;
    }
    const previousFocus = rememberFocus(form);
    save.disabled = form.inert = true;
    errorBox.replaceChildren();
    try {
      await ui.api("plan/outcome", {id:plan.id, ownerKey:key, revision:plan.revision, ...draft});
      dialog.close();
      await onSave(uiText("Настройки результата сохранены."));
    } catch (error) {
      renderConflictAction(errorBox, error, {
        reloadLabel:uiText("Перечитать данные"), buttonClass:"text-link", noticeFn:ui.notice, buttonFn:ui.button,
        onReload:() => dialog.requestClose(() => ui.go(location.hash)),
      });
      errorBox.scrollIntoView?.({block: "nearest"});
    } finally {
      save.disabled = form.inert = false;
      if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => errorBox.querySelector("button") || save});
    }
  });
}
