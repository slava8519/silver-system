import {uiText} from "../shared/i18n.js";
import {
  dateRangeText, dateText, dayOf, intervalEnd, isoDay, buildTimelineLane, progressText, progressValue,
  scheduleMarks, scheduleState, renderTimeAxisHeader, timelineDates, visibleFill,
} from "./gantt-axis.js";
import {appendGroupLabel, appendWorkCount, taskDueText, branchDates, chartRows, initialFolds, initiativeIndex, revealTask, treeRows} from "./gantt-tree.js";
import {recordedSpan} from "./gantt-rows.js";
import {planScopeLabel} from "./gantt-scope.js";
import {attachColResizer} from "./gantt-present.js";
export {openQuickMeasureModal} from "./gantt-present.js";
import {editorDialogOpen} from "../shared/editor-dialog.js";

import {krTypeBadge, outcomeOwner, readinessLabel, renderMetricGanttTrack, renderResultOutcome, renderRowMetrics, resolveKrKind} from "./gantt-metrics.js";

export {appendGroupLabel, initialFolds, buildTimelineLane, renderTimeAxisHeader, resolveKrKind};

export function goalProgress(node, value, estimated, className) {
  if (progressValue(value) === null) return null;
  const percent = node("span", className, (estimated ? "≈" : "") + progressText(value));
  percent.title = uiText("Готовность");
  return percent;
}

export function revealTaskInTree(plan, scope, folded, rootKey, grouping, id) {
  const row = plan.items.find(item => item.id === id);
  if (!row) return false;
  folded.delete(rootKey);
  if (grouping === "tree") revealTask(treeRows(plan, scope, new Set()), id, folded);
  else folded.delete(grouping + "/" + (row[grouping] || ""));
  return true;
}

function handleBoardKeydown(ctx, board, event) {
  const {stage, folded, onChoose, onRedraw} = ctx;
  const current = event.target.closest("[data-selection]");
  if (!current) return;
  if (event.key === "ArrowUp" || event.key === "ArrowDown") {
    const controls = [...board.querySelectorAll("[data-selection]")];
    const next = controls[controls.indexOf(current) + (event.key === "ArrowDown" ? 1 : -1)];
    event.preventDefault();
    if (next) { next.focus(); onChoose(next.dataset.selection, undefined, true); }
    return;
  }
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    const tr = current.closest?.("tr");
    const toggle = tr?.querySelector?.("[data-group]");
    const key = toggle?.dataset?.group;
    if (!key) return;
    const isClosed = folded.has(key);
    if ((event.key === "ArrowLeft" && !isClosed) || (event.key === "ArrowRight" && isClosed)) {
      event.preventDefault();
      if (isClosed) folded.delete(key); else folded.add(key);
      const sel = current.dataset.selection;
      onRedraw();
      [...stage.querySelectorAll("[data-selection]")].find(c => c.dataset.selection === sel)?.focus?.({preventScroll: true});
    }
  }
}

function makeToggleButton(ctx, key, label, className = "gantt-fold") {
  const {ui, stage, folded, onRedraw} = ctx;
  const open = !folded.has(key);
  const toggle = ui.button("", className, () => {
    if (folded.has(key)) folded.delete(key); else folded.add(key);
    onRedraw();
    [...stage.querySelectorAll("[data-group]")].find(b => b.dataset.group === key)?.focus();
  });
  toggle.dataset.group = key;
  toggle.setAttribute("aria-expanded", String(open));
  toggle.setAttribute("aria-label", (open ? uiText("Свернуть ") : uiText("Раскрыть ")) + label);
  toggle.append(ui.node("span", "gantt-disclosure", open ? "▾" : "▸"));
  return toggle;
}

function renderPercentageCell(ctx, tr, value, estimated, context = "", row = null, entryKey = null, planned = false) {
  const {ui, closed, presenting, draftShowMode, onChoose} = ctx;
  const cell = tr.insertCell();
  cell.className = "gantt-percent";
  if (draftShowMode) {
    cell.textContent = planned ? uiText("Запланировано") : "—";
    if (planned) cell.classList.add("is-planned");
    cell.setAttribute("aria-label", cell.textContent);
    return cell;
  }
  const known = progressValue(value) !== null;
  const text = known ? (estimated ? "≈" : "") + progressText(value) : "—";
  const descriptor = known ? (estimated ? uiText("Оценка готовности") : uiText("Готовность")) + " " + progressText(value) : uiText("Готовность не записана");
  cell.title = descriptor + (context ? " · " + context : "");
  if (row && !closed && !presenting && !row.missing) {
    const edit = ui.button(known ? text : uiText("Указать"), "gantt-percent-edit", event =>
      onChoose(row.id, {field: "readiness", trigger: event.currentTarget}, false, entryKey));
    edit.dataset.readinessTask = row.id;
    if (entryKey) edit.dataset.entryKey = entryKey;
    edit.title = cell.title + uiText(" · изменить");
    edit.setAttribute("aria-label", uiText("Изменить готовность · ") + row.title + " · " + descriptor);
    cell.append(edit);
  } else {
    cell.textContent = text;
    cell.setAttribute("aria-label", cell.title);
  }
  return cell;
}

