import {uiText} from "../shared/i18n.js";
import {renderConflictAction} from "../shared/conflict.js";
import {editorDialogOpen, openEditorDialog, rememberFocus, restoreFocus} from "../shared/editor-dialog.js";

function parsePercent(raw) {
  const text = String(raw ?? "").trim().replace(",", ".");
  if (!text) return NaN;
  const num = Number(text);
  return Number.isFinite(num) ? num : NaN;
}

function formatPct(num) {
  return String(Math.round(num * 100) / 100);
}

export function toFractions(pcts) {
  const total = pcts.reduce((acc, v) => acc + v, 0);
  if (Math.abs(total - 100) > 0.05) return null;
  const targetUnits = 1000000;
  const scaled = pcts.map(v => Math.round(v * 10000));
  let diff = targetUnits - scaled.reduce((acc, v) => acc + v, 0);
  if (diff > 0) {
    const order = scaled.map((v, i) => ({i, v, frac: (pcts[i] * 10000) - v}))
      .sort((a, b) => (b.v > 0) - (a.v > 0) || b.frac - a.frac);
    for (let k = 0; diff > 0 && order.length; k++) {
      const idx = order[k % order.length].i;
      if (scaled[idx] < targetUnits) { scaled[idx]++; diff--; }
    }
  } else if (diff < 0) {
    const order = scaled.map((v, i) => ({i, v, frac: v - (pcts[i] * 10000)}))
      .filter(x => x.v > 0)
      .sort((a, b) => (b.v >= -diff) - (a.v >= -diff) || b.v - a.v || b.frac - a.frac);
    if (order.length && order[0].v >= -diff) {
      scaled[order[0].i] += diff;
    } else {
      let cursor = 0;
      while (diff < 0 && order.length) {
        const {i} = order[cursor % order.length];
        if (scaled[i] > 0) { scaled[i]--; diff++; }
        cursor++;
        if (cursor > targetUnits * 2) break;
      }
    }
  }
  return scaled.map(units => (units / targetUnits).toFixed(6).replace(/\.?0+$/, "") || "0");
}

function buildWeightControls(ui, form, items) {
  const {node, button} = ui;
  const rows = items.map(item => {
    const row = node("label", "kr-weight-row");
    row.append(node("span", "", item.title || item.id));
    const input = node("input");
    input.type = "number"; input.name = "weight_" + item.id;
    input.min = "0"; input.max = "100"; input.step = "any"; input.required = true;
    const initPct = item.weight != null && Number.isFinite(Number(item.weight))
      ? Math.round(Number(item.weight) * 10000) / 100
      : 0;
    input.value = String(initPct);
    input.setAttribute("aria-label", (item.title || item.id) + ", %");
    row.append(input);
    form.append(row);
    return {id: item.id, input};
  });
  if (!rows.length) form.append(node("p", "gantt-context", uiText("Нет элементов для распределения весов.")));

  const controls = node("div", "kr-weight-actions");
  const sumBadge = node("span", "kr-weight-sum is-invalid");
  sumBadge.setAttribute("aria-live", "polite");

  function updateSum() {
    const vals = rows.map(r => parsePercent(r.input.value));
    const validNums = vals.every(v => Number.isFinite(v) && v >= 0 && v <= 100);
    const total = validNums ? vals.reduce((acc, v) => acc + v, 0) : NaN;
    const ok = Number.isFinite(total) && Math.abs(total - 100) <= 0.0001 + 1e-9;
    sumBadge.textContent = "Σ = " + (Number.isFinite(total) ? formatPct(total) : "—") + "%";
    sumBadge.classList.toggle("is-valid", ok);
    sumBadge.classList.toggle("is-invalid", !ok);
    return {vals, validNums, ok};
  }

  function applyEqual() {
    if (!rows.length) return;
    const base = Math.floor(10000 / rows.length);
    const rem = 10000 - base * rows.length;
    rows.forEach((r, idx) => { r.input.value = formatPct((base + (idx < rem ? 1 : 0)) / 100); });
    updateSum();
  }

  function applyNormalize() {
    if (!rows.length) return;
    const vals = rows.map(r => { const v = parsePercent(r.input.value); return Number.isFinite(v) && v >= 0 ? v : 0; });
    const sum = vals.reduce((acc, v) => acc + v, 0);
    if (sum <= 0) { applyEqual(); return; }
    const rawUnits = vals.map(v => Math.floor(v / sum * 10000));
    const rem = 10000 - rawUnits.reduce((acc, v) => acc + v, 0);
    const order = vals.map((v, idx) => ({idx, frac: (v / sum * 10000) - rawUnits[idx]})).sort((a, b) => b.frac - a.frac);
    for (let i = 0; i < rem; i++) rawUnits[order[i % order.length].idx] += 1;
    rows.forEach((r, idx) => { r.input.value = formatPct(rawUnits[idx] / 100); });
    updateSum();
  }

  controls.append(
    button(uiText("Поровну"), "button button-secondary", applyEqual),
    button(uiText("Нормировать до 100%"), "button button-secondary", applyNormalize),
    sumBadge,
  );
  form.append(controls);
  form.addEventListener("input", updateSum);
  updateSum();
  return {rows, updateSum};
}

export function openWeightModal(ui, {
  scope = "objective",
  ownerId,
  title = "",
  items = [],
  revision = null,
  onSaved = null,
  trigger = null,
}) {
  if (!ownerId || editorDialogOpen()) return null;
  const {node, button} = ui;
  const modalTitle = scope === "objective" ? uiText("Веса КР в цели") : uiText("Веса инициатив в КР");
  const form = node("form", "gantt-form dialog-form kr-weight-modal");
  const {rows, updateSum} = buildWeightControls(ui, form, items);

  const errors = node("div");
  errors.setAttribute("role", "alert");
  const actions = node("div", "work-tools");
  const submit = node("button", "button button-primary", uiText("Сохранить веса"));
  submit.type = "submit";
  submit.disabled = !rows.length;
  actions.append(submit, button(uiText("Отмена"), "button button-secondary", () => dialog.requestClose()));
  form.append(errors, actions);

  const dialog = openEditorDialog({
    title: modalTitle, context: title, trigger, content: form, size: "compact",
    initialFocus: rows[0]?.input || submit, isBusy: () => submit.disabled && form.inert,
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!rows.length || form.inert) return;
    const {vals, validNums, ok} = updateSum();
    errors.replaceChildren();
    if (!validNums) { errors.append(ui.notice(uiText("Укажите веса от 0 до 100% для всех строк."))); return; }
    const fractions = ok ? toFractions(vals) : null;
    if (!fractions) { errors.append(ui.notice(uiText("Сумма весов должна равняться 100%."))); return; }
    const previousFocus = rememberFocus(form);
    submit.disabled = form.inert = true;
    try {
      const saved = await ui.api("plan/okr/weights", {
        scope, ownerId, items: rows.map((r, idx) => ({id: r.id, weight: fractions[idx]})),
        ...(revision ? {revision} : {}),
      });
      dialog.close();
      if (typeof onSaved === "function") await onSaved(saved);
    } catch (error) {
      renderConflictAction(errors, error, {
        reloadLabel: uiText("Перечитать данные"), buttonClass: "text-link",
        onReload: () => dialog.requestClose(() => ui.go(location.hash)),
        noticeFn: ui.notice, buttonFn: ui.button,
      });
      errors.scrollIntoView?.({block: "nearest"});
    } finally {
      submit.disabled = form.inert = false;
      if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => errors.querySelector("button") || submit});
    }
  });
  return dialog;
}
