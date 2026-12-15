import {uiText} from "../shared/i18n.js";
import {openEditorDialog} from "../shared/editor-dialog.js";
import {dateText, dayOf, timelineDates} from "./gantt-axis.js";
import {cardLinks, rowInspector} from "./gantt-detail.js";
import {snapshotInspector} from "./gantt-cycle.js";
import {describeRow} from "./gantt-rows.js";
import {planScopeButton} from "./gantt-scope.js";
import {projectUpdatesPanel} from "../overview/project-updates.js";

export const endpoint = (path, id) => path + "?id=" + encodeURIComponent(id);

export function hasSelection(data, key, closed) {
  return !!describeRow(data, key) || data.items.some(row => row.id === key && (closed || !row.missing));
}

export function journalFor(api, planId, group) {
  const address = {planId, kind: group.kind, id: group.id};
  return {
    current: () => api("plan/row?" + new URLSearchParams({...address, limit: "5"})),
    workEvents: offset => api("plan/row/work-events?" + new URLSearchParams({...address, offset: String(offset), limit: "5"})),
    events: async offset => {
      const page = await api("plan/row/events?" + new URLSearchParams({...address, offset: String(offset), limit: "5"}));
      return {items: page.latest, revision: page.revision, truncated: page.truncated};
    },
    edit: payload => api("plan/row/edit", {...payload, ...address}),
  };
}

export async function readDetail(api, {id, data, projectView, closed, planId}) {
  const group = describeRow(data, id);
  if (group?.kind === "project") return data.project;
  if (group) return journalFor(api, planId, group).current();
  if (closed) return null;
  const [task, relations] = await Promise.all([
    api(endpoint("plan/task", id)),
    api(endpoint("plan/dependencies", id)).catch(error => ({error: error.message})),
  ]);
  return {...task, relations};
}

export function renderProjectContextFacts(ui, {plan, id, vault, projectFacts, projectUpdates}) {
  const {node, link} = ui;
  projectFacts.replaceChildren();
  for (const [key, label] of [["status", uiText("Статус")], ["projectStart", uiText("Начало проекта")], ["due", uiText("Срок проекта")]]) {
    const value = plan.project[key];
    if (!value) continue;
    const rendered = key !== "status" && dayOf(value) !== null ? dateText(value) : value;
    const text = label + " · " + rendered;
    const item = link(text, "#record/" + encodeURIComponent(id) + "?" + new URLSearchParams({field: key}), "text-link");
    projectFacts.append(item);
  }
  projectFacts.hidden = !projectFacts.childElementCount;
  const updates = plan.project.projectUpdates;
  projectUpdates.replaceChildren();
  if (updates?.brief?.text || updates?.total || updates?.warnings?.length) {
    const project = {...plan.project, vaultName: vault, projectUpdates: {...updates, events: updates.events.slice(0, 1)}};
    projectUpdates.append(node("summary", "text-link", uiText("Коротко о проекте")), projectUpdatesPanel(ui, project, undefined, {compact:true}));
  }
  projectUpdates.hidden = !projectUpdates.childElementCount;
}

export function renderCycleLinks(ui, {plan, root, archive, cycleDate, cycleStatus}, closedStampFn) {
  const {node} = ui;
  const openNote = cardLinks(ui, root);
  cycleDate.textContent = archive?.text || uiText("Цикл закрыт · ") + closedStampFn(plan.closedAt);
  cycleDate.dateTime = archive?.date || plan.closedAt;
  cycleStatus.replaceChildren(openNote(uiText("Снимок в Obsidian ↗"), plan.path));
  for (const issue of plan.weeklyReviews || []) {
    cycleStatus.append(openNote(issue.title + " ↗", issue.path));
  }
  if (plan.weeklyReviewError) cycleStatus.append(node("small", "", plan.weeklyReviewError));
}

function renderProjectInspector(ctx) {
  const {ui, detail, vault, presenting, detailPlace, choose, refreshAfterEdit} = ctx;
  const {node, button} = ui;
  const project = node("section", "gantt-project-inspector");
  const header = node("div", "gantt-pane-heading");
  const close = button("×", "gantt-close", () => choose(null));
  close.setAttribute("aria-label", uiText("Снять выделение"));
  const title = node("h2", "", detail.title); title.tabIndex = -1;
  header.append(title, close);
  project.append(header, projectUpdatesPanel(ui, {...detail, vaultName: vault},
    presenting ? undefined : () => refreshAfterEdit(uiText("Сводка проекта сохранена.")), {compact:true}));
  detailPlace.replaceChildren(project);
}

