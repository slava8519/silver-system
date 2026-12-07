import {uiText} from "./workspace-language.js";
import {showToast} from "./toast.js";
import {editorDialogOpen, openEditorDialog} from "./editor-dialog.js";
import {calendarYear, dateText, dayOf, fitWindow, intervalEnd, isoDay, monthBands, progressText, progressValue, scheduleMarks, scheduleState, shortDay, tickAlignments, ticks, timelineDates, todayDay, visibleFill, windowTitle} from "./gantt-axis.js";
import {cardLinks, rowInspector} from "./gantt-detail.js";
import {newWorkForm} from "./gantt-dependencies.js";
import {archiveStamp, closedDay, closedStamp, cyclePreview, snapshotInspector} from "./gantt-cycle.js";

import {branchDates, initialFolds, kindPrefix, revealTask, treeRows} from "./gantt-tree.js";
import {okrLink, openOKR} from "./gantt-okr.js";
import {iconSvg, isDefaultLayers, layerPicker, positionPicker, readLayers} from "./gantt-layers.js";
import {describeRow, recordedSpan, selectionParams} from "./gantt-rows.js";
import {planScopeButton, planScopeLabel} from "./gantt-scope.js";
import {activityCatalog} from "./project-activity.js";
import {offplanGanttView} from "./offplan-gantt.js";
import {planProjects} from "./project-participation.js";
import {projectUpdatesPanel} from "./project-updates.js";

export const DEFAULT_TITLE_COL_WIDTH = 43;
const COL_WIDTH_STORAGE_KEY = "second-brain:gantt-col-width";
const INSPECTOR_DOCK_STORAGE_KEY = "second-brain:gantt-inspector-dock";

export function clampColumnWidth(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return DEFAULT_TITLE_COL_WIDTH;
  return Math.round(Math.min(65, Math.max(22, num)) * 10) / 10;
}

export function presentationMetrics(plan, rows, statusDay) {
  const active = (rows || []).filter(row => row && !row.missing && !row.exclusion);
  let completed = 0, delayed = 0, overdue = 0, milestones = 0, milestonesDone = 0;
  for (const row of active) {
    const kind = scheduleState(row, statusDay).kind;
    const isDone = kind === "completion" || kind === "finished";
    if (isDone) completed += 1;
    else if (kind === "overdue") overdue += 1;
    else if (kind === "delay") delayed += 1;
    if (row.kind === "milestone") {
      milestones += 1;
      if (isDone) milestonesDone += 1;
    }
  }
  const overall = progressValue(plan?.progress?.value);
  return {
    total: active.length,
    completed,
    delayed,
    overdue,
    milestones,
    milestonesDone,
    progress: overall,
    hasEstimates: Boolean(plan?.progress?.hasEstimates)
  };
}

function readStored(key) {
  try { return globalThis.localStorage?.getItem(key) ?? null; } catch { return null; }
}

function writeStored(key, value) {
  try {
    if (value == null) globalThis.localStorage?.removeItem(key);
    else globalThis.localStorage?.setItem(key, String(value));
  } catch {}
}

export function hasPresentationParam(hash = "") {
  const query = String(hash).split("?")[1] || "";
  return new URLSearchParams(query).get("present") === "1";
}

export function ganttHash({id, projectView = false, task = null, scope = "", group = false, present = false}) {
  const params = selectionParams(task, projectView ? null : scope, group);
  if (present) params.set("present", "1");
  return (projectView ? "#project-gantt/" : "#plan/") + encodeURIComponent(id) + (params.size ? "?" + params : "");
}

export function ganttShareURL(currentHref, hash) {
  const url = new URL(currentHref);
  url.searchParams.delete("embed");
  url.searchParams.delete("binding");
  url.hash = hash || "";
  return url.href;
}

export async function copyText(text, {clipboard = globalThis.navigator?.clipboard, doc = globalThis.document, focusTarget = null} = {}) {
  if (clipboard?.writeText) {
    try {
      await clipboard.writeText(text);
      return {ok: true, method: "clipboard"};
    } catch { /* Embedded views and browser permissions can restrict clipboard access. */ }
  }
  if (doc?.createElement && doc?.body) {
    const field = doc.createElement("textarea");
    field.value = text;
    field.setAttribute?.("readonly", "");
    if (field.style) {
      field.style.position = "fixed";
      field.style.opacity = "0";
      field.style.pointerEvents = "none";
    }
    doc.body.append(field);
    field.focus?.({preventScroll: true});
    field.select?.();
    field.setSelectionRange?.(0, text.length);
    let copied = false;
    try {
      copied = doc.execCommand?.("copy") === true;
    } catch {
      copied = false;
    }
    field.remove?.();
    focusTarget?.focus?.({preventScroll: true});
    if (copied) return {ok: true, method: "execCommand"};
  }
  return {ok: false, method: "manual"};
}

function urlFor(id, task, scope, group = false, present = false) {
  return ganttHash({id, task, scope, group, present});
}
const endpoint = (path, id) => path + "?id=" + encodeURIComponent(id);

