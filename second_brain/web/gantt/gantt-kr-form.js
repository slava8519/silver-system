import {uiText} from "../shared/i18n.js";
import {createRequest} from "../shared/api.js";
import {renderConflictAction} from "../shared/conflict.js";
import {editorDialogOpen, openEditorDialog, rememberFocus, restoreFocus} from "../shared/editor-dialog.js";
import {quarterMonths} from "./draft-mode.js";
import {resolveKrKind} from "./kr-type-badge.js";
import {symbols} from "./gantt-okr-values.js";

function toFraction(pctRaw) {
  const txt = String(pctRaw ?? "").trim().replace(",", ".");
  if (!txt) return null;
  const num = Number(txt);
  if (!Number.isFinite(num) || num < 0 || num > 100) throw new Error(uiText("Укажите веса от 0 до 100% для всех строк."));
  return (num / 100).toFixed(6).replace(/\.?0+$/, "") || "0";
}

function makeSelect(ui, name, entries, value = "") {
  const sel = ui.node("select");
  sel.name = name;
  for (const [v, label] of entries) sel.append(ui.option(v, label));
  if (value !== "") sel.value = value;
  return sel;
}

function makeTick(ui, label, name, checked = false) {
  const box = ui.node("input");
  box.type = "checkbox";
  box.name = name;
  box.checked = Boolean(checked);
  const wrap = ui.node("label", "okr-tick");
  wrap.append(box, ui.node("span", "", label));
  return {box, wrap};
}

function taskChecklist(ui, form, rows, initialIds = []) {
  const {node, labelled} = ui;
  const group = node("fieldset", "okr-picker");
  group.append(node("legend", "", uiText("Связанные задачи")));
  const search = node("input");
  search.type = "search";
  search.addEventListener("keydown", e => { if (e.key === "Enter") e.preventDefault(); });
  group.append(labelled(uiText("Поиск по названию, проекту или направлению"), search));
  const list = node("div", "okr-choices");
  const picked = node("p", "gantt-context");
  const hidden = node("input");
  hidden.type = "hidden";
  group.append(list, picked, hidden);
  form.append(group);
  const selected = new Set(initialIds || []);
  const syncText = () => {
    hidden.value = [...selected].join("\n");
    picked.textContent = selected.size ? uiText("Выбрано: ") + selected.size : "";
  };
  function draw() {
    const q = search.value.trim().toLowerCase();
    const visible = rows.filter(r => [r.title, r.projectTitle, r.directionTitle, r.id]
      .some(v => String(v || "").toLowerCase().includes(q))).slice(0, 20);
    list.replaceChildren();
    for (const row of visible) {
      const label = node("label", "okr-choice");
      const cb = node("input");
      cb.type = "checkbox";
      cb.value = row.id;
      cb.checked = selected.has(row.id);
      cb.addEventListener("change", () => {
        if (cb.checked) selected.add(row.id); else selected.delete(row.id);
        syncText();
      });
      label.append(cb, node("span", "", row.title || row.id));
      list.append(label);
    }
    if (!visible.length) list.append(node("p", "gantt-context", uiText("Совпадений нет.")));
  }
  search.addEventListener("input", draw);
  syncText();
  draw();
  return () => [...selected];
}

function buildOutcomeSection(ui, form, current = {}) {
  const {node, labelled} = ui;
  const box = node("fieldset", "okr-picker");
  box.append(node("legend", "", uiText("Срок и даты КР")));
  const grid = node("div", "kr-form-grid");
  const start = node("input");
  start.type = "date"; start.name = "start"; start.value = current.start || "";
  const precision = makeSelect(ui, "precision", [
    ["date", uiText("Точная дата")], ["month", uiText("Месяц сдачи")], ["quarter", uiText("Квартал")],
  ], current.dueMonth ? "month" : current.dueQuarter ? "quarter" : "date");
  const due = node("input"); due.type = "date"; due.name = "due"; due.value = current.due || "";
  const dueMonth = node("input"); dueMonth.type = "month"; dueMonth.name = "dueMonth";
  dueMonth.value = current.dueMonth || current.proposedMonth || "";
  const dueQuarter = node("input"); dueQuarter.type = "text"; dueQuarter.name = "dueQuarter";
  dueQuarter.placeholder = "2027-Q1"; dueQuarter.value = current.dueQuarter || "";
  const dueWrap = labelled(uiText("Согласованный срок"), due);
  const monthWrap = labelled(uiText("Месяц сдачи"), dueMonth);
  const qWrap = labelled(uiText("Квартал"), dueQuarter);
  grid.append(labelled(uiText("Плановое начало"), start), labelled(uiText("Срок"), precision), dueWrap, monthWrap, qWrap);
  box.append(grid);
  form.append(box);

  function sync(isDeadline) {
    box.hidden = !isDeadline;
    start.disabled = precision.disabled = !isDeadline;
    dueWrap.hidden = due.disabled = !isDeadline || precision.value !== "date";
    monthWrap.hidden = dueMonth.disabled = !isDeadline || precision.value !== "month";
    qWrap.hidden = dueQuarter.disabled = !isDeadline || precision.value !== "quarter";
  }
  precision.addEventListener("change", () => sync(!box.hidden));
  return {
    box,
    sync,
    read() {
      if (box.hidden) return null;
      const out = {};
      if (start.value) out.start = start.value;
      if (precision.value === "date" && due.value) out.due = due.value;
      if (precision.value === "month" && dueMonth.value) out.dueMonth = dueMonth.value;
      if (precision.value === "quarter" && dueQuarter.value.trim()) out.dueQuarter = dueQuarter.value.trim();
      return out;
    },
  };
}

