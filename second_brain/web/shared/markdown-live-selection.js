import {deleteAt} from "./markdown-live-edit.js";

// Browser ranges use positions in a text node or child indices in an element.
// Range.toString counts folded Markdown too, unlike Selection.toString/innerText.
function position(root, container, offset) {
  if (container === root) {
    const row = root.children[offset];
    if (row) return Number(row.dataset.start);
    const last = root.lastElementChild;
    return last ? Number(last.dataset.start) + last.textContent.length : 0;
  }
  const line = (container.nodeType === 3 ? container.parentElement : container)?.closest(".md-line");
  if (!line || line.parentElement !== root) return null;
  const range = document.createRange();
  range.selectNodeContents(line);
  range.setEnd(container, offset);
  return Number(line.dataset.start) + range.toString().length;
}

export function sourceRange(root, range) {
  const start = position(root, range.startContainer, range.startOffset);
  const end = position(root, range.endContainer, range.endOffset);
  return start == null || end == null ? null : {start, end};
}

function point(row, offset) {
  let index = offset - row.start;
  const walker = document.createTreeWalker(row.line, NodeFilter.SHOW_TEXT);
  let current = walker.nextNode();
  while (current) {
    if (index < current.textContent.length) return {node:current, offset:index};
    const next = walker.nextNode();
    // Prefer a visible character over the end of a folded opening delimiter.
    if (!next || (index === current.textContent.length && !current.parentElement.classList.contains("md-syntax"))) {
      return {node:current, offset:Math.min(index, current.textContent.length)};
    }
    index -= current.textContent.length;
    current = next;
  }
  return {node:row.line, offset:0};
}

function reveal(row, offset, active) {
  const {line} = row;
  const caret = point(row, offset);
  // Both edges belong to the editable token. Never leave a hidden delimiter
  // immediately under Backspace or Delete when approaching from plain text.
  if (caret.offset === 0 && caret.node.previousSibling?.dataset?.mdToken) active.add(caret.node.previousSibling);
  if (caret.offset === caret.node.textContent.length && caret.node.nextSibling?.dataset?.mdToken) active.add(caret.node.nextSibling);
  let parent = caret.node === line ? line : caret.node.parentElement;
  while (parent && parent !== line) {
    if (parent.dataset.mdToken) active.add(parent);
    parent = parent.parentElement;
  }
  const first = line.firstElementChild;
  const prefix = first?.classList.contains("md-syntax") && offset - row.start < first.textContent.length;
  const atSeparator = caret.node.parentElement?.classList.contains("md-syntax") &&
    caret.node.parentElement.parentElement === line;
  if (line.classList.contains("md-row")) {
    if (atSeparator) active.add(line);
  } else if (prefix || atSeparator || line.matches(".md-heading,.md-rule,.md-quote,.md-open,.md-close,.md-underline,.md-separator")) {
    active.add(line);
  }
  return caret;
}

// A document listener should never keep a closed editor alive. Selection changes
// are dispatched on the document, not on contenteditable elements.
const handlers = new WeakMap();
function selectionChanged() {
  handlers.get(document.activeElement)?.();
}