export function renderProgressBand(ui, period, className, left, right, start, end, value, draftShowMode = false) {
  const band = ui.node("span", "gantt-mark " + className);
  band.dataset.layer = "range";
  band.style.left = left * 100 + "%";
  band.style.width = (right - left) * 100 + "%";
  if (draftShowMode) {
    band.classList.add("is-planned");
    return band;
  }
  const filled = visibleFill(start, end, period, value);
  if (filled === null) band.classList.add("is-unknown");
  else {
    const fill = ui.node("span", "gantt-fill");
    fill.style.width = filled + "%";
    band.append(fill);
  }
  return band;
}

function attachDateDrag(ctx, event, grip, lane, row, field) {
  const {ui, period, isBusy, bumpRefreshVersion, setDragging, onUpdateCalendarDay, onChoose} = ctx;
  if (!event.isPrimary || event.button !== 0) return;
  const initialX = event.clientX, width = lane.getBoundingClientRect().width;
  if (!(width > 0) || isBusy() || editorDialogOpen()) return;
  bumpRefreshVersion();
  setDragging(true);
  grip.setPointerCapture(event.pointerId);
  const tip = ui.node("span", "gantt-drag-tip");
  let moved = false, newDate = null;
  function move(e) {
    if (Math.abs(e.clientX - initialX) < 4 && !moved) return;
    moved = true;
    const offset = Math.round((e.clientX - initialX) / width * period.size);
    const proposed = dayOf(row[field]) + offset;
    if (proposed < dayOf("0001-01-01") || proposed > dayOf("9999-12-31")) return;
    newDate = isoDay(proposed);
    tip.textContent = timelineDates[field] + " · " + dateText(newDate);
    lane.append(tip);
  }
  function finish(e) {
    setDragging(false);
    grip.removeEventListener("pointermove", move);
    grip.removeEventListener("pointerup", finish);
    grip.removeEventListener("pointercancel", finish);
    tip.remove();
    onUpdateCalendarDay();
    if (e.type === "pointerup") onChoose(row.id, moved && newDate ? {field, value: newDate} : undefined);
  }
  grip.addEventListener("pointermove", move);
  grip.addEventListener("pointerup", finish);
  grip.addEventListener("pointercancel", finish);
}

