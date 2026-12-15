import {uiText} from "../shared/i18n.js";
import {updateDocument} from "../shared/update-document.js";
import {formatProjectStatus, projectStatusGroup} from "../shared/project-status.js";
import {dateText, dayOf, progressText, timelineDates} from "./gantt-axis.js";
import {cardLinks, rowInspector} from "./gantt-detail.js";
import {openIncludeProjectDialog, openLinkTaskDialog} from "./offplan-dialogs.js";
import {projectUpdatesPanel} from "../overview/project-updates.js";

export function findOffplanSelection(data, key) {
  if (!key || !data) return null;
  if (key.startsWith("project/")) {
    const id = key.slice("project/".length);
    const project = (data.projects || []).find(p => p.id === id);
    return project ? {kind: "project", key, id, project} : null;
  }
  if (key.startsWith("direction/")) {
    const id = key.slice("direction/".length);
    const projects = (data.projects || []).filter(p => (p.direction || "") === id);
    if (!projects.length && !id) return null;
    const dir = (data.directions || []).find(d => d.id === id);
    const title = dir?.title || projects[0]?.directionTitle || uiText("Без направления");
    return {kind: "direction", key, id, title, projects};
  }
  const taskId = key.startsWith("task/") ? key.slice("task/".length) : key;
  for (const project of data.projects || []) {
    const task = (project.tasks || []).find(t => t.id === taskId);
    if (task) return {kind: "task", key: "task/" + taskId, id: taskId, task, project, standalone: false};
  }
  const standalone = (data.standaloneTasks || []).find(t => t.id === taskId);
  if (standalone) return {kind: "task", key: "task/" + taskId, id: taskId, task: standalone, project: null, standalone: true};
  return null;
}

export async function readOffplanDetail(api, selection) {
  if (!selection) return null;
  if (selection.kind === "project") {
    return api("record?id=" + encodeURIComponent(selection.id));
  }
  if (selection.kind === "direction") {
    return selection.id ? api("record?id=" + encodeURIComponent(selection.id)) : null;
  }
  if (selection.kind === "task") {
    const [task, relations] = await Promise.all([
      api("plan/task?id=" + encodeURIComponent(selection.id)),
      api("plan/dependencies?id=" + encodeURIComponent(selection.id)).catch(error => ({error: error.message})),
    ]);
    return {...task, relations};
  }
  return null;
}

function projectDateRange(project) {
  const start = project.projectStart || project.start;
  const end = project.due || project.end;
  if (start && end && start !== end) return dateText(start) + " — " + dateText(end);
  if (project.projectStart) return uiText("Начало: ") + dateText(project.projectStart);
  if (project.due) return uiText("Срок: ") + dateText(project.due);
  if (start || end) return dateText(start || end);
  return uiText("Без дат");
}

function taskDateRange(task) {
  const parts = [];
  if (task.start) parts.push(uiText("Начало: ") + dateText(task.start));
  if (task.due) parts.push(uiText("Срок: ") + dateText(task.due));
  if (task.forecast) parts.push(uiText("Прогноз: ") + dateText(task.forecast));
  if (task.completed) parts.push(uiText("Завершено: ") + dateText(task.completed));
  return parts.length ? parts.join(" · ") : uiText("Без дат");
}

function appendPreviewBrief(ui, container, record, text) {
  const {node} = ui;
  if (!text) {
    container.append(node("p", "offplan-preview-empty", uiText("Краткая сводка пока не записана.")));
    return;
  }
  const briefBox = node("div", "offplan-preview-brief");
  briefBox.append(updateDocument(record || {}, text, ui));
  container.append(briefBox);
}

