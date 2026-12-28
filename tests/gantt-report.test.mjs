import test from "node:test";
import assert from "node:assert/strict";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";
import {openPlanReport} from "../second_brain/web/gantt/gantt-report.js";
import {reportContent, reportMonth, reportReading} from "../second_brain/web/gantt/gantt-report-content.js";

function report() {
  const part = text => ({text, manual:true, sources:[{path:"Notes/Proof.md", line:2, quote:"Tested"}]});
  return {
    id:"q4", title:"Зимняя серия", asOf:"2026-11-18", revision:"v1", snapshots:[],
    objectives:[{id:"g", title:"Цель 1 · Серия", results:[{
      id:"a", title:"КР 1.1 · Кедр", metrics:[{kind:"boolean", title:"Кедр", measurement:{value:false}}],
      cells:[
        {month:"2026-10", done:part("Готова основа.")},
        {month:"2026-11", done:part("Есть образец."), plan:part("Сравнить.")},
        {month:"2026-12", plan:part("Выбрать.")},
      ],
    }, {id:"b", title:"Бергамот", cells:[]}]}],
  };
}

test("Report readings preserve measured zero, use thresholds and avoid implying missing observations are failures", () => {
  assert.equal(reportMonth("2026-12"), "Декабрь");
  assert.equal(reportReading({kind:"numeric", unit:"%", measurement:{value:0}, target:0.8, operator:"<="}), "0% · Цель ≤ 0,8%");
  assert.equal(reportReading({kind:"boolean", measurement:null}), "");
  assert.equal(reportReading({kind:"boolean", measurement:{value:false}}), "Нет");
  assert.equal(reportReading({target:3, operator:">=", unit:"шт."}), "Цель ≥ 3 шт.");
});

test("A stakeholder acceptance takes precedence over a past negative reading and shows its actual year", t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const data = report();
  const metric = data.objectives[0].results[0].metrics[0];
  metric.measurement.date = "2024-12-01";
  metric.acceptedOn = "2025-01-03";
  const body = reportContent(makeUI(doc), data, "a", false);
  const reading = body.querySelector(".period-reading");
  assert.match(reading.textContent, /Принято заказчиком.*2025/u);
  assert.doesNotMatch(reading.textContent, /не выполнен|2024/u);
  assert.equal(reading.querySelector("time").dateTime, "2025-01-03");
  delete metric.measurement;
  assert.equal(reportReading(metric), "Принято заказчиком");
});

test("Monthly report keeps plans apart from outcomes and never puts working evidence on screen", () => {
  const {doc, cleanup} = installDOM();
  try {
    const body = reportContent(makeUI(doc), report(), "a", false);
    assert.equal(body.querySelectorAll(".period-result").length, 1);
    assert.equal(body.querySelectorAll(".period-month").length, 3);
    assert.equal(body.querySelectorAll(".period-next").length, 2);
    assert.equal(body.querySelectorAll(".period-edit").length, 0);
    assert.match(body.querySelector('[aria-current="date"]').textContent, /СделаноЕсть образец\.ПланСравнить/);
    assert.match(body.textContent, /Критерий не выполнен/);
    assert.doesNotMatch(body.textContent, /Бергамот|Источник|Proof\.md|Править|Tested/);
  } finally { cleanup(); }
});

test("All goals start collapsed with Gantt percentages, including zero, and distinguish the readiness date", async () => {
  const {doc, cleanup} = installDOM();
  let dispose;
  try {
    const data = {...report(), readinessAsOf:"2026-12-17"};
    const goal = data.objectives[0];
    Object.assign(goal, {readiness:"80.55", hasEstimates:true});
    data.objectives.push({...goal, id:"g2", title:"Цель 2 · Выпуск", readiness:"0", hasEstimates:false});
    const ui = makeUI(doc);
    ui.api = async () => data;
    const view = ui.node("div");
    doc.body.append(view);
    await openPlanReport(ui, view, "q4", new URLSearchParams("tab=report"), fn => {dispose = fn;});
    const toggles = view.querySelectorAll(".period-objective-toggle");
    assert.deepEqual(Array.from(toggles, t => t.getAttribute("aria-expanded")), ["false", "false"]);
    assert.deepEqual(Array.from(toggles, t => t.querySelector(".period-objective-progress").textContent), ["≈80,55%", "0%"]);
    assert.equal(view.querySelector(".period-toggle-all").textContent, "Раскрыть цели");
    const date = view.querySelector(".period-readiness-date");
    assert.equal(date.getAttribute("datetime"), data.readinessAsOf);
    assert.match(date.textContent, /Готовность на 17/);
    await toggles[0].click();
    assert.equal(toggles[0].querySelector(".period-objective-progress").textContent, "≈80,55%");
    assert.equal(toggles[1].getAttribute("aria-expanded"), "false");
    const focused = reportContent(ui, data, "g", false);
    assert.equal(focused.querySelector(".period-objective-toggle"), null);
    assert.equal(focused.querySelector(".period-objective-progress").textContent, "≈80,55%");
    assert.equal(focused.querySelector(".period-objective-content").classList.contains("is-folded"), false);
  } finally { dispose?.(); cleanup(); }
});

