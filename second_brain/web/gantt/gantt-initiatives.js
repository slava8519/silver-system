export {taskDueText} from "./gantt-outcomes.js";
import {uiText} from "../shared/i18n.js";
import {progressValue, scheduleState, terminalState} from "./gantt-axis.js";

// A plan owns the parent links. A KR owns its explicit initiatives. Neither
// relation can be inferred from a title, an indentation level or a weight.
export function initiativeIndex(plan) {
  const members = new Map(), owners = new Map(), initiatives = new Set(), hidden = new Set();
  const enabled = plan?.objectives?.length > 0 && plan.scope !== "project" &&
    (plan.status !== "closed" || plan.metrics?.some(metric => metric.points?.length));
  if (!enabled) return {enabled, members, owners, initiatives, hidden};
  for (const metric of plan.metrics || []) {
    for (const point of metric.points || []) if (point.taskId) hidden.add(point.taskId);
  }
  for (const goal of plan.objectives) {
    for (const result of goal.results) for (const id of result.taskIds) initiatives.add(id);
  }
  const byId = new Map(plan.items.map(row => [row.id, row]));
  for (const row of plan.items) {
    if (!row.parentId || initiatives.has(row.id) || hidden.has(row.id)) continue;
    // Old plans may have several levels, or a detail that became an
    // independent initiative. Always stop at the nearest such initiative.
    let parent = byId.get(row.parentId);
    const seen = new Set([row.id]);
    while (parent && !initiatives.has(parent.id) && parent.parentId && !seen.has(parent.id)) {
      seen.add(parent.id);
      parent = byId.get(parent.parentId);
    }
    if (!parent || parent.missing || seen.has(parent.id) || hidden.has(parent.id)) continue;
    owners.set(row.id, parent);
    if (!members.has(parent.id)) members.set(parent.id, []);
    members.get(parent.id).push(row);
    hidden.add(row.id);
  }
  return {enabled, members, owners, initiatives, hidden};
}

export function workWarning(initiative, work, day) {
  if (work.missing) return uiText("Карточка недоступна");
  if (terminalState(work)) return "";
  const schedule = scheduleState(work, day);
  const dateWarning = schedule.kind === "overdue" || schedule.kind === "delay" ? schedule.text : "";
  const ready = progressValue(work.readiness?.value);
  if ((terminalState(initiative) || progressValue(initiative.readiness?.value) === 100) && ready !== null && ready < 100) {
    return [uiText("Сверить готовность"), dateWarning].filter(Boolean).join(" · ");
  }
  return dateWarning;
}

export function appendWorkCount(ctx, title, row, occurrence) {
  const members = ctx.initiatives.members.get(row.id);
  if (!members?.length) return;
  const {ui, onChoose, statusDay} = ctx;
  const warning = members.find(item => workWarning(row, item, statusDay));
  const label = ui.counted(members.length, [uiText("работа"), uiText("работы"), uiText("работ")]);
  const count = ui.button(label, "gantt-work-count",
    () => onChoose(row.id, {field: "members"}, false, occurrence));
  count.title = uiText("Работы в составе") + " · " + label;
  if (warning) {
    count.classList.add("has-warning");
    count.title += " · " + workWarning(row, warning, statusDay);
  }
  count.setAttribute("aria-label", count.title + " · " + row.title);
  title.append(count);
}
