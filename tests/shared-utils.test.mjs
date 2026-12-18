import assert from "node:assert/strict";
import test from "node:test";

import {createDocument, createMemoryStorage, makeElement} from "./helpers/dom-fake.mjs";
import {
  button,
  counted,
  el,
  isPopoverOpen,
  labelled,
  link,
  node,
  notice,
  option,
  pageHead,
  recordURL,
  rememberFocus,
  restoreFocus,
  section,
  svgIcon
} from "../second_brain/web/shared/dom.js";
import {api, createRequest, randomRequestId} from "../second_brain/web/shared/api.js";
import {copyControls, copyText, copyWithManualFallback} from "../second_brain/web/shared/clipboard.js";
import {obsidianOpenUrl} from "../second_brain/web/shared/obsidian.js";
import {
  createNumberFormatter,
  formatLocalDateTime,
  formatUtcDate,
  formatUtcDateRange,
  todayLocalIso
} from "../second_brain/web/shared/date-format.js";
import {
  readJsonStorage,
  readSessionJson,
  readStorage,
  writeJsonStorage,
  writeSessionJson,
  writeStorage
} from "../second_brain/web/shared/storage.js";
import {isConflictError, renderConflictAction} from "../second_brain/web/shared/conflict.js";
import {renderAiPromptCard} from "../second_brain/web/shared/ai-prompt-card.js";
import {renderPager, renderShowMore} from "../second_brain/web/shared/pager.js";
import {renderSourceLines, sourceTextLines} from "../second_brain/web/shared/source-lines.js";

test("shared/dom builds elements, forms, sections, notices, headers, URLs, pluralized counts, and SVG icons", () => {
  const prevDoc = globalThis.document;
  const doc = createDocument({lang: "ru"});
  globalThis.document = doc;
  try {
    let clicked = 0;
    const item = el("div", {
      className: "box",
      dataset: {state: "ready"},
      attrs: {"data-custom": "1"},
      "aria-live": "polite",
      role: "region",
      onClick: () => { clicked += 1; }
    }, el("span", {text: "Hello"}), null, false, [node("em", "tag", "x")]);
    assert.equal(item.className, "box");
    assert.equal(item.dataset.state, "ready");
    assert.equal(item.getAttribute("data-custom"), "1");
    assert.equal(item.getAttribute("aria-live"), "polite");
    assert.equal(item.getAttribute("role"), "region");
    assert.equal(item.children.length, 2);
    item.dispatchEvent({type: "click"});
    assert.equal(clicked, 1);

    const a = link("Open", "#record/a%20b", "text-link");
    assert.equal(a.tagName, "A");
    assert.equal(a.href, "#record/a%20b");
    assert.equal(a.className, "text-link");
    for (const unsafe of ["data:text/plain,no", "javascript:void(0)", "//other/", "/\\other/"]) {
      assert.ok(!link("Blocked", unsafe).href);
    }
    for (const safe of ["/original/entry", "obsidian://open?path=Card.md", "https://example.test/"]) {
      assert.equal(link("Open", safe).href, safe);
    }

    let btnPressed = 0;
    const btn = button("Run", "button button-primary", () => { btnPressed += 1; });
    assert.equal(btn.type, "button");
    btn.click();
    assert.equal(btnPressed, 1);

    const opt = option("v1", "Label 1");
    assert.equal(opt.value, "v1");
    assert.equal(opt.textContent, "Label 1");

    const sec = section("Heading");
    assert.equal(sec.className, "work-panel");
    assert.equal(sec.children[0].className, "work-heading");
    assert.equal(sec.children[0].textContent, "Heading");

    const inp = node("input");
    const lbl = labelled("Caption", inp);
    assert.equal(lbl.className, "work-field");
    assert.equal(lbl.children[0].textContent, "Caption");
    assert.equal(lbl.children[1], inp);

    const err = notice("Boom");
    assert.equal(err.className, "field-error");
    assert.equal(err.getAttribute("role"), "alert");
    assert.equal(err.textContent, "Boom");

    const head = pageHead("Vault", "Title", btn);
    assert.equal(head.className, "work-head");
    assert.equal(head.children[0].children[0].textContent, "Vault");
    assert.equal(head.children[0].children[1].textContent, "Title");
    assert.equal(head.children[1].children[0], btn);

    assert.equal(counted(1, ["задача", "задачи", "задач"]), "1 задача");
    assert.equal(counted(2, ["задача", "задачи", "задач"]), "2 задачи");
    assert.equal(counted(5, ["задача", "задачи", "задач"]), "5 задач");
    assert.equal(counted(11, ["задача", "задачи", "задач"]), "11 задач");
    assert.equal(counted(21, ["задача", "задачи", "задач"]), "21 задача");

    assert.equal(recordURL("id/1"), "#record/id%2F1");
    assert.equal(recordURL("id/1", {view: "full", line: "3"}), "#record/id%2F1?view=full&line=3");

    const svg = svgIcon(["M1 1h14", "M1 8h14"], 14);
    assert.equal(svg.tagName, "SVG");
    assert.equal(svg.getAttribute("class"), "gantt-icon");
    assert.equal(svg.getAttribute("width"), "14");
    assert.equal(svg.children.length, 2);
  } finally {
    globalThis.document = prevDoc;
  }
});

