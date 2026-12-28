import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {dayOf} from "../second_brain/web/gantt/gantt-axis.js";
import {krKindClass, krTypeBadge, krWeightBadge, resolveKrKind, statusChip} from "../second_brain/web/gantt/kr-type-badge.js";
import {renderMetricGanttTrack, renderMonthlyMetricBand, renderQuarterlyMetricBand} from "../second_brain/web/gantt/delivery-metric-band.js";
import {openQuickMeasureModal} from "../second_brain/web/gantt/delivery-measure-modal.js";
import {krDueSummary, readinessLabel} from "../second_brain/web/gantt/gantt-okr-values.js";
import {acceptsMetric, renderOutcomeRow} from "../second_brain/web/gantt/gantt-outcome-row.js";
import {appendCaption, metricReading} from "../second_brain/web/gantt/metric-caption.js";
import {renderRowMetrics} from "../second_brain/web/gantt/gantt-metrics.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("krTypeBadge and statusChip render literal classes, SVG icons, weight badges, and WCAG 1.4.1 labels", () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);
    assert.equal(resolveKrKind({outcome: {mode: "metric"}, criteria: [{period: "month", mode: "every"}]}), "monthly_metric");
    assert.equal(resolveKrKind({outcome: {mode: "metric"}, criteria: [{period: "quarter"}]}), "quarterly_metric");
    assert.equal(resolveKrKind({outcome: {mode: "deadline", dueMonth: "2027-02"}}), "deadline");
    assert.equal(krKindClass("monthly_metric"), "kr-kind-monthly_metric");

    const monthlyBadge = krTypeBadge(ui, "monthly_metric", "0.4");
    assert.ok(monthlyBadge.classList.contains("kr-type-badge"));
    assert.ok(monthlyBadge.classList.contains("kr-kind-monthly_metric"));
    assert.ok(monthlyBadge.querySelector("svg"));
    assert.match(monthlyBadge.querySelector(".kr-weight-badge").textContent, /^40\s*%$/);
    assert.equal(krWeightBadge(ui, null), null);

    const quarterlyBadge = krTypeBadge(ui, "quarterly_metric", "0.6");
    assert.ok(quarterlyBadge.classList.contains("kr-kind-quarterly_metric"));
    const deadlineBadge = krTypeBadge(ui, "deadline", "0.1");
    assert.ok(deadlineBadge.classList.contains("kr-kind-deadline"));

    for (const [state, tone] of [
      ["met", "is-tone-ok"],
      ["missed", "is-tone-danger"],
      ["missing", "is-tone-danger"],
      ["interim", "is-tone-warn"],
      ["future", "is-tone-muted"],
      ["unavailable", "is-tone-warn"],
      ["stale", "is-tone-warn"],
      ["incompatible", "is-tone-warn"],
      ["noBase", "is-tone-warn"],
    ]) {
      const chip = statusChip(ui, state);
      assert.ok(chip.classList.contains("kr-status-chip"));
      assert.ok(chip.classList.contains(tone));
      assert.ok(chip.querySelector("svg"));
      assert.ok(chip.getAttribute("aria-label"));
    }
  } finally {
    cleanup();
  }
});

