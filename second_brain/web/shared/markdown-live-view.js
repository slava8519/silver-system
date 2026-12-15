import {node} from "./dom.js";
import {uiText} from "./i18n.js";
import {liveInline} from "./markdown-live-inline.js";
import {markdownLines, splitTableRow} from "./report-document.js";

// A row always contains its exact source, even when some characters are folded.
// No derived text, placeholders or line breaks participate in source offsets.
function syntax(text) {
  return node("span", "md-syntax", text);
}

function tableRow(line, row) {
  const {before, cells, after} = splitTableRow(row.text);
  line.classList.add("md-row");
  if (row.header) line.classList.add("md-header");
  line.style.setProperty("--md-columns", String(row.columns));
  if (before) line.append(syntax(before));
  cells.forEach((value, i) => {
    if (i) line.append(syntax("|"));
    const cell = node("span", "md-cell");
    liveInline(cell, value);
    if (!value) cell.append(node("br"));
    line.append(cell);
  });
  if (after) line.append(syntax(after));
}

function listRow(line, match) {
  const [prefix, indent, marker, state] = match;
  const task = state !== undefined;
  line.classList.add("md-item");
  line.style.setProperty("--md-indent", Math.min(20, indent.replace(/\t/g, "    ").length) + "ch");
  line.append(syntax(prefix));
  if (task) {
    const check = node("input", "md-check");
    check.type = "checkbox";
    check.checked = state !== " ";
    check.tabIndex = -1;
    check.setAttribute("contenteditable", "false");
    check.setAttribute("aria-label", match.input.slice(prefix.length) || uiText("Задача"));
    check.dataset.offset = String(prefix.indexOf("[") + 1);
    line.classList.toggle("md-done", check.checked);
    line.append(check);
  } else {
    line.dataset.marker = /^\d/.test(marker) ? marker : "•";
  }
}

function renderLine(row) {
  const {text, kind, level} = row;
  const line = node("div", "md-line");
  if (kind === "separator" || kind === "underline" || kind === "open" || kind === "close") {
    line.classList.add("md-" + kind);
    line.append(syntax(text));
  } else if (kind === "comment" || kind === "code") {
    line.classList.add(kind === "code" ? "md-code" : "md-comment");
    line.append(text);
  } else if (row.columns) {
    tableRow(line, row);
  } else if (level) {
    line.classList.add("md-heading");
    line.dataset.level = level;
    const prefix = kind === "heading" ? text.match(/^ {0,3}#+[ \t]*/)[0] : "";
    const body = text.slice(prefix.length);
    const suffix = prefix && body.match(/(?:^|[ \t]+)#+[ \t]*$/)?.[0] || "";
    if (prefix) line.append(syntax(prefix));
    liveInline(line, body.slice(0, body.length - suffix.length));
    if (suffix) line.append(syntax(suffix));
  } else if (kind !== "inline" && /^ {0,3}(?:-{3,}|\*\*\*)\s*$/.test(text)) {
    line.classList.add("md-rule");
    line.append(syntax(text));
  } else {
    const list = kind === "inline" ? null : /^(\s*)([-+*]|\d+[.)])[ \t]+(?:\[([ xX])\](?:[ \t]+|$))?/.exec(text);
    const quote = kind === "inline" ? null : /^ {0,3}>[ \t]?/.exec(text);
    if (list) listRow(line, list);
    if (quote) {
      line.classList.add("md-quote");
      line.append(syntax(quote[0]));
    }
    liveInline(line, text.slice((list || quote)?.[0].length || 0));
  }
  if (!text) { line.classList.add("md-blank"); line.append(node("br")); }
  return line;
}

function sameRow(a, b) {
  return a.text === b.text && a.kind === b.kind && a.level === b.level &&
    a.columns === b.columns && !!a.header === !!b.header;
}

// Only replace changed rows. Preserve the DOM, scroll position and selection
// geometry of a long note's untouched prefix and suffix.
export function liveView(root, inlineOnly) {
  let rows = [];
  function draw(value, reset = false) {
    const next = inlineOnly ? value.split("\n").map(text => ({text, kind:"inline"})) : markdownLines(value, true);
    let first = 0, tail = 0;
    const overlap = reset ? 0 : Math.min(rows.length, next.length);
    while (first < overlap && sameRow(rows[first], next[first])) first++;
    while (tail < overlap - first && sameRow(rows.at(-tail - 1), next.at(-tail - 1))) tail++;
    if (!first && !tail) root.replaceChildren();
    else for (let i = first; i < rows.length - tail; i++) rows[i].line.remove();
    // Bound the variadic DOM calls even for pasted logs with 100k+ lines.
    for (let i = first; i < next.length - tail; i += 512) {
      const batch = next.slice(i, Math.min(i + 512, next.length - tail)).map(renderLine);
      if (!tail) root.append(...batch);
      else if (i) root.children[i - 1].after(...batch);
      else root.prepend(...batch);
    }
    let start = first ? rows[first - 1].start + rows[first - 1].text.length + 1 : 0;
    for (let i = 0; i < first; i++) next[i] = rows[i];
    for (let i = first; i < next.length; i++) {
      const row = next[i];
      row.start = start;
      row.line = root.children[i];
      if (row.line.dataset.start !== String(start)) row.line.dataset.start = String(start);
      start += row.text.length + 1;
    }
    rows = next;
    root.classList.toggle("md-empty", !value);
  }
  function at(offset) {
    let lo = 0, hi = rows.length;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (rows[mid].start <= offset) lo = mid;
      else hi = mid;
    }
    return rows[lo];
  }
  return {draw, at};
}