export function renderOffplanHoverPreview(ctx, key) {
  const {ui, data, detailPlace} = ctx;
  const {node, counted} = ui;
  const item = findOffplanSelection(data, key);
  if (!item) {
    renderOffplanOverviewFold(ctx);
    return;
  }
  const box = node("section", "offplan-hover-preview");
  box.setAttribute("aria-live", "polite");
  const head = node("div", "offplan-preview-head");
  const titleWrap = node("div", "offplan-preview-title");
  if (item.kind === "project") {
    const p = item.project;
    titleWrap.append(node("span", "offplan-badge", uiText("Проект")), node("strong", "", p.title));
    const statusText = formatProjectStatus(p.status);
    if (statusText) titleWrap.append(node("span", "gantt-scope-label", statusText));
    const metaParts = [p.directionTitle, projectDateRange(p)];
    if (p.taskCount) metaParts.push(counted(p.taskCount, [uiText("работа"), uiText("работы"), uiText("работ")]));
    head.append(titleWrap, node("span", "offplan-preview-hint", uiText("Нажмите для подробностей")));
    box.append(head, node("p", "offplan-preview-meta", metaParts.filter(Boolean).join(" · ")));
    appendPreviewBrief(ui, box, p, p.brief);
    if (p.nextStep && p.nextStep !== "—") {
      box.append(node("p", "offplan-preview-next", uiText("Следующий шаг: ") + p.nextStep));
    }
  } else if (item.kind === "task") {
    const t = item.task;
    titleWrap.append(
      node("span", "offplan-badge", t.kind === "milestone" ? uiText("Веха") : uiText("Задача")),
      node("strong", "", t.title),
    );
    if (t.readiness?.value != null) {
      titleWrap.append(node("span", "gantt-scope-label", progressText(t.readiness.value)));
    }
    const metaParts = [item.project?.title || t.directionTitle, taskDateRange(t)];
    head.append(titleWrap, node("span", "offplan-preview-hint", uiText("Нажмите для подробностей")));
    box.append(head, node("p", "offplan-preview-meta", metaParts.filter(Boolean).join(" · ")));
    appendPreviewBrief(ui, box, t, t.brief);
  } else {
    titleWrap.append(node("span", "offplan-badge", uiText("Направление")), node("strong", "", item.title));
    const taskTotal = item.projects.reduce((sum, p) => sum + (p.visibleTaskCount || p.tasks?.length || 0), 0);
    const meta = counted(item.projects.length, [uiText("внеплановый проект"), uiText("внеплановых проекта"), uiText("внеплановых проектов")])
      + " · " + counted(taskTotal, [uiText("работа"), uiText("работы"), uiText("работ")]);
    head.append(titleWrap, node("span", "offplan-preview-hint", uiText("Нажмите для подробностей")));
    box.append(head, node("p", "offplan-preview-meta", meta));
    if (item.projects.length) {
      box.append(node("p", "offplan-preview-next", item.projects.map(p => p.title).join(" · ")));
    }
  }
  detailPlace.replaceChildren(box);
}

export function renderOffplanOverviewFold(ctx) {
  const {ui, data, state, today, overviewOpen, setOverviewOpen, onSelect, detailPlace} = ctx;
  const {node, button, counted} = ui;
  const fold = node("details", "gantt-overview-fold");
  const overview = node("section", "gantt-overview");
  const projects = data.projects || [];
  const tasks = [
    ...projects.flatMap(p => p.tasks || []),
    ...(state.includeStandalone ? data.standaloneTasks || [] : []),
  ];
  const counts = [
    counted(projects.length, [uiText("проект"), uiText("проекта"), uiText("проектов")]),
    counted(tasks.length, [uiText("работа"), uiText("работы"), uiText("работ")]),
  ];
  const summary = node("summary", "", uiText("Обзор внеплановых работ"));
  summary.append(node("span", "gantt-overview-count", counts.join(" · ")));

  const upcoming = [
    ...projects.filter(p => !p.closed && p.due && dayOf(p.due) >= today)
      .map(p => ({key: "project/" + p.id, title: p.title, due: p.due})),
    ...tasks.filter(t => !t.completed && t.due && dayOf(t.due) >= today)
      .map(t => ({key: "task/" + t.id, title: t.title, due: t.due})),
  ].sort((a, b) => a.due.localeCompare(b.due))[0];

  const next = node("div");
  next.append(node("h3", "", uiText("Ближайший согласованный срок")));
  if (upcoming) next.append(button(upcoming.title, "gantt-action", () => onSelect(upcoming.key)), node("small", "", dateText(upcoming.due)));
  else next.append(node("p", "empty-state gantt-empty", uiText("Предстоящие сроки не указаны.")));

  const undated = [
    ...projects.filter(p => !p.projectStart && !p.due && !p.start && !p.end)
      .map(p => ({key: "project/" + p.id, title: p.title})),
    ...tasks.filter(t => Object.keys(timelineDates).every(f => !t[f]))
      .map(t => ({key: "task/" + t.id, title: t.title})),
  ];
  const open = node("div");
  open.append(node("h3", "", uiText("Без дат")));
  if (undated.length) {
    for (const entry of undated) open.append(button(entry.title, "gantt-action", () => onSelect(entry.key)));
  } else {
    open.append(node("p", "empty-state gantt-empty", uiText("Таких проектов и задач нет.")));
  }
  overview.append(next, open);
  fold.append(summary, overview);
  fold.open = overviewOpen;
  fold.addEventListener("toggle", () => { if (fold.isConnected) setOverviewOpen(fold.open); });
  detailPlace.replaceChildren(fold);
}

