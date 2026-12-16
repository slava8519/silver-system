import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";

import {createMemoryStorage, installDOM} from "./helpers/dom-fake.mjs";

const THEME_INIT_PATH = path.resolve("second_brain/web/theme-init.js");

test("theme-init.js resolves dark/light/auto/SecurityError across localStorage and matchMedia", async () => {
  // Direct ESM import under installDOM so static & dynamic import scanners verify behavior
  const storage = createMemoryStorage();
  storage.setItem("second-brain:theme", "dark");
  const dom = installDOM({storage, matchMedia: () => ({matches: false})});
  try {
    const meta = dom.doc.createElement("meta");
    meta.setAttribute("name", "theme-color");
    dom.doc.head.append(meta);
    await import("../second_brain/web/theme-init.js");
    assert.equal(dom.doc.documentElement.dataset.theme, "dark");
    assert.equal(dom.doc.documentElement.dataset.resolvedTheme, "dark");
    assert.equal(meta.getAttribute("content"), "#141916");
  } finally {
    dom.cleanup();
  }

  // Matrix via vm.runInNewContext
  const source = await readFile(THEME_INIT_PATH, "utf8");
  const cases = [
    {stored: "light", matches: true, expectTheme: "light", expectResolved: "light", expectColor: "#f8f8f3"},
    {stored: "auto", matches: true, expectTheme: undefined, expectResolved: "dark", expectColor: "#141916"},
    {stored: null, matches: false, expectTheme: undefined, expectResolved: "light", expectColor: "#f8f8f3"},
    {stored: "bogus", matches: true, expectTheme: undefined, expectResolved: "dark", expectColor: "#141916"},
  ];
  for (const c of cases) {
    const mem = createMemoryStorage();
    if (c.stored !== null) mem.setItem("second-brain:theme", c.stored);
    const h = installDOM({storage: mem, matchMedia: () => ({matches: c.matches})});
    try {
      const meta = h.doc.createElement("meta");
      meta.setAttribute("name", "theme-color");
      h.doc.head.append(meta);
      vm.runInNewContext(source, {
        localStorage: mem,
        document: h.doc,
        window: h.win,
      });
      assert.equal(h.doc.documentElement.dataset.theme, c.expectTheme);
      assert.equal(h.doc.documentElement.dataset.resolvedTheme, c.expectResolved);
      assert.equal(meta.getAttribute("content"), c.expectColor);
    } finally {
      h.cleanup();
    }
  }

  // SecurityError on localStorage.getItem must not throw
  const errDom = installDOM();
  try {
    vm.runInNewContext(source, {
      localStorage: {getItem() { throw new Error("SecurityError"); }},
      document: errDom.doc,
      window: errDom.win,
    });
    assert.equal(errDom.doc.documentElement.dataset.resolvedTheme, undefined);
  } finally {
    errDom.cleanup();
  }
});

test("language-switch.js syncs ?lang= href on load, hashchange, and scrolled section click", async () => {
  const {doc, win, loc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/about.html#start"});
  try {
    const langLink = doc.createElement("a");
    langLink.dataset.languageSwitch = "";
    langLink.hreflang = "en";
    langLink.href = "/about.html";

    const bar = doc.createElement("header");
    bar.className = "about-masthead";
    bar.getBoundingClientRect = () => ({left: 0, top: 0, right: 1000, bottom: 40, width: 1000, height: 40});

    const article = doc.createElement("article");
    article.className = "about-article";
    const s1 = doc.createElement("section");
    s1.id = "sec-1";
    s1.dataset.alternateAnchor = "alt-sec-1";
    s1.getBoundingClientRect = () => ({left: 0, top: 50, right: 800, bottom: 200, width: 800, height: 150});
    const s2 = doc.createElement("section");
    s2.id = "sec-2";
    s2.getBoundingClientRect = () => ({left: 0, top: 300, right: 800, bottom: 500, width: 800, height: 200});
    article.append(s1, s2);
    doc.body.append(bar, langLink, article);

    await import("../second_brain/web/language-switch.js");
    assert.equal(langLink.href, "/about.html?lang=en#start");

    loc.hash = "#next";
    win.dispatchEvent(new HashChangeEvent("hashchange", {oldURL: "http://127.0.0.1:8765/about.html#start", newURL: loc.href}));
    assert.equal(langLink.href, "/about.html?lang=en#next");

    win.scrollTo(0, 120);
    langLink.click();
    assert.equal(langLink.href, "/about.html?lang=en#alt-sec-1");

    win.scrollTo(0, 0);
    langLink.hreflang = "ru";
    loc.replace("/en/?lang=en&present=1#gateway");
    assert.equal(langLink.href, "/?lang=ru&present=1#gateway");
    loc.replace("/en/about.html#start");
    assert.equal(langLink.href, "/about.html?lang=ru#start");
  } finally {
    cleanup();
  }
});
