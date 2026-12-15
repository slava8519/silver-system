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

// Both briefs and journal entries may contain fields. Only split text nodes
// after rendering Markdown so links, emphasis and code remain intact.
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
  const markers = /(?:^[ \t]*|\s+[•·]\s+)(Сделано|Дальше|Мешает|Блокеры?|Риски?|Решени[ея]|Сроки?|Следующий шаг|Outcome|Done|Next|Blockers?|Risks?|Decisions?|Due dates?|Next step)(?::|[ \t\u00a0]+[—–-])[ \t\u00a0]+|\s+·\s+/gi;
  let split = false, atStart = true;
  for (const child of [...paragraph.childNodes]) {
    if (child.nodeType !== 3) { content.push(child); atStart = false; continue; }
    const text = child.textContent;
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
  if (first?.nodeType !== 3) return;
  const stamp = /^(?:(\d{4}-\d{2}-\d{2})|(\d{2})\.(\d{2})\.(\d{4}|\d{2}))[.:][ \t\u00a0]+/.exec(first.textContent);
  if (!stamp || !paragraph.textContent.slice(stamp[0].length).trim()) return;
  const [prefix, iso, day, month, year] = stamp;
  const recorded = iso || [year.length === 2 ? "20" + year : year, month, day].join("-");
  if (date === recorded) first.textContent = first.textContent.slice(prefix.length);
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
