import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {dependencySection, newWorkForm, scenarioForm} from "../second_brain/web/gantt/gantt-dependencies.js";
import {
  appendGroupFacts,
  appendParticipationScope,
  appendTaskFacts,
  evidence,
  evidenceLink,
} from "../second_brain/web/gantt/gantt-detail-facts.js";
import {
  dateForm,
  displayError,
  openInspectorForm,
  readinessForm,
  textForm,
} from "../second_brain/web/gantt/gantt-detail-forms.js";
import {rowInspector} from "../second_brain/web/gantt/gantt-detail-panel.js";
import {authorText, byline, inspectorText, readinessText} from "../second_brain/web/gantt/gantt-detail-text.js";
import {planScopeButton, planScopeLabel} from "../second_brain/web/gantt/gantt-scope.js";
import {workEvents} from "../second_brain/web/gantt/gantt-work-events.js";
import {snapshotInspector} from "../second_brain/web/gantt/gantt-snapshot.js";
import {cyclePreview} from "../second_brain/web/gantt/gantt-cycle.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("OKR panels distinguish zero from missing progress and keep the selected tab on a snapshot", t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const ui = makeUI(doc);
  const plan = {id: "p", objectives: [{id: "o", results: [{id: "r", taskIds: []}]}]};
  for (const [kind, label, id, title, value, caption] of [
    ["objective", "Цель", "o", "Objective 1 · Сократить время", 0, "Готовность 0%"],
    ["key_result", "КР", "r", "Ключевой результат 1.1 · Проверка", null, "Готовность не указана"],
  ]) {
    const group = {kind, label, id, rows: [], progress: {value}};
    const task = {id, title, path: "Plans/Period.md", latest: [], latestTotal: 0};
    const settings = {group, task, plan, root: "/vault", addInitiative: () => {}};
    const live = rowInspector(ui, settings).element;
    assert.equal(live.querySelector("h2").textContent, title);
    assert.equal(live.querySelector(".gantt-member-status").textContent, caption);
    assert.equal(live.dataset.pane, "work");
    assert.equal(live.querySelector(".gantt-identity-body .gantt-context").textContent, "В составе нет отдельных работ.");
    assert.ok(live.querySelector(".gantt-edit-outcome"));
    assert.equal(Boolean(live.querySelector(".gantt-add-initiative")), kind === "key_result");
    const frozen = rowInspector(ui, {...settings, pane: "history", task: {...task, readOnly: true}}).element;
    assert.equal(frozen.dataset.pane, "history");
    assert.equal(frozen.querySelector("h2").textContent, title + " · снимок плана");
    assert.equal(frozen.querySelector(".gantt-member-status").textContent, caption);
    assert.ok(frozen.querySelector(".gantt-initiative-more a").href.startsWith("obsidian://"));
    for (const selector of [".gantt-edit-outcome", ".gantt-add-initiative", ".gantt-brief button", ".gantt-history button"]) {
      assert.equal(frozen.querySelector(selector), null);
    }
  }
});