test("shared/dom rememberFocus, restoreFocus, and isPopoverOpen handle inert/disabled/disconnected/throws safely", () => {
  const prevDoc = globalThis.document;
  const prevRaf = globalThis.requestAnimationFrame;
  const doc = createDocument({lang: "ru"});
  globalThis.document = doc;
  try {
    assert.equal(isPopoverOpen(null), false);
    assert.equal(isPopoverOpen(undefined), false);
    assert.equal(isPopoverOpen({}), false);
    const pop = doc.createElement("div");
    assert.equal(isPopoverOpen(pop), false);
    pop.popoverOpen = true;
    assert.equal(isPopoverOpen(pop), true);
    assert.equal(isPopoverOpen({matches() { throw new SyntaxError("unsupported :popover-open"); }}), false);

    assert.equal(rememberFocus(), null);
    doc.activeElement = doc.body;
    assert.equal(rememberFocus(), null);
    doc.activeElement = doc.documentElement;
    assert.equal(rememberFocus(), null);

    const form = doc.createElement("form");
    const hidden = doc.createElement("input");
    hidden.type = "hidden";
    const status = doc.createElement("div");
    status.tabIndex = -1;
    const inp = doc.createElement("input");
    const submit = doc.createElement("button");
    submit.type = "submit";
    const outside = doc.createElement("button");
    form.append(hidden, status, inp, submit);
    doc.body.append(form, outside);

    outside.focus();
    assert.equal(rememberFocus(), outside);
    assert.equal(rememberFocus(form), null);

    submit.focus();
    const captured = rememberFocus(form);
    assert.equal(captured, submit);

    // Simulate inert/disabled blur, then restore
    form.inert = submit.disabled = true;
    doc.activeElement = doc.body;
    assert.equal(restoreFocus(captured, {container: form}), null); // still inert

    form.inert = false;
    // submit is still disabled -> falls back to first focusable inside form (skipping hidden & tabindex=-1)
    restoreFocus(captured, {container: form});
    assert.equal(doc.activeElement, inp);

    // When submit is re-enabled and connected, restoreFocus returns directly to captured element
    submit.disabled = false;
    doc.activeElement = doc.body;
    restoreFocus(captured, {container: form});
    assert.equal(doc.activeElement, submit);

    // Disconnected target falls back to explicit fallback
    submit.remove();
    const fb = doc.createElement("button");
    form.append(fb);
    restoreFocus(captured, {container: form, fallback: fb});
    assert.equal(doc.activeElement, fb);

    // afterFrame defers via requestAnimationFrame when available
    const queued = [];
    globalThis.requestAnimationFrame = cb => queued.push(cb);
    doc.activeElement = doc.body;
    restoreFocus(inp, {container: form, afterFrame: true});
    assert.equal(doc.activeElement, doc.body);
    assert.equal(queued.length, 1);
    queued[0]();
    assert.equal(doc.activeElement, inp);
  } finally {
    globalThis.requestAnimationFrame = prevRaf;
    globalThis.document = prevDoc;
  }
});

