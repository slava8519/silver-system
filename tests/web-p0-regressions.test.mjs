import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import {fileURLToPath} from "node:url";

import {showOpsPanel} from "../second_brain/web/overview/ops-panel.js";
import {showVaultCheck} from "../second_brain/web/overview/vault-check.js";
import {renderOverviewAttention} from "../second_brain/web/overview/overview-attention.js";
import {draftKindLabel} from "../second_brain/web/overview/drafts-panel.js";
import {buildGanttToolbar} from "../second_brain/web/gantt/gantt-toolbar.js";
import {isFinishedTask} from "../second_brain/web/gantt/gantt-carryover-modal.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";
import {installDOM, makeElement, makeUI} from "./helpers/dom-fake.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..");

async function flush() {
  await new Promise(resolve => setTimeout(resolve, 10));
}

test("ops-panel shows Prev link on page 2 (offset === 20) and clamps sub-page offsets to 0", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#ops?offset=20"});
  try {
    const items = Array.from({length: 20}, (_, i) => ({
      opId: "op-" + (21 + i),
      seq: 21 + i,
      status: "COMMITTED",
      command: "close_with_cascade",
      targetKind: "task",
      targetId: "task-" + (21 + i),
      createdAt: "2026-12-20T10:00:00Z",
    }));
    const api = async endpoint => {
      if (endpoint.startsWith("ops?")) return {items, total: 45, truncated: true};
      if (endpoint === "ops/recover") {
        return {needsRecovery: false, pendingJournal: false, bindingMismatch: false, prepared: [], incomplete: [], unresolvedIncompleteCount: 0, foreignReceipts: []};
      }
      return {};
    };

    const view = doc.createElement("main");
    doc.body.append(view);
    await showOpsPanel(view, new URLSearchParams({offset: "20"}), {api, go: () => {}, pin: () => {}});
    const pagerLinks = view.querySelectorAll(".pager a");
    const prevLink = pagerLinks.find(a => a.textContent === "Назад");
    const firstLink = pagerLinks.find(a => a.textContent === "К началу");
    const nextLink = pagerLinks.find(a => a.textContent === "Дальше");
    assert.ok(prevLink, "Prev link must render on page 2 (offset === 20, pageSize === 20)");
    assert.equal(prevLink.href, "#ops");
    assert.equal(firstLink?.href, "#ops");
    assert.equal(nextLink?.href, "#ops?offset=40");

    // Partial offset (< PAGE_SIZE) still renders Prev clamped to offset 0
    await showOpsPanel(view, new URLSearchParams({offset: "10"}), {api, go: () => {}, pin: () => {}});
    const clampedPrev = view.querySelectorAll(".pager a").find(a => a.textContent === "Назад");
    assert.ok(clampedPrev);
    assert.equal(clampedPrev.href, "#ops");

    // Page 1 (offset === 0) hides Prev
    await showOpsPanel(view, new URLSearchParams(), {api, go: () => {}, pin: () => {}});
    assert.equal(view.querySelectorAll(".pager a").find(a => a.textContent === "Назад"), undefined);
  } finally {
    cleanup();
  }
});

