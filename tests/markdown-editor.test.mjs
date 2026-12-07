import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {markdownEditor} from "../second_brain/web/shared/markdown-editor.js";

test("markdownEditor filters inlineOnly/minHeading, applies formatting with shortcuts and maxLength guard, and toggles preview", () => {
  const {doc, cleanup} = installDOM({platform: "MacIntel"});
  const ui = makeUI(doc);
  try {
    const field = doc.createElement("textarea");
    field.value = "Привет мир";
    field.setSelectionRange(0, 6);
    const editor = markdownEditor(ui, field, {label: "Текст", inlineOnly: true, minHeading: 2});
    doc.body.append(editor);

    // inlineOnly excludes block formats (h1/h2/bullet/fence) while keeping inline + link/wiki
    assert.equal(editor.querySelector('[data-format="h1"]'), null);
    assert.equal(editor.querySelector('[data-format="bullet"]'), null);
    assert.ok(editor.querySelector('[data-format="bold"]'));
    assert.ok(editor.querySelector('[data-format="wiki"]'));

    // Ctrl/Meta+B via Cyrillic KeyB wraps selection with **...** via setRangeText fallback
    let inputEvents = 0;
    field.addEventListener("input", () => { inputEvents += 1; });
    field.dispatch("keydown", {key: "и", code: "KeyB", metaKey: true});
    assert.equal(field.value, "**Привет** мир");
    assert.equal(inputEvents, 1);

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

    // Preview mode renders formatted document and updates on input; invalid restores source mode
    const [sourceBtn, previewBtn] = editor.querySelectorAll(".markdown-mode");
    previewBtn.click();
    assert.equal(field.hidden, true);
    assert.equal(previewBtn.getAttribute("aria-pressed"), "true");
    assert.ok(editor.querySelector(".markdown-preview").textAll().includes("Привет"));

    field.value = "";
    field.dispatch("input");
    assert.ok(editor.querySelector(".markdown-preview").textAll().includes("Текст пока пуст."));

    field.dispatch("invalid");
    assert.equal(field.hidden, false);
    assert.equal(sourceBtn.getAttribute("aria-pressed"), "true");
  } finally {
    cleanup();
  }
});

test("markdownEditor honors minHeading when inlineOnly is false and uses execCommand insertText when supported", () => {
  const {doc, cleanup} = installDOM({platform: "Linux"});
  const ui = makeUI(doc);
  try {
    let execCalls = 0;
    doc.execCommand = (cmd, _ui, text) => {
      if (cmd === "insertText") {
        execCalls += 1;
        field.value = text;
        return true;
      }
      return false;
    };
    const field = doc.createElement("textarea");
    field.value = "Заголовок";
    field.setSelectionRange(0, 9);
    const editor = markdownEditor(ui, field, {label: "Описание", minHeading: 2});
    doc.body.append(editor);

    assert.equal(editor.querySelector('[data-format="h1"]'), null);
    assert.ok(editor.querySelector('[data-format="h2"]'));
    assert.ok(editor.querySelector('[data-format="bold"]').title.includes("Ctrl+B"));

    editor.querySelector('button.markdown-format-button[data-format="bold"]').click();
    assert.equal(execCalls, 1);
    assert.equal(field.value, "**Заголовок**");
  } finally {
    cleanup();
  }
});