test("shared/api handles GET, POST JSON, Blob uploads, vault bindings, error status, and randomRequestId", async () => {
  const prevFetch = globalThis.fetch;
  const prevDoc = globalThis.document;
  globalThis.document = createDocument({lang: "en"});
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({url, init});
    if (url.endsWith("/fail")) {
      return {ok: false, status: 409, json: async () => ({error: "Conflict!"})};
    }
    if (url.endsWith("/netfail")) {
      throw new Error("ECONNREFUSED");
    }
    if (url.endsWith("/invalid")) return {ok:false, status:500, json:async () => { throw new SyntaxError("raw"); }};
    if (init.signal?.aborted) throw init.signal.reason;
    return {ok: true, status: 200, json: async () => ({ok: true, url})};
  };
  try {
    const getRes = await api("workspace");
    assert.equal(getRes.ok, true);
    assert.equal(calls[0].url, "/api/workspace");
    assert.equal(calls[0].init.cache, "no-store");
    assert.equal(calls[0].init.headers["X-Brain-Language"], "en");
    assert.equal("X-Brain-Vault" in calls[0].init.headers, false);

    await api("inbox/process", {id: "1"}, "vault-key");
    assert.equal(calls[1].init.method, "POST");
    assert.equal(calls[1].init.headers["X-Brain-Vault"], "vault-key");
    assert.equal(calls[1].init.headers["Content-Type"], "application/json");
    assert.equal(calls[1].init.body, '{"id":"1"}');

    const blob = new Blob(["abc"]);
    await api("inbox/upload", blob, "vault-key");
    assert.equal(calls[2].init.headers["Content-Type"], "application/octet-stream");
    assert.equal(calls[2].init.body, blob);

    await assert.rejects(() => api("fail"), err => err.status === 409 && err.message === "Conflict!");
    await assert.rejects(() => api("netfail"), err => err.message === "Не удалось связаться с локальным сервером.");
    await assert.rejects(() => api("invalid"), /неожиданный ответ/);
    const meta = document.createElement("meta");
    meta.setAttribute("name", "brain-vault");
    meta.setAttribute("content", "current-vault");
    document.head.append(meta);
    await api("gateway", {});
    assert.equal(calls.at(-1).init.headers["X-Brain-Vault"], "current-vault");
    await api("gateway", {}, "pinned");
    assert.equal(calls.at(-1).init.headers["X-Brain-Vault"], "pinned");
    const request = new AbortController();
    request.abort();
    await assert.rejects(() => api("search", undefined, undefined, request.signal), {name:"AbortError"});

    const id1 = randomRequestId();
    const id2 = randomRequestId("offplan");
    assert.ok(typeof id1 === "string" && id1.length >= 8);
    assert.ok(id2.startsWith("offplan-"));

    const prevCryptoDesc = Object.getOwnPropertyDescriptor(globalThis, "crypto");
    try {
      Object.defineProperty(globalThis, "crypto", {
        value: { randomUUID() { throw new Error("SecurityError: insecure context"); } },
        configurable: true,
      });
      const fallback1 = randomRequestId("req");
      assert.match(fallback1, /^req-[0-9a-z]+-[0-9a-z]+$/);

      Object.defineProperty(globalThis, "crypto", {
        get() { throw new DOMException("Access denied", "SecurityError"); },
        configurable: true,
      });
      const fallback2 = randomRequestId();
      assert.match(fallback2, /^[0-9a-z]+-[0-9a-z]+$/);
    } finally {
      if (prevCryptoDesc) Object.defineProperty(globalThis, "crypto", prevCryptoDesc);
      else delete globalThis.crypto;
    }
  } finally {
    globalThis.fetch = prevFetch;
    globalThis.document = prevDoc;
  }
});