test("gantt-detail-text and gantt-detail-facts format prose, semicolons, evidence links, and task/group facts", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/pl1"});
  try {
    const ui = makeUI(doc, {
      api: async endpoint => {
        if (endpoint.startsWith("plan/task-location")) return {plans: [{id: "pl1", title: "План Q4"}]};
        return {};
      },
    });
    assert.equal(authorText({acceptedByOwner: true}), "ИИ · принято владельцем");
    assert.equal(authorText({author: "ai"}), "ИИ");
    assert.equal(authorText({manual: true}), "Вручную");
    assert.ok(byline({author: "manual", updated: "2026-12-01T10:00:00Z"}).length > 8);
    assert.equal(readinessText(null), "Не указана");
    assert.ok(readinessText({value: 75, kind: "fact", actor: "ai", ownerConfirmed: true, date: "2026-12-01"}).includes("75%"));

    // inspectorText splits named brief blocks and plain semicolons while keeping inline code/links intact
    const prose = inspectorText(ui, "gantt-summary-text", "Сделано: [ссылка](https://example.com/?a=1;b=2); ещё пункт", "Projects/P.md", (n, h) => ui.link(n, h));
    assert.ok(prose.querySelector("dl.gantt-reading-fields"));
    assert.equal(prose.querySelectorAll("ul.gantt-reading-items > li").length, 2);

    // evidenceLink checks valid Originals hash vs same-origin /source/ vs cross-origin rejected
    const hash = "a".repeat(64);
    assert.equal(evidenceLink(ui, "/v", {path: `Sources/Originals/${hash}.md`, id: hash, line: 5}).href, `/original/${hash}?start=5`);
    assert.equal(evidenceLink(ui, "/v", {path: "Notes/A.md", href: "http://evil.example/source/1"}), null);
    assert.ok(evidenceLink(ui, "/v", {path: "Notes/A.md", href: "/source/1"}));
    assert.ok(evidence(ui, "/v", {sources: [{path: "Notes/A.md", line: 2, quote: "цитата", unavailable: true}]}).textAll().includes("недоступна"));
    assert.ok(evidence(ui, "/v", {sources: [{unavailable: true}]}).textAll().includes("недоступна"));
    assert.equal(evidenceLink(ui, "/v", {}), null);

    // appendGroupFacts + lazy members toggle
    let selectedMember = null;
    const gFacts = doc.createElement("div");
    appendGroupFacts(ui, gFacts, {
      group: {id: "kr1", kind: "key_result", label: "КР", progress: {value: 40, hasEstimates: true}, rows: [{id: "t1", title: "Задача 1"}]},
      readOnly: false,
      cardActions: doc.createElement("div"),
      settings: {plan: {id: "pl1"}, selectMember: id => { selectedMember = id; }},
    });
    const membersDetails = gFacts.querySelector("details.gantt-members");
    membersDetails.open = true;
    membersDetails.dispatch("toggle");
    membersDetails.querySelector("button").click();
    assert.equal(selectedMember, "t1");

    // appendTaskFacts + resolution + task-location toggle
    const tFacts = doc.createElement("div");
    doc.body.append(tFacts);
    appendTaskFacts(ui, tFacts, {
      task: {
        id: "t1", path: "Tasks/T1.md", due: "2026-12-10", forecast: "2026-12-12", baseline: "2026-12-08",
        resolution: {status: "accepted_by_stakeholder", reason: "Принято"},
        readiness: {value: 100, kind: "fact", actor: "manual", date: "2026-12-09"},
      },
      root: "/v", readOnly: false, milestone: false, cardActions: doc.createElement("div"),
      settings: {plan: {scope: "project"}, urlFor: (p, t) => `#plan/${p}?task=${t}`},
      prose: (t, c) => ui.node("p", c, t),
      onEditReadiness: () => {}, onEditDates: () => {}, onOpenScenario: () => {},
    });
    assert.ok(tFacts.textAll().includes("Принято заказчиком"));
    assert.ok(!tFacts.textAll().includes("Что если…"));
    assert.ok(tFacts.textAll().includes("Позже на 2 дн."));
    const planLoc = tFacts.querySelector("details.gantt-members");
    planLoc.open = true;
    await planLoc.trigger("toggle");
    assert.ok(planLoc.textAll().includes("План Q4"));

    // appendParticipationScope
    const scHost = doc.createElement("div");
    appendParticipationScope(ui, scHost, {exclusion: {reason: "Вне скоупа"}, scopeButton: ui.button("Вернуть")});
    assert.ok(scHost.querySelector(".gantt-scope-label").textContent.includes("Вне скоупа"));
  } finally {
    cleanup();
  }
});

