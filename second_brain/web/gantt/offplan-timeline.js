import {uiText} from "../shared/i18n.js";
import {formatProjectStatus, projectStatusGroup} from "../shared/project-status.js";
import {
  dateRangeText, dateText, dayOf, progressText, progressValue,
  scheduleState, timelineDates,
} from "./gantt-axis.js";
import {appendGroupLabel, appendScheduleMarks, buildTimelineLane, renderProgressBand, renderTimeAxisHeader} from "./gantt-board.js";
import {buildGanttLegend} from "./gantt-links.js";
import {attachColResizer} from "./gantt-present.js";
import {buildOffplanToolbar} from "./offplan-toolbar.js";

export {offplanFitWindow, offplanZoomPeriod, buildOffplanToolbar} from "./offplan-toolbar.js";

export function spanBar(node, startVal, endVal, period, className, titleText) {
  const first = dayOf(startVal), last = dayOf(endVal);
  if (first === null && last === null) return null;
  const lo = Math.min(first ?? last, last ?? first), hi = Math.max(first ?? last, last ?? first);
  const visStart = Math.max(lo, period.start), visEnd = Math.min(hi + 1, period.start + period.size);
  if (visEnd <= visStart) return null;
  const bar = node("div", className);
  bar.style.left = (((visStart - period.start) / period.size) * 100).toFixed(3) + "%";
  bar.style.width = Math.max(1.2, ((visEnd - visStart) / period.size) * 100).toFixed(3) + "%";
  if (titleText) bar.title = titleText;
  return bar;
}

function groupSpan(projects) {
  let start = null, end = null;
  for (const proj of projects) {
    for (const val of [proj.projectStart, proj.due, proj.start, proj.end]) {
      if (dayOf(val) === null) continue;
      if (!start || val < start) start = val;
      if (!end || val > end) end = val;
    }
  }
  return start ? {start, end} : null;
}

function makeFoldToggle(ui, {key, label, collapsed, onToggle}) {
  const toggle = ui.button("", "gantt-group-toggle", onToggle);
  toggle.dataset.group = key;
  toggle.setAttribute("aria-expanded", String(!collapsed));
  toggle.setAttribute("aria-label", (collapsed ? uiText("Раскрыть ") : uiText("Свернуть ")) + label);
  toggle.append(ui.node("span", "gantt-disclosure", collapsed ? "▸" : "▾"));
  return toggle;
}

function appendSpanBand(ui, lane, period, startVal, endVal, value = null) {
  const s = dayOf(startVal), e = dayOf(endVal);
  if (s === null || e === null) return;
  const visStart = Math.max(period.start, s), visEnd = Math.min(period.start + period.size, e + 1);
  lane.title = uiText("Диапазон известных дат работ · ") + dateRangeText(startVal, endVal);
  if (visEnd > visStart) {
    lane.append(renderProgressBand(
      ui, period, "gantt-tree-span",
      (visStart - period.start) / period.size, (visEnd - period.start) / period.size,
      startVal, endVal, value,
    ));
  }
}

function attachRowInteractions(tr, key, {onSelect, onHover}) {
  tr.addEventListener("click", event => {
    if (!event.target.closest("button")) onSelect?.(key, null, false);
  });
  if (!onHover) return;
  tr.addEventListener("mouseenter", () => onHover(key));
  tr.addEventListener("focusin", () => onHover(key));
}

function renderPercentCell(ui, tr, value, {estimated = false, context = "", onEdit = null, taskId = null, taskTitle = ""} = {}) {
  const cell = tr.insertCell();
  cell.className = "gantt-percent";
  const known = progressValue(value) !== null;
  const text = known ? (estimated ? "≈" : "") + progressText(value) : "—";
  const descriptor = known
    ? (estimated ? uiText("Оценка готовности") : uiText("Готовность")) + " " + progressText(value)
    : uiText("Готовность не записана");
  cell.title = descriptor + (context ? " · " + context : "");
  if (onEdit && taskId) {
    const edit = ui.button(known ? text : uiText("Указать"), "gantt-percent-edit", event => onEdit(event.currentTarget));
    edit.dataset.readinessTask = taskId;
    edit.title = cell.title + uiText(" · изменить");
    edit.setAttribute("aria-label", uiText("Изменить готовность · ") + taskTitle + " · " + descriptor);
    cell.append(edit);
  } else {
    cell.textContent = text;
    cell.setAttribute("aria-label", cell.title);
  }
  return cell;
}

