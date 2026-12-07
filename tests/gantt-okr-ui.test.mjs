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
            id: "o1", title: "Goal 1", directionTitle: "IT", progress: {value: 50},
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
          unit: "%", target: 80, taskIds: ["t1"], criteria: [{id: "c1", title: "Speed", kind: "numeric", operator: ">=", target: 80, unit: "%", primary: true}],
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

    // Toggle expanded initiatives panel in board
    const expandBtn = view.querySelector("button.okr-expand");
    expandBtn.click();
    assert.ok(view.querySelector("tr.okr-expanded-row"));
    assert.equal(view.querySelector("th.okr-goal").rowSpan, 2);

    // Card page
    view.replaceChildren();
    await openOKR(ui, view, "kr1", id => "#plan/" + id, "pl1");
    assert.ok(view.querySelector("table.okr-criteria-table"));
    assert.ok(view.querySelector("table.okr-initiative-table"));
  } finally {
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
    const ui = makeUI(doc, {api, go: h => navigated.push(h)});

    // planEditor lazy build + 409 conflict + cancel
    const pe = planEditor(ui, () => {});
    doc.body.append(pe);
    assert.equal(pe.querySelector("form"), null);
    pe.open = true;
    pe.dispatch("toggle");
    const peForm = pe.querySelector("form");
    peForm.querySelector('input[name="title"]').value = "План 2027";
    await peForm.trigger("submit");
    assert.ok(peForm.textAll().includes("Перечитать данные"));
    peForm.querySelector("button.button-secondary").click();
    assert.equal(pe.open, false);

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

    for (const box of [oe, re, le, ae]) {
      box.open = true;
      box.dispatch("toggle");
    }
    assert.ok(aeEmpty.textAll().includes("создайте цель"));
    re.querySelector('input[type="search"]').value = "Задача 15";
    re.querySelector('input[type="search"]').dispatch("input");
    assert.equal(re.querySelectorAll("input.okr-choice, .okr-choice input").length, 1);

    // linkEditor throws if no task selected
    await le.querySelector("form").trigger("submit");
    assert.ok(le.textAll().includes("Выберите задачу"));

    // assignmentEditor navigates on assign
    ae.querySelector("select").value = "o1";
    await ae.querySelector("form").trigger("submit");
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

    const ce = criterionEditor(ui, {id: "kr1", revision: "r1", unit: "шт", target: 10, criteria: []}, done);
    const oe = observationEditor(ui, result, done);
    const te = thresholdEditor(ui, result, done);
    const we = weightEditor(ui, result, rows, done);
    const re = readinessEditor(ui, rows, done, "kr1", "pl1");
    const rel = relationsEditor(ui, result, rows, {projects: [{id: "pr2", title: "Proj 2"}]}, done);
    doc.body.append(ce, oe, te, we, re, rel);

    for (const ed of [ce, oe, te, we, re, rel]) {
      ed.open = true;
      ed.dispatch("toggle");
    }
    await new Promise(r => setTimeout(r, 20));

    // criterionEditor primary checkbox locks unit.readOnly
    const primaryChk = ce.querySelector('input[name="primary"]');
    primaryChk.checked = true;
    primaryChk.dispatch("change");
    assert.equal(ce.querySelector('input[name="unit"]').readOnly, true);
    assert.equal(ce.querySelector('input[name="unit"]').value, "шт");

    // observationEditor switching to boolean toggles verdict/value visibility
    const critSel = oe.querySelector('select[name="criterionId"]');
    critSel.value = "c2";
    critSel.dispatch("change");
    assert.equal(oe.querySelector('input[name="value"]').disabled, true);
    assert.equal(oe.querySelector('select[name="verdict"]').disabled, false);

    // readinessEditor withSource + partial counter throws validation error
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
    await re.querySelector("form").trigger("submit");
    assert.ok(re.textAll().includes("Для счётчика укажите оба числа."));

    // Complete counter & submit successfully
    re.querySelector('input[name="totalCount"]').value = "4";
    await re.querySelector("form").trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/okr/readiness" && Array.isArray(c.payload.count)));

    // sourcePicker direct standalone quote validation
    const spForm = doc.createElement("form");
    doc.body.append(spForm);
    const getSrc = sourcePicker(ui, spForm);
    assert.throws(() => getSrc(), /Выберите запись и точную строку/);

    // weightEditor clear checkbox + relationsEditor unlink hint
    const clr = we.querySelector('input[name="clear"]');
    clr.checked = true;
    clr.dispatch("change");
    assert.equal(we.querySelector('input[name="weight"]').disabled, true);

    const relAct = rel.querySelector('select[name="action"]');
    relAct.value = "unlink";
    relAct.dispatch("change");
    assert.ok(rel.querySelector(".gantt-context").textContent.includes("Снимаются связь"));
    const relRec = rel.querySelector('select[name="record"]');
    relRec.value = "t1";
    await rel.querySelector("form").trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/okr/unlink" && c.payload.taskId === "t1"));

    // thresholdEditor submit
    await te.querySelector("form").trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/okr/criterion-target"));
    assert.ok(doneCalls.length >= 2);
  } finally {
    cleanup();
  }
});