test("delivery-metric-band renders monthly_metric, quarterly_metric, draftShowMode, empty state, and Gantt tracks", () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);
    const months = ["2027-01", "2027-02", "2027-03"];
    const monthlyResult = {
      id: "kr17",
      title: "КР 1.7 · Стресс-тесты",
      krKind: "monthly_metric",
      weight: "0.4",
      readiness: "75",
      closedMonths: {met: 1, totalClosed: 2, totalQuarter: 3},
      monthSeries: [
        {
          month: "2027-01", state: "met", monthScore: "100",
          criteria: [{id: "c1", title: "Прогоны", shortLabel: "Прогоны", kind: "numeric", unit: "прогонов", operator: ">=", target: "4", met: true, measurement: {value: "5", date: "2027-01-28", displayNote: "117к vs 91к/ч"}}],
        },
        {
          month: "2027-02", state: "missed", monthScore: "50",
          criteria: [{id: "c1", title: "Прогоны", shortLabel: "Прогоны", kind: "numeric", unit: "прогонов", operator: ">=", target: "4", met: false, measurement: {value: "3", date: "2027-02-26", displayNote: "скрыть при unavailable", source: {unavailable: true}}}],
        },
        {
          month: "2027-03", state: "future", monthScore: null,
          criteria: [{id: "c1", title: "Прогоны", shortLabel: "Прогоны", kind: "numeric", unit: "прогонов", operator: ">=", target: "4"}],
        },
      ],
    };

    let measured = null;
    const band = renderMonthlyMetricBand(ui, monthlyResult, {
      report: {id: "p1", months, readOnly: false, snapshotId: null},
      asOf: "2027-02-28",
      onMeasure: args => { measured = args; },
      resultURL: id => "#okr/" + id,
    });
    assert.ok(band.classList.contains("delivery-band-monthly"));
    assert.equal(band.querySelectorAll(".delivery-month-cell").length, 3);
    assert.match(band.querySelector(".delivery-closed-months").textContent, /1 из 3 мес\./);
    assert.match(band.textAll(), /117к vs 91к\/ч/);
    assert.doesNotMatch(band.textAll(), /скрыть при unavailable/);
    band.querySelector("button.delivery-criterion-row").click();
    assert.equal(measured.month, "2027-01");
    assert.equal(measured.criterion.id, "c1");

    const draftBand = renderMonthlyMetricBand(ui, monthlyResult, {
      report: {id: "p1", months},
      draftShowMode: true,
    });
    assert.equal(draftBand.querySelector(".delivery-closed-months"), null);
    assert.doesNotMatch(draftBand.textAll(), /117к vs 91к\/ч/);
    assert.doesNotMatch(draftBand.textAll(), /1 из 3 мес/);
    assert.match(draftBand.textAll(), /Запланировано/);
    assert.equal(draftBand.querySelectorAll(".kr-status-chip").length, 1);

    const emptyBand = renderMonthlyMetricBand(ui, {id: "empty", title: "Без критериев", krKind: "monthly_metric", monthSeries: []}, {
      report: {id: "p1", months},
      resultURL: id => "#okr/" + id,
    });
    assert.ok(emptyBand.querySelector(".delivery-empty-criteria"));

    const quarterlyResult = {
      id: "kr31",
      title: "КР 3.1 · Единая платформа",
      krKind: "quarterly_metric",
      weight: "0.6",
      readiness: "75",
      quarterMetrics: [{
        id: "q1", title: "Доля тестов", kind: "numeric", unit: "%", operator: ">=", target: "60", proportional: true,
        measurement: {value: "45", date: "2027-02-26", displayNote: "Февральский срез"},
        trend: [{month: "2027-01", value: "20"}, {month: "2027-02", value: "45"}],
      }],
    };
    const qBand = renderQuarterlyMetricBand(ui, quarterlyResult, {report: {id: "p1", months}});
    assert.ok(qBand.classList.contains("delivery-band-quarterly"));
    assert.match(qBand.querySelector(".delivery-quarter-trend").textContent, /Динамика:/);
    assert.match(qBand.textAll(), /Февральский срез/);

    const qDraftBand = renderQuarterlyMetricBand(ui, quarterlyResult, {report: {id: "p1", months}, draftShowMode: true});
    assert.ok(qDraftBand.querySelector(".delivery-quarter-track.is-planned"));
    assert.equal(qDraftBand.querySelectorAll(".kr-status-chip").length, 1);
    assert.equal(qDraftBand.querySelector(".delivery-quarter-trend"), null);

    const lane = doc.createElement("div");
    const period = {start: dayOf("2027-01-01"), size: 90};
    assert.equal(renderMetricGanttTrack(ui, lane, monthlyResult, period, {months}), true);
    assert.equal(lane.querySelectorAll(".gantt-metric-segment.kr-kind-monthly_metric").length, 3);

    const qLane = doc.createElement("div");
    assert.equal(renderMetricGanttTrack(ui, qLane, quarterlyResult, period, {months, draftShowMode: true}), true);
    assert.equal(qLane.querySelectorAll(".gantt-metric-segment.kr-kind-quarterly_metric.is-planned").length, 1);

    // Partial-quarter monthly metric starting in Feb: Jan is inactive, totalQuarter=2, Gantt draws only 2 segments
    const twoMonthResult = {
      id: "kr35",
      title: "КР 3.5 · Метрики фев–мар",
      krKind: "monthly_metric",
      weight: "0.3",
      outcome: {mode: "monthly_metric", start: "2027-02-01"},
      closedMonths: {met: 1, totalClosed: 1, totalQuarter: 2},
      monthSeries: [
        {month: "2027-01", state: "inactive", monthScore: null, criteria: []},
        {month: "2027-02", state: "met", monthScore: "100", criteria: [{id: "m1", title: "Доля", shortLabel: "Стресс-тесты через UI", kind: "numeric", unit: "%", operator: ">=", target: "60", met: true, measurement: {value: "65", date: "2027-02-26"}}]},
        {month: "2027-03", state: "future", monthScore: null, criteria: [{id: "m1", title: "Доля", shortLabel: "Стресс-тесты через UI", kind: "numeric", unit: "%", operator: ">=", target: "60"}]},
      ],
    };
    const twoMonthBand = renderMonthlyMetricBand(ui, twoMonthResult, {report: {id: "p1", months}, asOf: "2027-02-28"});
    assert.match(twoMonthBand.querySelector(".delivery-closed-months").textContent, /1 из 2 мес\./);
    assert.equal(twoMonthBand.querySelectorAll(".delivery-month-cell.is-inactive-month").length, 1);
    assert.match(twoMonthBand.querySelector(".delivery-month-cell.is-inactive-month").textAll(), /Не в периоде/);
    const twoMonthDraft = renderMonthlyMetricBand(ui, twoMonthResult, {report: {id: "p1", months}, draftShowMode: true});
    assert.ok(twoMonthDraft.querySelector(".delivery-criterion-row.is-planned-row"));
    assert.equal(twoMonthDraft.querySelectorAll(".delivery-month-cell.is-inactive-month").length, 1);
    const twoMonthLane = doc.createElement("div");
    assert.equal(renderMetricGanttTrack(ui, twoMonthLane, twoMonthResult, period, {months, draftShowMode: true}), true);
    assert.equal(twoMonthLane.querySelectorAll(".gantt-metric-segment.kr-kind-monthly_metric").length, 2);
  } finally {
    cleanup();
  }
});

