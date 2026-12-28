import {uiText} from "../shared/i18n.js";
import {showToast} from "../shared/toast.js";
import {copyText} from "../shared/clipboard.js";
import {svgIcon} from "../shared/dom.js";
import {readStorage, writeStorage} from "../shared/storage.js";
import {progressText, progressValue, scheduleState} from "./gantt-axis.js";
import {selectionParams} from "./gantt-rows.js";
export {openQuickMeasureModal} from "./delivery-measure-modal.js";

export const DEFAULT_TITLE_COL_WIDTH = 43;
const COL_WIDTH_STORAGE_KEY = "second-brain:gantt-col-width";

export function clampColumnWidth(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return DEFAULT_TITLE_COL_WIDTH;
  return Math.round(Math.min(65, Math.max(22, num)) * 10) / 10;
}

const defaultColumn = okrLayout => okrLayout ? 55 : DEFAULT_TITLE_COL_WIDTH;

export function readTitleColWidth(okrLayout = false) {
  return clampColumnWidth(readStorage(COL_WIDTH_STORAGE_KEY) ?? defaultColumn(okrLayout));
}

export function writeTitleColWidth(value) {
  writeStorage(COL_WIDTH_STORAGE_KEY, value);
}

export function presentationMetrics(plan, rows, statusDay) {
  let total = 0, completed = 0, delayed = 0, overdue = 0, milestones = 0, milestonesDone = 0;
  for (const row of rows || []) {
    if (!row || row.missing || row.exclusion) continue;
    const kind = scheduleState(row, statusDay).kind;
    if (kind === "cancelled") continue;
    total += 1;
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
    total,
    completed,
    delayed,
    overdue,
    milestones,
    milestonesDone,
    progress: overall,
    hasEstimates: Boolean(plan?.progress?.hasEstimates),
  };
}

export function hasPresentationParam(hash = "") {
  const query = String(hash).split("?")[1] || "";
  return new URLSearchParams(query).get("present") === "1";
}

export function ganttHash({id, projectView = false, task = null, scope = "", group = false, present = false, draft = null, krKind = ""}) {
  const params = selectionParams(task, projectView ? null : scope, group);
  if (present) params.set("present", "1");
  if (!projectView && (draft === "1" || draft === "0")) params.set("draft", draft);
  if (!projectView && krKind) params.set("krKind", krKind);
  return (projectView ? "#project-gantt/" : "#plan/") + encodeURIComponent(id) + (params.size ? "?" + params : "");
}

export function ganttShareURL(currentHref, hash) {
  const url = new URL(currentHref);
  url.searchParams.delete("embed");
  url.searchParams.delete("binding");
  url.hash = hash || "";
  return url.href;
}

export function urlFor(id, task, scope, group = false, present = false) {
  return ganttHash({id, task, scope, group, present});
}

export function announceStatus(feedback, message, toast = true) {
  feedback.textContent = message;
  if (message && toast) showToast(message, {kind: "ok"});
}

export function syncPresentationButton(ui, {view, presentButton, presenting}) {
  if (!view.isConnected) return;
  const {node} = ui;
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
      svgIcon(["M2 3.5h12v7.5H2z", "M5.5 13.5h5", "M8 11v2.5"], 14),
      node("span", "", uiText("Показ")),
    );
  }
}

