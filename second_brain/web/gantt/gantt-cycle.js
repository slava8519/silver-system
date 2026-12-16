import {uiText} from "../shared/i18n.js";
import {formatLocalDateTime} from "../shared/date-format.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {dateLabels, dateText, dayOf, isoDay} from "./gantt-axis.js";
import {cardLinks} from "./gantt-detail.js";

export {snapshotInspector} from "./gantt-snapshot.js";

export function closedStamp(value) {
  return formatLocalDateTime(value);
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
  if (editorDialogOpen()) return;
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
    content:panel, size:"full", isBusy:() => dismiss.disabled});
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
      else content.append(node("p", "empty-state gantt-empty", uiText("В этом плане пока нет выбранных работ.")));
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