function renderOffplanProjectInspector(ctx, selection) {
  const {ui, data, detail, detailPlace, onSelect, onReload} = ctx;
  const {node, button, link, counted} = ui;
  const proj = selection.project;
  const panel = node("section", "gantt-inspector gantt-project-inspector offplan-project-inspector");
  const identity = node("div", "gantt-pane gantt-identity");
  const header = node("div", "gantt-pane-heading");
  const title = node("h2", "", detail?.title || proj.title);
  title.tabIndex = -1;
  const headActions = node("div", "gantt-pane-actions");
  const openNote = cardLinks(ui, data.root);
  const cardPath = detail?.path || proj.path;
  if (data.root && cardPath) {
    const chip = openNote("Obsidian ↗", cardPath);
    chip.className = "gantt-obsidian-chip";
    chip.title = uiText("Открыть в Obsidian · ") + cardPath;
    headActions.append(chip);
  }
  const close = button("×", "gantt-close", () => onSelect(null));
  close.setAttribute("aria-label", uiText("Снять выделение"));
  headActions.append(close);
  header.append(title, headActions);
  identity.append(header);

  if (proj.directionTitle) identity.append(node("p", "gantt-context", proj.directionTitle));

  const facts = node("dl", "gantt-facts");
  const statusText = formatProjectStatus(detail?.status ?? proj.status);
  if (statusText) {
    const group = proj.statusGroup || projectStatusGroup(proj.status);
    const val = node("dd", "", statusText);
    if (group === "on_hold") val.classList.add("is-status-hold");
    facts.append(node("dt", "", uiText("Статус")), val);
  }
  if (proj.projectStart) facts.append(node("dt", "", uiText("Начало проекта")), node("dd", "", dateText(proj.projectStart)));
  if (proj.due) facts.append(node("dt", "", uiText("Срок проекта")), node("dd", "", dateText(proj.due)));
  const workSummary = counted(proj.taskCount || 0, [uiText("работа"), uiText("работы"), uiText("работ")])
    + (proj.completedCount ? " · " + uiText("завершено ") + proj.completedCount : "");
  facts.append(node("dt", "", uiText("Работы")), node("dd", "", workSummary));
  const nextStep = detail?.nextStep ?? proj.nextStep;
  if (nextStep && nextStep !== "—") facts.append(node("dt", "", uiText("Следующий шаг")), node("dd", "", nextStep));
  identity.append(facts);

  const actions = node("div", "work-tools offplan-inspector-actions");
  if ((data.activePlans || []).length) {
    const includeBtn = button(uiText("В план / КР"), "button button-primary", () => {
      openIncludeProjectDialog(ui, proj, data, includeBtn, () => onReload(false));
    });
    actions.append(includeBtn);
  }
  actions.append(
    link(uiText("Гант проекта"), "#project-gantt/" + encodeURIComponent(proj.id), "button button-secondary"),
    link(uiText("Карточка"), "#record/" + encodeURIComponent(proj.id), "text-link"),
    link(uiText("Показать связи"), "#map?" + new URLSearchParams({id: proj.id}), "text-link"),
  );
  identity.append(actions);

  const updatesPane = node("div", "gantt-pane offplan-project-updates");
  if (detail?.projectUpdates) {
    updatesPane.append(projectUpdatesPanel(ui, {...detail, vaultName: data.name}, () => onReload(false, uiText("Сводка проекта сохранена.")), {compact:true}));
  } else if (proj.brief) {
    appendPreviewBrief(ui, updatesPane, proj, proj.brief);
  }
  panel.append(identity, updatesPane);
  detailPlace.replaceChildren(panel);
}

