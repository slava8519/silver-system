import assert from "node:assert/strict";
import test from "node:test";

import {installDOM} from "./helpers/dom-fake.mjs";
import {liveView} from "../second_brain/web/shared/markdown-live-view.js";
import {deleteSpan, editHistory, lineBreak, taskEdit} from "../second_brain/web/shared/markdown-live-edit.js";

function fixture(t) {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const root = doc.createElement("div");
  const view = liveView(root, false);
  function draw(value) {
    view.draw(value);
    assert.equal(root.children.map(row => row.textContent).join("\n"), value);
    let offset = 0;
    for (const line of root.children) {
      assert.equal(Number(line.dataset.start), offset);
      assert.equal(view.at(offset + line.textContent.length).line, line);
      offset += line.textContent.length + 1;
    }
  }
  return {draw, root, view};
}

test("source rows keep comments, blank lines, fences, headings, tables, indentation and trailing spaces", t => {
  const {root, draw} = fixture(t);
  const value = [
    "# Название #", "", "Первая строка", "вторая", "===", "", "> **Важно**", "",
    "  - [x] Проба", "  - ещё", "1. один", "", "~~~md", "# буквальный **код**", "~~~", "",
    "Текст <!-- начало", "**внутри**", "конец --> ещё", "", "   | Кто | Где | ", " | :-- | --: |",
    "| [[Встреча|Мы]] | `a|b` и \\| | ", "", "---", "", "  ", ""
  ].join("\n");
  draw(value);
  assert.equal(root.querySelectorAll(".md-heading").length, 3);
  assert.equal(root.querySelector(".md-quote strong").textContent, "Важно");
  assert.equal(root.querySelector(".md-code").querySelector("strong"), null);
  assert.equal(root.querySelectorAll(".md-cell").length, 4);
  assert.equal(root.querySelector(".md-cell .md-link").textContent, "Мы");
  assert.equal(root.querySelector(".md-cell code").textContent, "a|b");
  assert.equal(root.querySelector(".md-check").checked, true);
  assert.equal(root.querySelectorAll(".md-comment").length, 3);
  assert.equal(root.querySelectorAll(".md-rule").length, 1);
});

test("inserting and removing a fence repaints only affected lines and preserves subsequent offsets", t => {
  const {root, draw} = fixture(t);
  draw("Заголовок\n**текст**\n\nхвост");
  const first = root.children[0], last = root.children.at(-1);
  draw("Заголовок\n~~~\n**текст**\n~~~\n\nхвост");
  assert.equal(root.querySelector("strong"), null);
  assert.equal(root.children[0], first);
  assert.equal(root.children.at(-1), last);
  draw("**текст**\n\nхвост");
  assert.equal(root.children.at(-1), last);
  assert.equal(root.querySelector("strong").textContent, "текст");
  draw("");
  draw(Array.from({length:1050}, (_, i) => String(i)).join("\n"));
  draw("новый\n" + root.children.map(line => line.textContent).join("\n"));
});

test("list continuation resets completed tasks, increments numbers and ignores code", t => {
  const {draw, view} = fixture(t);
  for (const [source, expected] of [["  - [X] Готово", "\n  - [ ] "], ["9) Девять", "\n10) "],
    ["> Мысль", "\n> "], ["~~~\n- код", "\n"], ["- [ ] ", ""]]) {
    draw(source);
    const end = source.length;
    const change = lineBreak(view.at(end), end, end);
    assert.equal(change.replacement, expected);
    if (!expected) assert.equal(change.from, 0);
  }
  draw("строка\n  * [X] дело");
  const change = taskEdit(view.at(10), {start:13, end:14});
  assert.equal(change.from, "строка\n  * [".length);
  assert.equal(change.replacement, " ");
  assert.equal(change.selectionStart, 13);
});

test("source deletions never consume another line or half a grapheme", t => {
  const {view, draw} = fixture(t);
  for (const [source, caret, command, expected] of [
    ["🧑‍💻", 0, "deleteContentForward", ""],
    ["клей", 5, "deleteContentBackward", "кле"],
    ["**текст**\nещё", 10, "deleteWordBackward", "**текст**ещё"],
    ["- [x] A\n- [ ] B", 14, "deleteWordBackward", "- [x] A\nB"],
    ["**кириллица**", 2, "deleteWordForward", "****"],
    ["[a](https://b) ", 15, "deleteWordBackward", "[a](https://b)"]
  ]) {
    draw(source);
    const {from, to} = deleteSpan(source, view.at(caret), caret, command, {start:0, end:source.length});
    assert.equal(source.slice(0, from) + source.slice(to), expected);
  }
});

test("adjacent typing is one undo step, a new branch and an external reload discard stale redo", () => {
  const state = value => ({value, start:value.length, end:value.length});
  const history = editHistory(() => {});
  history.record(state(""), state("а"), "insertText");
  history.record(state("а"), state("аб"), "insertText");
  assert.deepEqual(history.move(state("аб"), false), state(""));
  history.record(state(""), state("в"), "insertText");
  assert.equal(history.move(state("в"), true), null);
  history.reset();
  assert.equal(history.move(state("в"), false), null);
});
