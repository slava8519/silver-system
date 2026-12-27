import test from "node:test";
import assert from "node:assert/strict";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {dayOf} from "../second_brain/web/gantt/gantt-axis.js";
import {agreedDates, dueMoved, outcomeParts, taskDueText} from "../second_brain/web/gantt/gantt-outcomes.js";
import {reportReading, reportContent} from "../second_brain/web/gantt/gantt-report-content.js";

const today = "2026-12-17";
const day = dayOf(today);

test("Dates and explicit delivery confirm completion independently of work readiness", () => {
  const due = "2026-12-15";
  assert.equal(outcomeParts({due}, today, 100).status, "");
  assert.equal(outcomeParts({due}, today, 25).status, "В работе");
  assert.equal(outcomeParts({due}, today, "99.9999999999999999").status, "В работе");
  assert.equal(taskDueText({due,status:"in_progress",statusGroup:"active"}, day), "Срок 15.12 · В работе");
  assert.equal(taskDueText({due,status:"⌛ In progress"}, day), "Срок 15.12");
  assert.equal(outcomeParts({confirmedOnTime:true}, today, 90).status, "✓ Выполнено в срок");
  assert.equal(outcomeParts({due, completed:due}, today).status, "✓ Выполнено в срок 15.12");
  assert.equal(outcomeParts({due, completed:today}, today).status, "Выполнено позже срока 17.12");
  assert.equal(outcomeParts({completed:today}, today).status, "✓ Выполнено 17.12");
  assert.equal(outcomeParts({dueQuarter:"2026-Q4", completed:today}, today).late, false);
  assert.equal(outcomeParts({dueQuarter:"2026-Q3", completed:today}, today).late, true);
  assert.equal(reportReading({kind:"numeric", measurement:{value:"0"}, target:"3", unit:"шт.", operator:">="}), "0 из 3 шт.");
});

test("An agreed reschedule shows both dates, unlike a forecast, correction or more precise date", () => {
  const row = {due:"2026-11-30", forecast:"2027-01-03", readiness:{value:70}};
  assert.equal(taskDueText(row, day), "Срок 30.11 · В работе · Прогноз 03.01.2027");
  assert.equal(taskDueText({...row, completed:today}, day), "");
  assert.equal(taskDueText({...row, due:null}, day), "");
  assert.equal(taskDueText({...row, previousDue:"2026-11-18", dueCorrection:true}, day), taskDueText(row, day));
  assert.equal(taskDueText({previousDue:row.due, due:row.forecast, status:"in progress", statusGroup:"active"}, day),
    "Перенос 30.11 → 03.01.2027 · В работе");
  assert.equal(dueMoved({previousQuarter:"2026-Q4", due:today}), false);
  assert.equal(agreedDates({previousQuarter:"2026-Q4", dueQuarter:"2027-Q1"}, today), "IV квартал 2026 → I квартал 2027");
});

test("Report separates work in progress from moves and hides internal reasons in all scopes", t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const move = {previousDue:"2026-12-22",due:"2027-01-04",inProgress:true,title:"Пробы",reason:"Личная пометка"};
  const result = {id:"kr",title:"КР 1.1 · Отбор",outcome:{mode:"deadline",confirmedOnTime:true},cells:[{
    month:"2026-12",moves:[move],ongoing:[{title:"Материалы",due:"2026-11-03",forecast:"2027-01-10"}],
  }]};
  const data = {asOf:today,objectives:[{id:"g",title:"Цель 1 · Коллекция",results:[result]}],
    transfers:[{title:"Цель 2 · Конкурс",outcome:{previousQuarter:"2026-Q4",dueQuarter:"2027-Q1"}}]};
  const body = reportContent(makeUI(doc), data, "", false);
  assert.match(body.querySelector(".period-transfers").textContent, /КонкурсIV квартал 2026 → I квартал 2027/);
  const selected = reportContent(makeUI(doc), data, "kr", false);
  assert.equal(selected.querySelector(".period-transfers"), null);
  assert.match(selected.textContent, /Выполнено в срок/);
  assert.match(selected.textContent, /22.12 → 04.01.2027 · В работе/);
  assert.match(selected.textContent, /Срок 03.11 · Прогноз 10.01.2027/);
  assert.doesNotMatch(selected.textContent, /Сделано|Личная пометка/);
});