test("KR percentages retain estimates and zero, leaving unmeasured results blank in a filtered report", async () => {
  const {doc, cleanup} = installDOM();
  let dispose;
  try {
    const data = {...report(), readinessAsOf:"2026-12-17"};
    const goal = data.objectives[0];
    Object.assign(goal.results[0], {readiness:"87.75", hasEstimates:true, readinessBasis:"workEstimate"});
    Object.assign(goal.results[1], {readiness:"0", hasEstimates:false, readinessBasis:"metric"});
    goal.results.push({id:"c", title:"КР 1.3 · Новая проба", readiness:null, cells:[]});
    const ui = makeUI(doc);
    ui.api = async () => data;
    const view = ui.node("div");
    doc.body.append(view);
    await openPlanReport(ui, view, "q4", new URLSearchParams("tab=report&okr=g"), fn => {dispose = fn;});
    const values = view.querySelectorAll(".period-result-progress");
    assert.deepEqual(Array.from(values, p => p.textContent), ["≈87,75%", "0%"]);
    assert.deepEqual(Array.from(values, p => p.title), ["Оценка по работам", "Готовность по метрикам"]);
    assert.equal(view.querySelector(".period-objective-progress"), null);
    const date = view.querySelector(".period-readiness-date");
    assert.equal(date.hidden, false);
    assert.equal(date.getAttribute("datetime"), data.readinessAsOf);
    const scope = view.querySelector(".gantt-okr-filter");
    scope.value = "c";
    scope.dispatchEvent({type:"change"});
    assert.equal(view.querySelector(".period-result-progress"), null);
    assert.equal(date.hidden, true);
  } finally { dispose?.(); cleanup(); }
});

test("Pending acceptance remains distinct from completed work and dated delivery", () => {
  const {doc, cleanup} = installDOM();
  try {
    const data = {...report(), readinessAsOf:"2026-12-17"};
    const goal = data.objectives[0];
    Object.assign(goal, {readiness:"100", readinessBasis:"results", awaitingAcceptance:true});
    const [pending, delivered] = goal.results;
    Object.assign(pending, {readiness:"100", readinessBasis:"work", awaitingAcceptance:true,
      outcome:{mode:"deadline", due:"2026-11-25"}});
    Object.assign(delivered, {readiness:"100", readinessBasis:"delivery", awaitingAcceptance:false,
      outcome:{mode:"deadline", due:"2026-11-15", completed:"2026-11-10"}});
    const ui = makeUI(doc);
    const body = reportContent(ui, data, "", false);
    const toggle = body.querySelector(".period-objective-toggle");
    assert.equal(toggle.querySelector(".period-acceptance").textContent, "Ожидает приёмки");
    assert.equal(toggle.querySelector(".period-objective-progress").title, "Готовность по КР");
    const [first, second] = body.querySelectorAll(".period-result");
    assert.equal(first.querySelector("h3").querySelector(".period-acceptance").textContent, "Ожидает приёмки");
    assert.equal(first.querySelector(".period-result-progress").textContent, "100%");
    assert.doesNotMatch(first.textContent, /Выполнено/);
    assert.match(second.textContent, /Выполнено в срок/);
    assert.equal(second.querySelector(".period-result-progress").title, "Сдача подтверждена");
    assert.equal(second.querySelector(".period-acceptance"), null);
    pending.outcome.confirmedOnTime = true;
    const past = reportContent(ui, data, pending.id, false).querySelector(".period-result");
    assert.match(past.textContent, /Выполнено в срок/);
    assert.equal(past.querySelector(".period-acceptance"), null);
  } finally { cleanup(); }
});

