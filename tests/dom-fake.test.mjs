import test from "node:test";
import assert from "node:assert/strict";

import {
  FakeElement,
  createDocument,
  createMemoryStorage,
  installDOM,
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
    globalThis.setTimeout(() => {}, 5000);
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