function buildCriterionCard(ui, initial, months, onRemove, onPrimary) {
  const {node, labelled, button} = ui;
  const card = node("div", "kr-criterion-card");
  const head = node("div", "kr-criterion-head");
  head.append(node("strong", "", uiText("Критерий")));
  const removeBtn = button(uiText("Удалить"), "okr-row-action", () => onRemove(card));
  head.append(removeBtn);
  const grid = node("div", "kr-form-grid");
  const title = node("input"); title.type = "text"; title.value = initial.title || "";
  const shortLabel = node("input"); shortLabel.type = "text"; shortLabel.maxLength = 80;
  shortLabel.value = initial.shortLabel || "";
  const kind = makeSelect(ui, "critKind", [["numeric", uiText("Числовой порог")], ["boolean", uiText("Условие да / нет")]], initial.kind || "numeric");
  const period = makeSelect(ui, "critPeriod", [
    ["month", uiText("Календарный месяц")], ["quarter", uiText("Календарный квартал")], ["point", uiText("На дату наблюдения")],
  ], initial.period || "quarter");
  const mode = makeSelect(ui, "critMode", [["every", uiText("Поддерживать каждый месяц")], ["once", uiText("Достичь за один месяц")]], initial.mode || "once");
  const unit = node("input"); unit.type = "text"; unit.value = initial.unit || "";
  const operator = makeSelect(ui, "critOp", Object.entries(symbols), initial.operator || ">=");
  const target = node("input"); target.type = "text"; target.inputMode = "decimal"; target.value = initial.target ?? "";
  const weight = node("input"); weight.type = "text"; weight.inputMode = "decimal";
  weight.value = initial.weight != null ? String(Math.round(Number(initial.weight) * 10000) / 100) : "";
  const ratio = makeTick(ui, uiText("Доля (числитель / знаменатель)"), "ratio", initial.ratio);
  const proportional = makeTick(ui, uiText("Пропорциональный зачёт"), "proportional", initial.proportional);
  const primary = makeTick(ui, uiText("Основная метрика этого КР"), "primary", initial.primary);
  primary.box.addEventListener("change", () => { if (primary.box.checked) onPrimary(card); });

  const modeWrap = labelled(uiText("Условие по месяцам"), mode);
  const unitWrap = labelled(uiText("Единица измерения"), unit);
  const opWrap = labelled(uiText("Условие"), operator);
  const tgtWrap = labelled(uiText("Порог"), target);
  const wWrap = labelled(uiText("Вес критерия, %"), weight);
  grid.append(
    labelled(uiText("Что проверяем"), title), labelled(uiText("Короткая подпись в Ганте"), shortLabel),
    labelled(uiText("Тип критерия"), kind), labelled(uiText("Период замера"), period),
    modeWrap, unitWrap, opWrap, tgtWrap, wWrap,
  );
  const mGrid = node("div", "kr-monthly-targets-grid");
  const monthInputs = months.map(m => {
    const inp = node("input");
    inp.type = "text"; inp.inputMode = "decimal"; inp.placeholder = uiText("Общий порог");
    inp.value = initial.monthlyTargets?.[m] || "";
    mGrid.append(labelled(m, inp));
    return [m, inp];
  });
  const mWrap = node("div", "okr-form-part");
  if (months.length) mWrap.append(node("small", "okr-sub", uiText("Помесячные пороги (необязательно)")), mGrid);
  card.append(head, grid, ratio.wrap, proportional.wrap, primary.wrap, mWrap);

  function sync(activeSection, krKind) {
    const num = kind.value === "numeric";
    const isMonth = period.value === "month";
    const isMonthlyKr = krKind === "monthly_metric";
    modeWrap.hidden = mode.disabled = !num || !isMonth;
    unitWrap.hidden = unit.disabled = opWrap.hidden = operator.disabled = tgtWrap.hidden = target.disabled = !num;
    ratio.wrap.hidden = ratio.box.disabled = !num || !["month", "quarter"].includes(period.value);
    proportional.wrap.hidden = proportional.box.disabled = !num;
    primary.wrap.hidden = primary.box.disabled = !num;
    if (!num) primary.box.checked = false;
    mWrap.hidden = !num || !isMonth || !isMonthlyKr || !months.length;
    for (const [, inp] of monthInputs) inp.disabled = mWrap.hidden;
    title.required = activeSection;
    unit.required = target.required = activeSection && num;
  }
  kind.addEventListener("change", () => card._sync?.());
  period.addEventListener("change", () => card._sync?.());
  ratio.box.addEventListener("change", () => { if (ratio.box.checked && !unit.value) unit.value = "%"; });

  return {
    card,
    removeBtn,
    setPrimary(val) { primary.box.checked = Boolean(val); },
    setDefaults(krKind) {
      if (krKind === "monthly_metric") { period.value = "month"; mode.value = "every"; }
      else if (krKind === "quarterly_metric") { period.value = "quarter"; mode.value = "once"; }
    },
    sync(activeSection, krKind) {
      card._sync = () => sync(activeSection, krKind);
      sync(activeSection, krKind);
    },
    isBlank() {
      return !title.value.trim() && !shortLabel.value.trim() && !unit.value.trim()
        && !target.value.trim() && !weight.value.trim()
        && monthInputs.every(([, inp]) => !inp.value.trim());
    },
    read() {
      const draft = {title: title.value.trim(), kind: kind.value, primary: primary.box.checked};
      if (shortLabel.value.trim()) draft.shortLabel = shortLabel.value.trim();
      if (weight.value.trim()) draft.weight = toFraction(weight.value);
      if (kind.value !== "numeric") return {...draft, period: "check"};
      draft.unit = unit.value.trim();
      draft.operator = operator.value;
      draft.target = target.value.trim();
      draft.period = period.value;
      if (period.value === "month") draft.mode = mode.value;
      if (!ratio.box.disabled && ratio.box.checked) draft.ratio = true;
      if (proportional.box.checked) draft.proportional = true;
      if (!mWrap.hidden) {
        const mt = {};
        for (const [m, inp] of monthInputs) if (inp.value.trim()) mt[m] = inp.value.trim();
        if (Object.keys(mt).length) draft.monthlyTargets = mt;
      }
      return draft;
    },
  };
}

