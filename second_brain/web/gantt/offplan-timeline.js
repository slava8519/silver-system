import {uiText} from "../shared/i18n.js";
import {formatProjectStatus, projectStatusGroup} from "../shared/project-status.js";
import {
  dateText, dayOf, fitWindow, intervalEnd, progressText, progressValue,
  scheduleMarks, scheduleState, timelineDates, zoomPeriod,
} from "./gantt-axis.js";
import {buildTimelineLane, renderProgressBand, renderTimeAxisHeader} from "./gantt-board.js";
import {buildGanttLegend} from "./gantt-links.js";
import {attachColResizer} from "./gantt-present.js";
import {buildTimeGroup} from "./gantt-toolbar.js";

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
  lane.title = uiText("Диапазон известных дат работ · ") + dateText(startVal) + " — " + dateText(endVal);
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

function appendScheduleMarks(ui, lane, row, period, value) {
  const {node} = ui;
  const signs = {
    earlier: uiText("← Раньше"), later: uiText("Позже →"), outside: uiText("За пределами окна"),
    undated: uiText("Без дат"), invalid: uiText("Проверить даты"),
  };
  const marks = scheduleMarks(row, period);
  const range = marks.find(mark => mark.kind === "range");
  if (range && !range.before) marks.push({kind: "start", at: range.at + 0.5 / period.size});
  const soleStart = marks.length === 1 && marks[0].kind === "start";
  for (const mark of marks) {
    const symbol = mark.kind === "range"
      ? renderProgressBand(ui, period, "gantt-range", mark.at, mark.end, row.start, intervalEnd(row), value)
      : node("span", "gantt-mark gantt-" + mark.kind, signs[mark.kind]);
    symbol.dataset.layer = soleStart ? "range" : signs[mark.kind] ? "notes" : mark.kind;
    if (mark.at !== undefined) symbol.style.left = mark.at * 100 + "%";
    if (timelineDates[mark.kind]) symbol.title = timelineDates[mark.kind] + " · " + dateText(row[mark.kind]);
    if (mark.kind === "range") {
      symbol.classList.toggle("cut-start", mark.before);
      symbol.classList.toggle("cut-end", mark.after);
    }
    lane.append(symbol);
  }
}

export function buildOffplanToolbar(ctx) {
  const {ui, data, state, mode = "chart", tab = "gantt", suggestionsCount = 0, layerController, onSwitchView, onChangeFilter} = ctx;
  const {node, button, link, option} = ui;
  const toolbar = node("div", "gantt-toolbar offplan-toolbar");
  const mainTools = node("div", "gantt-toolbar-main");

  const activeTab = tab === "suggestions" ? "suggestions" : mode;
  const switcher = node("div", "gantt-mode-switch");
  switcher.setAttribute("role", "group");
  switcher.setAttribute("aria-label", uiText("Представление внеплановых работ"));
  for (const [key, label, count] of [["chart", uiText("Гант"), 0], ["list", uiText("Таблица"), 0], ["suggestions", uiText("Предложения"), suggestionsCount]]) {
    const btn = button("", "", () => onSwitchView?.(key));
    btn.dataset.control = key;
    btn.setAttribute("aria-pressed", String(activeTab === key));
    btn.append(node("span", "", label));
    if (count > 0) btn.append(" ", node("span", "gantt-tab-count", String(count)));
    switcher.append(btn);
  }
  mainTools.append(switcher);

  const dirSelect = node("select", "offplan-dir-filter");
  dirSelect.setAttribute("aria-label", uiText("Направление"));
  dirSelect.append(option("", uiText("Все направления")));
  for (const dir of data.directions || []) dirSelect.append(option(dir.id, dir.title));
  dirSelect.value = state.selectedDirection;
  dirSelect.addEventListener("change", () => { state.selectedDirection = dirSelect.value; onChangeFilter?.(toolbar); });
  mainTools.append(dirSelect);

  if (tab !== "suggestions") {
    const addCheck = (checked, labelText, onToggle) => {
      const box = node("input"); box.type = "checkbox"; box.checked = checked;
      box.addEventListener("change", () => { onToggle(box.checked); onChangeFilter?.(toolbar); });
      const wrap = node("label", "gantt-toolbar-check");
      wrap.append(box, node("span", "", labelText));
      mainTools.append(wrap);
    };
    const sc = data.summary?.standaloneTaskCount || 0;
    const dc = data.summary?.completedProjectCount || 0;
    addCheck(state.includeStandalone, uiText("Самостоятельные задачи") + (sc ? " (" + sc + ")" : ""), v => { state.includeStandalone = v; });
    addCheck(state.includeCompleted, uiText("Завершённые") + (dc ? " (" + dc + ")" : ""), v => { state.includeCompleted = v; });
  }

  const newHref = "#new/project" + (state.selectedDirection ? "?" + new URLSearchParams({direction: state.selectedDirection}) : "");
  mainTools.append(link(uiText("+ Проект"), newHref, "gantt-tool gantt-tool-accent"));

  const endTools = node("div", "gantt-toolbar-end");
  if (tab !== "suggestions" && mode === "chart") {
    let nextPeriod = ctx.period;
    endTools.append(buildTimeGroup({
      ui, fitLabel: uiText("По данным"), period: ctx.period, setPeriod: next => { nextPeriod = next; },
      fit: () => offplanFitWindow(data, ctx.today), today: ctx.today, archive: null, closed: false, cursorLabel: uiText("Сегодня"),
      onUpdateChart: (action, control) => {
        action();
        if (ctx.onPeriodChange) ctx.onPeriodChange(nextPeriod, control);
        else ctx.onZoom?.(nextPeriod?.zoom || "fit");
      },
    }));
  }
  if (tab !== "suggestions" && layerController) {
    layerController.layerButton.classList.toggle("gantt-display-dock-only", mode !== "chart");
    layerController.syncPicker({dock: ctx.inspectorDock, mode, customized: layerController.isDisplayCustomized()});
    endTools.append(layerController.layerButton, layerController.layerPanel);
    toolbar.addEventListener("scroll", layerController.arrangePicker);
  }
  toolbar.append(mainTools, endTools);
  return toolbar;
}

function renderTaskRow(ctx, tbody, task, depth) {
  const {ui, mode = "chart", period, today, cursorVisible, selected, onSelect} = ctx;
  const {node, button} = ui;
  const key = "task/" + task.id;
  const tr = tbody.insertRow();
  const stateInfo = scheduleState(task, today);
  tr.className = "offplan-task-row" + (stateInfo.kind ? " has-" + stateInfo.kind : "");
  if (selected === key) tr.classList.add("is-selected");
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
  if ((proj.tasks || []).length) {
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
  if (!collapsed) for (const task of proj.tasks || []) renderTaskRow(ctx, tbody, task, 2);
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
    rest.textContent = dateText(span.start) + " — " + dateText(span.end);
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

  if (!hasProjects && !hasStandalone) {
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
  const rowCtx = {...ctx, cursorVisible};
  const groups = new Map();
  for (const proj of data.projects || []) {
    const key = proj.direction || "";
    if (!groups.has(key)) groups.set(key, {id: key, title: proj.directionTitle || uiText("Без направления"), projects: []});
    groups.get(key).projects.push(proj);
  }
  for (const group of groups.values()) renderDirectionGroup(rowCtx, tbody, group);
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
