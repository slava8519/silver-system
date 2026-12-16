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
  drawOffplanInspector,
  findOffplanSelection,
  readOffplanDetail,
  renderOffplanHoverPreview,
  renderOffplanOverviewFold,
} from "../second_brain/web/gantt/offplan-inspector.js";
import {
  mountOkrBoardSuggestions,
  renderOffplanSuggestions,
  renderOkrCandidateItem,
} from "../second_brain/web/gantt/offplan-suggestions.js";
import {offplanFitWindow, offplanZoomPeriod} from "../second_brain/web/gantt/offplan-toolbar.js";
import {
  renderOffplanTimeline,
  spanBar,
} from "../second_brain/web/gantt/offplan-timeline.js";
import {offplanGanttView} from "../second_brain/web/gantt/offplan-view.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("off-plan dialogs guard an unfocused checkbox and suppress a second opening", () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc, {api:assert.fail});
    const trigger = ui.button("Open");
    openPromoteDialog(ui, {suggestedTitle:"Test"}, trigger);
    openCreateKrTaskDialog(ui, {}, trigger);
    assert.equal(doc.querySelectorAll(".editor-dialog").length, 1);
    const checkbox = doc.querySelector('input[type="checkbox"]');
    assert.notEqual(doc.activeElement, checkbox);
    checkbox.checked = false;
    checkbox.dispatch("change");
    leaveEditor(() => {});
    assert.ok(doc.querySelector(".editor-discard"));
    doc.querySelector(".editor-discard .button-secondary").click();
    assert.equal(editorDialogOpen(), false);
  } finally { cleanup(); }
});

test("off-plan refresh shows an unavailable server without removing the current view", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let fail = false;
    const ui = makeUI(doc, {api:async () => {
      if (fail) throw Error("Offline");
      return {directions:[], projects:[], standaloneTasks:[], items:[]};
    }});
    const view = ui.node("div");
    doc.body.append(view);
    await offplanGanttView(ui, view);
    fail = true;
    await view.querySelector(".gantt-plan-actions button").trigger("click");
    assert.match(view.querySelector(".field-error").textContent, /Offline/);
    assert.ok(view.querySelector(".gantt-plan-actions"));
  } finally { cleanup(); }
});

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

    let saved = 0;
    openPromoteDialog(ui, {directionId: "d1", directionRevision: "r1", directionTitle: "ИТ", suggestedTitle: "Новый проект", entryIds: ["e1"]}, trigger, () => { saved += 1; });
    const dlg = doc.body.querySelector("dialog.editor-dialog");
    assert.ok(dlg.classList.contains("editor-dialog--compact"));
    await dlg.querySelector("form").trigger("submit");
    assert.equal(saved, 1);
    assert.ok(calls.some(c => c.endpoint === "lifecycle/promote-to-project" && c.payload.title === "Новый проект"));

    openCreateKrTaskDialog(ui, {krId: "kr1", krTitle: "KR 1", krRevision: "r1", planTitle: "Q4", suggestedTaskTitle: "Task X"}, trigger, () => { saved += 1; });
    await doc.body.querySelector(".editor-dialog form").trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/okr/initiative" && c.payload.id === "kr1"));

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
    assert.equal(krSel.all("option").length, 2);
    krSel.value = "kr1";
    await incForm.trigger("submit");
    assert.ok(calls.some(c => c.endpoint === "plan/project-membership" && c.payload.id === "pl1"));
    assert.deepEqual(calls.at(-1), {endpoint: "plan/project-membership",
      payload: {id:"pl1", projectId:"pr1", present:true, revision:"r1", krId:"kr1", krRevision:"kr-r1"}});
    assert.equal(calls.some(c => c.endpoint === "plan/okr/context"), false);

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

