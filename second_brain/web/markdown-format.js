import {uiText} from "./workspace-language.js";
// Return one replacement so the textarea can apply a command in a single undo step.
function edit(from, to, replacement, selectedFrom = 0, selectedTo = replacement.length) {
  return {from, to, replacement, selectionStart:from + selectedFrom, selectionEnd:from + selectedTo};
}

const emphasis = {bold:["**", "__"], italic:["*", "_"], strike:["~~"], highlight:["=="]};

function encloses(text, start, end, open, close = open) {
  return start >= open.length && text.startsWith(open, start - open.length) && text.startsWith(close, end);
}

function markerAround(text, start, end, marker) {
  if (!encloses(text, start, end, marker)) return false;
  // A single star is also part of a bold delimiter. Treat a run of three as both styles.
  if (marker.length === 1) {
    const before = text.slice(0, start).match(marker === "*" ? /\*+$/ : /_+$/)[0];
    const after = text.slice(end).match(marker === "*" ? /^\*+/ : /^_+/)[0];
    return before.length % 2 === 1 && after.length % 2 === 1;
  }
  return true;
}

function toggleEmphasis(id, text, start, end) {
  const selected = text.slice(start, end);
  // Emphasis delimiters next to whitespace don't format the adjacent word.
  if (selected.trim()) {
    start += selected.length - selected.trimStart().length;
    end -= selected.length - selected.trimEnd().length;
  } else if (selected) return null;
  const value = text.slice(start, end) || uiText("текст");
  const markers = emphasis[id];
  for (const marker of markers) {
    if (start < end && markerAround(text, start, end, marker)) {
      return edit(start - marker.length, end + marker.length, value);
    }
    if (value.length > marker.length * 2 && value.startsWith(marker) && value.endsWith(marker)) {
      const inside = value.slice(marker.length, -marker.length);
      if (!inside.includes(marker) && markerAround(value, marker.length, value.length - marker.length, marker)) {
        return edit(start, end, inside);
      }
    }
  }
  const marker = markers.length === 2 && encloses(text, start, end, "_") ? markers[1] : markers[0];
  return edit(start, end, marker + value + marker, marker.length, marker.length + value.length);
}

function backticks(value, minimum) {
  let width = minimum;
  for (const match of value.matchAll(/`+/g)) width = Math.max(width, match[0].length + 1);
  return "`".repeat(width);
}

function inlineEdit(id, text, start, end) {
  if (Object.hasOwn(emphasis, id)) return toggleEmphasis(id, text, start, end);
  const selected = text.slice(start, end);
  if (id === "link") {
    const url = "https://";
    if (encloses(text, start, end, "](", ")")) return null;
    const label = (selected || uiText("текст ссылки")).replace(/[\\[\]]/g, "\\$&");
    const prefix = "[" + label + "](";
    return edit(start, end, prefix + url + ")", prefix.length, prefix.length + url.length);
  }
  if (id === "wiki") {
    if (selected && encloses(text, start, end, "[[", "]]")) return edit(start - 2, end + 2, selected);
    const name = selected || uiText("Название заметки");
    return edit(start, end, "[[" + name + "]]", 2, 2 + name.length);
  }
  const code = selected || uiText("код");
  const delimiter = backticks(code, 1);
  const needsPadding = /^`|`$/.test(code) || (code.startsWith(" ") && code.endsWith(" ") && code.trim());
  const pad = needsPadding ? " " : "";
  const open = delimiter + pad, close = pad + delimiter;
  if (selected && encloses(text, start, end, open, close)) return edit(start - open.length, end + close.length, selected);
  const span = /^(`+)(?!`)(.+?)(?<!`)\1$/.exec(selected);
  if (span && ![...span[2].matchAll(/`+/g)].some(run => run[0] === span[1])) {
    const value = span[2];
    return edit(start, end, value.startsWith(" ") && value.endsWith(" ") && value.trim() ? value.slice(1, -1) : value);
  }
  return edit(start, end, open + code + close, open.length, open.length + code.length);
}

function formatInline(id, text, start, end) {
  if (!text.slice(start, end).includes("\n")) return inlineEdit(id, text, start, end);
  // Inline Markdown in the reader ends at a line break. Keep empty lines and
  // apply the command separately to the selected portion of each other line.
  const changes = [];
  let offset = start;
  for (const line of text.slice(start, end).split("\n")) {
    if (line.trim()) {
      const change = inlineEdit(id, text, offset, offset + line.length);
      if (change) changes.push(change);
    }
    offset += line.length + 1;
  }
  if (!changes.length) return null;
  const first = changes[0], last = changes[changes.length - 1];
  let replacement = "", cursor = first.from;
  for (const change of changes) {
    replacement += text.slice(cursor, change.from) + change.replacement;
    cursor = change.to;
  }
  if (id === "link" || id === "wiki") {
    return edit(first.from, last.to, replacement, first.selectionStart - first.from, first.selectionEnd - first.from);
  }
  return edit(first.from, last.to, replacement);
}

