import {uiText} from "../shared/i18n.js";
import {renderConflictAction} from "../shared/conflict.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";

export function relationshipFacts(row, counted) {
  const facts = [];
  if (row.explicitlyIncluded) facts.push(uiText("Проект включён в план"));
  if (row.taskCount) facts.push(counted(row.taskCount, [uiText("работа"), uiText("работы"), uiText("работ")]) + uiText(" в плане"));
  else if (row.explicitlyIncluded) facts.push(uiText("Работы пока не выбраны"));
  if (row.okrTaskCount) facts.push(uiText("Из них в КР — ") + row.okrTaskCount);
  if (row.contextResultCount) facts.push(uiText("Контекст для ") + row.contextResultCount + uiText(" КР"));
  if (row.status === "closed") facts.push(uiText("План закрыт"));
  if (row.missing) facts.push(uiText("Карточка проекта недоступна"));
  return facts;
}

export function eligibleWork(projectItems, planItems) {
  const existing = new Set(planItems.map(row => row.id));
  return projectItems.filter(row => !existing.has(row.id));
}

async function openPlanProjectDialog(ui, state, ctx, trigger, build) {
  if (editorDialogOpen()) return;
  const {node, button, option, labelled, notice} = ui;
  const {box, heading, status, currentPlan, refreshChart, reload} = ctx;
  status.textContent = "";
  const form = node("form", "dialog-form");
  const dialog = openEditorDialog({title: trigger.textContent, context: currentPlan().title, trigger, content: form,
    size: "compact", isBusy: () => state.saving});
  const errorBox = node("div");
  const cancel = button(uiText("Отменить"), "button button-secondary", () => dialog.requestClose());
  form.append(node("p", "gantt-context", uiText("Загрузка…")), cancel);
  try {
    const config = await build();
    if (!form.isConnected) return;
    form.replaceChildren();
    const controls = node("div", "work-tools");
    const save = node("button", "button button-secondary", config.submit);
    save.type = "submit";
    let select;
    if (config.rows) {
      if (!config.rows.length) {
        form.append(node("p", "gantt-context", config.empty), cancel);
        cancel.focus({preventScroll: true});
        return;
      }
      select = node("select");
      select.required = true;
      select.append(option("", uiText("Выберите из списка")));
      for (const row of config.rows) select.append(option(row.id, row.label || row.title));
      form.append(labelled(config.label, select));
    }
    if (config.hint) form.append(node("p", "gantt-context", config.hint));
    controls.append(save, cancel);
    form.append(controls, errorBox);
    (select || cancel).focus({preventScroll: true});
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (state.saving) return;
      state.saving = save.disabled = cancel.disabled = true;
      if (select) select.disabled = true;
      errorBox.replaceChildren();
      try {
        const result = await config.write(select?.value);
        if (!box.isConnected) return;
        status.textContent = result.changed === false ? uiText("Состав плана уже актуален.") : config.saved;
        dialog.close();
        await refreshChart();
        if (!box.isConnected) return;
        await reload();
        heading.focus({preventScroll: true});
      } catch (error) {
        if (!form.isConnected) { status.replaceChildren(notice(error.message)); return; }
        renderConflictAction(errorBox, error, {
          reloadLabel: uiText("Перечитать состав"),
          buttonClass: "text-link plan-project-action",
          replace: false,
          noticeFn: notice,
          buttonFn: button,
          onReload: async () => {
            try {
              dialog.close();
              await refreshChart();
              await reload();
              heading.focus({preventScroll: true});
            } catch (refreshError) {
              status.replaceChildren(notice(refreshError.message));
            }
          }
        });
      } finally {
        state.saving = save.disabled = cancel.disabled = false;
        if (select) select.disabled = false;
      }
    });
  } catch (error) {
    if (form.isConnected) form.replaceChildren(notice(error.message), cancel);
  }
}

