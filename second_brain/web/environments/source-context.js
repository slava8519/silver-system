import {uiText} from "../shared/i18n.js";
import {directSourceLines, hasSourceBreak, sourceKeys} from "../shared/environment.js";

export const contextStates = new Map([
  ["candidate", uiText("Нужно проверить")],
  ["current", uiText("Актуально")],
  ["retired", uiText("Устарело")]
]);

export function contextLine({source, instance, resource, status, checked, purpose}) {
  return "- context: " + [source, instance, resource, status, checked || "-", purpose].join(" | ");
}

// Never let an unfinished field change Markdown visibility or the next row's index.
export function unsafeSourceValue(value) {
  return /[\x00-\x1f\x85\u2028\u2029]|%%|<!--/.test(value);
}

function unsafeValue(value) {
  return unsafeSourceValue(value) || value.includes("|");
}

export function contextValue(value) {
  return unsafeValue(value) ? value : value.trim();
}

export function unsafeContextField(row) {
  return ["instance", "resource", "purpose"].find(key => unsafeValue(row[key]));
}

export function contextIdentity({source, instance, resource}) {
  return JSON.stringify([source, instance, resource]);
}

function validDate(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return false;
  const parsed = new Date(value + "T00:00:00Z");
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}

function contextProblem(row, keys, repeated) {
  if (!row.editable) return ["", uiText("Проверьте строку context в Markdown. Нужны шесть полей с разделителем « | ».")];
  const {source, instance, resource, status, checked, purpose} = row;
  const unsafe = unsafeContextField(row);
  if (unsafe) return [unsafe, uiText("Уберите вертикальную черту, переносы строк и разметку комментариев.")];
  if (!keys.has(source)) return ["source", uiText("Выберите объявленный ключ MCP или добавьте источник в карточку.")];
  for (const [field, value, limit] of [["instance", instance, 100], ["resource", resource, 160], ["purpose", purpose, 320]]) {
    if (!value) return [field, uiText("Заполните экземпляр, ресурс и назначение подсказки.")];
    if ([...value].length > limit) return [field, uiText("Сократите поле до указанного числа символов · ") + limit];
  }
  if (repeated) return ["resource", uiText("У этого источника уже есть подсказка для того же экземпляра и ресурса.")];
  if (!contextStates.has(status)) return ["status", uiText("Выберите актуальность подсказки.")];
  if (!validDate(checked) && !(checked === "-" && status !== "current")) {
    return ["checked", uiText("Укажите дату проверки. Для актуальной подсказки она обязательна.")];
  }
  return null;
}

export function contextProblems(rows, keys) {
  const ids = rows.map(contextIdentity);
  const counts = new Map();
  for (const id of ids) counts.set(id, (counts.get(id) || 0) + 1);
  return rows.map((row, index) => contextProblem(row, keys, counts.get(ids[index]) > 1));
}

// Preserve raw line indexes and untouched whitespace. Invalid rows stay in the
// draft for repair. As on the server, a conflicting row invalidates both hints.
export function contextRows(text, available = sourceKeys(text)) {
  const rows = [], raw = text.split(/\r\n?|\n/);
  directSourceLines(text).forEach((line, index) => {
    // Replacing a line containing a comment delimiter can expose hidden sources.
    if (raw[index] !== line || !line.startsWith("- context:")) return;
    const fields = line.slice("- context:".length).split(" | ").map(value => value.trim());
    const [source, instance, resource, status, checked, purpose] = fields;
    const editable = line.startsWith("- context: ") && !hasSourceBreak(line) &&
      fields.length === 6 && (checked === "-" || validDate(checked));
    rows.push({index, editable, source, instance, resource, status, checked, purpose});
  });
  const issues = contextProblems(rows, new Set(available));
  rows.forEach((row, index) => { row.problem = issues[index]; });
  return rows;
}

// Insert above a handwritten subsection. A new declaration precedes its draft hints.
export function insertSources(text, additions, declarations = false) {
  if (!text) return additions.join("\n");
  const lines = text.split("\n"), direct = directSourceLines(text);
  const marker = declarations ? direct.findIndex((line, i) => line === lines[i] && line.startsWith("- context:")) : -1;
  let index = marker === -1 ? direct.length : marker;
  while (index && !lines[index - 1].trim()) index--;
  lines.splice(index, 0, ...additions);
  return lines.join("\n");
}

// Only replace a line already rendered as a structured hint from this exact card.
// Keep everything else, including examples, ordinary links and unresolved rows.
export function sourceProse(text, contexts) {
  if (!contexts.length) return text;
  const displayed = new Set(contexts.map(contextLine));
  const omitted = new Set(contextRows(text).filter(row => row.editable && displayed.has(contextLine(row)))
    .map(row => row.index));
  return text.split(/\r?\n/).filter((_, index) => !omitted.has(index)).join("\n");
}
