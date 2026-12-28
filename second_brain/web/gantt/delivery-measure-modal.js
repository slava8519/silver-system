import {uiText} from "../shared/i18n.js";
import {renderConflictAction} from "../shared/conflict.js";
import {editorDialogOpen, openEditorDialog, rememberFocus, restoreFocus} from "../shared/editor-dialog.js";
import {isoDay, todayDay} from "./gantt-axis.js";
import {sourcePicker} from "./gantt-okr-source.js";
import {threshold} from "./metric-caption.js";

function monthEnd(month) {
  const m = /^(\d{4})-(0[1-9]|1[0-2])$/.exec(String(month || ""));
  if (!m) return "";
  return new Date(Date.UTC(Number(m[1]), Number(m[2]), 0)).toISOString().slice(0, 10);
}

function defaultMeasureDate(month, today) {
  const end = monthEnd(month);
  if (!end) return today;
  return end < today ? end : today;
}

function validateDisplayNote(raw) {
  const text = String(raw || "").trim();
  if (!text) return null;
  if (text.length > 60) throw new Error(uiText("Подпись не должна превышать 60 символов."));
  if (/[\r\n\0\u0001-\u001f]/.test(text) || text.includes("<!--") || text.includes("[[") || text.includes("]]")) {
    throw new Error(uiText("Подпись должна быть в одну строку без служебных символов."));
  }
  return text;
}

function collectCriteria(result) {
  const list = (result?.criteria || result?.metrics || []).filter(
    c => c && !c.excludedFromCalculation && c.resolution?.status !== "cancelled",
  );
  if (list.length) return list;
  if (result?.unit) {
    return [{id: "legacy", title: result.title, kind: "numeric", unit: result.unit, target: result.target, operator: ">="}];
  }
  return [];
}

function buildMeasureFields(ui, form, criteria, criterion, month, today) {
  const {node, labelled, option} = ui;
  const critSelect = node("select");
  critSelect.name = "criterionId";
  critSelect.required = true;
  for (const item of criteria) critSelect.append(option(item.id, item.shortLabel || item.title));
  if (criterion && criteria.some(item => item.id === criterion.id)) critSelect.value = criterion.id;

  const targetHint = node("p", "kr-measure-target-hint");
  const valueInput = node("input");
  valueInput.type = "text"; valueInput.name = "value"; valueInput.inputMode = "decimal";
  const valueField = labelled(uiText("Значение"), valueInput);

  const ratioBox = node("div", "okr-form-part");
  const numInput = node("input"); numInput.type = "number"; numInput.name = "numerator"; numInput.min = "0";
  const denInput = node("input"); denInput.type = "number"; denInput.name = "denominator"; denInput.min = "1";
  ratioBox.append(labelled(uiText("Числитель доли"), numInput), labelled(uiText("Всего за тот же период"), denInput));

  const verdictSelect = node("select");
  verdictSelect.name = "verdict";
  verdictSelect.append(option("", uiText("Выберите значение")), option("true", uiText("Да")), option("false", uiText("Нет")));
  const verdictField = labelled(uiText("Подтверждённое значение"), verdictSelect);

  const dateInput = node("input");
  dateInput.type = "date"; dateInput.name = "date"; dateInput.required = true; dateInput.max = today;
  dateInput.value = defaultMeasureDate(month, today);

  const noteInput = node("input");
  noteInput.type = "text"; noteInput.name = "displayNote"; noteInput.maxLength = 60;
  noteInput.placeholder = uiText("Короткая подпись (до 60 символов)");

  form.append(
    labelled(uiText("Критерий"), critSelect), targetHint, valueField, ratioBox, verdictField,
    labelled(uiText("Дата замера"), dateInput), labelled(uiText("Пояснение к замеру"), noteInput),
  );
  const selectedSource = sourcePicker(ui, form);

  function syncFields() {
    const active = criteria.find(c => c.id === critSelect.value) || criteria[0];
    const isBool = active.kind === "boolean";
    const isRatio = Boolean(active.ratio && !isBool);
    valueField.hidden = valueInput.disabled = isBool || isRatio;
    valueInput.required = !valueField.hidden;
    ratioBox.hidden = numInput.disabled = denInput.disabled = !isRatio;
    numInput.required = denInput.required = isRatio;
    verdictField.hidden = verdictSelect.disabled = !isBool;
    verdictSelect.required = isBool;
    const effTarget = (month && active.monthlyTargets?.[month]) ?? active.target;
    const tgtStr = effTarget != null ? threshold(active, effTarget) : "";
    targetHint.textContent = tgtStr ? (month ? uiText("Порог для месяца: ") : uiText("Порог: ")) + tgtStr : "";
    targetHint.hidden = !targetHint.textContent;
  }
  critSelect.addEventListener("change", syncFields);
  syncFields();

  return {
    initialFocus: () => (!valueInput.disabled ? valueInput : !numInput.disabled ? numInput : verdictSelect),
    readPayload(resultId, revision) {
      const dateVal = dateInput.value;
      if (!dateVal || dateVal > today) throw new Error(uiText("Дата замера не может быть в будущем."));
      if (month && dateVal.slice(0, 7) !== month) {
        throw new Error(uiText("Дата замера должна относиться к выбранному месяцу."));
      }
      const note = validateDisplayNote(noteInput.value);
      const source = selectedSource();
      const active = criteria.find(c => c.id === critSelect.value) || criteria[0];
      const legacy = active.id === "legacy";
      const payload = {
        id: resultId, date: dateVal, source, revision,
        ...(note ? {displayNote: note} : {}),
      };
      if (!numInput.disabled) {
        payload.numerator = numInput.value.trim();
        payload.denominator = denInput.value.trim();
      } else {
        payload.value = valueInput.disabled ? verdictSelect.value === "true" : valueInput.value.trim();
      }
      if (!legacy) payload.criterionId = active.id;
      return {route: legacy ? "plan/okr/measure" : "plan/okr/observe", payload};
    },
  };
}

export function openQuickMeasureModal(ui, {
  result,
  criterion = null,
  month = "",
  revision = null,
  today = isoDay(todayDay()),
  onSaved = null,
  trigger = null,
}) {
  if (!result || editorDialogOpen()) return null;
  const criteria = collectCriteria(result);
  if (!criteria.length) return null;
  const {node, button} = ui;
  const form = node("form", "gantt-form dialog-form kr-measure-modal");
  const fields = buildMeasureFields(ui, form, criteria, criterion, month, today);

  const errors = node("div");
  errors.setAttribute("role", "alert");
  const actions = node("div", "work-tools");
  const submit = node("button", "button button-primary", uiText("Сохранить замер"));
  submit.type = "submit";
  actions.append(submit, button(uiText("Отмена"), "button button-secondary", () => dialog.requestClose()));
  form.append(errors, actions);

  const dialog = openEditorDialog({
    title: uiText("Записать замер"),
    context: result.title,
    trigger,
    content: form,
    size: "compact",
    initialFocus: fields.initialFocus,
    isBusy: () => submit.disabled,
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled || !form.reportValidity()) return;
    const previousFocus = rememberFocus(form);
    errors.replaceChildren();
    submit.disabled = form.inert = true;
    try {
      const {route, payload} = fields.readPayload(result.id, result.revision ?? revision);
      const saved = await ui.api(route, payload);
      dialog.close();
      if (typeof onSaved === "function") await onSaved(saved);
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
  return dialog;
}
