import assert from "node:assert/strict";
import test from "node:test";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {appendGroupLabel, renderGanttBoard} from "../second_brain/web/gantt/gantt-board.js";

function render(t, mode, goal, result, scope = "") {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const ui = makeUI(doc);
  const selected = [];
  const task = {id:"t", title:"КР 9 · Проверить ссылку", due:"2026-11-18"};
  const plan = {
    title:"Цель 7 · План", items:[task],
    objectives:[{id:"g", title:goal, results:[{id:"r", title:result, taskIds:["t"]}]}],
    tree:[
      {key:"objective/g", kind:"objective", id:"g", title:goal, level:0},
      {key:"result/r", kind:"result", id:"r", title:result, parentKey:"objective/g", level:1, resultId:"r"},
      {key:"r/task/t", kind:"task", id:"t", parentKey:"result/r", level:2, resultId:"r"},
      {key:"outside", kind:"outside", title:"КР 12", level:0},
    ],
  };
  const {body} = renderGanttBoard({
    ui, plan, mode, scope, grouping:"tree", folded:new Set(), rootKey:"plan/p",
    stage:ui.node("section"), period:{start:20760, size:45}, today:20772,
    sizing:{disconnect() {}, observe() {}}, getTitleColWidth:() => 43, setFitTickLabels() {},
    onActivateRow:(_, key) => selected.push(key),
  });
  return {body, selected};
}

for (const mode of ["chart", "list"]) {
  test(`numbered objectives and KRs keep their original numbers once in ${mode} view`, t => {
    const {body, selected} = render(t, mode, "Цель 7 — Доступность", "КР 7.12 · Сократить простои", "r");
    const goal = body.querySelector(".gantt-objective .gantt-group-select");
    const result = body.querySelector(".gantt-result .gantt-group-select");
    assert.equal(goal.querySelector(".gantt-tree-kind").textContent, "Цель 7");
    assert.equal(goal.querySelector(".gantt-group-label").textContent, "Доступность");
    assert.equal(result.querySelector(".gantt-tree-kind").textContent, "КР 7.12");
    assert.equal(result.querySelector(".gantt-group-label").textContent, "Сократить простои");
    assert.equal(result.title, "КР 7.12 · Сократить простои");
    assert.equal(result.textContent.match(/7\.12/g).length, 1);
    assert.equal(body.querySelector(".gantt-result-task .gantt-task-title").textContent, "КР 9 · Проверить ссылку");
    assert.equal(body.querySelectorAll(".gantt-tree-kind").length, 2);
    goal.click();
    result.click();
    assert.deepEqual(selected, ["objective/g", "result/r"]);
  });
}

test("the entry kind controls hierarchy even when the title mentions another type or starts with a metric", t => {
  const {body} = render(t, "list", "КР 3 как пример", "99% доступности");
  assert.equal(body.querySelector(".gantt-objective .gantt-tree-kind").textContent, "Цель");
  assert.equal(body.querySelector(".gantt-objective .gantt-group-label").textContent, "КР 3 как пример");
  assert.equal(body.querySelector(".gantt-result .gantt-tree-kind").textContent, "КР");
  assert.equal(body.querySelector(".gantt-result .gantt-group-label").textContent, "99% доступности");
  assert.equal(body.querySelector(".gantt-root .gantt-tree-kind"), null);
  assert.equal(body.querySelectorAll(".gantt-tree-kind").length, 2);
});

test("an English title prefix does not repeat the number in a Russian workspace", t => {
  const {body} = render(t, "list", "Objective 4", "Key result 4.3: Quality");
  assert.equal(body.querySelector(".gantt-objective .gantt-group-select").textContent.trim(), "Цель 4");
  assert.equal(body.querySelector(".gantt-result .gantt-tree-kind").textContent, "КР 4.3");
  assert.equal(body.querySelector(".gantt-result .gantt-group-label").textContent, "Quality");
});

test("the shared label keeps metrics intact and leaves unrelated groups alone", t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const {node} = makeUI(doc);
  for (const [kind, title, badge, text] of [
    ["result", "Ключевой результат № 03.1 — Запуск", "КР 03.1", "Запуск"],
    ["result", "КР 99% доступности", "КР", "99% доступности"],
    ["result", "KR 99.95% uptime", "КР", "99.95% uptime"],
    ["objective", "Цель: Закрыть 90% обращений", "Цель", "Закрыть 90% обращений"],
    ["project", "КР 8 · Проект", undefined, "КР 8 · Проект"],
  ]) {
    const pick = node("button");
    appendGroupLabel(node, pick, kind, title);
    assert.equal(pick.querySelector(".gantt-tree-kind")?.textContent, badge);
    assert.equal(pick.querySelector(".gantt-group-label").textContent, text);
  }
});