export function liveSelection(root, field, view) {
  let visible = new Set(), dragging = false, composing = false, navigating = false;
  function paint(start, end) {
    const active = new Set();
    let from, to;
    if (start != null && document.createTreeWalker) {
      from = reveal(view.at(start), start, active);
      to = start === end ? from : reveal(view.at(end), end, active);
    }
    for (const el of visible) if (!active.has(el)) el.classList.remove("md-active");
    for (const el of active) if (!visible.has(el)) el.classList.add("md-active");
    visible = active;
    return {from, to};
  }

  function read() {
    const selection = document.getSelection?.();
    if (selection?.rangeCount && root.contains(selection.anchorNode) && root.contains(selection.focusNode)) {
      const start = position(root, selection.anchorNode, selection.anchorOffset);
      const end = position(root, selection.focusNode, selection.focusOffset);
      if (start != null && end != null) return {start:Math.min(start,end), end:Math.max(start,end), backward:start > end};
    }
    return {start:field.selectionStart, end:field.selectionEnd, backward:field.selectionDirection === "backward"};
  }

  function sync() {
    if (composing || document.activeElement !== root) return;
    const {start, end, backward} = read();
    if (field.selectionStart !== start || field.selectionEnd !== end || (field.selectionDirection === "backward") !== backward) {
      field.setSelectionRange(start, end, backward ? "backward" : "forward");
    }
    if (!dragging) paint(start, end);
    if (navigating) {
      navigating = false;
      keepCaretVisible(root);
    }
  }

  function set({start, end, backward = false}) {
    field.setSelectionRange(start, end, backward ? "backward" : "forward");
    if (document.activeElement !== root) return;
    const {from, to} = paint(start, end);
    if (!from) return;
    const [anchor, focus] = backward ? [to, from] : [from, to];
    document.getSelection().setBaseAndExtent(anchor.node, anchor.offset, focus.node, focus.offset);
  }

  root.addEventListener("pointerdown", event => {
    navigating = false;
    if (event.button !== 0 || event.target.closest(".md-check")) return;
    dragging = true;
    const finish = () => {
      dragging = false;
      document.removeEventListener("pointerup", finish);
      document.removeEventListener("pointercancel", finish);
      sync();
    };
    document.addEventListener("pointerup", finish);
    document.addEventListener("pointercancel", finish);
  });
  handlers.set(root, sync);
  document.addEventListener("selectionchange", selectionChanged);
  root.addEventListener("keydown", event => {
    navigating = /^(?:Arrow\w+|PageUp|PageDown|Home|End)$/.test(event.key);
  });
  root.addEventListener("focus", () => {
    if (!dragging) set({start:field.selectionStart, end:field.selectionEnd, backward:field.selectionDirection === "backward"});
  });
  root.addEventListener("blur", () => paint(null, null));
  root.addEventListener("compositionstart", () => { composing = true; });
  root.addEventListener("compositionend", () => { composing = false; });
  // Native horizontal motion jumps over hidden delimiters. Walk the source
  // near those runs, leaving word, vertical and bidi navigation to the browser.
  function horizontal(event) {
    const {start, end, backward} = read();
    const left = event.key === "ArrowLeft";
    const focus = backward ? start : end;
    const row = view.at(focus);
    if (/[\u0590-\u08ff]/.test(row.text)) return;
    if (!row.line.querySelector(".md-syntax") &&
        focus !== row.start + (left ? 0 : row.text.length)) return;
    const grapheme = deleteAt(field.value, focus, left);
    const collapse = start !== end && !event.shiftKey;
    if (!collapse && !grapheme) return;
    const next = collapse ? (left ? start : end) : (left ? grapheme.from : grapheme.to);
    const anchor = event.shiftKey ? (backward ? end : start) : next;
    event.preventDefault();
    set({start:Math.min(anchor, next), end:Math.max(anchor, next), backward:next < anchor});
    keepCaretVisible(root);
  }
  return {read, set, horizontal};
}

// Scroll the caret, not the whole field, clear of the fixed dialog actions.
export function keepCaretVisible(root) {
  const selection = document.getSelection?.();
  if (!selection?.rangeCount || !root.contains(selection.focusNode)) return;
  const range = document.createRange();
  range.setStart(selection.focusNode, selection.focusOffset);
  range.collapse(true);
  let rect = range.getBoundingClientRect();
  if (!rect.height) {
    const el = range.startContainer;
    rect = (el instanceof Element ? el : el.parentElement).getBoundingClientRect();
  }
  const scroll = root.closest(".editor-dialog-scroll");
  const actions = root.closest("form")?.querySelector(":scope > .work-tools");
  const tools = root.closest(".markdown-editor").querySelector(".markdown-tools");
  const top = Math.max(0, scroll?.getBoundingClientRect().top || 0, tools.getBoundingClientRect().bottom) + 10;
  const bottom = Math.min(innerHeight, actions?.getBoundingClientRect().top ?? innerHeight) - 12;
  if (bottom < top + rect.height) return;
  const dy = rect.top < top ? rect.top - top : rect.bottom > bottom ? rect.bottom - bottom : 0;
  if (dy) (scroll || window).scrollBy(0, dy);
}