test("off-plan create retries retain the request id and distinguish a lost response from a failed refresh", async () => {
  const {doc, cleanup} = installDOM({trackTimers:true});
  try {
    const ids = [];
    const ui = makeUI(doc, {api: async (route, payload) => {
      ids.push(payload.requestId);
      if (ids.length % 2) throw Error("Response lost");
      return {id:"new"};
    }});
    const trigger = ui.button("Open");
    doc.body.append(trigger);
    for (const [open, record] of [
      [openPromoteDialog, {directionId:"d", directionRevision:"rev", suggestedTitle:"Project"}],
      [openCreateKrTaskDialog, {krId:"kr", krRevision:"rev", suggestedTaskTitle:"Task"}],
    ]) {
      open(ui, record, trigger, async () => { throw Error("Reload failed"); });
      const form = doc.body.querySelector(".editor-dialog form");
      const first = form.trigger("submit");
      assert.equal(form.inert, true);
      await first;
      assert.equal(form.inert, false);
      assert.match(form.textAll(), /Response lost/);
      await form.trigger("submit");
      assert.equal(ids.at(-1), ids.at(-2));
      assert.equal(editorDialogOpen(), false);
      assert.match(doc.body.textAll(), /Reload failed/);
    }
    assert.notEqual(ids[0], ids[2]);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("offplan-suggestions mounts board candidates, handles atomic project link, and renders empty state", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    let failOnce = true, conflict = true;
    const api = async (endpoint, payload) => {
      calls.push({endpoint, payload});
      if (endpoint.startsWith("plan/suggestions")) {
        return {
          okrCandidates: [
            {kind: "task", taskId: "t1", taskTitle: "Task 1", krId: "kr1", krTitle: "KR 1", krRevision: "r1", planTitle: "Q4", reason: "Fit", suggestedAction: "link_task_to_kr"},
          ],
        };
      }
      if (endpoint === "plan/project-membership" && conflict) {
        conflict = false;
        throw Object.assign(new Error("Конфликт версий"), {status: 409});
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
    assert.equal(linkBtn.disabled, false);
    await linkBtn.trigger("click");
    assert.equal(applied, 1);

    const box = doc.createElement("div");
    doc.body.append(box);
    renderOffplanSuggestions(ui, box, {
      projectCandidates: [{kind: "direction_initiative", directionId: "d1", directionTitle: "ИТ", suggestedTitle: "Платформа", reasons: ["Активно"]}],
      okrCandidates: [{kind: "project", projectId: "pr1", projectTitle: "Proj 1", krId: "kr1", krTitle: "KR 1", krRevision: "r1", planId: "pl1", planRevision: "pr-r1", planTitle: "Q4", reason: "Match", suggestedAction: "link_project_to_kr"}],
    }, () => { applied += 1; });
    assert.ok(box.querySelector(".offplan-suggestions"));
    const projectButton = box.querySelector("button.button-secondary");
    await projectButton.trigger("click");
    assert.equal(applied, 1, "conflict does not apply or refresh the project");
    assert.equal(projectButton.disabled, false);
    assert.ok(doc.body.textAll().includes("Конфликт версий"));
    await projectButton.trigger("click");
    assert.equal(applied, 2);
    assert.equal(calls.filter(c => c.endpoint === "plan/project-membership").length, 2);
    assert.deepEqual(calls.at(-1), {endpoint: "plan/project-membership",
      payload: {id:"pl1", projectId:"pr1", present:true, revision:"pr-r1", krId:"kr1", krRevision:"r1"}});
    assert.equal(calls.some(c => c.endpoint === "plan/okr/context"), false);

    const emptyBox = doc.createElement("div");
    renderOffplanSuggestions(ui, emptyBox, {projectCandidates: [], okrCandidates: []}, () => {}, {showEmpty: true});
    assert.ok(emptyBox.querySelector(".gantt-empty"));

    const item = renderOkrCandidateItem(ui, {kind: "direction_desk", directionId: "d1", line: 4, text: "Desk", krTitle: "KR", planTitle: "Q4", reason: "R", suggestedAction: "create_task_for_kr"});
    assert.ok(item.querySelector("button"));
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("offplan-inspector resolves selections, renders hover previews, overview fold, and project/task/direction inspectors", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const api = async path => {
      if (path.startsWith("record?id=pr1")) {
        return {
          id: "pr1", type: "project", title: "Маяк", path: "Projects/mayak.md", status: "on_hold", revision: "rp1",
          projectUpdates: {brief: {text: "Пауза до релиза", author: "manual"}, desk: [], events: [], total: 0},
        };
      }
      if (path.startsWith("record?id=d1")) {
        return {id: "d1", type: "direction", title: "ИТ", path: "Directions/it.md", revision: "rd1", projectUpdates: {brief: null, desk: [], events: [], total: 0}};
      }
      if (path.startsWith("plan/task")) {
        return {id: "t2", title: "Loose", path: "Tasks/t2.md", revision: "rt2", latest: [], latestTotal: 0, brief: {text: "Коротко о задаче"}};
      }
      if (path.startsWith("plan/dependencies")) return {predecessors: [], successors: []};
      return {};
    };
    const ui = makeUI(doc, {api});
    const data = {
      name: "V", root: "/vault",
      directions: [{id: "d1", title: "ИТ"}],
      activePlans: [{id: "pl1", title: "Q4", hasOKR: true, revision: "r1"}],
      activeKeyResults: [{id: "kr1", planId: "pl1", planTitle: "Q4", title: "KR 1", direction: "d1", revision: "kr-r1"}],
      projects: [{
        id: "pr1", title: "Маяк", path: "Projects/mayak.md", direction: "d1", directionTitle: "ИТ",
        status: "on_hold", statusGroup: "on_hold", projectStart: "2026-12-01", due: null,
        brief: "Пауза до релиза", nextStep: "Перепроверить сроки", taskCount: 0, tasks: [],
      }],
      standaloneTasks: [{id: "t2", title: "Loose", direction: "d1", directionTitle: "ИТ", due: "2026-12-15", brief: "Разовая работа"}],
      items: [{id: "t2", title: "Loose", due: "2026-12-15"}],
    };
    const view = doc.createElement("div");
    const detailPlace = doc.createElement("div");
    view.append(detailPlace);
    doc.body.append(view);

    const pSel = findOffplanSelection(data, "project/pr1");
    assert.equal(pSel?.kind, "project");
    assert.equal(findOffplanSelection(data, "direction/d1")?.kind, "direction");
    assert.equal(findOffplanSelection(data, "task/t2")?.standalone, true);

    const baseCtx = {
      ui, view, detailPlace, data, state: {includeStandalone: true}, today: 20790,
      selected: null, detail: null, hovered: null, overviewOpen: false,
      setOverviewOpen: () => {}, setInspector: () => {}, onSelect: () => {}, onReload: () => {},
    };
    renderOffplanHoverPreview(baseCtx, "project/pr1");
    assert.ok(detailPlace.querySelector(".offplan-hover-preview"));
    assert.ok(detailPlace.textAll().includes("На паузе"));
    renderOffplanHoverPreview(baseCtx, "task/t2");
    assert.ok(detailPlace.textAll().includes("Разовая работа"));
    renderOffplanHoverPreview(baseCtx, "direction/d1");
    assert.ok(detailPlace.textAll().includes("Маяк"));
    renderOffplanOverviewFold(baseCtx);
    assert.ok(detailPlace.querySelector(".gantt-overview-fold"));

    const pDetail = await readOffplanDetail(api, pSel);
    drawOffplanInspector({...baseCtx, selected: "project/pr1", detail: pDetail});
    assert.ok(detailPlace.querySelector(".gantt-project-inspector"));
    assert.ok(detailPlace.textAll().includes("В план / КР"));

    const dSel = findOffplanSelection(data, "direction/d1");
    const dDetail = await readOffplanDetail(api, dSel);
    drawOffplanInspector({...baseCtx, selected: "direction/d1", detail: dDetail});
    assert.ok(detailPlace.textAll().includes("Карточка направления"));

    const tSel = findOffplanSelection(data, "task/t2");
    const tDetail = await readOffplanDetail(api, tSel);
    drawOffplanInspector({...baseCtx, selected: "task/t2", detail: tDetail});
    assert.ok(detailPlace.querySelector(".gantt-inspector"));
    assert.ok(detailPlace.textAll().includes("Привязать к КР"));
  } finally {
    cleanup();
  }
});

test("offplan-timeline and offplanGanttView handle windowing, list mode, filters, URL sync, and graceful suggestion failure", async () => {
  const {doc, replaced, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#offplan-gantt?standalone=1"});
  try {
    let finishSelection;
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
              projectStart: "2026-12-01", due: "2026-12-20", start: "2026-12-01", end: "2026-12-20",
              tasks: [{id: "t1", title: "Task 1", start: "2026-12-02", due: "2026-12-10", readiness: {value: 50}}],
            }],
            standaloneTasks: [
              {id: "t2", title: "Loose", direction: "d1", directionTitle: "ИТ", due: "2026-12-15"},
              {id: "t3", title: "Overdue", direction: "d1", directionTitle: "ИТ", due: "2026-11-15"},
            ],
            items: [],
          };
        }
        if (endpoint.startsWith("plan/suggestions")) throw new Error("Sug down");
        if (endpoint.startsWith("plan/task?id=")) {
          const id = endpoint.split("=")[1];
          if (id === "t2") await new Promise(resolve => { finishSelection = resolve; });
          return {id, title: id, brief: {text: "", sources: []}, latest: [], latestTotal: 0};
        }
        if (endpoint.startsWith("plan/dependencies?id=")) return {predecessors: [], successors: []};
        return {};
      },
      go: () => {},
    });

    assert.equal(spanBar(ui.node, "2026-01-01", "2026-01-02", {start: 21000, size: 30}, "bar"), null);
    const bar = spanBar(ui.node, "2026-12-01", "2026-12-01", {start: 20780, size: 1000}, "bar", "T");
    assert.equal(bar.style.width, "1.200%");

    const period = offplanFitWindow({projects: [{start: "2026-12-01", end: "2026-12-20"}], standaloneTasks: []}, 20790);
    assert.ok(offplanZoomPeriod("year", period, {projects: []}, 20790).size >= 365);

    const view = doc.createElement("div");
    doc.body.append(view);
    await offplanGanttView(ui, view);
    assert.ok(view.querySelector("header.gantt-intro .gantt-title-picker .gantt-plan-chooser"));
    assert.ok(view.querySelector(".gantt-toolbar .gantt-time-group select[data-control='window']"));
    assert.ok(view.querySelector("table.gantt-grid.offplan-table"));
    assert.ok(view.querySelector(".offplan-task-row .gantt-range .gantt-fill"));
    assert.ok(view.querySelector(".offplan-task-row.has-overdue .gantt-due"));
    assert.ok(view.querySelector(".gantt-legend"));
    assert.ok(view.textAll().includes("Самостоятельные задачи вне планов"));

    // Reselecting the current task supersedes a pending detail request for another row.
    view.querySelector('[data-selection="task/t1"]').click();
    await new Promise(resolve => setImmediate(resolve));
    assert.match(replaced.at(-1), /selected=task%2Ft1/);
    view.querySelector('[data-selection="task/t2"]').click();
    view.querySelector('[data-selection="task/t1"]').click();
    finishSelection();
    await new Promise(resolve => setImmediate(resolve));
    assert.match(replaced.at(-1), /selected=task%2Ft1/);

    // Window zoom selector updates period via shared time group
    const winSel = view.querySelector(".gantt-time-group select[data-control='window']");
    winSel.value = "quarter";
    winSel.dispatch("change");
    assert.equal(view.querySelector(".gantt-time-group select[data-control='window']").value, "quarter");
    assert.equal(view.querySelectorAll(".gantt-axis-month").length, 3);

    // Switch to Table mode -> renders gantt-list-grid and syncs mode=list
    view.querySelector('button[data-control="list"]').click();
    assert.ok(view.querySelector("table.gantt-list-grid.offplan-table"));
    assert.ok(replaced.some(h => h.includes("mode=list")));
    view.querySelector('button[data-control="chart"]').click();

    // Toggle collapse directory
    view.querySelector('button.gantt-group-toggle[data-group="direction/d1"]').click();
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

test("joint membership failure keeps the form and does not reload, plan-only submission is explicit", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let saved = 0;
    const calls = [];
    const ui = makeUI(doc, {api: async (route, payload) => {
      calls.push({route, payload});
      if (payload.krId) throw Object.assign(new Error("Конфликт версий"), {status:409});
    }});
    const trigger = ui.button("Open");
    doc.body.append(trigger);
    openIncludeProjectDialog(ui, {id:"p", title:"Проект"}, {
      activePlans:[{id:"plan", title:"План", revision:"v1"}],
      activeKeyResults:[{id:"kr", planId:"plan", revision:"r1", title:"КР"}],
    }, trigger, () => {saved++;});
    const form = doc.body.querySelector(".editor-dialog form");
    const [, kr] = form.querySelectorAll("select");
    kr.value = "kr";
    await form.trigger("submit");
    assert.equal(calls.length, 1);
    assert.equal(saved, 0);
    assert.equal(form.isConnected, true);
    assert.match(form.textAll(), /Конфликт версий/);
    kr.value = "";
    await form.trigger("submit");
    assert.equal(saved, 1);
    assert.deepEqual(calls[1].payload, {id:"plan", projectId:"p", revision:"v1", present:true});
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("offplan discards stale filter responses and distinguishes unavailable suggestions from no matches", async () => {
  const {doc, getHash, cleanup} = installDOM({initialHref:"http://127.0.0.1:8765/#offplan-gantt"});
  try {
    const directions = [{id:"it",title:"ИТ"}, {id:"life",title:"Личное"}, {id:"perfume",title:"Парфюмерия"}];
    let release, releaseSecond, fail = true, delaySecond = true;
    const api = async path => {
      if (path.startsWith("plan/suggestions")) {
        if (fail) throw new Error("Offline");
        return {projectCandidates:[], okrCandidates:[]};
      }
      const dir = new URLSearchParams(path.split("?")[1]).get("direction");
      if (dir === "it") await new Promise(resolve => {release = resolve;});
      if (dir === "perfume" && delaySecond) await new Promise(resolve => {releaseSecond = resolve;});
      const projects = directions.filter(d => !dir || d.id === dir).map(d => ({
        id:"p-" + d.id, title:"Проект " + d.title, direction:d.id, directionTitle:d.title, taskCount:0, tasks:[],
      }));
      return {directions, projects, activePlans:[], activeKeyResults:[], standaloneTasks:[], items:[]};
    };
    const view = doc.createElement("div");
    doc.body.append(view);
    await offplanGanttView(makeUI(doc, {api}), view);
    const change = id => {
      const field = view.querySelector(".offplan-dir-filter");
      field.value = id;
      field.dispatch("change");
    };
    const flush = () => new Promise(resolve => setImmediate(resolve));
    change("it");
    change("life");
    await flush();
    assert.match(view.querySelector(".offplan-project-row").textAll(), /Проект Личное/);
    release();
    await flush();
    assert.match(getHash(), /direction=life/);
    assert.equal(view.querySelector(".offplan-dir-filter").value, "life");
    assert.match(view.querySelector(".offplan-project-row").textAll(), /Проект Личное/);
    // Resolve the older request first while the newer one is still loading.
    change("it");
    change("perfume");
    release();
    await flush();
    assert.doesNotMatch(view.querySelector(".offplan-project-row").textAll(), /Проект ИТ/);
    delaySecond = false;
    releaseSecond();
    await flush();
    assert.match(getHash(), /direction=perfume/);
    assert.equal(view.querySelector(".offplan-dir-filter").value, "perfume");
    assert.match(view.querySelector(".offplan-project-row").textAll(), /Парфюмерия/);
    view.querySelector('[data-control="suggestions"]').click();
    const board = view.querySelector(".offplan-suggestions-board");
    assert.doesNotMatch(board.textAll(), /Новых предложений/);
    assert.match(board.textAll(), /Повторить загрузку/);
    fail = false;
    await board.querySelector("button").trigger("click");
    await flush();
    assert.match(view.querySelector(".offplan-suggestions-board").textAll(), /Новых предложений/);
  } finally {cleanup();}
});