function renderGroupRow(ctx, body, {key, label, depth, kind = "", meta = "", span = null, expandable = true, value, estimated, selection = key, exclusion = null, basis = ""}) {
  const {ui, plan, rootKey, mode, period, today, cursorLabel, cursorVisible, onActivateRow, onChoose} = ctx;
  const {node, button} = ui;
  const goal = ctx.overview && kind === "objective";
  const owner = (kind === "objective" || kind === "result") && outcomeOwner(plan, selection);
  const tr = (goal && ctx.banner ? ctx.banner.createTBody() : body).insertRow();
  tr.className = kind === "result" ? "gantt-group gantt-result" : "gantt-group gantt-section";
  if (kind === "objective") tr.classList.add("gantt-objective");
  if (selection === rootKey) tr.classList.add("gantt-root");
  const fold = node("div", "gantt-fold gantt-group-controls");
  fold.style.setProperty("--depth", selection === rootKey ? 0 : Math.min(depth + 1, 6));
  if (expandable) fold.append(makeToggleButton(ctx, key, label, "gantt-group-toggle"));
  else fold.append(node("span", "gantt-fold-space"));
  const pick = button("", "gantt-group-select", event => onActivateRow(event, selection));
  pick.dataset.selection = selection;
  if (kind === "result" && mode === "chart") pick.append(krTypeBadge(ui, owner || {krKind: "deadline"}, owner?.weight, {showLabel: false, showWeight: false}), " ");
  appendGroupLabel(node, pick, kind, label);
  if (selection.startsWith("group/")) exclusion ||= plan.exclusions?.find(item => item.kind === "group" && item.id === selection.slice(6));
  if (exclusion) {
    tr.classList.add("gantt-excluded");
    pick.append(node("span", "gantt-scope-label", planScopeLabel(exclusion)));
  }
  if (meta) pick.append(node("small", "", meta));
  fold.append(pick);
  const title = tr.insertCell();
  title.append(fold);
  tr.addEventListener("click", event => { if (!event.target.closest("button")) onChoose(selection); });
  const metricLane = () => buildTimelineLane(ui, {period, today, cursorLabel, cursorVisible, group: true, projectDue: plan.project?.due});
  if (goal) {
    title.colSpan = 3;
    tr.classList.add("gantt-goal-band");
    const percent = ctx.draftShowMode ? null : goalProgress(node, value, estimated, "gantt-goal-progress");
    if (percent) {
      if (basis) percent.title = readinessLabel(basis);
      pick.title = label + " · " + percent.title + " " + percent.textContent;
      fold.append(percent);
    }
    if (ctx.draftShowMode || (!percent && owner?.planned)) fold.append(node("span", "delivery-neutral", uiText("Запланировано")));
    renderRowMetrics(ctx, selection, body, label, title, metricLane, value);
    return;
  }
  if (mode === "list") {
    if (kind === "result") tr.insertCell().append(krTypeBadge(ui, owner || {krKind: "deadline"}, owner?.weight, {showWeight: false}));
    else title.colSpan = 2;
  }
  const plannedRow = Boolean(
    owner?.planned
    || (kind === "result" && !exclusion && !owner?.outcome?.completed && !owner?.outcome?.confirmedOnTime
      && (ctx.draftShowMode || resolveKrKind(owner) !== "deadline")),
  );
  renderPercentageCell(ctx, tr, value, estimated, basis ? readinessLabel(basis) : "", null, null, plannedRow);
  const commitment = kind === "result" || kind === "objective" ? outcomeOwner(plan, selection)?.outcome : null;
  const result = kind === "result" ? commitment : null;
  // Only an explicit pair of plan dates overrides the work span. Never infer
  // the start from the viewport, a completion date, or a quarter boundary.
  const planned = result && dayOf(result.start) !== null && dayOf(result.due) !== null;
  if (planned) span = {start:result.start, end:result.due};
  if (mode === "list" && result) {
    renderResultOutcome(ctx, selection, label, tr, value);
    renderRowMetrics(ctx, selection, body, label, title, metricLane, value);
    return;
  }
  const rest = tr.insertCell();
  rest.className = "gantt-cell-track";
  rest.colSpan = mode === "chart" ? 1 : Object.keys(timelineDates).length;
  if (mode === "chart") {
    const lane = metricLane();
    const metricDrawn = kind === "result" && renderMetricGanttTrack(ui, lane, owner, period, {draftShowMode: ctx.draftShowMode, months: ctx.planMonths || []});
    if (metricDrawn) {
      if (!ctx.draftShowMode && !ctx.closed && !ctx.presenting && typeof ctx.onMeasureKr === "function") {
        lane.addEventListener("click", e => { e.stopPropagation(); ctx.onMeasureKr(owner, lane); });
      }
    } else if (span) {
      const start = Math.max(period.start, dayOf(span.start)), end = Math.min(period.start + period.size, dayOf(span.end) + 1);
      lane.title = (planned ? "" : uiText("Диапазон известных дат работ · ")) + dateRangeText(span.start, span.end);
      if (end > start) {
        const band = renderProgressBand(ui, period, "gantt-tree-span", (start - period.start) / period.size,
          (end - period.start) / period.size, span.start, span.end, value, ctx.draftShowMode);
        if (planned) {
          band.classList.add("gantt-range", "gantt-result-range");
          band.classList.toggle("cut-start", dayOf(span.start) < period.start);
          band.classList.toggle("cut-end", dayOf(span.end) >= period.start + period.size);
        }
        lane.append(band);
      }
    } else if (!result && (kind === "objective" || kind === "result") &&
        !commitment?.due && !commitment?.dueQuarter && !commitment?.completed) {
      const note = node("span", "gantt-mark gantt-undated", uiText("Без дат"));
      note.dataset.layer = "notes";
      lane.append(note);
    }
    if (result) renderResultOutcome(ctx, selection, label, lane, value, metricDrawn ? title : null);
    rest.append(lane);
  } else if (span) {
    rest.textContent = dateRangeText(span.start, span.end);
    rest.title = uiText("Диапазон известных дат работ");
  }
  if (kind === "result" || kind === "objective") renderRowMetrics(ctx, selection, body, label, title, metricLane, value);
}

