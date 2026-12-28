import {uiText} from "../shared/i18n.js";
import {createRequest} from "../shared/api.js";
import {renderConflictAction} from "../shared/conflict.js";
import {editorDialogOpen, openEditorDialog, rememberFocus, restoreFocus} from "../shared/editor-dialog.js";
import {previewChange} from "./gantt-edit-preview.js";
export {krFormTrigger, openKrForm} from "./gantt-kr-form.js";
export {openCarryoverModal} from "./gantt-carryover-modal.js";
export {openWeightModal} from "./gantt-weight-modal.js";

// Keep unsaved inputs out of the board's replaceable DOM. The shared
// editor guards navigation and closes only once the write is acknowledged.
export function editor(ui, caption, submitText, build, done, context = "") {
  const trigger = ui.button(caption, "okr-editor button button-secondary", () => {
    actionDialog(ui, caption, context, trigger, submitText, form => {
      form.classList.add("okr-form");
      const save = build(form);
      return {focus:form.querySelector("input,select,textarea"), ...(typeof save === "function" ? {save} : save)};
    }, done, uiText("Перечитать данные"));
  });
  trigger.setAttribute("aria-haspopup", "dialog");
  return trigger;
}

export function field(ui, form, title, name, type = "text") {
  const input = ui.node("input");
  input.name = name;
  input.type = type;
  input.required = true;
  form.append(ui.labelled(title, input));
  return input;
}

export function planEditor(ui, done) {
  return editor(ui, uiText("Создать план периода"), uiText("Создать план"), form => {
    const title = field(ui, form, uiText("Название плана или периода"), "title");
    const period = ui.node("input");
    period.name = "period";
    period.type = "text";
    period.placeholder = "2027-Q1";
    period.pattern = "^(?!0000)\\d{4}-Q[1-4]$";
    form.append(ui.labelled(uiText("Квартал (ГГГГ-Q1..Q4, необязательно)"), period));
    const status = ui.node("select");
    status.name = "status";
    status.append(
      ui.option("active", uiText("Активный (в работе)")),
      ui.option("draft", uiText("Черновик (сборка и согласование)")),
    );
    form.append(ui.labelled(uiText("Статус плана"), status));
    let statusTouched = false;
    status.addEventListener("change", () => { statusTouched = true; });
    period.addEventListener("input", () => {
      if (statusTouched) return;
      const m = /^(?!0000)(\d{4})-Q([1-4])$/.exec(period.value.trim());
      if (!m) return;
      const qStart = Date.UTC(Number(m[1]), (Number(m[2]) - 1) * 3, 1);
      if (qStart > Date.now()) status.value = "draft";
    });
    const create = createRequest(ui.api);
    return () => {
      const p = period.value.trim();
      const payload = {title: title.value.trim()};
      if (p) payload.period = p;
      if (p || statusTouched || status.value === "draft") payload.status = status.value;
      return create("plan/create", payload);
    };
  }, done);
}

export function objectiveEditor(ui, planId, directions, done, planTitle) {
  return editor(ui, uiText("Добавить цель"), uiText("Создать цель"), form => {
    const title = field(ui, form, uiText("Формулировка цели"), "title");
    const direction = ui.node("select");
    direction.name = "direction";
    direction.required = true;
    direction.append(ui.option("", uiText("Выберите направление")));
    for (const row of directions) direction.append(ui.option(row.id, row.title));
    if (directions.length === 1) direction.value = directions[0].id;
    form.append(ui.labelled(uiText("Направление цели"), direction));
    const create = createRequest(ui.api);
    return () => create("plan/objective/create", {
      planId, title: title.value.trim(), direction: direction.value
    });
  }, done, planTitle);
}

export const taskScope = row => row.projectTitle || row.directionTitle || row.project || row.direction || "";