test("gantt-dependencies handles newWorkForm, dependencySection search/add/remove, and scenarioForm preview/apply", async () => {
  const {doc, cleanup} = installDOM({trackTimers: true});
  try {
    const calls = [];
    const api = async (endpoint, payload) => {
      calls.push({endpoint, payload});
      if (endpoint.startsWith("plan/tasks")) return {items: [{id: "t2", title: "Предшественник", path: "T2.md"}], total: 1};
      if (endpoint === "plan/scenario/preview") {
        return {
          changed: 1, revision: "sr-1",
          rows: [{title: "T2", status: "changed", before: "2026-12-05", after: "2026-12-12", due: "2026-12-10", slackDays: -2, plans: [{title: "Q4"}], path: "T2.md"}],
        };
      }
      return {id: "new-w"};
    };
    const ui = makeUI(doc, {api});

    // newWorkForm project scope
    const trigger = ui.button("Add");
    doc.body.append(trigger);
    let finished = null;
    newWorkForm(ui, {id: "pr1", scope: "project", title: "Проект", items: []}, trigger, item => { finished = item; });
    assert.equal(editorDialogOpen(), true);
    assert.ok(doc.body.querySelector("dialog.editor-dialog").classList.contains("editor-dialog--compact"));
    const nwForm = doc.body.querySelector(".editor-dialog form.dialog-form");
    nwForm.querySelector('input[name="taskTitle"]').value = "Новая задача";
    await nwForm.trigger("submit");
    assert.equal(finished.id, "new-w");
    assert.equal(editorDialogOpen(), false);

    // dependencySection + add + debounced search + submit
    const dialogState = {dialog: null};
    const dep = dependencySection(ui, {
      task: {
        id: "t1", title: "T1",
        relations: {revision: "rel-1", predecessors: [{id: "t0", title: "Init", path: "T0.md", linkPath: "T1.md", linkLine: 4}], successors: []},
      },
      plan: {items: [{id: "t0", title: "Init", path: "T0.md"}, {id: "t1", title: "T1"}]},
      openForm: title => {
        const f = openInspectorForm(ui, title);
        dialogState.dialog = {close: () => f.remove(), requestClose: () => f.remove()};
        doc.body.append(f);
        return f;
      },
      actions: (form, label) => {
        const s = ui.node("button", "button", label); s.type = "submit";
        const fb = ui.node("div"); form.append(s, fb);
        return {submit: s, feedback: fb};
      },
      refresh: async () => {},
      markdownLink: (n, p) => ui.link(n, p),
      selectRelated: () => {},
    });
    doc.body.append(dep);
    dep.querySelector("button.gantt-action").click();
    const depForm = doc.body.querySelector("form.gantt-form");
    const q = depForm.querySelector('input[name="taskSearch"]');
    q.value = "Пред";
    q.dispatch("input");
    await new Promise(r => setTimeout(r, 210));
    depForm.querySelector('select[name="predecessor"]').value = "t2";
    await depForm.trigger("submit");
    assert.deepEqual(calls.find(c => c.endpoint === "plan/dependency").payload,
      {id: "t1", predecessor: "t2", action: "add", revision: "rel-1"});

    // scenarioForm 2-step preview -> apply
    const scForm = openInspectorForm(ui, "Сценарий");
    doc.body.append(scForm);
    scenarioForm(ui, {
      task: {id: "t1", forecast: "2026-12-05"},
      form: scForm,
      actions: (form, label) => {
        const s = ui.node("button", "button", label); s.type = "submit";
        const fb = ui.node("div"); form.append(s, fb);
        return {submit: s, feedback: fb};
      },
      trigger,
      markdownLink: (n, p) => ui.link(n, p),
      refresh: async () => {},
    });
    scForm.querySelector('input[name="scenarioForecast"]').value = "2026-12-12";
    await scForm.trigger("submit");
    assert.ok(scForm.textAll().includes("Сдвиг прогноза"));
    await scForm.trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/scenario/apply" && c.payload.revision === "sr-1"));
  } finally {
    if (editorDialogOpen()) {
      leaveEditor(() => {});
      doc.querySelector("dialog.editor-discard button.button-secondary")?.click();
    }
    cleanup();
  }
});