test("openQuickMeasureModal validates date/month/displayNote, retains inputs on 409, and submits observe payload", async () => {
  const {doc, cleanup} = installDOM({trackTimers: true});
  try {
    const calls = [];
    let failConflict = true;
    const ui = makeUI(doc, {
      api: async (endpoint, payload) => {
        calls.push({endpoint, payload});
        if (endpoint.startsWith("plan/okr-sources")) {
          return {items: [{id: "n1", title: "Отчёт", path: "Notes/R.md"}], total: 1, truncated: false};
        }
        if (endpoint.startsWith("plan/okr-source-lines")) {
          return {items: [{line: 4, ref: "r4", quote: "Проведено 5 прогонов"}], total: 1, truncated: false};
        }
        if (endpoint === "plan/okr/observe" && failConflict) {
          failConflict = false;
          const err = new Error("Conflict");
          err.status = 409;
          throw err;
        }
        return {ok: true};
      },
    });
    const result = {
      id: "kr17",
      title: "КР 1.7",
      revision: "rev-1",
      criteria: [
        {id: "c1", title: "Прогоны", kind: "numeric", unit: "прогонов", operator: ">=", target: "4", monthlyTargets: {"2027-01": "3"}},
        {id: "c2", title: "Доля", kind: "numeric", unit: "%", operator: ">=", target: "100", ratio: true},
      ],
    };
    let savedDone = false;
    openQuickMeasureModal(ui, {
      result,
      criterion: result.criteria[0],
      month: "2027-01",
      today: "2027-02-15",
      onSaved: () => { savedDone = true; },
    });
    const form = doc.body.querySelector("form.kr-measure-modal");
    assert.ok(form);
    assert.equal(form.querySelector('input[name="date"]').value, "2027-01-31");
    assert.match(form.querySelector(".kr-measure-target-hint").textContent, /3 прогонов/);

    // Select source
    const [fileSel, lineSel] = form.querySelectorAll("fieldset.okr-proof-picker select");
    await new Promise(r => setTimeout(r, 20));
    fileSel.value = "0";
    fileSel.dispatch("change");
    await new Promise(r => setTimeout(r, 20));
    lineSel.value = "0";
    lineSel.dispatch("change");

    // Wrong month triggers validation error without closing modal
    form.querySelector('input[name="value"]').value = "5";
    form.querySelector('input[name="date"]').value = "2027-02-01";
    form.querySelector('input[name="displayNote"]').value = "117к vs 91к/ч";
    await form.trigger("submit");
    assert.match(form.textAll(), /выбранному месяцу/);
    assert.equal(editorDialogOpen(), true);

    // Fix date -> 409 conflict displays inline without clearing inputs
    form.querySelector('input[name="date"]').value = "2027-01-28";
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), true);
    assert.equal(form.querySelector('input[name="value"]').value, "5");
    assert.equal(form.querySelector('input[name="displayNote"]').value, "117к vs 91к/ч");
    assert.match(form.textAll(), /Перечитать данные/);

    // Retry succeeds
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), false);
    assert.equal(savedDone, true);
    const last = calls.at(-1);
    assert.equal(last.endpoint, "plan/okr/observe");
    assert.equal(last.payload.displayNote, "117к vs 91к/ч");
    assert.equal(last.payload.value, "5");
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("readinessLabel, acceptsMetric on objectives, renderOutcomeRow list colSpan, and compact boolean suppression", () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);
    assert.match(readinessLabel("monthlyMetricInterim"), /Промежуточный/);
    assert.match(readinessLabel("monthlyMetricPlanned"), /Запланировано/);
    assert.match(readinessLabel("metricPlanned"), /Ожидает/);
    assert.equal(krDueSummary({krKind: "monthly_metric"}, "2027-Q1"), "Ежемесячно · Q1 2027");
    assert.equal(krDueSummary({krKind: "quarterly_metric"}, "2027-Q1"), "Квартал · Q1 2027");

    const plan = {
      period: "2027-Q1",
      objectives: [{
        id: "o1",
        title: "Цель 1",
        outcome: {mode: "deadline", dueQuarter: "2027-Q1"},
        results: [{id: "r1", title: "КР 1", krKind: "deadline", outcome: {mode: "deadline"}}],
      }],
      metrics: [{id: "m1", title: "Готово", resultId: "r1", kind: "boolean", measurement: {date: "2027-01-10", value: true}}],
      tree: [],
    };
    assert.equal(acceptsMetric(plan, "objective/o1"), true);

    const tbody = doc.createElement("tbody");
    renderOutcomeRow({ui, plan, mode: "list", closed: false, presenting: false}, "objective/o1", tbody, "Цель 1", () => doc.createElement("div"), null);
    assert.equal(tbody.children[0].children[0].colSpan, 3);
    assert.equal(tbody.children[0].children[1].colSpan, 5);

    const item = doc.createElement("button");
    appendCaption(ui, item, {id: "m1", title: "Условие", kind: "boolean", proportional: false, measurement: {value: true}}, "КР 1", {compact: true});
    assert.doesNotMatch(item.textAll(), /Цель Да/);
    assert.doesNotMatch(metricReading({kind: "boolean", measurement: {value: false}}, true), /Цель Да/);

    const lead = doc.createElement("div");
    renderRowMetrics({ui, plan, mode: "chart", closed: false, presenting: false}, "result/r1", tbody, "КР 1", lead, () => doc.createElement("div"));
    assert.doesNotMatch(lead.textAll(), /Цель Да/);

    const draftItem = doc.createElement("button");
    appendCaption(ui, draftItem, {
      id: "m2", title: "Стресс-тесты через UI", kind: "numeric", unit: "%", operator: ">=", target: "60",
      period: "month", window: "2026-12", status: "missing",
    }, "КР 3.5", {draftShowMode: true});
    assert.ok(draftItem.classList.contains("is-draft-caption"));
    assert.match(draftItem.textAll(), /Цель ≥60%/);
    assert.doesNotMatch(draftItem.textAll(), /Нет замера|2026/);
  } finally {
    cleanup();
  }
});