export function taskPicker(ui, form, rows, multiple) {
  const {node, labelled, button, counted} = ui;
  const group = node("fieldset", "okr-picker");
  group.append(node("legend", "", multiple ? uiText("Связанные задачи") : uiText("Задача")));
  const search = node("input");
  search.type = "search";
  search.addEventListener("keydown", event => { if (event.key === "Enter") event.preventDefault(); });
  group.append(labelled(uiText("Поиск по названию, проекту или направлению"), search));
  const list = node("div", "okr-choices");
  const pages = node("div", "okr-pager");
  const picked = node("p", "gantt-context");
  picked.setAttribute("aria-live", "polite");
  group.append(list, pages, picked);
  form.append(group);
  // Filtering replaces the checkbox nodes. Keep the actual selection in
  // the dialog's dirty check even when every selected row is off screen.
  const selection = node("input");
  selection.type = "hidden";
  group.append(selection);
  const selected = new Set();
  let offset = 0;
  const size = 15;
  function tally() {
    selection.value = [...selected].join("\n");
    picked.textContent = selected.size ? uiText("Выбрано: ") + counted(selected.size, [uiText("задача"),uiText("задачи"),uiText("задач")]) : "";
  }
  function draw() {
    const q = search.value.trim().toLocaleLowerCase("ru");
    const found = rows.filter(row => [row.title, row.projectTitle, row.directionTitle, row.id]
      .some(value => value?.toLocaleLowerCase("ru").includes(q)));
    list.replaceChildren();
    for (const row of found.slice(offset, offset + size)) {
      const label = node("label", "okr-choice");
      const box = node("input");
      box.type = multiple ? "checkbox" : "radio";
      box.name = "taskId";
      box.value = row.id;
      box.checked = selected.has(row.id);
      box.addEventListener("change", () => {
        if (!multiple) selected.clear();
        if (box.checked) selected.add(row.id);
        else selected.delete(row.id);
        tally();
      });
      const copy = node("span");
      copy.append(node("span", "", row.title), node("small", "gantt-context", taskScope(row)));
      label.append(box, copy);
      list.append(label);
    }
    if (!found.length) list.append(node("p", "gantt-context", rows.length ? uiText("Совпадений нет.") : uiText("Доступных задач пока нет.")));
    pages.replaceChildren();
    if (found.length > size) {
      const prev = button(uiText("Назад"), "text-link", () => { offset -= size; draw(); });
      const next = button(uiText("Дальше"), "text-link", () => { offset += size; draw(); });
      prev.disabled = offset === 0;
      next.disabled = offset + size >= found.length;
      pages.append(prev, node("span", "gantt-context", (offset + 1) + "–" + Math.min(offset + size, found.length) + uiText(" из ") + found.length), next);
    }
  }
  search.addEventListener("input", () => { offset = 0; draw(); });
  draw();
  return selected;
}

export function resultEditor(ui, objectives, tasks, done, planTitle) {
  return editor(ui, uiText("Добавить ключевой результат"), uiText("Создать результат"), form => {
    const objective = ui.node("select");
    objective.name = "objectiveId";
    objective.required = true;
    objective.append(ui.option("", uiText("Выберите цель")));
    for (const row of objectives) objective.append(ui.option(row.id, row.title));
    if (objectives.length === 1) objective.value = objectives[0].id;
    form.append(ui.labelled(uiText("Цель"), objective));
    const title = field(ui, form, uiText("Название ключевого результата"), "title");
    const metrics = ui.node("div", "okr-metric-fields");
    const unit = field(ui, metrics, uiText("Единица измерения (для числового КР)"), "unit");
    unit.required = false;
    const target = field(ui, metrics, uiText("Ориентир (необязательно)"), "target");
    target.inputMode = "decimal";
    target.required = false;
    form.append(metrics);
    const selected = taskPicker(ui, form, tasks, true);
    const create = createRequest(ui.api);
    return () => create("plan/okr/create", {
      objectiveId: objective.value, title: title.value.trim(), ...(unit.value.trim() ? {unit: unit.value.trim()} : {}), ...(target.value.trim() ? {target: target.value.trim()} : {}),
      taskIds: [...selected]
    });
  }, done, planTitle);
}

export function linkEditor(ui, result, tasks, done) {
  return editor(ui, uiText("Привязать задачу"), uiText("Привязать"), form => {
    const selected = taskPicker(ui, form, tasks.filter(row => !result.taskIds.includes(row.id)), false);
    return {needsPreview: () => Boolean(result.planId), change: () => {
      const [taskId] = selected;
      if (!taskId) throw new Error(uiText("Выберите задачу для этого результата."));
      return resultLink(result, taskId, true);
    }};
  }, done, result.title);
}

