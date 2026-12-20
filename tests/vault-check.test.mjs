import assert from "node:assert/strict";
import test from "node:test";
import {buildAttentionModel, renderOverviewAttention} from "../second_brain/web/overview/overview-attention.js";
import {checkSummary, issueLocation, renderSyncSummary, showVaultCheck} from "../second_brain/web/overview/vault-check.js";
import {makeElement, makeUI} from "./helpers/dom-fake.mjs";

function node(tag, className, textContent) {
  return {tag, className, textContent, children: [], append(...items) { this.children.push(...items); }, setAttribute() {}};
}

test("check navigation and browser history retain the scan until an explicit rerun", async () => {
  const id = "12".repeat(16);
  const time = "2026-11-27T10:35:00+00:00";
  const requests = [], links = [], pinned = [];
  let reruns = 0;
  const ui = {
    node,
    section: () => node("section"),
    pageHead: (...items) => items,
    button: (label, style, action) => ({label, action}),
    link: (label, href) => { links.push({label, href}); return node("a"); },
    counted: n => String(n),
    rerun: () => { reruns++; },
    pin: url => pinned.push(url),
    api: async url => {
      requests.push(url);
      return {status: "issues", checkedAt: time, snapshot: id, checked: {cards: 1, receipts: 0, originals: 0, rules: 0},
        issues: {items: Array.from({length: 10}, () => ({path: "Notes/a.md", line: 1, message: "Проверить"})),
          total: 23, truncated: true}};
    }
  };
  const view = node("main");
  await showVaultCheck(view, new URLSearchParams(), ui);
  assert.match(requests[0], /snapshot=new/);
  assert.deepEqual(pinned, ["#check?snapshot=" + id]);
  assert.equal(view.children[2].children[0].dateTime, time);
  const next = links.find(row => row.label === "Дальше");
  assert.equal(next.href, "#check?snapshot=" + id + "&offset=10");
  links.length = 0;
  await showVaultCheck(node("main"), new URLSearchParams(next.href.split("?")[1]), ui);
  assert.match(requests[1], new RegExp("snapshot=" + id + "&limit=10&offset=10"));
  assert.equal(links.find(row => row.label === "К началу").href, pinned[0]);
  assert.equal(pinned.length, 1);
  view.children[0].find(item => item.label === "Проверить снова").action();
  assert.equal(reruns, 1);

  const fallback = node("main");
  links.length = 0;
  const warning = "Кеш недоступен.";
  await showVaultCheck(fallback, new URLSearchParams(), {...ui, api: async url => ({
    ...await ui.api(url), snapshot: null, snapshotWarning: warning
  })});
  assert.equal(pinned.length, 1);
  assert.ok(fallback.children[2].children.some(item => item.textContent === warning));
  assert.equal(links.find(row => row.label === "Дальше").href, "#check?offset=10");
});

test("checkSummary, issueLocation, openSource, and API error branch behave cleanly", async () => {
  const counted = n => String(n);
  assert.ok(checkSummary({status: "incomplete", issues: {total: 3}}, counted).includes("частично"));
  assert.ok(checkSummary({status: "ok", scope: "source", issues: {total: 0}}, counted).includes("разбора"));
  assert.ok(checkSummary({status: "ok", issues: {total: 0}}, counted).includes("без замечаний"));
  assert.equal(issueLocation({path: "Notes/A.md", line: 7}), "Notes/A.md · строка 7");
  assert.equal(issueLocation({path: "Notes/A.md", line: 0}), "Notes/A.md");

  let opened = null;
  const ui = {
    node,
    section: () => node("section"),
    pageHead: (...items) => items,
    button: (label, _cls, action) => ({label, action, children: [], setAttribute() {}, append(...x) { this.children.push(...x); }}),
    link: () => node("a"),
    counted,
    rerun: () => {},
    pin: () => {},
    openSource: (path, line) => { opened = {path, line}; },
    api: async () => ({
      status: "issues",
      checkedAt: "2026-12-01T10:00:00Z",
      snapshot: "s1",
      checked: {cards: 1, receipts: 0, originals: 0, rules: 0},
      issues: {items: [{path: "Notes/A.md", line: 4, message: "Bad"}], total: 1, truncated: false},
    }),
  };
  const view = node("main");
  await showVaultCheck(view, new URLSearchParams(), ui);
  const openBtn = view.children[2].children[2].children[0].children.find(c => c.label === "Открыть в Obsidian");
  assert.ok(openBtn);
  openBtn.action();
  assert.deepEqual(opened, {path: "Notes/A.md", line: 4});

  const errView = node("main");
  await showVaultCheck(errView, new URLSearchParams(), {...ui, api: async () => { throw new Error("Check failed"); }});
  assert.equal(errView.children[1].textContent, "Check failed");
});

