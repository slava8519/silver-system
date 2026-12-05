import assert from "node:assert/strict";
import test from "node:test";

import {parentView} from "../second_brain/web/workspace-navigation.js";
import {quickCommands} from "../second_brain/web/command-palette.js";
import {mountOkrBoardSuggestions, offplanGanttView} from "../second_brain/web/offplan-gantt.js";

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
      contains(name) { return classes.has(name); },
    },
    textContent,
    children: [],
    attrs: {},
    style: {},
    isConnected: true,
    checked: false,
    disabled: false,
    value: "",
    colSpan: 1,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    append(...items) {
      for (const item of items) {
        if (item == null || item === "") continue;
        this.children.push(item);
      }
    },
    prepend(...items) {
      for (const item of items.reverse()) {
        if (item == null || item === "") continue;
        this.children.unshift(item);
      }
    },
    replaceChildren(...items) {
      this.children = [];
      this.append(...items);
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    async trigger(type, event = {}) {
      for (const fn of listeners.get(type) || []) await fn(event);
    },
    createTHead() {
      const thead = makeElement("thead");
      thead.insertRow = () => { const tr = makeElement("tr"); thead.append(tr); return tr; };
      this.append(thead);
      return thead;
    },
    createTBody() {
      const tbody = makeElement("tbody");
      tbody.insertRow = () => { const tr = makeElement("tr"); tbody.append(tr); return tr; };
      this.append(tbody);
      return tbody;
    },
    focus() {},
    remove() { this.isConnected = false; },
  };
  return el;
}

function collectText(node) {
  if (typeof node === "string") return node;
  if (!node) return "";
  return [node.textContent || "", ...(node.children || []).map(collectText)].join(" ");
}

function findAll(root, pred, out = []) {
  if (!root || typeof root !== "object") return out;
  if (pred(root)) out.push(root);
  for (const child of root.children || []) findAll(child, pred, out);
  return out;
}

function makeUi(apiFn, goFn = () => {}) {
  const node = (tag, cls = "", text = "") => makeElement(tag, cls, text);
  return {
    api: apiFn,
    go: goFn,
    node,
    link(text, href, cls = "") {
      const a = node("a", cls, text);
      a.href = href;
      return a;
    },
    button(text, cls, onClick) {
      const b = node("button", cls, text);
      if (onClick) b.addEventListener("click", onClick);
      return b;
    },
    option(value, text) {
      const o = node("option", "", text);
      o.value = value;
      return o;
    },
    labelled(text, control) {
      const l = node("label", "", text);
      l.append(control);
      return l;
    },
    counted(n, forms) {
      return `${n} ${forms[n === 1 ? 0 : 2]}`;
    },
    notice(msg) {
      return node("p", "notice", msg);
    },
    pageHead(eyebrow, title, ...tools) {
      const h = node("header", "page-head", `${eyebrow} ${title}`);
      h.append(...tools);
      return h;
    },
  };
}

test("parentView and quickCommands support #offplan-gantt navigation", () => {
  assert.equal(parentView("#offplan-gantt"), "#activity?view=projects");
  assert.equal(parentView("#offplan-gantt?standalone=1"), "#activity?view=projects");
  let destination = null;
  const cmds = quickCommands({go: href => { destination = href; }});
  const offplanCmd = cmds.find(c => c.id === "nav-offplan-gantt");
  assert.ok(offplanCmd, "Expected nav-offplan-gantt command in command palette");
  offplanCmd.run();
  assert.equal(destination, "#offplan-gantt");
});

