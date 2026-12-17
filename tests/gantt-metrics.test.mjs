import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {dayOf} from "../second_brain/web/gantt/gantt-axis.js";
import {renderGanttBoard} from "../second_brain/web/gantt/gantt-board.js";
import {metricReading} from "../second_brain/web/gantt/gantt-metrics.js";
import {presentationMetrics} from "../second_brain/web/gantt/gantt-present.js";

function render(t, {folded = true, presenting = false, closed = false, objective = false, boolean = false, shortLabel = "", overrides = {}} = {}) {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const calls = [];
  const ui = makeUI(doc, {api: async (route, payload) => { calls.push({route, payload}); return {}; }});
  const task = {id:"initiative", title:"Испытания", kind:"task", readiness:{value:90}, due:"2025-03-19"};
  const monthly = ["01", "02", "03"].map(n => ({
    id:"m" + n, title:"Срок " + n, kind:"milestone", baseline:"2025-" + n + "-20", forecast:"2025-" + n + "-26",
  }));
  const items = [task, ...monthly, {kind:"milestone", id:"other", title:"Запуск", due:"2025-01-30"}];
  const measurement = {date:"2025-02-14", value:"6", source:{path:"Notes/P.md", line:8, href:"/source/proof", quote:"6 циклов"}};
  const metric = {
    id:"cycles", title:"Успешные циклы", shortLabel, ownerKey:objective ? "objective/o" : "result/k", resultId:"k",
    kind:"numeric", unit:"циклов", operator:">=", target:"10", history:[measurement], measurement,
    points:monthly.map((item, index) => ({...item, taskId:item.id, target:["3", "7", "10"][index], useTarget:index === 2})),
    ...overrides,
  };
  if (boolean) Object.assign(metric, {
    title:"Проверить сборку", kind:"boolean", measurement:{date:"2025-02-14", value:false},
    points:[{...metric.points[0], target:null}],
  });
  const plan = {
    id:"plan", title:"Период", revision:"revision", items, status:closed ? "closed" : "active",
    objectives:[{id:"o", results:[{id:"k", taskIds:[task.id]}]}],
    metrics:[metric, {id:"accepted", title:"Протокол", ownerKey:"result/k", kind:"boolean", points:[], excluded:true}],
    tree:[
      {key:"objective/o", kind:"objective", id:"o", title:"Цель", level:0},
      {key:"result/k", kind:"result", id:"k", title:boolean ? "КР 1.3 · Проверить сборку" : "КР", level:1, parentKey:"objective/o", resultId:"k", readiness:94},
      ...items.map((item, i) => ({key:"k/task/" + item.id, kind:"task", id:item.id, resultId:"k",
        parentKey:i && i < 4 ? "k/task/initiative" : "result/k", level:i && i < 4 ? 3 : 2})),
    ],
  };
  const {board, body} = renderGanttBoard({
    ui, plan, presenting, closed, mode:"chart", grouping:"tree", scopeRows:items, onChoose: () => {},
    folded:new Set(folded ? ["result/k"] : []), rootKey:"plan/plan", stage:ui.node("section"),
    period:{start:dayOf("2025-01-01"), size:90}, today:dayOf("2025-02-15"),
    sizing:{disconnect() {}, observe() {}}, getTitleColWidth:() => 43, setFitTickLabels() {},
    onRefreshAfterEdit: text => calls.push(text),
  });
  doc.body.append(board);
  return {body, doc, plan, calls};
}

test("a boolean criterion that repeats its KR keeps just its dated reading and a distinct planned marker", t => {
  const {body} = render(t, {boolean:true});
  const metric = body.querySelector(".gantt-result .gantt-metric");
  assert.equal(metric.querySelector(".gantt-metric-name"), null);
  assert.match(metric.textAll(), /Критерий не выполнен/);
  assert.match(metric.querySelector(".gantt-metric-date").textContent, /14/);
  assert.equal(body.querySelector(".gantt-metric-mark").textContent, "Цель");
});

test("an accepted criterion does not show obsolete failure or depend on a measurement", () => {
  const criterion = {kind:"boolean", resolution:{status:"accepted_by_stakeholder", date:"2025-01-03", source:{path:"Notes/P.md"}}};
  assert.equal(metricReading(criterion, true), "Принято заказчиком");
  assert.equal(metricReading({...criterion, measurement:{value:false}}, true), "Принято заказчиком");
  assert.match(metricReading({...criterion, measurement:{value:false}}), /Нет.*Принято заказчиком.*2025/u);
  criterion.resolution.date = "9999-12-31";
  assert.equal(metricReading(criterion, true), "Требует сверки");
  criterion.resolution.date = "2025-01-03";
  criterion.resolution.source.unavailable = true;
  assert.equal(metricReading({...criterion, measurement:{value:false}}, true), "Требует сверки");
});

