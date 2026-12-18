import {uiText} from "../shared/i18n.js";
import {createRequest} from "../shared/api.js";
import {editor, field, resultLink} from "./gantt-okr-forms.js";
import {sourcePicker} from "./gantt-okr-source.js";
import {symbols} from "./gantt-okr-values.js";

function choice(ui, form, label, name, entries) {
  const select = ui.node("select"); select.name = name; select.required = true;
  for (const [value, title] of entries) select.append(ui.option(value, title));
  form.append(ui.labelled(label, select));
  return select;
}
function decimal(ui, form, label, name) {
  const input = field(ui, form, label, name);
  input.inputMode = "decimal";
  return input;
}
function tick(ui, form, label, name) {
  const box = ui.node("input"); box.type = "checkbox"; box.name = name;
  const wrap = ui.node("label", "okr-tick");
  wrap.append(box, ui.node("span", "", label)); form.append(wrap);
  return box;
}
const operators = Object.entries(symbols);

export function criterionEditor(ui, result, done) {
  return editor(ui, uiText("Добавить критерий"), uiText("Создать критерий"), form => {
    const title = field(ui, form, uiText("Что проверяем"), "title");
    const kind = choice(ui, form, uiText("Тип критерия"), "kind", [["numeric",uiText("Числовой порог")],["boolean",uiText("Условие да / нет")]]);
    const numeric = ui.node("div", "okr-form-part");
    form.append(numeric);
    const unit = field(ui, numeric, uiText("Единица измерения"), "unit");
    const operator = choice(ui, numeric, uiText("Условие"), "operator", operators);
    const target = decimal(ui, numeric, uiText("Порог"), "target");
    const primary = result.unit && !result.criteria?.some(c => c.primary)
      ? tick(ui, numeric, uiText("Основная метрика этого КР"), "primary") : null;
    function fields() {
      const active = kind.value === "numeric";
      numeric.hidden = !active;
      target.required = unit.required = active;
      if (active && primary?.checked) {
        unit.value = result.unit;
        if (target.value === "" && result.target != null) target.value = result.target;
      }
      unit.readOnly = Boolean(active && primary?.checked);
    }
    kind.addEventListener("change", fields); primary?.addEventListener("change", fields); fields();
    const create = createRequest(ui.api);
    return async () => {
      const payload = {id: result.id, revision: result.revision, title: title.value.trim(), kind: kind.value};
      if (kind.value === "numeric") Object.assign(payload, {unit: unit.value.trim(), operator: operator.value, target: target.value.trim(), primary: Boolean(primary?.checked)});
      await create("plan/okr/criterion", payload);
    };
  }, () => done(uiText("Критерий добавлен."), "criteria"), result.title);
}

export function observationEditor(ui, result, done) {
  const criteria = result.criteria || [];
  const primary = criteria.find(row => row.primary);
  const hasLegacy = Boolean(result.unit && !primary);
  if (!criteria.length && !hasLegacy) return null;
  return editor(ui, uiText("Записать замер или проверку"), uiText("Сохранить проверку"), form => {
    const entries = criteria.map(row => [row.id, row.title]);
    if (hasLegacy) entries.unshift(["legacy", uiText("Метрика КР · ") + result.unit]);
    const criterion = choice(ui, form, uiText("Критерий или метрика"), "criterionId", entries);
    const value = decimal(ui, form, uiText("Значение"), "value");
    const verdict = choice(ui, form, uiText("Подтверждённое значение"), "verdict", [["",uiText("Выберите значение")],["true",uiText("Да")],["false",uiText("Нет")]]);
    const date = field(ui, form, uiText("Дата замера или проверки"), "date", "date");
    const baseline = tick(ui, form, uiText("Записать как исходную точку"), "baseline");
    function fields() {
      const active = criteria.find(row => row.id === criterion.value);
      const boolean = active?.kind === "boolean";
      const label = value.closest("label");
      label.hidden = value.disabled = boolean;
      label.firstChild.textContent = uiText("Значение") + ((active?.unit || result.unit) ? ", " + (active?.unit || result.unit) : "");
      verdict.closest("label").hidden = verdict.disabled = !boolean;
      baseline.closest("label").hidden = baseline.disabled = !active || boolean;
    }
    criterion.addEventListener("change", fields); fields();
    const selectedSource = sourcePicker(ui, form);
    return async () => {
      const legacy = criterion.value === "legacy";
      const payload = {id: result.id, value: value.disabled ? verdict.value === "true" : value.value.trim(),
        date: date.value, source: selectedSource(), revision: result.revision};
      if (!legacy) Object.assign(payload, {criterionId: criterion.value, baseline: !baseline.disabled && baseline.checked});
      await ui.api(legacy ? "plan/okr/measure" : "plan/okr/observe", payload);
    };
  }, () => done(uiText("Проверка сохранена."), "criteria"), result.title);
}

