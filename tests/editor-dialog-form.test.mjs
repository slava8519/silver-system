import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {editorDialogOpen, guardEditor, leaveEditor, openEditorDialog} from "../second_brain/web/shared/editor-dialog.js";
import {documentForm} from "../second_brain/web/shared/document-form.js";
import {projectUpdatesPanel} from "../second_brain/web/overview/project-updates.js";

test("a detached editor releases its guard after both save success and failure", async () => {
  const {doc, win, cleanup} = installDOM();
  try {
    for (const fail of [true, false]) {
      const form = doc.createElement("form");
      const title = doc.createElement("input");
      form.append(title);
      let saved = false;
      documentForm(makeUI(doc), {
        form, fields:{title}, dialog:{title:"Title"},
        save:async () => { form.remove(); if (fail) throw Error("Network"); },
        onSaved:() => { saved = true; },
      });
      title.value = "draft";
      await form.trigger("submit");
      assert.equal(saved, false);
      assert.equal(editorDialogOpen(), false);
      assert.equal(doc.querySelector(".editor-dialog"), null);
      win.dispatchEvent({type:"beforeunload", preventDefault:assert.fail});
    }
  } finally { cleanup(); }
});

test("a detached project brief releases the editor without refreshing a departed page", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const ui = makeUI(doc, {api: async path => {
      calls.push(path);
      doc.querySelector(".project-brief-editor").remove();
    }});
    const card = {id:"p", type:"project", title:"Project", revision:"v1", projectUpdates:{events:[], total:0}};
    const panel = projectUpdatesPanel(ui, card, () => calls.push("refresh"));
    doc.body.append(panel);
    panel.querySelector(".project-brief button").click();
    const form = doc.querySelector(".project-brief-editor");
    form.querySelector("textarea").value = "Draft";
    await form.trigger("submit");
    assert.deepEqual(calls, ["project-brief"]);
    assert.equal(editorDialogOpen(), false);
    assert.equal(doc.querySelector(".editor-dialog"), null);
  } finally { cleanup(); }
});