test("vault-check shows Prev link on page 2 and clamps previous offset to >= 0", async () => {
  const cleanSync = {version: 1, complete: true, anomalies: 0, conflicts: 0, damaged: 0, orphans: 0, drift: 0, uncertain: 0, incompleteFields: []};
  const makeCheckApi = () => async () => ({
    status: "issues",
    scope: "vault",
    checkedAt: "2026-12-20T10:00:00Z",
    snapshot: "snap-1",
    sync: cleanSync,
    checked: {cards: 25, receipts: 0, originals: 0, rules: 0},
    issues: {
      items: Array.from({length: 10}, (_, i) => ({path: "Notes/a.md", line: i + 1, message: "Issue " + i})),
      total: 35,
      truncated: true,
    },
  });

  const runPage = async offset => {
    const view = makeElement("main");
    await showVaultCheck(view, new URLSearchParams({snapshot: "snap-1", offset: String(offset)}), {
      node: makeElement,
      section: () => makeElement("section"),
      pageHead: (...items) => makeElement("div", "head", String(items.length)),
      button: (label, cls, action) => Object.assign(makeElement("button", cls, label), {action}),
      link: (label, href) => Object.assign(makeElement("a", "", label), {href}),
      counted: n => String(n),
      rerun: () => {},
      pin: () => {},
      api: makeCheckApi(),
    });
    return view.querySelectorAll(".pager a");
  };

  // Page 2 (offset === pageSize === 10): Prev must render and point to offset 0
  const page2Links = await runPage(10);
  const prev2 = page2Links.find(a => a.textContent === "Назад");
  assert.ok(prev2, "Prev link must render on page 2 of vault-check");
  assert.equal(prev2.href, "#check?snapshot=snap-1");
  assert.equal(page2Links.find(a => a.textContent === "Дальше")?.href, "#check?snapshot=snap-1&offset=20");

  // Sub-page offset (offset === 5 < pageSize): Prev must render and clamp to 0 (never negative)
  const partialLinks = await runPage(5);
  const prevPartial = partialLinks.find(a => a.textContent === "Назад");
  assert.ok(prevPartial);
  assert.equal(prevPartial.href, "#check?snapshot=snap-1");

  // Page 3 (offset === 20): Prev points to offset 10
  const page3Links = await runPage(20);
  assert.equal(page3Links.find(a => a.textContent === "Назад")?.href, "#check?snapshot=snap-1&offset=10");

  // Page 1 (offset === 0): Prev is hidden
  const page1Links = await runPage(0);
  assert.equal(page1Links.find(a => a.textContent === "Назад"), undefined);
});

test("overview-attention renders inbox_batch via draftKindLabel, labels ops via opCommandLabel, and queries ops via fetchOps", async () => {
  const cleanSync = {version: 1, complete: true, anomalies: 0, conflicts: 0, damaged: 0, orphans: 0, drift: 0, uncertain: 0, incompleteFields: []};
  const requestedUrls = [];
  const ui = makeUI({});
  const panel = renderOverviewAttention(ui, async url => {
    requestedUrls.push(url);
    if (url === "overview/attention") {
      return {
        inboxNew: 0,
        inboxQuestions: 0,
        ganttFeedback: 0,
        upcoming: [],
        lastCheck: {snapshot: "s1", status: "ok", scope: "vault", issuesTotal: 0, sync: cleanSync},
        snapshotReadError: null,
        pendingDrafts: {
          count: 3,
          conflicts: 0,
          draftReadError: null,
          items: [
            {draftId: "d-batch", kind: "inbox_batch", status: "validated"},
            {draftId: "d-redacted", kind: "inbox_batch", intent: "Private intent", redacted: true, status: "open"},
            {draftId: "d-weekly", kind: "weekly_review", status: "open"},
          ],
        },
      };
    }
    return {
      items: [
        {opId: "op-1", seq: 11, command: "close_with_cascade", status: "COMMITTED"},
        {opId: "op-2", seq: 12, command: "ops.undo", status: "COMMITTED"},
        {opId: "op-3", seq: 13, command: "custom_cmd", summary: {label: "Пользовательская метка"}, status: "COMMITTED"},
      ],
      needsRecovery: false,
    };
  });
  await flush();

  // fetchOps produces canonical query with limit, offset, and personal
  assert.ok(requestedUrls.includes("ops?limit=5&offset=0&personal=1"), `Expected fetchOps URL, got: ${requestedUrls.join(", ")}`);

  const batchLink = panel.querySelector('a[href="#drafts?draftId=d-batch"]');
  assert.ok(batchLink);
  assert.equal(batchLink.textContent, draftKindLabel({kind: "inbox_batch"}));
  assert.equal(batchLink.textContent, "Пакет Входящих");

  const redactedLink = panel.querySelector('a[href="#drafts?draftId=d-redacted"]');
  assert.ok(redactedLink);
  assert.equal(redactedLink.textContent, "Пакет Входящих");
  assert.ok(!redactedLink.textContent.includes("Private intent"));

  const weeklyLink = panel.querySelector('a[href="#drafts?draftId=d-weekly"]');
  assert.equal(weeklyLink?.textContent, "Недельный обзор");

  assert.equal(panel.querySelector('a[href="#ops?opId=op-1"]')?.textContent, "#11 · Каскадное закрытие");
  assert.equal(panel.querySelector('a[href="#ops?opId=op-2"]')?.textContent, "#12 · Отмена операции");
  assert.equal(panel.querySelector('a[href="#ops?opId=op-3"]')?.textContent, "#13 · Пользовательская метка");
});

