import {uiText} from "../shared/i18n.js";
import {editorDialogOpen} from "../shared/editor-dialog.js";
import {actionDialog, openKrForm, resultLink, taskPicker} from "./gantt-okr-forms.js";
export {openKrForm};
export {krKindFilter} from "./gantt-layers.js";
export {draftModeBadge, draftToggleControl, isDraftShowMode, quarterMonths, readDraftParam, withDraftParam} from "./draft-mode.js";

export function planScopeLabel(exclusion) {
  return exclusion ? uiText("Вне расчёта · ") + exclusion.reason : "";
}

function editable(plan) {
  return plan?.revision && plan.scope !== "project" && plan.status !== "closed";
}

export function planScopeButton(ui, {plan, kind, id, title, exclusion, refresh}) {
  if (!editable(plan) || !["objective", "key_result", "task", "group"].includes(kind)) return null;
  const decision = plan.exclusions?.find(item => item.kind === kind && item.id === id) ||
    (exclusion?.kind === kind && exclusion.id === id ? exclusion : null);
  if (exclusion && !decision) return null;
  const label = decision ? uiText("Вернуть в расчёт") : uiText("Исключить из расчёта");
  const trigger = ui.button(label, "gantt-action gantt-scope-action", () => {
    actionDialog(ui, label, title, trigger, label, form => {
      form.append(ui.node("p", "gantt-decision-context", uiText("План · ") + plan.title));
      const reason = ui.node("input");
      if (decision) {
        form.append(ui.node("p", "", planScopeLabel(decision)));
        form.append(ui.node("p", "gantt-form-hint", uiText("Строка снова войдёт в расчёт. Доли пересчитаются по исходным весам.")));
      } else {
        reason.type = "text";
        reason.name = "reason";
        reason.required = true;
        reason.maxLength = 240;
        reason.placeholder = uiText("Например, перенос на следующий квартал");
        const hint = kind === "objective"
          ? uiText("Готовность цели сохранится. Доля каждой оставшейся цели в итоге периода будет одинаковой.")
          : uiText("Готовность строки сохранится. Доли оставшихся строк пересчитаются пропорционально их исходным весам.");
        form.append(ui.labelled(uiText("Причина исключения"), reason), ui.node("p", "gantt-form-hint", hint));
      }
      return {focus: decision ? null : reason, change: () => ({route:"plan/scope", payload:{
        id:plan.id, kind, rowId:id, revision:plan.revision, reason:decision ? null : reason.value.trim(),
      }})};
    }, () => refresh(decision ? uiText("Строка возвращена в расчёт.") : uiText("Строка исключена из расчёта.")),
    uiText("Перечитать план"));
  });
  return trigger;
}

function membership(plan, taskId, present, target) {
  const payload = {id: plan.id, taskId, revision: plan.revision, present};
  if (target) Object.assign(payload, {targetPlanId: target.id, targetRevision: target.revision});
  const confirm = present ? uiText("Добавить в план") : target ? uiText("Перенести") : uiText("Снять с плана");
  return {route: "plan/membership", payload, confirm};
}

export async function addPlanTask(ui, plan, trigger, done, tasks) {
  if (!editable(plan) || editorDialogOpen() || trigger.disabled) return;
  trigger.disabled = true;
  try {
    const choices = tasks || (await ui.api("plan/okr-options")).tasks;
    if (!trigger.isConnected) return;
    actionDialog(ui, uiText("Привязать задачу к плану"), plan.title, trigger, uiText("Добавить в план"), form => {
      form.append(ui.node("p", "gantt-form-hint", uiText("Карточка останется общей. Связи с КР можно настроить отдельно.")));
      const selected = taskPicker(ui, form, choices, false);
      return {focus: form.querySelector("input"), change: () => {
        const [taskId] = selected;
        if (!taskId) throw Error(uiText("Выберите задачу"));
        return membership(plan, taskId, true);
      }};
    }, done, uiText("Перечитать план"));
  } catch (error) {
    if (trigger.isConnected) trigger.after(ui.notice(error.message));
  } finally { trigger.disabled = false; }
}

function parentChange(plan, row, parentId) {
  return {route:"plan/parent", payload:{id:plan.id, taskId:row.id, parentId, revision:plan.revision}};
}

