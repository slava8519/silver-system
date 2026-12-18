import {openOutcome} from "./gantt-outcome-form.js";
import {outcomeOwner, outcomeParts} from "./gantt-outcomes.js";
import {uiText} from "../shared/i18n.js";
import {isConflictError} from "../shared/conflict.js";
import {editorDialogOpen, openEditorDialog, rememberFocus, restoreFocus} from "../shared/editor-dialog.js";
import {markdownEditor} from "../shared/markdown-editor.js";
import {timelineDates, dateText, isoDay, todayDay} from "./gantt-axis.js";
import {appendRelated, readinessText} from "./gantt-detail-text.js";

export function openInspectorForm(ui, title) {
  const form = ui.node("form", "gantt-form dialog-form");
  form.setAttribute("aria-label", title);
  return form;
}

export function refreshInspector(ctx, message) {
  ctx.session.dialog.close();
  return ctx.settings.refresh(message);
}

/** @param {"compact" | "full"} [size] */
export function formActions(ctx, form, label, trigger, initialFocus, size = "compact") {
  const {ui, task, session} = ctx;
  const {node, button} = ui;
  const commands = node("div", "work-tools");
  const submit = node("button", "button button-primary", label);
  submit.type = "submit";
  commands.append(submit, button(uiText("Отменить"), "button button-secondary", () => session.dialog.requestClose()));
  const feedback = node("div", "gantt-form-feedback");
  feedback.setAttribute("aria-live", "polite");
  form.append(commands, feedback);
  session.dialog = openEditorDialog({
    title: form.getAttribute("aria-label"),
    context: task.title,
    trigger,
    content: form,
    size,
    initialFocus: initialFocus || form.querySelector("textarea, input, select"),
    isBusy: () => submit.disabled,
  });
  return {submit, feedback};
}

export async function displayError(ctx, error, feedback) {
  const {ui, group, journal, prose} = ctx;
  const {node, button, notice} = ui;
  feedback.replaceChildren(notice(error.message));
  feedback.scrollIntoView?.({block: "nearest"});
  if (!isConflictError(error)) return;
  const current = await journal.current().catch(() => null);
  if (!current || !feedback.isConnected) return;
  const info = node("details", "gantt-conflict");
  info.open = true;
  info.append(node("summary", "", uiText("Текущая карточка")));
  if (!group) {
    info.append(node("p", "", uiText("Готовность · ") + readinessText(current.readiness)));
    info.append(node("p", "", Object.entries(timelineDates).map(([field, label]) => label + " · " + dateText(current[field])).join(" / ")));
  }
  info.append(prose(current.brief?.text || uiText("Сводка пока не записана."), "gantt-summary-text"));
  for (const entry of current.latest) info.append(prose(dateText(entry.date) + " · " + entry.text, "gantt-event-text"));
  feedback.append(info, button(uiText("Отбросить правку и перечитать карточку"), "button button-secondary", () => refreshInspector(ctx, uiText("Карточка перечитана."))));
  feedback.scrollIntoView?.({block: "nearest"});
}

export function readinessForm(ctx, trigger = ctx.getEditReadiness?.()) {
  if (editorDialogOpen()) return;
  const {ui, task, settings, selectPane} = ctx;
  const {node, labelled, api} = ui;
  selectPane("work");
  const form = openInspectorForm(ui, uiText("Изменить готовность"));
  const value = node("input");
  value.type = "number"; value.name = "value"; value.min = "0"; value.max = "100";
  value.step = "any"; value.inputMode = "decimal"; value.required = true;
  value.value = task.readiness?.value ?? "";
  const date = node("input");
  date.type = "date"; date.name = "date"; date.required = true; date.value = isoDay(todayDay());
  const kind = node("select"); kind.name = "kind";
  kind.append(ui.option("estimate", uiText("Оценка")), ui.option("fact", uiText("Подтверждённый факт")));
  kind.value = task.readiness?.kind || "estimate";
  const reason = node("input");
  reason.type = "text"; reason.name = "reason";
  const fields = node("div", "gantt-decision-fields");
  fields.append(labelled(uiText("Готовность, %"), value), labelled(uiText("Тип значения"), kind), labelled(uiText("На дату"), date));
  form.append(fields, labelled(uiText("Комментарий (необязательно)"), reason));
  const {submit, feedback} = formActions(ctx, form, uiText("Сохранить готовность"), trigger, value, "compact");
  value.select();
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const previousFocus = rememberFocus(form);
    form.inert = submit.disabled = true;
    try {
      const saved = await api("plan/okr/readiness", {
        id: task.id, revision: task.revision, value: value.value,
        date: date.value, kind: kind.value, reason: reason.value.trim() || uiText("Ручная правка в Ганте."),
      });
      await refreshInspector(ctx, saved.readiness.date > date.value
        ? uiText("Готовность за ") + dateText(date.value) + uiText(" внесена в историю. Текущее значение — ") + readinessText(saved.readiness) + "."
        : uiText("Готовность сохранена."));
      settings.restoreReadinessFocus?.(trigger);
    } catch (error) {
      await displayError(ctx, error, feedback);
    } finally {
      form.inert = submit.disabled = false;
      if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => feedback.querySelector("button") || submit});
    }
  });
}

