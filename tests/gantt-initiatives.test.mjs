import test from "node:test";
import assert from "node:assert/strict";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {initiativeIndex, workWarning} from "../second_brain/web/gantt/gantt-initiatives.js";
import {chartRows} from "../second_brain/web/gantt/gantt-tree.js";
import {appendMembers} from "../second_brain/web/gantt/gantt-members.js";
import {openGanttChart} from "../second_brain/web/gantt/gantt-view.js";
import {initiativeTargets} from "../second_brain/web/gantt/gantt-okr-forms.js";

const next = () => new Promise(resolve => setImmediate(resolve));

function fixture() {
  const items = [
    {id: "a", title: "Сверить серию", readiness: {value: "100", kind: "estimate"}},
    {id: "b", title: "1.3.1.д1 · Проверить пробу", parentId: "a", readiness: {value: "90", kind: "estimate"}},
    {id: "c", title: "1.3.1.х2 · Собрать протокол", parentId: "b", completed: "2026-11-18"},
    {id: "m", title: "Порог", parentId: "a", kind: "milestone", due: "2026-12-15"},
  ];
  return {
    id: "p", title: "Проверка", items, scope: "plan", revision: "v1", status: "active",
    objectives: [{id: "g", title: "Цель", results: [{id: "r", title: "КР", taskIds: ["a"]}]}],
    tree: [
      {key: "objective/g", kind: "objective", id: "g", level: 0, title: "Цель"},
      {key: "result/r", kind: "result", id: "r", parentKey: "objective/g", resultId: "r", level: 1, title: "КР"},
      ...items.map(item => ({
        key: "r/task/" + item.id, kind: "task", id: item.id, level: item.id === "a" ? 2 : 3, resultId: "r",
        parentKey: item.parentId ? "r/task/" + item.parentId : "result/r", linkedToResult: item.id === "a",
      })),
    ],
    metrics: [{id: "check", points: [{taskId: "m"}]}],
  };
}

test("a KR owns its initiatives and each legacy chain belongs to the nearest direct initiative", () => {
  const plan = fixture();
  const index = initiativeIndex(plan);
  assert.deepEqual(index.members.get("a").map(item => item.id), ["b", "c", "m"]);
  assert.deepEqual(chartRows(plan, "", new Set()).map(entry => entry.id), ["g", "r", "a"]);
  assert.equal(chartRows(plan, "r", new Set()).at(-1).expandable, false);
  assert.deepEqual(chartRows(plan, "r", new Set(["result/r"])).map(entry => entry.id), ["g", "r"]);
  assert.ok(workWarning(plan.items[0], plan.items[1]));
  assert.equal(workWarning(plan.items[0], plan.items[2]), "");
  assert.equal(initiativeIndex({...plan, objectives: []}).hidden.size, 0);
  assert.equal(initiativeIndex({...plan, status: "closed", metrics: []}).hidden.size, 0);
  plan.objectives[0].results[0].taskIds.push("b");
  assert.equal(initiativeIndex(plan).owners.get("c").id, "b");
  const rows = chartRows(plan, "", new Set());
  assert.deepEqual(rows.slice(-2).map(row => [row.id, row.level, row.parentKey]),
    [["a", 2, "result/r"], ["b", 2, "result/r"]]);
  assert.equal(plan.items[1].parentId, "a");
});

test("shared initiatives retain the selected branch and require a choice for ambiguous links", () => {
  const plan = fixture();
  plan.objectives.push({id:"g2", title:"Другой проект", results:[{id:"r2", title:"КР", taskIds:["a"]}]});
  plan.tree.push({key:"r2/task/a", kind:"task", id:"a", resultId:"r2"});
  const ctx = {plan, selected:"a", selectedEntryKey:"r2/task/a", scope:""};
  const targets = initiativeTargets(ctx);
  assert.equal(targets.selected, "r2");
  assert.match(targets.cards[1].context, /Другой проект/);
  assert.equal(initiativeTargets({...ctx, selectedEntryKey:null}).selected, undefined);
  assert.equal(initiativeTargets({...ctx, scope:"g"}).selected, "r");
  assert.equal(initiativeTargets({...ctx, scope:"r2"}).selected, "r2");
});

test("numeric work labels retain addresses and versions", t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const plan = fixture();
  plan.items[1].title = "192.168.10.1 — проверить шлюз";
  plan.items[2].title = "1.3.2.1 · Выпуск";
  const ui = makeUI(doc);
  const facts = ui.node("div");
  appendMembers(ui, {row:plan.items[0], plan, choose:() => {}}, {facts});
  assert.deepEqual(facts.querySelectorAll(".gantt-member-title").map(el => el.textContent),
    [plan.items[1].title, plan.items[2].title, "Порог"]);
});

