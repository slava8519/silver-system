import {node} from "./dom.js";
import {uiText} from "./i18n.js";
import {liveView} from "./markdown-live-view.js";
import {keepCaretVisible, liveSelection, sourceRange} from "./markdown-live-selection.js";
import {deleteSpan, editHistory, lineBreak, removeListPrefix, replace, taskEdit} from "./markdown-live-edit.js";
import {formatMarkdown} from "./markdown-format.js";

function editorSurface(field, caption, feedback, inlineOnly) {
  const root = node("div", "markdown-live");
  field.hidden = true;
  caption.id = field.id + "-label";
  feedback.id = field.id + "-feedback";
  root.setAttribute("role", "textbox");
  root.setAttribute("contenteditable", "true");
  root.setAttribute("aria-multiline", String(!inlineOnly));
  root.setAttribute("aria-labelledby", caption.id);
  root.setAttribute("aria-describedby", feedback.id);
  if (field.required) root.setAttribute("aria-required", "true");
  root.dataset.placeholder = field.placeholder || uiText("Начните писать…");
  root.setAttribute("aria-placeholder", root.dataset.placeholder);
  caption.addEventListener("click", event => { event.preventDefault(); root.focus(); });
  field.addEventListener("invalid", event => {
    event.preventDefault();
    feedback.textContent = field.validationMessage || uiText("Заполните это поле.");
    root.setAttribute("aria-invalid", "true");
    root.focus();
    root.scrollIntoView({block:"nearest"});
  });
  return root;
}

// Use the form's Markdown as the source of truth. No conversion from rich HTML.
// Undo never depends on browser history of DOM nodes replaced during formatting.
export function markdownLive(field, caption, feedback, inlineOnly, updateButtons) {
  const root = editorSurface(field, caption, feedback, inlineOnly);
  const view = liveView(root, inlineOnly);
  const selection = liveSelection(root, field, view);
  const history = editHistory(updateButtons);
  let dispatching = false;
  function clearFeedback() {
    feedback.textContent = "";
    root.removeAttribute("aria-invalid");
  }
  function reload() {
    if (dispatching) return;
    clearFeedback();
    history.reset();
    view.draw(field.value);
    selection.set({start:0, end:0});
  }
  field.addEventListener("input", reload);
  reload();

  function snapshot() {
    return {value:field.value, ...selection.read()};
  }
  function display(state, reset = false) {
    clearFeedback();
    field.value = state.value;
    view.draw(field.value, reset);
    if (document.activeElement !== root) root.focus({preventScroll:true});
    selection.set(state);
    dispatching = true;
    try { field.dispatchEvent(new Event("input", {bubbles:true})); }
    finally { dispatching = false; }
    keepCaretVisible(root);
  }
  function apply(edit, type = "", before = snapshot(), reset = false) {
    if (!edit) return;
    const {from, to, replacement, selectionStart:start, selectionEnd:end, backward} = edit;
    const value = before.value.slice(0, from) + replacement + before.value.slice(to);
    if (field.maxLength >= 0 && value.length > field.maxLength && value.length > before.value.length) {
      feedback.textContent = uiText("Лимит поля — ") + field.maxLength + uiText(" символов.");
      if (reset) { view.draw(field.value, true); selection.set(before); }
      return;
    }
    const after = {value, start, end, backward};
    if (value !== before.value) history.record(before, after, type);
    display(after, reset);
  }
  function undo(forward = false) {
    const state = history.move(snapshot(), forward);
    if (state) display(state);
  }
  function format(id) {
    const before = snapshot();
    const edit = formatMarkdown(id, before.value, before.start, before.end);
    apply(edit, "", before);
  }
  bindInput({root, view, inlineOnly, selection, snapshot, apply, undo, format});
  return {root, undo, format};
}

