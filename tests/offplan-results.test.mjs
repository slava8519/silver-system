import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {dateText, dayOf} from "../second_brain/web/gantt/gantt-axis.js";
import {journalFor} from "../second_brain/web/gantt/gantt-inspector-host.js";
import {
  drawOffplanInspector, findOffplanSelection, readOffplanDetail, renderOffplanHoverPreview, renderOffplanOverviewFold,
} from "../second_brain/web/gantt/offplan-inspector.js";
import {renderOffplanTimeline} from "../second_brain/web/gantt/offplan-timeline.js";

function fixture() {
  const project = (id, taskIds) => ({
    id, title:"Проект " + id, direction:"it", directionTitle:"ИТ", taskCount:taskIds.length,
    tasks:taskIds.map(taskId => ({id:taskId, title:"Задача " + taskId, project:id})),
  });
  const projects = [
    project("a", ["fast", "reliable", "two-results", "direct", "cross-a"]),
    project("b", ["cross-b"]),
    project("empty", []),
  ];
  return {
    name:"Example", root:"/vault", projects, items:projects.flatMap(p => p.tasks),
    directions:[{id:"it", title:"ИТ"}], standaloneTasks:[],
    standaloneResults:[
      {id:"speed", title:"Сократить время ответа", projectIds:["a"], taskIds:["fast", "two-results"],
        progress:{value:40, hasEstimates:true}, start:"2026-12-01", end:"2026-12-12"},
      {id:"quality", title:"Снизить долю ошибок", projectIds:["a"], taskIds:["reliable", "two-results"]},
      {id:"shared", title:"Общий результат", projectIds:["a", "b"], taskIds:["cross-a", "cross-b"]},
      {id:"draft", title:"КР без задач", projectIds:["empty"], taskIds:[]},
      {id:"solo", title:"КР без проекта", projectIds:[], taskIds:[]},
    ],
  };
}

function timeline(t, mode, data, api) {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const ui = makeUI(doc, {api});
  const view = ui.node("div"), stage = ui.node("section", "gantt-stage"), detailPlace = ui.node("div");
  view.append(stage, detailPlace);
  doc.body.append(view);
  const ctx = {
    ui, view, detailPlace, mode, data, state:{includeStandalone:false, collapsedDirs:new Set()},
    today:dayOf("2026-12-04"), period:{start:dayOf("2026-12-01"), size:30},
    onSelect:key => { ctx.selected = key; },
    setInspector:inspector => { ctx.inspector = inspector; },
    onDraw:() => renderOffplanTimeline(ctx, stage),
  };
  ctx.onDraw();
  const toggle = key => stage.querySelector(`.gantt-group-toggle[data-group="${key}"]`);
  const result = id => stage.querySelector(`.gantt-result .gantt-group-select[data-selection="key_result/${id}"]`);
  const tasks = () => [...stage.querySelectorAll(".offplan-task-row")].map(row => row.dataset.task).sort();
  const results = () => [...stage.querySelectorAll(".gantt-result .gantt-group-select")].map(el => el.dataset.selection).sort();
  return {ctx, stage, toggle, result, tasks, results};
}

for (const mode of ["chart", "list"]) {
  test(`off-plan ${mode} groups only unambiguous work and counts each task once`, t => {
    const data = fixture();
    const allTasks = data.items.map(item => item.id).sort();
    const allResults = data.standaloneResults.map(item => "key_result/" + item.id).sort();
    const {ctx, stage, toggle, result, tasks, results} = timeline(t, mode, data);
    assert.ok(stage.querySelector(mode === "chart" ? ".gantt-grid" : ".gantt-list-grid"));
    assert.deepEqual(results(), allResults);
    assert.deepEqual(tasks(), allTasks);
    renderOffplanOverviewFold(ctx);
    const counts = ctx.detailPlace.querySelector(".gantt-overview-count").textContent;
    assert.match(counts, /(?:^|\s)6 работ(?:\s|$)/);
    assert.match(counts, /(?:^|\s)5 КР(?:\s|$)/);

    const row = result("speed").closest("tr");
    assert.equal(row.querySelector(".gantt-percent").textContent, "≈40%");
    if (mode === "chart") assert.ok(row.querySelector(".gantt-cell-track .gantt-fill"));
    else for (const date of ["2026-12-01", "2026-12-12"]) assert.ok(row.textContent.includes(dateText(date)));

    const key = "key_result/speed";
    assert.equal(toggle(key).getAttribute("aria-expanded"), "true");
    toggle(key).click();
    assert.equal(toggle(key).getAttribute("aria-expanded"), "false");
    assert.deepEqual(tasks(), allTasks.filter(id => id !== "fast"));
    toggle("key_result/quality").click();
    assert.deepEqual(tasks(), ["cross-a", "cross-b", "direct", "two-results"]);
    assert.deepEqual(results(), allResults);
    toggle("key_result/quality").click();
    toggle(key).click();
    assert.deepEqual(tasks(), allTasks);

    toggle("project/a").click();
    assert.deepEqual(tasks(), ["cross-b"]);
    assert.deepEqual(results(), ["key_result/draft", "key_result/shared", "key_result/solo"]);
    toggle("project/empty").click();
    assert.equal(result("draft"), null);
    toggle("project/empty").click();
    toggle("project/a").click();
    assert.deepEqual(results(), allResults);
    assert.deepEqual(tasks(), allTasks);
    result("speed").click();
    assert.equal(ctx.selected, key);
  });

  test(`off-plan ${mode} still shows a result without any projects or tasks`, t => {
    const solo = fixture().standaloneResults.find(item => item.id === "solo");
    const data = {projects:[], items:[], standaloneTasks:[], standaloneResults:[solo]};
    const {result, results, tasks} = timeline(t, mode, data);
    assert.deepEqual(results(), ["key_result/solo"]);
    assert.ok(result("solo").textContent.includes(solo.title));
    assert.deepEqual(tasks(), []);
  });
}