export function textForm(ctx, field, entry, trigger) {
  if (editorDialogOpen()) return;
  const {ui, task, journal} = ctx;
  const {node, labelled} = ui;
  const form = openInspectorForm(ui, field === "brief" ? uiText("Редактировать сводку") : entry ? uiText("Исправить событие") : uiText("Новое событие"));
  const text = node("textarea");
  text.name = "text"; text.value = entry?.text || "";
  text.required = field === "latest";
  if (field === "brief") text.placeholder = uiText("Итог. • Сделано: … • Дальше: …");
  form.append(markdownEditor(ui, text, {
    label: field === "brief" ? uiText("Коротко") : uiText("Текст события"),
    minHeading: 3,
  }));
  const date = node("input");
  if (field === "latest") {
    date.type = "date"; date.name = "date"; date.value = entry?.date || "";
    form.append(labelled(uiText("Дата события, если известна"), date));
  }
  const references = node("details", "gantt-edit-sources");
  const paths = node("textarea");
  paths.name = "sources"; paths.rows = 2;
  paths.value = (entry?.sources || []).map(s => s.path + ":" + s.line).join("\n");
  const initialPaths = paths.value;
  references.append(node("summary", "", uiText("Источники")), labelled(uiText("Путь.md:строка, один источник на строку"), paths));
  form.append(references);
  const {submit, feedback} = formActions(ctx, form, uiText("Сохранить"), trigger, null, "full");
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const previousFocus = rememberFocus(form);
    form.inert = submit.disabled = true;
    feedback.replaceChildren();
    try {
      const payload = {id: task.id, revision: task.revision, field, text: text.value};
      if (field === "latest") {
        if (entry) payload.entryId = entry.id;
        payload.date = date.value || null;
      }
      if (paths.value !== initialPaths) payload.sources = paths.value.split("\n").filter(v => v.trim()).map(v => {
        const parts = v.trim().match(/^(.+):(\d+)$/);
        if (!parts || +parts[2] < 1) throw Error(uiText("Укажите путь и номер строки для каждого источника."));
        return {path: parts[1], line: Number(parts[2])};
      });
      await journal.edit(payload);
      await refreshInspector(ctx, uiText("Изменения сохранены."));
    } catch (error) {
      await displayError(ctx, error, feedback);
    } finally {
      form.inert = submit.disabled = false;
      if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => feedback.querySelector("button") || submit});
    }
  });
}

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