test("Folding a saved report is local to the view and leaves ungrouped work visible", async () => {
  const {doc, getHash, cleanup} = installDOM();
  let dispose;
  try {
    const data = {...report(), readOnly:true, snapshotId:"s1"};
    data.objectives.push({id:"outside", results:[{id:"outside", title:"Другие работы", cells:[]}]});
    const copy = JSON.stringify(data);
    const ui = makeUI(doc);
    const calls = [];
    ui.api = async path => { calls.push(path); return data; };
    const view = ui.node("div");
    doc.body.append(view);
    await openPlanReport(ui, view, "q4", new URLSearchParams("tab=report&snapshot=s1"), fn => {dispose = fn;});
    const hash = getHash();
    assert.equal(view.querySelector(".period-toggle-all"), null);
    assert.equal(view.querySelectorAll(".period-objective-toggle").length, 1);
    assert.equal(view.querySelector(".period-objective-progress"), null);
    assert.equal(view.querySelector(".period-result-progress"), null);
    assert.equal(view.querySelector(".period-acceptance"), null);
    const panels = view.querySelectorAll(".period-objective-content");
    assert.equal(panels[0].classList.contains("is-folded"), true);
    assert.equal(panels[1].classList.contains("is-folded"), false);
    assert.match(panels[1].textContent, /Другие работы/);
    assert.equal(getHash(), hash);
    await view.querySelector('[data-control="present"]').click();
    const toggle = view.querySelector(".period-objective-toggle");
    assert.equal(toggle.getAttribute("aria-expanded"), "false");
    await toggle.click();
    assert.equal(toggle.getAttribute("aria-expanded"), "true");
    assert.deepEqual(calls, ["plan/report?id=q4&snapshotId=s1"]);
    assert.equal(JSON.stringify(data), copy);
  } finally { dispose?.(); cleanup(); }
});

test("Opening a report snapshot keeps the KR filter on return to the Gantt and removes presentation mode on disposal", async () => {
  const {doc, getHash, cleanup} = installDOM({initialHref:"http://localhost/#plan/q4?tab=report&snapshot=s1&okr=a&present=1"});
  let dispose;
  try {
    const calls = [];
    let target;
    const ui = makeUI(doc, {go:hash => {target = hash;}});
    ui.api = async path => {
      calls.push(path);
      return {...report(), snapshotId:"s1", snapshots:[{id:"s1", asOf:"2026-11-18", createdAt:"2026-11-18T12:00:00Z"}], readOnly:true};
    };
    const view = ui.node("div");
    doc.body.append(view);
    await openPlanReport(ui, view, "q4", new URLSearchParams("tab=report&snapshot=s1&okr=a&present=1"), fn => {dispose = fn;});
    assert.deepEqual(calls, ["plan/report?id=q4&snapshotId=s1"]);
    assert.ok(doc.body.classList.contains("gantt-present"));
    assert.equal(view.querySelector(".period-actions"), null);
    assert.match(getHash(), /snapshot=s1/);
    await view.querySelector('[data-control="present"]').click();
    assert.ok(!doc.body.classList.contains("gantt-present"));
    await view.querySelector('[data-control="chart"]').click();
    assert.equal(target, "#plan/q4?okr=a");
    await view.querySelector('[data-control="present"]').click();
    dispose();
    assert.ok(!doc.body.classList.contains("gantt-present"));
  } finally { dispose?.(); cleanup(); }
});

test("an excluded KR transfer remains visible under its objective and its own filter only", t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const ui = makeUI(doc);
  const data = report();
  data.objectives.push({id:"other", title:"Другая цель", results:[]});
  data.transfers = [{ownerKey:"result/moved", objectiveId:"g", title:"Дегустация",
    outcome:{previousQuarter:"2026-Q4", dueQuarter:"2027-Q1"}}];
  for (const scope of ["", "g", "moved", "other", "a"]) {
    const body = reportContent(ui, data, scope, false);
    const rows = body.querySelectorAll(".period-transfer");
    const visible = ["", "g", "moved"].includes(scope);
    assert.equal(rows.length, visible ? 1 : 0, "scope=" + scope);
    if (visible) assert.match(rows[0].textContent, /ДегустацияIV квартал 2026 → I квартал 2027/);
  }
});