test("selecting an off-plan result reads the row journal and opens its inspector", async t => {
  const data = fixture();
  const calls = [];
  const detail = {
    id:"speed", title:"Сократить время ответа", path:"OKR/Speed.md", revision:"v1",
    brief:{text:"Ускорили обработку."}, latest:[{date:"2026-12-02", text:"Проверили замеры."}], latestTotal:1,
  };
  const api = async path => { calls.push(path); return detail; };
  const {ctx} = timeline(t, "chart", data, api);
  ctx.selected = "key_result/speed";
  renderOffplanHoverPreview(ctx, ctx.selected);
  const preview = ctx.detailPlace.querySelector(".offplan-hover-preview");
  assert.equal(preview.querySelector("strong").textContent, detail.title);
  assert.match(preview.textContent, /2 работы/);
  assert.equal(calls.length, 0);
  assert.equal(findOffplanSelection(data, "key_result/missing"), null);
  const selection = findOffplanSelection(data, ctx.selected);
  assert.equal(selection.kind, "key_result");
  assert.equal(selection.id, "speed");
  ctx.detail = await readOffplanDetail(api, selection);
  assert.equal(calls.length, 1);
  const [route, query] = calls[0].split("?");
  assert.equal(route, "plan/row");
  assert.deepEqual(Object.fromEntries(new URLSearchParams(query)), {kind:"key_result", id:"speed", limit:"5"});
  drawOffplanInspector(ctx);
  assert.equal(ctx.detailPlace.querySelector(".gantt-inspector h2").textContent, "КР · " + detail.title);
  assert.equal(ctx.detailPlace.querySelector(".gantt-inspector").dataset.pane, "work");
  assert.equal(ctx.detailPlace.querySelector(".gantt-inspector-head .gantt-member-status").textContent, "Готовность ≈40%");
  assert.equal(ctx.detailPlace.querySelector(".gantt-summary-text").textContent, detail.brief.text);
  assert.equal(ctx.detailPlace.querySelector(".gantt-event-text").textContent, detail.latest[0].text);
  assert.ok([...ctx.detailPlace.querySelectorAll("a")].some(link => link.href === "#okr/speed"));
  const members = ctx.detailPlace.querySelector(".gantt-members");
  assert.equal(members.querySelector("summary").textContent, "Работы в составе · 2");
  members.open = true;
  members.dispatch("toggle");
  assert.equal(members.querySelectorAll("button").length, 2);
  members.querySelector("button").click();
  assert.equal(ctx.selected, "task/fast");
});

test("off-plan journal omits planId on all reads and sends an explicit null on edit", async () => {
  const calls = [];
  const api = async (path, payload) => { calls.push({path, payload}); return {latest:[]}; };
  const group = {kind:"key_result", id:"speed"};
  const journal = journalFor(api, null, group);
  await journal.current();
  await journal.events(5);
  await journal.workEvents(10);
  const edit = {revision:"v1", text:"Проверить ещё раз"};
  await journal.edit(edit);
  const reads = calls.slice(0, 3).map(({path}) => {
    const [route, query] = path.split("?");
    return [route, Object.fromEntries(new URLSearchParams(query))];
  });
  assert.deepEqual(reads, [
    ["plan/row", {...group, limit:"5"}],
    ["plan/row/events", {...group, limit:"5", offset:"5"}],
    ["plan/row/work-events", {...group, limit:"5", offset:"10"}],
  ]);
  assert.deepEqual(calls[3], {path:"plan/row/edit", payload:{...group, ...edit, planId:null}});
});
