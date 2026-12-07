import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {
  openCreateKrTaskDialog,
  openIncludeProjectDialog,
  openLinkTaskDialog,
  openPromoteDialog,
} from "../second_brain/web/gantt/offplan-dialogs.js";
import {
  mountOkrBoardSuggestions,
  renderOffplanSuggestions,
  renderOkrCandidateItem,
} from "../second_brain/web/gantt/offplan-suggestions.js";
import {
  offplanFitWindow,
  offplanZoomPeriod,
  renderOffplanTimeline,
  spanBar,
} from "../second_brain/web/gantt/offplan-timeline.js";
import {offplanGanttView} from "../second_brain/web/gantt/offplan-view.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("offplan-dialogs open compact modals, filter KRs by direction/plan, and handle empty states", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const api = async (endpoint, payload) => {
      calls.push({endpoint, payload});
      return {ok: true};
    };
    const ui = makeUI(doc, {api});
    const trigger = ui.button("Open");
    doc.body.append(trigger);

    // 1. openPromoteDialog
    let saved = 0;
    openPromoteDialog(ui, {directionId: "d1", directionRevision: "r1", directionTitle: "ИТ", suggestedTitle: "Новый проект", entryIds: ["e1"]}, trigger, () => { saved += 1; });
    const dlg = doc.body.querySelector("dialog.editor-dialog");
    assert.ok(dlg.classList.contains("editor-dialog--compact"));
    const pForm = dlg.querySelector("form");
    await pForm.trigger("submit");
    assert.equal(saved, 1);
    assert.ok(calls.some(c => c.endpoint === "lifecycle/promote-to-project" && c.payload.title === "Новый проект"));

    // 2. openCreateKrTaskDialog
    openCreateKrTaskDialog(ui, {krId: "kr1", krTitle: "KR 1", krRevision: "r1", planTitle: "Q4", suggestedTaskTitle: "Task X"}, trigger, () => { saved += 1; });
    await doc.body.querySelector(".editor-dialog form").trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/okr/initiative" && c.payload.id === "kr1"));

    // 3. openIncludeProjectDialog (empty plans vs active plans + KR filtering)
    openIncludeProjectDialog(ui, {id: "pr1", title: "Proj", direction: "d1"}, {activePlans: []}, trigger);
    assert.ok(doc.body.querySelector(".editor-dialog").textAll().includes("Нет активных планов"));
    leaveEditor(() => {});

    openIncludeProjectDialog(ui, {id: "pr1", title: "Proj", direction: "d1"}, {
      activePlans: [{id: "pl1", title: "Q4", hasOKR: true, revision: "r1"}],
      activeKeyResults: [
        {id: "kr1", planId: "pl1", direction: "d1", title: "KR Match", revision: "kr-r1"},
        {id: "kr2", planId: "pl1", direction: "d2", title: "KR Other", revision: "kr-r2"},
      ],
    }, trigger);
    const incForm = doc.body.querySelector(".editor-dialog form");
    const [, krSel] = incForm.querySelectorAll("select");
    assert.equal(krSel.all("option").length, 2); // placeholder + matching KR
    krSel.value = "kr1";
    await incForm.trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/project-membership" && c.payload.id === "pl1"));
    assert.ok(calls.some(c => c.endpoint === "plan/okr/context" && c.payload.id === "kr1"));

    // 4. openLinkTaskDialog
    openLinkTaskDialog(ui, {id: "t1", title: "Task 1", direction: "d1"}, {
      activeKeyResults: [{id: "kr1", planTitle: "Q4", title: "KR Match", direction: "d1", revision: "kr-r1"}],
    }, trigger);
    await doc.body.querySelector(".editor-dialog form").trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/okr/link" && c.payload.taskId === "t1"));
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("offplan-suggestions mounts board candidates, handles 2-step project link, and renders offplan proposals", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    let failOnce = true;
    const api = async (endpoint, payload) => {
      calls.push({endpoint, payload});
      if (endpoint.startsWith("plan/suggestions")) {
        return {
          okrCandidates: [
            {kind: "task", taskId: "t1", taskTitle: "Task 1", krId: "kr1", krTitle: "KR 1", krRevision: "r1", planTitle: "Q4", reason: "Fit", suggestedAction: "link_task_to_kr"},
          ],
        };
      }
      if (endpoint === "plan/okr/link" && failOnce) {
        failOnce = false;
        throw new Error("Link failed");
      }
      return {ok: true};
    };
    const ui = makeUI(doc, {api});
    const host = doc.createElement("div");
    doc.body.append(host);

    let applied = 0;
    await mountOkrBoardSuggestions(ui, host, {planId: "pl1", onApplied: () => { applied += 1; }});
    const linkBtn = host.querySelector("button.button-secondary");
    await linkBtn.trigger("click");
    assert.equal(linkBtn.disabled, false); // re-enabled on error
    await linkBtn.trigger("click");
    assert.equal(applied, 1);

    // Project 2-step suggestion + offplan container
    const box = doc.createElement("div");
    doc.body.append(box);
    renderOffplanSuggestions(ui, box, {
      projectCandidates: [{kind: "direction_initiative", directionId: "d1", directionTitle: "ИТ", suggestedTitle: "Платформа", reasons: ["Активно"]}],
      okrCandidates: [{kind: "project", projectId: "pr1", projectTitle: "Proj 1", krId: "kr1", krTitle: "KR 1", krRevision: "r1", planId: "pl1", planRevision: "pr-r1", planTitle: "Q4", reason: "Match", suggestedAction: "link_project_to_kr"}],
    }, () => { applied += 1; });
    assert.ok(box.querySelector(".offplan-suggestions"));
    await box.querySelectorAll("button.button-secondary")[0].trigger("click");
    assert.ok(calls.some(c => c.endpoint === "plan/project-membership"));
    assert.ok(calls.some(c => c.endpoint === "plan/okr/context"));

    const item = renderOkrCandidateItem(ui, {kind: "direction_desk", directionId: "d1", line: 4, text: "Desk", krTitle: "KR", planTitle: "Q4", reason: "R", suggestedAction: "create_task_for_kr"});
    assert.ok(item.querySelector("button"));
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("offplan-timeline and offplanGanttView handle windowing, spanBar clipping, filters, URL sync, and graceful suggestion failure", async () => {
  const {doc, replaced, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#offplan-gantt?standalone=1"});
  try {
    const ui = makeUI(doc, {
      api: async endpoint => {
        if (endpoint.startsWith("plan/offplan-gantt")) {
          return {
            name: "V",
            summary: {offplanProjectCount: 1, offplanTaskCount: 2, standaloneTaskCount: 1, completedProjectCount: 0},
            directions: [{id: "d1", title: "ИТ"}],
            activePlans: [{id: "pl1", title: "Q4", hasOKR: true, revision: "r1"}],
            activeKeyResults: [{id: "kr1", planId: "pl1", planTitle: "Q4", title: "KR 1", direction: "d1", revision: "kr-r1"}],
            projects: [{
              id: "pr1", title: "Маяк", direction: "d1", directionTitle: "ИТ", status: "active", taskCount: 1,
              start: "2026-12-01", end: "2026-12-20",
              tasks: [{id: "t1", title: "Task 1", start: "2026-12-02", due: "2026-12-10", readiness: {value: 50}}],
            }],
            standaloneTasks: [
              {id: "t2", title: "Loose", direction: "d1", directionTitle: "ИТ", due: "2026-12-15"},
              {id: "t3", title: "Overdue", direction: "d1", directionTitle: "ИТ", due: "2026-11-15"},
            ],
          };
        }
        if (endpoint.startsWith("plan/suggestions")) throw new Error("Sug down");
        return {};
      },
      go: () => {},
    });

    assert.equal(spanBar(ui.node, "2026-01-01", "2026-01-02", {start: 21000, size: 30}, "bar"), null);
    const bar = spanBar(ui.node, "2026-12-01", "2026-12-01", {start: 20780, size: 1000}, "bar", "T");
    assert.equal(bar.style.width, "1.200%"); // min width 1.2%

    const period = offplanFitWindow({projects: [{start: "2026-12-01", end: "2026-12-20"}], standaloneTasks: []}, 20790);
    assert.ok(offplanZoomPeriod("year", period, {projects: []}, 20790).size >= 365);

    const view = doc.createElement("div");
    doc.body.append(view);
    await offplanGanttView(ui, view);
    assert.ok(view.querySelector("header.gantt-intro .gantt-title-picker .gantt-plan-chooser"));
    assert.ok(view.querySelector(".gantt-toolbar .gantt-time-group select[data-control='window']"));
    assert.ok(view.querySelector("table.gantt-grid.offplan-table"));
    assert.ok(view.querySelector(".offplan-task-row .gantt-range .gantt-fill"));
    assert.ok(view.querySelector(".offplan-task-row.has-overdue .gantt-range"));
    assert.ok(view.querySelector(".gantt-legend"));
    assert.ok(view.textAll().includes("Самостоятельные задачи вне планов"));

    // Window zoom selector updates period via shared time group
    const winSel = view.querySelector(".gantt-time-group select[data-control='window']");
    winSel.value = "91";
    winSel.dispatch("change");
    assert.equal(view.querySelector(".gantt-time-group select[data-control='window']").value, "91");

    // Toggle collapse directory
    view.querySelector("button.offplan-dir-toggle").click();
    assert.equal(view.querySelector(".offplan-project-row"), null);

    // Filter change syncs URL
    const dirFilter = view.querySelector("select.offplan-dir-filter");
    dirFilter.value = "d1";
    dirFilter.dispatch("change");
    await new Promise(r => setTimeout(r, 15));
    assert.ok(replaced.some(h => h.includes("direction=d1")));

    // Empty renderOffplanTimeline branch
    const emptyHost = doc.createElement("div");
    renderOffplanTimeline({
      ui, data: {directions: [], projects: [], standaloneTasks: []},
      state: {selectedDirection: "", includeStandalone: false, includeCompleted: false, collapsedDirs: new Set()},
      period: {start: 20780, size: 30}, today: 20790,
      onChangeFilter: () => {}, onZoom: () => {}, onReload: () => {}, onDraw: () => {},
    }, emptyHost);
    assert.ok(emptyHost.querySelector(".gantt-empty"));
  } finally {
    cleanup();
  }
});
