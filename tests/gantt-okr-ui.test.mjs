import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {okrLink, openOKR} from "../second_brain/web/gantt/gantt-okr.js";
import {boardPage} from "../second_brain/web/gantt/gantt-okr-board.js";
import {cardPage, initiativesPanel} from "../second_brain/web/gantt/gantt-okr-detail.js";
import {
  assignmentEditor,
  linkEditor,
  objectiveEditor,
  planEditor,
  resultEditor,
  wordingButton,
} from "../second_brain/web/gantt/gantt-okr-forms.js";
import {
  criterionEditor,
  observationEditor,
  readinessEditor,
  relationsEditor,
  thresholdEditor,
  weightEditor,
} from "../second_brain/web/gantt/gantt-okr-tracking.js";
import {sourcePicker} from "../second_brain/web/gantt/gantt-okr-source.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("okrLink and openOKR route to catalog, boardPage, and cardPage", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#okr?plan=pl1"});
  try {
    const api = async endpoint => {
      if (endpoint.startsWith("plan/okr-board")) {
        return {
          plan: {id: "pl1", title: "Q4"},
          historical: false,
          root: "/vault",
          progress: {value: 50, hasEstimates: true},
          items: [{id: "t1", title: "Task 1", projectTitle: "Proj", readiness: {value: 50, kind: "estimate", date: "2026-12-01"}}],
          gaps: {unlinkedTaskIds: ["t1"], unavailableReadinessTaskIds: []},
          objectives: [{
            id: "o1", title: "Goal 1", directionTitle: "IT",
            progress: {value: 100, readinessBasis:"delivery", childValue:50, childFormula:"weighted", contributions:{kr1:50}},
            results: [{
              id: "kr1", title: "KR 1", unit: "%", target: 80, taskIds: ["t1"],
              progress: {value: 50, hasEstimates: true, contributions: {t1: 50}, missingWeights: [], missingValues: []},
              criteria: [{id: "c1", title: "Speed", kind: "numeric", operator: ">=", target: 80, unit: "%", primary: true, met: true, measurement: {value: 85, date: "2026-12-01"}}],
            }],
          }],
        };
      }
      if (endpoint === "plan/okr-options") {
        return {plans: [{id: "pl1", title: "Q4"}], directions: [{id: "d1", title: "IT"}], tasks: [{id: "t1", title: "Task 1"}], projects: []};
      }
      if (endpoint.startsWith("plan/okr?")) {
        return {
          id: "kr1", title: "KR 1", objectiveId: "o1", direction: "d1", path: "OKR/KR1.md", revision: "r1",
          unit: "%", target: 80, taskIds: ["t1"], criteria: [
            {id: "c1", title: "Speed", kind: "numeric", operator: ">=", target: 80, unit: "%", primary: true,
              met: true, resolution: {status: "accepted_by_stakeholder", date:"2025-01-03",
                source:{path:"Notes/P.md", line:2, quote:"Согласовано"}, reason: "Согласовано на встрече"}},
            {id: "c2", title: "Trial", kind: "boolean", excludedFromCalculation: true, resolution: {status: "cancelled"}},
          ],
          contextProjects: [{id: "pr1", title: "Proj 1"}],
        };
      }
      if (endpoint.startsWith("plans")) return {items: [{id: "pl1", title: "Q4"}], archived: []};
      if (endpoint.startsWith("plan/suggestions")) return {items: []};
      return {};
    };
    const ui = makeUI(doc, {api, go: () => {}});
    assert.equal(okrLink(ui).href, "#activity");
    assert.equal(okrLink(ui, "pl1").href, "#okr?plan=pl1");

    const view = doc.createElement("div");
    doc.body.append(view);
    await openOKR(ui, view, null, id => "#plan/" + id, "pl1");
    assert.ok(view.querySelector("table.okr-table"));
    assert.match(view.querySelector(".okr-goal-summary").textAll(), /Сдача подтверждена · 100%/);

    // Toggle expanded initiatives panel in board
    const expandBtn = view.querySelector("button.okr-expand");
    expandBtn.click();
    assert.ok(view.querySelector("tr.okr-expanded-row"));
    assert.equal(view.querySelector("th.okr-goal").rowSpan, 2);

    // Card page
    view.replaceChildren();
    await openOKR(ui, view, "kr1", id => "#plan/" + id, "pl1");
    const criteria = view.querySelector("table.okr-criteria-table").textAll();
    assert.match(view.querySelector(".okr-overview").textAll(), /Вклад в общую готовность КР · 50/);
    assert.match(criteria, /Принято заказчиком/);
    assert.match(criteria, /Согласовано на встрече/);
    assert.match(criteria, /Отменено/);
    assert.doesNotMatch(criteria, /Проверка не записана/);
    assert.ok(view.querySelector("table.okr-initiative-table"));
  } finally {
    cleanup();
  }
});