export function planningView(ui) {
  const {node, link, button, option, counted, api, notice, go} = ui;
  const layers = readLayers();
  let dispose = () => {};
  return async function open(view, id, selectedId, page) {
    dispose();
    if (page === "offplan-gantt") return offplanGanttView(ui, view);
    if (page === "okr" || page === "activity" || (page === "project-gantt" && !id)) return openOKR(ui, view, id, urlFor);
    if (!id) return activityCatalog(ui, view, "plans");
    const projectView = page === "project-gantt";
    const planId = projectView ? null : id;
    const source = endpoint(projectView ? "plan/project-gantt" : "plan", id);
    const life = new AbortController();
    life.signal.addEventListener("abort", () => {
      globalThis.document?.body?.classList?.remove("gantt-present", "gantt-resizing");
      view.classList?.remove("gantt-layout-side", "has-detail");
    }, {once: true});
    dispose = () => life.abort();
    const [catalog, initial] = await Promise.all([projectView ? null : api("plans"), api(source)]);
    if (!view.isConnected) return;
    view.classList.add("gantt-workspace");
    if (typeof MutationObserver === "function" && view.parentNode) {
      const observer = new MutationObserver(() => {
        if (!view.isConnected) dispose();
      });
      observer.observe(view.parentNode, {childList: true});
      life.signal.addEventListener("abort", () => observer.disconnect(), {once: true});
    }
    if (typeof window !== "undefined") {
      window.addEventListener("hashchange", () => {
        if (!view.isConnected) { dispose(); return; }
        if (editorDialogOpen()) return;
        const route = (location.hash.slice(1) || "overview").split("?")[0];
        const [nextPage, nextId] = route.split("/");
        if (!nextId || (nextPage !== "plan" && nextPage !== "project-gantt")) dispose();
      }, {signal: life.signal});
    }
    const {name: vault, root} = catalog || initial;
    const hashQuery = location.hash.split("?")[1] || "";
    const query = new URLSearchParams(hashQuery);
    let presenting = hasPresentationParam(location.hash);
    let plan = initial, selected = selectedId || query.get("row"), detail = null, inspector = null;
    const chartURL = (key, nextScope = scope, present = presenting) => {
      const group = !!describeRow(plan, key);
      return ganttHash({id, projectView, task: key, scope: nextScope, group, present});
    };
    let selectedEntryKey = null;
    let inspectorTrigger = null;
    const rootKey = (projectView ? "project/" : "plan/") + id;
    const closed = !projectView && plan.status === "closed";
    const archive = closed ? archiveStamp(plan) : null;
    let today = archive?.date ? dayOf(archive.date) : closed ? closedDay(plan.closedAt) : todayDay();
    const hasStatusDay = !closed || !!archive?.date || (!archive && !!plan.closedAt);
    const cursorLabel = archive?.label || (closed ? uiText("Закрытие") : uiText("Сегодня"));
    const defaultGrouping = projectView ? "none" : (plan.objectives?.length || plan.items.some(row => row.parentId)) ? "tree" : "direction";
    let grouping = defaultGrouping;
    if (describeRow(plan, selected)?.kind === "group" && selected !== "group/outside") grouping = selected.split("/")[1];
    const fit = () => fitWindow(plan.items, today, plan.project);
    let period = fit(), mode = "chart", refreshVersion = 0;
    let scope = new URLSearchParams(location.hash.split("?")[1]).get("okr") || "", scopeRows = plan.items;
    let dragging = false, overviewOpen = false;
    let savedRefresh = null;
    let titleColWidth = clampColumnWidth(readStored(COL_WIDTH_STORAGE_KEY) ?? DEFAULT_TITLE_COL_WIDTH);
    let inspectorDock = readStored(INSPECTOR_DOCK_STORAGE_KEY) === "bottom" ? "bottom" : "side";
    const folded = initialFolds(plan, scope, selected);
    const stage = node("section", "gantt-stage");
    function applyLayoutPrefs() {
      stage.style.setProperty("--gantt-title-col", titleColWidth + "%");
      view.classList.toggle("gantt-layout-side", inspectorDock === "side");
    }
    applyLayoutPrefs();
    function hasVisibleSelection() {
      return [...stage.querySelectorAll("[data-selection]")].some(control => control.dataset.selection === selected);
    }
    const isDisplayCustomized = () => (!projectView && grouping !== defaultGrouping) || (mode === "chart" && !isDefaultLayers(layers));
    const [layerButton, layerPanel, syncPicker] = layerPicker(node, layers, cursorLabel, projectView, applyLayers, {
      grouping: !projectView ? {
        hasTree: Boolean(plan.tree?.length),
        value: grouping,
        onChange: next => {
          if (editorDialogOpen()) { syncPicker({grouping}); return; }
          updateChart(() => { grouping = next; });
          if (describeRow(plan, selected) && !hasVisibleSelection()) choose(null);
        }
      } : null,
      dock: {
        value: inspectorDock,
        onChange: next => {
          if (inspectorDock === next) return;
          inspectorDock = next;
          writeStored(INSPECTOR_DOCK_STORAGE_KEY, inspectorDock);
          applyLayoutPrefs();
          syncPicker({dock: inspectorDock});
          fitTickLabels();
          drawLinks();
          if (layerPanel.matches(":popover-open")) positionPicker(layerButton, layerPanel);
        }
      }
    });
    window.addEventListener("resize", arrangePicker, {signal: life.signal});
    let fitTickLabels = () => {};
    const sizing = new ResizeObserver(() => { fitTickLabels(); drawLinks(); });
    life.signal.addEventListener("abort", () => sizing.disconnect(), {once: true});
    const detailPlace = node("div", "gantt-detail-place");
    detailPlace.setAttribute("role", "region");
    detailPlace.setAttribute("aria-label", uiText("Подробности Ганта"));
    detailPlace.tabIndex = 0;
    const feedback = node("p", "gantt-status");
    feedback.setAttribute("role", "status");
    const shareManual = node("div", "gantt-share-manual");
    shareManual.hidden = true;
    const actions = node("div", "work-tools gantt-plan-actions");
    let chooser = null;
    if (!projectView) {
      chooser = node("select", "gantt-plan-chooser");
      chooser.setAttribute("aria-label", uiText("Выбрать план"));
      for (const p of catalog.items) chooser.append(option(p.id, p.status === "closed" ? p.title + uiText(" · закрыт") : p.title));
      chooser.append(option("__offplan__", uiText("Проекты вне планов")));
      chooser.value = planId;
      chooser.addEventListener("change", () => {
        if (editorDialogOpen()) { chooser.value = planId; return; }
        if (chooser.value === "__offplan__") go("#offplan-gantt");
        else go(urlFor(chooser.value, null, "", false, presenting));
      });
    }
    const refreshButton = button(uiText("Обновить"), "button button-secondary", () => {
      if (!editorDialogOpen()) refresh(uiText("Данные обновлены.")).catch(report);
    });
    actions.append(refreshButton);
    const intro = node("header", "gantt-intro");
    const connector = node("div", "gantt-heading");
    const titleLine = node("div", "gantt-title-line");
    const heading = node("h1", "work-title", plan.title);
    const total = node("span", "gantt-total");
    const presentKpi = node("div", "gantt-present-kpi");
    presentKpi.setAttribute("aria-label", uiText("Сводка плана"));
    if (chooser) {
      const titlePicker = node("div", "gantt-title-picker");
      titlePicker.append(heading, chooser);
      titleLine.append(titlePicker, total, presentKpi);
    } else {
      titleLine.append(heading, total, presentKpi);
    }
    const context = node("div", "gantt-plan-context");
    context.id = "gantt-plan-context";
    context.hidden = query.get("projects") !== "1" || projectView;
    const copyLinkButton = button("", "gantt-tool gantt-tool-ghost gantt-icon-btn gantt-copy-link", async () => {
      const shareUrl = ganttShareURL(location.href, chartURL(selected, scope, presenting));
      clearShareManual();
      const result = await copyText(shareUrl, {focusTarget: copyLinkButton});
      if (!view.isConnected) return;
      if (result.ok) {
        const copiedMsg = uiText("Ссылка скопирована.");
        feedback.textContent = copiedMsg;
        showToast(copiedMsg, {kind: "ok"});
        return;
      }
      const manualField = node("input", "gantt-share-input");
      manualField.type = "text";
      manualField.readOnly = true;
      manualField.value = shareUrl;
      manualField.setAttribute("aria-label", uiText("Ссылка для ручного копирования"));
      shareManual.append(manualField);
      shareManual.hidden = false;
      manualField.focus();
      manualField.select();
      feedback.textContent = uiText("Скопируйте выделенную ссылку.");
    });
    copyLinkButton.dataset.control = "copy-link";
    copyLinkButton.setAttribute("aria-label", uiText("Скопировать ссылку"));
    copyLinkButton.title = uiText("Скопировать ссылку");
    copyLinkButton.append(iconSvg([
      "M6.5 9.5l3-3",
      "M8.5 4.5l1.1-1.1a2.5 2.5 0 0 1 3.5 3.5L12 8",
      "M7.5 11.5l-1.1 1.1a2.5 2.5 0 0 1-3.5-3.5L4 8"
    ], 15));
    const printButton = button("", "gantt-tool gantt-tool-ghost gantt-print-button", () => {
      globalThis.window?.print?.();
    });
    printButton.dataset.control = "print";
    printButton.setAttribute("aria-label", uiText("Печать / PDF"));
    printButton.title = uiText("Печать / PDF");
    printButton.append(
      iconSvg(["M4.5 6V2.5h7V6", "M4.5 11H3a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v3a1 1 0 0 1-1 1h-1.5", "M4.5 9.5h7v4h-7z"], 14),
      node("span", "", "PDF")
    );
    const presentButton = button("", "gantt-tool gantt-tool-ghost gantt-present-toggle", () => setPresenting(!presenting, {focus: true}));
    presentButton.dataset.control = "present";
    const disclosure = button(projectView ? uiText("О проекте") : uiText("О плане"), "gantt-tool gantt-tool-ghost gantt-context-toggle", () => {
      context.hidden = !context.hidden;
      disclosure.setAttribute("aria-expanded", String(!context.hidden));
    });
    disclosure.setAttribute("aria-controls", context.id);
    disclosure.setAttribute("aria-expanded", String(!context.hidden));
    const headActions = node("div", "gantt-head-actions");
    headActions.append(copyLinkButton, printButton, presentButton, disclosure);
    connector.append(titleLine, headActions);
    const projectFacts = node("p", "gantt-project-facts");
    const projectUpdates = node("details", "gantt-project-updates");
    function showProjectFacts() {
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
        const project = {...plan.project, vaultName:vault, projectUpdates:{...updates, events:updates.events.slice(0,1)}};
        projectUpdates.append(node("summary", "text-link", uiText("Коротко о проекте")), projectUpdatesPanel(ui, project));
      }
      projectUpdates.hidden = !projectUpdates.childElementCount;
    }
    const navigation = node("div", "work-tools gantt-navigation");
    if (projectView) {
      showProjectFacts();
      const card = link(uiText("Карточка проекта"), "#record/" + encodeURIComponent(id), "text-link");
      navigation.append(link(uiText("← Проекты и Гант"), "#activity", "back-link"), card);
    } else navigation.append(link(uiText("← Все планы"), "#activity?view=plans", "back-link"), okrLink(ui, planId));
    navigation.append(link(uiText("Показать связи"), "#map?" + new URLSearchParams({id}), "text-link"));
    context.append(node("span", "gantt-vault-name", vault), actions, navigation);
    if (projectView) context.append(projectFacts, projectUpdates);
    if (!projectView) {
      context.append(planProjects(ui, planId, {open:query.get("projects") === "1",
        currentPlan:() => plan, refreshChart:() => refreshAfterEdit(uiText("Состав плана перечитан."))}));
    }
    intro.append(connector, context);
    view.append(intro, stage, detailPlace, feedback, shareManual);
    function syncPresentation() {
      if (!view.isConnected) return;
      document.body?.classList?.toggle("gantt-present", presenting);
      presentButton.className = presenting
        ? "gantt-tool gantt-present-toggle is-active"
        : "gantt-tool gantt-tool-ghost gantt-present-toggle";
      presentButton.setAttribute("aria-pressed", String(presenting));
      if (presenting) {
        presentButton.setAttribute("aria-label", uiText("Выйти из режима показа"));
        presentButton.title = uiText("Выйти из режима показа") + " (Esc)";
        presentButton.replaceChildren(node("span", "", uiText("Выйти")), node("kbd", "gantt-kbd", "Esc"));
      } else {
        presentButton.setAttribute("aria-label", uiText("Режим показа"));
        presentButton.title = uiText("Режим показа");
        presentButton.replaceChildren(
          iconSvg(["M2 3.5h12v7.5H2z", "M5.5 13.5h5", "M8 11v2.5"], 14),
          node("span", "", uiText("Показ"))
        );
      }
    }
    syncPresentation();
    function clearShareManual() {
      shareManual.hidden = true;
      shareManual.replaceChildren();
    }
    function setPresenting(next, {focus = false} = {}) {
      if (!view.isConnected || savedRefresh || editorDialogOpen()) return;
      const target = Boolean(next);
      if (target === presenting) return;
      presenting = target;
      clearShareManual();
      syncPresentation();
      history.replaceState(history.state, "", chartURL(selected, scope, presenting));
      const pane = detailPlace.querySelector(".gantt-inspector")?.dataset.pane;
      const inspectorTop = detailPlace.scrollTop;
      drawChart();
      drawInspector(pane);
      detailPlace.scrollTop = inspectorTop;
      arrangePicker();
      fitTickLabels();
      drawLinks();
      if (focus) presentButton.focus({preventScroll: true});
    }
    function isTypingTarget(target) {
      if (!target) return false;
      const tag = String(target.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
      if (target.isContentEditable) return true;
      return typeof target.closest === "function" && Boolean(target.closest("input, textarea, select, [contenteditable]"));
    }
    function jumpToToday() {
      if (mode !== "chart") return;
      updateChart(() => {
        if (period.zoom === "year") { period = calendarYear(today); return; }
        const size = period.zoom ? period.size : 14;
        period = {start: today - Math.floor(size / 2), size, zoom: String(size)};
      }, "today");
    }
    if (typeof window !== "undefined") {
      window.addEventListener("keydown", event => {
        if (event.defaultPrevented || event.repeat || event.isComposing) return;
        if (event.metaKey || event.ctrlKey || event.altKey) return;
        if (!view.isConnected || editorDialogOpen() || document.querySelector?.("dialog[open]")) return;
        let pickerOpen = false;
        try { pickerOpen = Boolean(layerPanel.matches?.(":popover-open")); } catch {}
        if (pickerOpen) return;
        if (event.key === "Escape" && !event.shiftKey) {
          if (presenting) {
            event.preventDefault();
            setPresenting(false, {focus: true});
          } else if (selected && !isTypingTarget(event.target)) {
            event.preventDefault();
            choose(null);
          }
          return;
        }
        const isT = event.code === "KeyT" || String(event.key || "").toLowerCase() === "t";
        if (isT && !event.shiftKey && !isTypingTarget(event.target) && mode === "chart") {
          event.preventDefault();
          jumpToToday();
        }
      }, {signal: life.signal});
    }
    const cycleStatus = closed ? node("div", "cycle-heading-status") : null;
    const cycleDate = closed ? node("time", "cycle-stamp") : null;
    function showCycleLinks() {
      const openNote = cardLinks(ui, root);
      cycleDate.textContent = archive?.text || uiText("Цикл закрыт · ") + closedStamp(plan.closedAt);
      cycleDate.dateTime = archive?.date || plan.closedAt;
      cycleStatus.replaceChildren(openNote(uiText("Снимок в Obsidian ↗"), plan.path));
      for (const issue of plan.weeklyReviews || []) {
        cycleStatus.append(openNote(issue.title + " ↗", issue.path));
      }
      if (plan.weeklyReviewError) cycleStatus.append(node("small", "", plan.weeklyReviewError));
    }
    if (closed) {
      titleLine.append(cycleDate);
      showCycleLinks();
      context.append(cycleStatus);
    } else if (!projectView) {
      const close = button(uiText("Закрыть цикл…"), "button button-secondary", () => {
        cyclePreview(ui, plan, root, close, () => go(chartURL(selected)));
      });
      actions.append(close);
    }
    function report(error) { if (view.isConnected) feedback.replaceChildren(notice(error.message)); }
    function setSelected(id) {
      selected = id;
      history.replaceState(history.state, "", chartURL(id, scope));
    }
    function journalFor(group) {
      const address = {planId, kind:group.kind, id:group.id};
      return {
        current: () => api("plan/row?" + new URLSearchParams({...address, limit:5})),
        workEvents: offset => api("plan/row/work-events?" + new URLSearchParams({...address, offset, limit:5})),
        events: async offset => {
          const page = await api("plan/row/events?" + new URLSearchParams({...address, offset, limit:5}));
          return {items:page.latest, revision:page.revision, truncated:page.truncated};
        },
        edit: payload => api("plan/row/edit", {...payload, ...address})
      };
    }
    function hasSelection(data, key) {
      return !!describeRow(data, key) || data.items.some(row => row.id === key && (closed || !row.missing));
    }
    async function readDetail(id, data = plan) {
      const group = describeRow(data, id);
      if (group?.kind === "project") return data.project;
      if (group) return journalFor(group).current();
      if (closed) return null;
      const [task, relations] = await Promise.all([api(endpoint("plan/task", id)), api(endpoint("plan/dependencies", id))
        .catch(error => ({error: error.message}))]);
      return {...task, relations};
    }
    async function refresh(message = "") {
      const sequence = ++refreshVersion;
      const fresh = await api(source);
      if (!view.isConnected || sequence !== refreshVersion || editorDialogOpen()) return;
      if (!projectView && fresh.status !== plan.status) { go(chartURL(selected)); return; }
      const task = selected && hasSelection(fresh, selected) ? await readDetail(selected, fresh).catch(error => {
        if (error.status !== 404) throw error;
        return null;
      }) : null;
      if (!view.isConnected || sequence !== refreshVersion || editorDialogOpen()) return;
      const currentDay = closed ? today : todayDay();
      if (!message && today === currentDay && detail?.revision === task?.revision && JSON.stringify(detail?.relations) === JSON.stringify(task?.relations) && JSON.stringify(plan) === JSON.stringify(fresh)) return;
      today = currentDay;
      plan = fresh;
      if (closed) showCycleLinks();
      if (projectView) showProjectFacts();
      if (!period.zoom) period = fit();
      heading.textContent = plan.title;
      if (selected && ((!closed && !task) || !hasSelection(plan, selected))) setSelected(null);
      detail = selected ? task : null;
      const pane = detailPlace.querySelector(".gantt-inspector")?.dataset.pane;
      const inspectorTop = detailPlace.scrollTop;
      drawChart(); drawInspector(pane);
      detailPlace.scrollTop = inspectorTop;
      if (message) {
        feedback.textContent = message;
        showToast(message, {kind: "ok"});
        detailPlace.querySelector(".gantt-pane-heading h2")?.focus({preventScroll: true});
      }
    }
    async function refreshAfterEdit(message) {
      // The write has committed. Keep stale editors out of reach while the
      // chart reloads, and let row selections follow that reload.
      intro.inert = detailPlace.inert = true;
      feedback.textContent = uiText("Перечитываем сохранённые данные…");
      savedRefresh = refresh(message).catch(report);
      try { await savedRefresh; }
      finally {
        savedRefresh = null;
        intro.inert = detailPlace.inert = false;
      }
      detailPlace.querySelector(".gantt-pane-heading h2")?.focus({preventScroll:true});
    }
    function onFocus() {
      if (!view.isConnected) { dispose(); return; }
      if (!savedRefresh && !editorDialogOpen() && !dragging && !document.hidden) refresh().catch(report);
    }
    window.addEventListener("focus", onFocus, {signal: life.signal});
    async function activateRow(event, id, entryKey = null) {
      const trigger = event.currentTarget;
      const keyboard = event.detail === 0;
      await choose(id, undefined, keyboard, entryKey);
      if (keyboard && selected === id && view.isConnected) {
        inspectorTrigger = trigger;
        detailPlace.querySelector("h2")?.focus({preventScroll:true});
      }
    }
    detailPlace.addEventListener("keydown", event => {
      if (event.key === "Escape" && selected && !event.defaultPrevented && !editorDialogOpen()) {
        event.preventDefault();
        choose(null);
      }
    });
    async function choose(id, proposal, keepFocus = false, entryKey = null) {
      if (savedRefresh) await savedRefresh;
      if (!view.isConnected || editorDialogOpen()) return;
      if (id === selected && entryKey === selectedEntryKey && (detail || closed) && !proposal) return;
      const previous = selected;
      const sequence = ++refreshVersion;
      try {
        const next = id ? await readDetail(id) : null;
        if (!view.isConnected || sequence !== refreshVersion) return;
        setSelected(id);
        if (id) inspectorTrigger = null;
        selectedEntryKey = entryKey;
        detail = next;
        feedback.textContent = "";
        clearShareManual();
        const row = plan.items.find(item => item.id === id);
        if (row && ![...stage.querySelectorAll("tr[data-task]")].some(tr => tr.dataset.task === id)) {
          folded.delete(rootKey);
          if (grouping === "tree") revealTask(treeRows(plan, scope, new Set()), id, folded);
          else folded.delete(grouping + "/" + (row[grouping] || ""));
          drawChart();
        } else markSelection();
        drawInspector();
        if (row) stage.querySelector(".is-selected")?.scrollIntoView({block:"nearest"});
        detailPlace.scrollTop = 0;
        if (proposal?.field === "readiness") inspector.readinessForm(proposal.trigger);
        else if (proposal) inspector.dateForm(proposal);
        else if (!id && previous) {
          const rowControl = [...stage.querySelectorAll("[data-selection]")].find(control => control.dataset.selection === previous);
          (inspectorTrigger?.isConnected ? inspectorTrigger : rowControl)?.focus({preventScroll:true});
          inspectorTrigger = null;
        } else if (id && !keepFocus && window.matchMedia("(max-width: 600px)").matches) {
          detailPlace.querySelector("h2")?.focus({preventScroll: true});
        }
      } catch (error) { report(error); }
    }
    function markSelection() {
      const predecessors = new Set(detail?.relations?.predecessors?.map(item => item.id));
      const successors = new Set(detail?.relations?.successors?.map(item => item.id));
      for (const control of stage.querySelectorAll(".gantt-group-select")) {
        const active = control.dataset.selection === selected;
        control.setAttribute("aria-pressed", String(active));
        control.closest("tr").classList.toggle("is-selected", active);
      }
      for (const tr of stage.querySelectorAll("[data-task]")) {
        const active = tr.dataset.task === selected;
        tr.classList.toggle("is-selected", active);
        const task = tr.querySelector(".gantt-task");
        task.setAttribute("aria-pressed", String(active));
        task.querySelector(".gantt-related")?.remove();
        const relation = predecessors.has(tr.dataset.task) ? uiText("Предшественник") : successors.has(tr.dataset.task) ? uiText("Следом") : "";
        if (relation && (mode === "list" || layers.has("relations"))) task.append(node("small", "gantt-related", relation));
      }
      drawLinks();
    }
    function drawLinks() {
      const sheet = stage.querySelector(".gantt-chart-sheet");
      if (!sheet) return;
      sheet.querySelector("svg")?.remove();
      if (!layers.has("relations") || !detail?.relations || detail.relations.error) return;
      // Anchor only to recorded dates on rows visible in the current grouping and window.
      const rows = new Map([...sheet.querySelectorAll("tr[data-task]")].map(tr => [tr.dataset.task, tr]));
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("aria-hidden", "true");
      const bounds = sheet.getBoundingClientRect();
      function point(id, finish) {
        const tr = rows.get(id);
        if (!tr) return null;
        const fields = finish || tr.classList.contains("gantt-milestone") ? ["completed", "forecast", "due", "baseline"] : ["start", "range"];
        for (const field of fields) {
          const mark = tr.querySelector(".gantt-" + field);
          if (!mark || mark.classList.contains("cut-start")) continue;
          // A dependency can be visible while its date symbol is hidden.
          const rect = mark.parentElement.getBoundingClientRect();
          return {x: rect.left - bounds.left + rect.width * parseFloat(mark.style.left) / 100, y: rect.top - bounds.top + rect.height / 2};
        }
        return null;
      }
      function connect(from, to) {
        const a = point(from, true), b = point(to, false);
        if (!a || !b) return;
        const direction = b.y > a.y ? 1 : -1;
        const mid = (a.y + b.y) / 2, end = b.y - 8 * direction;
        const path = document.createElementNS(svg.namespaceURI, "path");
        path.setAttribute("d", "M " + a.x + " " + (a.y + 7 * direction) + " V " + mid + " H " + b.x + " V " + end
          + " m -3 " + (-3 * direction) + " l 3 " + (3 * direction) + " l 3 " + (-3 * direction));
        svg.append(path);
      }
      for (const entry of detail.relations.predecessors) connect(entry.id, selected);
      for (const entry of detail.relations.successors) connect(selected, entry.id);
      if (svg.childElementCount) sheet.append(svg);
    }
    function applyLayers() {
      for (const item of stage.querySelectorAll("[data-layer]")) {
        item.hidden = !layers.has(item.dataset.layer);
      }
      const legend = stage.querySelector(".gantt-legend");
      if (legend && !legend.querySelector(".gantt-legend-item:not([hidden])")) legend.hidden = true;
      stage.classList.toggle("gantt-show-notes", layers.has("notes"));
      syncPicker({customized: isDisplayCustomized()});
      fitTickLabels();
      markSelection();
    }
    function arrangePicker() {
      const toolbar = layerButton.closest?.(".gantt-toolbar") || layerButton.parentElement;
      if (!toolbar?.isConnected) return;
      if (layerPanel.matches(":popover-open")) {
        const trigger = layerButton.getBoundingClientRect(), bounds = toolbar.getBoundingClientRect();
        if (trigger.right <= bounds.left || trigger.left >= bounds.right) layerPanel.hidePopover();
        else positionPicker(layerButton, layerPanel);
      }
    }
    function updateChart(action, control) {
      action();
      drawChart();
      if (control === "today") {
        const board = stage.querySelector(".gantt-board");
        const lane = stage.querySelector(".gantt-lane");
        if (lane && board.scrollWidth > board.clientWidth) {
          const titleWidth = stage.querySelector("th").offsetWidth;
          board.scrollLeft = lane.offsetWidth * ((today - period.start + .5) / period.size) - (board.clientWidth - titleWidth) / 2;
        }
      }
      if (control) stage.querySelector('[data-control="' + control + '"]')?.focus({preventScroll: true});
    }

    function drawChart() {
      const lastBoard = stage.querySelector(".gantt-board");
      const scrollTop = lastBoard?.scrollTop || 0, scrollLeft = lastBoard?.scrollLeft || 0;
      const toolbarLeft = stage.querySelector(".gantt-toolbar")?.scrollLeft || 0;
      const pickerOpen = layerPanel.matches(":popover-open");
      const pickerFocus = layerPanel.contains(document.activeElement) || document.activeElement === layerButton ? document.activeElement : null;
      const controls = node("div", "gantt-toolbar");
      const mainTools = node("div", "gantt-toolbar-main");
      const views = node("div", "gantt-mode-switch");
      views.setAttribute("role", "group"); views.setAttribute("aria-label", projectView ? uiText("Представление проекта") : uiText("Представление плана"));
      for (const [value, title] of [["chart", uiText("Гант")], ["list", uiText("Таблица")]]) {
        const b = button(title, "", () => updateChart(() => { mode = value; }, value));
        b.dataset.control = value; b.setAttribute("aria-pressed", String(mode === value));
        views.append(b);
      }
      mainTools.append(views);
      scopeRows = plan.items;
      if (plan.objectives?.length) {
        const filter = node("select", "gantt-okr-filter");
        filter.setAttribute("aria-label", uiText("Работы по цели или ключевому результату"));
        filter.dataset.control = "scope";
        filter.append(option("", uiText("Все цели и работы")));
        const linked = new Set();
        let included;
        for (const goal of plan.objectives) {
          const group = node("optgroup");
          group.label = goal.title;
          const scopeName = (kind, title) => [kindPrefix(kind, title), title].filter(Boolean).join(" · ");
          group.append(option(goal.id, scopeName(uiText("Цель"), goal.title)));
          const goalTasks = new Set();
          for (const kr of goal.results) {
            group.append(option(kr.id, scopeName(uiText("КР"), kr.title)));
            for (const id of kr.taskIds) { linked.add(id); goalTasks.add(id); }
            if (scope === kr.id) included = new Set(kr.taskIds);
          }
          if (scope === goal.id) included = goalTasks;
          filter.append(group);
        }
        filter.append(option("unlinked", uiText("Работы без связи с КР")));
        filter.value = scope;
        if (filter.selectedIndex < 0) { scope = ""; filter.value = scope; }
        if (scope === "unlinked") scopeRows = plan.items.filter(row => !linked.has(row.id));
        else if (included) scopeRows = plan.items.filter(row => included.has(row.id));
        filter.addEventListener("change", () => {
          if (editorDialogOpen()) { filter.value = scope; return; }
          updateChart(() => { scope = filter.value; folded.clear(); }, "scope");
          history.replaceState(history.state, "", chartURL(selected, scope));
          if (selected && !(describeRow(plan, selected) ? hasVisibleSelection() : scopeRows.some(row => row.id === selected))) choose(null);
          else if (!selected) drawInspector();
        });
        mainTools.append(filter);
      } else scope = "";
      if (grouping === "tree") {
        const treeKeys = plan.tree.filter(entry => entry.kind === "result" || entry.kind === "outside").map(entry => entry.key);
        if (treeKeys.length) {
          const collapsed = treeKeys.every(key => folded.has(key));
          const depthLabel = collapsed ? uiText("Раскрыть работы") : uiText("Свернуть до КР");
          const toggle = button("", "gantt-tool gantt-icon-btn gantt-tree-depth", () =>
            updateChart(() => {
              if (collapsed) folded.clear();
              else for (const key of treeKeys) folded.add(key);
            }, "tree-depth"));
          toggle.dataset.control = "tree-depth";
          toggle.setAttribute("aria-label", depthLabel);
          toggle.setAttribute("aria-pressed", String(collapsed));
          toggle.title = depthLabel;
          toggle.append(iconSvg(collapsed
            ? ["M5 6.5L8 3.5l3 3", "M5 9.5L8 12.5l3-3"]
            : ["M5 3.5L8 6.5l3-3", "M5 12.5L8 9.5l3 3"], 15));
          mainTools.append(toggle);
        }
      }
      const addWork = button(projectView ? uiText("+ Работа") : uiText("+ Веха"), "gantt-tool gantt-tool-accent gantt-add-milestone", () => {
        if (savedRefresh || editorDialogOpen() || presenting) return;
        newWorkForm(ui, plan, addWork, item => {
          setSelected(item.id);
          return refreshAfterEdit(projectView ? uiText("Работа добавлена в проект.") : uiText("Веха добавлена в план."));
        });
      });
      addWork.setAttribute("aria-label", projectView ? uiText("Добавить работу в проект") : uiText("Добавить веху"));
      if (!closed) mainTools.append(addWork);
      const endTools = node("div", "gantt-toolbar-end");
      if (mode === "chart") {
        const timeGroup = node("div", "gantt-time-group");
        const zoom = node("select");
        for (const [value, title] of [["fit", projectView ? uiText("Весь проект") : uiText("Весь план")], ["14", uiText("Две недели")], ["42", uiText("Шесть недель")], ["91", uiText("Квартал")], ["year", uiText("Год")]]) zoom.append(option(value, title));
        zoom.dataset.control = "window"; zoom.setAttribute("aria-label", uiText("Окно шкалы"));
        zoom.value = period.zoom || "fit";
        zoom.addEventListener("change", () => updateChart(() => {
          if (zoom.value === "fit") period = fit();
          else if (zoom.value === "year") period = calendarYear(period.start + Math.floor(period.size / 2));
          else {
            const size = Number(zoom.value), center = period.start + Math.floor(period.size / 2);
            period = {start: center - Math.floor(size / 2), size, zoom: zoom.value};
          }
        }, "window"));
        const travel = (title, label, id, fn) => {
          const b = button(title, "", () => updateChart(fn, id));
          b.setAttribute("aria-label", label); b.title = label; b.dataset.control = id; return b;
        };
        const shift = direction => {
          if (period.zoom === "year") { period = calendarYear(period.start, direction); return; }
          // Panning from a fitted plan enters a fixed window, so «Весь план» can reset it.
          const size = period.zoom ? period.size : 14;
          period = {start: period.start + direction * size, size, zoom: String(size)};
        };
        timeGroup.append(zoom,
          travel("‹", uiText("Предыдущее окно"), "prev", () => shift(-1)),
          travel(cursorLabel, archive ? uiText("Показать дату архивной записи") : closed ? uiText("Показать дату закрытия") : uiText("Показать сегодня"), "today", () => {
            if (period.zoom === "year") { period = calendarYear(today); return; }
            const size = period.zoom ? period.size : 14;
            period = {start: today - Math.floor(size / 2), size, zoom: String(size)};
          }), travel("›", uiText("Следующее окно"), "next", () => shift(1)));
        endTools.append(timeGroup);
      }
      layerButton.classList.toggle("gantt-display-dock-only", projectView && mode !== "chart");
      syncPicker({grouping, dock: inspectorDock, mode, customized: isDisplayCustomized()});
      endTools.append(layerButton, layerPanel);
      controls.append(mainTools, endTools);
      controls.addEventListener("scroll", arrangePicker);
      const board = node("div", period.zoom ? "gantt-board" : "gantt-board gantt-fit");
      board.tabIndex = 0;
      board.setAttribute("role", "region"); board.setAttribute("aria-label", projectView ? uiText("Работы проекта") : uiText("Задачи плана"));
      const table = node("table", mode === "chart" ? "gantt-grid" : "gantt-list-grid");
      const caption = node("caption", "okr-sr", uiText("Готовность работ и календарные даты. Оценочные значения отмечены знаком приблизительного равенства."));
      table.append(caption);
      const head = table.createTHead().insertRow();
      const th = title => { const cell = node("th", "", title); cell.scope = "col"; return cell; };
      const percentHead = th(uiText("Готовность"));
      percentHead.className = "gantt-percent";
      const workHead = th(uiText("Работа"));
      if (mode === "chart") {
        const resizer = node("span", "gantt-col-resizer");
        resizer.setAttribute("role", "separator");
        resizer.setAttribute("aria-orientation", "vertical");
        resizer.setAttribute("aria-label", uiText("Изменить ширину колонки работ"));
        resizer.setAttribute("aria-valuemin", "22");
        resizer.setAttribute("aria-valuemax", "65");
        resizer.setAttribute("aria-valuenow", String(Math.round(titleColWidth)));
        resizer.tabIndex = 0;
        const setColWidth = next => {
          titleColWidth = clampColumnWidth(next);
          stage.style.setProperty("--gantt-title-col", titleColWidth + "%");
          resizer.setAttribute("aria-valuenow", String(Math.round(titleColWidth)));
          writeStored(COL_WIDTH_STORAGE_KEY, titleColWidth);
          fitTickLabels();
          drawLinks();
        };
        resizer.addEventListener("dblclick", event => {
          event.preventDefault();
          titleColWidth = DEFAULT_TITLE_COL_WIDTH;
          stage.style.setProperty("--gantt-title-col", titleColWidth + "%");
          resizer.setAttribute("aria-valuenow", String(Math.round(titleColWidth)));
          writeStored(COL_WIDTH_STORAGE_KEY, null);
          fitTickLabels();
          drawLinks();
        });
        resizer.addEventListener("keydown", event => {
          if (event.key === "ArrowLeft") { event.preventDefault(); setColWidth(titleColWidth - 3); }
          else if (event.key === "ArrowRight") { event.preventDefault(); setColWidth(titleColWidth + 3); }
          else if (event.key === "Home") { event.preventDefault(); setColWidth(DEFAULT_TITLE_COL_WIDTH); }
        });
        resizer.addEventListener("pointerdown", event => {
          if (!event.isPrimary || event.button !== 0) return;
          const tableWidth = table.getBoundingClientRect().width;
          const startWidth = workHead.getBoundingClientRect().width;
          if (!tableWidth || !startWidth) return;
          event.preventDefault();
          const startX = event.clientX;
          resizer.setPointerCapture?.(event.pointerId);
          document.body?.classList?.add("gantt-resizing");
          const move = e => {
            titleColWidth = clampColumnWidth((startWidth + (e.clientX - startX)) / tableWidth * 100);
            stage.style.setProperty("--gantt-title-col", titleColWidth + "%");
            resizer.setAttribute("aria-valuenow", String(Math.round(titleColWidth)));
            fitTickLabels();
            drawLinks();
          };
          const end = () => {
            document.body?.classList?.remove("gantt-resizing");
            resizer.removeEventListener("pointermove", move);
            resizer.removeEventListener("pointerup", end);
            resizer.removeEventListener("pointercancel", end);
            writeStored(COL_WIDTH_STORAGE_KEY, titleColWidth);
          };
          resizer.addEventListener("pointermove", move);
          resizer.addEventListener("pointerup", end);
          resizer.addEventListener("pointercancel", end);
        });
        workHead.append(resizer);
      }
      head.append(workHead, percentHead);
      fitTickLabels = () => {};
      const scaleTicks = ticks(period);
      const statusDay = hasStatusDay ? today : null;
      const todayOnScale = statusDay === null ? -1 : (today - period.start + .5) / period.size;
      const cursorVisible = todayOnScale >= 0 && todayOnScale < 1;
      if (mode === "chart") {
        const axis = th("");
        axis.className = "gantt-axis";
        const title = windowTitle(period), months = monthBands(period);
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
            cell.append(label); band.append(cell);
          }
          axis.append(band);
        } else axis.append(node("div", "gantt-axis-title", title));
        // One shared gradient gives every lane the exact tick positions,
        // including the unequal spacing of calendar months in the annual view.
        const grid = new Map(scaleTicks.map(tick => [tick.at, "var(--gantt-grid-line-color)"]));
        for (const month of months) grid.set(month.at, "var(--gantt-month-line)");
        const stops = [...grid].sort(([a], [b]) => a - b).map(([at, color]) => {
          const left = at * 100 + "%", right = "calc(" + left + " + 1px)";
          return `transparent ${left}, ${color} ${left} ${right}, transparent ${right}`;
        });
        table.style.setProperty("--gantt-grid-lines", "linear-gradient(90deg, " + stops.join(", ") + ")");
        if (projectView) {
          const first = dayOf(plan.project.projectStart), last = dayOf(plan.project.due);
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
              mark.style.left = (value - period.start + .5) / period.size * 100 + "%";
              mark.title = label + " · " + dateText(isoDay(value));
              bounds.append(mark);
            }
            axis.append(bounds);
          }
        }
        const scale = node("div", months.length ? "gantt-ticks gantt-week-ticks" : "gantt-ticks");
        let stamp;
        if (cursorVisible) {
          stamp = node("time", "gantt-cursor-stamp", cursorLabel + " " + shortDay(today));
          stamp.dateTime = isoDay(today);
          stamp.dataset.layer = "now";
          stamp.style.left = (todayOnScale * 100) + "%";
          stamp.classList.toggle("align-end", todayOnScale > .5);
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
        fitTickLabels = () => {
          const widths = labels.map(label => label.getBoundingClientRect().width);
          const stampRect = stamp && !stamp.hidden && stamp.getBoundingClientRect();
          const offset = scale.getBoundingClientRect().left;
          const occupied = stampRect && [stampRect.left - offset, stampRect.right - offset];
          const sides = tickAlignments(scaleTicks, months, scale.clientWidth, widths, occupied);
          labels.forEach((label, i) => { label.dataset.side = sides[i]; });
        };
        axis.append(scale); head.append(axis);
      } else head.append(...Object.values(timelineDates).map(th));
      const body = table.createTBody();
      body.addEventListener("keydown", event => {
        const current = event.target.closest("[data-selection]");
        if (!current) return;
        if (event.key === "ArrowUp" || event.key === "ArrowDown") {
          const controls = [...body.querySelectorAll("[data-selection]")];
          const next = controls[controls.indexOf(current) + (event.key === "ArrowDown" ? 1 : -1)];
          event.preventDefault();
          if (next) { next.focus(); choose(next.dataset.selection, undefined, true); }
          return;
        }
        if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
          const tr = current.closest?.("tr");
          const toggle = tr?.querySelector?.("[data-group]");
          const key = toggle?.dataset?.group;
          if (!key) return;
          const isClosed = folded.has(key);
          if (event.key === "ArrowLeft" && !isClosed) {
            event.preventDefault();
            folded.add(key);
            const sel = current.dataset.selection;
            drawChart();
            [...stage.querySelectorAll("[data-selection]")].find(c => c.dataset.selection === sel)?.focus?.({preventScroll: true});
          } else if (event.key === "ArrowRight" && isClosed) {
            event.preventDefault();
            folded.delete(key);
            const sel = current.dataset.selection;
            drawChart();
            [...stage.querySelectorAll("[data-selection]")].find(c => c.dataset.selection === sel)?.focus?.({preventScroll: true});
          }
        }
      });
      function toggleButton(key, label, className = "gantt-fold") {
        const open = !folded.has(key);
        const toggle = button("", className, () => {
          if (folded.has(key)) folded.delete(key); else folded.add(key);
          drawChart();
          [...stage.querySelectorAll("[data-group]")].find(b => b.dataset.group === key)?.focus();
        });
        toggle.dataset.group = key;
        toggle.setAttribute("aria-expanded", String(open));
        toggle.setAttribute("aria-label", (open ? uiText("Свернуть ") : uiText("Раскрыть ")) + label);
        toggle.append(node("span", "gantt-disclosure", open ? "▾" : "▸"));
        return toggle;
      }
      function percentage(tr, value, estimated, context = "", row = null, entryKey = null) {
        const cell = tr.insertCell();
        cell.className = "gantt-percent";
        const known = progressValue(value) !== null;
        const text = known ? (estimated ? "≈" : "") + progressText(value) : "—";
        const descriptor = known ? (estimated ? uiText("Оценка готовности") : uiText("Готовность")) + " " + progressText(value) : uiText("Готовность не записана");
        cell.title = descriptor + (context ? " · " + context : "");
        if (row && !closed && !presenting && !row.missing) {
          const edit = button(known ? text : uiText("Указать"), "gantt-percent-edit", event =>
            choose(row.id, {field:"readiness", trigger:event.currentTarget}, false, entryKey));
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
      function progressBand(className, left, right, start, end, value) {
        const band = node("span", "gantt-mark " + className);
        band.dataset.layer = "range";
        band.style.left = left * 100 + "%";
        band.style.width = (right - left) * 100 + "%";
        const filled = visibleFill(start, end, period, value);
        if (filled === null) band.classList.add("is-unknown");
        else {
          const fill = node("span", "gantt-fill");
          fill.style.width = filled + "%";
          band.append(fill);
        }
        return band;
      }
      function groupRow(key, label, depth, caption, meta = "", span = null, expandable = true, value, estimated, selection = key, exclusion) {
        const tr = body.insertRow();
        tr.className = caption === uiText("КР") ? "gantt-group gantt-result" : "gantt-group gantt-section";
        if (selection === rootKey) tr.classList.add("gantt-root");
        const fold = node("div", "gantt-fold gantt-group-controls");
        fold.style.setProperty("--depth", selection === rootKey ? 0 : Math.min(depth + 1, 6));
        if (expandable) fold.append(toggleButton(key, label, "gantt-group-toggle"));
        else fold.append(node("span", "gantt-fold-space"));
        const pick = button("", "gantt-group-select", event => activateRow(event, selection));
        pick.dataset.selection = selection;
        const prefix = kindPrefix(caption, label);
        if (prefix) pick.append(node("span", "gantt-tree-kind", prefix));
        pick.append(node("span", "gantt-group-label", label));
        if (selection.startsWith("group/")) exclusion ||= plan.exclusions?.find(item => item.kind === "group" && item.id === selection.slice(6));
        if (exclusion) {
          tr.classList.add("gantt-excluded");
          pick.append(node("span", "gantt-scope-label", planScopeLabel(exclusion)));
        }
        if (meta) pick.append(node("small", "", meta));
        fold.append(pick);
        tr.insertCell().append(fold);
        tr.addEventListener("click", event => { if (!event.target.closest("button")) choose(selection); });
        percentage(tr, value, estimated);
        const rest = tr.insertCell();
        rest.className = "gantt-cell-track";
        rest.colSpan = mode === "chart" ? 1 : Object.keys(timelineDates).length;
        if (mode === "chart") {
          const lane = track(true);
          if (span) {
            const start = Math.max(period.start, dayOf(span.start)), end = Math.min(period.start + period.size, dayOf(span.end) + 1);
            lane.title = uiText("Диапазон известных дат работ · ") + dateText(span.start) + " — " + dateText(span.end);
            if (end > start) {
              lane.append(progressBand("gantt-tree-span", (start - period.start) / period.size,
                (end - period.start) / period.size, span.start, span.end, value));
            }
          }
          if (!span && caption) {
            const note = node("span", "gantt-mark gantt-undated", uiText("Без дат"));
            note.dataset.layer = "notes";
            lane.append(note);
          }
          rest.append(lane);
        } else if (span) {
          rest.textContent = dateText(span.start) + " — " + dateText(span.end);
          rest.title = uiText("Диапазон известных дат работ");
        }
      }
      groupRow(rootKey, plan.title, 0, "", "", recordedSpan(plan.items), !!plan.items.length || !!plan.tree?.length,
        plan.progress?.value, plan.progress?.hasEstimates);
      if (grouping === "tree") {
        const entries = treeRows(plan, scope, folded);
        const all = treeRows(plan, scope, new Set());
        const spans = branchDates(all, Object.keys(timelineDates));
        scopeRows = [...new Map(all.filter(e => e.row && !e.contextOnly).map(e => [e.id, e.row])).values()];
        for (const entry of folded.has(rootKey) ? [] : entries) {
          if (entry.row) taskRow(entry.row, entry);
          else groupRow(entry.key, entry.kind === "outside" ? uiText("Другие работы плана") : entry.title, entry.level, {objective:uiText("Цель"), result:uiText("КР")}[entry.kind],
                        "", spans.get(entry.key), entry.expandable, entry.readiness, entry.hasEstimates,
                        entry.kind === "outside" ? "group/outside" : entry.key, entry.exclusion);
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
            groupRow(groupId, label, 0, "", String(rows.length), recordedSpan(rows), true, null, false, "group/" + groupId);
            if (folded.has(groupId)) continue;
          }
          for (const row of rows) taskRow(row);
        }
      }
      function taskRow(row, entry) {
        const tr = body.insertRow();
        const exclusion = entry?.exclusion || row.exclusion;
        const occurrence = entry?.key || null;
        if (exclusion) tr.classList.add("gantt-excluded");
        const title = tr.insertCell(); title.className = "gantt-row-name";
        title.style.setProperty("--depth", Math.min((entry?.level ?? (grouping === "none" ? 0 : 1)) + 1, 6));
        if (row.missing && !closed) {
          title.append(node("span", "gantt-missing", uiText("Карточка недоступна")));
          percentage(tr, null);
          const cell = tr.insertCell();
          if (mode === "chart") {
            cell.className = "gantt-cell-track";
            cell.append(track(false));
          } else cell.colSpan = Object.keys(timelineDates).length;
          return;
        }
        if (entry) {
          if (entry.expandable) title.append(toggleButton(entry.key, row.title, "gantt-tree-toggle"));
          if (entry.reference) {
            const ref = button("↗ " + (row.title || row.id), "gantt-tree-reference", event => activateRow(event, row.id, occurrence));
            const context = entry.contextOnly ? uiText("Родительская работа") : uiText("Общая работа");
            ref.title = context + uiText(" · открыть карточку");
            title.append(ref);
            if (exclusion) title.append(node("span", "gantt-scope-label", planScopeLabel(exclusion)));
            percentage(tr, row.readiness?.value, row.readiness?.kind === "estimate", "", row, occurrence);
            const cell = tr.insertCell();
            if (mode === "chart") {
              cell.className = "gantt-cell-track";
              const lane = track(false), note = node("span", "gantt-mark gantt-undated", context);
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
        const task = button("", "gantt-task", event => activateRow(event, row.id, occurrence));
        task.append(node("span", "gantt-task-title", row.title || row.id));
        if (exclusion) task.append(node("span", "gantt-scope-label", planScopeLabel(exclusion)));
        task.dataset.selection = row.id;
        const dependent = entry?.resultId && entry.linkedToResult === false;
        if (dependent) task.title = uiText("Подработа в этой ветви. Её готовность не входит в расчёт КР.");
        if (row.missing) task.append(node("small", "gantt-missing", uiText("Карточка была недоступна")));
        if (row.kind === "milestone") {
          tr.classList.add("gantt-milestone");
          task.prepend(node("span", "gantt-milestone-label", uiText("Веха")));
        }
        title.append(task);
        const measured = row.readiness?.value;
        const state = scheduleState(row, statusDay);
        if (state.kind && !exclusion) tr.classList.add("has-" + state.kind);
        const progress = percentage(tr, measured, row.readiness?.kind === "estimate", exclusion ? planScopeLabel(exclusion) : state.text, row, occurrence);
        if (mode === "list") {
          for (const field of Object.keys(timelineDates)) tr.insertCell().textContent = row[field] ? dateText(row[field]) : "—";
        } else {
          const lane = track(false);
          const schedule = Object.entries(timelineDates).filter(([field]) => row[field])
            .map(([field, label]) => label + " " + dateText(row[field])).join(" · ");
          task.setAttribute("aria-label", (row.kind === "milestone" ? uiText("Веха. ") : "") + (row.title || row.id) + ". " + progress.title + ". " + (schedule || uiText("Без дат")));
          lane.title = [progress.title, schedule || uiText("Без дат")].join(" · ");
          const signs = {earlier: uiText("← Раньше"), later: uiText("Позже →"), outside: uiText("За пределами окна"), undated: uiText("Без дат"), invalid: uiText("Проверить даты")};
          const marks = scheduleMarks(row, period);
          const range = marks.find(mark => mark.kind === "range");
          if (range && !range.before) marks.push({kind: "start", at: range.at + .5 / period.size});
          for (const mark of marks) {
            const symbol = mark.kind === "range"
              ? progressBand("gantt-range", mark.at, mark.end, row.start, intervalEnd(row), measured)
              : node("span", "gantt-mark gantt-" + mark.kind, signs[mark.kind]);
            symbol.dataset.layer = signs[mark.kind] ? "notes" : mark.kind;
            if (mark.at !== undefined) symbol.style.left = mark.at * 100 + "%";
            if (timelineDates[mark.kind]) symbol.title = timelineDates[mark.kind] + " · " + dateText(row[mark.kind]);
            if (mark.kind === "range") {
              symbol.classList.toggle("cut-start", mark.before); symbol.classList.toggle("cut-end", mark.after);
            }
            lane.append(symbol);
            if (!closed && !presenting && (mark.kind === "due" || mark.kind === "forecast")) {
              const grip = node("span", "gantt-grip grip-" + mark.kind);
              grip.dataset.layer = mark.kind;
              grip.title = symbol.title + uiText(" · перетащить");
              grip.style.left = symbol.style.left;
              grip.addEventListener("pointerdown", event => dragDate(event, grip, lane, row, mark.kind));
              lane.append(grip);
            }
          }
          const cell = tr.insertCell();
          cell.className = "gantt-cell-track";
          cell.append(lane);
        }
        tr.addEventListener("click", event => { if (!event.target.closest("button,.gantt-grip")) choose(row.id, null, false, occurrence); });
      }
      function track(group) {
        const lane = node("div", group ? "gantt-lane gantt-group-lane" : "gantt-lane");
        const deadline = dayOf(plan.project?.due);
        if (deadline !== null && deadline >= period.start && deadline < period.start + period.size) {
          const line = node("span", "gantt-project-deadline");
          line.dataset.layer = "project";
          line.style.left = (deadline - period.start + .5) / period.size * 100 + "%";
          line.title = uiText("Срок проекта · ") + dateText(plan.project.due);
          lane.append(line);
        }
        if (cursorVisible) {
          const line = node("span", "gantt-now");
          line.dataset.layer = "now";
          line.style.left = (todayOnScale * 100) + "%"; line.title = cursorLabel + " · " + shortDay(today); lane.append(line);
        }
        return lane;
      }
      function dragDate(event, grip, lane, row, field) {
        if (!event.isPrimary || event.button !== 0) return;
        const initialX = event.clientX, width = lane.getBoundingClientRect().width;
        if (savedRefresh || editorDialogOpen()) return;
        ++refreshVersion; dragging = true;
        grip.setPointerCapture(event.pointerId);
        const tip = node("span", "gantt-drag-tip");
        let moved = false, newDate = null;
        function move(e) {
          if (Math.abs(e.clientX - initialX) < 4 && !moved) return;
          moved = true;
          const offset = Math.round((e.clientX - initialX) / width * period.size);
          const proposed = dayOf(row[field]) + offset;
          if (proposed < dayOf("0001-01-01") || proposed > dayOf("9999-12-31")) return;
          newDate = isoDay(proposed);
          tip.textContent = timelineDates[field] + " · " + dateText(newDate); lane.append(tip);
        }
        function finish(e) {
          dragging = false;
          grip.removeEventListener("pointermove", move);
          grip.removeEventListener("pointerup", finish);
          grip.removeEventListener("pointercancel", finish);
          tip.remove();
          updateCalendarDay();
          if (e.type === "pointerup") choose(row.id, moved && newDate ? {field, value: newDate} : undefined);
        }
        grip.addEventListener("pointermove", move); grip.addEventListener("pointerup", finish); grip.addEventListener("pointercancel", finish);
      }
      if (mode === "chart") {
        const sheet = node("div", "gantt-chart-sheet");
        sheet.append(table); board.append(sheet);
        sizing.disconnect(); sizing.observe(sheet);
      } else { sizing.disconnect(); board.append(table); }
      if (!scopeRows.length) board.append(node("p", "gantt-empty", scope ? uiText("В выбранной группе пока нет работ.") : projectView ? uiText("В проекте пока нет работ.") : uiText("В этом плане пока нет задач.")));
      const legend = node("div", "gantt-legend");
      legend.dataset.layer = "legend";
      if (mode === "chart") {
        const markers = [];
        if (body.querySelector('[data-layer="range"]')) markers.push(["range", uiText("Интервал и готовность")]);
        if (body.querySelector(".is-unknown")) markers.push(["unknown", uiText("Готовность не указана"), "range"]);
        if (body.querySelector(":is(.has-completion,.has-finished) .gantt-range")) markers.push(["finished", uiText("Завершено"), "range"]);
        if (body.querySelector(":is(.has-closed,.has-cancelled) .gantt-range")) markers.push(["terminal", uiText("Закрыто или отменено"), "range"]);
        if (body.querySelector(".has-overdue .gantt-range")) markers.push(["overdue", uiText("Дата прошла, завершение не записано"), "range"]);
        if (body.querySelector(".has-delay .gantt-range")) markers.push(["delay", uiText("Прогноз позже срока или базы"), "range"]);
        for (const [key, label] of Object.entries(timelineDates)) {
          if (body.querySelector(".gantt-mark.gantt-" + key)) markers.push([key, label]);
        }
        if (cursorVisible) markers.push(["now", cursorLabel + " · " + shortDay(today)]);
        if (body.querySelector(".gantt-project-deadline")) markers.push(["project-deadline", uiText("Срок проекта · ") + dateText(plan.project.due), "project"]);
        for (const [key, label, layer = key] of markers) {
          const entry = node("span", "gantt-legend-item");
          entry.dataset.layer = layer;
          entry.append(node("i", "legend-" + key), node("span", "", label)); legend.append(entry);
        }
      }
      const kpi = presentationMetrics(plan, scopeRows, statusDay);
      const readinessValue = kpi.progress === null ? "" : (kpi.hasEstimates ? "≈" : "") + progressText(kpi.progress);
      total.textContent = readinessValue;
      total.title = readinessValue ? uiText("Готовность плана") + " · " + readinessValue : "";
      if (total.title) total.setAttribute("aria-label", total.title);
      else total.removeAttribute?.("aria-label");
      presentKpi.replaceChildren();
      const kpiPill = (kind, label, value) => {
        const pill = node("span", "gantt-kpi-pill is-" + kind);
        pill.append(node("span", "gantt-kpi-label", label), node("b", "gantt-kpi-value", value));
        return pill;
      };
      if (kpi.progress !== null) {
        presentKpi.append(kpiPill("progress", uiText("Готовность"), (kpi.hasEstimates ? "≈" : "") + progressText(kpi.progress)));
      }
      if (kpi.total > 0) {
        presentKpi.append(kpiPill("done", uiText("Завершено"), `${kpi.completed}/${kpi.total}`));
      }
      if (kpi.milestones > 0) {
        presentKpi.append(kpiPill("milestones", uiText("Вехи"), `${kpi.milestonesDone}/${kpi.milestones}`));
      }
      if (kpi.delayed > 0) {
        presentKpi.append(kpiPill("delay", uiText("Сдвиг"), String(kpi.delayed)));
      }
      if (kpi.overdue > 0) {
        presentKpi.append(kpiPill("overdue", uiText("Просрочено"), String(kpi.overdue)));
      }
      stage.replaceChildren(controls, board, legend);
      arrangePicker();
      controls.scrollLeft = toolbarLeft;
      if (pickerOpen && layerPanel.isConnected && !layerPanel.matches(":popover-open")) layerPanel.showPopover();
      if (pickerFocus?.isConnected) pickerFocus.focus({preventScroll: true});
      applyLayers();
      board.scrollTop = scrollTop;
      board.scrollLeft = scrollLeft;
    }

    function drawInspector(pane) {
      inspector = null;
      const group = describeRow(plan, selected);
      const hasDetail = Boolean(
        (group?.kind === "project" && detail)
        || (group && detail)
        || (closed && selected)
        || (selected && detail)
      );
      view.classList.toggle("has-detail", hasDetail);
      detailPlace.classList.toggle("has-selected", hasDetail);
      function scopeSettings(kind, id, title, exclusion) {
        return {exclusion, scopeButton: presenting ? null : planScopeButton(ui, {plan, kind, id, title, exclusion, refresh:refreshAfterEdit})};
      }
      if (group?.kind === "project" && detail) {
        const project = node("section", "gantt-project-inspector");
        const header = node("div", "gantt-pane-heading");
        const close = button("×", "gantt-close", () => choose(null));
        close.setAttribute("aria-label", uiText("Снять выделение"));
        const title = node("h2", "", detail.title); title.tabIndex = -1;
        header.append(title, close);
        project.append(header, projectUpdatesPanel(ui, {...detail, vaultName:vault},
          presenting ? undefined : () => refreshAfterEdit(uiText("Сводка проекта сохранена."))));
        detailPlace.replaceChildren(project);
      } else if (group && detail) {
        inspector = rowInspector(ui, {task:{...detail, readOnly:closed || detail.readOnly}, group, plan, root,
          ...scopeSettings(group.kind, group.id, group.title, group.exclusion),
          pane, refresh:refreshAfterEdit, deselect: () => choose(null), selectMember: member => {
            if (editorDialogOpen()) return;
            if (scope && !scopeRows.some(row => row.id === member)) {
              scope = "";
              drawChart();
            }
            choose(member);
          }, journal:journalFor(group)});
        detailPlace.replaceChildren(inspector.element);
      } else if (closed && selected) {
        detailPlace.replaceChildren(snapshotInspector(ui, {plan, row: plan.items.find(r => r.id === selected),
          root, urlFor, deselect: () => choose(null)}));
      } else if (selected && detail) {
        const membership = projectView ? {projectId: id} : {planId};
        const row = plan.items.find(r => r.id === selected);
        const entry = selectedEntryKey && grouping === "tree" && plan.tree?.find(e => e.key === selectedEntryKey && e.id === selected);
        const rowUI = {...ui, api: (path, payload) => api(path,
          payload && path.startsWith("plan/") ? {...payload, ...membership} : payload)};
        inspector = rowInspector(rowUI, {task: detail, row, plan, root, urlFor,
          ...scopeSettings("task", selected, row.title, entry?.exclusion || row.exclusion),
          restoreReadinessFocus: trigger => {
            const target = trigger.dataset.readinessTask
              ? [...stage.querySelectorAll(".gantt-percent-edit")].find(button =>
                button.dataset.readinessTask === row.id && button.dataset.entryKey === trigger.dataset.entryKey)
              : detailPlace.querySelector(".gantt-readiness-edit");
            target?.focus({preventScroll:true});
          },
          pane, refresh:refreshAfterEdit, deselect: () => choose(null), selectRelated: async id => {
            const row = plan.items.find(item => item.id === id);
            if (!row) return;
            if (grouping === "tree") revealTask(plan.tree, id, folded);
            else folded.delete(grouping + "/" + (row[grouping] || ""));
            scope = "";
            drawChart();
            await choose(id);
            const tr = [...stage.querySelectorAll("tr[data-task]")].find(tr => tr.dataset.task === id);
            if (tr && !window.matchMedia("(max-width: 600px)").matches) tr.scrollIntoView({block: "nearest"});
          }});
        detailPlace.replaceChildren(inspector.element);
        if (!presenting && !projectView && plan.items.length > 1) {
          const row = plan.items.find(item => item.id === selected);
          const parent = plan.items.find(item => item.id === row.parentId);
          const parents = button(parent ? uiText("Подработа · ") + parent.title : uiText("Вложенность работы"), "gantt-action gantt-parent-editor", () => {
            const form = node("form", "gantt-form");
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
            const dialog = openEditorDialog({title:uiText("Вложенность работы"), context:row.title, trigger:parents,
              content:form, initialFocus:select, isBusy:() => save.disabled});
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
      } else {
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
        else next.append(node("p", "gantt-empty", uiText("Предстоящие сроки не указаны.")));
        const undated = rows.filter(r => Object.keys(timelineDates).every(field => !r[field]));
        const open = node("div"); open.append(node("h3", "", uiText("Без дат")));
        if (undated.length) {
          for (const row of undated) open.append(button(row.title, "gantt-action", () => choose(row.id)));
        } else open.append(node("p", "gantt-empty", uiText("Таких задач нет.")));
        overview.append(next, open);
        fold.append(summary, overview);
        fold.open = overviewOpen;
        fold.addEventListener("toggle", () => { if (fold.isConnected) overviewOpen = fold.open; });
        detailPlace.replaceChildren(fold);
      }
    }
    if (selected && hasSelection(plan, selected)) {
      detail = await readDetail(selected);
    }
    else if (selected) setSelected(null);
    if (view.isConnected) {
      drawChart();
      drawInspector();
      if (selected) stage.querySelector(".is-selected")?.scrollIntoView({block:"center"});
      if (!closed) {
        let timer;
        const scheduleMidnight = () => {
          const now = new Date();
          const midnight = new Date(now);
          midnight.setHours(24, 0, 0, 0);
          timer = setTimeout(() => {
            if (!view.isConnected) return;
            updateCalendarDay();
            scheduleMidnight();
          }, midnight - now);
        };
        scheduleMidnight();
        life.signal.addEventListener("abort", () => clearTimeout(timer), {once:true});
      }
    }
    function updateCalendarDay() {
      if (closed || dragging) return;
      const currentDay = todayDay();
      if (currentDay === today) return;
      today = currentDay;
      if (!period.zoom) period = fit();
      drawChart();
      if (!selected) drawInspector();
    }
  };
}