test("gantt-toolbar removes dead #gantt?id= fallback and routes carryover via canonical #plan/<id>", async () => {
  const toolbarSource = await readFile(path.join(REPO_ROOT, "second_brain", "web", "gantt", "gantt-toolbar.js"), "utf8");
  assert.equal(toolbarSource.includes("#gantt?id="), false, "Dead #gantt?id= route fallback must not exist");
  assert.equal(toolbarSource.includes("#gantt?"), false, "No #gantt? hash route should exist in gantt-toolbar.js");

  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/q4-2026"});
  try {
    const navigated = [];
    const board = {objectives: [{id: "g1", title: "Goal 1", results: [{id: "kr1", title: "KR 1", taskIds: []}]}], items: []};
    const ui = makeUI(doc, {
      go: href => navigated.push(href),
      api: async (endpoint, payload) => {
        if (endpoint.startsWith("plan/okr-board")) return board;
        if (endpoint === "plans") return {items: []};
        if (endpoint === "plan/carryover" && payload.preview) {
          return {token: "tok-1", counts: {objectives: 1, results: 1, tasks: 0}};
        }
        return {targetPlanId: "plan/2027-Q1", id: "plan/2027-Q1", applied: true};
      },
    });
    const makeLayerController = () => ({
      layerButton: doc.createElement("button"),
      layerPanel: doc.createElement("div"),
      syncPicker: () => {},
      isDisplayCustomized: () => false,
      arrangePicker: () => {},
    });
    const baseCtx = {
      ui,
      projectView: false,
      mode: "chart",
      setMode: () => {},
      grouping: "okr",
      inspectorDock: "right",
      isBusy: () => false,
      isDialogOpen: () => false,
      onUpdateChart: fn => fn(),
      onSetSelected: () => {},
      onRefreshAfterEdit: () => {},
      getScope: () => "",
      setScope: () => {},
      folded: new Set(),
      getSelected: () => null,
      isGroupSelection: () => false,
      hasVisibleSelection: () => false,
      onChoose: () => {},
      onDrawInspector: () => {},
      chartURL: () => "#plan/q4-2026",
      period: {start: 20819, size: 90, zoom: "quarter"},
      setPeriod: () => {},
      fit: {start: 20819, size: 90},
      today: 20830,
      archive: null,
      cursorLabel: "Сегодня",
    };

    // 1. Active plan toolbar carryover without ctx.urlFor -> canonical #plan/<encoded>
    const activeToolbar = buildGanttToolbar({
      ...baseCtx,
      plan: {id: "q4-2026", title: "Q4 2026", period: "2026-Q4", status: "active", revision: "rev-1", objectives: [], tree: [], items: []},
      closed: false,
      presenting: false,
      layerController: makeLayerController(),
    });
    const addSelect = activeToolbar.controls.querySelector("select.gantt-create-select");
    addSelect.value = "carryover";
    addSelect.dispatch("change");
    await flush();
    const form1 = doc.body.querySelector("form.kr-carryover-modal");
    await form1.trigger("submit");
    await form1.querySelector("button.button-primary").click();
    assert.equal(navigated.at(-1), "#plan/plan%2F2027-Q1");

    // 2. Closed plan toolbar carryover without ctx.urlFor in presenting mode -> #plan/<encoded>?present=1
    const closedToolbar = buildGanttToolbar({
      ...baseCtx,
      plan: {id: "q4-2026", title: "Q4 2026", period: "2026-Q4", status: "closed", revision: "rev-1", objectives: [], tree: [], items: []},
      closed: true,
      presenting: true,
      layerController: makeLayerController(),
    });
    const carryBtn = [...closedToolbar.controls.querySelectorAll("button")].find(b => b.textContent.includes("Подготовить следующий квартал"));
    assert.ok(carryBtn);
    carryBtn.click();
    await flush();
    const form2 = doc.body.querySelector("form.kr-carryover-modal");
    await form2.trigger("submit");
    await form2.querySelector("button.button-primary").click();
    assert.equal(navigated.at(-1), "#plan/plan%2F2027-Q1?present=1");
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("isFinishedTask classifies tasks via structural and normalized fields without Russian status hardcodes", async () => {
  const modalSource = await readFile(path.join(REPO_ROOT, "second_brain", "web", "gantt", "gantt-carryover-modal.js"), "utf8");
  const statusHeader = modalSource.slice(0, modalSource.indexOf("function defaultPeriodTitle"));
  for (const literal of ["выполнена", "завершена", "отменена", "в архиве"]) {
    assert.equal(statusHeader.includes(literal), false, `Russian status hardcode "${literal}" must be removed`);
  }

  // Active / non-terminal tasks -> false
  assert.equal(isFinishedTask(null), false);
  assert.equal(isFinishedTask(undefined), false);
  assert.equal(isFinishedTask({}), false);
  assert.equal(isFinishedTask({id: "a1", statusGroup: "active", terminalState: null, due: "2026-10-15"}), false);
  assert.equal(isFinishedTask({id: "a2", status: "in_progress", statusGroup: "active"}), false);
  assert.equal(isFinishedTask({id: "a3", status: "выполнена"}), false);
  assert.equal(isFinishedTask({id: "a4", status: "завершена"}), false);
  assert.equal(isFinishedTask({id: "a5", status: "отменена"}), false);
  assert.equal(isFinishedTask({id: "a6", status: "в архиве"}), false);

  // Completed / cancelled / archived via structural & normalized fields -> true
  assert.equal(isFinishedTask({id: "c1", completed: "2026-12-02"}), true);
  assert.equal(isFinishedTask({id: "c2", archived: true}), true);
  assert.equal(isFinishedTask({id: "c3", statusGroup: "done"}), true);
  assert.equal(isFinishedTask({id: "c4", statusGroup: "completed"}), true);
  assert.equal(isFinishedTask({id: "c5", statusGroup: "cancelled"}), true);
  assert.equal(isFinishedTask({id: "c6", statusGroup: "archived"}), true);
  assert.equal(isFinishedTask({id: "c7", statusGroup: "done", status: "выполнена"}), true);
  assert.equal(isFinishedTask({id: "c8", terminalState: {kind: "finished", source: "status", rawStatus: "выполнена"}}), true);
  assert.equal(isFinishedTask({id: "c9", terminalState: {kind: "completion", source: "completed"}}), true);
  assert.equal(isFinishedTask({id: "c10", terminalState: {kind: "closed", source: "status"}}), true);
  assert.equal(isFinishedTask({id: "c11", terminalState: {kind: "cancelled", source: "resolution"}}), true);
  assert.equal(isFinishedTask({id: "c12", terminalState: "completion"}), true);
  assert.equal(isFinishedTask({id: "c13", resolution: "cancelled"}), true);
  assert.equal(isFinishedTask({id: "c14", resolution: {status: "cancelled"}}), true);
  assert.equal(isFinishedTask({id: "c15", resolution: {status: "accepted_by_stakeholder"}}), true);
  assert.equal(isFinishedTask({id: "c16", resolutionStatus: "cancelled"}), true);
  assert.equal(isFinishedTask({id: "c17", resolutionStatus: "accepted_by_stakeholder"}), true);
  assert.equal(isFinishedTask({id: "c18", path: "Archive/Tasks/done.md"}), true);
  assert.equal(isFinishedTask({id: "c19", status: "completed"}), true);
  assert.equal(isFinishedTask({id: "c20", status: "DONE"}), true);
  assert.equal(isFinishedTask({id: "c21", status: "finished"}), true);
  assert.equal(isFinishedTask({id: "c22", status: "closed"}), true);
  assert.equal(isFinishedTask({id: "c23", status: "cancelled"}), true);
  assert.equal(isFinishedTask({id: "c24", status: "canceled"}), true);
  assert.equal(isFinishedTask({id: "c25", status: "archived"}), true);
});
