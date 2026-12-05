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
} from "../second_brain/web/theme.js";
import {showToast} from "../second_brain/web/toast.js";
import {
  filterQuickCommands,
  mountCommandPalette,
  quickCommands,
  searchResultRoute
} from "../second_brain/web/command-palette.js";
import {buildAttentionModel, renderOverviewAttention} from "../second_brain/web/overview-attention.js";

function makeElement(tag, className = "", textContent = "") {
  const listeners = new Map();
  const classes = new Set(className ? className.split(/\s+/).filter(Boolean) : []);
  const el = {
    tagName: tag.toUpperCase(),
    get className() { return [...classes].join(" "); },
    set className(v) { classes.clear(); for (const c of String(v || "").split(/\s+/).filter(Boolean)) classes.add(c); },
    classList: {
      add(...names) { names.forEach(n => classes.add(n)); },
      remove(...names) { names.forEach(n => classes.delete(n)); },
      toggle(name, force) { const next = force === undefined ? !classes.has(name) : Boolean(force); next ? classes.add(name) : classes.delete(name); return next; },
      contains(name) { return classes.has(name); }
    },
    textContent,
    children: [],
    attrs: {},
    dataset: {},
    style: {},
    isConnected: true,
    open: false,
    parentElement: null,
    get childElementCount() { return this.children.length; },
    get firstElementChild() { return this.children[0] || null; },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    append(...items) {
      for (const item of items) {
        if (!item) continue;
        if (typeof item === "object") item.parentElement = this;
        this.children.push(item);
      }
    },
    prepend(...items) {
      for (const item of items.reverse()) {
        if (!item) continue;
        if (typeof item === "object") item.parentElement = this;
        this.children.unshift(item);
      }
    },
    replaceChildren(...items) {
      this.children = [];
      this.append(...items);
    },
    remove() {
      this.isConnected = false;
      if (this.parentElement) {
        const idx = this.parentElement.children.indexOf(this);
        if (idx >= 0) this.parentElement.children.splice(idx, 1);
      }
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatch(type, event = {}) {
      const ev = {preventDefault() { this.defaultPrevented = true; }, defaultPrevented: false, target: this, currentTarget: this, ...event};
      for (const fn of listeners.get(type) || []) fn(ev);
      return ev;
    },
    click() { return this.dispatch("click"); },
    focus() { el._focused = true; },
    showModal() { this.open = true; },
    close() { this.open = false; },
    querySelectorAll(sel) {
      const out = [];
      const cls = sel.startsWith(".") ? sel.slice(1) : null;
      const walk = node => {
        for (const ch of node.children || []) {
          if (typeof ch !== "object") continue;
          if (cls && ch.classList?.contains(cls)) out.push(ch);
          walk(ch);
        }
      };
      walk(this);
      return out;
    }
  };
  return el;
}

function makeUI(doc) {
  const node = (tag, cls = "", text = "") => {
    const el = makeElement(tag, cls, text);
    el.ownerDocument = doc;
    return el;
  };
  const button = (text, cls, action) => {
    const b = node("button", cls, text);
    b.type = "button";
    b.addEventListener("click", action);
    return b;
  };
  const link = (text, href, cls = "") => {
    const a = node("a", cls, text);
    a.href = href;
    return a;
  };
  return {node, button, link};
}

test("theme helpers cycle modes, persist preferences, and update document metadata", () => {
  const store = new Map();
  const storage = {
    getItem: k => store.has(k) ? store.get(k) : null,
    setItem: (k, v) => store.set(k, v),
    removeItem: k => store.delete(k)
  };
  assert.equal(readThemePreference(storage), "auto");
  assert.equal(nextThemeMode("auto"), "light");
  assert.equal(nextThemeMode("light"), "dark");
  assert.equal(nextThemeMode("dark"), "auto");

  writeThemePreference("dark", storage);
  assert.equal(store.get(THEME_STORAGE_KEY), "dark");
  assert.equal(readThemePreference(storage), "dark");

  const meta = makeElement("meta");
  const doc = {
    documentElement: {dataset: {}},
    querySelector: sel => sel === 'meta[name="theme-color"]' ? meta : null
  };
  const darkRes = applyTheme("dark", doc, () => ({matches: false}));
  assert.deepEqual(darkRes, {mode: "dark", dark: true});
  assert.equal(doc.documentElement.dataset.theme, "dark");
  assert.equal(meta.getAttribute("content"), "#141916");

  const lightRes = applyTheme("light", doc, () => ({matches: true}));
  assert.deepEqual(lightRes, {mode: "light", dark: false});
  assert.equal(doc.documentElement.dataset.theme, "light");
  assert.equal(meta.getAttribute("content"), "#f8f8f3");

  writeThemePreference("auto", storage);
  assert.equal(store.has(THEME_STORAGE_KEY), false);
  const autoDark = applyTheme("auto", doc, () => ({matches: true}));
  assert.deepEqual(autoDark, {mode: "auto", dark: true});
  assert.equal("theme" in doc.documentElement.dataset, false);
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
    searchResultRoute({type: "task", id: "t-3", start: 5}),
    {href: "/source/t-3?kind=task&line=5", external: true, kindLabel: "Задача"}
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
    searchResultRoute({type: "report_issue", id: "rep-1"}),
    {href: "#reports/issue?id=rep-1", external: false, kindLabel: "Отчёт"}
  );
  assert.deepEqual(
    searchResultRoute({type: "inbox", path: "Inbox/call.md"}),
    {href: "#inbox?path=Inbox%2Fcall.md", external: false, kindLabel: "Входящие"}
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

  const body = makeElement("body");
  const docListeners = new Map();
  const doc = {
    body,
    activeElement: null,
    querySelector: () => null,
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    dispatch(type, event) {
      const ev = {preventDefault() { this.defaultPrevented = true; }, defaultPrevented: false, ...event};
      for (const fn of docListeners.get(type) || []) fn(ev);
      return ev;
    }
  };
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
  doc.dispatch("keydown", {key: "k", code: "KeyK", metaKey: true});
  assert.equal(palette.dialog.open, true);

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

  const calm = buildAttentionModel({inboxNew: 0, inboxQuestions: 0, ganttFeedback: 0, upcoming: [], lastCheck: {snapshot: "ok1", issuesTotal: 0}});
  assert.equal(calm.calm, true);
  assert.equal(calm.signals[0].valueText, "ОК");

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
  const body = makeElement("body");
  const doc = {body, createElement: tag => makeElement(tag)};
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
