import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_TITLE_COL_WIDTH,
  clampColumnWidth,
  copyText,
  ganttHash,
  ganttShareURL,
  hasPresentationParam,
  planningView,
  presentationMetrics
} from "../second_brain/web/gantt/gantt.js";
import {createMemoryStorage, installDOM, makeElement, makeUI} from "./helpers/dom-fake.mjs";

test("hasPresentationParam only matches explicit present=1 in the hash query", () => {
  assert.equal(hasPresentationParam("#plan/q1?present=1"), true);
  assert.equal(hasPresentationParam("#project-gantt/proj-1?task=t1&present=1"), true);
  assert.equal(hasPresentationParam("#plan/q1?okr=kr-1&present=1&row=group%2Foutside"), true);
  assert.equal(hasPresentationParam("#plan/q1"), false);
  assert.equal(hasPresentationParam("#plan/q1?present=0"), false);
  assert.equal(hasPresentationParam("#plan/q1?present=true"), false);
  assert.equal(hasPresentationParam(""), false);
});

test("ganttHash preserves plan or project ID, selection kind, okr scope and present=1", () => {
  assert.equal(ganttHash({id: "q1"}), "#plan/q1");
  assert.equal(ganttHash({id: "q1", present: true}), "#plan/q1?present=1");
  assert.equal(
    ganttHash({id: "q1", task: "t1", scope: "kr1", present: true}),
    "#plan/q1?task=t1&okr=kr1&present=1"
  );
  assert.equal(
    ganttHash({id: "q1", task: "group/direction/work", scope: "obj1", group: true, present: true}),
    "#plan/q1?row=group%2Fdirection%2Fwork&okr=obj1&present=1"
  );
  assert.equal(
    ganttHash({id: "q1", task: "group/direction/work", scope: "obj1", group: true, present: false}),
    "#plan/q1?row=group%2Fdirection%2Fwork&okr=obj1"
  );
  assert.equal(ganttHash({id: "proj/1", projectView: true, present: true}), "#project-gantt/proj%2F1?present=1");
  assert.equal(
    ganttHash({id: "proj-1", projectView: true, task: "t1", scope: "ignored", present: true}),
    "#project-gantt/proj-1?task=t1&present=1"
  );
  assert.equal(
    ganttHash({id: "proj-1", projectView: true, task: "project/proj-1", group: true, present: false}),
    "#project-gantt/proj-1?row=project%2Fproj-1"
  );
});

test("ganttShareURL builds clean full URLs and strips embed and binding query parameters", () => {
  assert.equal(
    ganttShareURL("http://127.0.0.1:8765/#plan/old", "#plan/q1?task=t1&okr=kr1&present=1"),
    "http://127.0.0.1:8765/#plan/q1?task=t1&okr=kr1&present=1"
  );
  assert.equal(
    ganttShareURL("http://127.0.0.1:8765/?embed=1&binding=abc123#plan/q1", "#plan/q1?present=1"),
    "http://127.0.0.1:8765/#plan/q1?present=1"
  );
  assert.equal(
    ganttShareURL("http://127.0.0.1:8765/?embed=workspace&binding=abc123&lang=en#project-gantt/p1", "#project-gantt/p1?task=t2&present=1"),
    "http://127.0.0.1:8765/?lang=en#project-gantt/p1?task=t2&present=1"
  );
  assert.equal(
    ganttShareURL("http://127.0.0.1:8765/workspace.html?lang=en&binding=xyz", "#plan/q1"),
    "http://127.0.0.1:8765/workspace.html?lang=en#plan/q1"
  );
});

