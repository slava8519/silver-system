import {uiText} from "../shared/i18n.js";
import {dateText, dayOf, fitWindow, intervalEnd, isoDay, progressText, scheduleState, shortDay, zoomPeriod} from "./gantt-axis.js";
import {buildTimelineLane, renderProgressBand, renderTimeAxisHeader} from "./gantt-board.js";
import {buildGanttLegend} from "./gantt-links.js";
import {buildTimeGroup} from "./gantt-toolbar.js";
import {openIncludeProjectDialog, openLinkTaskDialog} from "./offplan-dialogs.js";

export function offplanFitWindow(data, today) {
  const pseudoRows = [];
  for (const proj of data.projects || []) {
    if (proj.projectStart || proj.due || proj.start || proj.end) {
      pseudoRows.push({start: proj.projectStart || proj.start, due: proj.due || proj.end});
    }
    for (const task of proj.tasks || []) pseudoRows.push(task);
  }
  for (const task of data.standaloneTasks || []) pseudoRows.push(task);
  return fitWindow(pseudoRows, today);
}

export function offplanZoomPeriod(zoom, period, data, today) {
  if (zoom === "today" && !period?.zoom) {
    const size = period?.size || 30;
    return {start: today - Math.floor(size / 2), size, zoom: String(size)};
  }
  return zoomPeriod(zoom, period, () => offplanFitWindow(data, today), today);
}

export function spanBar(node, startVal, endVal, period, className, titleText) {
  const first = dayOf(startVal), last = dayOf(endVal);
  if (first === null && last === null) return null;
  const a = first ?? last, b = last ?? first;
  const lo = Math.min(a, b), hi = Math.max(a, b);
  const visStart = Math.max(lo, period.start);
  const visEnd = Math.min(hi + 1, period.start + period.size);
  if (visEnd <= visStart) return null;
  const left = ((visStart - period.start) / period.size) * 100;
  const width = Math.max(1.2, ((visEnd - visStart) / period.size) * 100);
  const bar = node("div", className);
  bar.style.left = left.toFixed(3) + "%";
  bar.style.width = width.toFixed(3) + "%";
  if (titleText) bar.title = titleText;
  return bar;
}

function renderOffplanBar(ui, startVal, endVal, period, value, titleText) {
  const first = dayOf(startVal), last = dayOf(endVal);
  if (first === null && last === null) return null;
  const a = first ?? last, b = last ?? first;
  const lo = Math.min(a, b), hi = Math.max(a, b);
  const visStart = Math.max(lo, period.start);
  const visEnd = Math.min(hi + 1, period.start + period.size);
  if (visEnd <= visStart) return null;
  const band = renderProgressBand(
    ui, period, "gantt-range",
    (visStart - period.start) / period.size,
    (visEnd - period.start) / period.size,
    isoDay(lo), isoDay(hi), value,
  );
  if (visStart > lo) band.classList.add("cut-start");
  if (visEnd < hi + 1) band.classList.add("cut-end");
  if (titleText) band.title = titleText;
  return band;
}

function buildOffplanToolbar(ctx, container) {
  const {ui, data, state, onChangeFilter} = ctx;
  const {node, option} = ui;
  const toolbar = node("div", "gantt-toolbar");
  const mainTools = node("div", "gantt-toolbar-main");
  const dirSelect = node("select", "offplan-dir-filter");
  dirSelect.setAttribute("aria-label", uiText("Направление"));
  dirSelect.append(option("", uiText("Все направления")));
  for (const dir of data.directions || []) dirSelect.append(option(dir.id, dir.title));
  dirSelect.value = state.selectedDirection;
  dirSelect.addEventListener("change", () => {
    state.selectedDirection = dirSelect.value;
    onChangeFilter(container);
  });

  const standaloneBox = node("input");
  standaloneBox.type = "checkbox";
  standaloneBox.checked = state.includeStandalone;
  standaloneBox.addEventListener("change", () => {
    state.includeStandalone = standaloneBox.checked;
    onChangeFilter(container);
  });
  const standaloneLabel = node("label", "activity-okr-filter");
  const standaloneCount = data.summary?.standaloneTaskCount || 0;
  standaloneLabel.append(
    standaloneBox,
    node("span", "", uiText("Самостоятельные задачи") + (standaloneCount ? " (" + standaloneCount + ")" : "")),
  );

  const doneBox = node("input");
  doneBox.type = "checkbox";
  doneBox.checked = state.includeCompleted;
  doneBox.addEventListener("change", () => {
    state.includeCompleted = doneBox.checked;
    onChangeFilter(container);
  });
  const doneLabel = node("label", "activity-okr-filter");
  const doneCount = data.summary?.completedProjectCount || 0;
  doneLabel.append(
    doneBox,
    node("span", "", uiText("Завершённые") + (doneCount ? " (" + doneCount + ")" : "")),
  );

  mainTools.append(dirSelect, standaloneLabel, doneLabel);
  let nextPeriod = ctx.period;
  const timeGroup = buildTimeGroup({
    ui,
    fitLabel: uiText("По данным"),
    period: ctx.period,
    setPeriod: next => { nextPeriod = next; },
    fit: () => offplanFitWindow(data, ctx.today),
    today: ctx.today,
    archive: null,
    closed: false,
    cursorLabel: uiText("Сегодня"),
    onUpdateChart: (action, control) => {
      action();
      if (ctx.onPeriodChange) ctx.onPeriodChange(nextPeriod, control);
      else ctx.onZoom?.(nextPeriod?.zoom || "fit");
    },
  });
  const endTools = node("div", "gantt-toolbar-end");
  endTools.append(timeGroup);
  toolbar.append(mainTools, endTools);
  return toolbar;
}