test("renderSyncSummary renders complete, incomplete (null/lower-bound), warnings, and legacy states", async () => {
  const cleanBox = renderSyncSummary(
    {version: 1, complete: true, anomalies: 0, conflicts: 0, damaged: 0, orphans: 0, drift: 0, uncertain: 0, incompleteFields: []},
    makeElement
  );
  assert.ok(cleanBox.className.includes("is-ok"));
  assert.ok(cleanBox.querySelector(".vault-check-sync-status").textContent.includes("расхождений нет"));
  assert.ok(cleanBox.querySelector(".vault-check-sync-counts").textContent.includes("Групп расхождений: 0"));

  const warnBox = renderSyncSummary(
    {version: 1, complete: true, anomalies: 2, conflicts: 1, damaged: 0, orphans: 1, drift: 0, uncertain: 1, incompleteFields: []},
    makeElement
  );
  assert.ok(warnBox.className.includes("is-warn"));
  assert.ok(warnBox.querySelector(".vault-check-sync-status").textContent.includes("найдены расхождения"));

  const uncertainBox = renderSyncSummary(
    {version: 1, complete: true, anomalies: 0, conflicts: 0, damaged: 0, orphans: 0, drift: 0, uncertain: 2, incompleteFields: []},
    makeElement
  );
  assert.ok(uncertainBox.className.includes("is-info"));
  assert.ok(uncertainBox.querySelector(".vault-check-sync-status").textContent.includes("неоднозначные связи"));

  const incompleteBox = renderSyncSummary(
    {
      version: 1, complete: false, anomalies: 3, conflicts: null, damaged: 1, orphans: null, drift: 0, uncertain: null,
      incompleteFields: ["settingsState", "archiveState"]
    },
    makeElement
  );
  assert.ok(incompleteBox.className.includes("is-warn"));
  assert.ok(incompleteBox.querySelector(".vault-check-sync-status").textContent.includes("неполный охват"));
  const counts = incompleteBox.querySelector(".vault-check-sync-counts").textContent;
  assert.ok(counts.includes("Групп расхождений: ≥ 3"));
  assert.ok(counts.includes("Конфликты копий: неизвестно"));
  assert.ok(counts.includes("Повреждённые файлы: ≥ 1"));
  assert.ok(counts.includes("Расхождения связей: 0"));
  assert.ok(counts.includes("Неоднозначные связи: неизвестно"));
  assert.ok(incompleteBox.querySelector(".vault-check-sync-incomplete").textContent.includes("settingsState, archiveState"));

  let openedWarning = null;
  const legacyUi = {
    node: makeElement,
    section: () => makeElement("section"),
    pageHead: (...items) => makeElement("div", "page-head", items.map(x => (typeof x === "string" ? x : "")).join(" ")),
    button: (label, cls, action) => {
      const btn = makeElement("button", cls, label);
      btn.action = action;
      return btn;
    },
    link: (label, href) => {
      const a = makeElement("a", "", label);
      a.href = href;
      return a;
    },
    counted: n => String(n),
    rerun: () => {},
    pin: () => {},
    openSource: (path, line) => { openedWarning = {path, line}; },
    api: async () => ({
      status: "ok",
      scope: "vault",
      checkedAt: "2026-12-01T10:00:00Z",
      snapshot: "legacy-1",
      sync: null,
      checked: {cards: 2, receipts: 0, originals: 0, rules: 0},
      issues: {items: [], total: 0, truncated: false},
      warnings: [
        "Простое предупреждение",
        {code: "state.uncertain", path: "Projects/Atlas.md", line: 12, message: "Проверьте указатель архива"}
      ]
    })
  };
  const view = makeElement("main");
  await showVaultCheck(view, new URLSearchParams({snapshot: "legacy-1"}), legacyUi);
  assert.ok(view.querySelector(".vault-check-sync-legacy"));
  const warnSection = view.querySelector(".vault-check-warnings");
  assert.ok(warnSection);
  const warnButtons = warnSection.querySelectorAll("button");
  assert.equal(warnButtons.length, 1);
  warnButtons[0].action();
  assert.deepEqual(openedWarning, {path: "Projects/Atlas.md", line: 12});
});

