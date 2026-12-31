import {uiText} from "../shared/i18n.js";
import {createRequest} from "../shared/api.js";
import {openFormActionDialog} from "../shared/editor-dialog.js";
import {previewChange} from "./gantt-edit-preview.js";
import {krFormTrigger, openKrForm, taskPicker, taskScope} from "./gantt-kr-form.js";
export {krFormTrigger, openKrForm, taskPicker, taskScope};
export {openCarryoverModal} from "./gantt-carryover-modal.js";
export {openWeightModal} from "./gantt-weight-modal.js";

/**
 * Shared OKR objective/key-result reorder mutation used by both OKR board and delivery report.
 */
export async function reorderPlanItems(ui, {
  planId, revision, kind, ownerId = null, list, id, delta, canSwap = null,
}) {
  const idx = list.findIndex(r => r.id === id);
  const targetIdx = idx + delta;
  if (idx < 0 || targetIdx < 0 || targetIdx >= list.length) return false;
  if (canSwap && !canSwap(list[idx], list[targetIdx])) return false;
  const ids = list.map(r => r.id);
  [ids[idx], ids[targetIdx]] = [ids[targetIdx], ids[idx]];
  await ui.api("plan/okr/order", kind === "objective"
    ? {id: planId, revision, objectiveOrder: ids}
    : {id: planId, revision, objectiveId: ownerId, resultOrder: ids});
  return true;
}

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
  return openFormActionDialog(ui, {
    title: caption,
    context,
    trigger,
    submitLabel,
    reloadLabel,
    build(form, {submit}) {
      const {focus, save, change, needsPreview} = build(form);
      const commit = change ? previewChange(ui, form, submit, change, needsPreview) : async () => ({saved: await save()});
      return {
        focus,
        async onSubmit({dialog}) {
          const result = await commit();
          if (!result || result.saved === null) return true;
          dialog.close();
          try {
            await done(result.saved);
          } catch (error) {
            if (trigger?.isConnected) trigger.after(ui.notice(uiText("Сохранено. Не удалось обновить страницу. ") + error.message));
          }
          return true;
        },
      };
    },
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
