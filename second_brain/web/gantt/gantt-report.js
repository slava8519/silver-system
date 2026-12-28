import {uiText} from "../shared/i18n.js";
import {formatUtcDate, formatLocalDateTime} from "../shared/date-format.js";
import {editorDialogOpen, rememberFocus, restoreFocus} from "../shared/editor-dialog.js";
import {krKindFilter, modeSwitch, planModes} from "./gantt-layers.js";
import {announceStatus, createShareControls, syncPresentationButton} from "./gantt-present.js";
import {openOutcome} from "./gantt-outcome-form.js";
import {reportContent, reportMonth} from "./gantt-report-content.js";
import {draftModeBadge, draftToggleControl, isDraftShowMode, planQuarter, readDraftParam} from "./draft-mode.js";

function reportHash(ctx, mode = "report") {
  const params = new URLSearchParams(ctx.query);
  for (const key of ["tab", "asOf", "snapshot", "present", "okr", "draft", "krKind", "order"]) params.delete(key);
  if (mode !== "chart") params.set("tab", mode);
  if (!ctx.data.snapshotId) params.set("asOf", ctx.data.asOf);
  else if (mode === "report") params.set("snapshot", ctx.data.snapshotId);
  params.delete("metricMonth");
  params.delete("legacy");
  if (ctx.data.metricMonth && (!ctx.data.snapshotId || mode !== "report")) params.set("metricMonth", ctx.data.metricMonth);
  if (ctx.legacy && !ctx.data.snapshotId) params.set("legacy", "1");
  if (ctx.scope) params.set("okr", ctx.scope);
  if (ctx.krKind) params.set("krKind", ctx.krKind);
  if (ctx.orderMode === "due") params.set("order", "due");
  if (ctx.draftParam === "1" || ctx.draftParam === "0") params.set("draft", ctx.draftParam);
  if (ctx.presenting) params.set("present", "1");
  return "#plan/" + encodeURIComponent(ctx.id) + (params.size ? "?" + params : "");
}

function picker(ui, label) {
  const select = ui.node("select");
  select.setAttribute("aria-label", label);
  return select;
}

