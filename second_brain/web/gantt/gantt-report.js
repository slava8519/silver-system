import {uiText} from "../shared/i18n.js";
import {formatUtcDate, formatLocalDateTime} from "../shared/date-format.js";
import {editorDialogOpen, rememberFocus, restoreFocus} from "../shared/editor-dialog.js";
import {modeSwitch} from "./gantt-layers.js";
import {announceStatus, createShareControls, syncPresentationButton} from "./gantt-present.js";
import {openOutcome} from "./gantt-outcome-form.js";
import {reportContent} from "./gantt-report-content.js";

function reportHash(ctx, mode = "report") {
  const params = new URLSearchParams(ctx.query);
  for (const key of ["tab", "asOf", "snapshot", "present", "okr"]) params.delete(key);
  if (mode !== "chart") params.set("tab", mode);
  if (!ctx.data.snapshotId) params.set("asOf", ctx.data.asOf);
  else if (mode === "report") params.set("snapshot", ctx.data.snapshotId);
  if (ctx.scope) params.set("okr", ctx.scope);
  if (ctx.presenting) params.set("present", "1");
  return "#plan/" + encodeURIComponent(ctx.id) + (params.size ? "?" + params : "");
}

function picker(ui, label) {
  const select = ui.node("select");
  select.setAttribute("aria-label", label);
  return select;
}

function reportFilters(ctx, tools) {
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
    const move = data.transfers?.find(row => row.ownerKey?.split("/")[1] === ctx.scope);
    scope.append(option(ctx.scope, move?.title || uiText("Нет данных по выбранной цели или КР")));
  }
  scope.value = ctx.scope;
  scope.addEventListener("change", () => {
    ctx.scope = scope.value;
    ctx.query.delete("task");
    ctx.query.delete("row");
    draw(ctx);
    ctx.view.querySelector(".gantt-okr-filter")?.focus({preventScroll:true});
  });
  if (choices.size > 1 || ctx.scope) tools.append(scope);

  const asOf = node("input", "period-date");
  asOf.type = "date";
  asOf.setAttribute("aria-label", uiText("Дата отчёта"));
  asOf.value = data.asOf;
  asOf.disabled = data.readOnly || Boolean(data.snapshotId);
  asOf.addEventListener("change", () => {
    if (asOf.value && asOf.validity.valid) read(ctx, asOf.value);
    else asOf.value = data.asOf;
  });
  tools.append(asOf);
  if (!data.snapshots?.length) return !unavailable;
  const snapshots = picker(ui, uiText("Снимки отчёта"));
  snapshots.className = "period-snapshots";
  snapshots.append(option("", uiText("Текущий отчёт")));
  for (const item of data.snapshots) {
    const when = formatUtcDate(item.asOf) + " · " + formatLocalDateTime(item.createdAt);
    snapshots.append(option(item.id, uiText("Снимок на ") + when));
  }
  snapshots.value = data.snapshotId || "";
  snapshots.addEventListener("change", () => read(ctx, "", snapshots.value));
  tools.append(snapshots);
  return !unavailable;
}

async function edit(ctx, changes) {
  const {data, ui} = ctx;
  const saved = await ui.api("plan/report/edit", {
    id: ctx.id, asOf: data.asOf, revision: data.revision, cells: changes,
  });
  return () => {
    if (!ctx.view.isConnected) return;
    ctx.data = saved;
    draw(ctx, true);
    const focus = [...ctx.view.querySelectorAll(".period-edit")].find(b =>
      b.dataset.month === changes[0].month && b.dataset.result === changes[0].resultId);
    focus?.focus({preventScroll:true});
    announceStatus(ctx.live, uiText("Ячейка сохранена."));
  };
}

function reportTools(ctx) {
  const {ui, data} = ctx;
  const controls = ui.node("div", "gantt-toolbar period-tools");
  const main = ui.node("div", "gantt-toolbar-main");
  main.append(modeSwitch(ui, {
    label: uiText("Представление плана"), selected: "report", report: true,
    onSelect: mode => {
      if (mode !== "report" && !ctx.busy && !editorDialogOpen()) ui.go(reportHash(ctx, mode));
    },
  }));
  const available = reportFilters(ctx, main);
  controls.append(main);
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
    save.title = uiText("Сохранить весь отчёт за квартал отдельным снимком");
    actions.append(toggle, save);
    controls.append(actions);
  }
  return controls;
}

async function editOutcome(ctx, key, trigger) {
  if (ctx.busy || !ctx.editing || ctx.data.readOnly || ctx.presenting || editorDialogOpen()) return;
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
      await read(ctx, data.asOf, "", false, true);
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
  share.clearShareManual();
  syncPresentationButton(ui, {view, presentButton:share.presentButton, presenting:ctx.presenting});
  const tools = reportTools(ctx);
  const body = reportContent(ui, data, ctx.scope, ctx.editing && !ctx.presenting, cells => edit(ctx, cells), {
    onOutcome:(key, trigger) => editOutcome(ctx, key, trigger),
    onReload:() => read(ctx, data.asOf, "", false, ctx.editing),
    expanded: ctx.expanded, tools: tools.querySelector(".gantt-toolbar-main"),
  });
  ctx.readinessStamp.hidden = !data.readinessAsOf || data.readinessAsOf === data.asOf ||
    !body.querySelector(".period-progress");
  if (!ctx.readinessStamp.hidden) {
    ctx.readinessStamp.textContent = uiText("Готовность на ") + formatUtcDate(data.readinessAsOf, "long");
    ctx.readinessStamp.setAttribute("datetime", data.readinessAsOf);
  }
  view.replaceChildren(header, tools, feedback, shareManual, body, live);
  body.scrollTop = scroll || 0;
  history.replaceState(history.state, "", reportHash(ctx));
}

async function read(ctx, asOf = "", snapshot = "", save = false, keepEdit = false) {
  if (ctx.busy) return;
  const {ui, id, view, feedback} = ctx;
  const previousFocus = rememberFocus(view);
  const focusControl = previousFocus?.dataset?.control;
  const isPeriodDate = previousFocus?.classList?.contains("period-date");
  const isSnapshots = previousFocus?.classList?.contains("period-snapshots");
  let hadError = false;
  ctx.busy = true;
  view.setAttribute("aria-busy", "true");
  for (const target of view.querySelectorAll(".gantt-toolbar,.gantt-intro,.period-body")) target.inert = true;
  feedback.textContent = save ? uiText("Сохраняем снимок…") : uiText("Готовим отчёт…");
  try {
    const params = new URLSearchParams({id});
    if (snapshot) params.set("snapshotId", snapshot);
    else if (asOf) params.set("asOf", asOf);
    const result = save
      ? await ui.api("plan/report/save", {id, asOf, revision:ctx.data.revision})
      : await ui.api("plan/report?" + params);
    if (!view.isConnected) return;
    ctx.data = result;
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
          : isPeriodDate ? view.querySelector(".period-date")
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
    editing:false, busy:false, scope:query.get("okr") || "", presenting:query.get("present") === "1", expanded:new Set(),
  };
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
  actions.append(share.copyLinkButton, share.printButton, share.presentButton);
  const titleLine = node("div", "gantt-title-line");
  titleLine.append(heading, stamp, readinessStamp);
  line.append(titleLine, actions);
  header.append(line);
  view.classList.add("gantt-workspace", "period-workspace");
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
  await read(ctx, query.get("asOf") || "", query.get("snapshot") || "");
}