const lineStyles = {
  h1:["# ", uiText("Заголовок")], h2:["## ", uiText("Заголовок")], h3:["### ", uiText("Заголовок")],
  bullet:["- ", uiText("Пункт")], ordered:["1. ", uiText("Пункт")], task:["- [ ] ", uiText("Задача")], quote:["> ", uiText("Цитата")]
};

function readPrefix(id, line) {
  if (id === "quote") {
    const quote = /^> ?/.exec(line);
    return {kind:quote ? "quote" : "", length:quote?.[0].length || 0};
  }
  const prefix = /^(?:(#{1,6})(?:[ \t]+|$)|([-*+]|\d+[.)])(?:[ \t]+|$)(?:\[([ xX])\](?:[ \t]+|$))?)/.exec(line);
  if (!prefix) return {kind:"", length:0};
  let kind = "bullet";
  if (prefix[1]) kind = "h" + prefix[1].length;
  else if (prefix[3]) kind = "task";
  else if (/^\d/.test(prefix[2])) kind = "ordered";
  return {kind, length:prefix[0].length};
}

function formatLines(id, text, start, end) {
  const from = text.slice(0, start).lastIndexOf("\n") + 1;
  const coveredEnd = end > start && text[end - 1] === "\n" ? end - 1 : end;
  const newline = text.indexOf("\n", coveredEnd);
  const to = newline < 0 ? text.length : newline;
  const rows = text.slice(from, to).split("\n").map(line => {
    const indent = line.match(/^[ \t]*/)[0];
    const prefix = readPrefix(id, line.slice(indent.length));
    const body = line.slice(indent.length + prefix.length);
    return {line, indent, prefix, body};
  });
  const nonblank = rows.filter(row => row.line.trim());
  const remove = nonblank.length > 0 && nonblank.every(row => row.prefix.kind === id);
  const [marker, placeholder] = lineStyles[id];
  const counters = new Map();
  let position = from, delta = 0, selectionStart = start, selectionEnd = end;
  const replacement = rows.map(({line, indent, prefix, body}) => {
    const oldPrefixLength = indent.length + prefix.length;
    let newPrefix = marker;
    if (remove || (rows.length > 1 && !line.trim())) newPrefix = "";
    else if (id === "ordered") {
      const depth = indent.replace(/\t/g, "    ").length;
      for (const previous of counters.keys()) if (previous > depth) counters.delete(previous);
      const number = (counters.get(depth) || 0) + 1;
      counters.set(depth, number);
      newPrefix = number + ". ";
    } else if (prefix.kind === id) newPrefix = line.slice(indent.length, oldPrefixLength);
    const needsSample = rows.length === 1 && !remove && !body;
    const newLine = indent + newPrefix + (needsSample ? placeholder : body);
    function move(offset) {
      const bodyOffset = Math.max(0, offset - position - oldPrefixLength);
      return position + delta + indent.length + newPrefix.length + bodyOffset;
    }
    if (start >= position && start <= position + line.length) selectionStart = move(start);
    if (end >= position && end <= position + line.length) selectionEnd = move(end) + (needsSample ? placeholder.length : 0);
    position += line.length + 1;
    delta += newLine.length - line.length;
    return newLine;
  }).join("\n");
  if (end > to) selectionEnd = end + delta;
  return {from, to, replacement, selectionStart, selectionEnd};
}

function blockEdit(id, text, start, end) {
  const selected = text.slice(start, end);
  // Insertion-only blocks never replace selected author text.
  if (id !== "fence") start = end;
  const left = text.slice(0, start), right = text.slice(end);
  const before = !left || left.endsWith("\n\n") ? "" : left.endsWith("\n") ? "\n" : "\n\n";
  const after = !right || right.startsWith("\n\n") ? "" : right.startsWith("\n") ? "\n" : "\n\n";
  if (id === "divider") {
    const block = before + "---" + (right ? after : "\n\n");
    const caret = before.length + "---\n\n".length;
    return edit(start, end, block, caret, caret);
  }
  if (id === "table") {
    const column = uiText("Столбец 1");
    const table = "| " + column + uiText(" | Столбец 2 |\n| --- | --- |\n| Значение | Значение |");
    return edit(start, end, before + table + after, before.length + 2, before.length + 2 + column.length);
  }
  const code = selected || uiText("код");
  const delimiter = backticks(code, 3);
  const open = before + delimiter + "\n";
  const close = (code.endsWith("\n") ? "" : "\n") + delimiter + after;
  return edit(start, end, open + code + close, open.length, open.length + code.length);
}

export function formatMarkdown(id, text, start, end) {
  if (Object.hasOwn(lineStyles, id)) return formatLines(id, text, start, end);
  if (id === "fence" || id === "divider" || id === "table") return blockEdit(id, text, start, end);
  if (Object.hasOwn(emphasis, id) || id === "link" || id === "wiki" || id === "code") return formatInline(id, text, start, end);
  return null;
}