function buildCriteriaBuilder(ui, form, plan, existingCriteria = [], {defaultPrimary = true} = {}) {
  const {node, button} = ui;
  const wrap = node("div", "okr-form-part");
  const details = node("details", "kr-form-extra");
  details.append(node("summary", "", uiText("Дополнительно")));
  const list = node("div", "kr-criteria-builder");
  const addBtn = button(uiText("Добавить критерий"), "button button-secondary");
  const months = quarterMonths(plan);
  const cards = [];
  let curKind = "deadline";

  function syncCards() {
    const inDetails = curKind === "deadline";
    const activeSection = !inDetails || Boolean(details.open);
    const minCount = inDetails ? 0 : 1;
    cards.forEach(c => {
      c.removeBtn.disabled = cards.length <= minCount;
      c.sync(activeSection, curKind);
    });
    addBtn.disabled = cards.length >= 3;
  }
  details.addEventListener("toggle", syncCards);

  function addCard(initial = {}, {auto = false} = {}) {
    if (cards.length >= 3) return;
    const entry = buildCriterionCard(ui, initial, months, cardEl => {
      const idx = cards.findIndex(c => c.card === cardEl);
      if (idx >= 0) { cards.splice(idx, 1); cardEl.remove(); syncCards(); }
    }, ownerEl => {
      for (const c of cards) if (c.card !== ownerEl) c.setPrimary(false);
    });
    entry.auto = auto;
    if (!Object.keys(initial).length) entry.setDefaults(curKind);
    cards.push(entry);
    list.append(entry.card);
    syncCards();
  }

  addBtn.addEventListener("click", () => addCard({}));
  for (const existing of existingCriteria.slice(0, 3)) addCard(existing);

  function mount(krKind) {
    curKind = krKind;
    wrap.replaceChildren();
    if (krKind === "deadline") {
      for (let i = cards.length - 1; i >= 0; i--) {
        if (cards[i].auto && cards[i].isBlank()) {
          cards[i].card.remove();
          cards.splice(i, 1);
        }
      }
      details.append(list, addBtn);
      wrap.append(details);
    } else {
      wrap.append(list, addBtn);
      if (!cards.length) addCard({period: krKind === "monthly_metric" ? "month" : "quarter", mode: krKind === "monthly_metric" ? "every" : "once", primary: defaultPrimary}, {auto: true});
    }
    syncCards();
  }
  form.append(wrap);
  return {
    mount,
    unmount() { wrap.replaceChildren(); },
    read: () => {
      if (!wrap.children.length) return [];
      const active = curKind === "deadline" ? cards.filter(c => details.open || !c.isBlank()) : cards;
      return active.map(c => c.read());
    },
  };
}