async function loadPlanProjects(ui, state, ctx) {
  const {api, node, button, link, notice, counted} = ui;
  const {body, planId, currentPlan, addAction} = ctx;
  const version = ++state.reading;
  body.replaceChildren(node("p", "gantt-context", uiText("Загрузка проектов…")));
  try {
    const catalog = await api("plan/activity");
    if (!body.isConnected || version !== state.reading) return;
    const plan = catalog.plans.find(row => row.id === planId);
    if (!plan) throw new Error(uiText("План отсутствует в каталоге."));
    body.replaceChildren();
    const editable = plan.status !== "closed";
    const included = new Set(plan.projects.filter(p => p.explicitlyIncluded).map(p => p.id));
    const member = (projectId, present) => api("plan/project-membership", {id: planId, projectId, present, revision: plan.revision});
    const list = node("ul", "plan-project-list");
    for (const row of plan.projects) {
      const item = node("li");
      const title = row.title || row.id;
      item.append(row.missing ? node("strong", "", title) : link(title, "#project-gantt/" + encodeURIComponent(row.id), "text-link"));
      item.append(node("p", "plan-project-facts", relationshipFacts(row, counted).join(" · ")));
      if (editable && row.explicitlyIncluded) {
        if (!row.missing) {
          const picker = node("div", "plan-project-control");
          addAction(picker, uiText("Выбрать работу"), async () => {
            const project = await api("plan/project-gantt?" + new URLSearchParams({id: row.id}));
            return {label: uiText("Работа проекта"), rows: eligibleWork(project.items, currentPlan().items),
              empty: project.items.length ? uiText("Все работы проекта уже входят в план.") : uiText("У проекта пока нет работ."),
              submit: uiText("Добавить в план"), saved: uiText("Работа добавлена в план."),
              write: taskId => api("plan/project-task", {id: planId, projectId: row.id, taskId, revision: plan.revision})};
          });
          item.append(picker);
        }
        const removal = node("div", "plan-project-control");
        addAction(removal, uiText("Снять отметку"), () => ({
          hint: uiText("Снять отметку о включении проекта «") + title + uiText("»? Выбранные работы и связи с КР сохранятся."),
          submit: uiText("Подтвердить снятие"), saved: uiText("Отметка о включении проекта снята."), write: () => member(row.id, false)
        }));
        item.append(removal);
      }
      list.append(item);
    }
    if (list.children.length) body.append(list);
    else body.append(node("p", "gantt-context", uiText("Связанных проектов пока нет.")));
    if (editable) {
      const available = catalog.projects.filter(row => !included.has(row.id));
      if (available.length) {
        const add = node("div", "plan-project-add");
        addAction(add, uiText("Включить проект в план"), () => ({
          label: uiText("Проект"), rows: available.map(p => ({id: p.id, title: p.title, label: p.title + (p.directionTitle ? " · " + p.directionTitle : "")})),
          hint: uiText("Работы проекта для Ганта выбираются отдельно."), submit: uiText("Включить в план"),
          saved: uiText("Проект включён в план."), write: projectId => member(projectId, true)
        }));
        body.append(add);
      } else if (!catalog.projects.length) body.append(link(uiText("Создать проект"), "#new/project", "text-link"));
    }
  } catch (error) {
    if (body.isConnected && version === state.reading) body.replaceChildren(notice(error.message), button(uiText("Обновить список"), "text-link plan-project-action", () => loadPlanProjects(ui, state, ctx)));
  }
}

export function planProjects(ui, planId, {open, currentPlan, refreshChart}) {
  const {node, button} = ui;
  const box = node("details", "plan-projects");
  const heading = node("summary", "text-link", uiText("Проекты плана"));
  const body = node("div", "plan-projects-body");
  const status = node("p", "plan-projects-status");
  status.setAttribute("role", "status");
  box.append(heading, body, status);
  const state = {reading: 0, saving: false};
  const ctx = {
    box, body, heading, status, planId, currentPlan, refreshChart,
    reload: () => loadPlanProjects(ui, state, ctx),
    addAction(host, label, build) {
      const control = button(label, "text-link plan-project-action", () => openPlanProjectDialog(ui, state, ctx, control, build));
      host.append(control);
    }
  };
  box.addEventListener("toggle", () => { if (box.open && !state.saving) ctx.reload(); });
  box.open = open;
  return box;
}
