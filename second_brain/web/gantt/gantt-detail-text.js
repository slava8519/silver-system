import {uiText} from "../shared/i18n.js";
import {dateText, progressText} from "./gantt-axis.js";
import {updateByline, updateDocument} from "../shared/update-document.js";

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

export function readinessText(state) {
  if (state?.value == null) return uiText("Не указана");
  const basis = {estimate: uiText("Оценка"), fact: uiText("Факт")}[state.kind];
  const author = state.actor === "manual" ? uiText("Вручную") : state.actor === "ai"
    ? (state.ownerConfirmed ? uiText("ИИ · принято владельцем") : uiText("ИИ")) : "";
  return [progressText(state.value), basis, state.date && dateText(state.date), author].filter(Boolean).join(" · ");
}