test("gantt-detail-forms and rowInspector handle readinessForm, textForm source validation, dateForm 2-step, and history paging", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const api = async (endpoint, payload) => {
      calls.push({endpoint, payload});
      if (endpoint === "plan/due/preview") return {changed: true, revision: "dr-1", before: "2026-12-10", after: "2026-12-15", plans: [{title: "Q4"}]};
      if (endpoint === "plan/okr/readiness") return {readiness: {value: 90, kind: "fact", date: "2026-12-20"}};
      if (endpoint === "plan/events?id=t1&offset=1") return {revision: "rev-1", items: [{date: "2026-11-29", text: "Старое событие", sources: []}], truncated: false};
      return {ok: true};
    };
    const ui = makeUI(doc, {api});
    const refreshed = [];
    const panel = rowInspector(ui, {
      task: {
        id: "t1", title: "Задача 1", path: "Tasks/T1.md", revision: "rev-1",
        due: "2026-12-10",
        brief: {text: "Кратко", author: "manual", sources: []},
        latest: [{id: "e1", date: "2026-12-01", text: "риск · Задержка", sources: []}],
        latestTotal: 2,
        relations: {predecessors: [], successors: []},
      },
      row: {id: "t1", directionTitle: "ИТ"},
      root: "/vault",
      plan: {id: "pl1", scope: "plan", title: "Q4", items: []},
      deselect: () => {},
      refresh: async msg => { refreshed.push(msg); },
    });
    doc.body.append(panel.element);

    // History pagination loads more events
    const moreBtn = panel.element.querySelector(".gantt-history button.gantt-action:not(.gantt-pane-heading *)");
    await panel.element.querySelectorAll(".gantt-history > button.gantt-action")[0].trigger("click");
    assert.equal(panel.element.querySelectorAll(".gantt-history .gantt-event").length, 2);

    // Pane tabs switch active data-pane
    const tabs = panel.element.querySelectorAll(".gantt-inspector-tab");
    tabs[0].click();
    assert.equal(panel.element.getAttribute("data-pane"), "work");

    // readinessForm historical date notice
    panel.readinessForm(tabs[0]);
    assert.ok(doc.body.querySelector("dialog.editor-dialog").classList.contains("editor-dialog--compact"));
    const rForm = doc.body.querySelector(".editor-dialog form.dialog-form");
    rForm.querySelector('input[name="value"]').value = "80";
    rForm.querySelector('input[name="date"]').value = "2026-12-01";
    await rForm.trigger("submit");
    assert.ok(refreshed.at(-1).includes("внесена в историю"));

    // dateForm 2-step due preview -> apply
    panel.dateForm({field: "due", value: "2026-12-15"});
    const dForm = doc.body.querySelector(".editor-dialog form");
    await dForm.trigger("submit");
    assert.ok(dForm.textAll().includes("2026"));
    await dForm.trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/due/apply" && c.payload.revision === "dr-1"));

    // textForm validates sources line number and displayError shows 409 conflict
    const ctx = {
      ui, task: {id: "t1", title: "T1", revision: "r1"},
      journal: {
        current: async () => ({readiness: {value: 50}, brief: {text: "Текущая"}, latest: []}),
        edit: async () => { const e = new Error("Conflict"); e.status = 409; throw e; },
      },
      prose: (t, c) => ui.node("p", c, t),
      settings: {refresh: async () => {}},
      session: {dialog: null},
    };
    textForm(ctx, "brief", null, tabs[0]);
    assert.equal(doc.body.querySelector("dialog.editor-dialog").classList.contains("editor-dialog--compact"), false);
    const tForm = doc.body.querySelector(".editor-dialog form");
    tForm.querySelector('textarea[name="sources"]').value = "Notes/A.md:0";
    await tForm.trigger("submit");
    assert.ok(tForm.textAll().includes("Укажите путь и номер строки"));
    tForm.querySelector('textarea[name="sources"]').value = "Notes/A.md:3";
    await tForm.trigger("submit");
    assert.ok(tForm.querySelector("details.gantt-conflict"));
    await displayError(ctx, new Error("Plain"), doc.createElement("div"));
  } finally {
    if (editorDialogOpen()) {
      leaveEditor(() => {});
      doc.querySelector("dialog.editor-discard button.button-secondary")?.click();
    }
    cleanup();
  }
});