function makeOffplanLaneCell(ui, {period, today, cursorVisible, barNode, emptyLabel = ""}) {
  const {node} = ui;
  const td = node("td", "gantt-cell-track");
  const lane = buildTimelineLane(ui, {period, today, cursorLabel: uiText("Сегодня"), cursorVisible});
  if (barNode) lane.append(barNode);
  else if (emptyLabel) lane.append(node("span", "offplan-nodates", emptyLabel));
  td.append(lane);
  return td;
}

function renderOffplanProjectGroup(ctx, tbody, group) {
  const {ui, data, state, period, today, cursorVisible, onReload, onDraw} = ctx;
  const {node, link, button, counted} = ui;
  const gRow = tbody.insertRow();
  gRow.className = "gantt-group";
  const gTh = node("td", "gantt-group-cell");
  gTh.colSpan = 2;
  const collapsed = state.collapsedDirs.has(group.id);
  const toggle = button(
    (collapsed ? "▸ " : "▾ ") + group.title + " · " + group.projects.length,
    "text-link offplan-dir-toggle",
    () => {
      if (state.collapsedDirs.has(group.id)) state.collapsedDirs.delete(group.id);
      else state.collapsedDirs.add(group.id);
      onDraw();
    },
  );
  gTh.append(toggle);
  if (group.id) {
    gTh.append(" ", link(uiText("Карточка направления"), "#record/" + encodeURIComponent(group.id), "text-link offplan-inline-link"));
  }
  gRow.append(gTh);
  if (collapsed) return;

  for (const proj of group.projects) {
    const pRow = tbody.insertRow();
    pRow.className = "offplan-project-row" + (proj.closed ? " is-closed has-closed" : "");
    const pCell = node("td", "offplan-title-cell");
    const pHead = node("div", "offplan-row-head");
    pHead.append(link(proj.title, "#project-gantt/" + encodeURIComponent(proj.id), "offplan-project-link"));
    const pActions = node("div", "offplan-row-actions");
    pActions.append(link(uiText("Карточка"), "#record/" + encodeURIComponent(proj.id), "text-link"));
    if ((data.activePlans || []).length) {
      const includeBtn = button(uiText("В план / КР"), "text-link offplan-action-btn", () => {
        openIncludeProjectDialog(ui, proj, data, includeBtn, () => onReload(false));
      });
      pActions.append(includeBtn);
    }
    pHead.append(pActions);
    const pMeta = node("div", "offplan-row-meta");
    const metaParts = [];
    if (proj.status) metaParts.push(proj.status);
    if (proj.taskCount) metaParts.push(counted(proj.taskCount, [uiText("работа"), uiText("работы"), uiText("работ")]));
    if (proj.projectStart || proj.due) {
      metaParts.push([proj.projectStart ? dateText(proj.projectStart) : "", proj.due ? dateText(proj.due) : ""].filter(Boolean).join(" — "));
    }
    if (metaParts.length) pMeta.textContent = metaParts.join(" · ");
    pCell.append(pHead);
    if (metaParts.length) pCell.append(pMeta);
    const barTitle = proj.start || proj.end
      ? [proj.title, proj.start ? dateText(proj.start) : "", proj.end ? dateText(proj.end) : ""].filter(Boolean).join(" · ")
      : proj.title;
    const pBar = renderOffplanBar(ui, proj.start, proj.end, period, proj.readiness?.value ?? null, barTitle);
    pRow.append(pCell, makeOffplanLaneCell(ui, {period, today, cursorVisible, barNode: pBar, emptyLabel: proj.start || proj.end ? "" : uiText("Без дат")}));

    for (const task of proj.tasks || []) {
      const tRow = tbody.insertRow();
      const stateInfo = scheduleState(task, today);
      tRow.className = "offplan-task-row" + (stateInfo.kind ? " has-" + stateInfo.kind : "");
      const tCell = node("td", "offplan-title-cell offplan-task-indent");
      tCell.append(link(task.title, "#project-gantt/" + encodeURIComponent(proj.id) + "?task=" + encodeURIComponent(task.id), "text-link"));
      const readinessVal = task.readiness?.value != null ? progressText(task.readiness.value) : null;
      if (readinessVal || task.due) {
        tCell.append(" ", node("span", "offplan-task-meta",
          [readinessVal, task.due ? shortDay(dayOf(task.due)) : ""].filter(Boolean).join(" · ")));
      }
      const endVal = intervalEnd(task);
      const tBar = renderOffplanBar(
        ui, task.start || endVal, endVal || task.start, period,
        task.readiness?.value ?? null,
        task.title + (stateInfo.text ? " · " + stateInfo.text : ""),
      );
      tRow.append(tCell, makeOffplanLaneCell(ui, {period, today, cursorVisible, barNode: tBar}));
    }
  }
}

