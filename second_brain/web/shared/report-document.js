export {copyControls} from "./clipboard.js";
// Vault Markdown is rendered with text nodes and a fixed set of elements.
// A code span ends at a backtick run exactly as long as its opening run.
const codeSpan = /(?<!`)(?<ticks>`+)(?!`)(?<code>.+?)(?<!`)\k<ticks>(?!`)/;
const inlineTokens = new RegExp([
  /\\(?<escaped>[\\\[\]*_`|~=#+>.-])/, codeSpan,
  /\[\[(?<wiki>[^\]\n]+?)\]\]/,
  /\[(?<label>(?:\\.|[^\]\\])+)\]\((?<target><[^>]+>|(?:[^()\s]|\([^()\s]*\))+)\)/,
  /(?<marks>\*+|_+|~~|==)/
].map(pattern => pattern.source).join("|"), "gu");
const tableTokens = new RegExp([/\\./, /\[\[[^\]]*\]\]/, codeSpan, /[^|`\\[]+/, /./]
  .map(pattern => pattern.source).join("|"), "gu");

const inlineTags = {"*":"em", "_":"em", "**":"strong", "__":"strong", "~~":"del", "==":"mark"};

// Keep open markers as literal text until a closing run can wrap their contents.
// Links and code have already become single nodes, so their punctuation is literal.
function formatRun(parts, open, marks, before, after, wrap) {
  const char = marks[0], punctuation = /[\p{P}\p{S}]/u;
  const left = /\S/.test(after) && (!punctuation.test(after) || /\s/.test(before) || punctuation.test(before));
  const right = /\S/.test(before) && (!punctuation.test(before) || /\s/.test(after) || punctuation.test(after));
  let remaining = marks.length;
  if (right && (char !== "_" || !left || punctuation.test(after))) {
    while (remaining && open[char].length) {
      const start = open[char].at(-1);
      if (start.index === parts.length - 1) break;
      const width = Math.min(2, start.count, remaining);
      const marker = char.repeat(width);
      const element = document.createElement(inlineTags[marker]);
      for (const child of parts.splice(start.index + 1)) element.append(child);
      // An unmatched marker inside a completed span stays literal inside it.
      for (const stack of Object.values(open)) {
        while (stack.length && stack.at(-1).index > start.index) stack.pop();
      }
      start.count -= width;
      remaining -= width;
      if (start.count) parts[start.index] = char.repeat(start.count);
      else { parts.pop(); open[char].pop(); }
      parts.push(wrap(element, marker, marker));
    }
  }
  if (!remaining) return;
  if (left && (char !== "_" || !right || punctuation.test(before))) open[char].push({index:parts.length, count:remaining});
  parts.push(char.repeat(remaining));
}

// The reader resolves names and entities. The editor keeps the source around
// the same semantic nodes so selection offsets always refer to the Markdown.
export function renderMarkdownInline(parent, value, handlers) {
  const {plain, escape, wrap, link, wikiLink, blockIds} = handlers;
  const parts = [], open = {"*":[], "_":[], "~":[], "=":[]};
  let end = 0;
  for (const match of value.matchAll(inlineTokens)) {
    if (match.index > end) parts.push(plain(value.slice(end, match.index)));
    end = match.index + match[0].length;
    const {escaped, code, ticks, wiki, label, target, marks} = match.groups;
    if (marks) formatRun(parts, open, marks, value[match.index - 1] || " ", value[end] || " ", wrap);
    else if (escaped) parts.push(escape(escaped));
    else if (code) {
      const element = document.createElement("code");
      const pad = code.startsWith(" ") && code.endsWith(" ") && code.trim() ? " " : "";
      element.textContent = pad ? code.slice(1, -1) : code;
      parts.push(wrap(element, ticks + pad, pad + ticks));
    } else if (wiki) parts.push(wikiLink(wiki));
    else if (label) parts.push(link(label, target));
  }
  const tail = value.slice(end);
  const block = blockIds && /(?:^|\s)\^([A-Za-z0-9-]+)\s*$/.exec(tail);
  if (block) parent.id = "md-block-" + block[1];
  for (const part of parts) parent.append(part);
  const rest = block ? tail.slice(0, block.index) : tail;
  if (rest) parent.append(plain(rest));
}

function appendInline(parent, value, linkFor, resolveWiki) {
  renderMarkdownInline(parent, value, {
    plain:decodeEntities,
    escape:char => char,
    wrap:element => element,
    blockIds:Boolean(resolveWiki),
    wikiLink(wiki) {
      if (!resolveWiki) return "[[" + wiki + "]]";
      const [dest, ...alias] = wiki.replace(/\\\|/g, "|").split("|");
      const [path, ...heading] = dest.split("#");
      const filename = path.split("/").pop().replace(/\.md$/i, "");
      const name = alias.join("|").trim() || [filename, heading.join("#")].filter(Boolean).join(" › ") || dest;
      return resolveWiki(name, dest.trim());
    },
    link(label, target) {
      const name = decodeEntities(label.replace(/\\([\\\[\]*_`])/g, "$1"));
      return linkFor?.(name, target.replace(/^<|>$/g, "")) || name;
    },
  });
}