function reportFilters(ctx, tools, options) {
  const {ui, data} = ctx;
  const {option, node} = ui;
  const scope = picker(ui, uiText("Цель или КР в отчёте"));
  scope.className = "gantt-okr-filter";
  scope.append(option("", uiText("Все цели и КР")));
  const choices = new Set();
  for (const goal of data.objectives) {
    if (goal.id === "outside") continue;
    scope.append(option(goal.id, goal.title));
    choices.add(goal.id);
    for (const result of goal.results) {
      scope.append(option(result.id, " " + result.title));
      choices.add(result.id);
    }
  }
  // An excluded or removed result must not silently expand a shared report
  // to every objective. The user can explicitly clear the filter instead.
  const unavailable = ctx.scope && !choices.has(ctx.scope);
  if (unavailable) {
    const move = data.decisions?.find(row => row.resultId === ctx.scope) ||
      data.transfers?.find(row => row.ownerKey?.split("/")[1] === ctx.scope);
    scope.append(option(ctx.scope, move?.title || uiText("Нет данных по выбранной цели или КР")));
  }
  scope.value = ctx.scope;
  scope.title = scope.selectedOptions?.[0]?.textContent || scope.getAttribute("aria-label");
  scope.addEventListener("change", () => {
    ctx.scope = scope.value;
    ctx.query.delete("task");
    ctx.query.delete("row");
    draw(ctx);
    ctx.view.querySelector(".gantt-okr-filter")?.focus({preventScroll:true});
  });
  if (choices.size > 1 || ctx.scope) tools.append(scope);
  if (data.objectives?.length) {
    tools.append(krKindFilter(ui, ctx.krKind, select => {
      ctx.krKind = select.value;
      draw(ctx);
      ctx.view.querySelector('[data-control="kr-kind"]')?.focus({preventScroll:true});
    }));
  }

  const asOf = node("input", "period-date");
  asOf.type = "date";
  asOf.setAttribute("aria-label", uiText("Дата отчёта"));
  asOf.title = uiText("Дата отчёта");
  asOf.value = data.asOf;
  asOf.disabled = data.readOnly || Boolean(data.snapshotId);
  asOf.addEventListener("change", () => {
    if (asOf.value && asOf.validity.valid) read(ctx, asOf.value);
    else asOf.value = data.asOf;
  });
  if (data.formatVersion === 2 && !data.snapshotId) {
    const month = picker(ui, uiText("Месяц замера"));
    month.className = "metric-window";
    month.title = uiText("Месяц замера");
    month.append(option("", uiText("По дате отчёта (авто)")));
    for (const m of data.months || []) month.append(option(m, reportMonth(m)));
    month.value = data.metricMonth && (data.months || []).includes(data.metricMonth) ? data.metricMonth : "";
    month.disabled = data.readOnly;
    month.addEventListener("change", () => read(ctx, data.asOf, "", false, ctx.editing, month.value));
    const label = node("label", "metric-filter", uiText("Замеры"));
    label.append(month);
    tools.append(label);
    if (data.objectives?.some(o => o.results?.length > 1)) {
      const orderSel = picker(ui, uiText("Сортировка КР"));
      orderSel.className = "period-date gantt-order-mode";
      orderSel.append(option("plan", uiText("Порядок плана")), option("due", uiText("По сроку (due)")));
      orderSel.value = ctx.orderMode || "plan";
      orderSel.addEventListener("change", () => { ctx.orderMode = orderSel.value; draw(ctx); });
      options.append(orderSel);
    }
  }
  tools.append(asOf);
  if (!data.snapshots?.length && !data.hasLegacyEdits && !ctx.legacy && !data.snapshotId) return !unavailable;
  const snapshots = picker(ui, uiText("Снимки отчёта"));
  snapshots.className = "period-snapshots";
  snapshots.append(option("", uiText("Текущий отчёт")));
  if (data.hasLegacyEdits || ctx.legacy) snapshots.append(option("legacy", uiText("Прежние ячейки отчёта")));
  for (const item of data.snapshots || []) {
    const when = formatUtcDate(item.asOf) + " · " + formatLocalDateTime(item.createdAt);
    snapshots.append(option(item.id, uiText("Снимок на ") + when));
  }
  snapshots.value = data.snapshotId || (ctx.legacy ? "legacy" : "");
  snapshots.addEventListener("change", () => {
    const legacy = snapshots.value === "legacy";
    const snapshot = legacy ? "" : snapshots.value;
    read(ctx, snapshot ? "" : data.asOf, snapshot, false, false, null, legacy);
  });
  snapshots.title = snapshots.selectedOptions?.[0]?.textContent || snapshots.getAttribute("aria-label");
  options.append(snapshots);
  return !unavailable;
}

function readOptions(data, legacy) {
  return legacy ? {legacy:1} : data.metricMonth ? {metricMonth:data.metricMonth} : {};
}

async function edit(ctx, changes, fragments = false) {
  const {data, ui} = ctx;
  const saved = await ui.api("plan/report/edit", {
    id: ctx.id, asOf: data.asOf, revision: data.revision, ...readOptions(data, ctx.legacy),
    [fragments ? "fragments" : "cells"]: changes,
  });
  return () => {
    if (!ctx.view.isConnected) return;
    ctx.data = saved;
    draw(ctx, true);
    const focus = [...ctx.view.querySelectorAll(".period-edit")].find(b =>
      fragments ? b.dataset.fragment === changes[0].field && b.dataset.goal === changes[0].objectiveId :
        b.dataset.month === changes[0].month && b.dataset.result === changes[0].resultId);
    focus?.focus({preventScroll:true});
    announceStatus(ctx.live, fragments ? uiText("Текст отчёта обновлён.") : uiText("Ячейка сохранена."));
  };
}