function renderTaskRow(ctx, body, row, entry) {
  const {ui, plan, mode, grouping, closed, presenting, period, today, statusDay, cursorLabel, cursorVisible, onActivateRow, onChoose} = ctx;
  const {node, button} = ui;
  const tr = body.insertRow();
  const exclusion = entry?.exclusion || row.exclusion;
  const occurrence = entry?.key || null;
  if (entry?.resultId) tr.classList.add("gantt-result-task");
  if (exclusion) tr.classList.add("gantt-excluded");
  const title = tr.insertCell(); title.className = "gantt-row-name";
  title.style.setProperty("--depth", Math.min((entry?.level ?? (grouping === "none" ? 0 : 1)) + 1, 6));
  const laneOpts = {period, today, cursorLabel, cursorVisible, group: false, projectDue: plan.project?.due};
  if (row.missing && !closed) {
    if (mode === "list") title.colSpan = 2;
    title.append(node("span", "gantt-missing", uiText("Карточка недоступна")));
    renderPercentageCell(ctx, tr, null);
    const cell = tr.insertCell();
    if (mode === "chart") { cell.className = "gantt-cell-track"; cell.append(buildTimelineLane(ui, laneOpts)); }
    else cell.colSpan = Object.keys(timelineDates).length;
    return;
  }
  if (entry) {
    if (entry.expandable) title.append(makeToggleButton(ctx, entry.key, row.title, "gantt-tree-toggle"));
    if (entry.reference) {
      if (mode === "list") title.colSpan = 2;
      const ref = button("↗ " + (row.title || row.id), "gantt-tree-reference", event => onActivateRow(event, row.id, occurrence));
      const context = entry.contextOnly ? uiText("Родительская работа") : uiText("Общая работа");
      ref.title = context + uiText(" · открыть карточку");
      title.append(ref);
      if (exclusion) title.append(node("span", "gantt-scope-label", planScopeLabel(exclusion)));
      renderPercentageCell(ctx, tr, row.readiness?.value, row.readiness?.kind === "estimate", "", row, occurrence, row.planned);
      const cell = tr.insertCell();
      if (mode === "chart") {
        cell.className = "gantt-cell-track";
        const lane = buildTimelineLane(ui, laneOpts), note = node("span", "gantt-mark gantt-undated", context);
        note.dataset.layer = "notes";
        lane.append(note); cell.append(lane);
      } else {
        cell.colSpan = Object.keys(timelineDates).length;
        cell.append(node("small", "gantt-context", context));
      }
      return;
    }
  }
  if (mode === "list") title.colSpan = 2;
  tr.dataset.task = row.id;
  const task = button("", "gantt-task", event => onActivateRow(event, row.id, occurrence));
  const name = row.title || row.id;
  const parts = ctx.overview && name.match(/^(\d+(?:\.\d+)+)\s*·\s*(.+)$/u);
  const caption = node("span", "gantt-task-title", parts ? parts[2] : name);
  if (parts) {
    caption.prepend(node("span", "gantt-work-number", parts[1] + " "));
    task.setAttribute("aria-label", name);
  }
  task.append(caption);
  if (exclusion) task.append(node("span", "gantt-scope-label", planScopeLabel(exclusion)));
  task.dataset.selection = row.id;
  if (entry?.resultId && entry.linkedToResult === false) task.title = uiText("Подработа в этой ветви. Её готовность не входит в расчёт КР.");
  if (row.missing) task.append(node("small", "gantt-missing", uiText("Карточка была недоступна")));
  if (row.kind === "milestone") {
    tr.classList.add("gantt-milestone");
    task.prepend(node("span", "gantt-milestone-label", uiText("Веха")));
  }
  title.append(task);
  appendWorkCount(ctx, title, row, occurrence);
  const dueText = taskDueText(row, statusDay);
  if (dueText && row.kind !== "milestone" && (!exclusion || row.previousDue)) {
    const dates = node("small", "gantt-task-dates", dueText);
    if (!presenting && row.dueReason) dates.title = row.dueReason;
    title.append(dates);
  }
  const measured = row.readiness?.value;
  if (measured == null && !row.completed && !row.missing && dayOf(row.start) !== null && statusDay != null && dayOf(row.start) > statusDay) {
    title.append(node("span", "delivery-neutral", uiText("Запланировано")));
  }
  const state = scheduleState(row, statusDay);
  if (state.kind && !exclusion) tr.classList.add("has-" + state.kind);
  const progress = renderPercentageCell(ctx, tr, measured, row.readiness?.kind === "estimate", exclusion ? planScopeLabel(exclusion) : state.text, row, occurrence, row.planned);
  if (mode === "list") {
    for (const field of Object.keys(timelineDates)) tr.insertCell().textContent = row[field] ? dateText(row[field]) : "—";
  } else {
    const lane = buildTimelineLane(ui, laneOpts);
    const schedule = Object.entries(timelineDates).filter(([field]) => row[field]).map(([field, label]) => label + " " + dateText(row[field])).join(" · ");
    task.setAttribute("aria-label", (row.kind === "milestone" ? uiText("Веха. ") : "") + (row.title || row.id) + ". " + progress.title + ". " + (schedule || uiText("Без дат")));
    lane.title = [progress.title, schedule || uiText("Без дат")].join(" · ");
    appendScheduleMarks(ui, lane, row, period, measured, {
      standaloneStartLayer: "start", draftShowMode: ctx.draftShowMode,
      onDrag: closed || presenting ? null : (event, grip, kind) => attachDateDrag(ctx, event, grip, lane, row, kind),
    });
    const cell = tr.insertCell();
    cell.className = "gantt-cell-track";
    cell.append(lane);
  }
  tr.addEventListener("click", event => { if (!event.target.closest("button,.gantt-grip")) onChoose(row.id, null, false, occurrence); });
}