export function resultLink(result, taskId, present) {
  return {
    route: present ? "plan/okr/link" : "plan/okr/unlink",
    payload: {id: result.id, taskId, revision: result.revision},
    confirm: present ? uiText("Привязать") : uiText("Отвязать инициативу"),
  };
}

export function assignmentEditor(ui, card, options) {
  const objectives = options.objectives.filter(row => row.direction === card.direction);
  const plans = new Map(options.plans.map(row => [row.id, row.title]));
  if (!objectives.length) {
    const empty = ui.node("p", "gantt-context", uiText("Чтобы включить результат в план, создайте цель в том же направлении. "));
    empty.append(ui.link(uiText("Проекты и Гант"), "#activity", "text-link"));
    return empty;
  }
  return editor(ui, uiText("Включить в цель плана"), uiText("Включить в цель"), form => {
    const select = ui.node("select");
    select.name = "objectiveId";
    select.required = true;
    select.append(ui.option("", uiText("Выберите цель")));
    for (const row of objectives) select.append(ui.option(row.id, (plans.get(row.planId) || row.planId) + " · " + row.title));
    form.append(ui.labelled(uiText("План и цель"), select));
    return async () => {
      const objective = objectives.find(row => row.id === select.value);
      await ui.api("plan/okr/assign", {id: card.id, objectiveId: objective.id, revision: card.revision});
      return objective.planId;
    };
  }, plan => ui.go("#okr?" + new URLSearchParams({plan})), card.title);
}

export function actionDialog(ui, caption, context, trigger, submitLabel, build, done, reloadLabel = uiText("Перечитать карточку")) {
  if (editorDialogOpen()) return;
  const form = ui.node("form", "gantt-form dialog-form");
  const {focus, save, change, needsPreview} = build(form);
  const submit = ui.node("button", "button button-primary", submitLabel);
  submit.type = "submit";
  const commit = change ? previewChange(ui, form, submit, change, needsPreview) : async () => ({saved: await save()});
  const actions = ui.node("div", "work-tools");
  const errors = ui.node("div"); errors.setAttribute("role", "alert");
  const dialog = openEditorDialog({title:caption, context, trigger, content:form, size:"compact",
    initialFocus:focus, isBusy:() => submit.disabled});
  actions.append(submit, ui.button(uiText("Отмена"), "button button-secondary", () => dialog.requestClose()));
  form.append(errors, actions);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const previousFocus = rememberFocus(form);
    form.inert = submit.disabled = true;
    errors.replaceChildren();
    try {
      const result = await commit();
      if (!result) return;
      dialog.close();
      try {
        await done(result.saved);
      } catch (error) {
        if (trigger.isConnected) trigger.after(ui.notice(uiText("Сохранено. Не удалось обновить страницу. ") + error.message));
      }
    } catch (error) {
      renderConflictAction(errors, error, {
        reloadLabel,
        buttonClass: "text-link",
        onReload: () => dialog.requestClose(() => ui.go(location.hash)),
        noticeFn: ui.notice,
        buttonFn: ui.button
      });
      errors.scrollIntoView({block: "nearest"});
    } finally {
      form.inert = submit.disabled = false;
      if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => errors.querySelector("button") || submit});
    }
  });
}

const wordingLabels = {
  objective: [uiText("Изменить цель"), uiText("Формулировка цели")],
  key_result: [uiText("Изменить КР"), uiText("Формулировка ключевого результата")],
  task: [uiText("Изменить инициативу"), uiText("Формулировка инициативы")]
};

export function wordingButton(ui, row, kind, done, resultId) {
  const [caption, label] = wordingLabels[kind];
  const button = ui.button(caption, "okr-row-action", () => {
    actionDialog(ui, caption, row.title, button, uiText("Сохранить"), form => {
      const title = ui.node("textarea");
      title.name = "title"; title.rows = 3; title.required = true; title.value = row.title;
      form.append(ui.labelled(label, title));
      return {focus:title, save:() => ui.api("plan/okr/rename", {
        id:row.id, kind, title:title.value.trim().replace(/\s*[\r\n]+\s*/g, " "), revision:row.revision, ...(resultId ? {resultId} : {})
      })};
    }, done);
  });
  return button;
}