function reportTools(ctx) {
  const {ui, data} = ctx;
  const controls = ui.node("div", "gantt-toolbar period-tools");
  const main = ui.node("div", "gantt-toolbar-main");
  const options = ui.node("div", "period-options");
  const available = reportFilters(ctx, main, options);
  controls.append(main, options);
  if (available && !data.readOnly && !data.snapshotId) {
    const actions = ui.node("div", "period-actions");
    const toggle = ui.button(ctx.editing ? uiText("Готово") : uiText("Редактировать"), "gantt-tool", () => {
      ctx.editing = !ctx.editing;
      draw(ctx, true);
      ctx.view.querySelector('[data-control="edit-cells"]')?.focus({preventScroll:true});
    });
    toggle.dataset.control = "edit-cells";
    toggle.setAttribute("aria-pressed", String(ctx.editing));
    const save = ui.button(uiText("Сохранить снимок"), "gantt-tool gantt-tool-accent", () => read(ctx, data.asOf, "", true));
    if (ctx.draftShowMode) {
      save.disabled = true;
      save.title = uiText("Выйдите из режима драфта, чтобы сохранить снимок факта");
    } else {
      save.title = uiText("Сохранить весь отчёт за квартал отдельным снимком");
    }
    actions.append(toggle, save);
    controls.append(actions);
  }
  return controls;
}

async function editOutcome(ctx, key, trigger) {
  if (ctx.busy || (!ctx.editing && ctx.data.formatVersion !== 2) || ctx.data.readOnly || ctx.data.snapshotId || ctx.presenting || editorDialogOpen()) return;
  const {ui, data, feedback} = ctx;
  const previousFocus = rememberFocus(ctx.view);
  trigger.disabled = true;
  try {
    const plan = await ui.api("plan?id=" + encodeURIComponent(ctx.id));
    if (!trigger.isConnected || ctx.data !== data || ctx.busy || editorDialogOpen()) return;
    if (plan.revision !== data.planRevision) {
      feedback.replaceChildren(ui.notice(uiText("План изменился. Обновите отчёт.")),
        ui.button(uiText("Перечитать данные"), "text-link", () => read(ctx, data.asOf)));
      feedback.scrollIntoView?.({block: "nearest"});
      trigger.disabled = false;
      restoreFocus(feedback.querySelector("button"), {fallback: feedback, container: ctx.view});
      return;
    }
    openOutcome(ui, plan, key, trigger, async message => {
      if (!ctx.view.isConnected) return;
      const latest = data.formatVersion === 2 && data.readinessAsOf > data.asOf ? data.readinessAsOf : data.asOf;
      await read(ctx, latest, "", false, ctx.editing, data.metricMonth);
      announceStatus(ctx.live, message);
    });
  } catch (error) {
    feedback.replaceChildren(ui.notice(error.message));
    feedback.scrollIntoView?.({block: "nearest"});
    trigger.disabled = false;
    restoreFocus(previousFocus || trigger, {fallback: feedback, container: ctx.view});
  } finally { trigger.disabled = false; }
}