function decodeEntities(value) {
  return value.replace(/&(amp|lt|gt|quot);/g, (_, name) => ({amp: "&", lt: "<", gt: ">", quot: '"'}[name]));
}

// Preserve whitespace and optional outer pipes for source-offset based editing.
export function splitTableRow(line) {
  const cells = [""];
  for (const [token] of line.matchAll(tableTokens)) {
    if (token === "|") cells.push("");
    else cells[cells.length - 1] += token;
  }
  const before = cells.length > 1 && !cells[0].trim() ? cells.shift() + "|" : "";
  const after = cells.length > 1 && !cells.at(-1).trim() ? "|" + cells.pop() : "";
  return {before, cells, after};
}

function tableCells(line) {
  return splitTableRow(line).cells.map(text => text.trim());
}

const listItem = /^(\s*)([-+*]|\d+[.)])\s+(.*)$/;
const atx = /^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)/;
const underline = /^ {0,3}(=+|-+)[ \t]*$/;

function tableHeader(lines, index) {
  const separator = lines[index + 1];
  if (!lines[index].text.includes("|") || separator?.kind !== "text" ||
      !/^\s*\|?\s*:?-+:?\s*\|/.test(separator.text)) return null;
  const header = tableCells(lines[index].text), cells = tableCells(separator.text);
  return header.length === cells.length && cells.every(cell => /^:?-+:?$/.test(cell)) ? header : null;
}