test("creation rotates the key only after a rejected edit, preserving uncertain retries", async () => {
  const sent = [];
  const create = createRequest(async (path, body) => {
    sent.push(body);
    if (body.title === "bad") throw Object.assign(Error("Rejected"), {status:400});
    if (sent.length === 3) throw Error("Offline");
    if (sent.length === 4) throw Object.assign(Error("Rejected"), {status:422});
    return {ok:true};
  }, "plan");
  await assert.rejects(create("plan", {title:"bad"}), /Rejected/);
  await assert.rejects(create("plan", {title:"bad"}), /Rejected/);
  assert.equal(sent[0].requestId, sent[1].requestId);
  await assert.rejects(create("plan", {title:"new"}), /Offline/);
  assert.notEqual(sent[2].requestId, sent[1].requestId);
  await assert.rejects(create("plan", {title:"changed"}), /Проверьте/);
  assert.equal(sent.length, 3);
  await assert.rejects(create("plan", {title:"new"}), /Rejected/);
  await assert.rejects(create("plan", {title:"changed"}), /Проверьте/);
  assert.deepEqual(await create("plan", {title:"new"}), {ok:true});
  assert.equal(sent[3].requestId, sent[2].requestId);
  assert.equal(sent[4].requestId, sent[2].requestId);
});

test("shared/clipboard handles clipboard API, execCommand, manual fallback, and aborted disconnect", async () => {
  const prevDoc = globalThis.document;
  const doc = createDocument();
  globalThis.document = doc;
  try {
    const writes = [];
    const okRes = await copyText("hello", {clipboard: {writeText: async t => writes.push(t)}});
    assert.deepEqual(okRes, {ok: true, method: "clipboard"});
    assert.deepEqual(writes, ["hello"]);

    const disconnectedHost = makeElement("div", "", undefined, {ownerDocument: doc, connected: false});
    const manualHost = makeElement("div", "", undefined, {ownerDocument: doc, connected: false});
    const aborted = await copyWithManualFallback("txt", {
      host: disconnectedHost,
      manualHost
    });
    assert.deepEqual(aborted, {ok: false, method: "aborted"});

    const liveHost = makeElement("div", "", undefined, {ownerDocument: doc, connected: true});
    const liveManual = makeElement("div", "", undefined, {ownerDocument: doc, connected: true});
    liveManual.hidden = true;
    const manual = await copyWithManualFallback("manual-txt", {
      host: liveHost,
      manualHost: liveManual,
      fieldClass: "manual-area",
      ariaLabel: "Copy manually"
    });
    assert.deepEqual(manual, {ok: false, method: "manual"});
    assert.equal(liveManual.hidden, false);
    assert.equal(liveManual.children[0].value, "manual-txt");

    const ui = {node: (t, c, x) => makeElement(t, c, x, {ownerDocument: doc, connected: true}), button: (t, c, fn) => {
      const b = makeElement("button", c, t, {ownerDocument: doc, connected: true});
      b.addEventListener("click", fn);
      return b;
    }, labelled: (cap, inp) => {
      const l = makeElement("label", "work-field", undefined, {ownerDocument: doc, connected: true});
      l.append(makeElement("span", "", cap, {ownerDocument: doc, connected: true}), inp);
      return l;
    }};
    const controls = copyControls(ui, [{label: "Copy", text: () => "payload", primary: true, success: "Done!"}]);
    doc.body.append(controls);
    const btn = controls.querySelector("button");
    assert.equal(btn.className, "button button-primary");
    await btn.click();
    assert.equal(controls.querySelector(".copy-box-status").textContent, "Скопируйте выделенный текст.");
  } finally {
    globalThis.document = prevDoc;
  }
});

test("shared/obsidian builds path and vault+file obsidian://open URLs", () => {
  const byPath = new URL(obsidianOpenUrl({root: "/Vault Root", path: "Notes/Plan A.md", subpath: "#^b1"}));
  assert.equal(byPath.protocol, "obsidian:");
  assert.equal(byPath.host, "open");
  assert.equal(byPath.searchParams.get("path"), "/Vault Root/Notes/Plan A.md#^b1");

  const byVault = new URL(obsidianOpenUrl({vault: "Demo", file: "Attachments/pic.png", subpath: "#top"}));
  assert.equal(byVault.searchParams.get("vault"), "Demo");
  assert.equal(byVault.searchParams.get("file"), "Attachments/pic.png#top");
});

