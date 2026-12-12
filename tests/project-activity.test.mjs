import assert from "node:assert/strict";
import test from "node:test";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";
import {planningView} from "../second_brain/web/gantt/gantt.js";
import {dateText} from "../second_brain/web/gantt/gantt-axis.js";
import {activityCatalog, catalogRows, matchingPlans, projectDates} from "../second_brain/web/gantt/project-activity.js";
import {eligibleWork, planProjects, relationshipFacts} from "../second_brain/web/gantt/project-participation.js";

test("project participation, selected work and KR context have distinct descriptions", () => {
  const counted = n => n + " работы";
  const contextOnly = {contextResultCount:1, taskCount:0};
  assert.deepEqual(relationshipFacts(contextOnly, counted), ["Контекст для 1 КР"]);
  assert.deepEqual(relationshipFacts({explicitlyIncluded:true, taskCount:0}, counted),
    ["Проект включён в план", "Работы пока не выбраны"]);
  assert.deepEqual(relationshipFacts({...contextOnly, taskCount:2, okrTaskCount:1}, counted),
    ["2 работы в плане", "Из них в КР — 1", "Контекст для 1 КР"]);
});

test("the work picker excludes all project work already visible on the plan chart", () => {
  const project = [{id:"direct"}, {id:"from-kr"}, {id:"available"}];
  const plan = [{id:"other-project"}, {id:"direct"}, {id:"from-kr"}];
  assert.deepEqual(eligibleWork(project, plan), [{id:"available"}]);
  assert.deepEqual(eligibleWork(project, []), project);
});

test("OKR filters plans by objectives or key results regardless of their period", () => {
  const annual = {id:"year", objectiveCount:1, resultCount:0};
  const quarter = {id:"quarter", objectiveCount:0, resultCount:1};
  const workPlan = {id:"work", objectiveCount:0, resultCount:0};
  const rows = {projects:[{id:"project"}], plans:[annual, quarter, workPlan], unassigned:[{id:"old-kr"}]};
  assert.deepEqual(catalogRows("okr", rows), {plans:[annual, quarter]});
  assert.deepEqual(catalogRows("plans", rows), {plans:[annual, quarter, workPlan]});
  assert.deepEqual(catalogRows("projects", rows), {projects:rows.projects});
});

test("a result search opens its enclosing plan and preserves the selected direction", () => {
  const kr = {id:"kr", title:"Учёт работ", direction:"work"};
  const period = {id:"period", title:"Квартал", directionIds:["work","home"], results:[kr]};
  assert.deepEqual(matchingPlans([period], "work", ["учет","работ"])[0].matchingResults, [kr]);
  assert.deepEqual(matchingPlans([period], "home", ["учет"]), []);
  assert.deepEqual(matchingPlans([period], "", ["квартал"])[0].matchingResults, []);
});

test("key results outside plans stay accessible without contributing to a filtered plan count", () => {
  const rows = {projects:[], plans:[{id:"old-plan"}], unassigned:Array.from({length:13}, (_, id) => ({id}))};
  assert.deepEqual(catalogRows("okr", rows), {plans:[]});
  assert.deepEqual(catalogRows("unassigned", rows), {unassigned:rows.unassigned});
  assert.deepEqual(catalogRows("all", rows), rows);
});

test("agreed project period stays distinct from the shorter work schedule", () => {
  const dates = {projectStart:"2026-01-01",due:"2026-12-31",start:"2026-02-01",end:"2026-03-01"};
  assert.deepEqual(projectDates(dates), [
    "Период проекта · " + dateText(dates.projectStart) + " — " + dateText(dates.due),
    "Даты работ · " + dateText(dates.start) + " — " + dateText(dates.end)
  ]);
  assert.equal(projectDates({...dates,start:null,end:null}).length,1);
});

test("partial dates display their source and an empty project acquires no horizon", () => {
  assert.deepEqual(projectDates({}), []);
  assert.deepEqual(projectDates({projectStart:"2026-01-01"}), ["Начало проекта · " + dateText("2026-01-01")]);
  assert.deepEqual(projectDates({due:"после решения комиссии"}), ["Срок проекта · после решения комиссии"]);
  assert.deepEqual(projectDates({start:"2026-02-01",end:"2026-02-01"}), ["Даты работ · " + dateText("2026-02-01")]);
});