test("copyText uses navigator.clipboard first and falls back cleanly when restricted", async () => {
  const writes = [];
  const primary = await copyText("http://127.0.0.1/#plan/q1?present=1", {
    clipboard: {writeText: async text => { writes.push(text); }}
  });
  assert.deepEqual(primary, {ok: true, method: "clipboard"});
  assert.deepEqual(writes, ["http://127.0.0.1/#plan/q1?present=1"]);

  let appended = null;
  let removed = false;
  let focusedBack = false;
  const fallbackDoc = {
    body: {append: el => { appended = el; }},
    createElement: tag => ({
      tag,
      style: {},
      setAttribute() {},
      focus() {},
      select() {},
      setSelectionRange() {},
      remove() { removed = true; }
    }),
    execCommand: cmd => cmd === "copy"
  };
  const fallback = await copyText("http://127.0.0.1/#plan/q1", {
    clipboard: {writeText: async () => { throw Error("Denied"); }},
    doc: fallbackDoc,
    focusTarget: {focus: () => { focusedBack = true; }}
  });
  assert.deepEqual(fallback, {ok: true, method: "execCommand"});
  assert.equal(appended?.value, "http://127.0.0.1/#plan/q1");
  assert.equal(removed, true);
  assert.equal(focusedBack, true);

  let manualRemoved = false;
  const failed = await copyText("http://127.0.0.1/#plan/q1", {
    clipboard: {writeText: async () => { throw Error("Denied"); }},
    doc: {
      ...fallbackDoc,
      createElement: () => ({
        style: {}, setAttribute() {}, focus() {}, select() {}, setSelectionRange() {},
        remove() { manualRemoved = true; }
      }),
      execCommand: () => false
    }
  });
  assert.deepEqual(failed, {ok: false, method: "manual"});
  assert.equal(manualRemoved, true);
});

function createHarness({initialHref = "http://127.0.0.1:8765/#plan/q1", clipboardImpl, storage} = {}) {
  const {doc, win, loc, replaced, getHash, flushMutations, cleanup} = installDOM({
    initialHref,
    connected: false,
    clipboard: clipboardImpl,
    storage,
    trackTimers: true,
  });
  const main = makeElement("main", "", undefined, {ownerDocument: doc, connected: false});
  const view = makeElement("div", "planning-view", undefined, {ownerDocument: doc, connected: false});
  main.append(view);
  doc.body.append(main);

  const navigated = [];
  const go = hash => { navigated.push(hash); loc.hash = hash; };
  const ui = makeUI(doc, {
    connected: false,
    counted: (n, forms) => `${n} ${forms[0]}`,
    pageHead: (caption, title, ...rest) => {
      const h = makeElement("header", "work-head", undefined, {ownerDocument: doc, connected: false});
      h.append(
        makeElement("p", "work-vault", caption, {ownerDocument: doc, connected: false}),
        makeElement("h1", "work-title", title, {ownerDocument: doc, connected: false}),
        ...rest,
      );
      return h;
    },
    go,
  });

  const planData = {
    id: "q1", title: "Квартальный план", scope: "plan", status: "active", revision: "rev-1",
    progress: {value: "50", hasEstimates: false},
    objectives: [{id: "obj1", title: "Цель 1", results: [{id: "kr1", title: "КР 1", taskIds: ["t1"]}]}],
    tree: [
      {key: "objective/obj1", kind: "objective", id: "obj1", title: "Цель 1", level: 0, expandable: true},
      {key: "result/kr1", kind: "result", id: "kr1", title: "КР 1", parentKey: "objective/obj1", level: 1, expandable: true},
      {key: "kr1/task/t1", kind: "task", id: "t1", title: "Собрать стенд", resultId: "kr1", parentKey: "result/kr1", level: 2}
    ],
    items: [
      {id: "t1", title: "Собрать стенд", start: "2026-11-01", due: "2026-11-15", forecast: "2026-11-16",
        readiness: {value: "50", kind: "estimate"}, direction: "it", directionTitle: "ИТ"}
    ]
  };
  const projectData = {
    id: "proj1", title: "Стенд", scope: "project", path: "Projects/Stand.md",
    project: {id: "proj1", title: "Стенд", status: "active", stateSources: {}, projectUpdates: {events: []}},
    progress: {value: "50", hasEstimates: false},
    items: [{id: "t1", title: "Собрать стенд", due: "2026-11-15", readiness: {value: "50", kind: "estimate"}}]
  };
  const taskDetail = {
    id: "t1", title: "Собрать стенд", revision: "t-rev-1", path: "Tasks/Stand.md",
    due: "2026-11-15", forecast: "2026-11-16", readiness: {value: "50", kind: "estimate"},
    brief: {text: "Сводка работы", sources: []},
    latest: [], latestTotal: 0
  };
  const api = async path => {
    if (path === "plans") return {name: "Хранилище", root: "/vault", items: [{id: "q1", title: "Квартальный план"}, {id: "q2", title: "Следующий план"}]};
    if (path.startsWith("plan?id=")) return planData;
    if (path.startsWith("plan/project-gantt?id=")) return projectData;
    if (path.startsWith("plan/task?id=")) return taskDetail;
    if (path.startsWith("plan/dependencies?id=")) return {predecessors: [], successors: []};
    if (path === "plan/activity") return {name: "Хранилище", root: "/vault", directions: [], projects: [], plans: [], unassignedResults: []};
    throw Error("Unexpected API call: " + path);
  };

  const open = planningView({...ui, api});
  return {doc, win, loc, main, view, open, replaced, navigated, cleanup, getHash, flushMutations};
}