function renderOffplanDirectionInspector(ctx, selection) {
  const {ui, data, detail, detailPlace, onSelect, onReload} = ctx;
  const {node, button, link} = ui;
  const panel = node("section", "gantt-project-inspector");
  const header = node("div", "gantt-pane-heading");
  const title = node("h2", "", selection.title);
  title.tabIndex = -1;
  const headActions = node("div", "gantt-pane-actions");
  const openNote = cardLinks(ui, data.root);
  if (data.root && detail?.path) {
    const chip = openNote("Obsidian ↗", detail.path);
    chip.className = "gantt-obsidian-chip";
    headActions.append(chip);
  }
  const close = button("×", "gantt-close", () => onSelect(null));
  close.setAttribute("aria-label", uiText("Снять выделение"));
  headActions.append(close);
  header.append(title, headActions);
  panel.append(header);

  if (selection.id) {
    const actions = node("div", "work-tools offplan-inspector-actions");
    actions.append(
      link(uiText("Карточка направления"), "#record/" + encodeURIComponent(selection.id), "text-link"),
      link(uiText("Показать связи"), "#map?" + new URLSearchParams({id: selection.id}), "text-link"),
    );
    panel.append(actions);
  }
  if (selection.projects.length) {
    const listWrap = node("div", "gantt-members");
    const ul = node("ul");
    for (const p of selection.projects) {
      const li = node("li");
      li.append(button(p.title, "gantt-action", () => onSelect("project/" + p.id)));
      ul.append(li);
    }
    listWrap.append(node("strong", "", uiText("Внеплановые проекты")), ul);
    panel.append(listWrap);
  }
  if (detail?.projectUpdates) {
    panel.append(projectUpdatesPanel(ui, {...detail, type: "direction", vaultName: data.name}, () => onReload(false, uiText("Сводка сохранена.")), {compact:true}));
  }
  detailPlace.replaceChildren(panel);
}

function renderOffplanTaskInspector(ctx, selection, pane) {
  const {ui, data, detail, detailPlace, onSelect, onReload} = ctx;
  const {node, button, link, api} = ui;
  const membership = selection.project ? {projectId: selection.project.id} : {};
  const rowUI = {
    ...ui,
    api: (path, payload) => api(path, payload && path.startsWith("plan/") ? {...payload, ...membership} : payload),
  };
  const virtualPlan = {scope: "offplan", id: "offplan", title: uiText("Проекты вне планов"), items: data.items || []};
  const inspector = rowInspector(rowUI, {
    task: detail,
    row: selection.task,
    plan: virtualPlan,
    root: data.root,
    pane,
    urlFor: (pid, tid) => "#plan/" + encodeURIComponent(pid) + (tid ? "?task=" + encodeURIComponent(tid) : ""),
    refresh: message => onReload(false, message),
    deselect: () => onSelect(null),
    selectRelated: targetId => {
      if (findOffplanSelection(data, "task/" + targetId)) return onSelect("task/" + targetId);
      return null;
    },
  });
  detailPlace.replaceChildren(inspector.element);
  const extra = node("div", "work-tools gantt-parent-editor");
  if (selection.project) {
    extra.append(link(
      uiText("Гант проекта"),
      "#project-gantt/" + encodeURIComponent(selection.project.id) + "?task=" + encodeURIComponent(selection.id),
      "text-link",
    ));
  } else if (selection.standalone && (data.activeKeyResults || []).length) {
    const linkBtn = button(uiText("Привязать к КР"), "button button-secondary", () => {
      openLinkTaskDialog(ui, selection.task, data, linkBtn, () => onReload(false));
    });
    extra.append(linkBtn);
  }
  if (extra.childElementCount) detailPlace.append(extra);
  return inspector;
}

export function drawOffplanInspector(ctx, pane) {
  const {view, detailPlace, data, selected, detail, hovered} = ctx;
  ctx.setInspector?.(null);
  const selection = findOffplanSelection(data, selected);
  const hasDetail = Boolean(selection && (selection.kind !== "task" || detail));
  view.classList.toggle("has-detail", hasDetail);
  detailPlace.classList.toggle("has-selected", hasDetail);
  if (selection?.kind === "project") {
    renderOffplanProjectInspector(ctx, selection);
  } else if (selection?.kind === "direction") {
    renderOffplanDirectionInspector(ctx, selection);
  } else if (selection?.kind === "task" && detail) {
    ctx.setInspector?.(renderOffplanTaskInspector(ctx, selection, pane));
  } else if (hovered && !ctx.overviewOpen) {
    renderOffplanHoverPreview(ctx, hovered);
  } else {
    renderOffplanOverviewFold(ctx);
  }
}
