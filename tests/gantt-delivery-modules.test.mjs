import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {deliveryReport} from "../second_brain/web/gantt/delivery-report.js";
import {
  appendCaption,
  appendMetricFacts,
  formatValue,
  metricFact,
  metricReading,
  threshold,
} from "../second_brain/web/gantt/metric-caption.js";

test("metric-caption formats values, thresholds, facts, captions, and metric details", () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/p1"});
  try {
    const ui = makeUI(doc);
    assert.equal(formatValue({kind: "boolean"}, true), "Да");
    assert.equal(formatValue({kind: "number", unit: "%"}, 85), "85%");
    assert.equal(formatValue({kind: "number", unit: "ms"}, null), "Нет замера");

    assert.equal(threshold({kind: "number", operator: "<=", unit: "мин"}, 15), "≤15 мин");
    assert.equal(threshold({kind: "boolean"}, false), "Нет");

    const unavailable = {status: "unavailable", measurement: {value: 1}};
    assert.equal(metricFact(unavailable), "Источник недоступен");
    assert.equal(metricFact({status: "stale"}), "Нет замера · Данные устарели");
    assert.equal(metricFact({status: "noBase"}), "Нет базы для расчёта");

    const metric = {
      id: "kr-1",
      title: "Время восстановления ≤ 15 мин",
      shortLabel: "Восстановление",
      period: "month",
      mode: "every",
      window: "2026-12",
      operator: "<=",
      target: 15,
      unit: "мин",
      status: "interim",
      confirmedMet: true,
      baseline: {date: "2026-10-01", value: 30},
      measurement: {date: "2026-12-10", value: 12, numerator: 12, denominator: 1, source: {path: "Notes/Test.md", line: 3}},
      previous: {window: "2026-11", measurement: {date: "2026-11-15", value: 18}},
      targetBasis: {reason: "После аудита", changedAt: "2026-11-01T10:00:00Z", ownerConfirmed: true},
      history: [{date: "2026-11-15", value: 18}],
    };

    const reading = metricReading(metric, true);
    assert.ok(reading.includes("12 мин"));
    assert.ok(reading.includes("Цель ≤15 мин"));

    const captionEl = doc.createElement("div");
    appendCaption(ui, captionEl, metric, "Другое название");
    assert.ok(captionEl.classList.contains("metric-caption"));
    assert.equal(captionEl.dataset.criterion, "kr-1");
    assert.ok(captionEl.querySelector(".metric-threshold"));
    assert.ok(captionEl.querySelector("time.gantt-metric-date"));

    const factsEl = doc.createElement("div");
    appendMetricFacts(ui, factsEl, metric);
    assert.ok(factsEl.querySelector(".gantt-metric-history"));
    assert.ok(factsEl.textAll().includes("Промежуточный замер"));
    assert.ok(factsEl.textAll().includes("Подтверждено"));
  } finally {
    cleanup();
  }
});

test("delivery-report renders objective cards, month buckets, out-of-window links, and decisions", () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/p1?tab=report"});
  try {
    const ui = makeUI(doc);
    const body = doc.createElement("div");
    const edited = [];
    const report = {
      id: "p1",
      asOf: "2026-12-10",
      metricMonth: "2026-12",
      months: ["2026-10", "2026-11", "2026-12"],
      decisions: [
        {
          objectiveId: "o1",
          resultId: "r2",
          kind: "transfer",
          resultTitle: "КР 1.2",
          targetPlanId: "p2",
          taskId: "t1",
          sources: [{path: "Notes/Decision.md", line: 4}],
        },
        {
          objectiveId: "o-other",
          resultId: "r-other",
          kind: "replan",
          resultTitle: "КР 2.1",
        },
      ],
      objectives: [
        {
          id: "o1",
          title: "Цель 1",
          workReadiness: 50,
          workEstimated: 1,
          outcome: {mode: "deadline", dueMonth: "2026-12"},
          results: [
            {
              id: "r1",
              title: "КР 1.1",
              planned: true,
              deliveryMonth: "2026-12",
              outcome: {dueMonth: "2026-12", proposedMonth: "2027-01", proposalReason: "Сдвиг"},
              metrics: [{id: "m1", title: "Метрика", kind: "number", unit: "%", target: 90, operator: ">=", measurement: {value: 92, date: "2026-12-09"}}],
            },
            {
              id: "r2",
              title: "КР 1.2",
              deliveryMonth: "2027-02",
              deliveryStatus: "proposed",
              outcome: {dueMonth: "2027-02"},
              metrics: [],
            },
            {
              id: "r3",
              title: "КР 1.3",
              outcome: {},
              metrics: [],
            },
          ],
        },
      ],
    };

    deliveryReport(ui, body, report, "", null, {
      canEdit: true,
      editing: true,
      presenting: false,
      asOf: "2026-12-10",
      monthName: m => m,
      onOutcome: key => edited.push(key),
      onFragment: () => {},
    });

    assert.equal(body.querySelectorAll(".delivery-objective").length, 1);
    assert.equal(body.querySelectorAll(".period-month").length, 3);
    assert.ok(body.querySelector('.period-month[data-month="2026-12"][aria-current="date"]'));
    assert.ok(body.querySelector(".delivery-undated .delivery-card"));
    assert.ok(body.querySelector(".delivery-other .delivery-reference a"));
    assert.equal(body.querySelectorAll(".delivery-decision").length, 2);

    const outcomeBtn = body.querySelector(".period-outcome-edit");
    outcomeBtn.click();
    assert.ok(edited.length >= 1);
  } finally {
    cleanup();
  }
});