test("offplanGanttView renders projects, toggles standalone tasks, and applies KR link suggestion", async () => {
  const prevLocation = globalThis.location;
  const prevHistory = globalThis.history;
  const prevDocument = globalThis.document;
  globalThis.location = {hash: "#offplan-gantt"};
  globalThis.history = {state: {}, replaceState(_s, _t, url) { globalThis.location.hash = url; }};
  globalThis.document = {body: makeElement("body"), querySelector: () => null, createElement: tag => makeElement(tag)};

  const apiCalls = [];
  const sampleOffplan = {
    name: "TestVault",
    scope: "offplan",
    title: "Проекты вне планов",
    directions: [{id: "d-it", title: "ИТ-проекты"}],
    activePlans: [{id: "pl-q4", title: "OKR Q4", revision: "rev-plan", hasOKR: true}],
    activeKeyResults: [{id: "kr-1", title: "Автотесты < 10 мин", planId: "pl-q4", planTitle: "OKR Q4", direction: "d-it", revision: "rev-kr"}],
    summary: {offplanProjectCount: 1, completedProjectCount: 0, offplanTaskCount: 1, standaloneTaskCount: 1, includedStandaloneCount: 0},
    projects: [{
      id: "p-pw",
      title: "Пилот Playwright",
      direction: "d-it",
      directionTitle: "ИТ-проекты",
      status: "active",
      closed: false,
      projectStart: "2026-10-10",
      due: "2026-11-10",
      start: "2026-10-10",
      end: "2026-11-10",
      taskCount: 1,
      tasks: [{id: "t-pw1", title: "Собрать стенд", start: "2026-10-12", due: "2026-10-20"}],
    }],
    standaloneTasks: [],
    items: [],
  };
  const sampleSuggestions = {
    projectCandidates: [{
      kind: "direction_initiative",
      defaultScope: "offplan",
      directionId: "d-it",
      directionTitle: "ИТ-проекты",
      directionRevision: "rev-dir",
      suggestedTitle: "Тестирование k6",
      entryIds: ["dk_111111111111"],
      reasons: ["Обнаружен старт пилота, тестирования или проектной инициативы"],
    }],
    okrCandidates: [{
      kind: "task",
      suggestedAction: "link_task_to_kr",
      taskId: "t-extra",
      taskTitle: "Ретраи флаки-тестов",
      krId: "kr-1",
      krTitle: "Автотесты < 10 мин",
      krRevision: "rev-kr",
      planId: "pl-q4",
      planTitle: "OKR Q4",
      reason: "Задача принадлежит проекту, связанному с этим КР",
    }],
  };

  try {
    const api = async (path, body) => {
      apiCalls.push({path, body});
      if (path.startsWith("plan/offplan-gantt")) {
        const withStandalone = path.includes("includeStandalone=1");
        return {
          ...sampleOffplan,
          includeStandalone: withStandalone,
          standaloneTasks: withStandalone ? [{id: "t-free", title: "Разовая задача", direction: "d-it", directionTitle: "ИТ-проекты", due: "2026-10-25"}] : [],
        };
      }
      if (path.startsWith("plan/suggestions")) return sampleSuggestions;
      if (path === "plan/okr/link") return {ok: true};
      return {};
    };

    const view = makeElement("div");
    await offplanGanttView(makeUi(api), view);

    const rendered = collectText(view);
    assert.ok(rendered.includes("Пилот Playwright"));
    assert.ok(rendered.includes("Собрать стенд"));
    assert.ok(rendered.includes("Тестирование k6"));
    assert.ok(rendered.includes("Ретраи флаки-тестов"));
    assert.ok(!rendered.includes("Разовая задача"), "Standalone tasks must be hidden by default");

    // Toggle standalone tasks checkbox ON -> reloads with includeStandalone=1
    const checkboxes = findAll(view, el => el.tagName === "INPUT" && el.type === "checkbox");
    assert.ok(checkboxes.length >= 2);
    checkboxes[0].checked = true;
    await checkboxes[0].trigger("change");
    await new Promise(r => setTimeout(r, 0));
    assert.ok(apiCalls.some(c => c.path.includes("includeStandalone=1")));
    assert.ok(collectText(view).includes("Разовая задача"));

    // Click "Привязать к КР" on the task suggestion -> calls POST plan/okr/link
    const linkBtn = findAll(view, el => el.tagName === "BUTTON" && el.textContent === "Привязать к КР")[0];
    assert.ok(linkBtn);
    await linkBtn.trigger("click");
    await new Promise(r => setTimeout(r, 0));
    const linkCall = apiCalls.find(c => c.path === "plan/okr/link");
    assert.deepEqual(linkCall?.body, {id: "kr-1", taskId: "t-extra", revision: "rev-kr"});

    // mountOkrBoardSuggestions mounts collapsible <details> on an active OKR board
    const host = makeElement("section");
    await mountOkrBoardSuggestions(makeUi(api), host, {planId: "pl-q4"});
    const details = findAll(host, el => el.tagName === "DETAILS");
    assert.equal(details.length, 1);
    assert.ok(collectText(details[0]).includes("Кандидаты в КР вне расчёта"));
  } finally {
    globalThis.location = prevLocation;
    globalThis.history = prevHistory;
    globalThis.document = prevDocument;
  }
});
