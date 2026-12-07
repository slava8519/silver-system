import {uiText} from "../shared/i18n.js";
import {randomRequestId} from "../shared/api.js";
import {renderConflictAction} from "../shared/conflict.js";
import {openEditorDialog} from "../shared/editor-dialog.js";

// Each editor is built on demand so a board with many results keeps its reading view light.
export function editor(ui, caption, submitText, build) {
  const {node, button, notice} = ui;
  const box = node("details", "okr-editor");
  const summary = node("summary", "text-link", caption);
  box.append(summary);
  box.addEventListener("toggle", () => {
    if (!box.open || box.querySelector("form")) return;
    const form = node("form", "okr-form");
    const save = build(form);
    const status = node("div");
    const submit = node("button", "button button-primary", submitText);
    submit.type = "submit";
    const cancel = button(uiText("Отмена"), "button button-secondary", () => {
      box.open = false;
      form.remove();
      summary.focus();
    });
    const controls = node("div", "work-tools");
    controls.append(submit, cancel);
    form.append(controls, status);
    box.append(form);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = cancel.disabled = true;
      status.replaceChildren();
      try {
        await save();
      } catch (error) {
        renderConflictAction(status, error, {
          reloadLabel: uiText("Перечитать данные"),
          buttonClass: "button button-secondary",
          onReload: () => ui.go(location.hash),
          noticeFn: notice,
          buttonFn: button
        });
      } finally {
        submit.disabled = cancel.disabled = false;
      }
    });
  });
  return box;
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
    const requestId = randomRequestId();
    return async () => done(await ui.api("plan/create", {title: title.value.trim(), requestId}));
  });
}

export function objectiveEditor(ui, planId, directions, done) {
  return editor(ui, uiText("Добавить цель"), uiText("Создать цель"), form => {
    const title = field(ui, form, uiText("Формулировка цели"), "title");
    const direction = ui.node("select");
    direction.name = "direction";
    direction.required = true;
    direction.append(ui.option("", uiText("Выберите направление")));
    for (const row of directions) direction.append(ui.option(row.id, row.title));
    if (directions.length === 1) direction.value = directions[0].id;
    form.append(ui.labelled(uiText("Направление цели"), direction));
    const requestId = randomRequestId();
    return async () => done(await ui.api("plan/objective/create", {
      planId, title: title.value.trim(), direction: direction.value, requestId
    }));
  });
}

export const taskScope = row => row.projectTitle || row.directionTitle || row.project || row.direction || "";

function taskPicker(ui, form, rows, multiple) {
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
  const selected = new Set();
  let offset = 0;
  const size = 15;
  function tally() {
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

export function resultEditor(ui, objectives, tasks, done) {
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
    const requestId = randomRequestId();
    return async () => done(await ui.api("plan/okr/create", {
      objectiveId: objective.value, title: title.value.trim(), ...(unit.value.trim() ? {unit: unit.value.trim()} : {}), ...(target.value.trim() ? {target: target.value.trim()} : {}),
      taskIds: [...selected], requestId
    }));
  });
}

export function linkEditor(ui, result, tasks, done) {
  return editor(ui, uiText("Привязать задачу"), uiText("Привязать"), form => {
    const selected = taskPicker(ui, form, tasks.filter(row => !result.taskIds.includes(row.id)), false);
    return async () => {
      const [taskId] = selected;
      if (!taskId) throw new Error(uiText("Выберите задачу для этого результата."));
      await done(await ui.api("plan/okr/link", {id: result.id, taskId, revision: result.revision}));
    };
  });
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
      ui.go("#okr?" + new URLSearchParams({plan: objective.planId}));
    };
  });
}

function actionDialog(ui, caption, context, trigger, submitLabel, build, done) {
  const form = ui.node("form", "gantt-form dialog-form");
  const {focus, save} = build(form);
  const submit = ui.node("button", "button button-primary", submitLabel);
  submit.type = "submit";
  const actions = ui.node("div", "work-tools");
  const errors = ui.node("div"); errors.setAttribute("role", "alert");
  const dialog = openEditorDialog({title:caption, context, trigger, content:form, size:"compact",
    initialFocus:focus, isBusy:() => submit.disabled});
  actions.append(submit, ui.button(uiText("Отмена"), "button button-secondary", () => dialog.requestClose()));
  form.append(errors, actions);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    errors.replaceChildren();
    try {
      const saved = await save();
      dialog.close();
      try {
        await done(saved);
      } catch (error) {
        if (trigger.isConnected) trigger.after(ui.notice(uiText("Сохранено. Не удалось обновить страницу. ") + error.message));
      }
    } catch (error) {
      renderConflictAction(errors, error, {
        reloadLabel: uiText("Перечитать карточку"),
        buttonClass: "text-link",
        onReload: () => dialog.requestClose(() => ui.go(location.hash)),
        noticeFn: ui.notice,
        buttonFn: ui.button
      });
    } finally { submit.disabled = false; }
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

export function initiativeButton(ui, card, projects, done) {
  const caption = uiText("Добавить инициативу");
  const button = ui.button(caption, "button button-secondary okr-add-initiative", () => {
    actionDialog(ui, caption, card.title, button, uiText("Создать инициативу"), form => {
      const title = field(ui, form, uiText("Название инициативы"), "title");
      const project = ui.node("select"); project.name = "projectId";
      project.append(ui.option("", uiText("Без проекта · в направлении КР")));
      for (const entry of projects) project.append(ui.option(entry.id, entry.title));
      if (projects.length) form.append(ui.labelled(uiText("Проект"), project));
      const requestId = randomRequestId();
      return {focus:title, save:() => ui.api("plan/okr/initiative", {id:card.id, revision:card.revision,
        title:title.value.trim(), requestId, ...(project.value ? {projectId:project.value} : {})})};
    }, done);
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