test("delivery-report renders 4-level bands, goal.metrics strip, weight badges, quick-measure modal, and edit actions", async t => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/p1?tab=report"});
  t.after(cleanup);
  const apiCalls = [];
  const ui = makeUI(doc, {
    api: async ep => {
      apiCalls.push(ep);
      if (ep.startsWith("plan/okr?")) return {id: "r-mm", revision: "rev1", criteria: [{id: "mm1", title: "SLA", kind: "numeric", target: 99, operator: ">=", unit: "%"}]};
      return {id: "p1", revision: "r1", objectives: [], items: [], tasks: [], projects: [], directions: []};
    },
  });
  const body = doc.createElement("div");
  const report = {
    id: "p1",
    period: "2026-Q4",
    status: "active",
    asOf: "2026-12-10",
    metricMonth: "2026-11",
    months: ["2026-10", "2026-11", "2026-12"],
    objectives: [{
      id: "o1",
      title: "Цель 1",
      weight: 100,
      readiness: "40",
      workReadiness: 20,
      outcome: {mode: "deadline", dueQuarter: "2026-Q4"},
      metrics: [{id: "gm1", title: "Годовая выручка", kind: "numeric", target: 100, operator: ">=", unit: "M", measurement: {value: 80}}],
      results: [
        {
          id: "r-mm", title: "Ежемесячная метрика", krKind: "monthly_metric", weight: 30, readiness: "100",
          monthlyMetrics: [
            {month: "2026-10", state: "met", criteria: [{id: "mm1", title: "SLA", kind: "numeric", period: "month", target: 99, operator: ">=", unit: "%", met: true, measurement: {value: 99.5, date: "2026-10-25"}}]},
            {month: "2026-11", state: "future", criteria: [{id: "mm1", title: "SLA", kind: "numeric", period: "month", target: 99, operator: ">=", unit: "%"}]},
            {month: "2026-12", state: "future", criteria: [{id: "mm1", title: "SLA", kind: "numeric", period: "month", target: 99, operator: ">=", unit: "%"}]},
          ],
          metrics: [{id: "mm1", title: "SLA", kind: "numeric", period: "month", target: 99, operator: ">=", unit: "%"}],
        },
        {
          id: "r-qm", title: "Квартальная метрика", krKind: "quarterly_metric", weight: 30, readiness: "50",
          metrics: [{id: "qm1", title: "Запуск", kind: "boolean", target: true, measurement: null}],
        },
        {
          id: "r-dl", title: "Дедлайновый КР", krKind: "deadline", weight: 40, readiness: "0", deliveryMonth: "2026-11",
          outcome: {dueMonth: "2026-11"},
          metrics: [{id: "dm1", title: "Готово?", kind: "boolean", target: true, measurement: null}],
        },
      ],
    }],
  };
  const ctx = {
    canEdit: true,
    editing: true,
    presenting: false,
    draftShowMode: false,
    asOf: "2026-12-10",
    monthName: m => m,
    onOutcome: () => {},
    onFragment: () => {},
    onReload: () => {},
  };
  deliveryReport(ui, body, report, "", null, ctx);

  assert.ok(body.querySelector(".delivery-band-monthly"));
  assert.ok(body.querySelector(".delivery-band-quarterly"));
  assert.ok(body.querySelector(".delivery-goal-metrics"));
  assert.equal(body.querySelector(".delivery-undated"), null);
  assert.equal(body.querySelector(".delivery-composition"), null);
  assert.doesNotMatch(body.textAll(), /Цель:\s*Да|2026-Q4/);
  assert.ok(body.querySelector(".kr-weight-badge"));
  assert.ok(body.querySelector('.period-month[data-month="2026-11"].is-active-month'));
  assert.ok(body.querySelector(".delivery-band-actions button.period-edit"));

  // draftShowMode disables quick-measure CTA and hides % progress
  const draftBody = doc.createElement("div");
  deliveryReport(ui, draftBody, {...report, status: "draft"}, "", null, {...ctx, editing: false, draftShowMode: true});
  assert.equal(draftBody.querySelector(".delivery-measure-cta"), null);
  assert.equal(draftBody.querySelector(".delivery-composition"), null);
});