export function thresholdEditor(ui, result, done) {
  const numbers = (result.criteria || []).filter(row => row.kind === "numeric");
  if (!numbers.length) return null;
  return editor(ui, uiText("Изменить порог"), uiText("Сохранить порог"), form => {
    const criterion = choice(ui, form, uiText("Критерий"), "criterionId", numbers.map(row => [row.id, row.title]));
    const operator = choice(ui, form, uiText("Условие"), "operator", operators);
    const target = decimal(ui, form, uiText("Порог"), "target");
    function fill() {
      const row = numbers.find(c => c.id === criterion.value);
      operator.value = row.operator; target.value = row.target;
    }
    criterion.addEventListener("change", fill); fill();
    return async () => {
      await ui.api("plan/okr/criterion-target", {id: result.id, criterionId: criterion.value, revision: result.revision, operator: operator.value, target: target.value.trim()});
    };
  }, () => done(uiText("Порог сохранён."), "criteria"), result.title);
}

export function weightEditor(ui, result, rows, done) {
  return editor(ui, uiText("Изменить вес"), uiText("Сохранить вес"), form => {
    const options = rows.filter(row => !row.missing).map(row => [row.id, row.title]);
    if (result.objectiveId) options.unshift(["kr", uiText("Ключевой результат в цели")]);
    const item = choice(ui, form, uiText("Чей вес изменить"), "taskId", options);
    const weight = decimal(ui, form, uiText("Исходная доля от 0 до 1"), "weight");
    const remove = tick(ui, form, uiText("Снять вес"), "clear");
    function fill() { weight.value = (item.value === "kr" ? result.weight : result.taskWeights?.[item.value]) ?? ""; }
    item.addEventListener("change", fill); fill();
    remove.addEventListener("change", () => { weight.disabled = remove.checked; });
    return {needsPreview: () => Boolean(result.planId), change: () => {
      const data = {id: result.id, weight: remove.checked ? null : weight.value.trim(), revision: result.revision};
      if (item.value !== "kr") data.taskId = item.value;
      return {route: "plan/okr/weight", payload:data};
    }};
  }, () => done(uiText("Вес сохранён."), "initiatives"), result.title);
}