test("a stale or transferred filter never displays unrelated goals and clearing it drops the old Gantt selection", async t => {
  const {doc, getHash, cleanup} = installDOM();
  let dispose;
  t.after(() => { dispose?.(); cleanup(); });
  const data = report();
  data.transfers = [{ownerKey:"objective/moved",title:"Осенняя серия",outcome:{previousQuarter:"2026-Q4",dueQuarter:"2027-Q1"}}];
  let target;
  const ui = makeUI(doc, {go:hash => {target = hash;}});
  ui.api = async () => data;
  const view = ui.node("div");
  doc.body.append(view);
  const params = new URLSearchParams("tab=report&task=old&okr=moved&asOf=2026-11-18");
  await openPlanReport(ui, view, "q4", params, fn => { dispose = fn; });
  assert.equal(view.querySelector(".period-objective"), null);
  assert.equal(view.querySelector(".period-actions"), null);
  assert.match(view.querySelector(".period-transfer").textContent, /Осенняя серия/);
  assert.match(getHash(), /okr=moved/);
  const missing = reportContent(ui, data, "removed", false);
  assert.equal(missing.querySelector(".period-objective"), null);
  assert.match(missing.textContent, /Нет данных/);
  const selector = view.querySelector(".gantt-okr-filter");
  selector.value = "a";
  selector.dispatchEvent({type:"change"});
  assert.doesNotMatch(getHash(), /task=old/);
  assert.ok(view.querySelector(".period-actions"));
  assert.equal(view.querySelectorAll(".period-result").length, 1);
  assert.equal(view.querySelector(".period-transfer"), null);
  await view.querySelector('[data-control="chart"]').click();
  assert.equal(target, "#plan/q4?asOf=2026-11-18&okr=a");
});

test("gantt-report sets aria-live=polite, scrolls feedback, and restores focus on read error without wiping data", async t => {
  const {doc, cleanup} = installDOM();
  let dispose;
  t.after(() => { dispose?.(); cleanup(); });
  let failRead = false;
  let scrolled = 0;
  const ui = makeUI(doc, {
    api: async path => {
      if (failRead) throw Object.assign(new Error("Ошибка чтения отчёта"), {status: 500});
      return {...report(), snapshots:[{id:"s1", asOf:"2026-11-18", createdAt:"2026-11-18T12:00:00Z"}]};
    },
  });
  const view = ui.node("div");
  doc.body.append(view);
  await openPlanReport(ui, view, "q4", new URLSearchParams("tab=report"), fn => { dispose = fn; });
  const feedback = view.querySelector(".gantt-status");
  assert.equal(feedback.getAttribute("aria-live"), "polite");
  assert.equal(feedback.tabIndex, -1);
  feedback.scrollIntoView = () => { scrolled += 1; };

  failRead = true;
  const snapSelect = view.querySelector(".period-snapshots");
  snapSelect.focus();
  snapSelect.value = "s1";
  await snapSelect.trigger("change");

  assert.equal(scrolled, 1);
  assert.ok(view.querySelector(".period-body"));
  assert.match(feedback.textAll(), /Ошибка чтения отчёта/);
  const reloadBtn = feedback.querySelector("button");
  assert.ok(reloadBtn);
  assert.equal(doc.activeElement, reloadBtn);
});