test("a sealed initiative shows its saved members with no editor or live request", t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const plan = {...fixture(), status: "closed"};
  const ui = makeUI(doc);
  const facts = ui.node("div");
  let requests = 0;
  let chosen;
  appendMembers(ui, {row: plan.items[0], plan, planApi: () => { requests++; }, choose: id => { chosen = id; }}, {facts});
  assert.equal(facts.querySelectorAll(".gantt-member-open").length, 3);
  assert.equal(facts.querySelector(".gantt-member-add"), null);
  const piece = facts.querySelector(".gantt-member-piece");
  piece.open = true;
  piece.dispatch("toggle");
  assert.equal(requests, 0);
  assert.equal(piece.querySelector(".gantt-member-title").textContent, "Проверить пробу");
  assert.equal(piece.querySelector("summary").title, "1.3.1.д1 · Проверить пробу");
  assert.match(piece.querySelector(".gantt-member-status").textContent, /≈90% · Нет даты завершения/);
  assert.equal(facts.querySelector(".gantt-member-status.is-complete").textContent, "✓ Закрыта 18.11");
  facts.querySelector(".gantt-member-open").click();
  assert.equal(chosen, "b");
});

test("a deep link opens the detail, its back button selects the initiative and its brief stays separate", async t => {
  const {doc, loc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/p?task=b", trackTimers: true});
  t.after(cleanup);
  const plan = fixture();
  const writes = [];
  const api = async (url, payload) => {
    if (url === "personalization/context/view") {
      return {enabled: true, proposals: true, revision: "0".repeat(64), items: []};
    }
    if (payload) {
      writes.push({url, payload});
      return {};
    }
    if (url === "plans") return {name: "V", root: "/vault", items: [plan]};
    if (url === "plan?id=p") return plan;
    if (url.startsWith("plan/task?id=")) return {
      ...plan.items.find(item => url.endsWith("=" + item.id)), latest: [], latestTotal: 0,
      brief: {text: "Ручной итог", manual: true, sources: []},
    };
    if (url.startsWith("plan/row/work-events?")) return {items: [{
      taskId: "b", taskTitle: plan.items[1].title, taskPath: "Tasks/B.md", text: "Сверили концентрации",
      date: "2026-11-18", sources: [],
    }]};
    if (url.startsWith("plan/dependencies?id=")) return {predecessors: [], successors: []};
    throw Error(url);
  };
  const ui = makeUI(doc, {api});
  const view = doc.createElement("div");
  doc.body.append(view);
  await openGanttChart(ui, view, "p", "b", "plan", new Set(["range"]), {
    okrLink: () => ui.link("OKR", "#okr"), setDispose: dispose => t.after(dispose),
  });
  assert.equal(view.querySelector(".gantt-parent-editor"), null);
  assert.equal(view.querySelector(".gantt-member-add"), null);
  assert.equal(view.querySelector(".gantt-tree-toggle"), null);
  assert.equal(view.querySelectorAll("tr[data-task]").length, 1);
  assert.equal(view.querySelector("tr.is-selected").dataset.task, "a");
  assert.equal(view.querySelector(".gantt-work-count").textContent, "3 работы");
  assert.ok(view.querySelector(".gantt-work-count").classList.contains("has-warning"));
  view.querySelector(".gantt-member-back").click();
  await next();
  assert.equal(loc.hash, "#plan/p?task=a");
  assert.equal(view.querySelector(".gantt-inspector").dataset.pane, "work");
  assert.equal(view.querySelector(".gantt-initiative-caption h2").textContent, "Инициатива Сверить серию");
  assert.equal(view.querySelector(".gantt-initiative-caption .gantt-member-status").textContent, "Готовность ≈100%");
  assert.deepEqual(view.querySelectorAll(".gantt-member-title").map(el => el.textContent), ["Проверить пробу", "Собрать протокол", "Порог"]);
  const piece = view.querySelector(".gantt-member-piece");
  piece.open = true;
  piece.dispatch("toggle");
  await next();
  assert.match(piece.textAll(), /Ручной итог/);
  assert.match(view.querySelector(".gantt-brief").textAll(), /Ручной итог/);
  assert.match(view.querySelector(".gantt-work-context").textAll(), /Сверили концентрации/);
  assert.doesNotMatch(view.querySelector(".gantt-work-context").textAll(), /1.3.1.д1/);
  assert.equal(view.querySelector(".gantt-history").querySelectorAll(".gantt-event").length, 0);
  assert.deepEqual(writes, []);
  view.querySelector(".gantt-member-add").click();
  const form = doc.body.querySelector(".gantt-form");
  form.querySelector("input").value = "Дополнительная проба";
  form.dispatch("submit");
  await next();
  assert.equal(writes.length, 1);
  assert.equal(writes[0].url, "plan/initiative-work");
  assert.equal(writes[0].payload.parentId, "a");
  assert.equal(writes[0].payload.title, "Дополнительная проба");
  assert.equal(writes[0].payload.revision, plan.revision);
  view.querySelector(".gantt-member-open").click();
  await next();
  assert.equal(loc.hash, "#plan/p?task=b");
  view.querySelector(".gantt-work-count").click();
  await next();
  assert.equal(loc.hash, "#plan/p?task=a");
});
