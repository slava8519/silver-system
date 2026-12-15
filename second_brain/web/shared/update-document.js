import {uiLocale, uiText} from "./i18n.js";
import {recordDocument} from "./record-document.js";

export function updateByline(item, {summary = false, compact = false} = {}) {
  if (!item) return "";
  const labels = [];
  if (item.acceptedByOwner) labels.push(uiText("ИИ · принято владельцем"));
  else if (item.author === "ai") {
    labels.push(compact ? uiText("ИИ") : summary ? uiText("Сводка ИИ") : uiText("Запись ИИ"));
  } else if (item.manual || item.author === "manual") {
    labels.push(compact ? uiText("Вручную") : uiText("Формулировка владельца"));
  } else if (item.author === "system") labels.push(uiText("Служебное событие"));
  if (item.provenance?.copiedFrom) labels.push(uiText("Копия из направления"));
  else if (item.provenance?.corrected) labels.push(uiText("Авторство исправлено"));
  if (summary && item.protected) labels.push(uiText("Защищено от автоматической замены"));
  if (summary && item.updated) {
    const stamp = new Date(item.updated);
    if (!Number.isNaN(stamp.valueOf())) labels.push(stamp.toLocaleDateString(uiLocale, {day:"numeric", month:"short", year:"numeric"}));
  }
  return labels.join(" · ");
}

// The semicolons in Markdown links, emphasis and code belong to those inline elements.
function fieldValue(ui, content) {
  const value = ui.node("dd");
  const items = [[]];
  for (const part of content) {
    if (typeof part !== "string") {
      items.at(-1).push(part);
      continue;
    }
    const [first, ...rest] = part.split(/;[ \t\u00a0]+/u);
    items.at(-1).push(first);
    for (const text of rest) items.push([text]);
  }
  if (items.length === 1 || items.some(item => item.every(part => typeof part === "string" && !part.trim()))) {
    value.append(...content);
    return value;
  }
  const list = ui.node("ul", "gantt-reading-items");
  for (const parts of items) {
    const item = ui.node("li");
    item.append(...parts);
    list.append(item);
  }
  value.append(list);
  return value;
}

const field = /(Сделано|Дальше|Мешает|Блокеры?|Риски?|Решени[ея]|Сроки?|Следующий шаг|Outcome|Done|Next|Blockers?|Risks?|Decisions?|Due dates?|Next step)(?::|[ \t\u00a0]+[—–-])[ \t\u00a0]+/;
const fieldStart = new RegExp("^" + field.source, "i");
const markers = new RegExp(String.raw`(?:^[ \t]*|\s+[•·]\s+)${field.source}|\s+·\s+`, "gim");

function plainEmphasis(node) {
  return (node?.tagName === "STRONG" || node?.tagName === "EM") && !node.firstElementChild;
}

// Only an entire, explicitly delimited label can join the surrounding text.
// Keep other emphasis, links and code as indivisible Markdown elements.
function readingParts(paragraph) {
  const nodes = [...paragraph.childNodes], parts = [];
  let text = "";
  for (const [index, node] of nodes.entries()) {
    if (node.nodeType === 3) { text += node.textContent; continue; }
    const next = nodes[index + 1];
    if (plainEmphasis(node) && next?.nodeType === 3 &&
        ((!parts.length && /^[ \t]*$/.test(text)) || /(?:\n[ \t]*|\s+[•·]\s+)$/.test(text))) {
      const label = node.textContent;
      const match = fieldStart.exec(label + next.textContent);
      if (match && label.length >= match[1].length && label.length <= match[0].length) {
        text += label;
        continue;
      }
    }
    if (text) parts.push(text);
    parts.push(node);
    text = "";
  }
  if (text) parts.push(text);
  return parts;
}

function readingBlocks(ui, paragraph, journalEntry) {
  const blocks = [];
  let fields = null, content = [], label = null;
  function finish() {
    if (label !== null) {
      if (!fields) { fields = ui.node("dl", "gantt-reading-fields"); blocks.push(fields); }
      const term = ui.node("dt", "", label);
      if (/^(мешает|блокеры?|риски?|blockers?|risks?)$/i.test(label)) term.className = "gantt-reading-risk";
      if (/^(?:решени[ея]|decisions?)$/i.test(label)) term.className = "gantt-reading-decision";
      fields.append(term, fieldValue(ui, content));
    } else if (content.length) {
      const p = ui.node("p");
      p.append(...content);
      blocks.push(p);
      fields = null;
    }
    content = [];
  }
  let split = false, atStart = true;
  for (const text of readingParts(paragraph)) {
    if (typeof text !== "string") { content.push(text); atStart = false; continue; }
    let from = 0;
    for (const marker of text.matchAll(markers)) {
      if (!marker[1] && !journalEntry) continue;
      if (marker[1] && !atStart && marker.index === 0 && !/[•·]/.test(marker[0])) continue;
      if (marker.index > from) content.push(text.slice(from, marker.index));
      finish();
      label = marker[1] || null;
      from = marker.index + marker[0].length;
      split = true;
    }
    if (text.length > from) content.push(text.slice(from));
    if (text.length) atStart = text.endsWith("\n");
  }
  if (!split) return [paragraph];
  finish();
  if (!blocks.length) return [paragraph];
  if (paragraph.id) blocks[0].id = paragraph.id;
  return blocks;
}

// Some older entries repeat their stamp at the start of the body. Keep
// differing dates (e.g. report vs. event), quotations and undated text.
function omitRepeatedDate(paragraph, date) {
  const first = paragraph.firstChild;
  const emphasis = plainEmphasis(first);
  const text = emphasis ? paragraph.childNodes[1] : first;
  if (text?.nodeType !== 3) return;
  const label = emphasis ? first.textContent : "";
  const stamp = /^((\d{4}-\d{2}-\d{2})|(\d{2})\.(\d{2})\.(\d{4}|\d{2}))(?:[.:]|[ \t\u00a0]+[—–-])[ \t\u00a0]+/.exec(label + text.textContent);
  if (!stamp || !paragraph.textContent.slice(stamp[0].length).trim()) return;
  const [prefix, formatted, iso, day, month, year] = stamp;
  if (emphasis && (label.length < formatted.length || label.length > prefix.length)) return;
  const recorded = iso || [year.length === 2 ? "20" + year : year, month, day].join("-");
  if (date !== recorded) return;
  if (emphasis) first.remove();
  paragraph.firstChild.textContent = text.textContent.slice(prefix.length - label.length);
}

export function updateDocument(record, text, ui, {nativeLink = null, journalEntry = false, eventDate = ""} = {}) {
  const doc = recordDocument(record, text, ui, {nativeLink});
  const first = doc.firstElementChild;
  if (eventDate && first?.tagName === "P") omitRepeatedDate(first, eventDate);
  const blocks = [...doc.children].flatMap(block =>
    block.tagName === "P" ? readingBlocks(ui, block, journalEntry) : [block]);
  doc.replaceChildren(...blocks);
  return doc;
}
