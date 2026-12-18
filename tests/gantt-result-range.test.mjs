import assert from "node:assert/strict";
import test from "node:test";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {dayOf, fitWindow} from "../second_brain/web/gantt/gantt-axis.js";
import {renderGanttBoard} from "../second_brain/web/gantt/gantt-board.js";

const dates = {mode:"deadline", start:"2027-01-01", due:"2027-01-29"};
const january = {start:dayOf(dates.start), size:31};

function render(t, outcome, {value=null, period=january, work=false, ...settings} = {}) {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const ui = makeUI(doc);
  const items = work ? [{id:"t", title:"Check", kind:"task", start:"2027-01-15", due:"2027-01-20"}] : [];
  const result = {id:"k", title:"KR 1.1 · Review", taskIds:items.map(x=>x.id), outcome};
  const plan = {
    id:"p", title:"Plan", status:"active", items,
    objectives:[{id:"g", results:[result]}],
    tree:[
      {key:"objective/g", kind:"objective", id:"g", title:"Goal", level:0},
      {key:"result/k", parentKey:"objective/g", kind:"result", id:"k",
        resultId:"k", title:result.title, level:1, readiness:value},
      ...items.map(item => ({key:"k/task/t", parentKey:"result/k", kind:"task",
        id:item.id, level:2, resultId:"k"})),
    ],
  };
  const {board, body} = renderGanttBoard({
    ui, plan, okrLayout:true, grouping:"tree", mode:"chart", period, today:period.start,
    hasStatusDay:true, folded:new Set(["result/k"]), rootKey:"plan/p",
    stage:doc.body, onChoose() {}, sizing:{disconnect() {}, observe() {}},
    getTitleColWidth:() => 45, setFitTickLabels() {}, ...settings,
  });
  doc.body.append(board);
  assert.equal(body.querySelectorAll(".gantt-result").length, 1);
  assert.equal(board.querySelector(".gantt-outcome-row"), null);
  return {doc, row:body.querySelector(".gantt-result")};
}

test("a KR without work has a single unfilled calendar band and a clickable end date", t => {
  const {row, doc} = render(t, dates);
  const bar = row.querySelector(".gantt-result-range");
  assert.equal(bar.style.left, "0%");
  assert.equal(parseFloat(bar.style.width), 29 / 31 * 100);
  assert.equal(bar.querySelector(".gantt-fill"), null);
  assert.equal(row.querySelector(".gantt-percent").textContent, "—");
  assert.equal(row.querySelector(".outcome-tick"), null);
  const end = row.querySelector("button.gantt-result-date");
  assert.equal(end.textContent, "29.01");
  assert.match(end.title, /01.01.2027.*29.01.2027/);
  end.click();
  const form = doc.querySelector(".outcome-form");
  assert.equal(form.querySelector('[name="start"]').value, dates.start);
  assert.equal(form.querySelector('[name="due"]').value, dates.due);
});

test("an explicit KR interval wins over child dates and uses the ordinary fill", t => {
  const {row} = render(t, dates, {work:true, value:50});
  assert.equal(parseFloat(row.querySelector(".gantt-tree-span").style.width), 29 / 31 * 100);
  assert.equal(row.querySelector(".gantt-fill").style.width, "50%");
  assert.equal(row.querySelectorAll(".gantt-tree-span").length, 1);
});

test("a day is inclusive and measured zero stays distinct from missing readiness", t => {
  const {row} = render(t, {...dates, due:dates.start}, {value:"0", presenting:true});
  assert.equal(row.querySelector(".gantt-percent").textContent, "0%");
  assert.equal(row.querySelector(".gantt-fill").style.width, "0%");
  assert.equal(parseFloat(row.querySelector(".gantt-range").style.width), 100 / 31);
  assert.equal(row.querySelector("button.gantt-result-date"), null);
});

test("zoom clips the interval and computes progress from the original dates", t => {
  const {row} = render(t, {...dates, due:"2027-01-20"}, {
    value:50, period:{start:dayOf("2027-01-06"),size:10}, closed:true,
  });
  const bar = row.querySelector(".gantt-range");
  assert.ok(bar.classList.contains("cut-start") && bar.classList.contains("cut-end"));
  assert.equal(bar.querySelector(".gantt-fill").style.width, "50%");
  assert.equal(row.querySelector("button.gantt-outcome"), null);
});