// A task can be shared by multiple KRs. Only infer its owner from the
// selected occurrence, the active filter, or an unambiguous single match.
export function initiativeTargets({plan, scope, selected, selectedEntryKey}, resultId) {
  const cards = [];
  for (const goal of plan.objectives) {
    for (const kr of goal.results) {
      if (resultId && kr.id !== resultId) continue;
      const context = [goal.directionTitle, goal.title, kr.id].filter(Boolean).join(" · ");
      cards.push({...kr, context, goalId:goal.id});
    }
  }
  const occurrence = plan.tree?.find(entry => entry.key === selectedEntryKey && entry.id === selected);
  const scoped = cards.filter(card => !scope || card.id === scope || card.goalId === scope);
  const linked = scoped.filter(card => card.taskIds.includes(selected));
  const preferred = scoped.find(card => "result/" + card.id === selected || card.id === scope)
    || linked.find(card => card.id === occurrence?.resultId) || (linked.length === 1 ? linked[0] : null);
  return {cards, selected: preferred?.id};
}

function optionTitles(rows) {
  const counts = new Map();
  for (const row of rows) counts.set(row.title, (counts.get(row.title) || 0) + 1);
  return row => counts.get(row.title) > 1 ? row.title + " · " + (row.context || row.id) : row.title;
}

export function initiativeForm(ui, trigger, {cards, context, selected = "", projects, done}) {
  actionDialog(ui, uiText("Добавить инициативу"), context, trigger, uiText("Создать инициативу"), form => {
    const result = ui.node("select");
    if (cards.length > 1) {
      result.name = "resultId"; result.required = true;
      result.append(ui.option("", uiText("Выберите КР")));
      const label = optionTitles(cards);
      for (const card of cards) result.append(ui.option(card.id, label(card)));
      result.value = selected || "";
      form.append(ui.labelled(uiText("Ключевой результат"), result));
    }
    const title = field(ui, form, uiText("Название инициативы"), "title");
    const project = ui.node("select"); project.name = "projectId";
    project.append(ui.option("", uiText("Без проекта · в направлении КР")));
    const projectLabel = optionTitles(projects);
    for (const entry of projects) project.append(ui.option(entry.id, projectLabel(entry)));
    if (projects.length) form.append(ui.labelled(uiText("Проект"), project));
    const create = createRequest(ui.api);
    return {focus: cards.length > 1 && !result.value ? result : title, save: () => {
      const card = cards.length === 1 ? cards[0] : cards.find(item => item.id === result.value);
      return create("plan/okr/initiative", {id:card.id, revision:card.revision,
        title:title.value.trim(), ...(project.value ? {projectId:project.value} : {})});
    }};
  }, done);
}

export function initiativeButton(ui, card, projects, done) {
  const button = ui.button(uiText("Добавить инициативу"), "button button-secondary okr-add-initiative", () => {
    initiativeForm(ui, button, {cards: [card], context: card.title, projects, done});
  });
  return button;
}

export function rowActions(ui, label, ...actions) {
  const box = ui.node("details", "okr-row-actions");
  const summary = ui.node("summary", "", uiText("Действия"));
  summary.setAttribute("aria-label", label);
  const menu = ui.node("div", "okr-row-menu");
  menu.append(...actions.filter(Boolean)); box.append(summary, menu);
  return box;
}