export function appendScheduleMarks(ui, lane, row, period, value, {standaloneStartLayer = "range", draftShowMode = false, onDrag = null} = {}) {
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
      ? renderProgressBand(ui, period, "gantt-range", mark.at, mark.end, row.start, intervalEnd(row), value, draftShowMode)
      : node("span", "gantt-mark gantt-" + mark.kind, signs[mark.kind]);
    symbol.dataset.layer = soleStart ? standaloneStartLayer : signs[mark.kind] ? "notes" : mark.kind;
    if (mark.at !== undefined) symbol.style.left = mark.at * 100 + "%";
    if (timelineDates[mark.kind]) symbol.title = timelineDates[mark.kind] + " · " + dateText(row[mark.kind]);
    if (mark.kind === "range") {
      symbol.classList.toggle("cut-start", mark.before);
      symbol.classList.toggle("cut-end", mark.after);
    }
    lane.append(symbol);
    if (onDrag && (mark.kind === "due" || mark.kind === "forecast")) {
      const grip = node("span", "gantt-grip grip-" + mark.kind);
      grip.dataset.layer = mark.kind;
      grip.title = symbol.title + uiText(" · перетащить");
      grip.style.left = symbol.style.left;
      grip.addEventListener("pointerdown", event => onDrag(event, grip, mark.kind));
      lane.append(grip);
    }
  }
}