test("opening plan Gantt with present=1 activates presentation mode, preserves scope/task, and exits on Escape or toggle", async () => {
  const copied = [];
  const h = createHarness({
    initialHref: "http://127.0.0.1:8765/?embed=1&binding=vaulttoken#plan/q1?task=t1&okr=kr1&present=1",
    clipboardImpl: {writeText: async text => { copied.push(text); }}
  });
  try {
    await h.open(h.view, "q1", "t1", "plan");
    assert.equal(h.doc.body.classList.contains("gantt-present"), true);
    const presentBtn = h.view.querySelector('[data-control="present"]');
    assert.equal(presentBtn.getAttribute("aria-label"), "Выйти из режима показа");
    assert.equal(presentBtn.getAttribute("aria-pressed"), "true");
    assert.ok(presentBtn.textContent.includes("Выйти"));
    assert.equal(h.view.querySelectorAll(".gantt-grip").length, 0);
    assert.equal(h.view.querySelectorAll(".gantt-percent-edit").length, 0);
    assert.equal(h.view.querySelector(".gantt-parent-editor"), null);
    assert.equal(h.view.querySelector(".gantt-scope-action"), null);
    assert.ok(h.view.querySelector(".gantt-inspector"));

    const chooser = h.view.querySelector(".gantt-plan-chooser");
    assert.equal(chooser.parentElement.classList.contains("gantt-title-picker"), true);

    await h.view.querySelector('[data-control="copy-link"]').click();
    await Promise.resolve();
    assert.deepEqual(copied, ["http://127.0.0.1:8765/#plan/q1?task=t1&okr=kr1&present=1"]);
    assert.equal(h.view.querySelector('[role="status"].sr-only').textContent, "Ссылка скопирована.");
    assert.equal(h.view.querySelector(".gantt-status").textContent, "");

    // Switching plan preserves presentation mode.
    chooser.value = "q2";
    chooser.dispatchEvent({type: "change", defaultPrevented: false, preventDefault() {}});
    assert.equal(h.navigated.at(-1), "#plan/q2?present=1");

    // First Escape inside detailPlace deselects the row without exiting presentation mode.
    const detail = h.view.querySelector(".gantt-detail-place");
    let prevented = false;
    detail.dispatchEvent({type: "keydown", key: "Escape", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; prevented = true; }});
    await new Promise(r => setTimeout(r, 0));
    assert.equal(prevented, true);
    assert.equal(h.doc.body.classList.contains("gantt-present"), true);
    assert.equal(h.getHash(), "#plan/q1?okr=kr1&present=1");

    // Second Escape when nothing blocks it exits presentation mode and preserves okr scope.
    h.win.dispatchEvent({type: "keydown", key: "Escape", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }});
    assert.equal(h.doc.body.classList.contains("gantt-present"), false);
    assert.equal(h.getHash(), "#plan/q1?okr=kr1");
    assert.equal(h.view.querySelector('[data-control="present"]').getAttribute("aria-label"), "Режим показа");
    assert.equal(h.view.querySelector('[data-control="present"]').textContent, "Показ");
    assert.equal(h.view.querySelector('[data-control="present"]').getAttribute("aria-pressed"), "false");
    assert.equal(chooser.parentElement.classList.contains("gantt-title-picker"), true);
    assert.ok(h.view.querySelectorAll(".gantt-grip").length > 0);
    assert.ok(h.view.querySelectorAll(".gantt-percent-edit").length > 0);
  } finally {
    h.cleanup();
  }
});

