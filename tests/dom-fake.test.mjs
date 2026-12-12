import test from "node:test";
import assert from "node:assert/strict";

import {
  FakeElement,
  createDocument,
  createMemoryStorage,
  installDOM,
  makeUI,
} from "./helpers/dom-fake.mjs";

test("dom-fake matches child combinators with spaces and comma selector lists", () => {
  const doc = createDocument();
  const wrap = doc.createElement("div");
  wrap.className = "wrap";
  const ul = doc.createElement("ul");
  ul.className = "list main";
  const li1 = doc.createElement("li");
  li1.className = "item active";
  const nestedUl = doc.createElement("ul");
  const nestedLi = doc.createElement("li");
  nestedLi.className = "item active";

  nestedUl.append(nestedLi);
  li1.append(nestedUl);
  ul.append(li1);
  wrap.append(ul);
  doc.body.append(wrap);

  assert.deepEqual(doc.querySelectorAll("ul.list.main > li.item.active"), [li1]);
  assert.deepEqual(doc.querySelectorAll("div.wrap ul.list > li.item"), [li1]);
  assert.deepEqual(doc.querySelectorAll("ul.list.main li.item.active"), [li1, nestedLi]);

  const handbook = doc.createElement("article");
  handbook.className = "handbook about-article";
  const header = doc.createElement("header");
  const sec = doc.createElement("section");
  sec.id = "intro";
  const nestedHeaderWrap = doc.createElement("div");
  const nestedHeader = doc.createElement("header");
  nestedHeaderWrap.append(nestedHeader);
  const masthead = doc.createElement("div");
  masthead.className = "about-masthead";
  handbook.append(header, sec, nestedHeaderWrap);
  doc.body.append(handbook, masthead);

  assert.deepEqual(doc.querySelectorAll(".handbook > header, .about-masthead"), [header, masthead]);
  assert.deepEqual(doc.querySelectorAll(".about-article > section[id]"), [sec]);
});

test("dom-fake supports stopPropagation and stopImmediatePropagation across dispatch, dispatchEvent, and trigger", async () => {
  const doc = createDocument();
  const parent = doc.createElement("div");
  const child = doc.createElement("button");
  parent.append(child);
  doc.body.append(parent);

  const calls = [];
  parent.addEventListener("click", () => calls.push("parent"));
  child.addEventListener("click", e => {
    calls.push("child-1");
    e.stopPropagation();
  });
  child.addEventListener("click", () => calls.push("child-2"));

  child.click();
  assert.deepEqual(calls, ["child-1", "child-2"]);

  calls.length = 0;
  child.dispatchEvent({type: "click"});
  assert.deepEqual(calls, ["child-1", "child-2"]);

  calls.length = 0;
  await child.trigger("click");
  assert.deepEqual(calls, ["child-1", "child-2"]);

  const immCalls = [];
  const immParent = doc.createElement("div");
  const immChild = doc.createElement("button");
  immParent.append(immChild);
  immParent.addEventListener("click", () => immCalls.push("parent"));
  immChild.addEventListener("click", e => {
    immCalls.push("child-1");
    e.stopImmediatePropagation();
  });
  immChild.addEventListener("click", () => immCalls.push("child-2"));

  immChild.dispatch("click");
  assert.deepEqual(immCalls, ["child-1"]);

  immCalls.length = 0;
  await immChild.trigger("click");
  assert.deepEqual(immCalls, ["child-1"]);

  let docStopped = false;
  doc.addEventListener("keydown", e => {
    e.stopPropagation();
    docStopped = e.cancelBubble;
  });
  doc.dispatch("keydown");
  assert.equal(docStopped, true);
});