async function submitKrForm({ui, create, isEdit, result, plan, initialKind, hasExistingCriteria, state}) {
  const {objSelect, title, krKind, weight, project, outcome, criteriaBuilder, readTasks, reason, confirmed} = state;
  const k = krKind.value;
  const wFrac = toFraction(weight.value);
  if (!isEdit) {
    const out = outcome.read();
    const crits = criteriaBuilder.read();
    return create("plan/okr/create", {
      objectiveId: objSelect.value, title: title.value.trim(), krKind: k,
      ...(wFrac != null ? {weight: wFrac} : {}),
      ...(project.value ? {contextProjectId: project.value} : {}),
      taskIds: readTasks(),
      ...(out && Object.keys(out).length ? {outcome: out} : {}),
      ...(crits.length ? {criteria: crits} : {}),
    });
  }
  let saved = null;
  let rev = result.revision;
  if (title.value.trim() !== result.title) {
    const renamed = await ui.api("plan/okr/rename", {id: result.id, kind: "key_result", title: title.value.trim(), revision: rev});
    rev = renamed.revision || rev;
    saved = renamed;
  }
  if (plan?.id) {
    const hadDeadline = Boolean(result.outcome?.due || result.outcome?.dueMonth || result.outcome?.dueQuarter || result.outcome?.proposedMonth);
    const clearDeadline = initialKind === "deadline" && k !== "deadline" && hadDeadline;
    saved = await ui.api("plan/outcome", {
      id: plan.id, ownerKey: "result/" + result.id, revision: plan.revision, mode: k,
      ...(k === "deadline" ? (outcome.read() || {}) : {}),
      ...(clearDeadline ? {clearDeadline: true} : {}),
      ...(reason.value.trim() ? {reason: reason.value.trim()} : {}),
      ...(confirmed.box.checked ? {ownerConfirmed: true} : {}),
    });
  }
  if (!hasExistingCriteria && k !== "deadline") {
    for (const crit of criteriaBuilder.read()) {
      const added = await create("plan/okr/criterion", {id: result.id, revision: rev, ...crit});
      rev = added?.revision || rev;
    }
  }
  const prevW = result.weight != null ? String(result.weight) : null;
  if (wFrac !== null && wFrac !== prevW) {
    saved = await ui.api("plan/okr/weight", {id: result.id, weight: wFrac, revision: rev});
  }
  return saved;
}

