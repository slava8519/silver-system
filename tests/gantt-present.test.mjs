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
} from "../second_brain/web/gantt.js";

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

function createHarness({initialHref = "http://127.0.0.1:8765/#plan/q1", clipboardImpl} = {}) {
  class ClassList {
    constructor() { this.set = new Set(); }
    add(...names) { for (const n of names) this.set.add(n); }
    remove(...names) { for (const n of names) this.set.delete(n); }
    toggle(name, force) {
      const next = force === undefined ? !this.set.has(name) : Boolean(force);
      if (next) this.set.add(name); else this.set.delete(name);
      return next;
    }
    contains(name) { return this.set.has(name); }
  }
  class FakeElement {
    constructor(tag, cls = "", text) {
      this.tagName = tag.toUpperCase();
      this.className = cls;
      this.classList = new ClassList();
      for (const name of String(cls).split(/\s+/).filter(Boolean)) this.classList.add(name);
      this.children = [];
      this.attributes = {};
      this.dataset = {};
      this.style = {setProperty() {}};
      this.listeners = new Map();
      this.parentNode = null;
      this.parentElement = null;
      this.isConnected = false;
      this.hidden = false;
      this.disabled = false;
      this.value = "";
      this.popoverOpen = false;
      this.scrollTop = 0;
      this.scrollLeft = 0;
      this.offsetWidth = 100;
      this.clientWidth = 800;
      this.scrollWidth = 800;
      if (text !== undefined) this.textContent = String(text);
    }
    set textContent(v) { this.children = [String(v)]; }
    get textContent() { return this.children.map(c => typeof c === "string" ? c : c.textContent).join(""); }
    get childNodes() { return this.children.map(c => typeof c === "string" ? {nodeType: 3, textContent: c} : c); }
    get childElementCount() { return this.children.filter(c => c instanceof FakeElement).length; }
    get firstElementChild() { return this.children.find(c => c instanceof FakeElement) || null; }
    get lastElementChild() { return this.children.filter(c => c instanceof FakeElement).at(-1) || null; }
    get nextElementSibling() {
      if (!this.parentElement) return null;
      const elems = this.parentElement.children.filter(c => c instanceof FakeElement);
      return elems[elems.indexOf(this) + 1] || null;
    }
    setAttribute(k, v) {
      this.attributes[k] = String(v);
      if (k === "class") {
        this.className = String(v);
        this.classList = new ClassList();
        for (const n of this.className.split(/\s+/).filter(Boolean)) this.classList.add(n);
      }
    }
    getAttribute(k) { return this.attributes[k] ?? null; }
    append(...items) {
      for (const item of items) {
        if (item == null) continue;
        if (item instanceof FakeElement) {
          item.remove();
          item.parentNode = this;
          item.parentElement = this;
          item._setConnected(this.isConnected);
        }
        this.children.push(item);
      }
    }
    prepend(...items) {
      for (const item of [...items].reverse()) {
        if (item == null) continue;
        if (item instanceof FakeElement) {
          item.remove();
          item.parentNode = this;
          item.parentElement = this;
          item._setConnected(this.isConnected);
        }
        this.children.unshift(item);
      }
    }
    after(...items) {
      if (!this.parentElement) return;
      const idx = this.parentElement.children.indexOf(this);
      const added = [];
      for (const item of items) {
        if (item instanceof FakeElement) {
          item.remove();
          item.parentNode = this.parentElement;
          item.parentElement = this.parentElement;
          item._setConnected(this.parentElement.isConnected);
        }
        added.push(item);
      }
      this.parentElement.children.splice(idx + 1, 0, ...added);
    }
    remove() {
      if (this.parentElement) {
        const idx = this.parentElement.children.indexOf(this);
        if (idx >= 0) this.parentElement.children.splice(idx, 1);
      }
      this.parentNode = null;
      this.parentElement = null;
      this._setConnected(false);
    }
    replaceChildren(...items) {
      for (const child of [...this.children]) {
        if (child instanceof FakeElement) {
          child.parentNode = null;
          child.parentElement = null;
          child._setConnected(false);
        }
      }
      this.children = [];
      this.append(...items);
    }
    _setConnected(connected) {
      this.isConnected = connected;
      for (const child of this.children) {
        if (child instanceof FakeElement) child._setConnected(connected);
      }
    }
    addEventListener(type, fn, options) {
      if (options?.signal?.aborted) return;
      if (!this.listeners.has(type)) this.listeners.set(type, new Set());
      this.listeners.get(type).add(fn);
      options?.signal?.addEventListener("abort", () => this.listeners.get(type)?.delete(fn), {once: true});
    }
    removeEventListener(type, fn) { this.listeners.get(type)?.delete(fn); }
    dispatchEvent(event) {
      event.target ??= this;
      let cur = this;
      while (cur) {
        event.currentTarget = cur;
        for (const fn of [...(cur.listeners.get(event.type) || [])]) fn(event);
        cur = cur.parentElement;
      }
      return !event.defaultPrevented;
    }
    click() {
      const event = {type: "click", detail: 1, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }};
      this.dispatchEvent(event);
    }
    focus() { doc.activeElement = this; }
    select() {}
    setSelectionRange() {}
    scrollIntoView() {}
    getBoundingClientRect() { return {left: 0, top: 0, right: 100, bottom: 30, width: 100, height: 30}; }
    matches(sel) {
      if (sel === ":popover-open") return this.popoverOpen;
      if (sel.startsWith(".")) return this.classList.contains(sel.slice(1));
      return false;
    }
    contains(other) {
      for (const el of this.walk()) if (el === other) return true;
      return false;
    }
    showPopover() { this.popoverOpen = true; }
    hidePopover() { this.popoverOpen = false; }
    closest(sel) {
      let cur = this;
      while (cur) {
        if (sel.split(",").some(part => {
          part = part.trim();
          if (part.startsWith(".")) return cur.classList.contains(part.slice(1));
          if (part === "button") return cur.tagName === "BUTTON";
          if (part === "tr") return cur.tagName === "TR";
          return false;
        })) return cur;
        cur = cur.parentElement;
      }
      return null;
    }
    *walk() {
      yield this;
      for (const child of this.children) if (child instanceof FakeElement) yield* child.walk();
    }
    querySelectorAll(sel) {
      const parts = sel.split(",").map(s => s.trim());
      return [...this.walk()].filter(el => parts.some(p => {
        if (p.startsWith(".")) return el.classList.contains(p.slice(1));
        if (p === "[data-selection]") return el.dataset.selection !== undefined;
        if (p === "[data-task]") return el.dataset.task !== undefined;
        if (p === "tr[data-task]") return el.tagName === "TR" && el.dataset.task !== undefined;
        if (p === "[data-layer]") return el.dataset.layer !== undefined;
        if (p === "[data-group]") return el.dataset.group !== undefined;
        if (p === '[data-control="present"]') return el.dataset.control === "present";
        if (p === '[data-control="copy-link"]') return el.dataset.control === "copy-link";
        if (p === '[data-control="inspector-dock"]') return el.dataset.control === "inspector-dock";
        if (p === '[data-control="print"]') return el.dataset.control === "print";
        if (p === '[data-control="group"]') return el.dataset.control === "group";
        if (p === '[data-control="display"]') return el.dataset.control === "display";
        if (p === "h2") return el.tagName === "H2";
        if (p === "th") return el.tagName === "TH";
        if (p === "svg") return el.tagName === "SVG";
        if (p === "dialog[open]") return el.tagName === "DIALOG" && el.attributes.open !== undefined;
        if (p === ".gantt-inspector") return el.classList.contains("gantt-inspector");
        if (p === ".gantt-pane-heading h2") return el.tagName === "H2" && el.parentElement?.classList.contains("gantt-pane-heading");
        return false;
      }));
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    createTHead() { const el = new FakeElement("thead"); this.append(el); return el; }
    createTBody() { const el = new FakeElement("tbody"); this.append(el); return el; }
    insertRow() { const tr = new FakeElement("tr"); this.append(tr); return tr; }
    insertCell() { const td = new FakeElement("td"); this.append(td); return td; }
    get selectedIndex() { return 0; }
  }
  const windowListeners = new Map();
  const doc = {
    documentElement: {lang: "ru", clientWidth: 1280},
    body: new FakeElement("body"),
    activeElement: null,
    hidden: false,
    createElement: tag => new FakeElement(tag),
    createElementNS: (_ns, tag) => new FakeElement(tag),
    querySelector: sel => doc.body.querySelector(sel),
    execCommand: () => false
  };
  doc.body._setConnected(true);
  const main = new FakeElement("main");
  const view = new FakeElement("div", "planning-view");
  main.append(view);
  doc.body.append(main);

  let currentURL = new URL(initialHref);
  const replaced = [];
  const navigated = [];
  const win = {
    innerWidth: 1280,
    innerHeight: 800,
    matchMedia: () => ({matches: false}),
    addEventListener(type, fn, options) {
      if (options?.signal?.aborted) return;
      if (!windowListeners.has(type)) windowListeners.set(type, new Set());
      windowListeners.get(type).add(fn);
      options?.signal?.addEventListener("abort", () => windowListeners.get(type)?.delete(fn), {once: true});
    },
    dispatchEvent(event) {
      for (const fn of [...(windowListeners.get(event.type) || [])]) fn(event);
    }
  };
  const loc = {
    get href() { return currentURL.href; },
    get hash() { return currentURL.hash; },
    set hash(v) { currentURL.hash = v; },
    get origin() { return currentURL.origin; },
    get pathname() { return currentURL.pathname; },
    get search() { return currentURL.search; }
  };
  const hist = {
    state: null,
    replaceState(_state, _title, url) {
      currentURL = new URL(url, currentURL);
      replaced.push(currentURL.hash);
    }
  };

  const originalNavigator = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const originalSetTimeout = globalThis.setTimeout;
  const timers = new Set();
  globalThis.setTimeout = (fn, ms, ...args) => {
    const id = originalSetTimeout(fn, ms, ...args);
    timers.add(id);
    id.unref?.();
    return id;
  };
  globalThis.document = doc;
  globalThis.window = win;
  globalThis.location = loc;
  globalThis.history = hist;
  Object.defineProperty(globalThis, "navigator", {value: {clipboard: clipboardImpl}, configurable: true});
  globalThis.ResizeObserver = class { observe() {} disconnect() {} };
  const observers = [];
  globalThis.MutationObserver = class {
    constructor(cb) { this.cb = cb; this.target = null; observers.push(this); }
    observe(target) { this.target = target; }
    disconnect() { this.target = null; }
  };

  const node = (tag, cls = "", text) => new FakeElement(tag, cls, text);
  const button = (text, cls, fn) => {
    const b = node("button", cls, text);
    b.type = "button";
    if (fn) b.addEventListener("click", fn);
    return b;
  };
  const link = (text, href, cls = "") => { const a = node("a", cls, text); a.href = href; return a; };
  const option = (value, text) => { const o = node("option", "", text); o.value = value; return o; };
  const labelled = (caption, input) => { const l = node("label"); l.append(node("span", "", caption), input); return l; };
  const notice = text => node("p", "field-error", text);
  const counted = (n, forms) => `${n} ${forms[0]}`;
  const pageHead = (caption, title, ...rest) => {
    const h = node("header", "work-head");
    h.append(node("p", "work-vault", caption), node("h1", "work-title", title), ...rest);
    return h;
  };
  const go = hash => { navigated.push(hash); currentURL.hash = hash; };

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

  const open = planningView({node, link, button, option, labelled, notice, api, go, counted, pageHead});
  const cleanup = () => {
    for (const id of timers) clearTimeout(id);
    timers.clear();
    globalThis.setTimeout = originalSetTimeout;
    delete globalThis.document;
    delete globalThis.window;
    delete globalThis.location;
    delete globalThis.history;
    if (originalNavigator) Object.defineProperty(globalThis, "navigator", originalNavigator);
    else delete globalThis.navigator;
    delete globalThis.ResizeObserver;
    delete globalThis.MutationObserver;
  };
  return {
    doc, win, loc, main, view, open, replaced, navigated, cleanup,
    getHash: () => currentURL.hash,
    flushMutations: () => { for (const o of [...observers]) if (o.target) o.cb(); }
  };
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
    assert.equal(h.view.querySelector(".gantt-status").textContent, "Ссылка скопирована.");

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
      {id: "6", kind: "task", missing: true}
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

    // Side drawer defaults to enabled and has-detail is active when a task is selected.
    assert.equal(h.view.classList.contains("gantt-layout-side"), true);
    assert.equal(h.view.classList.contains("has-detail"), true);
    const dockBtns = h.view.querySelectorAll('[data-control="inspector-dock"]');
    const sideDockBtn = dockBtns.find(b => b.dataset.dock === "side");
    const bottomDockBtn = dockBtns.find(b => b.dataset.dock === "bottom");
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
    assert.equal(store.get("second-brain:gantt-col-width"), "46");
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