function renderTaskRow(ctx, tbody, task, depth) {
  const {ui, mode = "chart", period, today, cursorVisible, selected, onSelect} = ctx;
  const {node, button} = ui;
  const key = "task/" + task.id;
  const tr = tbody.insertRow();
  const stateInfo = scheduleState(task, today);
  tr.className = "offplan-task-row" + (stateInfo.kind ? " has-" + stateInfo.kind : "");
  if (selected === key) tr.classList.add("is-selected");
  if (depth === 3) tr.classList.add("gantt-result-task");
  tr.dataset.task = task.id;

  const titleCell = tr.insertCell();
  titleCell.className = "gantt-row-name";
  titleCell.style.setProperty("--depth", depth);
  const taskBtn = button("", "gantt-task", event => onSelect?.(key, null, event.detail === 0));
  taskBtn.dataset.selection = key;
  taskBtn.setAttribute("aria-pressed", String(selected === key));
  if (task.kind === "milestone") {
    tr.classList.add("gantt-milestone");
    taskBtn.append(node("span", "gantt-milestone-label", uiText("Веха")));
  }
  taskBtn.append(node("span", "gantt-task-title", task.title || task.id));
  titleCell.append(taskBtn);

  renderPercentCell(ui, tr, task.readiness?.value, {
    estimated: task.readiness?.kind === "estimate", context: stateInfo.text,
    taskId: task.id, taskTitle: task.title || task.id,
    onEdit: onSelect ? trigger => onSelect(key, {field: "readiness", trigger}, false) : null,
  });

  if (mode === "list") {
    for (const field of Object.keys(timelineDates)) tr.insertCell().textContent = task[field] ? dateText(task[field]) : "—";
  } else {
    const lane = buildTimelineLane(ui, {period, today, cursorLabel: uiText("Сегодня"), cursorVisible});
    const schedule = Object.entries(timelineDates).filter(([f]) => task[f]).map(([f, l]) => l + " " + dateText(task[f])).join(" · ");
    lane.title = [task.title, stateInfo.text, schedule || uiText("Без дат")].filter(Boolean).join(" · ");
    appendScheduleMarks(ui, lane, task, period, task.readiness?.value ?? null);
    const cell = tr.insertCell(); cell.className = "gantt-cell-track"; cell.append(lane);
  }
  attachRowInteractions(tr, key, ctx);
}

// A result has one place in the tree. Never infer ownership from a filtered list.
function resultGroups(data) {
  const projects = new Map((data.projects || []).map(project => [project.id, []]));
  const separate = [];
  for (const result of data.standaloneResults || []) {
    const parent = result.projectIds.length === 1 && projects.get(result.projectIds[0]);
    (parent || separate).push(result);
  }
  return {projects, separate};
}

function renderProjectChildren(ctx, tbody, project, results) {
  // A task shared by several results remains a single project row. Each journal
  // still lists its complete membership.
  const owner = new Map();
  const children = new Map();
  for (const result of results) {
    children.set(result.id, []);
    for (const id of result.taskIds) owner.set(id, owner.has(id) ? null : result.id);
  }
  const direct = [];
  for (const task of project.tasks || []) (children.get(owner.get(task.id)) || direct).push(task);
  for (const result of results) renderResultRow(ctx, tbody, result, children.get(result.id), 2);
  for (const task of direct) renderTaskRow(ctx, tbody, task, 2);
}