export function renderGanttBoard(ctx) {
  const {ui, plan, projectView, mode, grouping, scope, folded, rootKey, period, today, hasStatusDay, cursorLabel, sizing, setFitTickLabels} = ctx;
  const {node} = ui;
  const board = node("div", period.zoom ? "gantt-board" : "gantt-board gantt-fit");
  board.tabIndex = 0;
  board.setAttribute("role", "region");
  board.setAttribute("aria-label", projectView ? uiText("Работы проекта") : uiText("Задачи плана"));
  const table = node("table", mode === "chart" ? "gantt-grid" : "gantt-list-grid");
  table.append(node("caption", "okr-sr", uiText("Готовность работ и календарные даты. Оценочные значения отмечены знаком приблизительного равенства.")));
  const head = table.createTHead().insertRow();
  const th = (title, cls = "") => { const cell = node("th", cls, title); cell.scope = "col"; return cell; };
  const overview = ctx.okrLayout && mode === "chart" && grouping === "tree" && scope !== "unlinked";
  const monthsOnly = overview && period.zoom === "quarter";
  if (overview) table.classList.add("gantt-okr-grid");
  if (monthsOnly) table.classList.add("gantt-quarter-grid");
  const workHead = th(overview ? uiText("КР и инициативы") : uiText("Работа"));
  if (mode === "chart") attachColResizer(ctx, workHead, table);
  head.append(workHead);
  if (mode === "list") head.append(th(uiText("Тип")));
  head.append(th(uiText("Готовность"), "gantt-percent"));
  const statusDay = hasStatusDay ? today : null;
  const todayOnScale = statusDay === null ? -1 : (today - period.start + 0.5) / period.size;
  const cursorVisible = todayOnScale >= 0 && todayOnScale < 1;
  if (mode === "chart") {
    const axis = th("", "gantt-axis");
    const fitAxis = renderTimeAxisHeader(ui, {
      axis, table, period, today, cursorLabel, cursorVisible, projectView, project: plan.project, monthsOnly,
    });
    setFitTickLabels(fitAxis);
    head.append(axis);
  } else {
    setFitTickLabels(() => {});
    head.append(...Object.values(timelineDates).map(title => th(title)));
  }
  const body = table.createTBody();
  board.addEventListener("keydown", event => handleBoardKeydown(ctx, board, event));
  const initiatives = initiativeIndex(plan);
  const rowCtx = {...ctx, statusDay, cursorVisible, initiatives, overview, banner: null};
  let scopeRows = (ctx.scopeRows || plan.items).filter(row => !initiatives.hidden.has(row.id));
  if (!overview) renderGroupRow(rowCtx, body, {
    key: rootKey, label: plan.title, depth: 0,
    span: recordedSpan(plan.items), expandable: !!plan.items.length || !!plan.tree?.length,
    value: plan.progress?.value, estimated: plan.progress?.hasEstimates,
  });
  if (grouping === "tree") {
    const entries = chartRows(plan, scope, folded, initiatives);
    const all = chartRows(plan, scope, new Set(), initiatives);
    const spans = branchDates(treeRows(plan, scope, new Set()), Object.keys(timelineDates));
    scopeRows = [...new Map(all.filter(e => e.row && !e.contextOnly).map(e => [e.id, e.row])).values()];
    if (overview && entries[0]?.kind === "objective" && !entries.slice(1).some(e => e.kind === "objective" || e.kind === "outside")) {
      rowCtx.banner = node("table", "gantt-objective-strip");
    }
    for (const entry of !overview && folded.has(rootKey) ? [] : entries) {
      if (entry.row) renderTaskRow(rowCtx, body, entry.row, entry);
      else renderGroupRow(rowCtx, body, {
        key: entry.key, label: entry.kind === "outside" ? uiText("Другие работы плана") : entry.title,
        depth: entry.level, kind: entry.kind, basis:entry.readinessBasis,
        span: spans.get(entry.key), expandable: entry.expandable, value: entry.readiness, estimated: entry.hasEstimates,
        selection: entry.kind === "outside" ? "group/outside" : entry.key, exclusion: entry.exclusion,
      });
    }
  } else {
    const groups = new Map();
    for (const row of scopeRows) {
      const key = grouping === "none" ? "" : row[grouping] || "";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(row);
    }
    for (const [key, rows] of folded.has(rootKey) ? [] : groups) {
      if (grouping !== "none") {
        const groupId = grouping + "/" + key;
        const label = rows[0][grouping + "Title"] || (grouping === "project" ? uiText("Без проекта") : uiText("Без направления"));
        renderGroupRow(rowCtx, body, {
          key: groupId, label, depth: 0, meta: String(rows.length),
          span: recordedSpan(rows), expandable: true, value: null, estimated: false, selection: "group/" + groupId,
        });
        if (folded.has(groupId)) continue;
      }
      for (const row of rows) renderTaskRow(rowCtx, body, row);
    }
  }
  sizing.disconnect();
  if (mode === "chart") {
    const sheet = node("div", "gantt-chart-sheet");
    if (rowCtx.banner) sheet.append(rowCtx.banner);
    sheet.append(table); board.append(sheet);
    sizing.observe(sheet);
  } else board.append(table);
  const rowCount = body.rows?.length ?? body.children.length;
  if (ctx.krKind && !rowCount) {
    const empty = node("div", "delivery-empty-filter");
    empty.append(node("p", "empty-state gantt-empty", uiText("Нет ключевых результатов выбранного типа.")));
    if (ctx.onResetKrKind) empty.append(ui.button(uiText("Сбросить фильтр"), "button button-secondary", ctx.onResetKrKind));
    board.append(empty);
  } else if (!scopeRows.length) board.append(node("p", "empty-state gantt-empty", scope ? uiText("В выбранной группе пока нет работ.") : projectView ? uiText("В проекте пока нет работ.") : uiText("В этом плане пока нет задач.")));
  return {board, body, scopeRows, statusDay, cursorVisible};
}