test("a delayed board refresh cannot revert a later saved objective", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let revision = 0, release;
    const api = async endpoint => {
      if (endpoint === "plan/objective/create") return {id: "o" + ++revision};
      if (endpoint === "plan/okr-options") {
        return {plans: [{id: "p", title: "Q4"}], directions: [{id: "d", title: "IT"}], tasks: []};
      }
      if (endpoint.startsWith("plan/okr-board")) {
        const data = {plan: {id: "p", title: "Q4"}, items: [], gaps: {unlinkedTaskIds: []},
          objectives: Array.from({length: revision}, (_, i) => ({id: "o" + (i + 1), title: "Цель " + (i + 1), results: []}))};
        if (revision === 1) await new Promise(resolve => { release = resolve; });
        return data;
      }
      return {items: []};
    };
    const view = doc.createElement("div");
    doc.body.append(view);
    await boardPage(makeUI(doc, {api}), view, "p", id => "#plan/" + id, "OKR");
    function addGoal(title) {
      const form = openEditor(doc, view.querySelector(".okr-manage .okr-editor"));
      assert.equal(doc.body.querySelector(".editor-dialog-head p").textContent, "Q4");
      form.querySelector('input[name="title"]').value = title;
      return form.trigger("submit");
    }
    const first = addGoal("Цель 1");
    await new Promise(resolve => setImmediate(resolve));
    await addGoal("Цель 2");
    assert.equal(view.querySelectorAll(".okr-goal").length, 2);
    release();
    await first;
    assert.equal(view.querySelectorAll(".okr-goal").length, 2);
  } finally {
    if (editorDialogOpen()) discardEditor(doc);
    cleanup();
  }
});

test("boardPage and cardPage handle historical snapshots and missing KR notice", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const api = async endpoint => {
      if (endpoint.startsWith("plan/okr-board")) {
        return {
          plan: {id: "pl-old", title: "Q3", status: "closed", closedAt: "2026-10-01T10:00:00Z"},
          historical: true,
          hierarchyRecorded: false,
          items: [],
          gaps: {unlinkedTaskIds: [], unavailableReadinessTaskIds: []},
          objectives: [],
        };
      }
      if (endpoint === "plans") return {items: [{id: "pl-old", title: "Q3"}]};
      return {};
    };
    const ui = makeUI(doc, {api, go: () => {}});
    const view = doc.createElement("div");
    doc.body.append(view);

    await boardPage(ui, view, "pl-old", id => "#plan/" + id, "OKR");
    assert.ok(view.querySelector(".cycle-stamp"));
    assert.ok(view.textAll().includes("цели и результаты не были зафиксированы"));

    await cardPage(ui, view, "missing-kr", "pl-old", id => "#plan/" + id);
    assert.ok(view.querySelector(".field-error").textContent.includes("нет этого ключевого результата"));
  } finally {
    cleanup();
  }
});

function openEditor(doc, trigger) {
  trigger.click();
  const form = doc.body.querySelector("dialog.editor-dialog form.okr-form");
  assert.ok(form, "An OKR draft is guarded by the shared dialog");
  return form;
}

function discardEditor(doc) {
  leaveEditor(() => {});
  doc.body.querySelector(".editor-discard .button-secondary")?.click();
  assert.equal(editorDialogOpen(), false);
}

