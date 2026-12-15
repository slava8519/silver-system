// Markdown edits use UTF-16 offsets, as do the DOM and the form's textarea.
export function replace(start, end, text) {
  return {from:start, to:end, replacement:text, selectionStart:start + text.length, selectionEnd:start + text.length};
}

const graphemes = typeof Intl.Segmenter === "function" && new Intl.Segmenter(undefined, {granularity:"grapheme"});

// Browser target ranges can include invisible closing delimiters when joining
// two lines. Delete one source grapheme, including a complete emoji sequence.
export function deleteAt(value, offset, backward) {
  const index = backward ? offset - 1 : offset;
  if (index < 0 || index >= value.length) return null;
  if (value[index] === "\n") return replace(index, index + 1, "");
  const start = value.lastIndexOf("\n", index) + 1;
  const end = value.indexOf("\n", index);
  if (graphemes) {
    const part = graphemes.segment(value.slice(start, end < 0 ? undefined : end)).containing(index - start);
    return replace(start + part.index, start + part.index + part.segment.length, "");
  }
  const from = /[\uDC00-\uDFFF]/.test(value[index]) && index > 0 ? index - 1 : index;
  return replace(from, from + (value.codePointAt(from) > 65535 ? 2 : 1), "");
}

export function removeListPrefix(row, offset) {
  if (!row.line.classList.contains("md-item")) return null;
  const prefix = row.line.firstElementChild.textContent;
  return offset === row.start + prefix.length ? replace(row.start, offset, "") : null;
}

// Never let a browser word/line range eat a hidden link destination, a
// neighbouring line or a list marker. At a line boundary only join the lines.
export function deleteSpan(value, row, offset, type, target) {
  const backward = type.endsWith("Backward");
  if (backward) {
    const prefix = removeListPrefix(row, offset);
    if (prefix) return prefix;
  }
  const first = row.start, last = first + row.text.length;
  if (type.startsWith("deleteContent") || offset === (backward ? first : last)) {
    return deleteAt(value, offset, backward);
  }
  if (type.startsWith("deleteWord")) {
    const text = backward ? [...value.slice(first, offset)].reverse().join("") : value.slice(offset, last);
    const size = /^[ \t]*[\p{L}\p{M}\p{N}_]*/u.exec(text)[0].length;
    if (!size) return deleteAt(value, offset, backward);
    return backward ? replace(offset - size, offset, "") : replace(offset, offset + size, "");
  }
  if (!target) return null;
  if (backward) return replace(Math.max(first, target.start), offset, "");
  return replace(offset, Math.min(last, target.end), "");
}

export function lineBreak(row, start, end) {
  const match = row.kind === "text" && /^(\s*)([-+*]|\d+[.)]|>)([ \t]+)(\[[ xX]\][ \t]+)?/.exec(row.text);
  if (!match || start < row.start + match[0].length) return replace(start, end, "\n");
  if (start === end && !row.text.slice(match[0].length).trim()) {
    return replace(row.start, row.start + row.text.length, "");
  }
  const [, indent, marker, spaces, check] = match;
  const next = marker.replace(/^\d+/, n => String(Number(n) + 1));
  return replace(start, end, "\n" + indent + next + spaces + (check ? "[ ] " : ""));
}

export function taskEdit(row, selection) {
  const check = row.line.querySelector(".md-check");
  if (!check) return null;
  const offset = Number(check.dataset.offset);
  const from = row.start + offset;
  return {from, to:from + 1, replacement:row.text[offset] === " " ? "x" : " ",
    selectionStart:selection.start, selectionEnd:selection.end, backward:selection.backward};
}

export function editHistory(updateButtons) {
  const undo = [], redo = [];
  let last;
  function update() {
    updateButtons(!undo.length, !redo.length);
  }
  function record(before, after, type) {
    const time = Date.now();
    const adjacent = type && last?.type === type && time - last.time < 900 &&
      before.start === before.end && before.start === last.end;
    if (!adjacent) {
      undo.push(before);
      if (undo.length > 100) undo.shift();
    }
    last = {type, time, end:after.end};
    redo.length = 0;
    update();
  }
  function move(current, forward) {
    const stack = forward ? redo : undo;
    if (!stack.length) return null;
    (forward ? undo : redo).push(current);
    last = null;
    const state = stack.pop();
    update();
    return state;
  }
  function reset() {
    last = null;
    undo.length = redo.length = 0;
    update();
  }
  reset();
  return {record, move, reset};
}
