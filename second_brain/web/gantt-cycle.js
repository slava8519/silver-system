import {uiLocale, uiText} from "./workspace-language.js";
import {openEditorDialog} from "./editor-dialog.js";
import {dateLabels, dateText, dayOf, isoDay} from "./gantt-axis.js";
import {cardLinks} from "./gantt-detail.js";
import {planSourceLink} from "./obsidian-workspace.js";
import {readinessText} from "./gantt-detail-text.js";
import {planScopeLabel} from "./gantt-scope.js";
import {evidence} from "./gantt-okr-source.js";

const stamp = new Intl.DateTimeFormat(uiLocale, {dateStyle: "long", timeStyle: "short"});

export function closedStamp(value) {
  return stamp.format(new Date(value));
}

export function closedDay(value) {
  const at = new Date(value);
  return dayOf([String(at.getFullYear()).padStart(4, "0"), String(at.getMonth() + 1).padStart(2, "0"),
    String(at.getDate()).padStart(2, "0")].join("-"));
}

export function timestampDateText(value) {
  const day = value ? closedDay(value) : null;
  return dateText(day === null ? value : isoDay(day));
}

// A historical import can have a known export day and no recorded day of actual closure.
export function archiveStamp(plan) {
  if (!plan.archiveDates) return null;
  const {closedOn, exportedOn} = plan.archiveDates;
  if (closedOn) return {text: uiText("Архивный цикл закрыт · ") + dateText(closedOn), date: closedOn, label: uiText("Закрытие")};
  if (exportedOn) return {text: uiText("Архивный снимок · выгрузка ") + dateText(exportedOn), date: exportedOn, label: uiText("Выгрузка")};
  return {text: uiText("Архивный снимок"), date: null, label: uiText("Фиксация снимка")};
}

export function cyclePreview(ui, plan, root, trigger, showClosed) {
  const {node, button, counted, api, notice} = ui;
  const markdownLink = cardLinks(ui, root);
  const panel = node("section", "cycle-preview");
  const planId = plan.id;
  const content = node("div");
  const actions = node("div", "work-tools");
  const feedback = node("div");
  feedback.setAttribute("role", "status");
  const confirm = button(uiText("Закрыть цикл и сохранить итог"), "button button-primary", save);
  const dismiss = button(uiText("Отменить"), "button button-secondary", () => dialog.requestClose());
  actions.append(confirm, dismiss);
  panel.append(content, actions, feedback);
  const dialog = openEditorDialog({title:uiText("Итог перед закрытием"), context:plan.title, trigger,
    content:panel, isBusy:() => dismiss.disabled});
  function finish() {
    dialog.close();
    showClosed();
  }
  let revision = null;

  async function load() {
    confirm.disabled = true;
    revision = null;
    content.replaceChildren();
    feedback.textContent = uiText("Читаем работы плана…");
    try {
      const proposal = await api("plan/close/preview", {id: planId});
      if (!panel.isConnected) return;
      if (proposal.status === "closed") { finish(); return; }
      const caption = node("p", "gantt-context", uiText("В снимок войдут состав плана и даты на момент закрытия."));
      if (proposal.okrCounts) {
        const {objectives, results} = proposal.okrCounts;
        caption.append(uiText(" Вместе с работами сохранятся ") + counted(objectives, [uiText("цель"), uiText("цели"), uiText("целей")]) +
          uiText(" и ") + counted(results, [uiText("ключевой результат"), uiText("ключевых результата"), uiText("ключевых результатов")]) +
          uiText(" с последними замерами."));
      }
      const table = node("table", "cycle-preview-table");
      const head = table.createTHead().insertRow();
      for (const label of [uiText("Работа"), ...Object.values(dateLabels)]) {
        const th = node("th", "", label); th.scope = "col"; head.append(th);
      }
      const body = table.createTBody();
      for (const row of proposal.items) {
        const tr = body.insertRow();
        const name = node("th"); name.scope = "row";
        if (row.path) {
          const source = markdownLink(row.title || row.id, row.path);
          source.title = uiText("Открыть в Obsidian · ") + row.path; name.append(source);
        } else name.textContent = row.title || row.id;
        if (row.missing) name.append(node("small", "", uiText("Карточка недоступна")));
        if (row.kind === "milestone") name.prepend(node("span", "gantt-milestone-label", uiText("Веха")), " ");
        tr.append(name);
        for (const [key, label] of Object.entries(dateLabels)) {
          const cell = tr.insertCell();
          cell.dataset.label = label; cell.textContent = row[key] ? dateText(row[key]) : "—";
        }
      }
      const tableBox = node("div", "cycle-preview-rows");
      tableBox.tabIndex = 0; tableBox.setAttribute("role", "region");
      tableBox.setAttribute("aria-label", uiText("Работы перед закрытием"));
      tableBox.append(table);
      feedback.replaceChildren();
      const counts = [counted(proposal.items.length, [uiText("работа"), uiText("работы"), uiText("работ")])];
      if (proposal.includedProjectCount) {
        counts.push(uiText("Явно включено проектов — ") + proposal.includedProjectCount);
      }
      content.append(caption, node("p", "cycle-count", counts.join(" · ")));
      if (proposal.items.length) content.append(tableBox);
      else content.append(node("p", "gantt-empty", uiText("В этом плане пока нет выбранных работ.")));
      revision = proposal.revision;
      confirm.disabled = false;
    } catch (error) { retry(error); }
  }

  function retry(error) {
    revision = null;
    confirm.disabled = true;
    feedback.replaceChildren(notice(error.message),
      button(uiText("Обновить предпросмотр"), "gantt-action", load));
  }

  async function save() {
    if (!revision || confirm.disabled) return;
    confirm.disabled = dismiss.disabled = true;
    try {
      await api("plan/close/apply", {id: planId, revision});
      if (panel.isConnected) finish();
    } catch (error) {
      if (panel.isConnected) retry(error);
    } finally { dismiss.disabled = false; }
  }
  load();
}

export function snapshotInspector(ui, {plan, row, root, urlFor, deselect}) {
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