test("dom-fake keeps getAttribute('class'), removeAttribute('class'), className, and classList synchronized", () => {
  const plain = new FakeElement("div");
  assert.equal(plain.getAttribute("class"), null);
  assert.equal(plain.hasAttribute("class"), false);
  assert.equal(plain.className, "");

  const el = new FakeElement("div", "alpha");
  assert.equal(el.getAttribute("class"), "alpha");
  assert.equal(el.hasAttribute("class"), true);

  el.classList.add("beta");
  assert.equal(el.getAttribute("class"), "alpha beta");
  assert.equal(el.className, "alpha beta");

  el.className = "gamma";
  assert.equal(el.getAttribute("class"), "gamma");
  assert.equal(el.classList.contains("gamma"), true);
  assert.equal(el.classList.contains("alpha"), false);

  el.removeAttribute("class");
  assert.equal(el.getAttribute("class"), null);
  assert.equal(el.hasAttribute("class"), false);
  assert.equal(el.className, "");
  assert.equal(el.classList.contains("gamma"), false);

  el.setAttribute("class", "delta");
  assert.equal(el.getAttribute("class"), "delta");
  assert.equal(el.className, "delta");
  assert.equal(el.classList.contains("delta"), true);
});

test("dom-fake keeps dataset mutations and deletions in sync with data-* attributes", () => {
  const doc = createDocument();
  const el = doc.createElement("div");
  doc.body.append(el);

  el.setAttribute("data-task-state", "open");
  assert.equal(el.dataset.taskState, "open");
  assert.equal(el.getAttribute("data-task-state"), "open");

  el.dataset.taskState = "closed";
  assert.equal(el.getAttribute("data-task-state"), "closed");
  assert.equal(el.hasAttribute("data-task-state"), true);
  assert.equal(doc.querySelector('[data-task-state="closed"]'), el);

  delete el.dataset.taskState;
  assert.equal(el.getAttribute("data-task-state"), null);
  assert.equal(el.hasAttribute("data-task-state"), false);
  assert.equal("taskState" in el.dataset, false);

  el.dataset.taskState = "pending";
  assert.equal(el.getAttribute("data-task-state"), "pending");
  el.removeAttribute("data-task-state");
  assert.equal("taskState" in el.dataset, false);
  assert.equal(el.getAttribute("data-task-state"), null);
  assert.equal(el.hasAttribute("data-task-state"), false);
});

test("dom-fake propagates isConnected across tree operations and restores globals in installDOM().cleanup()", () => {
  const doc = createDocument();
  const detached = new FakeElement("section", "", undefined, {connected: false, ownerDocument: doc});
  const child = new FakeElement("span", "", "hello", {connected: false, ownerDocument: doc});
  detached.append(child);
  assert.equal(detached.isConnected, false);
  assert.equal(child.isConnected, false);

  doc.body.append(detached);
  assert.equal(detached.isConnected, true);
  assert.equal(child.isConnected, true);

  const sibling = new FakeElement("span", "", "after", {connected: false, ownerDocument: doc});
  child.after(sibling);
  assert.equal(sibling.isConnected, true);

  detached.replaceChildren();
  assert.equal(child.isConnected, false);
  assert.equal(sibling.isConnected, false);

  detached.remove();
  assert.equal(detached.isConnected, false);

  const prevDocDesc = Object.getOwnPropertyDescriptor(globalThis, "document");
  const sentinelWindow = {sentinel: true};
  const prevWinDesc = Object.getOwnPropertyDescriptor(globalThis, "window");
  globalThis.window = sentinelWindow;

  const {cleanup, timers} = installDOM({
    initialHref: "http://127.0.0.1:8765/#overview",
    storage: createMemoryStorage(),
    trackTimers: true,
  });
  try {
    assert.notEqual(globalThis.window, sentinelWindow);
    assert.equal(globalThis.location.hash, "#overview");
    const timer = globalThis.setTimeout(() => {}, 5000);
    assert.equal(timer.hasRef(), true);
    assert.equal(timers.size, 1);
  } finally {
    cleanup();
  }

  assert.equal(timers.size, 0);
  assert.equal(globalThis.window, sentinelWindow);
  assert.deepEqual(Object.getOwnPropertyDescriptor(globalThis, "document"), prevDocDesc);

  if (prevWinDesc) Object.defineProperty(globalThis, "window", prevWinDesc);
  else delete globalThis.window;
});