test("buildAttentionModel and renderOverviewAttention cover all 8 linked-check states", async () => {
  const cleanSync = {version: 1, complete: true, anomalies: 0, conflicts: 0, damaged: 0, orphans: 0, drift: 0, uncertain: 0, incompleteFields: []};
  const base = {inboxNew: 0, inboxQuestions: 0, ganttFeedback: 0, upcoming: [], snapshotReadError: null};
  const cases = [
    {
      name: "snapshot_error",
      payload: {...base, snapshotReadError: "Corrupt sqlite", lastCheck: null},
      state: "snapshot_error",
      tone: "warn",
      calm: false,
      expectSnapshotHref: false
    },
    {
      name: "missing",
      payload: {...base, lastCheck: null},
      state: "missing",
      tone: "info",
      calm: false,
      expectSnapshotHref: false
    },
    {
      name: "partial_scope",
      payload: {...base, lastCheck: {snapshot: "s-src", scope: "source", status: "ok", issuesTotal: 0, checkedAt: "2026-12-01T10:00:00Z", sync: cleanSync}},
      state: "partial_scope",
      tone: "warn",
      calm: false,
      expectSnapshotHref: true
    },
    {
      name: "legacy",
      payload: {...base, lastCheck: {snapshot: "s-leg", scope: "vault", status: "ok", issuesTotal: 0, checkedAt: "2026-12-01T10:00:00Z", sync: null}},
      state: "legacy",
      tone: "warn",
      calm: false,
      expectSnapshotHref: true
    },
    {
      name: "incomplete",
      payload: {...base, lastCheck: {snapshot: "s-inc", scope: "vault", status: "incomplete", issuesTotal: 0, checkedAt: "2026-12-01T10:00:00Z", sync: {...cleanSync, complete: false}}},
      state: "incomplete",
      tone: "warn",
      calm: false,
      expectSnapshotHref: true
    },
    {
      name: "anomalies",
      payload: {...base, lastCheck: {snapshot: "s-anom", scope: "vault", status: "issues", issuesTotal: 3, checkedAt: "2026-12-01T10:00:00Z", sync: {...cleanSync, anomalies: 2, drift: 2}}},
      state: "anomalies",
      tone: "warn",
      calm: false,
      expectSnapshotHref: true,
      expectBadges: 1
    },
    {
      name: "uncertain",
      payload: {...base, lastCheck: {snapshot: "s-unc", scope: "vault", status: "ok", issuesTotal: 0, checkedAt: "2026-12-01T10:00:00Z", sync: {...cleanSync, uncertain: 2}}},
      state: "uncertain",
      tone: "info",
      calm: true,
      expectSnapshotHref: true,
      expectBadges: 1
    },
    {
      name: "clean",
      payload: {...base, lastCheck: {snapshot: "s-ok", scope: "vault", status: "ok", issuesTotal: 0, checkedAt: "2026-12-01T10:00:00Z", sync: cleanSync}},
      state: "clean",
      tone: "ok",
      calm: true,
      expectSnapshotHref: true
    }
  ];

  const ui = makeUI({});
  for (const item of cases) {
    const model = buildAttentionModel(item.payload);
    assert.equal(model.linkedCheck.state, item.state, item.name);
    assert.equal(model.linkedCheck.tone, item.tone, item.name);
    assert.equal(model.calm, item.calm, item.name);
    const panel = renderOverviewAttention(ui, async () => item.payload);
    await new Promise(resolve => setImmediate(resolve));
    const box = panel.querySelector(".attention-linked-check");
    assert.ok(box, item.name);
    assert.ok(box.className.includes("is-" + item.tone), item.name);
    const badges = box.querySelectorAll(".attention-linked-badge");
    assert.equal(badges.length, item.expectBadges || 0, item.name);
    const actionLinks = box.querySelectorAll(".attention-linked-actions a");
    assert.equal(actionLinks.length, item.expectSnapshotHref ? 2 : 1, item.name);
    assert.ok(actionLinks.some(a => a.getAttribute("href") === "#check"), item.name);
  }
});