test("planScopeButton, workEvents, snapshotInspector, and cyclePreview handle scope, lazy events, snapshot, and cycle close", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const api = async (endpoint, payload) => {
      calls.push({endpoint, payload});
      if (endpoint === "plan/scope" && payload.preview) return {changed:true, token:"scope-1", before:"10", after:"20"};
      if (endpoint.startsWith("plan/task-location")) return {path: "Tasks/T1.md", plans: [{id: "pl2", title: "Q1"}]};
      if (endpoint === "plan/close/preview") return {status: "open", revision: "cr-1", okrCounts: {objectives: 1, results: 2}, items: [{id: "t1", title: "T1", path: "T1.md", due: "2026-12-10"}]};
      return {ok: true};
    };
    const ui = makeUI(doc, {api});

    assert.equal(planScopeLabel({reason: "Перенос"}), "Вне расчёта · Перенос");
    assert.equal(planScopeButton(ui, {plan: {scope: "project", revision: "r1"}, kind: "task", id: "t1"}), null);
    const scopeBtn = planScopeButton(ui, {
      plan: {id: "pl1", title: "Q4", revision: "r1", exclusions: []},
      kind: "objective", id: "o1", title: "Goal 1", refresh: async () => {},
    });
    doc.body.append(scopeBtn);
    scopeBtn.click();
    assert.ok(doc.body.querySelector("dialog.editor-dialog").classList.contains("editor-dialog--compact"));
    const scForm = doc.body.querySelector(".editor-dialog form.dialog-form");
    scForm.querySelector('input[name="reason"]').value = "Отложено";
    await scForm.trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/scope" && c.payload.preview && c.payload.reason === "Отложено"));
    assert.match(scForm.textAll(), /10% → 20%/);
    await scForm.trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/scope" && c.payload.token === "scope-1"));

    // workEvents lazy load + error retry
    let failEv = true;
    const we = workEvents(ui, {
      open: false,
      load: async () => {
        if (failEv) { failEv = false; throw new Error("Events down"); }
        return {total: 1, truncated: false, items: [{date: "2026-12-01", taskId: "t1", taskTitle: "T1", taskPath: "T1.md", text: "Готово", sources: []}]};
      },
      selectMember: () => {},
      evidence: () => ui.node("div"),
      markdownLink: (n, p) => ui.link(n, p),
      authorText: () => "Вручную",
    });
    doc.body.append(we);
    we.open = true;
    await we.trigger("toggle");
    assert.ok(we.textAll().includes("Events down"));
    await we.querySelector("button.gantt-action").trigger("click");
    assert.equal(we.querySelectorAll("article.gantt-event").length, 1);

    // snapshotInspector + lazy task-location toggle
    const snap = snapshotInspector(ui, {
      plan: {id: "pl0", path: "Plans/Old.md"},
      row: {id: "t1", title: "T1", kind: "milestone", due: "2026-10-01", snapshotLine: 12, readiness: {value: 100, kind: "fact", date: "2026-10-01"}},
      root: "/v", urlFor: (p, t) => `#plan/${p}?task=${t}`, deselect: () => {},
    });
    doc.body.append(snap);
    const cur = snap.querySelector("details.cycle-current");
    cur.open = true;
    await cur.trigger("toggle");
    assert.ok(cur.textAll().includes("Q1"));

    // cyclePreview preview -> apply
    let closedCount = 0;
    const trig = ui.button("Close");
    doc.body.append(trig);
    cyclePreview(ui, {id: "pl1", title: "Q4"}, "/v", trig, () => { closedCount += 1; });
    await new Promise(r => setTimeout(r, 20));
    assert.equal(doc.body.querySelector("dialog.editor-dialog").classList.contains("editor-dialog--compact"), false);
    const cpPanel = doc.body.querySelector(".cycle-preview");
    assert.ok(cpPanel.textAll().includes("T1"));
    await cpPanel.querySelector("button.button-primary").trigger("click");
    assert.equal(closedCount, 1);
  } finally {
    if (editorDialogOpen()) {
      leaveEditor(() => {});
      doc.querySelector("dialog.editor-discard button.button-secondary")?.click();
    }
    cleanup();
  }
});
