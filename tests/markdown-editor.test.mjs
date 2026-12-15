import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {markdownEditor} from "../second_brain/web/shared/markdown-editor.js";

test("markdownEditor formats in place, respects field limits and redirects native validation to the live textbox", () => {
  const {doc, cleanup} = installDOM({platform: "MacIntel"});
  const ui = makeUI(doc);
  try {
    const field = doc.createElement("textarea");
    field.value = "Привет мир";
    const editor = markdownEditor(ui, field, {label: "Текст", inlineOnly: true, minHeading: 2});
    doc.body.append(editor);

    // inlineOnly excludes block formats (h1/h2/bullet/fence) while keeping inline + link/wiki
    assert.equal(editor.querySelector('[data-format="h1"]'), null);
    assert.equal(editor.querySelector('[data-format="bullet"]'), null);
    assert.ok(editor.querySelector('[data-format="bold"]'));
    assert.ok(editor.querySelector('[data-format="wiki"]'));

    const live = editor.querySelector(".markdown-live");
    assert.equal(live.getAttribute("role"), "textbox");
    assert.equal(live.getAttribute("aria-multiline"), "false");
    assert.equal(editor.querySelector(".markdown-mode, .markdown-preview"), null);
    field.setSelectionRange(0, 6);
    let inputEvents = 0;
    field.addEventListener("input", () => { inputEvents += 1; });
    live.dispatch("keydown", {key: "и", code: "KeyB", metaKey: true});
    assert.equal(field.value, "**Привет** мир");
    assert.equal(inputEvents, 1);
    assert.equal(live.querySelector("strong").textContent, "Привет");

    // maxLength guard blocks overflow without mutating text
    field.maxLength = 15;
    field.setSelectionRange(0, field.value.length);
    editor.querySelector('button.markdown-format-choice[data-format="highlight"]').click();
    assert.equal(field.value, "**Привет** мир");
    assert.ok(editor.querySelector('[role="status"]').textContent.includes("15"));

    // Palette toggle + Escape closes palette and restores focus to toggle
    const toggle = editor.querySelector(".markdown-format-toggle");
    toggle.click();
    assert.equal(editor.querySelector(".markdown-palette").hidden, false);
    assert.equal(toggle.getAttribute("aria-expanded"), "true");
    editor.dispatch("keydown", {key: "Escape"});
    assert.equal(editor.querySelector(".markdown-palette").hidden, true);
    assert.equal(doc.activeElement, toggle);

    assert.equal(field.hidden, true);
    field.value = "";
    field.dispatch("input");
    assert.equal(live.textContent, "");
    assert.ok(live.classList.contains("md-empty"));
    field.dispatch("invalid");
    assert.equal(doc.activeElement, live);
    assert.equal(live.getAttribute("aria-invalid"), "true");
    field.value = "==Другая версия==";
    field.dispatch("input");
    assert.equal(live.querySelector("mark").textContent, "Другая версия");
    assert.equal(live.hasAttribute("aria-invalid"), false);
    assert.ok(editor.querySelector(".markdown-history").disabled);
  } finally {
    cleanup();
  }
});

test("markdownEditor honors minHeading and restores selection on undo and redo", () => {
  const {doc, cleanup} = installDOM({platform: "Linux"});
  const ui = makeUI(doc);
  try {
    const field = doc.createElement("textarea");
    field.value = "Заголовок";
    const editor = markdownEditor(ui, field, {label: "Описание", minHeading: 2});
    doc.body.append(editor);

    assert.equal(editor.querySelector('[data-format="h1"]'), null);
    assert.ok(editor.querySelector('[data-format="h2"]'));
    assert.ok(editor.querySelector('[data-format="bold"]').title.includes("Ctrl+B"));

    field.setSelectionRange(0, 9);
    editor.querySelector('button.markdown-format-button[data-format="bold"]').click();
    assert.equal(field.value, "**Заголовок**");
    const [undo, redo] = editor.querySelectorAll(".markdown-history");
    undo.click();
    assert.equal(field.value, "Заголовок");
    assert.deepEqual([field.selectionStart, field.selectionEnd], [0, 9]);
    redo.click();
    assert.equal(field.value, "**Заголовок**");
    assert.deepEqual([field.selectionStart, field.selectionEnd], [2, 11]);
    assert.ok(redo.disabled);
  } finally {
    cleanup();
  }
});