function renderResultRow(ctx, tbody, result, tasks, depth) {
  const {ui, state, mode, period, today, cursorVisible, selected, onSelect, onDraw} = ctx;
  const {node, button} = ui;
  const key = "key_result/" + result.id;
  const tr = tbody.insertRow();
  tr.className = "gantt-group gantt-result";
  if (selected === key) tr.classList.add("is-selected");
  const fold = node("div", "gantt-fold gantt-group-controls");
  fold.style.setProperty("--depth", depth);
  const folded = state.collapsedResults ??= new Set();
  if (tasks.length) {
    fold.append(makeFoldToggle(ui, {
      key, label: result.title, collapsed: folded.has(result.id),
      onToggle: () => {
        if (!folded.delete(result.id)) folded.add(result.id);
        onDraw?.();
      },
    }));
  } else fold.append(node("span", "gantt-fold-space"));
  const pick = button("", "gantt-group-select", event => onSelect?.(key, null, event.detail === 0));
  pick.dataset.selection = key;
  pick.setAttribute("aria-pressed", String(selected === key));
  appendGroupLabel(node, pick, "result", result.title);
  fold.append(pick);
  tr.insertCell().append(fold);
  const value = result.progress?.value ?? null;
  renderPercentCell(ui, tr, value, {estimated: result.progress?.hasEstimates});
  const track = tr.insertCell();
  track.className = "gantt-cell-track";
  if (mode === "list") {
    track.colSpan = Object.keys(timelineDates).length;
    track.textContent = result.start && result.end ? dateRangeText(result.start, result.end) : "—";
  } else {
    const lane = buildTimelineLane(ui, {period, today, cursorLabel: uiText("Сегодня"), cursorVisible, group: true});
    if (result.start && result.end) appendSpanBand(ui, lane, period, result.start, result.end, value);
    else lane.append(node("span", "gantt-mark gantt-undated", uiText("Без дат")));
    track.append(lane);
  }
  attachRowInteractions(tr, key, ctx);
  if (!folded.has(result.id)) for (const task of tasks) renderTaskRow(ctx, tbody, task, depth + 1);
}

function renderProjectRow(ctx, tbody, proj) {
  const {ui, state, mode = "chart", period, today, cursorVisible, selected, onSelect, onDraw} = ctx;
  const {node, button} = ui;
  const key = "project/" + proj.id;
  const statusGroup = proj.statusGroup || projectStatusGroup(proj.status);
  const tr = tbody.insertRow();
  const stateInfo = scheduleState({due: proj.due, status: proj.status}, today);
  tr.className = "gantt-group offplan-project-row"
    + (statusGroup === "cancelled" ? " has-cancelled" : proj.closed ? " has-closed" : stateInfo.kind === "overdue" ? " has-overdue" : "");
  if (selected === key) tr.classList.add("is-selected");

  const collapsed = Boolean(state.collapsedProjects?.has(proj.id));
  const fold = node("div", "gantt-fold gantt-group-controls");
  fold.style.setProperty("--depth", 1);
  const results = ctx.resultGroups.projects.get(proj.id);
  if (proj.tasks?.length || results.length) {
    fold.append(makeFoldToggle(ui, {
      key, label: proj.title, collapsed,
      onToggle: () => {
        if (!state.collapsedProjects) state.collapsedProjects = new Set();
        if (state.collapsedProjects.has(proj.id)) state.collapsedProjects.delete(proj.id);
        else state.collapsedProjects.add(proj.id);
        onDraw?.();
      },
    }));
  } else {
    fold.append(node("span", "gantt-fold-space"));
  }

  const pick = button("", "gantt-group-select offplan-project-select", event => onSelect?.(key, null, event.detail === 0));
  pick.dataset.selection = key;
  pick.setAttribute("aria-pressed", String(selected === key));
  pick.append(node("span", "gantt-group-label", proj.title));
  if (statusGroup !== "active") {
    const label = formatProjectStatus(proj.status);
    if (label) pick.append(node("span", "gantt-scope-label", label));
  }
  if (proj.taskCount) pick.append(node("small", "", String(proj.taskCount)));
  fold.append(pick);
  tr.insertCell().append(fold);
  renderPercentCell(ui, tr, proj.readiness?.value ?? null, {context: formatProjectStatus(proj.status)});

  if (mode === "list") {
    const rowDates = {start: proj.projectStart || proj.start, baseline: null, due: proj.due || proj.end, forecast: null, completed: null};
    for (const field of Object.keys(timelineDates)) tr.insertCell().textContent = rowDates[field] ? dateText(rowDates[field]) : "—";
  } else {
    const lane = buildTimelineLane(ui, {period, today, cursorLabel: uiText("Сегодня"), cursorVisible});
    if (proj.projectStart || proj.due) {
      lane.title = [proj.title, proj.projectStart ? uiText("Начало: ") + dateText(proj.projectStart) : "", proj.due ? uiText("Срок: ") + dateText(proj.due) : ""].filter(Boolean).join(" · ");
      appendScheduleMarks(ui, lane, {start: proj.projectStart, due: proj.due, status: proj.status}, period, proj.readiness?.value ?? null);
    } else if (proj.start || proj.end) {
      appendSpanBand(ui, lane, period, proj.start || proj.end, proj.end || proj.start, proj.readiness?.value ?? null);
    } else {
      lane.append(node("span", "gantt-mark gantt-undated", uiText("Без дат")));
    }
    const cell = tr.insertCell(); cell.className = "gantt-cell-track"; cell.append(lane);
  }
  attachRowInteractions(tr, key, ctx);
  if (!collapsed) renderProjectChildren(ctx, tbody, proj, results);
}