export function openKrForm(ui, {
  plan = null, objectives = [], tasks = [], projects = [],
  result = null, objectiveId = "", done = null, trigger = null,
}) {
  if (editorDialogOpen()) return null;
  const {node, labelled, button} = ui;
  const isEdit = Boolean(result);
  const initialKind = isEdit ? resolveKrKind(result) : "deadline";
  const form = node("form", "gantt-form dialog-form okr-form");

  const objSelect = makeSelect(ui, "objectiveId", [
    ["", uiText("Выберите цель")],
    ...objectives.map(o => [o.id, o.title]),
  ], result?.objectiveId || objectiveId || (objectives.length === 1 ? objectives[0].id : ""));
  objSelect.required = true;
  if (isEdit && result.objectiveId) objSelect.disabled = true;

  const title = node("input"); title.type = "text"; title.name = "title"; title.required = true;
  title.value = result?.title || "";
  const weight = node("input"); weight.type = "number"; weight.name = "weight"; weight.min = "0"; weight.max = "100"; weight.step = "any";
  weight.value = result?.weight != null ? String(Math.round(Number(result.weight) * 10000) / 100) : "";
  const krKind = makeSelect(ui, "krKind", [
    ["monthly_metric", uiText("Ежемесячная метрика")],
    ["quarterly_metric", uiText("Квартальная метрика")],
    ["deadline", uiText("Проектный КР")],
  ], initialKind);
  const project = makeSelect(ui, "contextProjectId", [
    ["", uiText("Без привязки")],
    ...projects.map(p => [p.id, p.title]),
  ], result?.contextProjects?.[0]?.id || "");
  const headerGrid = node("div", "kr-form-grid");
  headerGrid.append(
    labelled(uiText("Цель"), objSelect), labelled(uiText("Тип результата"), krKind),
    labelled(uiText("Вес КР в цели, %"), weight), labelled(uiText("Контекстный проект"), project),
  );
  form.append(labelled(uiText("Название ключевого результата"), title), headerGrid);

  const outcome = buildOutcomeSection(ui, form, result?.outcome || {});
  const reason = node("input"); reason.type = "text"; reason.name = "reason"; reason.maxLength = 600;
  const reasonWrap = labelled(uiText("Основание изменения"), reason);
  const confirmed = makeTick(ui, uiText("Подтверждаю решение вручную"), "ownerConfirmed", isEdit);
  form.append(reasonWrap, confirmed.wrap);

  const criteriaBuilder = buildCriteriaBuilder(ui, form, plan, [], {defaultPrimary: !isEdit || Boolean(result?.unit)});
  const readTasks = isEdit ? () => result.taskIds || [] : taskChecklist(ui, form, tasks, result?.taskIds || []);
  const hasExistingCriteria = isEdit && Boolean((result?.criteria || []).length);

  function syncMode() {
    const k = krKind.value;
    outcome.sync(k === "deadline");
    if (!hasExistingCriteria && (!isEdit || k !== "deadline")) criteriaBuilder.mount(k);
    else criteriaBuilder.unmount?.();
    const hadDeadline = Boolean(result?.outcome?.due || result?.outcome?.dueMonth || result?.outcome?.dueQuarter || result?.outcome?.proposedMonth);
    const switchingOffDeadline = isEdit && initialKind === "deadline" && k !== "deadline" && hadDeadline;
    reasonWrap.hidden = confirmed.wrap.hidden = reason.disabled = !isEdit;
    reason.required = switchingOffDeadline;
  }
  krKind.addEventListener("change", syncMode);
  syncMode();

  const errors = node("div"); errors.setAttribute("role", "alert");
  const actions = node("div", "work-tools");
  const submit = node("button", "button button-primary", isEdit ? uiText("Сохранить") : uiText("Создать результат"));
  submit.type = "submit";
  actions.append(submit, button(uiText("Отмена"), "button button-secondary", () => dialog.requestClose()));
  form.append(errors, actions);

  const dialog = openEditorDialog({
    title: isEdit ? uiText("Изменить КР") : uiText("Добавить ключевой результат"),
    context: isEdit ? result.title : (plan?.title || ""), trigger, content: form, size: "full",
    initialFocus: title, isBusy: () => submit.disabled,
  });

  const create = createRequest(ui.api);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled || !form.reportValidity()) return;
    const previousFocus = rememberFocus(form);
    errors.replaceChildren();
    submit.disabled = form.inert = true;
    try {
      const saved = await submitKrForm({
        ui, create, isEdit, result, plan, initialKind, hasExistingCriteria,
        state: {objSelect, title, krKind, weight, project, outcome, criteriaBuilder, readTasks, reason, confirmed},
      });
      dialog.close();
      if (typeof done === "function") await done(saved);
    } catch (error) {
      renderConflictAction(errors, error, {
        reloadLabel: uiText("Перечитать данные"), buttonClass: "text-link",
        onReload: () => dialog.requestClose(() => ui.go(location.hash)),
        noticeFn: ui.notice, buttonFn: ui.button,
      });
      errors.scrollIntoView?.({block: "nearest"});
    } finally {
      submit.disabled = form.inert = false;
      if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => errors.querySelector("button") || submit});
    }
  });
  return dialog;
}

export function krFormTrigger(ui, options) {
  const trigger = ui.button(uiText("Добавить ключевой результат"), "okr-editor button button-secondary", () => {
    openKrForm(ui, {...options, trigger});
  });
  trigger.setAttribute("aria-haspopup", "dialog");
  return trigger;
}
