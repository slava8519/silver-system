import {uiText} from "./workspace-language.js";
import {calendarYear, dateText, dayOf, fitWindow, intervalEnd, progressText, scheduleState, shortDay} from "./gantt-axis.js";
import {buildTimelineLane, renderTimeAxisHeader} from "./gantt-board.js";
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
  if (zoom === "fit") return offplanFitWindow(data, today);
  if (zoom === "year") return calendarYear(today);
  if (zoom === "today") {
    const size = period?.size || 30;
    return {start: today - Math.floor(size / 2), size, zoom: String(size)};
  }
  const size = Number(zoom);
  return {start: today - Math.floor(size / 3), size, zoom: String(size)};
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

function buildOffplanToolbar(ctx, container) {
  const {ui, data, state, onChangeFilter, onZoom} = ctx;
  const {node, button, option} = ui;
  const toolbar = node("div", "gantt-toolbar");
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

  const zoomGroup = node("div", "gantt-zoom");
  for (const [z, label] of [
    ["14", uiText("2 нед")],
    ["30", uiText("Месяц")],
    ["90", uiText("Квартал")],
    ["year", uiText("Год")],
    ["fit", uiText("По данным")],
    ["today", uiText("Сегодня")],
  ]) {
    const b = button(label, "gantt-tool", () => onZoom(z));
    if (ctx.period.zoom === z) b.setAttribute("aria-pressed", "true");
    zoomGroup.append(b);
  }
  toolbar.append(dirSelect, standaloneLabel, doneLabel, zoomGroup);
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
    pRow.className = "offplan-project-row" + (proj.closed ? " is-closed" : "");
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
    const pBar = spanBar(node, proj.start, proj.end, period, "gantt-mark offplan-project-bar", barTitle);
    pRow.append(pCell, makeOffplanLaneCell(ui, {period, today, cursorVisible, barNode: pBar, emptyLabel: proj.start || proj.end ? "" : uiText("Без дат")}));

    for (const task of proj.tasks || []) {
      const tRow = tbody.insertRow();
      tRow.className = "offplan-task-row";
      const tCell = node("td", "offplan-title-cell offplan-task-indent");
      tCell.append(link(task.title, "#project-gantt/" + encodeURIComponent(proj.id) + "?task=" + encodeURIComponent(task.id), "text-link"));
      const readinessVal = task.readiness?.value != null ? progressText(task.readiness.value) : null;
      if (readinessVal || task.due) {
        tCell.append(" ", node("span", "offplan-task-meta",
          [readinessVal, task.due ? shortDay(dayOf(task.due)) : ""].filter(Boolean).join(" · ")));
      }
      const stateInfo = scheduleState(task, today);
      const endVal = intervalEnd(task);
      const tBar = spanBar(
        node, task.start || endVal, endVal || task.start, period,
        "gantt-mark offplan-task-bar" + (stateInfo.kind ? " is-" + stateInfo.kind : ""),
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
    tRow.className = "offplan-task-row";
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
    const stateInfo = scheduleState(task, today);
    const endVal = intervalEnd(task);
    const tBar = spanBar(
      node, task.start || endVal, endVal || task.start, period,
      "gantt-mark offplan-task-bar" + (stateInfo.kind ? " is-" + stateInfo.kind : ""),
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
    stage.append(node("p", "gantt-empty",
      uiText("Активных проектов вне планов пока нет. Новые проекты без плана или выделенные из направлений появятся здесь автоматически.")));
    container.append(stage);
    return;
  }

  const board = node("div", "gantt-board");
  const table = node("table", "gantt-table offplan-table");
  const headRow = table.createTHead().insertRow();
  const titleTh = node("th", "gantt-title-col", uiText("Проект или работа"));
  const laneTh = node("th", "gantt-axis gantt-lane-head");
  const todayOnScale = (today - period.start + 0.5) / period.size;
  const cursorVisible = todayOnScale >= 0 && todayOnScale < 1;
  renderTimeAxisHeader(ui, {
    axis: laneTh, table, period, today, cursorLabel: uiText("Сегодня"),
    cursorVisible, gridLines: false, showWindowTitle: true, showCursorStamp: false,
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

  board.append(table);
  stage.append(board);
  container.append(stage);
}