test("plan and activity entry points use one catalogue; the chart keeps its plan chooser", async () => {
  const calls = [];
  const open = planningView({api: async path => { calls.push(path); return {}; }});
  const view = {isConnected: false};
  try {
    for (const route of ["plans", "activity"]) {
      globalThis.location = {hash: "#" + route};
      await open(view, null, null, route);
      assert.deepEqual(calls.splice(0), ["plan/activity"]);
    }
  } finally {
    delete globalThis.location;
  }
  await open(view, "period", null, "plan");
  assert.deepEqual(calls, ["plans", "plan?id=period"]);
});

test("activityCatalog renders tabs, withOKR toggle, direction/search filtering, and 12-item pagination", async () => {
  const {doc, replaced, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#activity"});
  try {
    const projects = Array.from({length: 14}, (_, i) => ({
      id: "pr" + i, title: "Проект " + String(i).padStart(2, "0"), direction: i % 2 ? "d2" : "d1",
      directionTitle: i % 2 ? "Личное" : "ИТ", taskCount: 1, plans: [],
    }));
    const ui = makeUI(doc, {
      api: async () => ({
        name: "V",
        directions: [{id: "d1", title: "ИТ"}, {id: "d2", title: "Личное"}],
        projects,
        plans: [{id: "pl1", title: "Q4", status: "open", objectiveCount: 1, resultCount: 1, directionIds: ["d1"], results: [], projects: []}],
        unassignedResults: [{id: "kr0", title: "Старый КР", direction: "d1"}],
      }),
      go: () => {},
    });
    const view = doc.createElement("div");
    doc.body.append(view);

    await activityCatalog(ui, view);
    assert.ok(view.querySelector(".activity-grid"));
    assert.equal(view.querySelector(".activity-help-link").getAttribute("href"), "/guide?page=guide&lang=ru#проектная-деятельность");
    assert.ok(view.querySelector(".section-hint").textContent.includes("Проекты объединяют работы"));

    // Switch to projects tab -> 12-item pager appears
    const tabs = view.querySelectorAll(".activity-tab");
    tabs.find(b => b.textContent === "Проекты").click();
    assert.ok(view.querySelector(".activity-pages"));
    assert.equal(view.querySelectorAll(".activity-row").length, 12);

    // Toggle "С OKR" checkbox
    const okrChk = view.querySelector('.activity-okr-filter input[type="checkbox"]');
    okrChk.checked = true;
    okrChk.dispatch("change");
    assert.ok(replaced.some(h => h.includes("view=okr")));
    assert.ok(view.textAll().includes("Все результаты вне планов"));
    assert.ok(view.querySelector('a[href="#offplan-gantt?tab=suggestions"]'));
  } finally {
    cleanup();
  }
});

test("activityCatalog filters by status dropdown and 'Только активные' checkbox, sorts active projects first, and localizes pills", async () => {
  const {doc, replaced, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#activity"});
  try {
    const ui = makeUI(doc, {
      api: async () => ({
        name: "V",
        directions: [{id: "d1", title: "ИТ"}],
        projects: [
          {id: "p-done", title: "А-Закрытый", direction: "d1", directionTitle: "ИТ", status: "Принят", statusGroup: "done", taskCount: 0, plans: []},
          {id: "p-hold", title: "Б-Пауза", direction: "d1", directionTitle: "ИТ", status: "on_hold", statusGroup: "on_hold", taskCount: 0, plans: []},
          {id: "p-act", title: "Я-Активный", direction: "d1", directionTitle: "ИТ", status: "active", statusGroup: "active", taskCount: 2, plans: []},
        ],
        plans: [
          {id: "pl-open", title: "OKR Q4", status: "active", objectiveCount: 1, resultCount: 2, directionIds: ["d1"], results: [], projects: []},
          {id: "pl-old", title: "OKR Q3", status: "closed", objectiveCount: 1, resultCount: 1, directionIds: ["d1"], results: [], projects: []},
        ],
        unassignedResults: [],
      }),
      go: () => {},
    });
    const view = doc.createElement("div");
    doc.body.append(view);

    await activityCatalog(ui, view);
    const initialProjNames = [...view.querySelectorAll('[data-kind="projects"] .activity-name')].map(el => el.textContent);
    assert.deepEqual(initialProjNames, ["Я-Активный", "Б-Пауза", "А-Закрытый"]);
    assert.ok(view.textAll().includes("В работе"));
    assert.ok(view.textAll().includes("На паузе"));
    assert.ok(view.textAll().includes("Принят")); // server group controls sort and filter, raw text remains visible

    // Toggle "Только активные" checkbox -> hides on_hold project, done project, and closed plan
    const checks = view.querySelectorAll('.activity-okr-filter input[type="checkbox"]');
    assert.equal(checks.length, 2);
    const activeChk = checks[1];
    const statusSelect = view.querySelector('select[data-control="activity-status"]');
    activeChk.checked = true;
    activeChk.dispatch("change");
    assert.equal(statusSelect.value, "active");
    assert.ok(replaced.some(h => h.includes("status=active")));
    assert.ok(view.textAll().includes("Я-Активный"));
    assert.ok(!view.textAll().includes("Б-Пауза"));
    assert.ok(!view.textAll().includes("OKR Q3"));

    // Select "На паузе" -> unchecks "Только активные" and shows only paused project
    statusSelect.value = "on_hold";
    statusSelect.dispatch("change");
    assert.equal(activeChk.checked, false);
    assert.ok(view.textAll().includes("Б-Пауза"));
    assert.ok(!view.textAll().includes("Я-Активный"));

    // Select "Завершённые и архив" -> shows done project AND closed plan
    statusSelect.value = "closed";
    statusSelect.dispatch("change");
    assert.ok(view.textAll().includes("А-Закрытый"));
    assert.ok(view.textAll().includes("OKR Q3"));
    assert.ok(!view.textAll().includes("OKR Q4"));

    // Empty status ("cancelled") -> reset filters button restores full list
    statusSelect.value = "cancelled";
    statusSelect.dispatch("change");
    const resetBtn = view.querySelector(".activity-empty button");
    assert.ok(resetBtn);
    resetBtn.click();
    assert.equal(statusSelect.value, "");
    assert.ok(view.textAll().includes("Я-Активный"));
  } finally {
    cleanup();
  }
});

test("planProjects loads included/available projects on toggle and submits project membership", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const api = async (url, payload) => {
      calls.push({url, payload});
      if (url === "plan/activity") {
        return {
          plans: [{id: "pl1", status: "open", revision: "pr-1", projects: [{id: "p1", title: "Маяк", explicitlyIncluded: true, taskCount: 0}]}],
          projects: [{id: "p1", title: "Маяк"}, {id: "p2", title: "Аврора", directionTitle: "ИТ"}],
        };
      }
      if (url.startsWith("plan/project-gantt")) return {items: [{id: "t1", title: "T1"}]};
      return {ok: true};
    };
    const ui = makeUI(doc, {api});
    let refreshed = 0;
    const box = planProjects(ui, "pl1", {open: false, currentPlan: () => ({items: []}), refreshChart: async () => { refreshed += 1; }});
    doc.body.append(box);

    box.open = true;
    await box.trigger("toggle");
    assert.ok(box.textAll().includes("Маяк"));
    assert.ok(box.querySelector(".plan-project-add button"));

    // Include available project p2
    box.querySelector(".plan-project-add button").click();
    await new Promise(r => setTimeout(r, 10));
    const dlg = doc.body.querySelector("dialog.editor-dialog");
    assert.ok(dlg.classList.contains("editor-dialog--compact"));
    const form = dlg.querySelector("form.dialog-form");
    assert.ok(form);
    form.querySelector("select").value = "p2";
    await form.trigger("submit");
    assert.ok(calls.some(c => c.url === "plan/project-membership" && c.payload.projectId === "p2" && c.payload.present === true));
    assert.equal(refreshed, 1);
  } finally {
    if (editorDialogOpen()) {
      leaveEditor(() => {});
      doc.querySelector("dialog.editor-discard button.button-secondary")?.click();
    }
    cleanup();
  }
});
