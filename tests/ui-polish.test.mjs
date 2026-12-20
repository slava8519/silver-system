import assert from "node:assert/strict";
import test from "node:test";

import {
  THEME_STORAGE_KEY,
  applyTheme,
  mountThemeSwitch,
  nextThemeMode,
  readThemePreference,
  resolvedDark,
  writeThemePreference
} from "../second_brain/web/shared/theme.js";
import {showToast} from "../second_brain/web/shared/toast.js";
import {
  filterQuickCommands,
  mountCommandPalette,
  quickCommands,
  searchResultRoute
} from "../second_brain/web/app/command-palette.js";
import {buildAttentionModel, renderOverviewAttention} from "../second_brain/web/overview/overview-attention.js";
import {createDocument, createMemoryStorage, installDOM, makeElement, makeUI} from "./helpers/dom-fake.mjs";
import {editorDialogOpen, leaveEditor, openEditorDialog} from "../second_brain/web/shared/editor-dialog.js";

test("theme helpers cycle modes, persist preferences, and update document metadata", () => {
  const storage = createMemoryStorage();
  const store = storage.map;
  assert.equal(readThemePreference(storage), "auto");
  assert.equal(nextThemeMode("auto"), "light");
  assert.equal(nextThemeMode("light"), "dark");
  assert.equal(nextThemeMode("dark"), "auto");

  writeThemePreference("dark", storage);
  assert.equal(store.get(THEME_STORAGE_KEY), "dark");
  assert.equal(readThemePreference(storage), "dark");

  const meta = makeElement("meta");
  meta.setAttribute("name", "theme-color");
  const doc = createDocument();
  doc.head.append(meta);
  const darkRes = applyTheme("dark", doc, () => ({matches: false}));
  assert.deepEqual(darkRes, {mode: "dark", dark: true});
  assert.equal(doc.documentElement.dataset.theme, "dark");
  assert.equal(doc.documentElement.dataset.resolvedTheme, "dark");
  assert.equal(meta.getAttribute("content"), "#141916");

  const lightRes = applyTheme("light", doc, () => ({matches: true}));
  assert.deepEqual(lightRes, {mode: "light", dark: false});
  assert.equal(doc.documentElement.dataset.theme, "light");
  assert.equal(doc.documentElement.dataset.resolvedTheme, "light");
  assert.equal(meta.getAttribute("content"), "#f8f8f3");

  writeThemePreference("auto", storage);
  assert.equal(store.has(THEME_STORAGE_KEY), false);
  const autoDark = applyTheme("auto", doc, () => ({matches: true}));
  assert.deepEqual(autoDark, {mode: "auto", dark: true});
  assert.equal("theme" in doc.documentElement.dataset, false);
  assert.equal(doc.documentElement.dataset.resolvedTheme, "dark");
  const autoLight = applyTheme("auto", doc, () => ({matches: false}));
  assert.deepEqual(autoLight, {mode: "auto", dark: false});
  assert.equal("theme" in doc.documentElement.dataset, false);
  assert.equal(doc.documentElement.dataset.resolvedTheme, "light");
  assert.equal(resolvedDark("auto", () => ({matches: false})), false);

  const prevStorage = globalThis.localStorage;
  const prevDoc = globalThis.document;
  globalThis.localStorage = storage;
  globalThis.document = doc;
  try {
    const host = makeElement("div");
    const ui = makeUI(doc);
    const control = mountThemeSwitch(host, ui);
    assert.equal(control.getMode(), "auto");
    assert.equal(control.toggle(), "light");
    assert.equal(control.toggle(), "dark");
    assert.equal(control.toggle(), "auto");
  } finally {
    globalThis.localStorage = prevStorage;
    globalThis.document = prevDoc;
  }

  const prevLocalDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  try {
    Object.defineProperty(globalThis, "localStorage", {
      get() { throw new DOMException("Access denied", "SecurityError"); },
      configurable: true,
    });
    assert.equal(readThemePreference(), "auto");
    assert.equal(writeThemePreference("dark"), "dark");
  } finally {
    if (prevLocalDesc) Object.defineProperty(globalThis, "localStorage", prevLocalDesc);
    else delete globalThis.localStorage;
  }
});

