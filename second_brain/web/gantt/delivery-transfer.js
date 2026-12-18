import {uiText} from "../shared/i18n.js";
import {openEditorDialog, rememberFocus, renderConflictAction, restoreFocus} from "../shared/editor-dialog.js";
import {deliveryLabel} from "./gantt-outcomes.js";
import {progressText} from "./gantt-axis.js";

export function sourceFields(ui, parent, required = false) {
  const {node, labelled} = ui;
  const path = node("input"), line = node("input"), quote = node("input");
  path.name = "sourcePath";
  path.placeholder = uiText("Путь к файлу в хранилище");
  line.name = "sourceLine";
  line.type = "number";
  line.min = "1";
  quote.name = "sourceQuote";
  const pair = node("div", "outcome-fields");
  pair.append(labelled(uiText("Источник"), path), labelled(uiText("Строка"), line));
  parent.append(pair, labelled(uiText("Цитата"), quote));
  const requireSource = value => {
    path.required = line.required = quote.required = value;
  };
  requireSource(required);
  return {
    requireSource,
    values:() => path.value.trim() ? [{path:path.value.trim(), line:Number(line.value), quote:quote.value.trim()}] : [],
  };
}

export function customerFields(ui, form) {
  const checked = ui.node("input");
  checked.type = "checkbox";
  checked.name = "customerDecision";
  const label = ui.node("label", "outcome-check");
  label.append(checked, ui.node("span", "", uiText("Перенос принят заказчиком")));
  const box = ui.node("div");
  box.hidden = true;
  const source = sourceFields(ui, box);
  checked.addEventListener("change", () => {
    box.hidden = !checked.checked;
    source.requireSource(checked.checked);
  });
  form.append(label, box);
  return () => checked.checked ? {customerDecision:true, sources:source.values()} : {};
}

function targetFields(ui, form, plan, feedback) {
  const {node, option, labelled, api} = ui;
  const target = node("select");
  target.name = "targetPlanId";
  target.required = true;
  target.append(option("", uiText("Загружаем планы…")));
  const objective = node("select");
  objective.required = true;
  objective.name = "targetObjectiveId";
  objective.append(option("", uiText("Выбрать цель")));
  form.append(labelled(uiText("План назначения"), target), labelled(uiText("Цель назначения"), objective));
  let revision = null;
  target.addEventListener("change", async () => {
    revision = null;
    const id = target.value;
    objective.replaceChildren(option("", uiText("Выбрать цель")));
    if (!id) return;
    try {
      const row = await api("plan?id=" + encodeURIComponent(id));
      if (target.value !== id || !form.isConnected) return;
      revision = row.revision;
      for (const goal of row.objectives || []) if (!goal.exclusion) objective.append(option(goal.id, goal.title));
    } catch (error) { feedback.replaceChildren(ui.notice(error.message)); }
  });
  api("plans").then(data => {
    const active = data.items.filter(item => item.id !== plan.id && item.status === "active");
    target.replaceChildren(option("", active.length ? uiText("Выбрать план") : uiText("Других активных планов нет")));
    for (const item of active) target.append(option(item.id, item.title));
  }).catch(error => feedback.replaceChildren(ui.notice(error.message)));
  return () => ({targetPlanId:target.value, targetObjectiveId:objective.value, targetRevision:revision});
}

function newDeadline(ui, form) {
  const {node, option, labelled} = ui;
  const kind = node("select");
  kind.name = "precision";
  kind.append(option("", uiText("Срок не определён")), option("dueMonth", uiText("Месяц сдачи")),
    option("due", uiText("Точная дата")), option("dueQuarter", uiText("Квартал")));
  const date = node("input");
  date.name = "newDeadline";
  const box = labelled(uiText("Новый срок"), date);
  box.hidden = true;
  kind.addEventListener("change", () => {
    date.value = "";
    date.type = kind.value === "due" ? "date" : kind.value === "dueMonth" ? "month" : "text";
    date.placeholder = kind.value === "dueQuarter" ? uiText("ГГГГ-Q1…Q4") : "";
    date.required = !!kind.value;
    box.hidden = !kind.value;
  });
  form.append(labelled(uiText("Срок"), kind), box);
  return () => kind.value ? {[kind.value]:date.value.trim()} : {};
}