test("project Gantt supports presentation mode toggle, list mode, manual copy fallback, and dispose cleanup", async () => {
  const h = createHarness({
    initialHref: "http://127.0.0.1:8765/?lang=en#project-gantt/proj1",
    clipboardImpl: {writeText: async () => { throw Error("Restricted"); }}
  });
  try {
    await h.open(h.view, "proj1", null, "project-gantt");
    assert.equal(h.doc.body.classList.contains("gantt-present"), false);
    h.view.querySelector('[data-control="present"]').click();
    assert.equal(h.doc.body.classList.contains("gantt-present"), true);
    assert.equal(h.getHash(), "#project-gantt/proj1?present=1");

    // List mode keeps Copy link and Exit presentation mode visible.
    const listBtn = [...h.view.querySelector(".gantt-mode-switch").children].find(b => b.dataset.control === "list");
    listBtn.click();
    assert.ok(h.view.querySelector('[data-control="copy-link"]'));
    assert.equal(h.view.querySelector('[data-control="present"]').getAttribute("aria-label"), "Выйти из режима показа");

    // When clipboard & execCommand are blocked, shows manual input and announces fallback prompt.
    await h.view.querySelector('[data-control="copy-link"]').click();
    await new Promise(r => setTimeout(r, 0));
    const manual = h.view.querySelector(".gantt-share-manual");
    assert.equal(manual.hidden, false);
    assert.equal(manual.firstElementChild.value, "http://127.0.0.1:8765/?lang=en#project-gantt/proj1?present=1");
    assert.equal(h.view.querySelector(".gantt-status").textContent, "Скопируйте выделенную ссылку.");

    // Leaving Gantt via hashchange to non-Gantt route cleans up gantt-present.
    h.loc.hash = "#overview";
    h.win.dispatchEvent({type: "hashchange"});
    assert.equal(h.doc.body.classList.contains("gantt-present"), false);

    // Re-entering and opening #activity (dispose via open()) also cleans up gantt-present.
    h.loc.hash = "#project-gantt/proj1?present=1";
    await h.open(h.view, "proj1", null, "project-gantt");
    assert.equal(h.doc.body.classList.contains("gantt-present"), true);
    await h.open(h.view, null, null, "activity");
    assert.equal(h.doc.body.classList.contains("gantt-present"), false);

    // Removing the view from DOM (e.g. navigating to a non-planning route) cleans up gantt-present via MutationObserver.
    h.main.replaceChildren(h.view);
    h.loc.hash = "#project-gantt/proj1?present=1";
    await h.open(h.view, "proj1", null, "project-gantt");
    assert.equal(h.doc.body.classList.contains("gantt-present"), true);
    h.main.replaceChildren();
    h.flushMutations();
    assert.equal(h.doc.body.classList.contains("gantt-present"), false);
  } finally {
    h.cleanup();
  }
});

test("Escape does not exit presentation mode while a dialog or layer popover is open", async () => {
  const h = createHarness({initialHref: "http://127.0.0.1:8765/#plan/q1?present=1"});
  try {
    await h.open(h.view, "q1", null, "plan");
    assert.equal(h.doc.body.classList.contains("gantt-present"), true);

    const layerPanel = h.view.querySelector(".gantt-layer-picker");
    layerPanel.showPopover();
    h.win.dispatchEvent({type: "keydown", key: "Escape", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }});
    assert.equal(h.doc.body.classList.contains("gantt-present"), true);
    layerPanel.hidePopover();

    const dialog = h.doc.createElement("dialog");
    dialog.setAttribute("open", "");
    h.doc.body.append(dialog);
    h.win.dispatchEvent({type: "keydown", key: "Escape", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }});
    assert.equal(h.doc.body.classList.contains("gantt-present"), true);
    dialog.remove();

    h.win.dispatchEvent({type: "keydown", key: "Escape", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }});
    assert.equal(h.doc.body.classList.contains("gantt-present"), false);
  } finally {
    h.cleanup();
  }
});