function bindInput({root, view, inlineOnly, selection, snapshot, apply, undo, format}) {
  let composition = null, native = null;
  const sanitize = text => text.replace(/\r\n?|\n/g, inlineOnly ? " " : "\n");
  root.addEventListener("keydown", event => {
    if (event.isComposing || composition) { event.stopPropagation(); return; }
    const command = (event.ctrlKey || event.metaKey) && !event.altKey;
    const key = /^[a-z]$/i.test(event.key) ? event.key.toUpperCase() : event.code?.replace(/^Key/, "");
    if (command && key === "A") {
      event.preventDefault();
      selection.set({start:0, end:snapshot().value.length});
    } else if (command && (key === "Z" || key === "Y")) {
      event.preventDefault();
      undo(event.shiftKey || key === "Y");
    } else if (command && event.key === "Enter") {
      const current = selection.read();
      const edit = taskEdit(view.at(current.start), current);
      if (edit) { event.preventDefault(); apply(edit); }
    } else if (!command && !event.altKey && (event.key === "ArrowLeft" || event.key === "ArrowRight")) {
      selection.horizontal(event);
    } else if (event.key === "Backspace" && !command && !event.altKey) {
      const {start, end} = selection.read();
      const prefix = start === end && removeListPrefix(view.at(start), start);
      if (prefix) { event.preventDefault(); apply(prefix); }
    } else if (event.key === "Tab" && !command && !event.altKey) {
      moveCell(root, event, selection, view);
    }
  });
  root.addEventListener("beforeinput", event => {
    if (composition || event.isComposing) return;
    if (!event.cancelable) {
      const range = event.getTargetRanges?.()[0];
      native = {before:snapshot(), target:range && sourceRange(root, range)};
      return;
    }
    event.preventDefault();
    const {inputType:type} = event;
    const {start, end} = selection.read();
    const row = view.at(start);
    if (type === "historyUndo" || type === "historyRedo") undo(type === "historyRedo");
    else if (type === "insertParagraph" || type === "insertLineBreak") {
      if (!inlineOnly) apply(type === "insertParagraph" ? lineBreak(row, start, end) : replace(start, end, "\n"));
    } else if (type === "formatBold" || type === "formatItalic") {
      format(type === "formatBold" ? "bold" : "italic");
    } else if (type.startsWith("delete") || type.startsWith("insert")) {
      const range = event.getTargetRanges?.()[0];
      const target = range && sourceRange(root, range);
      const deleting = type.startsWith("delete");
      if (deleting && start === end) {
        apply(deleteSpan(snapshot().value, row, start, type, target), type);
        return;
      }
      const data = deleting ? "" : event.dataTransfer?.getData("text/plain") ?? event.data;
      if (data == null) return;
      const useTarget = target && type === "insertReplacementText";
      const span = useTarget ? target : {start, end};
      const group = type === "insertText" && !data.includes("\n") && start === end;
      apply(replace(span.start, span.end, sanitize(data)), group ? type : "");
    }
  });

  // The IME may rewrite neighbouring nodes (including folded delimiters). Use
  // only its committed text and the range from before composition started.
  root.addEventListener("compositionstart", () => { composition = snapshot(); });
  root.addEventListener("compositionend", event => {
    const before = composition;
    composition = null;
    if (!before) return;
    if (event.data) apply(replace(before.start, before.end, sanitize(event.data)), "", before, true);
    else {
      view.draw(before.value, true);
      selection.set(before);
    }
  });
  root.addEventListener("input", event => {
    event.stopPropagation();
    if (composition || event.isComposing) return;
    // Native spellcheck can update a range without a cancelable beforeinput.
    const before = native?.before || snapshot();
    const target = native?.target;
    native = null;
    if (target && event.data != null) {
      apply(replace(target.start, target.end, sanitize(event.data)), "", before, true);
      return;
    }
    const value = sanitize([...root.childNodes].map(line => line.textContent).join("\n"));
    const {start, end} = selection.read();
    apply({from:0, to:before.value.length, replacement:value, selectionStart:start, selectionEnd:end}, "", before, true);
  });
  for (const type of ["copy", "cut", "paste"]) {
    root.addEventListener(type, event => {
      if (!event.clipboardData) return;
      const {start, end, value} = snapshot();
      event.preventDefault();
      if (type === "paste") {
        const text = event.clipboardData.getData("text/plain");
        if (text) apply(replace(start, end, sanitize(text)));
      } else if (start !== end) {
        event.clipboardData.setData("text/plain", value.slice(start, end));
        if (type === "cut") apply(replace(start, end, ""));
      }
    });
  }
  root.addEventListener("drop", event => event.preventDefault());
  root.addEventListener("pointerdown", event => {
    if (event.target.closest(".md-check")) event.preventDefault();
  });
  root.addEventListener("click", event => {
    const check = event.target.closest(".md-check");
    if (!check) return;
    event.preventDefault();
    const row = view.at(Number(check.closest(".md-line").dataset.start));
    const position = row.start + row.line.firstElementChild.textContent.length;
    apply(taskEdit(row, {start:position, end:position}));
  });
}

function moveCell(root, event, selection, view) {
  const {start} = selection.read();
  const row = view.at(start);
  if (!row.columns) return;
  const cells = [...row.line.querySelectorAll(".md-cell")];
  function bounds(cell) {
    const range = document.createRange();
    range.selectNodeContents(cell);
    return sourceRange(root, range);
  }
  const i = cells.findIndex(cell => {
    const range = bounds(cell);
    return range.start <= start && range.end >= start;
  });
  if (i < 0) return;
  let cell = cells[i + (event.shiftKey ? -1 : 1)];
  if (!cell) {
    const step = event.shiftKey ? "previousElementSibling" : "nextElementSibling";
    let adjacent = row.line[step];
    if (adjacent?.classList.contains("md-separator")) adjacent = adjacent[step];
    if (!adjacent?.classList.contains("md-row")) return;
    cell = [...adjacent.querySelectorAll(".md-cell")].at(event.shiftKey ? -1 : 0);
  }
  if (!cell) return;
  event.preventDefault();
  const next = bounds(cell);
  const text = cell.textContent;
  const trimmed = text.trim();
  const from = next.start + (trimmed ? text.indexOf(trimmed) : Math.floor(text.length / 2));
  selection.set({start:from, end:from + trimmed.length});
  keepCaretVisible(root);
}
