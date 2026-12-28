import {uiText} from "../shared/i18n.js";
import {initiativeIndex} from "./gantt-initiatives.js";
export {appendWorkCount, initiativeIndex, taskDueText} from "./gantt-initiatives.js";
import {dayOf} from "./gantt-axis.js";
import {resolveKrKind} from "./kr-type-badge.js";

const KR_BAND_RANK = {monthly_metric: 0, quarterly_metric: 1, deadline: 2};

function sortRowsByKrBand(plan, rows) {
  if (!plan?.objectives?.length || !rows.some(entry => entry.kind === "result")) return rows;
  const meta = new Map();
  for (const goal of plan.objectives) {
    const resOrder = plan.planOrder?.resultOrder?.[goal.id] || [];
    const rankMap = new Map(resOrder.map((id, idx) => [id, idx]));
    for (const [idx, kr] of (goal.results || []).entries()) {
      const band = KR_BAND_RANK[resolveKrKind(kr)] ?? 2;
      const order = rankMap.has(kr.id) ? rankMap.get(kr.id) : resOrder.length + idx;
      meta.set(kr.id, {band, order});
    }
  }
  const byKey = new Map(rows.map(entry => [entry.key, entry]));
  const resultOwner = entry => {
    let cur = entry;
    while (cur && cur.kind !== "result") cur = cur.parentKey ? byKey.get(cur.parentKey) : null;
    return cur;
  };
  const out = [];
  for (let i = 0; i < rows.length;) {
    const entry = rows[i];
    if (entry.kind !== "result") { out.push(entry); i += 1; continue; }
    const objKey = entry.parentKey || "";
    const groups = [];
    while (i < rows.length) {
      const cur = rows[i];
      if (cur.kind !== "result" || (cur.parentKey || "") !== objKey) break;
      const block = [cur];
      i += 1;
      while (i < rows.length && resultOwner(rows[i]) === cur) { block.push(rows[i]); i += 1; }
      const info = meta.get(cur.id) || {band: 2, order: Number.MAX_SAFE_INTEGER};
      groups.push({block, idx: groups.length, ...info});
    }
    groups.sort((a, b) => a.band - b.band || a.order - b.order || a.idx - b.idx);
    for (const g of groups) out.push(...g.block);
  }
  return out;
}

export function kindPrefix(kind, title) {
  const head = ["КР", "KR"].includes(kind) ? /^(?:кр|ключевой результат|kr|key result)(?=$|[\s.·:—–№\d-])/iu : /^(?:цель|objective)(?=$|[\s.·:—–№\d-])/iu;
  return kind && !head.test(title.trim()) ? kind : "";
}

// Open a full OKR plan at result level. A link to a task must still reveal
// the task's own occurrence, including through a context-only parent.
export function revealTask(tree, selected, folded) {
  let entry = tree.find(entry => entry.kind === "task" && entry.id === selected && !entry.contextOnly);
  const nodes = new Map(tree.map(entry => [entry.key, entry]));
  while (entry?.parentKey) {
    folded.delete(entry.parentKey);
    entry = nodes.get(entry.parentKey);
  }
}

export function initialFolds(plan, scope, selected) {
  if (!plan.objectives?.length) return new Set();
  let tree = plan.tree || [];
  if (scope) {
    // When a link focuses one initiative, keep the other KRs at metric level.
    const goal = plan.objectives.find(item => item.id === scope);
    if (!selected || !goal || plan.status === "closed") return new Set();
    tree = treeRows(plan, scope, new Set());
    if (!tree.some(entry => entry.kind === "task" && entry.id === selected && !entry.contextOnly)) return new Set();
  }
  const folded = new Set(tree.filter(entry => entry.kind === "result" || entry.kind === "outside").map(entry => entry.key));
  if (selected) revealTask(tree, selected, folded);
  return folded;
}