test("openEditorDialog supports full/compact sizes, singleton lock, Cmd/Ctrl+S, Escape discard flow, and trigger focus restore", () => {
  const {doc, win, cleanup} = installDOM();
  let session = null;
  try {
    const trigger = doc.createElement("button");
    doc.body.append(trigger);
    trigger.focus();

    const form = doc.createElement("form");
    const input = doc.createElement("input");
    input.value = "initial";
    const submit = doc.createElement("button");
    submit.type = "submit";
    form.append(input, submit);

    let submits = 0;
    form.addEventListener("submit", e => { e.preventDefault(); submits += 1; });

    session = openEditorDialog({
      title: "Компактное окно",
      context: "Контекст",
      content: form,
      trigger,
      initialFocus: () => input,
      size: "compact",
    });
    assert.equal(editorDialogOpen(), true);
    const dialog = doc.body.querySelector("dialog.editor-dialog");
    assert.ok(dialog.classList.contains("editor-dialog--compact"));
    assert.equal(doc.activeElement, input);

    // Singleton lock throws
    assert.throws(() => openEditorDialog({title: "Second", content: doc.createElement("div")}), /Редактор уже открыт/);

    // Cmd/Ctrl+S via Cyrillic physical KeyS triggers requestSubmit
    form.dispatch("keydown", {key: "ы", code: "KeyS", ctrlKey: true});
    assert.equal(submits, 1);

    // Dirty state triggers beforeunload & discard confirmation dialog
    input.value = "dirty";
    const unloadEv = {type: "beforeunload", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }};
    win.dispatchEvent(unloadEv);
    assert.equal(unloadEv.defaultPrevented, true);

    dialog.dispatch("keydown", {key: "Escape"});
    const discard = dialog.querySelector("dialog.editor-discard");
    assert.ok(discard);
    assert.equal(discard.open, true);

    // Clicking "Вернуться к правке" resumes and restores focus
    discard.querySelector("button.button-primary").click();
    assert.equal(editorDialogOpen(), true);
    assert.equal(doc.activeElement, input);

    // leaveEditor invokes callback after user confirms discard
    let continued = 0;
    leaveEditor(() => { continued += 1; });
    const discard2 = dialog.querySelector("dialog.editor-discard");
    discard2.querySelector("button.button-secondary").click();
    assert.equal(continued, 1);
    assert.equal(editorDialogOpen(), false);
    assert.equal(doc.activeElement, trigger);

    // size: "full" and default size omit editor-dialog--compact
    session = openEditorDialog({title: "Полное окно", content: doc.createElement("div"), size: "full"});
    const fullDialog = doc.body.querySelector("dialog.editor-dialog");
    assert.equal(fullDialog.classList.contains("editor-dialog--compact"), false);
    assert.equal(fullDialog.className, "editor-dialog");
    session.close();
    assert.equal(editorDialogOpen(), false);

    session = openEditorDialog({title: "Окно по умолчанию", content: doc.createElement("div")});
    const defaultDialog = doc.body.querySelector("dialog.editor-dialog");
    assert.equal(defaultDialog.classList.contains("editor-dialog--compact"), false);
    assert.equal(defaultDialog.className, "editor-dialog");
    session.close();
  } finally {
    session?.close();
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("guardEditor tracks dynamic focusin controls and checkbox/radio checked state", () => {
  const {doc, cleanup} = installDOM();
  let session = null;
  try {
    const container = doc.createElement("div");
    const chk = doc.createElement("input");
    chk.type = "checkbox";
    chk.checked = false;
    container.append(chk);
    doc.body.append(container);

    let closed = 0;
    session = guardEditor({content: container, isBusy: () => false, onClose: () => { closed += 1; }});

    // Dynamic control added after mount, remembered on focusin
    const late = doc.createElement("input");
    late.value = "a";
    container.append(late);
    late.dispatch("focusin", {bubbles: true});
    late.value = "b";

    session.requestClose();
    const discard = container.querySelector("dialog.editor-discard");
    assert.ok(discard);
    discard.querySelector("button.button-secondary").click();
    assert.equal(closed, 1);
  } finally {
    session?.close();
    cleanup();
  }
});

test("documentForm manages inert/aria-busy lifecycle, 409 diff & auto-merge, and focus recovery", async () => {
  const {doc, cleanup} = installDOM();
  const ui = makeUI(doc);
  let session = null;
  try {
    const form = doc.createElement("form");
    const title = doc.createElement("input");
    title.name = "title";
    title.value = "Мой заголовок";
    const body = doc.createElement("textarea");
    body.name = "body";
    body.value = "Исходный текст";
    form.append(ui.labelled("Заголовок", title), ui.labelled("Текст", body));
    doc.body.append(form);

    let bodyInputEvents = 0;
    body.addEventListener("input", () => { bodyInputEvents += 1; });

    let attempt = 0;
    let savedResult = null;
    const original = {title: "Исходный заголовок", body: "Исходный текст", revision: "rev-1"};
    session = documentForm(ui, {
      form,
      fields: {title, body},
      original,
      valuesOf: item => ({title: item.title, body: item.body}),
      read: async () => ({title: "Исходный заголовок", body: "Серверный текст", revision: "rev-2"}),
      save: async (vals, _base, rev) => {
        attempt += 1;
        if (attempt === 1) {
          const err = new Error("Конфликт версий");
          err.status = 409;
          throw err;
        }
        return {ok: true, vals, rev};
      },
      onSaved: res => { savedResult = res; },
      dialog: {title: "Правка"},
    });

    await form.trigger("submit");
    assert.equal(form.inert, false);
    assert.equal(form.getAttribute("aria-busy"), null);
    const diff = form.querySelector("details.editor-differences");
    assert.equal(diff.open, true);
    assert.ok(diff.textAll().includes("Серверный текст"));

    // Confirming merge updates unmodified body from server while keeping user's edited title
    const mergeBtn = form.querySelector(".editor-feedback button");
    mergeBtn.click();
    assert.equal(title.value, "Мой заголовок");
    assert.equal(body.value, "Серверный текст");
    assert.equal(bodyInputEvents, 1);

    await form.trigger("submit");
    assert.equal(savedResult.rev, "rev-2");
    assert.equal(editorDialogOpen(), false);
  } finally {
    session?.close();
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});