function renderDirectionGroup(ctx, tbody, group) {
  const {ui, state, mode = "chart", period, today, cursorVisible, selected, onSelect, onDraw} = ctx;
  const {node, button} = ui;
  const key = "direction/" + group.id;
  const tr = tbody.insertRow();
  tr.className = "gantt-group gantt-section";
  if (selected === key) tr.classList.add("is-selected");

  const collapsed = state.collapsedDirs.has(group.id);
  const fold = node("div", "gantt-fold gantt-group-controls");
  fold.style.setProperty("--depth", 0);
  fold.append(makeFoldToggle(ui, {
    key, label: group.title, collapsed,
    onToggle: () => {
      if (state.collapsedDirs.has(group.id)) state.collapsedDirs.delete(group.id);
      else state.collapsedDirs.add(group.id);
      onDraw?.();
    },
  }));
  const pick = button("", "gantt-group-select", event => onSelect?.(key, null, event.detail === 0));
  pick.dataset.selection = key;
  pick.setAttribute("aria-pressed", String(selected === key));
  pick.append(node("span", "gantt-group-label", group.title), node("small", "", String(group.projects.length)));
  fold.append(pick);
  tr.insertCell().append(fold);
  renderPercentCell(ui, tr, null);

  const span = groupSpan(group.projects);
  const rest = tr.insertCell();
  rest.className = "gantt-cell-track";
  rest.colSpan = mode === "chart" ? 1 : Object.keys(timelineDates).length;
  if (mode === "chart") {
    const lane = buildTimelineLane(ui, {period, today, cursorLabel: uiText("Сегодня"), cursorVisible, group: true});
    if (span) appendSpanBand(ui, lane, period, span.start, span.end, null);
    rest.append(lane);
  } else if (span) {
    rest.textContent = dateRangeText(span.start, span.end);
  }
  attachRowInteractions(tr, key, ctx);
  if (!collapsed) for (const proj of group.projects) renderProjectRow(ctx, tbody, proj);
}

function renderStandaloneGroup(ctx, tbody) {
  const {ui, data, state, mode = "chart", period, today, cursorVisible, onDraw} = ctx;
  const {node} = ui;
  const collapsed = state.collapsedDirs.has("__standalone__");
  const tr = tbody.insertRow();
  tr.className = "gantt-group gantt-section";
  const fold = node("div", "gantt-fold gantt-group-controls");
  fold.style.setProperty("--depth", 0);
  fold.append(makeFoldToggle(ui, {
    key: "standalone", label: uiText("Самостоятельные задачи вне планов"), collapsed,
    onToggle: () => {
      if (state.collapsedDirs.has("__standalone__")) state.collapsedDirs.delete("__standalone__");
      else state.collapsedDirs.add("__standalone__");
      onDraw?.();
    },
  }));
  const label = node("span", "gantt-group-select");
  label.append(node("span", "gantt-group-label", uiText("Самостоятельные задачи вне планов")), node("small", "", String(data.standaloneTasks.length)));
  fold.append(label);
  tr.insertCell().append(fold);
  renderPercentCell(ui, tr, null);
  const rest = tr.insertCell();
  rest.className = "gantt-cell-track";
  rest.colSpan = mode === "chart" ? 1 : Object.keys(timelineDates).length;
  if (mode === "chart") rest.append(buildTimelineLane(ui, {period, today, cursorLabel: uiText("Сегодня"), cursorVisible, group: true}));
  if (!collapsed) for (const task of data.standaloneTasks) renderTaskRow(ctx, tbody, task, 1);
}

function handleOffplanKeydown(ctx, body, event) {
  const current = event.target.closest?.("[data-selection]");
  if (!current) return;
  if (event.key === "ArrowUp" || event.key === "ArrowDown") {
    const controls = [...body.querySelectorAll("[data-selection]")];
    const next = controls[controls.indexOf(current) + (event.key === "ArrowDown" ? 1 : -1)];
    event.preventDefault();
    if (next) { next.focus(); ctx.onSelect?.(next.dataset.selection, null, true); }
  } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    const toggle = current.closest?.("tr")?.querySelector?.(".gantt-group-toggle");
    if (!toggle) return;
    const expanded = toggle.getAttribute("aria-expanded") === "true";
    if ((event.key === "ArrowLeft" && expanded) || (event.key === "ArrowRight" && !expanded)) {
      event.preventDefault();
      toggle.click();
    }
  }
}

