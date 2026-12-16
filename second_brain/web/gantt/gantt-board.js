import {uiText} from "../shared/i18n.js";
import {
  dateRangeText, dateText, dayOf, intervalEnd, isoDay, monthBands, progressText, progressValue,
  scheduleMarks, scheduleState, shortDay, tickAlignments, ticks, timelineDates, visibleFill, windowTitle,
} from "./gantt-axis.js";
import {branchDates, initialFolds, kindPrefix, revealTask, treeRows} from "./gantt-tree.js";
import {recordedSpan} from "./gantt-rows.js";
import {planScopeLabel} from "./gantt-scope.js";
import {attachColResizer} from "./gantt-present.js";
import {editorDialogOpen} from "../shared/editor-dialog.js";

export {initialFolds};

export function revealTaskInTree(plan, scope, folded, rootKey, grouping, id) {
  const row = plan.items.find(item => item.id === id);
  if (!row) return false;
  folded.delete(rootKey);
  if (grouping === "tree") revealTask(treeRows(plan, scope, new Set()), id, folded);
  else folded.delete(grouping + "/" + (row[grouping] || ""));
  return true;
}

export function renderTimeAxisHeader(ui, {
  axis, table, period, today, cursorLabel, cursorVisible,
  projectView = false, project = null, gridLines = true, showCursorStamp = true,
}) {
  const {node} = ui;
  const scaleTicks = ticks(period);
  const months = monthBands(period);
  const title = windowTitle(period);
  const todayOnScale = cursorVisible ? (today - period.start + 0.5) / period.size : -1;
  if (months.length) {
    const band = node("div", "gantt-axis-months");
    axis.title = title;
    axis.setAttribute("aria-label", title);
    for (const [index, month] of months.entries()) {
      const cell = node("span", "gantt-axis-month");
      cell.style.left = month.at * 100 + "%";
      cell.style.width = month.width * 100 + "%";
      cell.title = month.label + " " + month.year;
      const label = node("b", "", month.label);
      if (!index || month.year !== months[index - 1].year || (index === 1 && months[0].width * period.size < 7)) {
        label.append(node("small", "", " " + month.year));
      }
      cell.append(label);
      band.append(cell);
    }
    axis.append(band);
  } else axis.append(node("div", "gantt-axis-title", title));
  if (gridLines) {
    // One shared gradient gives every lane the exact tick positions,
    // including the unequal spacing of calendar months in the annual view.
    const grid = new Map(scaleTicks.map(tick => [tick.at, "var(--gantt-grid-line-color)"]));
    for (const month of months) grid.set(month.at, "var(--gantt-month-line)");
    const stops = [...grid].sort(([a], [b]) => a - b).map(([at, color]) => {
      const left = at * 100 + "%", right = "calc(" + left + " + 1px)";
      return `transparent ${left}, ${color} ${left} ${right}, transparent ${right}`;
    });
    table.style.setProperty("--gantt-grid-lines", "linear-gradient(90deg, " + stops.join(", ") + ")");
  }
  if (projectView && project) {
    const first = dayOf(project.projectStart), last = dayOf(project.due);
    if (first !== null || last !== null) {
      const bounds = node("div", "gantt-project-range");
      bounds.dataset.layer = "project";
      bounds.setAttribute("aria-hidden", "true");
      if (first !== null && last !== null && first <= last) {
        const left = Math.max(first, period.start), right = Math.min(last + 1, period.start + period.size);
        if (right > left) {
          const band = node("i", "gantt-project-band");
          band.style.left = (left - period.start) / period.size * 100 + "%";
          band.style.width = (right - left) / period.size * 100 + "%";
          bounds.append(band);
        }
      }
      for (const [value, label] of [[first, uiText("Начало проекта")], [last, uiText("Срок проекта")]]) {
        if (value === null || value < period.start || value >= period.start + period.size) continue;
        const mark = node("i", "gantt-project-boundary");
        mark.style.left = (value - period.start + 0.5) / period.size * 100 + "%";
        mark.title = label + " · " + dateText(isoDay(value));
        bounds.append(mark);
      }
      axis.append(bounds);
    }
  }
  const scale = node("div", months.length ? "gantt-ticks gantt-week-ticks" : "gantt-ticks");
  let stamp;
  if (cursorVisible && showCursorStamp) {
    stamp = node("time", "gantt-cursor-stamp", cursorLabel + " " + shortDay(today));
    stamp.dateTime = isoDay(today);
    stamp.dataset.layer = "now";
    stamp.style.left = (todayOnScale * 100) + "%";
    stamp.classList.toggle("align-end", todayOnScale > 0.5);
    scale.append(stamp);
  }
  const labels = scaleTicks.map(tick => {
    const mark = node("span");
    mark.style.left = tick.at * 100 + "%";
    const label = node("b", "", tick.label);
    mark.append(label);
    mark.title = dateText(isoDay(tick.day));
    scale.append(mark);
    return label;
  });
  axis.append(scale);
  return function fitTickLabels() {
    const widths = labels.map(label => label.getBoundingClientRect().width);
    const stampRect = stamp && !stamp.hidden && stamp.getBoundingClientRect();
    const offset = scale.getBoundingClientRect().left;
    const occupied = stampRect && [stampRect.left - offset, stampRect.right - offset];
    const sides = tickAlignments(scaleTicks, months, scale.clientWidth, widths, occupied);
    labels.forEach((label, i) => { label.dataset.side = sides[i]; });
  };
}

