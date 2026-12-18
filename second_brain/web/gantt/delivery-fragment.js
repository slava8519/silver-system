import {uiText} from "../shared/i18n.js";
import {openEditorDialog, rememberFocus, renderConflictAction, restoreFocus} from "../shared/editor-dialog.js";
import {sourceFields} from "./delivery-transfer.js";
import {evidence} from "./gantt-detail-facts.js";
import {deliveryLabel} from "./gantt-outcomes.js";

function problemFields(ui, form, goal, current) {
  const {node, labelled, option} = ui;
  const result = node("select");
  result.name = "resultId";
  result.append(option("", uiText("Выберите КР")));
  for (const row of goal.results) {
    const date = row.outcome?.due || row.outcome?.dueMonth || row.outcome?.dueQuarter;
    if (date) result.append(option(row.id, row.title + " · " + deliveryLabel(date)));
  }
  result.value = current.resultId || "";
  const blocked = node("input"), action = node("input");
  blocked.name = "blocked";
  action.name = "action";
  blocked.maxLength = action.maxLength = 100;
  blocked.value = current.blocked || "";
  action.value = current.action || "";
  form.append(labelled(uiText("На срок какого КР влияет"), result), labelled(uiText("Что заблокировано"), blocked),
    labelled(uiText("Чьё решение или какое действие нужно"), action));
  const checks = [];
  for (const [field, text] of [
    ["confirmed", uiText("Проблема подтверждена источником")],
    ["unresolved", uiText("Проблема остаётся нерешённой и влияет на указанный срок")],
    ["external", uiText("Команда не может снять блокировку самостоятельно")],
  ]) {
    const tick = node("input");
    tick.type = "checkbox";
    tick.name = field;
    const label = node("label", "outcome-check");
    label.append(tick, node("span", "", text));
    checks.push(tick);
    form.append(label);
  }
  for (const control of [blocked, action, result, ...checks]) control.required = true;
  return () => ({resultId:result.value, blocked:blocked.value.trim(), action:action.value.trim(),
    ...Object.fromEntries(checks.map(check => [check.name, check.checked]))});
}

function editFragment(ui, goal, field, title, trigger, onSave) {
  const {node, option, labelled, button} = ui;
  const current = goal[field] || {};
  const escalation = field === "escalation";
  const form = node("form", "period-form gantt-form dialog-form");
  const mode = node("select");
  mode.name = "actionMode";
  mode.append(option("write", escalation ? uiText("Подтвердить проблему") : uiText("Изменить текст")));
  if (escalation) mode.append(option("empty", uiText("Проверено, подходящих проблем нет")));
  mode.append(option("hide", uiText("Скрыть и защитить от автозаполнения")));
  form.append(labelled(uiText("Действие"), mode));
  const fields = node("fieldset", "delivery-fields");
  const text = node("textarea");
  text.rows = 3;
  text.maxLength = 200;
  text.required = true;
  text.value = current.text || "";
  const read = escalation ? problemFields(ui, fields, goal, current) : () => ({text:text.value.trim()});
  if (!escalation) fields.append(labelled(title, text));
  const sources = node("fieldset", "delivery-fields");
  const source = sourceFields(ui, sources, escalation);
  form.append(fields, sources);
  if (current.sources?.length) form.append(evidence(ui, null, current));
  mode.addEventListener("change", () => {
    fields.disabled = fields.hidden = mode.value !== "write";
    sources.disabled = sources.hidden = mode.value === "hide";
  });
  const errors = node("div", "gantt-status");
  errors.setAttribute("role", "alert");
  errors.setAttribute("aria-live", "polite");
  const submit = node("button", "button button-primary", uiText("Сохранить"));
  submit.type = "submit";
  const actions = node("div", "work-tools");
  actions.append(submit, button(uiText("Отмена"), "button button-secondary", () => dialog.requestClose()));
  form.append(errors, actions);
  const dialog = openEditorDialog({title, context:goal.title, content:form, trigger, size:"compact", isBusy:() => submit.disabled});
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled || !form.reportValidity()) return;
    const body = mode.value === "write" ? read() : {text:mode.value === "empty" ? "" : null};
    const values = mode.value !== "hide" && source.values();
    if (values?.length) body.sources = values;
    const previousFocus = rememberFocus(form);
    errors.textContent = "";
    submit.disabled = form.inert = true;
    try {
      const redraw = await onSave([{objectiveId:goal.id, field, ...body}]);
      dialog.close();
      redraw();
    } catch (error) {
      renderConflictAction(errors, error, {
        reloadLabel: uiText("Перечитать данные"),
        buttonClass: "text-link",
        onReload: () => dialog.requestClose(() => ui.go(location.hash)),
        noticeFn: ui.notice,
        buttonFn: ui.button,
      });
      errors.scrollIntoView?.({block: "nearest"});
    } finally {
      submit.disabled = form.inert = false;
      if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => errors.querySelector("button") || submit});
    }
  });
}

function reviewStatus(fragment) {
  switch (fragment?.status) {
    case "hidden": return uiText("Скрыто владельцем");
    case "empty": return uiText("Проверено, подходящих проблем нет");
    case "stale": return uiText("Нужна повторная проверка");
    case "current": return fragment.manual ? uiText("Ручная правка") : "";
    default: return uiText("Не проверено");
  }
}

export function addFragment(ui, panel, goal, field, ctx) {
  const fragment = goal[field];
  const visible = fragment?.status === "current" && fragment.text;
  if (!visible && !ctx.editing) return;
  const title = field === "summary" ? uiText("Саммари для доклада") : uiText("Для рассмотрения на эскалацию");
  const section = ui.node("div", field === "summary" ? "delivery-fragment delivery-summary" : "delivery-fragment delivery-escalation");
  if (visible) {
    if (field === "escalation") section.append(ui.node("strong", "", title));
    section.append(ui.node("p", "", fragment.text));
    if (!ctx.presenting && fragment.sources?.length) section.append(evidence(ui, null, fragment));
  }
  if (ctx.editing) {
    const edit = ui.button(title, "period-edit", () => editFragment(ui, goal, field, title, edit, ctx.onFragments));
    edit.dataset.fragment = field;
    edit.dataset.goal = goal.id;
    edit.setAttribute("aria-haspopup", "dialog");
    section.append(edit, " ", ui.node("small", "", reviewStatus(fragment)));
  }
  panel.append(section);
}