// Resolve underlines against complete paragraphs before rendering or copying them.
// A table row, list continuation or fenced example cannot become a section title.
function headings(lines, source) {
  const output = [];
  let paragraphStart = null, inList = false;
  for (let index = 0; index < lines.length; index++) {
    const row = lines[index], line = row.text;
    const header = row.kind === "text" && tableHeader(lines, index);
    if (header) {
      output.push({...row, header}, lines[++index]);
      const start = output.length - 2;
      while (lines[index + 1]?.kind === "text" && lines[index + 1].text.includes("|")) output.push(lines[++index]);
      if (source) {
        output[start + 1].kind = "separator";
        for (let i = start; i < output.length; i++) output[i].columns = header.length;
      }
      paragraphStart = null;
      inList = false;
      continue;
    }
    const mark = row.kind === "text" && underline.exec(line);
    if (mark && paragraphStart !== null) {
      const level = mark[1][0] === "=" ? 1 : 2;
      if (source) {
        for (let i = paragraphStart; i < output.length; i++) output[i].level = level;
        output.push({kind:"underline", text:line});
      } else {
        const title = output.slice(paragraphStart).map(item => item.text.trim()).join(" ");
        output.length = paragraphStart;
        output.push({kind:"heading", level, text:title});
      }
      paragraphStart = null;
      inList = false;
      continue;
    }
    const listContinuation = inList && /^\s/.test(line);
    const heading = row.kind === "text" && atx.exec(line);
    if (heading) {
      output.push({kind:"heading", level:heading[1].length,
        text:source ? line : (heading[2] || "").replace(/(?:^|[ \t]+)#+[ \t]*$/, "").trim()});
    } else if (source || row.kind !== "comment") output.push(row);
    inList = row.kind === "text" && !heading && (listItem.test(line) || listContinuation || (inList && !line));
    if (row.kind !== "text" || !line.trim() || mark || heading || inList ||
        /^(?: {4}| {0,3}(?:\t|>|<|\^[A-Za-z0-9-]+\s*$|\[[^\]]+\]:|(?:\*[ \t]*){3,}$|(?:_[ \t]*){3,}$))/.test(line)) {
      paragraphStart = null;
    } else if (paragraphStart === null) paragraphStart = output.length - 1;
  }
  return output;
}

function markdownTable(header, rows, inline) {
  const wrap = document.createElement("div");
  wrap.className = "markdown-table";
  const table = document.createElement("table");
  function group(tag, cellTag, lines) {
    const section = document.createElement(tag);
    for (const values of lines) {
      const row = document.createElement("tr");
      header.forEach((_, index) => {
        const cell = document.createElement(cellTag);
        if (cellTag === "th") cell.scope = "col";
        inline(cell, values[index] || "");
        row.append(cell);
      });
      section.append(row);
    }
    table.append(section);
  }
  group("thead", "th", [header]);
  group("tbody", "td", rows);
  wrap.append(table);
  return wrap;
}

// Keep comment and fence handling identical in the reader and in plain-text copies.
export function markdownLines(markdown, source = false) {
  const lines = [];
  let fence = "", comment = false;
  const raw = markdown.replace(/\r\n?/g, "\n").split("\n");
  for (let line of raw) {
    const delimiter = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (fence) {
      const closing = delimiter?.[1].startsWith(fence) && !delimiter[2].trim();
      lines.push({kind:closing ? "close" : "code", text:line});
      if (closing) fence = "";
      continue;
    }
    // A backtick in a backtick fence's info string makes it an ordinary line.
    // This also lets a long inline code span begin at the very start of a line.
    if (delimiter && !comment && (delimiter[1][0] !== "`" || !delimiter[2].includes("`"))) {
      fence = delimiter[1];
      lines.push({kind:"open", text:line});
      continue;
    }
    let visible = "";
    if (!comment && !line.includes("<!--")) {
      lines.push({kind:"text", text:line});
      continue;
    }
    while (line) {
      if (comment) {
        const end = line.indexOf("-->");
        if (end < 0) break;
        line = line.slice(end + 3);
        comment = false;
        continue;
      }
      // A comment delimiter between matching inline backticks is literal code.
      const token = /<!--|`+/.exec(line);
      if (!token) { visible += line; break; }
      visible += line.slice(0, token.index);
      line = line.slice(token.index + token[0].length);
      if (token[0] === "<!--") {
        comment = true;
      } else {
        const end = [...line.matchAll(/`+/g)].find(run => run[0] === token[0]);
        const count = end ? end.index + end[0].length : 0;
        visible += token[0] + line.slice(0, count);
        line = line.slice(count);
      }
    }
    lines.push(visible.trim() ? {kind:"text", text:visible} : {kind:"comment", text:""});
  }
  const result = headings(lines, source);
  if (source) result.forEach((row, i) => {
    if (row.text !== raw[i]) result[i] = {kind:"comment", text:raw[i]};
  });
  return result;
}