test("a legacy due day stays a marker in the KR cell without an invented start", t => {
  const {row} = render(t, {mode:"deadline",due:dates.due});
  assert.equal(row.querySelector(".gantt-range"), null);
  assert.equal(row.querySelectorAll(".outcome-tick").length, 1);
  assert.equal(row.querySelector(".gantt-result-date").textContent, "29.01");
});

test("a deadline can be added from the KR itself without creating an extra row", t => {
  const {row} = render(t, {mode:"deadline"});
  assert.equal(row.querySelector(".gantt-range"), null);
  assert.equal(row.querySelector("button.outcome-set").textContent, "Указать срок");
});

test("previous deadline and delivery keep their markers on the same KR track", t => {
  const {row} = render(t, {...dates, previousDue:"2027-01-15", completed:"2027-01-23"}, {value:"100"});
  assert.equal(row.querySelectorAll(".outcome-previousDue").length, 1);
  assert.equal(row.querySelectorAll(".outcome-completed").length, 1);
  assert.match(row.querySelector(".gantt-outcome").title, /15.01.2027 → 29.01.2027.*Выполнено в срок/);
  assert.equal(row.querySelector(".gantt-fill").style.width, "100%");
});

test("a KR without its own start retains the summary span of its work", t => {
  const {row} = render(t, {mode:"deadline", due:dates.due}, {work:true});
  const span = row.querySelector(".gantt-tree-span");
  assert.equal(parseFloat(span.style.left), 14 / 31 * 100);
  assert.equal(row.querySelector(".gantt-result-range"), null);
});

test("a quarterly deadline is not turned into the last day of the quarter", t => {
  const {row} = render(t, {mode:"metric",start:dates.start,dueQuarter:"2027-Q1"});
  assert.equal(row.querySelector(".gantt-range"), null);
  assert.match(row.querySelector(".gantt-result-date").textContent, /I квартал 2027/);
});

test("the list uses the existing start and due columns", t => {
  const {row} = render(t, dates, {mode:"list"});
  const cells = row.querySelectorAll("td");
  assert.equal(cells.length, 7);
  assert.match(cells[2].textContent, /2027/);
  assert.equal(cells[4].textContent, "29.01.2027");
});

test("fit includes a KR start even when it predates the first task", () => {
  const period = fitWindow([], january.start, null, [{results:[{outcome:{...dates,start:"2026-07-10"}}]}]);
  assert.ok(period.start <= dayOf("2026-07-10"));
  assert.ok(period.start + period.size > dayOf(dates.due));
});

test("fitting the chart keeps entire month windows and does not invent a delivery day", t => {
  const agreed = {mode:"metric", dueMonth:"2028-02", proposedMonth:"2028-04"};
  const proposed = {mode:"deadline", proposedMonth:"2028-06"};
  const period = fitWindow([], january.start, null, [{results:[{outcome:agreed}, {outcome:proposed}]}]);
  assert.ok(period.start <= dayOf("2028-02-01"));
  assert.ok(period.start + period.size > dayOf("2028-06-30"));
  const {row} = render(t, agreed, {period});
  assert.equal(row.querySelector(".outcome-tick"), null);
  const window = row.querySelector(".delivery-window");
  assert.equal(window.classList.contains("is-proposed"), false);
  assert.equal(parseFloat(window.style.width), 100 * 29 / period.size);
  assert.match(row.querySelector(".delivery-month").textContent, /февраль.*На подтверждении.*апрель/);
  const {row:other} = render(t, proposed, {period});
  assert.equal(other.querySelector(".delivery-window").classList.contains("is-proposed"), true);
  assert.equal(other.querySelector(".outcome-tick"), null);
});

test("a proposed month never draws over the agreed exact-day interval", t => {
  const {row} = render(t, {...dates, proposedMonth:"2027-03"});
  assert.equal(row.querySelector(".delivery-window"), null);
  assert.equal(row.querySelector(".gantt-result-date").textContent, "29.01");
  assert.match(row.querySelector(".delivery-month").textContent, /На подтверждении/);
  assert.equal(parseFloat(row.querySelector(".gantt-tree-span").style.width), 29 / 31 * 100);
});