export function buildTimelineLane(ui, {period, today, cursorLabel, cursorVisible, group = false, projectDue = null}) {
  const {node} = ui;
  const lane = node("div", group ? "gantt-lane gantt-group-lane" : "gantt-lane");
  const deadline = dayOf(projectDue);
  if (deadline !== null && deadline >= period.start && deadline < period.start + period.size) {
    const line = node("span", "gantt-project-deadline");
    line.dataset.layer = "project";
    line.style.left = (deadline - period.start + 0.5) / period.size * 100 + "%";
    line.title = uiText("Срок проекта · ") + dateText(projectDue);
    lane.append(line);
  }
  if (cursorVisible) {
    const line = node("span", "gantt-now");
    line.dataset.layer = "now";
    line.style.left = ((today - period.start + 0.5) / period.size * 100) + "%";
    line.title = cursorLabel + " · " + shortDay(today);
    lane.append(line);
  }
  return lane;
}

function handleBoardKeydown(ctx, body, event) {
  const {stage, folded, onChoose, onRedraw} = ctx;
  const current = event.target.closest("[data-selection]");
  if (!current) return;
  if (event.key === "ArrowUp" || event.key === "ArrowDown") {
    const controls = [...body.querySelectorAll("[data-selection]")];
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

function renderPercentageCell(ctx, tr, value, estimated, context = "", row = null, entryKey = null) {
  const {ui, closed, presenting, onChoose} = ctx;
  const cell = tr.insertCell();
  cell.className = "gantt-percent";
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

export function renderProgressBand(ui, period, className, left, right, start, end, value) {
  const band = ui.node("span", "gantt-mark " + className);
  band.dataset.layer = "range";
  band.style.left = left * 100 + "%";
  band.style.width = (right - left) * 100 + "%";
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

export function appendGroupLabel(node, pick, kind, label) {
  let badge = kind === "objective" ? uiText("Цель") : kind === "result" ? uiText("КР") : "";
  if (badge && !kindPrefix(badge, label)) {
    // Keep an explicit number from a matching title, never infer it from the visible row order.
    pick.title = label;
    label = label.trim().replace(/^(?:цель|objective|кр|ключевой результат|kr|key result)\s*/iu, "");
    const number = label.match(/^№?\s*(\d+(?:\.\d+)*)(?=$|[\s.·:—–-])/u);
    if (number) badge += " " + number[1];
    label = label.slice(number?.[0].length || 0).trimStart().replace(/^(?:[.·:—–]|-\s)\s*/u, "");
  }
  if (badge) pick.append(node("span", "gantt-tree-kind", badge), " ");
  if (label) pick.append(node("span", "gantt-group-label", label));
}

function renderGroupRow(ctx, body, {key, label, depth, kind = "", meta = "", span = null, expandable = true, value, estimated, selection = key, exclusion = null}) {
  const {ui, plan, rootKey, mode, period, today, cursorLabel, cursorVisible, onActivateRow, onChoose} = ctx;
  const {node, button} = ui;
  const tr = body.insertRow();
  tr.className = kind === "result" ? "gantt-group gantt-result" : "gantt-group gantt-section";
  if (kind === "objective") tr.classList.add("gantt-objective");
  if (selection === rootKey) tr.classList.add("gantt-root");
  const fold = node("div", "gantt-fold gantt-group-controls");
  fold.style.setProperty("--depth", selection === rootKey ? 0 : Math.min(depth + 1, 6));
  if (expandable) fold.append(makeToggleButton(ctx, key, label, "gantt-group-toggle"));
  else fold.append(node("span", "gantt-fold-space"));
  const pick = button("", "gantt-group-select", event => onActivateRow(event, selection));
  pick.dataset.selection = selection;
  appendGroupLabel(node, pick, kind, label);
  if (selection.startsWith("group/")) exclusion ||= plan.exclusions?.find(item => item.kind === "group" && item.id === selection.slice(6));
  if (exclusion) {
    tr.classList.add("gantt-excluded");
    pick.append(node("span", "gantt-scope-label", planScopeLabel(exclusion)));
  }
  if (meta) pick.append(node("small", "", meta));
  fold.append(pick);
  tr.insertCell().append(fold);
  tr.addEventListener("click", event => { if (!event.target.closest("button")) onChoose(selection); });
  renderPercentageCell(ctx, tr, value, estimated);
  const rest = tr.insertCell();
  rest.className = "gantt-cell-track";
  rest.colSpan = mode === "chart" ? 1 : Object.keys(timelineDates).length;
  if (mode === "chart") {
    const lane = buildTimelineLane(ui, {period, today, cursorLabel, cursorVisible, group: true, projectDue: plan.project?.due});
    if (span) {
      const start = Math.max(period.start, dayOf(span.start)), end = Math.min(period.start + period.size, dayOf(span.end) + 1);
      lane.title = uiText("Диапазон известных дат работ · ") + dateRangeText(span.start, span.end);
      if (end > start) {
        lane.append(renderProgressBand(ui, period, "gantt-tree-span", (start - period.start) / period.size,
          (end - period.start) / period.size, span.start, span.end, value));
      }
    } else if (kind === "objective" || kind === "result") {
      const note = node("span", "gantt-mark gantt-undated", uiText("Без дат"));
      note.dataset.layer = "notes";
      lane.append(note);
    }
    rest.append(lane);
  } else if (span) {
    rest.textContent = dateRangeText(span.start, span.end);
    rest.title = uiText("Диапазон известных дат работ");
  }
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
      const ref = button("↗ " + (row.title || row.id), "gantt-tree-reference", event => onActivateRow(event, row.id, occurrence));
      const context = entry.contextOnly ? uiText("Родительская работа") : uiText("Общая работа");
      ref.title = context + uiText(" · открыть карточку");
      title.append(ref);
      if (exclusion) title.append(node("span", "gantt-scope-label", planScopeLabel(exclusion)));
      renderPercentageCell(ctx, tr, row.readiness?.value, row.readiness?.kind === "estimate", "", row, occurrence);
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
  tr.dataset.task = row.id;
  const task = button("", "gantt-task", event => onActivateRow(event, row.id, occurrence));
  task.append(node("span", "gantt-task-title", row.title || row.id));
  if (exclusion) task.append(node("span", "gantt-scope-label", planScopeLabel(exclusion)));
  task.dataset.selection = row.id;
  if (entry?.resultId && entry.linkedToResult === false) task.title = uiText("Подработа в этой ветви. Её готовность не входит в расчёт КР.");
  if (row.missing) task.append(node("small", "gantt-missing", uiText("Карточка была недоступна")));
  if (row.kind === "milestone") {
    tr.classList.add("gantt-milestone");
    task.prepend(node("span", "gantt-milestone-label", uiText("Веха")));
  }
  title.append(task);
  const measured = row.readiness?.value;
  const state = scheduleState(row, statusDay);
  if (state.kind && !exclusion) tr.classList.add("has-" + state.kind);
  const progress = renderPercentageCell(ctx, tr, measured, row.readiness?.kind === "estimate", exclusion ? planScopeLabel(exclusion) : state.text, row, occurrence);
  if (mode === "list") {
    for (const field of Object.keys(timelineDates)) tr.insertCell().textContent = row[field] ? dateText(row[field]) : "—";
  } else {
    const lane = buildTimelineLane(ui, laneOpts);
    const schedule = Object.entries(timelineDates).filter(([field]) => row[field]).map(([field, label]) => label + " " + dateText(row[field])).join(" · ");
    task.setAttribute("aria-label", (row.kind === "milestone" ? uiText("Веха. ") : "") + (row.title || row.id) + ". " + progress.title + ". " + (schedule || uiText("Без дат")));
    lane.title = [progress.title, schedule || uiText("Без дат")].join(" · ");
    appendScheduleMarks(ui, lane, row, period, measured, {
      standaloneStartLayer: "start",
      onDrag: closed || presenting ? null : (event, grip, kind) => attachDateDrag(ctx, event, grip, lane, row, kind),
    });
    const cell = tr.insertCell();
    cell.className = "gantt-cell-track";
    cell.append(lane);
  }
  tr.addEventListener("click", event => { if (!event.target.closest("button,.gantt-grip")) onChoose(row.id, null, false, occurrence); });
}

export function appendScheduleMarks(ui, lane, row, period, value, {standaloneStartLayer = "range", onDrag = null} = {}) {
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
  const workHead = th(uiText("Работа"));
  if (mode === "chart") attachColResizer(ctx, workHead, table);
  head.append(workHead, th(uiText("Готовность"), "gantt-percent"));
  const statusDay = hasStatusDay ? today : null;
  const todayOnScale = statusDay === null ? -1 : (today - period.start + 0.5) / period.size;
  const cursorVisible = todayOnScale >= 0 && todayOnScale < 1;
  if (mode === "chart") {
    const axis = th("", "gantt-axis");
    setFitTickLabels(renderTimeAxisHeader(ui, {
      axis, table, period, today, cursorLabel, cursorVisible, projectView, project: plan.project,
    }));
    head.append(axis);
  } else {
    setFitTickLabels(() => {});
    head.append(...Object.values(timelineDates).map(title => th(title)));
  }
  const body = table.createTBody();
  body.addEventListener("keydown", event => handleBoardKeydown(ctx, body, event));
  const rowCtx = {...ctx, statusDay, cursorVisible};
  let scopeRows = ctx.scopeRows;
  renderGroupRow(rowCtx, body, {
    key: rootKey, label: plan.title, depth: 0,
    span: recordedSpan(plan.items), expandable: !!plan.items.length || !!plan.tree?.length,
    value: plan.progress?.value, estimated: plan.progress?.hasEstimates,
  });
  if (grouping === "tree") {
    const entries = treeRows(plan, scope, folded);
    const all = treeRows(plan, scope, new Set());
    const spans = branchDates(all, Object.keys(timelineDates));
    scopeRows = [...new Map(all.filter(e => e.row && !e.contextOnly).map(e => [e.id, e.row])).values()];
    for (const entry of folded.has(rootKey) ? [] : entries) {
      if (entry.row) renderTaskRow(rowCtx, body, entry.row, entry);
      else renderGroupRow(rowCtx, body, {
        key: entry.key, label: entry.kind === "outside" ? uiText("Другие работы плана") : entry.title,
        depth: entry.level, kind: entry.kind,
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
    sheet.append(table); board.append(sheet);
    sizing.observe(sheet);
  } else board.append(table);
  if (!scopeRows.length) board.append(node("p", "empty-state gantt-empty", scope ? uiText("В выбранной группе пока нет работ.") : projectView ? uiText("В проекте пока нет работ.") : uiText("В этом плане пока нет задач.")));
  return {board, body, scopeRows, statusDay, cursorVisible};
}