test("shared/date-format formats UTC dates, ranges, local timestamps, and ISO dates", () => {
  assert.ok(formatUtcDate("2026-12-07", "short").includes("2026"));
  assert.ok(formatUtcDate("2026-12-07", "long").includes("2026"));
  assert.equal(formatUtcDate("2026-12-07", "numeric"), "07.12");
  assert.equal(formatUtcDateRange("", ""), "");
  assert.ok(formatUtcDateRange("2026-12-01", "2026-12-07").length > 0);
  assert.ok(formatLocalDateTime("2026-12-07T12:00:00Z").includes("2026"));
  assert.match(todayLocalIso(new Date("2026-12-07T12:00:00Z")), /^\d{4}-\d{2}-\d{2}$/);
  assert.equal(createNumberFormatter({maximumFractionDigits: 1}).format(12.34), "12,3");
});

test("shared/storage safely reads/writes strings and JSON and resists throwing storage", () => {
  const mem = createMemoryStorage();
  assert.equal(writeStorage("k", "val", mem), true);
  assert.equal(readStorage("k", mem), "val");
  assert.equal(writeStorage("k", null, mem), true);
  assert.equal(readStorage("k", mem), null);

  assert.equal(writeJsonStorage("j", {a: 1}, mem), true);
  assert.deepEqual(readJsonStorage("j", null, mem), {a: 1});
  mem.setItem("bad", "{broken");
  assert.deepEqual(readJsonStorage("bad", {ok: false}, mem), {ok: false});

  const broken = {
    getItem() { throw new Error("blocked"); },
    setItem() { throw new Error("quota"); },
    removeItem() { throw new Error("blocked"); }
  };
  assert.equal(readStorage("x", broken), null);
  assert.equal(writeStorage("x", "y", broken), false);
  assert.equal(readJsonStorage("x", "fallback", broken), "fallback");
  assert.equal(writeJsonStorage("x", {a: 1}, broken), false);

  const prevSession = globalThis.sessionStorage;
  globalThis.sessionStorage = createMemoryStorage();
  try {
    assert.equal(writeSessionJson("draft", {body: "hi"}), true);
    assert.deepEqual(readSessionJson("draft", null), {body: "hi"});
    assert.equal(writeSessionJson("draft", null), true);
    assert.equal(readSessionJson("draft", null), null);
  } finally {
    globalThis.sessionStorage = prevSession;
  }

  const prevLocalDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const prevSessionDesc = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  try {
    Object.defineProperty(globalThis, "localStorage", {
      get() { throw new DOMException("Access denied", "SecurityError"); },
      configurable: true,
    });
    Object.defineProperty(globalThis, "sessionStorage", {
      get() { throw new DOMException("Access denied", "SecurityError"); },
      configurable: true,
    });
    assert.equal(readStorage("k"), null);
    assert.equal(writeStorage("k", "v"), false);
    assert.equal(readJsonStorage("k", "fallback"), "fallback");
    assert.equal(writeJsonStorage("k", {a: 1}), false);
    assert.equal(readSessionJson("k", "fallback"), "fallback");
    assert.equal(writeSessionJson("k", {a: 1}), false);
    assert.equal(writeSessionJson("k", null), false);
  } finally {
    if (prevLocalDesc) Object.defineProperty(globalThis, "localStorage", prevLocalDesc);
    else delete globalThis.localStorage;
    if (prevSessionDesc) Object.defineProperty(globalThis, "sessionStorage", prevSessionDesc);
    else delete globalThis.sessionStorage;
  }
});

test("shared/conflict detects 409 and renders reload action only on conflict", () => {
  const prevDoc = globalThis.document;
  const doc = createDocument();
  globalThis.document = doc;
  try {
    const cErr = Object.assign(new Error("Stale"), {status: 409});
    const otherErr = Object.assign(new Error("Bad"), {status: 400});
    assert.equal(isConflictError(cErr), true);
    assert.equal(isConflictError(otherErr), false);
    assert.equal(isConflictError(null), false);

    const box = makeElement("div", "", undefined, {ownerDocument: doc, connected: true});
    let reloaded = 0;
    const isConf = renderConflictAction(box, cErr, {
      reloadLabel: "Reload",
      onReload: () => { reloaded += 1; }
    });
    assert.equal(isConf, true);
    assert.equal(box.children.length, 2);
    assert.equal(box.children[0].className, "field-error");
    assert.equal(box.children[1].textContent, "Reload");
    box.children[1].click();
    assert.equal(reloaded, 1);

    let nonConf = 0;
    const notConf = renderConflictAction(box, otherErr, {
      onReload: () => { reloaded += 1; },
      onNonConflict: () => { nonConf += 1; }
    });
    assert.equal(notConf, false);
    assert.equal(box.children.length, 1);
    assert.equal(nonConf, 1);
  } finally {
    globalThis.document = prevDoc;
  }
});

