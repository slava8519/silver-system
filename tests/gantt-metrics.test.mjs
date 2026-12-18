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

test("a repeated boolean criterion keeps false, target, and date in the left cell", t => {
  const {body} = render(t, {boolean:true});
  const metric = body.querySelector(".gantt-result .gantt-metric");
  assert.doesNotMatch(metric.textAll(), /Проверить сборку/);
  assert.match(metric.textAll(), /Цель Да.*Нет/);
  assert.match(metric.querySelector(".gantt-metric-date").textContent, /14/);
  assert.ok(!body.querySelector(".gantt-metric-mark"));
});

test("acceptance is distinct from an observed value, and must remain verifiable", () => {
  const criterion = {kind:"boolean", resolution:{status:"accepted_by_stakeholder", date:"2025-01-03", source:{path:"Notes/P.md"}}};
  assert.match(metricReading(criterion, true), /Нет замера.*Принято заказчиком/);
  assert.match(metricReading({...criterion, measurement:{value:false}}), /Нет.*Принято заказчиком.*2025/u);
  criterion.resolution.date = "9999-12-31";
  assert.match(metricReading(criterion, true), /Требует сверки/);
  criterion.resolution.date = "2025-01-03";
  criterion.resolution.source.unavailable = true;
  assert.match(metricReading({...criterion, measurement:{value:false}}, true), /Требует сверки/);
});

test("thresholds never enter the timeline even with historical checkpoints", t => {
  const {body} = render(t, {presenting:true});
  assert.equal(body.querySelectorAll(".gantt-result .gantt-metric").length, 1);
  assert.match(body.querySelector(".gantt-metric").textAll(), /Цель ≥10 циклов.*6 циклов/u);
  assert.match(body.querySelector(".gantt-metric-date").textContent, /14/);
  assert.equal(body.querySelectorAll(".gantt-result .gantt-metric-mark").length, 0);
  assert.equal(body.querySelectorAll(".gantt-cell-track .metric-caption").length, 0);
  assert.equal(body.querySelectorAll(".gantt-task").length, 0);
});

test("interim ratio and base errors never look like final progress", t => {
  const {body} = render(t, {overrides:{period:"month",window:"2025-02",mode:"once",ratio:true,unit:"%",
    status:"interim",measurement:{value:"0", numerator:0,denominator:5,date:"2025-02-02"}}});
  assert.match(body.querySelector(".gantt-metric").textAll(),/2025.*Цель ≥10%.*0%.*Промежуточный замер/);
  assert.match(metricReading({kind:"numeric",status:"noBase",measurement:{value:null}}),/Нет базы/);
  assert.match(metricReading({kind:"numeric",status:"incompatible"}),/Несопоставимые/);
  assert.match(metricReading({kind:"numeric",status:"stale"}),/устарели/);
});

test("the chart exposes a non-count threshold outside the hover title", t => {
  const {body} = render(t, {overrides:{operator:"<=", unit:"мс", title:"Задержка", target:"8.5"}});
  assert.match(body.querySelector(".gantt-metric").textAll(), /Цель ≤8,5 мс.*6 мс/u);
});

test("compact values separate thresholds from measurements and preserve both criteria", t => {
  const {body, doc} = render(t, {shortLabel:"Полные циклы"});
  assert.equal(body.querySelectorAll(".gantt-result .metric-caption").length, 2);
  assert.equal(body.querySelector(".gantt-metric-name").textContent, "Полные циклы");
  assert.equal(metricReading({kind:"numeric", unit:"%", target:"30", operator:">="}, true), "Нет замера · Цель ≥30%");
  assert.equal(metricReading({kind:"numeric", unit:"%", measurement:{value:"47.2"}, target:"30", operator:">="}, true), "47,2% · Цель ≥30%");
  assert.equal(metricReading({kind:"numeric", unit:"мс", measurement:{value:"98"}, target:"100", operator:"<="}, true), "98 мс · Цель ≤100 мс");
  body.querySelector(".gantt-metric").click();
  assert.match(doc.querySelector(".editor-dialog-head").textAll(), /Успешные циклы/u);
  doc.querySelector(".gantt-metric-form .work-tools button[type=button]").click();
});

test("legacy objective placement affects calculation only, the linked work remains accessible", t => {
  const {body, plan} = render(t, {objective:true, folded:false});
  assert.equal(body.querySelectorAll(".gantt-objective .gantt-metric").length, 0);
  assert.equal(body.querySelectorAll(".gantt-result .gantt-metric-mark").length, 0);
  assert.equal(body.querySelectorAll(".gantt-task").length, 5);
  const summary = presentationMetrics(plan, plan.items, dayOf("2025-02-15"));
  assert.equal(summary.total, 5);
  assert.equal(summary.milestones, 4);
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
  body.querySelector(".gantt-metric").click();
  const form = doc.querySelector(".gantt-metric-form");
  assert.equal(form.querySelector("input,select"), null);
  assert.match(form.textAll(), /Срок 03/u);
  assert.equal(metricReading({kind:"numeric", readiness:90, target:10}), "Нет замера · Цель 10");
  assert.match(metricReading({kind:"numeric", measurement:{value:"0"}}), /^0$/u);
  assert.equal(metricReading({kind:"boolean", measurement:{value:false}}), "Нет · Цель Да");
  form.querySelector(".work-tools button").click();
});

test("an interim ratio displays compactly with the prior period and sourced target in details", t => {
  const {body, doc} = render(t,{overrides:{kind:"numeric", unit:"%", ratio:true, period:"month", window:"2025-03", mode:"once",
    status:"interim", met:null, confirmedMet:true, confirmedWindow:"2025-02", target:"60",
    targetBasis:{reason:"Порог согласован", source:{path:"Notes/Target.md",line:4,quote:"Нужно не менее 60%"}},
    measurement:{date:"2025-03-14", value:"33.33333333333333333333333333", numerator:1, denominator:3},
    previous:{window:"2025-02",status:"measured", measurement:{value:"60",numerator:60,denominator:100,date:"2025-02-28"}}}});
  const caption = body.querySelector(".gantt-result .metric-caption");
  assert.match(caption.textAll(), /Цель ≥60%.*≈33,33%/);
  caption.click();
  const facts = doc.querySelector(".gantt-metric-form").textAll();
  assert.match(facts,/1 \/ 3.*Промежуточный замер.*Подтверждено.*фев.*Предыдущий месяц.*60 \/ 100/u);
  assert.match(facts,/Порог согласован.*Нужно не менее 60%/);
  assert.doesNotMatch(facts,/333333/);
});