test("searchResultRoute maps every unified search type to its exact destination", () => {
  assert.deepEqual(
    searchResultRoute({type: "direction", id: "dir-1", start: 4}),
    {href: "#record/dir-1?line=4", external: false, kindLabel: "Направление"}
  );
  assert.deepEqual(
    searchResultRoute({type: "project", id: "proj-1", start: 7}),
    {href: "#record/proj-1?line=7", external: false, kindLabel: "Проект"}
  );
  assert.deepEqual(
    searchResultRoute({type: "task", id: "t-1", planId: "p-1", start: 3}),
    {href: "#plan/p-1?task=t-1", external: false, kindLabel: "Задача"}
  );
  assert.deepEqual(
    searchResultRoute({type: "task", id: "t-2", projectId: "proj-9", start: 2}),
    {href: "#project-gantt/proj-9?task=t-2", external: false, kindLabel: "Задача"}
  );
  assert.deepEqual(
    searchResultRoute({type: "task", id: "t-3", start: 5, ref: "abcd"}),
    {href: "/source/t-3?kind=task&line=5&ref=abcd#cited-line", external: true, kindLabel: "Задача"}
  );
  assert.deepEqual(
    searchResultRoute({type: "task", id: "t-3", start: 5}),
    {href: "#offplan-gantt?standalone=1&completed=1&selected=task%2Ft-3", external: false, kindLabel: "Задача"}
  );
  assert.deepEqual(
    searchResultRoute({type: "plan", id: "plan-1"}),
    {href: "#plan/plan-1", external: false, kindLabel: "План"}
  );
  assert.deepEqual(
    searchResultRoute({type: "person", id: "per-1"}),
    {href: "#person/per-1", external: false, kindLabel: "Человек"}
  );
  assert.deepEqual(
    searchResultRoute({type: "team", id: "t+1", path: "People/Group.md"}),
    {href: "#people?team=t%2B1", external: false, kindLabel: "Команда"}
  );
  assert.deepEqual(
    searchResultRoute({type: "key_result", id: "r1"}),
    {href: "#okr/r1", external: false, kindLabel: "Ключевой результат"}
  );
  assert.deepEqual(
    searchResultRoute({type: "objective", id: "o1", planId: "p1"}),
    {href: "#plan/p1?row=objective%2Fo1", external: false, kindLabel: "Цель"}
  );
  assert.deepEqual(
    searchResultRoute({type: "gantt_group", id: "g1", groupKey: "direction/d1", planId: "p1"}),
    {href: "#plan/p1?row=group%2Fdirection%2Fd1", external: false, kindLabel: "Группа плана"}
  );
  assert.deepEqual(
    searchResultRoute({type: "report_issue", id: "rep-1"}),
    {href: "#reports/issue?id=rep-1", external: false, kindLabel: "Отчёт"}
  );
  assert.deepEqual(
    searchResultRoute({type: "inbox", path: "Inbox/call.md"}),
    {href: "#inbox?path=Inbox%2Fcall.md", external: false, kindLabel: "Входящие"}
  );
  assert.deepEqual(
    searchResultRoute({type: "inbox", path: "Inbox/call.md", start: 67}),
    {href: "#inbox?path=Inbox%2Fcall.md&line=67", external: false, kindLabel: "Входящие"}
  );
  const sha = "a".repeat(64);
  assert.deepEqual(
    searchResultRoute({type: "original", path: `Sources/Originals/${sha}.md`, start: 12}),
    {href: `/original/${sha}?start=12`, external: true, kindLabel: "Оригинал"}
  );
  assert.deepEqual(
    searchResultRoute({type: "markdown", path: "Notes/plain.md", start: 9}),
    {href: "#record?path=Notes%2Fplain.md&line=9", external: false, kindLabel: "Markdown"}
  );
});