test("gantt-okr-forms editors build lazily, filter taskPicker, handle 409 conflict, and wordingButton collapses newlines", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    let failOnce = true;
    const api = async (endpoint, payload) => {
      calls.push({endpoint, payload});
      if (endpoint === "plan/create" && failOnce) {
        failOnce = false;
        const err = new Error("Conflict");
        err.status = 409;
        throw err;
      }
      return {id: "new-1", planId: "pl1", ...(payload || {})};
    };
    const navigated = [];
    const ui = makeUI(doc, {api, go: h => { assert.equal(editorDialogOpen(), false); navigated.push(h); }});

    // planEditor lazy build + 409 conflict + cancel
    const pe = planEditor(ui, () => {});
    doc.body.append(pe);
    assert.equal(pe.querySelector("form"), null);
    const peForm = openEditor(doc, pe);
    peForm.querySelector('input[name="title"]').value = "План 2027";
    const saving = peForm.trigger("submit");
    assert.equal(peForm.inert, true);
    await saving;
    assert.equal(peForm.inert, false);
    assert.ok(peForm.textAll().includes("Перечитать данные"));
    peForm.querySelector(".work-tools .button-secondary").click();
    assert.ok(doc.body.querySelector(".editor-discard"));
    doc.body.querySelector(".editor-discard .button-primary").click();
    assert.equal(peForm.querySelector('input[name="title"]').value, "План 2027");
    discardEditor(doc);

    // objectiveEditor, resultEditor, linkEditor, assignmentEditor
    const oe = objectiveEditor(ui, "pl1", [{id: "d1", title: "ИТ"}], () => {});
    const tasks = Array.from({length: 16}, (_, i) => ({id: "t" + i, title: "Задача " + i, projectTitle: "Маяк"}));
    const re = resultEditor(ui, [{id: "o1", title: "Цель 1"}], tasks, () => {});
    const le = linkEditor(ui, {id: "kr1", revision: "r1", taskIds: ["t0"]}, tasks, () => {});
    const aeEmpty = assignmentEditor(ui, {id: "kr1", direction: "d1"}, {objectives: [], plans: []});
    const ae = assignmentEditor(ui, {id: "kr1", direction: "d1", revision: "r1"}, {
      objectives: [{id: "o1", planId: "pl1", direction: "d1", title: "Цель"}],
      plans: [{id: "pl1", title: "План Q4"}],
    });
    doc.body.append(oe, re, le, aeEmpty, ae);

    assert.ok(aeEmpty.textAll().includes("создайте цель"));
    const objective = openEditor(doc, oe);
    assert.equal(objective.querySelector("select").value, "d1");
    discardEditor(doc);
    const result = openEditor(doc, re);
    result.querySelector('input[type="search"]').value = "Задача 15";
    result.querySelector('input[type="search"]').dispatch("input");
    assert.equal(result.querySelectorAll("input.okr-choice, .okr-choice input").length, 1);
    const selected = result.querySelector(".okr-choice input");
    selected.checked = true;
    selected.dispatch("change");
    result.querySelector('input[type="search"]').value = "";
    result.querySelector('input[type="search"]').dispatch("input");
    assert.equal(selected.isConnected, false);
    leaveEditor(() => {});
    assert.ok(doc.body.querySelector(".editor-discard"), "the selection outside this page is still a draft");
    doc.body.querySelector(".editor-discard .button-secondary").click();

    // linkEditor throws if no task selected
    const linkForm = openEditor(doc, le);
    await linkForm.trigger("submit");
    assert.ok(linkForm.textAll().includes("Выберите задачу"));
    discardEditor(doc);

    // assignmentEditor navigates only after closing the dialog
    const assignment = openEditor(doc, ae);
    assignment.querySelector("select").value = "o1";
    await assignment.trigger("submit");
    assert.equal(editorDialogOpen(), false);
    assert.equal(navigated.at(-1), "#okr?plan=pl1");

    // wordingButton opens modal and collapses newlines
    const wb = wordingButton(ui, {id: "o1", title: "Старое", revision: "r1"}, "objective", () => {});
    doc.body.append(wb);
    wb.click();
    assert.equal(editorDialogOpen(), true);
    assert.ok(doc.body.querySelector("dialog.editor-dialog").classList.contains("editor-dialog--compact"));
    const dlgForm = doc.body.querySelector(".editor-dialog form.dialog-form");
    dlgForm.querySelector("textarea").value = "Первая\n  вторая";
    await dlgForm.trigger("submit");
    assert.equal(calls.find(c => c.endpoint === "plan/okr/rename").payload.title, "Первая вторая");
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("gantt-okr-tracking editors and sourcePicker handle primary lock, boolean toggle, validation, and source search", async () => {
  const {doc, cleanup} = installDOM({trackTimers: true});
  try {
    const calls = [];
    const api = async (endpoint, payload) => {
      calls.push({endpoint, payload});
      if (endpoint.startsWith("plan/okr-sources")) {
        return {items: [{id: "n1", title: "Заметка 1", path: "Notes/N1.md"}], total: 1, truncated: false};
      }
      if (endpoint.startsWith("plan/okr-source-lines")) {
        return {items: [{line: 3, ref: "l3", quote: "Рост конверсии до 12%"}], total: 1, truncated: false};
      }
      return {ok: true};
    };
    const ui = makeUI(doc, {api, go: () => {}});
    const result = {
      id: "kr1", revision: "r1", objectiveId: "o1", weight: 0.5, unit: "шт", target: 10,
      criteria: [
        {id: "c1", title: "Числовой", kind: "numeric", operator: ">=", target: 10, unit: "шт"},
        {id: "c2", title: "Булев", kind: "boolean"},
      ],
      taskWeights: {t1: 0.4},
      contextProjects: [{id: "pr1", title: "Proj 1"}],
    };
    const rows = [{id: "t1", title: "Task 1", revision: "tr1"}];
    const doneCalls = [];
    const done = (msg, sec) => doneCalls.push({msg, sec});

    const criterion = criterionEditor(ui, {id: "kr1", revision: "r1", unit: "шт", target: 10, criteria: []}, done);
    const observation = observationEditor(ui, result, done);
    const threshold = thresholdEditor(ui, result, done);
    const weight = weightEditor(ui, result, rows, done);
    const readiness = readinessEditor(ui, rows, done, "kr1", "pl1");
    const relations = relationsEditor(ui, result, rows, {projects: [{id: "pr2", title: "Proj 2"}]}, done);
    doc.body.append(criterion, observation, threshold, weight, readiness, relations);

    // criterionEditor primary checkbox locks unit.readOnly
    const ce = openEditor(doc, criterion);
    const primaryChk = ce.querySelector('input[name="primary"]');
    primaryChk.checked = true;
    primaryChk.dispatch("change");
    assert.equal(ce.querySelector('input[name="unit"]').readOnly, true);
    assert.equal(ce.querySelector('input[name="unit"]').value, "шт");

    // observationEditor switching to boolean toggles verdict/value visibility
    discardEditor(doc);
    const oe = openEditor(doc, observation);
    const critSel = oe.querySelector('select[name="criterionId"]');
    critSel.value = "c2";
    critSel.dispatch("change");
    assert.equal(oe.querySelector('input[name="value"]').disabled, true);
    assert.equal(oe.querySelector('select[name="verdict"]').disabled, false);

    // readinessEditor withSource + partial counter throws validation error
    discardEditor(doc);
    const re = openEditor(doc, readiness);
    const withSource = re.querySelector('input[name="withSource"]');
    withSource.checked = true;
    withSource.dispatch("change");
    await new Promise(r => setTimeout(r, 20));
    re.querySelector('select').value = "t1";
    re.querySelector('input[name="value"]').value = "75";
    re.querySelector('input[name="date"]').value = "2026-12-01";
    re.querySelector('input[name="completedCount"]').value = "3";
    // Choose file + line in sourcePicker
    const picker = re.querySelector("fieldset.okr-proof-picker");
    const [fileSel, lineSel] = picker.querySelectorAll("select");
    fileSel.value = "0";
    fileSel.dispatch("change");
    await new Promise(r => setTimeout(r, 20));
    lineSel.value = "0";
    lineSel.dispatch("change");
    await re.trigger("submit");
    assert.ok(re.textAll().includes("Для счётчика укажите оба числа."));

    // Complete counter & submit successfully
    re.querySelector('input[name="totalCount"]').value = "4";
    await re.trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/okr/readiness" && Array.isArray(c.payload.count)));

    // sourcePicker direct standalone quote validation
    const spForm = doc.createElement("form");
    doc.body.append(spForm);
    const getSrc = sourcePicker(ui, spForm);
    assert.throws(() => getSrc(), /Выберите запись и точную строку/);

    // weightEditor clear checkbox + relationsEditor unlink hint
    const we = openEditor(doc, weight);
    const clr = we.querySelector('input[name="clear"]');
    clr.checked = true;
    clr.dispatch("change");
    assert.equal(we.querySelector('input[name="weight"]').disabled, true);

    discardEditor(doc);
    const rel = openEditor(doc, relations);
    const relAct = rel.querySelector('select[name="action"]');
    relAct.value = "unlink";
    relAct.dispatch("change");
    assert.ok(rel.querySelector(".gantt-context").textContent.includes("Снимаются связь"));
    const relRec = rel.querySelector('select[name="record"]');
    relRec.value = "t1";
    await rel.trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/okr/unlink" && c.payload.taskId === "t1"));

    // thresholdEditor submit
    await openEditor(doc, threshold).trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/okr/criterion-target"));
    assert.ok(doneCalls.length >= 2);
  } finally {
    if (editorDialogOpen()) discardEditor(doc);
    cleanup();
  }
});

test("OKR board and detail integrate draftShowMode, krKind filter, ordering, weights, criterion actions, and planEditor period/status", async t => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#okr?plan=pl-draft&draft=1"});
  t.after(() => {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  });
  const calls = [];
  const boardData = {
    plan: {id: "pl-draft", title: "Q2 2027", period: "2027-Q2", status: "draft", revision: "r1"},
    historical: false,
    root: "/vault",
    progress: {value: 40, hasEstimates: true},
    items: [{id: "t1", title: "Task 1", projectTitle: "Proj", weight: 100, readiness: {value: 40, kind: "estimate", date: "2027-01-01"}}],
    gaps: {unlinkedTaskIds: [], unavailableReadinessTaskIds: []},
    objectives: [{
      id: "o1", title: "Goal 1", directionTitle: "IT", weight: 100, revision: "r1",
      progress: {value: 40, readinessBasis: "workEstimate"},
      results: [
        {id: "kr1", title: "KR Metric", krKind: "monthly_metric", weight: 60, revision: "r1", taskIds: ["t1"],
          progress: {value: 40, hasEstimates: true, contributions: {t1: 40}}, criteria: []},
        {id: "kr1b", title: "KR Metric 2", krKind: "monthly_metric", weight: 20, revision: "r1", taskIds: [],
          progress: {value: 0, hasEstimates: false}, criteria: []},
        {id: "kr2", title: "KR Deadline", krKind: "deadline", weight: 20, revision: "r1", taskIds: [],
          progress: {value: 0, hasEstimates: false}, criteria: []},
      ],
    }],
  };
  const ui = makeUI(doc, {
    api: async (ep, opts) => {
      calls.push({ep, method: opts?.method || "GET", body: opts?.body});
      if (ep.startsWith("plan/okr-board")) return boardData;
      if (ep === "plan/okr-options") return {plans: [boardData.plan], directions: [{id: "d1", title: "IT"}], tasks: [{id: "t1", title: "Task 1"}], projects: []};
      if (ep.startsWith("plan/okr?")) {
        return {
          id: "kr1", title: "KR Metric", krKind: "monthly_metric", weight: 60, objectiveId: "o1", direction: "d1",
          path: "OKR/KR1.md", revision: "r1", taskIds: ["t1"],
          plan: boardData.plan,
          progress: {value: 40, hasEstimates: true, contributions: {t1: 40}},
          criteria: [{id: "c1", title: "SLA", shortLabel: "SLA", weight: 100, kind: "numeric", operator: ">=", target: 99, unit: "%",
            measurement: {value: 99.5, date: "2027-01-05"}, displayNote: "Ок"}],
        };
      }
      if (ep.startsWith("plans")) return {items: [boardData.plan], archived: []};
      if (ep.startsWith("plan/suggestions")) return {items: []};
      return {ok: true, revision: "r2"};
    },
    go: () => {},
  });

  const view = doc.createElement("div");
  doc.body.append(view);
  await openOKR(ui, view, null, id => "#plan/" + id, "pl-draft");

  const draftBtn = view.querySelector('.okr-period-head [data-control="draft-mode"]');
  assert.ok(draftBtn);
  assert.equal(draftBtn.getAttribute("aria-pressed"), "true");
  assert.ok(view.querySelector(".okr-directory-bar .kr-draft-badge"));
  // draftShowMode hides % progress in OKR board while retaining KR weights
  assert.ok(view.querySelector(".okr-weight"));
  assert.equal(view.querySelector(".okr-period-progress"), null);
  assert.ok(view.querySelector('select.gantt-okr-filter[data-control="kr-kind"]'));

  const moveDownBtn = view.querySelectorAll("button.okr-row-action").find(b => b.textContent === "↓");
  assert.ok(moveDownBtn);
  await moveDownBtn.click();
  assert.ok(calls.some(c => c.ep.includes("plan/okr/order")));

  // Filter empty state offers reset
  const kindSel = view.querySelector('select.gantt-okr-filter[data-control="kr-kind"]');
  kindSel.value = "quarterly_metric";
  kindSel.dispatch("change");
  assert.ok(view.querySelector(".delivery-empty-filter"));

  // planEditor defaults to draft for future period
  const peBtn = planEditor(ui, () => {});
  doc.body.append(peBtn);
  peBtn.click();
  const pForm = doc.body.querySelector("dialog.editor-dialog form.okr-form");
  const periodInput = pForm.querySelector('input[name="period"]');
  const statusSelect = pForm.querySelector('select[name="status"]');
  assert.ok(periodInput);
  assert.ok(statusSelect);
  periodInput.value = "2099-Q1";
  periodInput.dispatch("input");
  assert.equal(statusSelect.value, "draft");
  leaveEditor(() => {});

  // Card page in draftShowMode hides % and keeps ?draft=1 on Back link
  view.replaceChildren();
  await openOKR(ui, view, "kr1", id => "#plan/" + id, "pl-draft");
  const backLink = view.querySelector("a.back-link");
  assert.ok(backLink);
  assert.match(backLink.href, /draft=1/);
  assert.match(view.textAll(), /Веса инициатив/);
  assert.match(view.textAll(), /SLA/);
});