export function createShareControls(ui, {view, feedback, liveStatus, shareManual, getShareHash, onTogglePresent}) {
  const {node, button} = ui;
  function clearShareManual() {
    shareManual.hidden = true;
    shareManual.replaceChildren();
  }
  const copyLinkButton = button("", "gantt-tool gantt-tool-ghost gantt-icon-btn gantt-copy-link", async () => {
    const shareUrl = ganttShareURL(location.href, getShareHash());
    clearShareManual();
    const result = await copyText(shareUrl, {focusTarget: copyLinkButton});
    if (!view.isConnected) return;
    if (result.ok) {
      announceStatus(liveStatus || feedback, uiText("Ссылка скопирована."));
      return;
    }
    const manualField = node("input", "copy-box-input gantt-share-input");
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
  copyLinkButton.append(svgIcon([
    "M6.5 9.5l3-3",
    "M8.5 4.5l1.1-1.1a2.5 2.5 0 0 1 3.5 3.5L12 8",
    "M7.5 11.5l-1.1 1.1a2.5 2.5 0 0 1-3.5-3.5L4 8",
  ], 15));

  const printButton = button("", "gantt-tool gantt-tool-ghost gantt-print-button", () => {
    globalThis.window?.print?.();
  });
  printButton.dataset.control = "print";
  printButton.setAttribute("aria-label", uiText("Печать / PDF"));
  printButton.title = uiText("Печать / PDF");
  printButton.append(
    svgIcon(["M4.5 6V2.5h7V6", "M4.5 11H3a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v3a1 1 0 0 1-1 1h-1.5", "M4.5 9.5h7v4h-7z"], 14),
    node("span", "", "PDF"),
  );

  const presentButton = button("", "gantt-tool gantt-tool-ghost gantt-present-toggle", onTogglePresent);
  presentButton.dataset.control = "present";

  return {copyLinkButton, printButton, presentButton, clearShareManual};
}

export function renderPresentSummary(ui, {plan, scopeRows, statusDay, total, presentKpi, draftShowMode = false}) {
  const {node} = ui;
  if (draftShowMode) {
    total.textContent = "";
    total.hidden = true;
    total.removeAttribute?.("aria-label");
    presentKpi.replaceChildren(node("span", "kr-draft-badge", uiText("Драфт плана · без текущих %")));
    return;
  }
  total.hidden = false;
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
  if (kpi.total > 0) presentKpi.append(kpiPill("done", uiText("Завершено"), `${kpi.completed}/${kpi.total}`));
  if (kpi.milestones > 0) presentKpi.append(kpiPill("milestones", uiText("Вехи"), `${kpi.milestonesDone}/${kpi.milestones}`));
  if (kpi.delayed > 0) presentKpi.append(kpiPill("delay", uiText("Сдвиг"), String(kpi.delayed)));
  if (kpi.overdue > 0) presentKpi.append(kpiPill("overdue", uiText("Просрочено"), String(kpi.overdue)));
}

export function attachColResizer(ctx, workHead, table) {
  const {ui, stage, getTitleColWidth, setTitleColWidth, onFitTicks, onDrawLinks} = ctx;
  const resizer = ui.node("span", "gantt-col-resizer");
  resizer.setAttribute("role", "separator");
  resizer.setAttribute("aria-orientation", "vertical");
  resizer.setAttribute("aria-label", uiText("Изменить ширину колонки работ"));
  resizer.setAttribute("aria-valuemin", "22");
  resizer.setAttribute("aria-valuemax", "65");
  resizer.setAttribute("aria-valuenow", String(Math.round(getTitleColWidth())));
  resizer.tabIndex = 0;
  const updateWidth = width => {
    setTitleColWidth(width);
    stage.style.setProperty("--gantt-title-col", width + "%");
    resizer.setAttribute("aria-valuenow", String(Math.round(width)));
    onFitTicks();
    onDrawLinks();
  };
  const setColWidth = next => {
    const width = clampColumnWidth(next);
    updateWidth(width);
    writeTitleColWidth(width);
  };
  resizer.addEventListener("dblclick", event => {
    event.preventDefault();
    updateWidth(defaultColumn(ctx.okrLayout));
    writeTitleColWidth(null);
  });
  resizer.addEventListener("keydown", event => {
    if (event.key === "ArrowLeft") { event.preventDefault(); setColWidth(getTitleColWidth() - 3); }
    else if (event.key === "ArrowRight") { event.preventDefault(); setColWidth(getTitleColWidth() + 3); }
    else if (event.key === "Home") { event.preventDefault(); setColWidth(defaultColumn(ctx.okrLayout)); }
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
    const move = e => updateWidth(clampColumnWidth((startWidth + (e.clientX - startX)) / tableWidth * 100));
    const end = () => {
      document.body?.classList?.remove("gantt-resizing");
      resizer.removeEventListener("pointermove", move);
      resizer.removeEventListener("pointerup", end);
      resizer.removeEventListener("pointercancel", end);
      writeTitleColWidth(getTitleColWidth());
    };
    resizer.addEventListener("pointermove", move);
    resizer.addEventListener("pointerup", end);
    resizer.addEventListener("pointercancel", end);
  });
  workHead.append(resizer);
}

export function isTypingTarget(target) {
  if (!target) return false;
  const tag = String(target.tagName || "").toUpperCase();
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if (target.isContentEditable) return true;
  return typeof target.closest === "function" && Boolean(target.closest("input, textarea, select, [contenteditable]"));
}