export function reportDocument(markdown, linkFor, {wikiLink = null, omitTitle = null} = {}) {
  const doc = document.createElement("div");
  doc.className = "report-prose";
  const inline = (el, value) => appendInline(el, value, linkFor, wikiLink);
  const lists = [];
  let paragraph = null, codeBlock = null;
  const lines = markdownLines(markdown);
  for (let index = 0; index < lines.length; index++) {
    const {kind, text:line} = lines[index];
    if (kind === "close") { codeBlock = null; continue; }
    if (kind === "code") { codeBlock.append(line + "\n"); continue; }
    if (kind === "open") {
      codeBlock = document.createElement("pre");
      doc.append(codeBlock);
      paragraph = null;
      lists.length = 0;
      continue;
    }
    if (kind === "heading") {
      const level = lines[index].level;
      const element = document.createElement("h" + Math.max(2, level));
      element.className = "markdown-heading-" + level;
      inline(element, line);
      if (level !== 1 || doc.children.length || element.textContent.trim() !== omitTitle) doc.append(element);
      paragraph = null;
      lists.length = 0;
      continue;
    }
    const block = wikiLink && /^\^([A-Za-z0-9-]+)\s*$/.exec(line);
    if (block && doc.lastElementChild) {
      doc.lastElementChild.id = "md-block-" + block[1];
      continue;
    }
    const header = lines[index].header;
    if (header) {
      const rows = [];
      index++;
      while (lines[index + 1]?.kind === "text" && lines[index + 1].text.includes("|")) rows.push(tableCells(lines[++index].text));
      doc.append(markdownTable(header, rows, inline));
      lists.length = 0;
      paragraph = null;
      continue;
    }
    const item = listItem.exec(line);
    if (item) {
      const indent = item[1].replace(/\t/g, "    ").length;
      const tag = /\d/.test(item[2]) ? "ol" : "ul";
      while (lists.length && lists[lists.length - 1].indent > indent) lists.pop();
      if (lists.length && lists[lists.length - 1].indent === indent && lists[lists.length - 1].tag !== tag) lists.pop();
      if (!lists.length || lists[lists.length - 1].indent < indent) {
        const list = document.createElement(tag);
        if (tag === "ol") list.setAttribute("start", String(parseInt(item[2], 10)));
        (lists.length ? lists[lists.length - 1].node.lastElementChild : doc).append(list);
        lists.push({indent, tag, node: list});
      }
      paragraph = document.createElement("li");
      const task = /^\[([ xX])\]\s+(.*)/.exec(item[3]);
      if (task) {
        const check = document.createElement("input");
        check.type = "checkbox";
        check.checked = task[1] !== " ";
        check.disabled = true;
        const label = document.createElement("label");
        label.append(check, " ");
        inline(label, task[2]);
        paragraph.className = "markdown-task";
        paragraph.append(label);
      } else inline(paragraph, item[3]);
      lists[lists.length - 1].node.append(paragraph);
      continue;
    }
    if (line.trim() && /^\s/.test(line) && paragraph?.tagName === "LI") {
      paragraph.append("\n");
      inline(paragraph, line.trimStart());
      continue;
    }
    if (paragraph && paragraph.tagName !== "P") paragraph = null;
    if (!line.trim()) { paragraph = null; continue; }
    lists.length = 0;
    if (/^ {0,3}>/.test(line)) {
      const quote = document.createElement("blockquote");
      let quotedParagraph = null;
      for (;; index++) {
        const content = lines[index].text.replace(/^ {0,3}>[ \t]?/, "");
        if (!content.trim()) quotedParagraph = null;
        else {
          if (!quotedParagraph) {
            quotedParagraph = document.createElement("p");
            quote.append(quotedParagraph);
          } else if (/(?: {2,}|\\)$/.test(lines[index - 1].text)) quotedParagraph.append(document.createElement("br"));
          else quotedParagraph.append("\n");
          inline(quotedParagraph, content.replace(/\\$/, ""));
        }
        if (lines[index + 1]?.kind !== "text" || !/^ {0,3}>/.test(lines[index + 1].text)) break;
      }
      doc.append(quote);
      paragraph = null;
    } else if (/^ {0,3}(?:-{3,}|\*\*\*)\s*$/.test(line)) {
      doc.append(document.createElement("hr"));
      paragraph = null;
    } else {
      if (!paragraph) { paragraph = document.createElement("p"); doc.append(paragraph); }
      else if (/(?: {2,}|\\)$/.test(lines[index - 1]?.text)) paragraph.append(document.createElement("br"));
      else paragraph.append("\n");
      inline(paragraph, line.replace(/\\$/, ""));
    }
  }
  return doc;
}

// Preserve indents and the author's list markers when pasting into plain-text chat.
export function reportPlainText(markdown) {
  const lines = [];
  for (const {kind, text:line} of markdownLines(markdown)) {
    if (kind === "open" || kind === "close") continue;
    if (kind === "code") { lines.push(line); continue; }
    const span = document.createElement("span");
    appendInline(span, line, (label, target) =>
      /^https?:\/\//i.test(target) && label !== target ? label + " (" + target + ")" : label);
    lines.push(span.textContent);
  }
  return lines.join("\n");
}