test("one metric on the collapsed KR has three threshold markers anchored to baseline dates", t => {
  const {body} = render(t, {presenting:true});
  assert.equal(body.querySelectorAll(".gantt-result .gantt-metric").length, 1);
  assert.match(body.querySelector(".gantt-metric").textAll(), /6 из 10 циклов/u);
  assert.equal(body.querySelector(".gantt-metric-date").textContent, "14.02");
  assert.equal(body.querySelector(".gantt-measure-lead").colSpan, 2);
  const marks = body.querySelectorAll(".gantt-result .gantt-metric-mark");
  assert.deepEqual(marks.map(m => m.textContent), ["≥3", "≥7", "≥10"]);
  assert.equal(parseFloat(marks[0].style.left), 19.5 / 90 * 100);
  assert.equal(marks[0].dataset.date, "20.01");
  assert.equal(body.querySelectorAll(".gantt-task").length, 0);
});

test("close checkpoints retain their own dates and values in chronological order", t => {
  const {body} = render(t, {overrides:{points:[
    {taskId:"a", due:"2025-02-04", target:"7"}, {taskId:"b", due:"2025-02-03", target:"5"},
  ]}});
  const marks = body.querySelectorAll(".gantt-metric-mark");
  assert.deepEqual(marks.map(mark => [mark.dataset.date, mark.textContent]), [["03.02", "≥5"], ["04.02", "≥7"]]);
});

test("the chart exposes a non-count threshold outside the hover title", t => {
  const {body} = render(t, {overrides:{operator:"<=", unit:"мс", title:"Задержка", target:"8.5"}});
  assert.match(body.querySelector(".gantt-metric").textAll(), /6 мс.*Цель ≤8,5 мс/u);
});

test("compact values separate thresholds from measurements and preserve both criteria", t => {
  const {body, doc} = render(t, {shortLabel:"Полные циклы"});
  assert.equal(body.querySelectorAll(".gantt-measure-row").length, 2);
  assert.equal(body.querySelector(".gantt-metric-name").textContent, "Полные циклы");
  assert.equal(metricReading({kind:"numeric", unit:"%", target:"30", operator:">="}, true), "Цель ≥30%");
  assert.equal(metricReading({kind:"numeric", unit:"%", measurement:{value:"47.2"}, target:"30", operator:">="}, true), "47,2%");
  assert.equal(metricReading({kind:"numeric", unit:"мс", measurement:{value:"98"}, target:"100", operator:"<="}, true), "98 мс");
  body.querySelector(".gantt-metric").click();
  assert.match(doc.querySelector(".editor-dialog-head").textAll(), /Успешные циклы/u);
  doc.querySelector(".gantt-metric-form .work-tools button[type=button]").click();
});

test("objective placement moves the metric once, calendar events remain and checkpoints do not count as work", t => {
  const {body, plan} = render(t, {objective:true, folded:false});
  assert.equal(body.querySelectorAll(".gantt-objective .gantt-metric").length, 1);
  assert.equal(body.querySelectorAll(".gantt-result .gantt-metric-mark").length, 0);
  assert.equal(body.querySelectorAll(".gantt-task").length, 2);
  const summary = presentationMetrics(plan, plan.items, dayOf("2025-02-15"));
  assert.equal(summary.total, 2);
  assert.equal(summary.milestones, 1);
});

test("metric settings retain threshold links and submit the selected placement with the plan revision", async t => {
  const {body, doc, calls} = render(t);
  body.querySelector(".gantt-metric").click();
  const form = doc.querySelector(".gantt-metric-form");
  assert.match(form.querySelector(".gantt-evidence").textAll(), /6 циклов/u);
  form.querySelector("select").value = "objective";
  form.querySelector("input[name=shortLabel]").value = "Циклы";
  form.querySelector(".gantt-metric-target").value = "4";
  await form.trigger("submit");
  assert.deepEqual(calls[0], {route:"plan/metric", payload:{
    id:"plan", resultId:"k", criterionId:"cycles", owner:"objective", revision:"revision", shortLabel:"Циклы",
    points:[{taskId:"m01", target:"4"}, {taskId:"m02", target:"7"}, {taskId:"m03", target:null}],
  }});
  assert.equal(calls.length, 2);
  assert.equal(doc.querySelector(".gantt-metric-form"), null);
});

test("historical checkpoints have a read-only dialog and never infer measurements from readiness", t => {
  const {body, doc} = render(t, {closed:true});
  body.querySelector(".gantt-metric-mark").click();
  const form = doc.querySelector(".gantt-metric-form");
  assert.equal(form.querySelector("input,select"), null);
  assert.match(form.textAll(), /Срок 03/u);
  assert.equal(metricReading({kind:"numeric", readiness:90, target:10}), "Цель 10");
  assert.match(metricReading({kind:"numeric", measurement:{value:"0"}}), /^0$/u);
  assert.equal(metricReading({kind:"boolean", measurement:{value:false}}), "Нет");
  form.querySelector(".work-tools button").click();
});