function membershipFields(ui, form, plan, row) {
  const results = (plan.objectives || []).flatMap(goal => goal.results);
  const {node, option, labelled, api} = ui;
  const action = node("select");
  action.name = "action";
  action.required = true;
  const links = results.filter(kr => kr.taskIds.includes(row.id));
  const others = results.filter(kr => !kr.taskIds.includes(row.id));
  action.append(option("", uiText("Выберите действие")), option("move", uiText("Перенести в другой план")),
    option("remove", uiText("Снять с плана")));
  if (others.length) action.append(option("link", uiText("Привязать к КР")));
  if (links.length) action.append(option("unlink", uiText("Отвязать от КР")));
  const initiatives = new Set(results.flatMap(kr => kr.taskIds));
  const parents = links.length || plan.items?.some(item => item.parentId === row.id) ? [] :
    (plan.items || []).filter(item => initiatives.has(item.id) && !item.missing && item.kind !== "milestone");
  if (parents.length) action.append(option("parent", uiText("Вложенность работы")));
  const target = node("select");
  const targetBox = labelled(uiText("Куда перенести"), target);
  const hint = node("p", "gantt-form-hint");
  hint.setAttribute("role", "status");
  form.append(node("p", "gantt-decision-context", uiText("План · ") + plan.title), labelled(uiText("Действие"), action), targetBox, hint);
  let plans = [], request = 0;
  function choices(entries, prompt) {
    const counts = new Map();
    for (const entry of entries) counts.set(entry.title, (counts.get(entry.title) || 0) + 1);
    target.replaceChildren(option("", prompt));
    for (const entry of entries) {
      target.append(option(entry.id, counts.get(entry.title) > 1 ? entry.title + " · " + entry.id : entry.title));
    }
  }
  async function fill() {
    const version = ++request;
    const mode = action.value;
    const move = mode === "move";
    targetBox.hidden = !mode || mode === "remove";
    target.required = !targetBox.hidden;
    target.name = move ? "targetPlanId" : "resultId";
    targetBox.querySelector("span").textContent = move ? uiText("Куда перенести") : uiText("Ключевой результат");
    hint.textContent = "";
    if (!mode) return;
    if (mode === "remove") {
      hint.textContent = uiText("Строка исчезнет из плана и всех его КР. Карточка, история и зависимости сохранятся.");
      return;
    }
    if (mode === "parent") {
      target.name = "parentId";
      target.required = false;
      targetBox.querySelector("span").textContent = uiText("Родительская работа в этом плане");
      choices(parents, uiText("Верхний уровень"));
      target.value = row.parentId || "";
      return;
    }
    if (!move) {
      choices(mode === "link" ? others : links, uiText("Выберите КР"));
      if (mode === "unlink") hint.textContent = uiText("Снимаются связь с этим результатом и её вес. Карточка задачи сохраняется.");
      return;
    }
    choices([], uiText("Загружаем планы…"));
    try {
      const data = await api("plans");
      if (request !== version || !form.isConnected) return;
      plans = data.items.filter(item => item.id !== plan.id && (item.status === "active" || item.status === "draft"))
        .map(item => item.status === "draft" ? {...item, title: item.title + " (" + uiText("черновик") + ")"} : item);
      choices(plans, plans.length ? uiText("Выбрать план") : uiText("Других планов нет"));
    } catch (error) {
      if (request === version && form.isConnected) hint.replaceChildren(ui.notice(error.message));
    }
  }
  action.addEventListener("change", fill);
  fill();
  return {focus:action, change: () => {
    const mode = action.value;
    if (mode === "remove") return membership(plan, row.id, false);
    if (mode === "parent") return parentChange(plan, row, target.value || null);
    const selected = (mode === "move" ? plans : results).find(item => item.id === target.value);
    if (!selected) throw Error(uiText("Выберите запись"));
    if (mode === "move") return membership(plan, row.id, false, selected);
    return resultLink(selected, row.id, mode === "link");
  }};
}

export function membershipButton(ui, plan, row, refresh) {
  if (!editable(plan) || row.missing) return null;
  const label = plan.objectives?.some(goal => goal.results.length) ? uiText("Перенос, снятие и связи с КР") : uiText("Перенести или снять с плана");
  const trigger = ui.button(label, "gantt-action gantt-membership", () => {
    actionDialog(ui, label, row.title, trigger, uiText("Сохранить изменение"),
      form => membershipFields(ui, form, plan, row),
      () => refresh(uiText("Состав плана перечитан.")), uiText("Перечитать план"));
  });
  trigger.setAttribute("aria-haspopup", "dialog");
  return trigger;
}

export function editParent(ui, plan, row, trigger, refresh, detach = false) {
  const label = detach ? uiText("Убрать из состава") : uiText("Вложенность работы");
  actionDialog(ui, label, row.title, trigger, uiText("Сохранить"), form => {
    const select = ui.node("select");
    if (detach) form.append(ui.node("p", "", uiText("Задача останется в плане, её карточка и история сохранятся.")));
    else {
      select.append(ui.option("", uiText("Верхний уровень")));
      for (const other of plan.items) {
        if (other.id !== row.id && !other.missing) select.append(ui.option(other.id, other.title + (other.projectTitle ? " · " + other.projectTitle : "")));
      }
      select.value = row.parentId || "";
      form.append(ui.labelled(uiText("Родительская работа в этом плане"), select));
    }
    return {focus: detach ? null : select, change: () => parentChange(plan, row, select.value || null)};
  }, () => refresh(uiText("Вложенность сохранена.")), uiText("Перечитать план"));
}
