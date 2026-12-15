import assert from "node:assert/strict";
import test from "node:test";

import {createMemoryStorage, installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {renderProjectItem} from "../second_brain/web/gantt/activity-items.js";
import {activityCatalog} from "../second_brain/web/gantt/project-activity.js";
import {boardPage} from "../second_brain/web/gantt/gantt-okr-board.js";
import {urlFor} from "../second_brain/web/gantt/gantt-present.js";
import {defaultLayerKeys, layerPicker, modeSwitch, readLayers} from "../second_brain/web/gantt/gantt-layers.js";

test("the project completion bar counts finished work and never infers progress from status", t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const ui = makeUI(doc);
  const project = {id: "p", title: "Серия", status: "done", plans: [], taskCount: 6};
  assert.equal(renderProjectItem(ui, project).querySelector("progress"), null);
  const row = renderProjectItem(ui, {...project, completedCount: 2});
  const meter = row.querySelector("progress");
  assert.equal(meter.value, 2);
  assert.equal(meter.max, 6);
  assert.equal(meter.getAttribute("aria-label"), "6 работ · завершено 2");
});

test("clearing a successful catalogue search keeps the active tab and returns focus", async t => {
  const {doc, cleanup, replaced} = installDOM({
    initialHref: "http://127.0.0.1:8765/#activity?view=projects&q=IT&direction=d1&status=active",
  });
  t.after(cleanup);
  const projects = [
    {id: "a", title: "IT", direction: "d1", taskCount: 0, plans: []},
    {id: "b", title: "Пробы", direction: "d2", taskCount: 0, plans: []},
  ];
  const ui = makeUI(doc, {api: async () => ({
    name: "Vault", directions: [{id:"d1", title:"ИТ"}, {id:"d2", title:"Парфюмерия"}],
    projects, plans: [], unassignedResults: [],
  })});
  const view = doc.createElement("main");
  doc.body.append(view);
  await activityCatalog(ui, view);
  const reset = view.querySelector(".activity-reset");
  assert.equal(reset.hidden, false);
  assert.equal(view.querySelectorAll(".activity-row").length, 1);
  reset.click();
  assert.equal(reset.hidden, true);
  assert.equal(view.querySelectorAll(".activity-row").length, 2);
  assert.equal(replaced.at(-1), "#activity?view=projects");
  assert.equal(doc.activeElement, view.querySelector("input[type=search]"));
});

test("the OKR board opens each objective and result on its own chart branch", async t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const plan = {id: "Q4", title: "Квартал"};
  const result = {id: "k 1", title: "Замер", taskIds: [], progress: {value: 0}};
  const goal = {id: "o 1", title: "Проверка", results: [result]};
  const ui = makeUI(doc, {api: async path => path === "plans" ? {items: [plan]} : {
    historical: true, objectives: [goal], plan, items: [], gaps: {unlinkedTaskIds: []},
  }});
  const view = doc.createElement("main");
  doc.body.append(view);
  await boardPage(ui, view, plan.id, urlFor, "OKR");
  const branches = view.querySelectorAll(".okr-branch");
  assert.deepEqual(branches.map(a => a.href), ["#plan/Q4?okr=o+1", "#plan/Q4?okr=k+1"]);
  assert.match(branches[0].getAttribute("aria-label"), /Проверка/);
  assert.equal(view.querySelector(".okr-row-actions"), null);
  assert.equal(view.querySelector(".okr-readiness-meter > span").style.width, "0%");
});

test("resetting the chart layers persists defaults and preserves the dock and grouping", t => {
  const {doc, cleanup} = installDOM({storage: createMemoryStorage()});
  t.after(cleanup);
  const ui = makeUI(doc);
  let updates = 0;
  const layers = new Set(["forecast", "notes", "project"]);
  const [, panel] = layerPicker(ui.node, layers, "Сегодня", true, () => { updates++; }, {
    grouping: {value: "direction", onChange: () => assert.fail("Grouping changed")},
    dock: {value: "bottom", onChange: () => assert.fail("Dock changed")},
  });
  doc.body.append(panel);
  const reset = panel.querySelector(".gantt-reset-layers");
  assert.equal(reset.disabled, false);
  reset.click();
  assert.deepEqual([...layers], defaultLayerKeys);
  assert.deepEqual([...readLayers()], defaultLayerKeys);
  assert.equal(updates, 1);
  assert.equal(reset.disabled, true);
  const checks = panel.querySelectorAll('input[type="checkbox"]');
  assert.equal(doc.activeElement, checks[0]);
  assert.equal(checks.filter(input => input.checked).length, 3);
  checks[0].checked = false;
  checks[0].dispatch("change");
  assert.equal(reset.disabled, false);
});

test("plans and off-plan charts share labelled switches with a distinct suggestions view", t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  let selected;
  const ui = makeUI(doc);
  const options = {label: "Вид", selected: "chart", onSelect: key => { selected = key; }};
  const plan = modeSwitch(ui, options);
  assert.equal(plan.querySelectorAll("button").length, 2);
  assert.equal(plan.querySelector('[aria-pressed="true"]').title, "Гант");
  const outside = modeSwitch(ui, {...options, suggestions: 3});
  outside.querySelector('[data-control="suggestions"]').click();
  assert.equal(selected, "suggestions");
  assert.equal(outside.querySelector(".gantt-tab-count").textContent, "3");
});