function renderOffplanStandaloneRows(ctx, tbody) {
  const {ui, data, period, today, cursorVisible, onReload} = ctx;
  const {node, link, button} = ui;
  const sHead = tbody.insertRow();
  sHead.className = "gantt-group";
  const sTh = node("td", "gantt-group-cell");
  sTh.colSpan = 2;
  sTh.textContent = uiText("Самостоятельные задачи вне планов") + " · " + data.standaloneTasks.length;
  sHead.append(sTh);
  for (const task of data.standaloneTasks) {
    const tRow = tbody.insertRow();
    const stateInfo = scheduleState(task, today);
    tRow.className = "offplan-task-row" + (stateInfo.kind ? " has-" + stateInfo.kind : "");
    const tCell = node("td", "offplan-title-cell");
    const rowHead = node("div", "offplan-row-head");
    const tLink = link(task.title, "/source/" + encodeURIComponent(task.id) + "?kind=task", "text-link");
    tLink.target = "_blank";
    tLink.rel = "noopener";
    rowHead.append(tLink);
    if ((data.activeKeyResults || []).length) {
      const linkBtn = button(uiText("В КР"), "text-link offplan-action-btn", () => {
        openLinkTaskDialog(ui, task, data, linkBtn, () => onReload(false));
      });
      rowHead.append(linkBtn);
    }
    tCell.append(rowHead);
    if (task.directionTitle || task.due) {
      tCell.append(node("div", "offplan-row-meta",
        [task.directionTitle, task.due ? dateText(task.due) : ""].filter(Boolean).join(" · ")));
    }
    const endVal = intervalEnd(task);
    const tBar = renderOffplanBar(
      ui, task.start || endVal, endVal || task.start, period,
      task.readiness?.value ?? null,
      task.title + (stateInfo.text ? " · " + stateInfo.text : ""),
    );
    tRow.append(tCell, makeOffplanLaneCell(ui, {period, today, cursorVisible, barNode: tBar}));
  }
}

export function renderOffplanTimeline(ctx, container) {
  const {ui, data, state, period, today} = ctx;
  const {node} = ui;
  const stage = node("section", "gantt-stage offplan-stage");
  stage.append(buildOffplanToolbar(ctx, container));

  const hasProjects = (data.projects || []).length > 0;
  const hasStandalone = state.includeStandalone && (data.standaloneTasks || []).length > 0;
  if (!hasProjects && !hasStandalone) {
    stage.append(node("p", "empty-state gantt-empty",
      uiText("Активных проектов вне планов пока нет. Новые проекты без плана или выделенные из направлений появятся здесь автоматически.")));
    container.append(stage);
    return;
  }

  const board = node("div", period.zoom ? "gantt-board" : "gantt-board gantt-fit");
  const table = node("table", "gantt-grid offplan-table");
  const headRow = table.createTHead().insertRow();
  const titleTh = node("th", "gantt-title-col", uiText("Проект или работа"));
  const laneTh = node("th", "gantt-axis gantt-lane-head");
  const todayOnScale = (today - period.start + 0.5) / period.size;
  const cursorVisible = todayOnScale >= 0 && todayOnScale < 1;
  const fitTicks = renderTimeAxisHeader(ui, {
    axis: laneTh, table, period, today, cursorLabel: uiText("Сегодня"),
    cursorVisible, gridLines: true, showCursorStamp: true,
  });
  headRow.append(titleTh, laneTh);

  const tbody = table.createTBody();
  const rowCtx = {...ctx, cursorVisible};
  const groups = new Map();
  for (const proj of data.projects || []) {
    const key = proj.direction || "";
    if (!groups.has(key)) {
      groups.set(key, {id: key, title: proj.directionTitle || uiText("Без направления"), projects: []});
    }
    groups.get(key).projects.push(proj);
  }
  for (const group of groups.values()) renderOffplanProjectGroup(rowCtx, tbody, group);
  if (hasStandalone) renderOffplanStandaloneRows(rowCtx, tbody);

  const sheet = node("div", "gantt-chart-sheet");
  sheet.append(table);
  board.append(sheet);
  const legend = buildGanttLegend(ui, tbody, {
    mode: "chart", cursorVisible, cursorLabel: uiText("Сегодня"), today,
  });
  stage.append(board, legend);
  container.append(stage);
  fitTicks();
}
