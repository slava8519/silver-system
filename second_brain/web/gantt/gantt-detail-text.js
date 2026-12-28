import {uiText} from "../shared/i18n.js";
import {dateText, progressText} from "./gantt-axis.js";
import {kindPrefix} from "./gantt-tree.js";
import {updateByline, updateDocument} from "../shared/update-document.js";

export function okrTitle(group, title) {
  if (!group) return uiText("Инициатива") + " " + title;
  return [kindPrefix(group.label, title), title].filter(Boolean).join(" · ");
}

export function progressCaption(value, estimate, draftShowMode = false) {
  if (draftShowMode) return uiText("Драфт · без текущих %");
  if (value == null) return uiText("Готовность не указана");
  return uiText("Готовность") + " " + (estimate ? "≈" : "") + progressText(value);
}

export function authorText(entry) {
  return updateByline(entry, {compact:true});
}

export function byline(entry) {
  return updateByline(entry, {compact:true, summary:true});
}

export function inspectorText(ui, className, value, cardPath, markdownLink, options) {
  const doc = updateDocument({path:cardPath}, value, ui, {...options, nativeLink:markdownLink});
  doc.className = className;
  return doc;
}

export function readinessText(state, draftShowMode = false) {
  if (draftShowMode) return uiText("Запланировано");
  if (state?.value == null) return uiText("Не указана");
  const basis = {estimate: uiText("Оценка"), fact: uiText("Факт")}[state.kind];
  const author = state.actor === "manual" ? uiText("Вручную") : state.actor === "ai"
    ? (state.ownerConfirmed ? uiText("ИИ · принято владельцем") : uiText("ИИ")) : "";
  return [progressText(state.value), basis, state.date && dateText(state.date), author].filter(Boolean).join(" · ");
}

export function appendRelated(ui, box, proposal) {
  for (const [label, rows] of [[uiText("Сначала завершить"), proposal.predecessors], [uiText("Затем можно начать"), proposal.successors]]) {
    if (!rows?.length) continue;
    box.append(ui.node("p", "gantt-byline", label));
    for (const row of rows) {
      const facts = [row.title || row.id];
      if (row.start) facts.push(uiText("Плановое начало") + " " + dateText(row.start));
      if (row.finish) facts.push(uiText("Факт или прогноз завершения") + " " + dateText(row.finish));
      if (row.conflict) facts.push(uiText("Проверьте последовательность дат"));
      box.append(ui.node("p", row.conflict ? "gantt-impact-state is-changed" : "", facts.filter(Boolean).join(" · ")));
    }
  }
}