export function readinessEditor(ui, rows, done, resultId, planId, resultTitle) {
  const available = rows.filter(row => !row.missing && row.revision);
  if (!available.length) return null;
  return editor(ui, uiText("Обновить готовность"), uiText("Сохранить готовность"), form => {
    const task = choice(ui, form, uiText("Инициатива"), "taskId", available.map(row => [row.id, row.title]));
    const kind = choice(ui, form, uiText("Основание готовности"), "kind", [["fact",uiText("Факт")],["estimate",uiText("Оценка")]]);
    const value = decimal(ui, form, uiText("Готовность, %"), "value");
    const date = field(ui, form, uiText("Дата готовности"), "date", "date");
    const reason = field(ui, form, uiText("Основание готовности"), "reason");
    const confirm = tick(ui, form, uiText("Подтверждаю готовность вручную"), "ownerConfirmed");
    const withSource = tick(ui, form, uiText("Приложить источник"), "withSource");
    const holder = ui.node("div"); holder.hidden = true; form.append(holder);
    const counts = ui.node("details", "okr-form-part");
    counts.append(ui.node("summary", "", uiText("Счётчик из источника")));
    const completed = field(ui, counts, uiText("Выполнено"), "completedCount", "number");
    const total = field(ui, counts, uiText("Всего"), "totalCount", "number");
    completed.min = "0"; total.min = "1";
    completed.required = total.required = false;
    form.append(counts);
    function countFields() {
      counts.hidden = !withSource.checked || kind.value !== "fact";
      completed.disabled = total.disabled = counts.hidden;
    }
    kind.addEventListener("change", countFields); countFields();
    let selectedSource;
    withSource.addEventListener("change", () => {
      holder.hidden = !withSource.checked; reason.required = !withSource.checked;
      countFields();
      if (withSource.checked && !selectedSource) selectedSource = sourcePicker(ui, holder);
      else if (!withSource.checked) { holder.replaceChildren(); selectedSource = null; }
    });
    return async () => {
      const selected = available.find(row => row.id === task.value);
      const data = {id: selected.id, resultId, expectedPlanId: planId ?? null, revision: selected.revision,
        value: value.value.trim(), date: date.value, kind: kind.value, ownerConfirmed: confirm.checked};
      if (reason.value.trim()) data.reason = reason.value.trim();
      if (withSource.checked) data.source = selectedSource();
      if (!counts.hidden && (completed.value || total.value)) {
        if (!completed.value || !total.value) throw new Error(uiText("Для счётчика укажите оба числа."));
        data.count = [Number(completed.value), Number(total.value)];
      }
      await ui.api("plan/okr/readiness", data);
    };
  }, () => done(uiText("Готовность обновлена."), "initiatives"), resultTitle);
}

export function relationsEditor(ui, result, rows, options, done) {
  const current = result.contextProjects || [];
  const linked = new Set(current.map(p => p.id));
  const projects = (options.projects || []).filter(p => !linked.has(p.id));
  const groups = [];
  if (projects.length) groups.push(["add",uiText("Связать контекстный проект"),projects]);
  if (current.length) groups.push(["remove",uiText("Убрать связь с проектом"),current]);
  if (rows.length) groups.push(["unlink",uiText("Отвязать инициативу"),rows]);
  if (!groups.length) return null;
  return editor(ui, uiText("Настроить связи КР"), uiText("Сохранить изменение"), form => {
    const action = choice(ui,form,uiText("Действие"),"action",groups.map(([key,label])=>[key,label]));
    const record = choice(ui,form,uiText("Проект или инициатива"),"record",[]);
    const hint = ui.node("p","gantt-context"); form.append(hint);
    function fill() {
      const records = groups.find(([key])=>key===action.value)[2];
      record.replaceChildren(ui.option("", uiText("Выберите запись")));
      for (const row of records) record.append(ui.option(row.id,(row.title || uiText("Недоступная карточка · ") + row.id) +
        (row.projectTitle ? " · " + row.projectTitle : "")));
      hint.textContent = action.value === "unlink" ? uiText("Снимаются связь с этим результатом и её вес. Карточка задачи сохраняется.") : "";
    }
    action.addEventListener("change",fill); fill();
    return {
      needsPreview: () => Boolean(result.planId) && action.value === "unlink",
      change: () => action.value === "unlink" ? resultLink(result, record.value, false) : {
        route:"plan/okr/context",
        payload:{id:result.id,projectId:record.value,present:action.value === "add",revision:result.revision},
      },
    };
  }, () => done(uiText("Связи обновлены."), "initiatives"), result.title);
}