test("source line numbering follows read_lines and keeps internal blank lines", () => {
  assert.deepEqual(sourceTextLines(""), []);
  for (const sep of ["\n", "\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]) {
    assert.deepEqual(sourceTextLines(["Intro", "", "North", "West", ""].join(sep)), ["Intro", "", "North", "West"]);
  }
});

test("shared/pager, shared/ai-prompt-card, and shared/source-lines render expected DOM structures", () => {
  const prevDoc = globalThis.document;
  const doc = createDocument();
  globalThis.document = doc;
  try {
    assert.equal(renderPager({hasPrev: false, hasNext: false}), null);
    let prevCalls = 0;
    const pager = renderPager({
      offset: 10,
      limit: 10,
      total: 35,
      shown: 10,
      hasPrev: true,
      hasNext: true,
      onPrev: () => { prevCalls += 1; },
      nextHref: "#inbox?offset=20"
    });
    assert.equal(pager.tagName, "NAV");
    assert.equal(pager.children[0].tagName, "BUTTON");
    assert.equal(pager.children[1].textContent, "11–20 / 35");
    assert.equal(pager.children[2].href, "#inbox?offset=20");
    pager.children[0].click();
    assert.equal(prevCalls, 1);

    const promptCard = renderAiPromptCard({
      title: "AI Prompt",
      description: "Use this prompt",
      body: [node("p", "", "Body")],
      actions: [button("Copy", "button button-secondary", () => {})]
    });
    assert.equal(promptCard.tagName, "SECTION");
    assert.equal(promptCard.children[0].textContent, "AI Prompt");
    assert.equal(promptCard.children[1].textContent, "Use this prompt");
    assert.equal(promptCard.children[2].textContent, "Body");
    assert.equal(promptCard.children[3].tagName, "BUTTON");

    const detailsCard = renderAiPromptCard({
      tag: "details",
      title: "Schedule in Codex",
      description: "Prompt details",
      className: "ai-prompt-card",
      actions: []
    });
    assert.equal(detailsCard.tagName, "DETAILS");
    assert.equal(detailsCard.children[0].tagName, "SUMMARY");
    assert.equal(detailsCard.children[0].textContent, "Schedule in Codex");

    let moreClicked = 0;
    const moreBtn = renderShowMore({label: "More", hidden: false, ariaLabel: "Load more", onClick: () => { moreClicked += 1; }});
    assert.equal(moreBtn.hidden, false);
    assert.equal(moreBtn.getAttribute("aria-label"), "Load more");
    moreBtn.click();
    assert.equal(moreClicked, 1);

    const disabledPager = renderPager({
      showDisabled: true,
      prevDisabled: true,
      nextDisabled: false,
      rangeText: "Page 1 of 2",
      onPrev: () => {},
      onNext: () => {}
    });
    assert.equal(disabledPager.children[0].disabled, true);
    assert.equal(disabledPager.children[2].disabled, false);

    const src = renderSourceLines({raw: "first\nsecond\n", path: "Notes/A.md", selectedLine: 2});
    assert.equal(src.element.className, "source-lines");
    assert.equal(src.element.childElementCount, 0);
    src.populate();
    assert.equal(src.element.childElementCount, 2); // read_lines omits the trailing separator
    src.populate(); // idempotent
    assert.equal(src.element.childElementCount, 2);
    const hl = src.element.children[1];
    assert.equal(hl.className, "source-line highlight");
    assert.equal(hl.getAttribute("aria-current"), "true");
    hl.offsetTop = 100;
    hl.offsetHeight = 20;
    src.element.clientHeight = 60;
    src.scrollToHighlight();
    assert.equal(src.element.scrollTop, 80);
  } finally {
    globalThis.document = prevDoc;
  }
});
