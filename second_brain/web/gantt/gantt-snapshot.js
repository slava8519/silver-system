import {uiText} from "../shared/i18n.js";
import {dateLabels, dateText} from "./gantt-axis.js";
import {cardLinks} from "./gantt-detail.js";
import {planSourceLink} from "../shared/note-links.js";
import {readinessText} from "./gantt-detail-text.js";
import {planScopeLabel} from "./gantt-scope.js";
import {evidence} from "./gantt-okr-source.js";
import {appendMembers} from "./gantt-members.js";

export function snapshotInspector(ui, {plan, row, root, urlFor, choose, deselect}) {
  const {node, link, button, notice, api} = ui;
  const markdownLink = cardLinks(ui, root);
  const panel = node("section", "cycle-row");
  panel.setAttribute("aria-label", uiText("Работа на момент закрытия"));
  const heading = node("div", "gantt-pane-heading");
  const title = node("h2", "", row.title || row.id); title.tabIndex = -1;
  const close = button("×", "gantt-close", deselect);
  close.setAttribute("aria-label", uiText("Снять выделение"));
  heading.append(title, close);
  panel.append(heading);
  if (row.exclusion) panel.append(node("p", "gantt-scope-label", planScopeLabel(row.exclusion)));
  const context = [row.kind === "milestone" ? uiText("Веха") : null, row.directionTitle, row.projectTitle].filter(Boolean);
  if (context.length) panel.append(node("p", "gantt-context", context.join(" · ")));
  const columns = node("div", "cycle-columns");
  const saved = node("div");
  saved.append(node("h3", "", uiText("Даты при закрытии")));
  if (row.missing) saved.append(node("p", "gantt-context", uiText("На момент закрытия карточка была недоступна.")));
  else {
    const dates = node("dl", "gantt-facts");
    if (row.readiness?.value != null) {
      const reading = node("dd", "", readinessText(row.readiness));
      if (row.readiness.reason) reading.append(node("p", "gantt-context", row.readiness.reason));
      if (row.readiness.source) reading.append(evidence(ui, root, row.readiness.source));
      dates.append(node("dt", "", uiText("Готовность при закрытии")), reading);
    }
    for (const [field, label] of Object.entries(dateLabels)) {
      if (field === "start" && row.kind === "milestone") continue;
      dates.append(node("dt", "", label), node("dd", "", row[field] ? dateText(row[field]) : uiText("Нет даты")));
    }
    saved.append(dates);
  }
  if (row.snapshotLine) {
    const source = planSourceLink(ui, uiText("Снимок · строка ") + row.snapshotLine + " ↗", "snapshot", plan.id, row.id);
    source.title = plan.path; saved.append(source);
  }

  appendMembers(ui, {row, plan, choose}, {facts: saved});
  const current = node("details", "cycle-current");
  current.append(node("summary", "", uiText("Текущая карточка и активные планы")));
  const paths = node("div");
  current.append(paths);
  current.addEventListener("toggle", async () => {
    if (!current.open) return;
    paths.textContent = uiText("Ищем карточку по ID…");
    try {
      const location = await api("plan/task-location?id=" + encodeURIComponent(row.id));
      if (!current.isConnected) return;
      paths.replaceChildren(markdownLink(uiText("Открыть текущую карточку в Obsidian ↗"), location.path));
      if (location.plans.length) {
        const list = node("ul");
        for (const item of location.plans) {
          const li = node("li"); li.append(link(item.title, urlFor(item.id, row.id), "text-link")); list.append(li);
        }
        paths.append(node("p", "", uiText("Открыть эту работу в активном плане")), list);
      } else paths.append(node("p", "gantt-context", uiText("Работа пока не входит в активный план.")));
    } catch (error) {
      paths.replaceChildren(notice(error.status === 404 ? uiText("Текущая карточка с этим ID не найдена.") : error.message));
    }
  });
  columns.append(saved, current); panel.append(columns);
  return panel;
}
