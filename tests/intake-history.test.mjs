import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {intakeViews} from "../second_brain/web/intake/intake.js";

test("Inbox history links to exact evidence, preserved decisions and correction receipts", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let next;
    const api = async (endpoint, payload, binding) => {
      assert.equal(payload, undefined);
      if (endpoint === "inbox") return {items: [], triageOpen: 0};
      assert.equal(binding, "vault");
      const [path, query] = endpoint.split("?");
      assert.equal(path, "inbox/history");
      const params = new URLSearchParams(query);
      if (params.get("request_id") === "fix-1") {
        assert.equal(params.get("action"), "history_receipt");
        return {items: [{kind: "date", before: null, after: "2026-10-12", reason: "Протокол"}], total: 1,
          status: "undone", undoneAt: "2026-12-01T10:00:00Z", previous: ["fix-0"]};
      }
      assert.equal(params.get("action"), "history_sources");
      if (params.has("source_id")) return {items: [
        {kind: "sync", line: 42, items: [{kind: "task", id: "task1", history: "added", summary: "manual_preserved"}]},
        {kind: "clarification", eligible: true, author: "owner", line: 42},
        {kind: "project_event", cardId: "p1", initialDate: null, line: 42}
      ], total: 3};
      return {total: 11, nextOffset: 10, truncated: true,
        items: [{sourceId: "abc", path: "Inbox/Проверка.md", events: 1, questions: 0, context: 0}]};
    };
    const views = intakeViews(makeUI(doc, {api, go: hash => { next = hash; }}));
    const view = doc.createElement("div");
    doc.body.append(view);
    async function render(hash) {
      view.replaceChildren();
      await views.inbox(view, {params: new URLSearchParams(hash.split("?")[1]), vault: "V", binding: "vault"});
    }
    await render("#inbox");
    const link = view.querySelectorAll("a").find(anchor => anchor.href === "#inbox?view=history");
    assert.ok(link);
    await render(link.href);
    assert.ok(view.textAll().includes("Проверка.md"));
    assert.ok(view.querySelector(".pager a").href.endsWith("offset=10"));
    const row = view.querySelector(".record-row");
    assert.ok(row.href.includes("source_id=abc"));
    view.querySelector("input").value = "fix-1";
    await view.querySelector("form").trigger("submit");
    assert.equal(next, "#inbox?view=history&request_id=fix-1");
    await render(row.href);
    assert.ok(view.textAll().includes("Сохранена ручная сводка"));
    assert.ok(view.textAll().includes("Авторство требует проверки"));
    assert.ok(view.querySelectorAll("a").some(a => a.href === "/original/abc?start=42"));
    assert.ok(view.querySelectorAll("a").some(a => a.href === "#record/p1"));
    await render(next);
    assert.ok(view.textAll().includes("Исправление отменено"));
    assert.ok(view.textAll().includes("2026-10-12"));
    assert.ok(view.querySelectorAll("a").some(a => a.href.endsWith("request_id=fix-0")));
  } finally {
    cleanup();
  }
});