function draw(ctx, keepScroll = false) {
  const {ui, data, view, header, feedback, live, shareManual, share} = ctx;
  const scroll = keepScroll ? view.querySelector(".period-body")?.scrollTop : 0;
  ctx.heading.textContent = data.title;
  ctx.stamp.textContent = uiText("На дату ") + formatUtcDate(data.asOf, "long");
  ctx.stamp.setAttribute("datetime", data.asOf);
  const qSearch = new URLSearchParams();
  if (ctx.draftParam === "1" || ctx.draftParam === "0") qSearch.set("draft", ctx.draftParam);
  ctx.draftShowMode = isDraftShowMode(data, qSearch);
  const quarter = planQuarter(data);
  const preQuarter = Boolean(quarter && data.asOf < new Date(quarter.start * 86400000).toISOString().slice(0, 10));
  const draftBtn = draftToggleControl({
    ui, data, draftShowMode: ctx.draftShowMode,
    onToggle: next => { ctx.draftParam = next ? "1" : "0"; draw(ctx, true); },
  });
  ctx.headActions.replaceChildren();
  if (!data.snapshotId) {
    ctx.headActions.append(ui.button(uiText("Обновить"), "gantt-tool period-refresh",
      () => read(ctx, data.asOf, "", false, false, data.metricMonth)));
  }
  if (draftBtn) ctx.headActions.append(draftBtn);
  ctx.headActions.append(share.copyLinkButton, share.printButton, share.presentButton);
  ctx.draftBadge.hidden = !ctx.draftShowMode;
  if (ctx.draftShowMode) {
    ctx.draftBadge.textContent = ctx.presenting && data.status === "draft"
      ? uiText("Черновик") : uiText("Драфт плана · без текущих %");
  }
  share.clearShareManual();
  syncPresentationButton(ui, {view, presentButton:share.presentButton, presenting:ctx.presenting});
  const tools = reportTools(ctx);
  const body = reportContent(ui, data, ctx.scope, ctx.editing && !ctx.presenting, cells => edit(ctx, cells), {
    onOutcome:(key, trigger) => editOutcome(ctx, key, trigger),
    onReload:() => read(ctx, data.asOf, "", false, ctx.editing, data.metricMonth),
    onFragments:changes => edit(ctx, changes, true), presenting:ctx.presenting,
    expanded: ctx.expanded, tools: tools.querySelector(".period-options"),
    draftShowMode: ctx.draftShowMode, draftParam: ctx.draftParam, preQuarter,
    krKind: ctx.krKind, orderMode: ctx.orderMode,
    onResetKrKind: () => { ctx.krKind = ""; draw(ctx); },
  });
  ctx.readinessStamp.hidden = ctx.draftShowMode || !data.readinessAsOf || data.readinessAsOf === data.asOf ||
    !body.querySelector(".period-progress");
  if (!ctx.readinessStamp.hidden) {
    ctx.readinessStamp.textContent = uiText("Готовность на ") + formatUtcDate(data.readinessAsOf, "long");
    ctx.readinessStamp.setAttribute("datetime", data.readinessAsOf);
  }
  view.replaceChildren(header, tools, feedback, shareManual, body, live);
  body.scrollTop = scroll || 0;
  history.replaceState(history.state, "", reportHash(ctx));
}

async function read(ctx, asOf = "", snapshot = "", save = false, keepEdit = false, metricMonth = null, legacy = ctx.legacy) {
  if (ctx.busy) return;
  const {ui, id, view, feedback} = ctx;
  const previousFocus = rememberFocus(view);
  const focusControl = /** @type {HTMLElement | null} */ (previousFocus)?.dataset?.control;
  const isMetricWindow = previousFocus?.classList?.contains("metric-window");
  const isPeriodDate = previousFocus?.classList?.contains("period-date") && !isMetricWindow;
  const isSnapshots = previousFocus?.classList?.contains("period-snapshots");
  let hadError = false;
  ctx.busy = true;
  view.setAttribute("aria-busy", "true");
  for (const target of view.querySelectorAll(".gantt-toolbar,.gantt-intro,.period-body")) target.inert = true;
  feedback.textContent = save ? uiText("Сохраняем снимок…") : uiText("Готовим отчёт…");
  try {
    const params = new URLSearchParams({id});
    if (snapshot) params.set("snapshotId", snapshot);
    else {
      if (asOf) params.set("asOf", asOf);
      if (legacy) params.set("legacy", "1");
      else if (metricMonth) params.set("metricMonth", metricMonth);
    }
    const result = save
      ? await ui.api("plan/report/save", {id, asOf, revision:ctx.data.revision, ...readOptions(ctx.data, legacy)})
      : await ui.api("plan/report?" + params);
    if (!view.isConnected) return;
    ctx.data = result;
    ctx.legacy = !!legacy && !snapshot;
    ctx.editing = keepEdit && !result.readOnly;
    feedback.textContent = "";
    draw(ctx, keepEdit);
    if (save) announceStatus(ctx.live, uiText("Снимок отчёта сохранён."));
  } catch (error) {
    if (!view.isConnected) return;
    if (ctx.data) draw(ctx, true);
    feedback.replaceChildren(ui.notice(error.message), ui.button(uiText("Открыть текущий отчёт"), "gantt-tool", () => read(ctx)));
    feedback.scrollIntoView?.({block: "nearest"});
    hadError = true;
  } finally {
    view.removeAttribute("aria-busy");
    ctx.busy = false;
    for (const target of view.querySelectorAll(".gantt-toolbar,.gantt-intro,.period-body")) target.inert = false;
    if (view.isConnected) {
      if (hadError) {
        restoreFocus(feedback.querySelector("button"), {fallback: feedback, container: view, afterFrame: true});
      } else if (previousFocus) {
        const replacement = focusControl ? view.querySelector('[data-control="' + focusControl + '"]')
          : isMetricWindow ? view.querySelector(".metric-window")
          : isPeriodDate ? view.querySelector(".period-date:not(.metric-window)")
          : isSnapshots ? view.querySelector(".period-snapshots")
          : null;
        restoreFocus(previousFocus, {fallback: replacement || view.querySelector(".period-body"), container: view, afterFrame: true});
      }
    }
  }
}