function renderGroupInspector(ctx, group, pane, scopeSettings) {
  const {ui, plan, root, detail, closed, planId, getScope, getScopeRows, detailPlace, isDialogOpen, setScope, redrawChart, choose, refreshAfterEdit} = ctx;
  const inspector = rowInspector(ui, {
    task: {...detail, readOnly: closed || detail.readOnly},
    group, plan, root,
    ...scopeSettings(group.kind, group.id, group.title, group.exclusion),
    pane,
    refresh: refreshAfterEdit,
    deselect: () => choose(null),
    selectMember: member => {
      if (isDialogOpen()) return;
      const activeScope = getScope ? getScope() : ctx.scope;
      const activeRows = getScopeRows ? getScopeRows() : ctx.scopeRows;
      if (activeScope && !activeRows.some(row => row.id === member)) {
        setScope("");
        redrawChart();
      }
      choose(member);
    },
    journal: journalFor(ui.api, planId, group),
  });
  detailPlace.replaceChildren(inspector.element);
  return inspector;
}

function renderParentEditorButton(ctx, row) {
  const {ui, plan, planId, detailPlace, refreshAfterEdit} = ctx;
  const {node, button, option, api, notice} = ui;
  const parent = plan.items.find(item => item.id === row.parentId);
  const parents = button(parent ? uiText("Подработа · ") + parent.title : uiText("Вложенность работы"), "gantt-action gantt-parent-editor", () => {
    const form = node("form", "gantt-form dialog-form");
    const select = node("select");
    select.append(option("", uiText("Верхний уровень")));
    for (const other of plan.items) {
      if (other.id !== row.id && !other.missing) select.append(option(other.id, other.title + (other.projectTitle ? " · " + other.projectTitle : "")));
    }
    select.value = row.parentId || "";
    const save = node("button", "button button-primary", uiText("Сохранить"));
    save.type = "submit";
    const status = node("div"); status.setAttribute("role", "status");
    const commands = node("div", "work-tools");
    commands.append(save, button(uiText("Отменить"), "button button-secondary", () => dialog.requestClose()));
    form.append(ui.labelled(uiText("Родительская работа в этом плане"), select), commands, status);
    const dialog = openEditorDialog({
      title: uiText("Вложенность работы"), context: row.title, trigger: parents,
      content: form, size: "compact", initialFocus: select, isBusy: () => save.disabled,
    });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (save.disabled) return;
      select.disabled = save.disabled = true;
      try {
        await api("plan/parent", {id: planId, taskId: row.id, parentId: select.value || null, revision: plan.revision});
        dialog.close();
        await refreshAfterEdit(uiText("Вложенность сохранена."));
      } catch (error) { status.replaceChildren(notice(error.message)); }
      finally { select.disabled = save.disabled = false; }
    });
  });
  detailPlace.append(parents);
}

function renderTaskInspector(ctx, pane, scopeSettings) {
  const {
    ui, plan, root, detail, selected, selectedEntryKey, grouping, getGrouping, projectView, presenting,
    id, planId, stage, detailPlace, folded, setScope, redrawChart, choose, refreshAfterEdit, urlFor, revealTask,
  } = ctx;
  const {api} = ui;
  const membership = projectView ? {projectId: id} : {planId};
  const row = plan.items.find(r => r.id === selected);
  const entry = selectedEntryKey && grouping === "tree" && plan.tree?.find(e => e.key === selectedEntryKey && e.id === selected);
  const rowUI = {
    ...ui,
    api: (path, payload) => api(path, payload && path.startsWith("plan/") ? {...payload, ...membership} : payload),
  };
  const inspector = rowInspector(rowUI, {
    task: detail, row, plan, root, urlFor,
    ...scopeSettings("task", selected, row.title, entry?.exclusion || row.exclusion),
    restoreReadinessFocus: trigger => {
      const target = trigger.dataset.readinessTask
        ? [...stage.querySelectorAll(".gantt-percent-edit")].find(button =>
          button.dataset.readinessTask === row.id && button.dataset.entryKey === trigger.dataset.entryKey)
        : detailPlace.querySelector(".gantt-readiness-edit");
      target?.focus({preventScroll: true});
    },
    pane,
    refresh: refreshAfterEdit,
    deselect: () => choose(null),
    selectRelated: async targetId => {
      const relatedRow = plan.items.find(item => item.id === targetId);
      if (!relatedRow) return;
      const activeGrouping = getGrouping ? getGrouping() : grouping;
      if (activeGrouping === "tree") revealTask(plan.tree, targetId, folded);
      else folded.delete(activeGrouping + "/" + (relatedRow[activeGrouping] || ""));
      setScope("");
      redrawChart();
      await choose(targetId);
      const tr = [...stage.querySelectorAll("tr[data-task]")].find(item => item.dataset.task === targetId);
      if (tr && !window.matchMedia("(max-width: 600px)").matches) tr.scrollIntoView({block: "nearest"});
    },
  });
  detailPlace.replaceChildren(inspector.element);
  if (!presenting && !projectView && plan.items.length > 1) renderParentEditorButton(ctx, row);
  return inspector;
}