export function dateForm(ctx, dragged) {
  if (editorDialogOpen()) return;
  const {ui, task, milestone, selectPane, getEditDate} = ctx;
  const {node, labelled, api} = ui;
  if (dragged) selectPane("work");
  const form = openInspectorForm(ui, milestone ? uiText("Даты вехи") : uiText("Даты задачи"));
  const field = node("select");
  field.name = "field";
  const labels = {...timelineDates, start:uiText("Плановое начало"), baseline:uiText("Плановый конец (базовая дата)")};
  for (const key of ["due", "forecast", "completed", ...(milestone ? [] : ["start"]), "baseline"]) {
    field.append(ui.option(key, labels[key]));
  }
  if (dragged) field.value = dragged.field;
  const date = node("input"); date.type = "date"; date.name = "value";
  const reason = node("input"); reason.type = "text"; reason.maxLength = 600; reason.name = "reason";
  const reasonBox = labelled(uiText("Основание"), reason);
  const correction = node("input");
  correction.type = "checkbox";
  correction.name = "correction";
  const correctionBox = node("label", "outcome-check");
  correctionBox.append(correction, node("span", "", uiText("Исправление ошибки в дате без переноса")));
  const preview = node("div", "gantt-date-preview");
  form.append(labelled(uiText("Поле карточки"), field), labelled(uiText("Дата"), date), correctionBox, reasonBox, preview);
  const check = {start: uiText("Проверить дату"), baseline: uiText("Проверить дату"), due: uiText("Проверить перенос"), forecast: uiText("Проверить прогноз"), completed: uiText("Проверить факт")};
  let proposal = null;
  function invalidate() {
    proposal = null;
    preview.replaceChildren();
    feedback.replaceChildren();
    submit.textContent = correction.checked ? uiText("Проверить исправление") : check[field.value];
  }
  function fill() {
    date.value = task[field.value] || "";
    date.min = field.value === "due" ? task.start || "" : "";
    date.max = field.value === "start" ? task.due || "" : "";
    if (field.value === "completed") date.max = isoDay(todayDay());
    reason.value = "";
    reason.required = field.value === "completed";
    correction.checked = false;
    correctionBox.hidden = field.value !== "due" || !task.due;
    reasonBox.querySelector("span").textContent = reason.required ? uiText("Основание изменения факта завершения") :
      field.value === "forecast" ? uiText("Основание прогноза (необязательно)") : uiText("Основание (необязательно)");
  }
  fill();
  if (dragged) date.value = dragged.value;
  const {submit, feedback} = formActions(ctx, form, check[field.value], getEditDate?.(), date, "compact");
  field.addEventListener("change", () => { fill(); invalidate(); });
  date.addEventListener("input", invalidate);
  reason.addEventListener("input", invalidate);
  correction.addEventListener("change", invalidate);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const previousFocus = rememberFocus(form);
    form.inert = submit.disabled = field.disabled = date.disabled = correction.disabled = reason.disabled = true;
    try {
      const agreed = field.value === "due";
      const route = agreed ? "plan/due/" : "plan/schedule/";
      const payload = agreed ? {id: task.id, due: date.value || null,
        ...(reason.value.trim() ? {reason:reason.value.trim()} : {}), ...(correction.checked ? {correction:true} : {})} :
        {id: task.id, field: field.value, value: date.value || null, reason: reason.value.trim()};
      if (proposal) {
        await api(route + "apply", {...payload, revision: proposal.revision});
        await refreshInspector(ctx, labels[field.value] + uiText(" · изменение сохранено."));
        return;
      }
      const result = await api(route + "preview", payload);
      if (result.taskRevision && result.taskRevision !== task.revision) {
        throw Object.assign(Error(uiText("Карточка изменилась. Перечитайте даты перед правкой.")), {status:409});
      }
      if (!result.changed) { feedback.textContent = uiText("Это значение уже записано."); return; }
      proposal = result;
      preview.replaceChildren(node("strong", "", labels[field.value] + " · " + dateText(result.before) + " → " + dateText(result.after)));
      if (!agreed) preview.append(node("p", "", uiText("Согласованный срок · ") + dateText(result.due)));
      if (result.plans.length) preview.append(node("p", "", uiText("Изменение увидят планы «") + result.plans.map(p => p.title).join(uiText("», «")) + uiText("».")));
      if (["start", "baseline"].includes(field.value)) preview.append(node("p", "", uiText("Прогноз") + " · " + dateText(result.forecast)));
      appendRelated(ui, preview, result);
      const confirm = {start: uiText("Сохранить начало"), baseline: uiText("Сохранить плановый конец"), due: uiText("Подтвердить перенос"), forecast: uiText("Сохранить прогноз"), completed: uiText("Подтвердить факт")};
      submit.textContent = correction.checked ? uiText("Подтвердить исправление") : confirm[field.value];
    } catch (error) {
      invalidate();
      await displayError(ctx, error, feedback);
    } finally {
      form.inert = submit.disabled = field.disabled = date.disabled = correction.disabled = reason.disabled = false;
      if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => feedback.querySelector("button") || submit});
    }
  });
}