// Keep all relationships visible. A shared task gets a single editable bar.
export function treeRows(plan, scope, folded) {
  const tree = plan.tree || [];
  const nodes = new Map(tree.map(entry => [entry.key, entry]));
  const items = new Map(plan.items.map(row => [row.id, row]));
  const unlinked = scope === "unlinked"
    ? new Set(plan.objectives.flatMap(goal => goal.results.flatMap(kr => kr.taskIds))) : null;
  const wanted = new Set();
  function includeAncestors(entry) {
    while (entry && !wanted.has(entry.key)) {
      wanted.add(entry.key);
      entry = nodes.get(entry.parentKey);
    }
  }
  if (!scope) for (const entry of tree) wanted.add(entry.key);
  else if (unlinked) {
    // A supporting subtask can be outside the KR's accounting even when its
    // parent contributes. This filter shows just those tasks, as a flat list.
    return plan.items.filter(row => !unlinked.has(row.id))
      .map(row => ({key: "unlinked/task/" + row.id, kind: "task", id: row.id, row, level: 0}));
  } else {
    const results = new Set([scope]);
    const goal = plan.objectives.find(item => item.id === scope);
    if (goal) for (const kr of goal.results) results.add(kr.id);
    for (const entry of tree) {
      if (results.has(entry.resultId) || entry.id === scope) includeAncestors(entry);
    }
  }
  const parents = new Set(tree.filter(entry => wanted.has(entry.key)).map(entry => entry.parentKey));
  const seen = new Set(), hidden = new Set();
  const display = [];
  for (const entry of tree) {
    if (!wanted.has(entry.key)) continue;
    const row = entry.kind === "task" ? items.get(entry.id) : undefined;
    const entryHidden = hidden.has(entry.parentKey);
    if (entryHidden || folded.has(entry.key)) hidden.add(entry.key);
    if (entryHidden) continue;
    const reference = entry.kind === "task" && (entry.contextOnly || seen.has(entry.id));
    if (entry.kind === "task" && !entry.contextOnly) seen.add(entry.id);
    display.push({...entry, row, reference, expandable: parents.has(entry.key)});
  }
  return display;
}

export function branchDates(entries, fields) {
  const spans = new Map();
  for (const entry of [...entries].reverse()) {
    const dates = entry.contextOnly ? [] : fields.map(field => entry.row?.[field]).filter(date => dayOf(date) !== null);
    const span = spans.get(entry.key);
    if (span) dates.push(span.start, span.end);
    if (!dates.length) continue;
    dates.sort();
    const current = {start: dates[0], end: dates[dates.length - 1]};
    spans.set(entry.key, current);
    if (entry.parentKey) {
      const parent = spans.get(entry.parentKey);
      spans.set(entry.parentKey, {start: parent && parent.start < current.start ? parent.start : current.start,
        end: parent && parent.end > current.end ? parent.end : current.end});
    }
  }
  return spans;
}

export function appendGroupLabel(node, pick, kind, label) {
  let badge = kind === "objective" ? uiText("Цель") : kind === "result" ? uiText("КР") : "";
  if (badge && !kindPrefix(badge, label)) {
    // Keep an explicit number from a matching title, never infer it from the visible row order.
    pick.title = label;
    label = label.trim().replace(/^(?:цель|objective|кр|ключевой результат|kr|key result)\s*/iu, "");
    const number = label.match(/^№?\s*(\d+(?:\.\d+)*)(?=$|[\s·:—–-]|\.(?!\d))/u);
    if (number) badge += " " + number[1];
    label = label.slice(number?.[0].length || 0).trimStart().replace(/^(?:[.·:—–]|-\s)\s*/u, "");
  }
  if (badge) pick.append(node("span", "gantt-tree-kind", badge), " ");
  if (label) pick.append(node("span", "gantt-group-label", label));
}

// Keep the full outline available for schedules, group journals and links.
// Only change the rows that the chart and its table actually draw.
export function chartRows(plan, scope, folded, index = initiativeIndex(plan)) {
  const rows = sortRowsByKrBand(plan, treeRows(plan, scope, folded));
  if (!index.enabled) return rows;
  const roots = new Map(rows.filter(entry => entry.kind === "result").map(entry => [entry.id, entry]));
  const outside = rows.find(entry => entry.kind === "outside");
  const outsideWork = outside && plan.tree.some(entry =>
    entry.kind === "task" && !entry.resultId && !entry.contextOnly && !index.hidden.has(entry.id));
  const display = [];
  for (const entry of rows) {
    if (entry.kind !== "task") {
      if (entry !== outside || outsideWork) display.push(entry);
      continue;
    }
    if (entry.contextOnly || index.hidden.has(entry.id)) continue;
    const root = entry.resultId ? roots.get(entry.resultId) : outside;
    display.push({...entry, parentKey: root?.key ?? null, level: root ? (root.level ?? 0) + 1 : 0, expandable: false});
  }
  return display;
}