test("dom-fake dispatches native Event and CustomEvent on elements and document without TypeError", () => {
  const doc = createDocument();
  const input = doc.createElement("input");
  const wrap = doc.createElement("div");
  wrap.append(input);
  doc.body.append(wrap);

  const seen = [];
  input.addEventListener("input", e => seen.push(["input", e.target === input, e.currentTarget === input]));
  wrap.addEventListener("input", e => seen.push(["wrap", e.target === input, e.currentTarget === wrap]));
  input.dispatchEvent(new Event("input", {bubbles: true}));
  assert.deepEqual(seen, [["input", true, true], ["wrap", true, true]]);

  const customSeen = [];
  doc.addEventListener("inbox-files", e => customSeen.push([e.target === doc, e.currentTarget === doc, e.detail]));
  doc.dispatchEvent(new CustomEvent("inbox-files", {detail: ["a.png"]}));
  assert.deepEqual(customSeen, [[true, true, ["a.png"]]]);
});

test("dom-fake supports <form>.elements, control.form, requestSubmit, reset, reportValidity, and FormData without breaking non-form elements(tag)", () => {
  const {doc, cleanup} = installDOM();
  try {
    const nonForm = doc.createElement("section");
    const li = doc.createElement("li");
    nonForm.append(li);
    assert.deepEqual(nonForm.elements("li"), [li]);

    const form = doc.createElement("form");
    const txt = doc.createElement("input");
    txt.name = "title";
    txt.required = true;
    txt.defaultValue = "init";
    txt.value = "changed";
    const chk = doc.createElement("input");
    chk.type = "checkbox";
    chk.name = "flags";
    chk.value = "event";
    chk.checked = true;
    const sel = doc.createElement("select");
    sel.name = "scope";
    const opt1 = doc.createElement("option");
    opt1.value = "a";
    const opt2 = doc.createElement("option");
    opt2.value = "b";
    sel.append(opt1, opt2);
    const submitBtn = doc.createElement("button");
    submitBtn.type = "submit";
    form.append(txt, chk, sel, submitBtn);
    doc.body.append(form);

    assert.equal(txt.form, form);
    assert.equal(submitBtn.form, form);
    assert.equal(Array.from(form.elements).length, 4);
    assert.equal(form.elements.title, txt);
    assert.equal(form.elements.scope, sel);
    assert.equal(form.querySelector('input[value="event"]'), chk);

    assert.equal(sel.value, "a");
    assert.equal(sel.selectedIndex, 0);
    sel.value = "b";
    assert.equal(sel.selectedIndex, 1);
    sel.value = "missing";
    assert.equal(sel.value, "");
    assert.equal(sel.selectedIndex, -1);

    const fd = new FormData(form);
    assert.equal(fd.get("title"), "changed");
    assert.deepEqual(fd.getAll("flags"), ["event"]);
    assert.equal(fd.get("scope"), "");

    let submitterSeen = null;
    form.addEventListener("submit", e => {
      e.preventDefault();
      submitterSeen = e.submitter;
    });
    form.requestSubmit(submitBtn);
    assert.equal(submitterSeen, submitBtn);

    form.reset();
    assert.equal(txt.value, "init");
    assert.equal(chk.checked, false);
    assert.equal(sel.value, "a");

    txt.value = "   ";
    let invalidFired = false;
    txt.addEventListener("invalid", () => { invalidFired = true; });
    assert.equal(form.reportValidity(), false);
    assert.equal(invalidFired, true);
    txt.value = "valid";
    assert.equal(form.reportValidity(), true);
  } finally {
    cleanup();
  }
});

