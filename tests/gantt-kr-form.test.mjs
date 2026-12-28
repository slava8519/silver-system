import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {krFormTrigger, openKrForm} from "../second_brain/web/gantt/gantt-kr-form.js";
import {
  criterionRowActions,
  openCriterionDeleteModal,
  openCriterionRenameModal,
  openCriterionResolveModal,
  openCriterionShortLabelModal,
  openCriterionWeightModal,
} from "../second_brain/web/gantt/gantt-okr-criterion-actions.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("openKrForm creates deadline KR without boolean Criterion and monthly_metric KR with criteria + monthlyTargets", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const ui = makeUI(doc, {api: async (endpoint, payload) => { calls.push({endpoint, payload}); return {id: "kr-new", ...payload}; }});
    const plan = {id: "p1", title: "OKR Q1 2027", period: "2027-Q1", revision: "pr1"};
    const objectives = [{id: "o1", title: "Цель 1"}];
    const tasks = [{id: "t1", title: "Задача 1", projectTitle: "Платформа"}];
    const projects = [{id: "proj1", title: "Платформа"}];

    const trigger = krFormTrigger(ui, {plan, objectives, tasks, projects, done: () => {}});
    doc.body.append(trigger);
    trigger.click();
    assert.equal(editorDialogOpen(), true);
    const form = doc.body.querySelector("form.okr-form");

    // Default deadline mode keeps criteria inside collapsed <details> and creates 0 criteria
    assert.ok(form.querySelector("details.kr-form-extra"));
    form.querySelector('input[name="title"]').value = "Запуск сервиса";
    form.querySelector('input[name="weight"]').value = "25";
    form.querySelector('select[name="contextProjectId"]').value = "proj1";
    form.querySelector('input[name="dueMonth"]').disabled || (form.querySelector('input[name="due"]').value = "2027-02-15");
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), false);
    const deadlineCall = calls.find(c => c.endpoint === "plan/okr/create");
    assert.equal(deadlineCall.payload.krKind, "deadline");
    assert.equal(deadlineCall.payload.weight, "0.25");
    assert.equal(deadlineCall.payload.contextProjectId, "proj1");
    assert.equal(deadlineCall.payload.criteria, undefined);

    // Monthly metric KR creates criteria with monthlyTargets 3-month grid
    openKrForm(ui, {plan, objectives, tasks, projects, objectiveId: "o1"});
    const mForm = doc.body.querySelector("form.okr-form");
    mForm.querySelector('input[name="title"]').value = "Регулярные прогоны";
    const kindSel = mForm.querySelector('select[name="krKind"]');
    kindSel.value = "monthly_metric";
    kindSel.dispatch("change");
    assert.equal(mForm.querySelectorAll(".kr-criterion-card").length, 1);
    const card = mForm.querySelector(".kr-criterion-card");
    const inputs = card.querySelectorAll("input");
    inputs[0].value = "Валидные прогоны"; // title
    inputs[1].value = "Прогоны"; // shortLabel
    inputs[2].value = "прогонов"; // unit
    inputs[3].value = "4"; // target
    // monthlyTargets inputs (2027-01, 2027-02, 2027-03)
    const mtInputs = card.querySelectorAll(".kr-monthly-targets-grid input");
    assert.equal(mtInputs.length, 3);
    mtInputs[0].value = "3";
    await mForm.trigger("submit");
    assert.equal(editorDialogOpen(), false);
    const monthlyCall = calls.at(-1);
    assert.equal(monthlyCall.payload.krKind, "monthly_metric");
    assert.equal(monthlyCall.payload.criteria[0].period, "month");
    assert.equal(monthlyCall.payload.criteria[0].mode, "every");
    assert.equal(monthlyCall.payload.criteria[0].baseline, undefined);
    assert.deepEqual(monthlyCall.payload.criteria[0].monthlyTargets, {"2027-01": "3"});
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("openKrForm switches krKind non-destructively from deadline to monthly_metric with clearDeadline and reason", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const ui = makeUI(doc, {api: async (endpoint, payload) => { calls.push({endpoint, payload}); return {ok: true}; }});
    const plan = {id: "p1", title: "OKR Q1 2027", period: "2027-Q1", revision: "pr1"};
    const result = {
      id: "kr17",
      title: "КР 1.7",
      objectiveId: "o1",
      revision: "r1",
      weight: "0.4",
      outcome: {mode: "deadline", dueMonth: "2027-03"},
      criteria: [{id: "c1", title: "Прогоны", kind: "numeric", period: "month", mode: "every", target: "4", unit: "прогонов"}],
    };
    openKrForm(ui, {plan, objectives: [{id: "o1", title: "Цель 1"}], result});
    const form = doc.body.querySelector("form.okr-form");
    const kindSel = form.querySelector('select[name="krKind"]');
    kindSel.value = "monthly_metric";
    kindSel.dispatch("change");
    assert.equal(form.querySelector('input[name="reason"]').required, true);
    form.querySelector('input[name="reason"]').value = "Уточнён тип регулярной метрики";
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), false);
    const outCall = calls.find(c => c.endpoint === "plan/outcome");
    assert.equal(outCall.payload.mode, "monthly_metric");
    assert.equal(outCall.payload.clearDeadline, true);
    assert.equal(outCall.payload.ownerConfirmed, true);
    assert.equal(outCall.payload.reason, "Уточнён тип регулярной метрики");

    // Existing deadline KR without unit defaults new criterion primary to false
    openKrForm(ui, {
      plan,
      objectives: [{id: "o1", title: "Цель 1"}],
      result: {id: "kr2", title: "КР 2", objectiveId: "o1", revision: "r2", outcome: {mode: "deadline", dueMonth: "2027-02"}, criteria: []},
    });
    const form2 = doc.body.querySelector("form.okr-form");
    const kindSel2 = form2.querySelector('select[name="krKind"]');
    kindSel2.value = "quarterly_metric";
    kindSel2.dispatch("change");
    const critCard = form2.querySelector(".kr-criterion-card");
    assert.equal(critCard.querySelector('input[name="primary"]').checked, false);
    const critInputs = critCard.querySelectorAll("input");
    critInputs[0].value = "Покрытие тестами";
    critInputs[2].value = "%";
    critInputs[3].value = "60";
    form2.querySelector('input[name="reason"]').value = "Перевод в квартальную метрику";
    await form2.trigger("submit");
    assert.equal(editorDialogOpen(), false);
    const critCall = calls.find(c => c.endpoint === "plan/okr/criterion");
    assert.equal(critCall.payload.primary, false);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("gantt-okr-criterion-actions handles weight, shortLabel, rename, resolve, and two-step delete", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const ui = makeUI(doc, {
      api: async (endpoint, payload) => {
        calls.push({endpoint, payload});
        if (endpoint === "plan/okr/criterion-delete" && payload.preview) {
          return {token: "del-tok-1", primaryCleared: false};
        }
        return {ok: true};
      },
    });
    const plan = {id: "p1", revision: "pr1"};
    const result = {id: "kr1", revision: "r1"};
    const criterion = {id: "c1", title: "Прогоны", shortLabel: "Прогоны", weight: "0.5", ownerKey: "result/kr1", points: []};

    const bar = criterionRowActions(ui, {plan, result, criterion, done: () => {}});
    assert.equal(bar.querySelectorAll("button").length, 5);

    openCriterionWeightModal(ui, result, criterion, () => {});
    doc.body.querySelector('input[name="weight"]').value = "0.7";
    await doc.body.querySelector("form.dialog-form").trigger("submit");
    assert.equal(calls.at(-1).endpoint, "plan/okr/criterion-weight");
    assert.equal(calls.at(-1).payload.weight, "0.7");

    openCriterionShortLabelModal(ui, plan, result, criterion, () => {});
    doc.body.querySelector('input[name="shortLabel"]').value = "Тесты";
    await doc.body.querySelector("form.dialog-form").trigger("submit");
    assert.equal(calls.at(-1).endpoint, "plan/metric");
    assert.equal(calls.at(-1).payload.shortLabel, "Тесты");

    openCriterionRenameModal(ui, result, criterion, () => {});
    doc.body.querySelector('input[name="title"]').value = "Валидные прогоны";
    await doc.body.querySelector("form.dialog-form").trigger("submit");
    assert.equal(calls.at(-1).endpoint, "plan/okr/criterion-rename");
    assert.equal(calls.at(-1).payload.title, "Валидные прогоны");

    openCriterionResolveModal(ui, result, criterion, () => {});
    doc.body.querySelector('input[name="date"]').value = "2027-01-31";
    await doc.body.querySelector("form.dialog-form").trigger("submit");
    assert.equal(calls.at(-1).endpoint, "plan/okr/criterion-resolve");
    assert.equal(calls.at(-1).payload.resolution, "accepted_by_stakeholder");

    openCriterionDeleteModal(ui, result, criterion, () => {});
    const delForm = doc.body.querySelector("form.dialog-form");
    await delForm.trigger("submit");
    assert.equal(editorDialogOpen(), true);
    assert.equal(calls.at(-1).payload.preview, true);
    await delForm.trigger("submit");
    assert.equal(editorDialogOpen(), false);
    assert.equal(calls.at(-1).payload.token, "del-tok-1");
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("openKrForm switching back to deadline clears untouched auto-added criterion cards", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const ui = makeUI(doc, {api: async (endpoint, payload) => { calls.push({endpoint, payload}); return {id: "kr-dl", ...payload}; }});
    const plan = {id: "p1", title: "OKR Q1 2027", period: "2027-Q1", revision: "pr1"};
    openKrForm(ui, {plan, objectives: [{id: "o1", title: "Цель 1"}], tasks: [], projects: []});
    const form = doc.body.querySelector("form.okr-form");
    const kindSel = form.querySelector('select[name="krKind"]');

    // Switch deadline -> monthly_metric (auto-adds empty card) -> back to deadline
    kindSel.value = "monthly_metric";
    kindSel.dispatch("change");
    assert.equal(form.querySelectorAll(".kr-criterion-card").length, 1);

    kindSel.value = "deadline";
    kindSel.dispatch("change");
    assert.equal(form.querySelectorAll(".kr-criterion-card").length, 0);

    form.querySelector('input[name="title"]').value = "Проектный КР после переключения";
    form.querySelector('input[name="due"]').value = "2027-03-01";
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), false);
    const created = calls.find(c => c.endpoint === "plan/okr/create");
    assert.equal(created.payload.krKind, "deadline");
    assert.equal(created.payload.criteria, undefined);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("criterionRowActions stays available in draftShowMode and preserves owner/points from metricBindings", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const ui = makeUI(doc, {api: async (endpoint, payload) => { calls.push({endpoint, payload}); return {ok: true}; }});
    const plan = {
      id: "p1",
      revision: "pr1",
      metricBindings: [
        {resultId: "kr1", criterionId: "primary", owner: "objective", points: [{taskId: "t1", target: "90"}]},
        {resultId: "kr1", criterionId: "c2", owner: "result", points: [{taskId: "t2", target: null}]},
      ],
    };
    const result = {id: "kr1", revision: "r1"};
    const cPrimary = {id: "c1", title: "Основная", primary: true, shortLabel: "SLA"};
    const cSecondary = {id: "c2", title: "Вторая", primary: false};

    assert.equal(criterionRowActions(ui, {plan, result, criterion: cPrimary, done: () => {}, historical: true}), null);
    const draftBar = criterionRowActions(ui, {plan, result, criterion: cPrimary, done: () => {}, draftShowMode: true});
    assert.equal(draftBar.querySelectorAll("button").length, 4);

    openCriterionShortLabelModal(ui, plan, result, cPrimary, () => {});
    doc.body.querySelector('input[name="shortLabel"]').value = "SLA Q1";
    await doc.body.querySelector("form.dialog-form").trigger("submit");
    assert.deepEqual(calls.at(-1).payload, {
      id: "p1",
      resultId: "kr1",
      criterionId: "c1",
      owner: "objective",
      points: [{taskId: "t1", target: "90"}],
      shortLabel: "SLA Q1",
      revision: "pr1",
    });

    openCriterionShortLabelModal(ui, plan, result, cSecondary, () => {});
    doc.body.querySelector('input[name="shortLabel"]').value = "Покрытие";
    await doc.body.querySelector("form.dialog-form").trigger("submit");
    assert.deepEqual(calls.at(-1).payload, {
      id: "p1",
      resultId: "kr1",
      criterionId: "c2",
      owner: "result",
      points: [{taskId: "t2", target: null}],
      shortLabel: "Покрытие",
      revision: "pr1",
    });
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});