export async function openPlanReport(ui, view, id, query, setDispose) {
  const {node} = ui;
  const life = new AbortController();
  const header = node("header", "gantt-intro");
  const heading = node("h1", "work-title");
  const stamp = node("time", "period-stamp");
  const readinessStamp = node("time", "period-stamp period-readiness-date");
  const feedback = node("div", "gantt-status");
  const live = node("div", "sr-only");
  const shareManual = node("div", "copy-box-manual gantt-share-manual");
  live.setAttribute("role", "status");
  feedback.setAttribute("role", "status");
  feedback.setAttribute("aria-live", "polite");
  feedback.tabIndex = -1;
  shareManual.hidden = true;
  const ctx = {
    ui, view, id, query:new URLSearchParams(query), header, heading, stamp, readinessStamp, feedback, live, shareManual, share:null, data:null,
    headActions: null, draftBadge: draftModeBadge(ui),
    editing:false, busy:false, scope:query.get("okr") || "", presenting:query.get("present") === "1", expanded:new Set(),
    draftParam: readDraftParam(query), krKind: query.get("krKind") || "", orderMode: query.get("order") === "due" ? "due" : "plan",
  };
  ctx.draftBadge.hidden = true;
  const toggle = () => {
    if (ctx.busy || !view.isConnected || editorDialogOpen()) return;
    ctx.presenting = !ctx.presenting;
    draw(ctx, true);
    ctx.share.presentButton.focus({preventScroll:true});
  };
  const share = createShareControls(ui, {view, feedback, liveStatus:live, shareManual,
    getShareHash: () => reportHash(ctx), onTogglePresent:toggle});
  ctx.share = share;
  const line = node("div", "gantt-heading");
  const actions = node("div", "gantt-head-actions");
  ctx.headActions = actions;
  const titleLine = node("div", "gantt-title-line");
  const dates = node("div", "period-dates");
  dates.append(stamp, readinessStamp);
  titleLine.append(heading, ctx.draftBadge, dates);
  line.append(titleLine);
  const tabs = planModes(ui, header, line, actions);
  tabs.append(modeSwitch(ui, {
    label: uiText("Представление плана"), selected: "report", report: true,
    onSelect: mode => {
      if (mode !== "report" && !ctx.busy && !editorDialogOpen()) ui.go(reportHash(ctx, mode));
    },
  }));
  header.append(line);
  view.classList.add("gantt-workspace", "gantt-plan-layout", "period-workspace");
  view.append(feedback);
  function cleanup() {
    if (life.signal.aborted) return;
    life.abort();
    document.body.classList.remove("gantt-present");
  }
  setDispose(cleanup);
  window.addEventListener("keydown", event => {
    if (event.key === "Escape" && ctx.presenting && ctx.data && !event.defaultPrevented) toggle();
  }, {signal:life.signal});
  if (typeof MutationObserver === "function" && view.parentNode) {
    const observer = new MutationObserver(() => { if (!view.isConnected) cleanup(); });
    observer.observe(view.parentNode, {childList:true});
    life.signal.addEventListener("abort", () => observer.disconnect(), {once:true});
  }
  await read(ctx, query.get("asOf") || "", query.get("snapshot") || "", false, false, query.get("metricMonth"), query.get("legacy") === "1");
}
