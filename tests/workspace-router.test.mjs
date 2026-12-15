import assert from "node:assert/strict";
import test from "node:test";

import {createMemoryStorage, installDOM} from "./helpers/dom-fake.mjs";
import {mountWorkspace} from "../second_brain/web/workspace.js";
import {mountWorkspace as mountWorkspaceApp} from "../second_brain/web/app/workspace.js";
import {mountWorkspaceChrome, notifySaved, syncActiveNav} from "../second_brain/web/app/workspace-chrome.js";
import {parentView, workspaceBack} from "../second_brain/web/app/workspace-navigation.js";
import {openEditorDialog, editorDialogOpen, guardEditor, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

function setupWorkspaceShell(doc) {
  const main = doc.createElement("main");
  main.id = "content";
  const skip = doc.createElement("a");
  skip.className = "skip-link";
  skip.href = "#content";
  const back = doc.createElement("a");
  back.id = "workspace-back";

  const pickerWrap = doc.createElement("div");
  const picker = doc.createElement("button");
  picker.className = "section-picker";
  picker.setAttribute("aria-expanded", "false");
  picker.append(Object.assign(doc.createElement("span"), {className: "section-name"}));
  const nav = doc.createElement("nav");
  nav.id = "workspace-nav";
  for (const [page, label] of [
    ["overview", "Обзор"],
    ["records", "Карточки"],
    ["inbox", "Входящие"],
    ["people", "Люди"],
    ["activity", "Проекты"],
    ["reports", "Отчёты"],
    ["map", "Карта"],
  ]) {
    const a = doc.createElement("a");
    a.dataset.page = page;
    a.href = "#" + page;
    a.textContent = label;
    nav.append(a);
  }
  pickerWrap.append(picker, nav);
  const utilities = doc.createElement("div");
  utilities.className = "masthead-utilities";
  doc.body.append(skip, back, pickerWrap, utilities, main);
  return {main, skip, back, pickerWrap, picker, nav, utilities};
}

function mockFetchRoutes(handlers) {
  const prevFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({url: String(url), init});
    const rel = String(url).replace(/^\/api\//, "");
    const hit = typeof handlers === "function" ? await handlers(rel, init) : handlers[rel];
    if (hit instanceof Error) throw hit;
    if (hit && hit.status && hit.status >= 400) {
      return {ok: false, status: hit.status, json: async () => hit.body || {error: hit.error || "Error"}};
    }
    return {ok: true, status: 200, json: async () => hit ?? {}};
  };
  return {
    calls,
    restore() {
      if (prevFetch) globalThis.fetch = prevFetch;
      else delete globalThis.fetch;
    },
  };
}

test("workspace.js is safe to import in Node without DOM and mountWorkspace routes hash views, aliases, stale version, and errors", async () => {
  assert.equal(typeof mountWorkspace, "function");
  assert.equal(mountWorkspace, mountWorkspaceApp);
  const {doc, win, loc, getHash, cleanup} = installDOM({
    initialHref: "http://127.0.0.1:8765/#plans?q=alpha",
    storage: createMemoryStorage(),
    trackTimers: true,
  });
  const {main, picker, nav} = setupWorkspaceShell(doc);
  let resolveSlow;
  let workspaceCalls = 0;
  const net = mockFetchRoutes(async rel => {
    if (rel === "workspace") {
      workspaceCalls += 1;
      if (workspaceCalls === 2) {
        return new Promise(r => { resolveSlow = r; });
      }
      return {
        name: "Тестовое хранилище",
        root: "/tmp/v",
        warnings: [],
        warningTotal: 0,
        peopleCount: 1,
        folders: [],
        records: [{id: "dir1", type: "direction", title: "ИТ", path: "Directions/IT.md"}],
      };
    }
    if (rel.startsWith("inbox/arrivals")) return {items: [], total: 0, offset: 0};
    if (rel === "overview/attention") return {urgent: [], upcoming: [], primaryPlanId: null};
    if (rel === "planning-vault") return {name: "Тестовое хранилище", binding: "b1"};
    if (rel === "inbox") return {vaultName: "Тестовое хранилище", items: [], triageCount: 0, rulesCount: 0};
    if (rel.startsWith("workspace/context")) return {name: "Тестовое хранилище", binding: "b1", directions: []};
    if (rel.startsWith("record?")) return {id: "n1", type: "note", title: "Заметка 1", path: "Notes/N1.md", vaultName: "V", raw: "# N1", body: "Текст", aliases: [], direction: null};
    if (rel.startsWith("check")) return {status: "ok", items: [], total: 0, offset: 0, scope: "full", snapshot: "s1"};
    if (rel.startsWith("activity/catalog") || rel.startsWith("plans")) return {plans: [], projects: [], tasks: [], okr: [], total: 0};
    if (rel.startsWith("reports")) return {issues: [], templates: [], series: [], conflicts: [], warnings: [], total: 0};
    if (rel.startsWith("map")) return {action: "home", groups: [], warnings: []};
    return {};
  });
  try {
    // 1. #plans -> #activity?q=alpha&view=plans redirect
    await mountWorkspace();
    assert.equal(getHash(), "#activity?q=alpha&view=plans");
    assert.equal(main.getAttribute("aria-busy"), null);
    assert.equal(main.classList.contains("planning-main"), true);
    assert.equal(picker.querySelector(".section-name").textContent, "Проекты");
    assert.equal(nav.querySelector('[data-page="activity"]').getAttribute("aria-current"), "page");

    // 2. #ask -> #overview redirect + stale pageVersion cancellation
    loc.hash = "#ask";
    win.dispatchEvent(new HashChangeEvent("hashchange", {oldURL: "http://127.0.0.1:8765/#activity?view=plans", newURL: loc.href}));
    await new Promise(r => setTimeout(r, 10));
    assert.equal(getHash(), "#overview");
    assert.ok(doc.title.includes("Обзор хранилища"));

    // Trigger slow workspace render (#overview), then supersede with #map before slow resolves
    loc.hash = "#overview";
    win.dispatchEvent(new HashChangeEvent("hashchange", {oldURL: "http://127.0.0.1:8765/#overview", newURL: loc.href}));
    loc.hash = "#map";
    win.dispatchEvent(new HashChangeEvent("hashchange", {oldURL: "http://127.0.0.1:8765/#overview", newURL: loc.href}));
    await new Promise(r => setTimeout(r, 10));
    assert.ok(main.querySelector(".relation-map"));
    resolveSlow?.({name: "Stale", root: "/x", warnings: [], warningTotal: 0, peopleCount: 0, folders: [], records: []});
    await new Promise(r => setTimeout(r, 10));
    // Stale overview must NOT overwrite #map
    assert.ok(main.querySelector(".relation-map"));

    // 3. #inbox uses planning-vault while #inbox?path=x uses workspace/context?directions=1
    loc.hash = "#inbox";
    win.dispatchEvent(new HashChangeEvent("hashchange", {oldURL: "http://127.0.0.1:8765/#map", newURL: loc.href}));
    await new Promise(r => setTimeout(r, 10));
    assert.ok(net.calls.some(c => c.url === "/api/planning-vault"));

    // 4. Error fallback on #overview renders notice, retry, and #check link; #check handles error in status
    net.restore();
    const failNet = mockFetchRoutes(rel => {
      if (rel === "workspace") return {status: 500, error: "Ошибка загрузки"};
      if (rel.startsWith("check")) return new Error("net");
      return {};
    });
    try {
      loc.hash = "#overview";
      win.dispatchEvent(new HashChangeEvent("hashchange", {oldURL: "http://127.0.0.1:8765/#inbox", newURL: loc.href}));
      await new Promise(r => setTimeout(r, 10));
      assert.equal(main.querySelector(".field-error").textContent, "Ошибка загрузки");
      assert.ok(main.querySelector('a[href="#check"]'));

      loc.hash = "#check";
      win.dispatchEvent(new HashChangeEvent("hashchange", {oldURL: "http://127.0.0.1:8765/#overview", newURL: loc.href}));
      await new Promise(r => setTimeout(r, 10));
      assert.equal(main.querySelector('[role="status"]').textContent, "Не удалось связаться с локальным сервером.");
      assert.equal(main.querySelector('a[href="#check"]'), null);
    } finally {
      failNet.restore();
    }
  } finally {
    net.restore();
    cleanup();
  }
});

test("the router scopes correction drafts and every API call to the original vault even when a port is reused", async () => {
  const session = createMemoryStorage();
  const {doc, cleanup} = installDOM({
    initialHref: "http://127.0.0.1:8765/#person/p1", sessionStorage: session
  });
  const {main} = setupWorkspaceShell(doc);
  const draftKey = binding => "second-brain:person-correction:" + JSON.stringify([binding, "p1", false, null]);
  // The actual workspace/context endpoint does not include a binding. Never
  // adopt a draft left by an older client under an ambiguous key.
  session.setItem(draftKey(null), JSON.stringify({factId:"f1", revision:"r1", text:"Unscoped"}));
  session.setItem(draftKey("other"), JSON.stringify({factId:"f1", revision:"r1", text:"Other vault"}));
  let binding = "first";
  const net = mockFetchRoutes((route, init) => {
    const header = init.headers["X-Brain-Vault"];
    if (header && header !== binding) return {status:409, error:"Vault changed"};
    if (route === "planning-vault") return {name:"Test", binding};
    if (route.startsWith("workspace/context")) return {name:"Test", directions:[]};
    if (route.startsWith("person?")) return {
      id:"p1", name:"Test", revision:"r1",
      facts:[{id:"f1", kind:"fact", text:"Initial", visibility:"shared", line:5}]
    };
    if (route.startsWith("person/teams")) return {items:[], total:0};
    if (route.startsWith("org/chain")) return new Error("No chain");
    return {};
  });
  try {
    await mountWorkspace();
    assert.equal(main.querySelector(".fact-correction textarea")?.value, undefined);
    main.querySelector(".edit-person-fact").click();
    const form = main.querySelector(".fact-correction");
    const input = form.querySelector("textarea");
    input.value = "Local draft";
    input.dispatch("input");
    assert.equal(JSON.parse(session.getItem(draftKey("first"))).text, input.value);
    binding = "other";
    await form.trigger("submit");
    assert.equal(net.calls[0].url, "/api/planning-vault");
    assert.ok(net.calls.some(c => c.url === "/api/person/correct"));
    for (const {init} of net.calls.slice(1)) assert.equal(init.headers["X-Brain-Vault"], "first");
    assert.match(form.textAll(), /Vault changed/);
    assert.equal(JSON.parse(session.getItem(draftKey("first"))).text, input.value);
    assert.equal(JSON.parse(session.getItem(draftKey("other"))).text, "Other vault");
  } finally { net.restore(); cleanup(); }
});

test("missing vault identity prevents startup and offers a retry before any page requests", async () => {
  const {doc, cleanup} = installDOM({initialHref:"http://127.0.0.1:8765/#overview"});
  const {main} = setupWorkspaceShell(doc);
  const net = mockFetchRoutes(() => ({}));
  try {
    await mountWorkspace();
    assert.deepEqual(net.calls.map(c => c.url), ["/api/planning-vault"]);
    assert.ok(main.querySelector(".field-error"));
    assert.ok(main.querySelector("button"));
  } finally { net.restore(); cleanup(); }
});

test("workspace-chrome handles syncActiveNav fallback, notifySaved, section picker interactions, and hashchange dirty-guard", async () => {
  const {doc, win, loc, hist, cleanup} = installDOM({
    initialHref: "http://127.0.0.1:8765/#overview",
    storage: createMemoryStorage(),
    confirm: () => true,
  });
  const {main, skip, pickerWrap, picker, nav} = setupWorkspaceShell(doc);
  let renders = 0;
  let session = null;
  try {
    syncActiveNav(picker, nav, "nonexistent-nav");
    assert.equal(nav.querySelector('[data-page="overview"]').getAttribute("aria-current"), "page");

    const trigger = doc.createElement("button");
    trigger.dataset.editDocument = "";
    main.append(trigger);
    notifySaved(main, {projectUpdates: {warnings: ["Предупреждение"]}});
    const status = main.querySelector('[role="status"]');
    assert.ok(status.textContent.includes("Изменения сохранены."));
    assert.ok(status.textContent.includes("Предупреждение"));
    assert.equal(doc.activeElement, trigger);

    const chrome = mountWorkspaceChrome(main, {
      api: async () => ({items: []}),
      go: () => {},
      render: async () => { renders += 1; },
    });

    skip.click();
    assert.equal(doc.activeElement, main);

    // Section picker open, Escape closes & focuses picker
    picker.click();
    assert.equal(picker.getAttribute("aria-expanded"), "true");
    doc.dispatch("keydown", {key: "Escape"});
    assert.equal(picker.getAttribute("aria-expanded"), "false");
    assert.equal(doc.activeElement, picker);

    // Outside click & focusout
    picker.click();
    assert.equal(picker.getAttribute("aria-expanded"), "true");
    doc.body.dispatch("click");
    assert.equal(picker.getAttribute("aria-expanded"), "false");

    picker.click();
    pickerWrap.dispatch("focusout", {relatedTarget: main});
    assert.equal(picker.getAttribute("aria-expanded"), "false");

    // hashchange dirty-guard: clean dialog auto-closes and navigates back
    const form = doc.createElement("form");
    const inp = doc.createElement("input");
    inp.value = "init";
    form.append(inp);
    session = openEditorDialog({title: "Edit", content: form});
    assert.equal(editorDialogOpen(), true);
    loc.hash = "#records";
    win.dispatchEvent(new HashChangeEvent("hashchange", {
      oldURL: "http://127.0.0.1:8765/#overview",
      newURL: "http://127.0.0.1:8765/#records",
    }));
    await new Promise(r => setTimeout(r, 10));
    assert.equal(editorDialogOpen(), false);
    assert.equal(loc.hash, "#records");
    assert.ok(renders >= 1);
    assert.equal(typeof chrome.syncNav, "function");
    assert.equal(hist.state.workspacePrevious, "http://127.0.0.1:8765/#overview");
  } finally {
    session?.close();
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("workspace-chrome hashchange dirty-guard blocks dirty navigation, opens discard dialog, and resumes on confirm", async () => {
  const {doc, win, loc, pushed, cleanup} = installDOM({
    initialHref: "http://127.0.0.1:8765/#overview",
    storage: createMemoryStorage(),
  });
  const {main} = setupWorkspaceShell(doc);
  let renders = 0;
  let session = null;
  try {
    mountWorkspaceChrome(main, {
      api: async () => ({items: []}),
      go: () => {},
      render: async () => { renders += 1; },
    });

    const container = doc.createElement("div");
    const form = doc.createElement("form");
    const inp = doc.createElement("input");
    inp.value = "init";
    form.append(inp);
    container.append(form);
    doc.body.append(container);
    session = guardEditor({content: form, container, isBusy: () => false});

    // Dirty the input inside guardEditor and trigger hashchange
    inp.value = "dirty-edit";
    loc.hash = "#records";
    win.dispatchEvent(new HashChangeEvent("hashchange", {
      oldURL: "http://127.0.0.1:8765/#overview",
      newURL: "http://127.0.0.1:8765/#records",
    }));
    await new Promise(r => setTimeout(r, 10));

    assert.equal(editorDialogOpen(), true);
    assert.equal(loc.hash, "#overview");
    assert.ok(pushed.includes("#overview"));
    assert.equal(renders, 0);
    const discard = container.querySelector("dialog.editor-discard");
    assert.ok(discard);
    assert.equal(discard.open, true);

    // Clicking "Вернуться к правке" keeps the editor open and stays on oldURL
    const keepBtn = discard.querySelectorAll("button").find(b => b.textContent === "Вернуться к правке");
    assert.ok(keepBtn);
    keepBtn.click();
    assert.equal(editorDialogOpen(), true);
    assert.equal(container.querySelector("dialog.editor-discard"), null);
    assert.equal(loc.hash, "#overview");
    assert.equal(renders, 0);

    // Subsequent hashchange opens discard again; clicking "Закрыть без сохранения" completes navigation
    loc.hash = "#records";
    win.dispatchEvent(new HashChangeEvent("hashchange", {
      oldURL: "http://127.0.0.1:8765/#overview",
      newURL: "http://127.0.0.1:8765/#records",
    }));
    const discard2 = container.querySelector("dialog.editor-discard");
    assert.ok(discard2);
    const discardBtn = discard2.querySelectorAll("button").find(b => b.textContent === "Закрыть без сохранения");
    assert.ok(discardBtn);
    discardBtn.click();
    await new Promise(r => setTimeout(r, 10));

    assert.equal(editorDialogOpen(), false);
    assert.equal(loc.hash, "#records");
    assert.equal(renders, 1);
  } finally {
    session?.close();
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("workspace-navigation parentView covers all route families and workspaceBack handles history vs location.replace", () => {
  assert.equal(parentView("#overview"), null);
  assert.equal(parentView("#"), null);
  assert.equal(parentView("#record/r1?view=full"), "#record/r1");
  assert.equal(parentView("#record/r1"), "#records");
  assert.equal(parentView("#edit/r1"), "#record/r1");
  assert.equal(parentView("#new/note"), "#records");
  assert.equal(parentView("#person/p1"), "#people");
  assert.equal(parentView("#people?team=t1"), "#people?view=teams");
  assert.equal(parentView("#people?direction=d1&match=ann&offset=20"), "#people?direction=d1");
  assert.equal(parentView("#people?view=teams"), "#people");
  assert.equal(parentView("#people"), "#overview");
  assert.equal(parentView("#inbox?view=triage"), "#inbox");
  assert.equal(parentView("#inbox"), "#overview");
  assert.equal(parentView("#plan/p1"), "#activity?view=plans");
  assert.equal(parentView("#project-gantt/pr1"), "#activity?view=projects");
  assert.equal(parentView("#offplan-gantt"), "#activity?view=projects");
  assert.equal(parentView("#okr/kr1?plan=pl1"), "#okr?plan=pl1");
  assert.equal(parentView("#okr"), "#activity?view=okr");
  assert.equal(parentView("#reports/template?id=t1"), "#reports/templates");
  assert.equal(parentView("#reports/series-detail?id=s1"), "#reports/series");
  assert.equal(parentView("#reports/templates"), "#reports");
  assert.equal(parentView("#reports"), "#overview");
  assert.equal(parentView("#map?q=x"), "#map");
  assert.equal(parentView("#map"), "#overview");
  assert.equal(parentView("#activity"), "#overview");
  assert.equal(parentView("#unknown"), "#overview");

  const {doc, win, loc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#overview"});
  try {
    const anchor = doc.createElement("a");
    doc.body.append(anchor);
    const update = workspaceBack(anchor);
    assert.equal(anchor.hidden, true);

    loc.hash = "#records";
    win.dispatchEvent(new HashChangeEvent("hashchange", {
      oldURL: "http://127.0.0.1:8765/#overview",
      newURL: "http://127.0.0.1:8765/#records",
    }));
    assert.equal(anchor.hidden, false);
    assert.equal(anchor.getAttribute("href"), "#overview");

    // Back via history when previousView exists
    anchor.click();
    assert.equal(loc.hash, "#overview");
    assert.equal(anchor.hidden, true);

    // Bookmark with no previousView uses location.replace
    loc.hash = "#edit/rec1";
    update();
    assert.equal(anchor.getAttribute("href"), "#record/rec1");
    anchor.click();
    assert.equal(loc.hash, "#record/rec1");
  } finally {
    cleanup();
  }
});