test("command palette filters quick commands, queries /api/search, and navigates on Enter", async () => {
  const cmds = quickCommands({go() {}, onToggleTheme() {}});
  assert.ok(filterQuickCommands(cmds, "отчеты").some(c => c.id === "nav-reports"));
  assert.ok(filterQuickCommands(cmds, "тема").some(c => c.id === "act-theme"));

  const doc = createDocument();
  const ui = makeUI(doc);
  const container = makeElement("div");
  container.ownerDocument = doc;
  const navigated = [];
  let themeToggled = 0;
  const palette = mountCommandPalette(container, {
    ...ui,
    go: href => navigated.push(href),
    onToggleTheme: () => { themeToggled += 1; },
    api: async path => {
      assert.ok(path.startsWith("search?"));
      return {
        items: [
          {type: "task", id: "task-9", planId: "plan-q4", planTitle: "Q4", title: "Проверить бэкап", path: "Tasks/backup.md", start: 6, text: "Сверить восстановление"}
        ]
      };
    }
  });

  // Open via Cmd+K
  const input = palette.dialog.querySelector("input");
  assert.equal(input.getAttribute("aria-expanded"), "false");
  doc.dispatch("keydown", {key: "k", code: "KeyK", metaKey: true});
  assert.equal(palette.dialog.open, true);
  assert.equal(input.getAttribute("aria-expanded"), "true");
  for (const group of palette.dialog.querySelector(".palette-results").children) {
    assert.equal(group.getAttribute("role"), "group");
    assert.equal(group.getAttribute("aria-labelledby"), group.firstElementChild.id);
  }

  // Run search and press Enter on first result
  await palette.runQuery("бэкап");
  palette.dialog.dispatch("keydown", {key: "Enter"});
  assert.equal(palette.dialog.open, false);
  assert.deepEqual(navigated, ["#plan/plan-q4?task=task-9"]);

  // Reopen, filter theme command, execute via Enter
  palette.open();
  await palette.runQuery("т");
  palette.dialog.dispatch("keydown", {key: "Enter"});
  assert.equal(palette.dialog.open, false);
  assert.equal(themeToggled, 0); // first match for "т" is a section or command; explicitly test "тема"
  palette.open();
  await palette.runQuery("");
  const allOptions = palette.dialog.querySelectorAll(".palette-option");
  assert.ok(allOptions.length >= 11);
  palette.dialog.dispatch("keydown", {key: "Escape"});
  assert.equal(palette.dialog.open, false);
  palette.open();
  palette.dialog.dispatch("cancel");
  assert.equal(input.getAttribute("aria-expanded"), "false");
  palette.open();
  palette.dialog.open = false;
  palette.dialog.dispatch("close");
  assert.equal(input.getAttribute("aria-expanded"), "false");
  assert.equal(input.hasAttribute("aria-activedescendant"), false);
});

test("attention dashboard builds urgent signals, upcoming tasks, and calm state", async () => {
  const busy = buildAttentionModel({
    inboxNew: 2,
    inboxQuestions: 1,
    ganttFeedback: 4,
    feedbackPlanId: "plan-1",
    upcoming: [
      {id: "t1", title: "Релиз", kind: "milestone", planId: "plan-1", planTitle: "Q4", due: "2026-12-01", state: "overdue"},
      {id: "t2", title: "Нагрузка", kind: "task", planId: "plan-1", planTitle: "Q4", due: "2026-12-10", forecast: "2026-12-15", state: "delay"}
    ],
    lastCheck: {snapshot: "abc", issuesTotal: 3}
  });
  assert.equal(busy.calm, false);
  assert.equal(busy.signals.length, 4);
  assert.equal(busy.upcoming[0].href, "#plan/plan-1?task=t1");
  assert.equal(busy.upcoming[0].badge, "Просрочено");
  assert.equal(busy.upcoming[1].badge, "Сдвиг");

  const cleanSync = {version: 1, complete: true, anomalies: 0, conflicts: 0, damaged: 0, orphans: 0, drift: 0, uncertain: 0, incompleteFields: []};
  const baseCalm = {
    inboxNew: 0,
    inboxQuestions: 0,
    ganttFeedback: 0,
    upcoming: [],
    lastCheck: {snapshot: "ok1", status: "ok", scope: "vault", issuesTotal: 0, sync: cleanSync},
    snapshotReadError: null
  };
  const calm = buildAttentionModel(baseCalm);
  assert.equal(calm.calm, true);
  assert.equal(calm.signals.find(s => s.kind === "check").valueText, "ОК");

  // calm === false for absent, legacy, incomplete, partial-scope, or unreadable check snapshots
  assert.equal(buildAttentionModel({...baseCalm, lastCheck: null}).calm, false);
  assert.equal(buildAttentionModel({...baseCalm, lastCheck: {...baseCalm.lastCheck, sync: null}}).calm, false);
  assert.equal(buildAttentionModel({...baseCalm, lastCheck: {...baseCalm.lastCheck, sync: {...cleanSync, complete: false}}}).calm, false);
  assert.equal(buildAttentionModel({...baseCalm, lastCheck: {...baseCalm.lastCheck, scope: "source"}}).calm, false);
  assert.equal(buildAttentionModel({...baseCalm, lastCheck: {...baseCalm.lastCheck, status: "incomplete"}}).calm, false);
  assert.equal(buildAttentionModel({...baseCalm, snapshotReadError: "Ошибка чтения"}).calm, false);

  const dirArchive = buildAttentionModel({
    inboxNew: 0, inboxQuestions: 0, ganttFeedback: 0, directionsNeedArchive: 2, archiveDirectionId: "dir-it",
    upcoming: [], lastCheck: null
  });
  assert.equal(dirArchive.calm, false);
  assert.equal(dirArchive.signals.length, 1);
  assert.equal(dirArchive.signals[0].kind, "direction_archive");
  assert.equal(dirArchive.signals[0].href, "#record/dir-it?view=full");
  assert.equal(searchResultRoute({type: "direction_history", path: "Archive/DirectionHistory/dir-it/2026-11-a.md", start: 4}).kindLabel, "Архив направления");

  const ui = makeUI({});
  const panel = renderOverviewAttention(ui, async () => ({
    inboxNew: 1, inboxQuestions: 0, ganttFeedback: 0, upcoming: [], primaryPlanId: "p-main", lastCheck: null
  }));
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.ok(panel.querySelectorAll(".attention-signal").length === 1);
});