export function renderOffplanTimeline(ctx, host) {
  const {ui, data, state, period, today, mode = "chart", onHover} = ctx;
  const {node} = ui;
  const hasProjects = (data.projects || []).length > 0;
  const hasStandalone = state.includeStandalone && (data.standaloneTasks || []).length > 0;
  const toolbar = buildOffplanToolbar(ctx);
  const mount = (...children) => {
    if (host.classList?.contains("gantt-stage")) host.replaceChildren(...children);
    else { const stage = node("section", "gantt-stage"); stage.append(...children); host.append(stage); }
  };

  if (!hasProjects && !hasStandalone && !data.standaloneResults?.length) {
    mount(toolbar, node("p", "empty-state gantt-empty",
      uiText("Активных проектов вне планов пока нет. Новые проекты без плана или выделенные из направлений появятся здесь автоматически.")));
    return {board: null, body: null, fitTickLabels: () => {}};
  }

  const board = node("div", period.zoom ? "gantt-board" : "gantt-board gantt-fit");
  board.tabIndex = 0; board.setAttribute("role", "region"); board.setAttribute("aria-label", uiText("Проекты вне планов"));
  const table = node("table", mode === "chart" ? "gantt-grid offplan-table" : "gantt-list-grid offplan-table");
  const headRow = table.createTHead().insertRow();
  const th = text => { const cell = node("th", "", text); cell.scope = "col"; return cell; };
  const titleTh = th(uiText("Проект или работа"));
  if (mode === "chart" && ctx.getTitleColWidth) {
    attachColResizer({
      ui, stage: host, getTitleColWidth: ctx.getTitleColWidth, setTitleColWidth: ctx.setTitleColWidth,
      onFitTicks: () => ctx.onFitTicks?.(), onDrawLinks: () => {},
    }, titleTh, table);
  }
  const percentTh = th(uiText("Готовность")); percentTh.className = "gantt-percent";
  headRow.append(titleTh, percentTh);

  const cursorVisible = (today - period.start + 0.5) / period.size >= 0 && (today - period.start + 0.5) / period.size < 1;
  let fitTickLabels = () => {};
  if (mode === "chart") {
    const laneTh = th(""); laneTh.className = "gantt-axis";
    fitTickLabels = renderTimeAxisHeader(ui, {
      axis: laneTh, table, period, today, cursorLabel: uiText("Сегодня"), cursorVisible, gridLines: true, showCursorStamp: true,
    });
    headRow.append(laneTh);
  } else {
    headRow.append(...Object.values(timelineDates).map(th));
  }

  const tbody = table.createTBody();
  tbody.addEventListener("keydown", event => handleOffplanKeydown(ctx, tbody, event));
  if (onHover) tbody.addEventListener("mouseleave", () => onHover(null));
  const rowCtx = {...ctx, cursorVisible, resultGroups: resultGroups(data)};
  const groups = new Map();
  for (const proj of data.projects || []) {
    const key = proj.direction || "";
    if (!groups.has(key)) groups.set(key, {id: key, title: proj.directionTitle || uiText("Без направления"), projects: []});
    groups.get(key).projects.push(proj);
  }
  for (const group of groups.values()) renderDirectionGroup(rowCtx, tbody, group);
  for (const result of rowCtx.resultGroups.separate) renderResultRow(rowCtx, tbody, result, [], 0);
  if (hasStandalone) renderStandaloneGroup(rowCtx, tbody);

  if (mode === "chart") {
    const sheet = node("div", "gantt-chart-sheet"); sheet.append(table); board.append(sheet);
    ctx.sizing?.disconnect(); ctx.sizing?.observe(sheet);
  } else {
    ctx.sizing?.disconnect(); board.append(table);
  }
  const legend = buildGanttLegend(ui, tbody, {mode, cursorVisible, cursorLabel: uiText("Сегодня"), today});
  mount(toolbar, board, legend);
  fitTickLabels();
  return {board, body: tbody, fitTickLabels};
}