test("dom-fake supports firstChild, replaceWith, setSelectionRange/setRangeText, a.href/a.hash, :is()/:not(), hidden, createElementNS, and installDOM extras", () => {
  const session = createMemoryStorage();
  const {doc, win, loc, hist, pushed, cleanup} = installDOM({
    initialHref: "http://127.0.0.1:8765/#overview",
    sessionStorage: session,
    confirm: () => false,
  });
  try {
    const ui = makeUI(doc);
    assert.equal(typeof ui.section, "function");
    assert.equal(ui.recordURL("r 1", {view: "full"}), "#record/r%201?view=full");

    const textHost = ui.node("p", "", "Old");
    assert.equal(textHost.firstChild.nodeType, 3);
    textHost.firstChild.textContent = "New";
    assert.equal(textHost.textContent, "New");
    const label = ui.labelled("Old", ui.node("input"));
    assert.equal(label.firstChild.tagName, "SPAN");
    assert.equal(label.querySelector("span").textContent, "Old");

    const host = doc.createElement("div");
    const oldNode = doc.createElement("span", "old");
    const newNode = doc.createElement("strong", "new");
    host.append(oldNode);
    doc.body.append(host);
    oldNode.replaceWith(newNode);
    assert.equal(oldNode.isConnected, false);
    assert.equal(newNode.isConnected, true);
    assert.deepEqual(host.children, [newNode]);

    const ta = doc.createElement("textarea");
    ta.value = "hello world";
    ta.setSelectionRange(6, 11);
    assert.equal(ta.selectionStart, 6);
    assert.equal(ta.selectionEnd, 11);
    ta.setRangeText("team", 6, 11, "end");
    assert.equal(ta.value, "hello team");
    assert.equal(ta.selectionStart, 10);
    assert.equal(ta.selectionEnd, 10);

    const anchor = ui.link("Map", "#map?q=test");
    assert.equal(anchor.getAttribute("href"), "#map?q=test");
    assert.equal(anchor.hash, "#map?q=test");
    anchor.setAttribute("href", "#overview");
    assert.equal(anchor.href, "#overview");

    const article = doc.createElement("article");
    article.className = "handbook";
    const h2 = doc.createElement("h2");
    h2.id = "sec";
    const spanVis = doc.createElement("span");
    spanVis.className = "gantt-legend-item";
    const spanHid = doc.createElement("span");
    spanHid.className = "gantt-legend-item";
    spanHid.hidden = true;
    article.append(h2, spanVis, spanHid);
    doc.body.append(article);
    assert.deepEqual(doc.querySelectorAll(".handbook :is(h1, h2, h3)[id]"), [h2]);
    assert.deepEqual(article.querySelectorAll(".gantt-legend-item:not([hidden])"), [spanVis]);

    const svg = doc.createElementNS("http://www.w3.org/2000/svg", "svg");
    assert.equal(svg.namespaceURI, "http://www.w3.org/2000/svg");

    win.scrollTo(0, 120);
    assert.equal(win.scrollY, 120);
    win.scrollBy(0, 30);
    assert.equal(win.scrollY, 150);
    assert.equal(win.confirm("sure?"), false);
    assert.equal(globalThis.navigator.platform, "MacIntel");
    globalThis.sessionStorage.setItem("k", "v");
    assert.equal(session.getItem("k"), "v");

    hist.pushState({step: 1}, "", "#records");
    assert.deepEqual(pushed, ["#records"]);
    assert.equal(loc.hash, "#records");
    let hcEvent = null;
    win.addEventListener("hashchange", e => { hcEvent = e; });
    hist.back();
    assert.equal(loc.hash, "#overview");
    assert.ok(hcEvent instanceof HashChangeEvent);
    assert.equal(hcEvent.oldURL, "http://127.0.0.1:8765/#records");
    assert.equal(hcEvent.newURL, "http://127.0.0.1:8765/#overview");
  } finally {
    cleanup();
  }
});