function renderPlanOverviewFold(ctx) {
  const {ui, scopeRows, scope, closed, projectView, archive, today, overviewOpen, setOverviewOpen, choose, detailPlace} = ctx;
  const {node, button, counted} = ui;
  const fold = node("details", "gantt-overview-fold");
  const overview = node("section", "gantt-overview");
  const rows = scopeRows.filter(r => !r.missing);
  const milestones = rows.filter(r => r.kind === "milestone").length;
  const totals = [counted(rows.length - milestones, [uiText("задача"), uiText("задачи"), uiText("задач")])];
  if (milestones) totals.push(counted(milestones, [uiText("веха"), uiText("вехи"), uiText("вех")]));
  const title = scope ? uiText("Работы по фильтру") : closed ? uiText("Итог цикла") : projectView ? uiText("Работы проекта") : uiText("Обзор плана");
  const summary = node("summary", "", title);
  summary.append(node("span", "gantt-overview-count", totals.join(" · ")));
  const nearest = rows.filter(r => !r.completed && r.due && dayOf(r.due) >= today).sort((a, b) => a.due.localeCompare(b.due))[0];
  const next = node("div");
  next.append(node("h3", "", archive ? uiText("Ближайший срок на дату архивной записи") : closed ? uiText("Ближайший срок на дату закрытия") : uiText("Ближайший согласованный срок")));
  if (nearest) next.append(button(nearest.title, "gantt-action", () => choose(nearest.id)), node("small", "", dateText(nearest.due)));
  else next.append(node("p", "empty-state gantt-empty", uiText("Предстоящие сроки не указаны.")));
  const undated = rows.filter(r => Object.keys(timelineDates).every(field => !r[field]));
  const open = node("div"); open.append(node("h3", "", uiText("Без дат")));
  if (undated.length) {
    for (const row of undated) open.append(button(row.title, "gantt-action", () => choose(row.id)));
  } else open.append(node("p", "empty-state gantt-empty", uiText("Таких задач нет.")));
  overview.append(next, open);
  fold.append(summary, overview);
  fold.open = overviewOpen;
  fold.addEventListener("toggle", () => { if (fold.isConnected) setOverviewOpen(fold.open); });
  detailPlace.replaceChildren(fold);
}

export function drawInspector(ctx, pane) {
  const {ui, view, detailPlace, plan, selected, detail, closed, presenting, root, urlFor, choose, refreshAfterEdit} = ctx;
  ctx.setInspector(null);
  const group = describeRow(plan, selected);
  const hasDetail = Boolean(
    (group?.kind === "project" && detail)
    || (group && detail)
    || (closed && selected)
    || (selected && detail),
  );
  view.classList.toggle("has-detail", hasDetail);
  detailPlace.classList.toggle("has-selected", hasDetail);
  const scopeSettings = (kind, itemId, title, exclusion) => ({
    exclusion,
    scopeButton: presenting ? null : planScopeButton(ui, {plan, kind, id: itemId, title, exclusion, refresh: refreshAfterEdit}),
  });
  if (group?.kind === "project" && detail) renderProjectInspector(ctx);
  else if (group && detail) ctx.setInspector(renderGroupInspector(ctx, group, pane, scopeSettings));
  else if (closed && selected) {
    detailPlace.replaceChildren(snapshotInspector(ui, {
      plan, row: plan.items.find(r => r.id === selected), root, urlFor, deselect: () => choose(null),
    }));
  } else if (selected && detail) {
    ctx.setInspector(renderTaskInspector(ctx, pane, scopeSettings));
  } else {
    renderPlanOverviewFold(ctx);
  }
}
