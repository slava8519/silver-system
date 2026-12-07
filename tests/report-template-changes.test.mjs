import test from "node:test";
import assert from "node:assert/strict";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {changedLines, templateChanges} from "../second_brain/web/reports/report-template-changes.js";

test("template comparison isolates separate editorial changes and preserves list indentation", () => {
  const old = "## Встреча\r\n- Факт A\r\n  - Уточнение\r\n- Планы\r\n- Ждём решения";
  const next = "## Встреча\n- Итог A\n  - Уточнение\n- Планы\n  - Подтвердить срок";
  assert.deepEqual(changedLines(old, next), [
    {before: ["- Факт A"], after: ["- Итог A"]}, {before: ["- Ждём решения"], after: ["  - Подтвердить срок"]}
  ]);
});

test("comparison handles empty fields, unchanged versions and long wholesale replacements", () => {
  assert.deepEqual(changedLines("", "Для участников"), [{before: [], after: ["Для участников"]}]);
  assert.deepEqual(changedLines("A\r\nB", "A\nB"), []);
  const old = Array(900).fill("старая строка"), next = Array(900).fill("новая строка");
  assert.deepEqual(changedLines(old.join("\n"), next.join("\n")), [{before: old, after: next}]);
});

test("templateChanges lazy-loads previous version diff on toggle and handles fetch error", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);
    let fail = true;
    const get = async () => {
      if (fail) {
        fail = false;
        throw new Error("History missing");
      }
      return {title: "Шаблон", audience: "Все", guidance: "Правило 1", body: "Текст 1"};
    };
    const item = {id: "t1", version: 2, title: "Шаблон", audience: "Все", guidance: "Правило 2", body: "Текст 1", history: [{version: 1}, {version: 2}]};
    const box = templateChanges(ui, get, item);
    doc.body.append(box);
    box.open = true;
    await box.trigger("toggle");
    assert.ok(box.textAll().includes("History missing"));

    await box.trigger("toggle");
    assert.ok(box.textAll().includes("Правило 1"));
    assert.ok(box.textAll().includes("Правило 2"));
  } finally {
    cleanup();
  }
});