export function openOkrMoveModal(ui, {plan, result, objectives = [], done, trigger = null}) {
  const targets = objectives.filter(o => o.id !== result?.objectiveId);
  if (!result || !targets.length) return null;
  actionDialog(ui, uiText("Перенести КР"), result.title, trigger, uiText("Проверить перенос"), form => {
    const target = ui.node("select");
    target.name = "targetObjectiveId";
    target.required = true;
    target.append(ui.option("", uiText("Выберите цель")));
    for (const o of targets) target.append(ui.option(o.id, o.title));
    const allowDir = ui.node("input");
    allowDir.type = "checkbox";
    allowDir.name = "allowDirectionChange";
    const allowWrap = ui.node("label", "okr-tick");
    allowWrap.append(allowDir, ui.node("span", "", uiText("Разрешить смену направления")));
    const previewBox = ui.node("div", "gantt-date-preview");
    form.append(ui.labelled(uiText("Целевая цель"), target), allowWrap, previewBox);
    const syncDir = () => {
      const chosen = targets.find(o => o.id === target.value);
      const diff = Boolean(chosen && result.direction && chosen.direction && chosen.direction !== result.direction);
      allowWrap.hidden = !diff;
      if (!diff) allowDir.checked = false;
    };
    let token = null;
    const reset = () => { token = null; previewBox.replaceChildren(); syncDir(); };
    target.addEventListener("change", reset);
    allowDir.addEventListener("change", () => { token = null; previewBox.replaceChildren(); });
    syncDir();
    return {
      focus: target,
      async save() {
        const base = {
          id: result.id, planId: plan?.id, targetObjectiveId: target.value, revision: result.revision,
          ...(allowDir.checked ? {allowDirectionChange: true} : {}),
        };
        if (!token) {
          const preview = await ui.api("plan/okr/move", {...base, preview: true});
          token = preview.token;
          previewBox.replaceChildren(
            ui.node("strong", "", uiText("Предпросмотр переноса")),
            ui.node("p", "", uiText("Задачи и критерии КР сохранятся.")),
          );
          if (preview.warnings?.length) previewBox.append(ui.node("p", "", preview.warnings.join(" · ")));
          const btn = form.querySelector('button[type="submit"]');
          if (btn) btn.textContent = uiText("Перенести КР");
          return null;
        }
        return ui.api("plan/okr/move", {...base, token});
      },
    };
  }, done);
}

export function openOkrDeleteModal(ui, {kind, item, plan, objectives = [], done, trigger = null}) {
  if (!item) return null;
  const label = kind === "objective" ? uiText("Удалить цель") : kind === "plan" ? uiText("Удалить план") : uiText("Удалить КР");
  actionDialog(ui, label, item.title, trigger, uiText("Проверить удаление"), form => {
    const isNonEmptyObj = kind === "objective" && Boolean(item.results?.length);
    const otherGoals = objectives.filter(o => o.id !== item.id);
    const modeSel = ui.node("select");
    modeSel.name = "deleteMode";
    const targetGoal = ui.node("select");
    targetGoal.name = "reassignTo";
    const targetWrap = ui.labelled(uiText("Перенести КР в цель"), targetGoal);
    if (isNonEmptyObj) {
      modeSel.append(ui.option("cascade", uiText("Удалить КР черновика (задачи сохранятся)")));
      if (otherGoals.length) modeSel.append(ui.option("reassign", uiText("Перенести КР в другую цель")));
      for (const o of otherGoals) targetGoal.append(ui.option(o.id, o.title));
      form.append(ui.labelled(uiText("Ключевые результаты цели"), modeSel), targetWrap);
    }
    const previewBox = ui.node("div", "gantt-date-preview");
    previewBox.append(ui.node("p", "", uiText("Задачи в Tasks/ и проекты в Projects/ не удаляются.")));
    form.append(previewBox);
    let token = null;
    const sync = () => {
      token = null;
      targetWrap.hidden = targetGoal.disabled = !isNonEmptyObj || modeSel.value !== "reassign";
    };
    modeSel.addEventListener("change", sync);
    targetGoal.addEventListener("change", () => { token = null; });
    sync();
    return {
      focus: isNonEmptyObj ? modeSel : null,
      async save() {
        const route = kind === "plan" ? "plan/delete" : "plan/okr/delete";
        const base = {
          id: item.id, revision: item.revision || plan?.revision,
          ...(isNonEmptyObj && modeSel.value === "cascade" ? {cascadeResults: true} : {}),
          ...(isNonEmptyObj && modeSel.value === "reassign" ? {reassignTo: targetGoal.value} : {}),
        };
        if (!token) {
          const preview = await ui.api(route, {...base, preview: true});
          token = preview.token;
          previewBox.replaceChildren(
            ui.node("strong", "", uiText("Предпросмотр удаления")),
            ui.node("p", "", preview.keptTasks?.length
              ? uiText("Задачи сохранятся в Tasks/: ") + preview.keptTasks.length
              : uiText("Карточка будет удалена без удаления общих задач.")),
          );
          const btn = form.querySelector('button[type="submit"]');
          if (btn) btn.textContent = label;
          return null;
        }
        return ui.api(route, {...base, token});
      },
    };
  }, done);
}