test("clampColumnWidth bounds widths cleanly and presentationMetrics summarizes active work", () => {
  assert.equal(clampColumnWidth(10), 22);
  assert.equal(clampColumnWidth(80), 65);
  assert.equal(clampColumnWidth(37.46), 37.5);
  assert.equal(clampColumnWidth("bad"), DEFAULT_TITLE_COL_WIDTH);

  const metrics = presentationMetrics(
    {progress: {value: "65.17", hasEstimates: true}},
    [
      {id: "1", kind: "task", due: "2026-11-10", completed: "2026-11-09"},
      {id: "2", kind: "milestone", due: "2026-11-12", completed: "2026-11-12"},
      {id: "3", kind: "milestone", due: "2026-11-15", forecast: "2026-11-20"},
      {id: "4", kind: "task", due: "2026-11-05"},
      {id: "5", kind: "task", due: "2026-11-05", exclusion: {reason: "out"}},
      {id: "6", kind: "task", missing: true},
      {id: "7", kind: "milestone", due: "2026-11-05", resolution: {status: "cancelled"}},
      {id: "8", kind: "task", due: "2026-11-05", resolutionStatus: "cancelled"}
    ],
    Math.floor(Date.UTC(2026, 10, 14) / 86400000)
  );
  assert.deepEqual(metrics, {
    total: 4,
    completed: 2,
    delayed: 1,
    overdue: 1,
    milestones: 2,
    milestonesDone: 1,
    progress: 65.17,
    hasEstimates: true
  });
});

test("column resizer keyboard/reset, inspector dock toggle, KPI pills, and print button work in Gantt", async () => {
  const store = new Map();
  const prevStorage = globalThis.localStorage;
  globalThis.localStorage = {
    getItem: k => store.has(k) ? store.get(k) : null,
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: k => { store.delete(k); }
  };
  let printed = 0;
  const h = createHarness({initialHref: "http://127.0.0.1:8765/#plan/q1?task=t1&present=1"});
  h.win.print = () => { printed += 1; };
  try {
    await h.open(h.view, "q1", "t1", "plan");

    // OKR plans start with the card below the grid.
    assert.equal(h.view.classList.contains("gantt-layout-side"), false);
    assert.equal(h.view.classList.contains("has-detail"), true);
    const dockBtns = h.view.querySelectorAll('[data-control="inspector-dock"]');
    const sideDockBtn = dockBtns.find(b => b.dataset.dock === "side");
    const bottomDockBtn = dockBtns.find(b => b.dataset.dock === "bottom");
    assert.equal(bottomDockBtn.getAttribute("aria-pressed"), "true");
    sideDockBtn.click();
    assert.equal(h.view.classList.contains("gantt-layout-side"), true);
    assert.equal(sideDockBtn.getAttribute("aria-pressed"), "true");
    assert.equal(bottomDockBtn.getAttribute("aria-pressed"), "false");
    bottomDockBtn.click();
    assert.equal(h.view.classList.contains("gantt-layout-side"), false);
    assert.equal(sideDockBtn.getAttribute("aria-pressed"), "false");
    assert.equal(bottomDockBtn.getAttribute("aria-pressed"), "true");
    assert.equal(store.get("second-brain:gantt-inspector-dock"), "bottom");

    // Grouping radios inside Display popover update view and mark Display trigger customized.
    const displayBtn = h.view.querySelector('[data-control="display"]');
    assert.equal(displayBtn.classList.contains("is-customized"), false);
    const dirRadio = h.view.querySelectorAll('[data-control="group"]').find(r => r.dataset.groupValue === "direction");
    assert.ok(dirRadio);
    dirRadio.checked = true;
    dirRadio.dispatchEvent({type: "change", defaultPrevented: false, preventDefault() {}});
    assert.equal(displayBtn.classList.contains("is-customized"), true);

    // Presentation KPI bar renders progress + completion pills.
    const kpiPills = h.view.querySelectorAll(".gantt-kpi-pill");
    assert.ok(kpiPills.length >= 2);
    assert.ok(kpiPills.some(p => p.classList.contains("is-progress") && p.textContent.includes("50%")));
    assert.ok(kpiPills.some(p => p.classList.contains("is-done") && p.textContent.includes("0/1")));

    // Column resizer adjusts width with keyboard and resets on dblclick.
    const resizer = h.view.querySelector(".gantt-col-resizer");
    assert.ok(resizer);
    resizer.dispatchEvent({type: "keydown", key: "ArrowRight", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }});
    assert.equal(store.get("second-brain:gantt-col-width"), "58");
    resizer.dispatchEvent({type: "dblclick", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }});
    assert.equal(store.has("second-brain:gantt-col-width"), false);

    // Print button triggers window.print().
    h.view.querySelector('[data-control="print"]').click();
    assert.equal(printed, 1);
  } finally {
    h.cleanup();
    if (prevStorage === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = prevStorage;
  }
});