test("showToast renders non-blocking toasts, caps stack at 3, and dismisses cleanly", () => {
  const doc = createDocument();
  const body = doc.body;
  const t1 = showToast("Первое", {kind: "ok", duration: 0, doc});
  showToast("Второе", {duration: 0, doc});
  showToast("Третье", {duration: 0, doc});
  const t4 = showToast("Четвёртое", {kind: "error", duration: 0, doc});
  const stack = body.children[0];
  assert.equal(stack.className, "toast-stack");
  assert.equal(stack.children.length, 3);
  assert.equal(t1.element.isConnected, false);
  assert.equal(t4.element.getAttribute("role"), "alert");
  t4.dismiss();
  assert.equal(stack.children.length, 2);
});

test("partial attention never shows the calm message and offers current diagnostics", async () => {
  const data = {complete:false, incompleteFields:["ganttFeedback", "upcoming"], inboxNew:0,
    inboxQuestions:0, ganttFeedback:0, upcoming:[], lastCheck:{snapshot:"old", issuesTotal:0}};
  const model = buildAttentionModel(data);
  assert.equal(model.calm, false);
  const known = buildAttentionModel({...data, ganttFeedback: 2});
  assert.equal(known.signals.find(signal => signal.kind === "feedback").valueText, "≥ 2");
  const panel = renderOverviewAttention(makeUI({}), async () => data);
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(panel.querySelector('a[href="#check"]'));
  assert.ok(panel.querySelector('[role="status"]'));
  assert.equal(panel.querySelector(".attention-calm"), null);
});

test("command palette trigger syncs disabled/aria-disabled with open editor dialog and shows toast feedback", () => {
  const {doc, win, flushMutations, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#overview"});
  try {
    const container = doc.createElement("div");
    doc.body.append(container);
    const palette = mountCommandPalette(container, {
      ...makeUI(doc),
      go: () => {},
      api: async () => ({items: []}),
    });
    assert.equal(palette.trigger.disabled, false);
    assert.equal(palette.trigger.getAttribute("aria-disabled"), null);

    const session = openEditorDialog({title: "Правка", content: doc.createElement("form")});
    flushMutations();
    assert.equal(palette.trigger.disabled, true);
    assert.equal(palette.trigger.getAttribute("aria-disabled"), "true");

    doc.dispatch("keydown", {key: "k", code: "KeyK", metaKey: true});
    assert.equal(palette.dialog.open, false);
    const toasts = [...doc.body.querySelectorAll(".toast-text")].map(el => el.textContent);
    assert.ok(toasts.some(text => text.includes("Редактор уже открыт.")));

    palette.open();
    assert.equal(palette.dialog.open, false);

    session.close();
    flushMutations();
    assert.equal(palette.trigger.disabled, false);
    assert.equal(palette.trigger.getAttribute("aria-disabled"), null);

    win.dispatchEvent({type: "hashchange"});
    assert.equal(palette.trigger.disabled, false);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});