function showPreview(ui, parent, result) {
  const {node} = ui;
  const pct = value => value == null ? "—" : progressText(value);
  const weight = value => pct(value == null ? null : Number(value) * 100);
  parent.replaceChildren(node("b", "", deliveryLabel(result.from) + " → " + deliveryLabel(result.to)),
    node("div", "", uiText("Исходный план — ") + result.originalCount + " " + uiText("КР") +
      uiText(", актуальный — ") + result.activeCount + " " + uiText("КР")),
    node("div", "", uiText("Готовность") + " " + pct(result.before) + " → " + pct(result.after)),
    node("div", "", uiText("Предлагаемый вес в новой цели") + " · " +
      weight(result.suggestedWeight)));
  parent.append(node("b", "", uiText("Цель назначения") + " · " +
    pct(result.targetBefore) + " → " + pct(result.targetAfter)));
  for (const [id, value] of Object.entries(result.weightsBefore)) {
    if (value !== result.weightsAfter[id]) {
      parent.append(node("div", "", result.weightsTitles[id] + " · " + weight(value) + " → " + weight(result.weightsAfter[id])));
    }
  }
  const details = node("details");
  const items = Object.values(result.workTitles);
  if (!items.length) return;
  details.append(node("summary", "", uiText("Работы") + " · " + items.length), node("div", "", items.join(", ")));
  for (const [title, ids] of [[uiText("Останутся в исходном плане"), result.sourceRetained],
    [uiText("Уже в плане назначения"), result.alreadyPresent], [uiText("Исключены в исходном плане"), result.sourceExcluded],
    [uiText("Исключены в плане назначения"), result.targetExcluded]]) {
    if (ids.length) details.append(node("div", "", title + " · " + ids.map(id => result.workTitles[id]).join(", ")));
  }
  if (result.dependencies.length) details.append(node("b", "", uiText("Зависимости")));
  for (const edge of result.dependencies) details.append(node("div", "", edge.from.title + " → " + edge.to.title));
  parent.append(details);
}

export function openTransfer(ui, plan, owner, trigger, onSave) {
  const {node, button, labelled} = ui;
  const form = node("form", "gantt-form dialog-form gantt-metric-form transfer-form");
  const feedback = node("div", "gantt-status");
  feedback.setAttribute("role", "status");
  feedback.setAttribute("aria-live", "polite");
  const target = targetFields(ui, form, plan, feedback);
  const deadline = newDeadline(ui, form);
  const customer = node("input");
  customer.type = "checkbox";
  customer.name = "customerDecision";
  const label = node("label", "outcome-check");
  label.append(customer, node("span", "", uiText("Перенос принят заказчиком")));
  const reason = node("input");
  reason.name = "reason";
  reason.required = true;
  form.append(label, labelled(uiText("Основание"), reason));
  const source = sourceFields(ui, form, true);
  const preview = node("div", "outcome-preview");
  preview.hidden = true;
  preview.setAttribute("aria-live","polite");
  const actions = node("div", "work-tools");
  const submit = node("button", "button button-primary", uiText("Проверить изменения"));
  submit.type = "submit";
  actions.append(submit, button(uiText("Отмена"), "button button-secondary", () => dialog.requestClose()));
  form.append(node("p", "gantt-form-hint", uiText("После подтверждения КР будет исключён из исходной цели. Веса оставшихся КР пересчитаются.")),
    preview, feedback, actions);
  const dialog = openEditorDialog({title:uiText("Перенести КР"), context:owner.title, trigger,
    content:form, size:"compact", isBusy:() => submit.disabled});
  let previous;
  const reset = () => {
    previous = null;
    preview.hidden = true;
    submit.textContent = uiText("Проверить изменения");
  };
  form.addEventListener("input", reset);
  form.addEventListener("change", reset);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled || !form.reportValidity()) return;
    const payload = {id:plan.id, revision:plan.revision, resultId:owner.id, ...target(), ...deadline(),
      reason:reason.value.trim(), sources:source.values(), customerDecision:customer.checked};
    const input = JSON.stringify(payload);
    const body = previous?.input === input ? {...payload, token:previous.token} : payload;
    const previousFocus = rememberFocus(form);
    feedback.replaceChildren();
    form.inert = submit.disabled = true;
    let applied = false;
    try {
      const result = await ui.api("plan/result-transfer", body);
      if (!result.applied) {
        previous = {input, token:result.token};
        showPreview(ui, preview, result);
        preview.hidden = false;
        submit.textContent = uiText("Подтвердить перенос");
        return;
      }
      applied = true;
      dialog.close();
      await onSave(uiText("КР перенесён."));
    } catch (error) {
      const conflict = renderConflictAction(feedback, error, {
        reloadLabel: uiText("Перечитать данные"),
        buttonClass: "text-link",
        onReload: () => dialog.requestClose(() => ui.go(location.hash)),
        noticeFn: ui.notice,
        buttonFn: ui.button,
      });
      if (!conflict) reset();
      feedback.scrollIntoView?.({block: "nearest"});
    } finally {
      form.inert = submit.disabled = false;
      if (!applied && form.isConnected) {
        restoreFocus(previousFocus, {container: form, fallback: () => feedback.querySelector("button") || submit});
      }
    }
  });
}