test("gantt-report-content editCell preserves textarea draft, renders 409 conflict action, and restores focus", async t => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/q4?tab=report"});
  t.after(() => {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  });
  let wentTo = null;
  let scrolled = 0;
  const ui = makeUI(doc, {go: hash => { wentTo = hash; }});
  const data = report();
  const body = reportContent(ui, data, "a", true, async () => {
    throw Object.assign(new Error("Конфликт ревизии отчёта"), {status: 409});
  });
  doc.body.append(body);
  const editBtn = body.querySelector('.period-edit[data-month="2026-11"]');
  editBtn.focus();
  editBtn.click();

  const dialog = doc.body.querySelector("dialog.editor-dialog");
  assert.ok(dialog);
  const form = dialog.querySelector("form.period-form");
  const feedback = form.querySelector(".gantt-status");
  assert.equal(feedback.getAttribute("aria-live"), "polite");
  feedback.scrollIntoView = () => { scrolled += 1; };

  const textarea = form.querySelector("textarea");
  textarea.value = "Мой несохранённый черновик";
  const submit = form.querySelector('button[type="submit"]');
  submit.focus();
  await form.trigger("submit");

  assert.equal(editorDialogOpen(), true);
  assert.equal(form.inert, false);
  assert.equal(submit.disabled, false);
  assert.equal(textarea.value, "Мой несохранённый черновик");
  assert.equal(scrolled, 1);
  assert.match(feedback.textAll(), /Конфликт ревизии отчёта/);
  const reloadBtn = feedback.querySelector("button");
  assert.ok(reloadBtn);
  assert.equal(reloadBtn.textContent, "Перечитать данные");
  assert.equal(doc.activeElement, submit);

  reloadBtn.click();
  const discard = dialog.querySelector("dialog.editor-discard");
  assert.ok(discard);
  discard.querySelector("button.button-secondary").click();
  assert.equal(editorDialogOpen(), false);
  assert.equal(wentTo, "#plan/q4?tab=report");
  assert.equal(doc.activeElement, editBtn);
});

test("openPlanReport enforces draftShowMode, metricMonth selector bounds, krKind filter, orderMode, and readiness polish", async t => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/q1-next?tab=report&draft=1"});
  let dispose;
  t.after(() => { dispose?.(); cleanup(); });
  const calls = [];
  const data = {
    id: "q1-next", title: "Q1 2027", period: "2027-Q1", status: "draft", asOf: "2026-12-20",
    formatVersion: 2,
    readinessAsOf: "2026-12-20",
    months: ["2027-01", "2027-02", "2027-03"],
    metricMonth: "2027-02",
    revision: "v1",
    snapshots: [],
    objectives: [{
      id: "o1", title: "Цель 1", readiness: "25", weight: 60, planned: true,
      results: [
        {id: "kr1", title: "КР 1", krKind: "deadline", weight: 50, readiness: "0", planned: true, deliveryMonth: "2027-01", cells: []},
        {id: "kr2", title: "КР 2", krKind: "monthly_metric", weight: 50, readiness: "80", planned: true, metrics: [], cells: []},
      ],
    }],
  };
  const ui = makeUI(doc, {
    api: async ep => { calls.push(ep); return data; },
    go: () => {},
  });
  const view = ui.node("div");
  doc.body.append(view);
  await openPlanReport(ui, view, "q1-next", new URLSearchParams("tab=report&draft=1"), fn => { dispose = fn; });

  const toggle = view.querySelector('.gantt-head-actions [data-control="draft-mode"]');
  assert.ok(toggle);
  assert.equal(toggle.getAttribute("aria-pressed"), "true");
  assert.equal(view.querySelector(".period-readiness-date").hidden, true);
  assert.equal(view.querySelector(".period-objective-progress"), null);
  const saveSnap = view.querySelector(".period-actions button.gantt-tool-accent");
  assert.ok(saveSnap);
  assert.equal(saveSnap.disabled, true);

  const monthSelect = view.querySelector("select.metric-window");
  assert.ok(monthSelect);
  assert.deepEqual(Array.from(monthSelect.options, o => o.value), ["", "2027-01", "2027-02", "2027-03"]);
  assert.ok(view.querySelector('.period-month[data-month="2027-02"].is-active-month'));

  const krKindSel = view.querySelector('select[data-control="kr-kind"]');
  assert.ok(krKindSel);
  const orderSel = view.querySelector("select.gantt-order-mode");
  assert.ok(orderSel);

  // Active non-draft mode before quarter start shows uniform "Запланировано"
  const activeData = {
    ...data,
    status: "active",
    objectives: [{...data.objectives[0], readiness: null, results: [{...data.objectives[0].results[0], readiness: null}]}],
  };
  const activeBody = reportContent(ui, activeData, "", false, null, {draftShowMode: false, preQuarter: true, monthName: m => m});
  assert.match(activeBody.textAll(), /Запланировано/);
  assert.ok(activeBody.querySelector(".kr-weight-badge"));
  assert.ok(calls.length >= 1);
});
