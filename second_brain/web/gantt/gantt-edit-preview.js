import {uiText} from "../shared/i18n.js";
import {progressText} from "./gantt-axis.js";
import {effectiveWeightLabels, fractionPercent} from "./gantt-okr-values.js";
import {appendRelated} from "./gantt-detail-text.js";

const score = (before, after) => progressText(before) + " → " + progressText(after);

function renderResult(ui, box, result) {
  const {node} = ui;
  const section = node("div", "gantt-impact");
  section.append(node("strong", "", result.title + " · " + score(result.before, result.after)));
  if (result.weight != null) section.append(node("p", "", uiText("Исходный вес") + " · " + fractionPercent(result.weight)));
  const before = effectiveWeightLabels({effectiveWeights: result.weightsBefore});
  const after = effectiveWeightLabels({effectiveWeights: result.weightsAfter});
  const ids = new Set([...before.keys(), ...after.keys()]);
  if (ids.size) {
    const list = node("ul", "gantt-weight-changes");
    for (const id of ids) {
      const row = node("li");
      row.append(node("span", "", result.titles?.[id] || id),
        node("span", "", (before.get(id) || "—") + " → " + (after.get(id) || "—")));
      list.append(row);
    }
    section.append(node("p", "gantt-byline", uiText("Доли в расчёте")), list);
  }
  if (result.missingWeights?.length) section.append(node("p", "", uiText("Без веса: ") + result.missingWeights.length));
  if (result.missingValues?.length) section.append(node("p", "", uiText("Без готовности: ") + result.missingValues.length));
  box.append(section);
}

function renderImpact(ui, box, change, proposal) {
  const {node} = ui;
  const {route, payload} = change;
  const {title, before, after, targetBefore, targetAfter, targetAlreadyPresent, children, results} = proposal;
  const removing = route === "plan/membership" && !payload.present;
  box.append(node("strong", "", [uiText("Предпросмотр"), title].filter(Boolean).join(" · ")));
  if (removing) {
    box.append(node("p", "", uiText("Строка исчезнет из плана и всех его КР. Карточка, история и зависимости сохранятся.")));
    if (proposal.parentId) box.append(node("p", "", uiText("Связь с родительской работой в этом плане будет снята.")));
    if (children?.length) box.append(node("p", "", uiText("В плане останутся без родителя") + " · " +
      children.map(item => item.title || item.id).join(", ")));
  }
  if (proposal.leavesPlan) box.append(node("p", "", uiText("Это последняя связь с планом. Чтобы сохранить строку после отвязки, сначала привяжите задачу напрямую к плану.")));
  if (payload.targetPlanId) box.append(node("p", "", targetAlreadyPresent
    ? uiText("Работа уже есть в выбранном плане. Её связи сохранятся, второй строки не появится.")
    : uiText("В выбранном плане появится та же карточка без новой связи с КР.")));
  if (removing && proposal.metricPoints?.length) box.append(node("p", "", uiText("Снимутся связи с контрольными точками метрик") + " · " +
    proposal.metricPoints.length));
  appendRelated(ui, box, proposal);
  for (const result of [...(results || []), ...(proposal.goals || [])]) renderResult(ui, box, result);
  box.append(node("p", "", uiText("Готовность плана · ") + score(before, after)));
  if (payload.targetPlanId) box.append(node("p", "", uiText("Готовность выбранного плана") + " · " + score(targetBefore, targetAfter)));
  if (!proposal.changed) box.append(node("p", "", uiText("Записывать изменения не требуется.")));
}

// A second submit confirms only the exact request that was previewed.
// Recheck the payload as well as DOM events for pickers with off-page selections.
export function previewChange(ui, form, submit, readChange, needsPreview = () => true) {
  const box = ui.node("div", "gantt-date-preview gantt-plan-preview");
  box.setAttribute("aria-live", "polite");
  form.append(box);
  const confirm = submit.textContent;
  let proposal;
  function reset() {
    proposal = null;
    box.replaceChildren();
    submit.textContent = needsPreview() ? uiText("Проверить изменения") : confirm;
  }
  reset();
  form.addEventListener("input", reset);
  form.addEventListener("change", reset);
  return async () => {
    const change = readChange();
    const {route, payload} = change;
    if (!needsPreview()) return {saved: await ui.api(route, payload)};
    const key = JSON.stringify([route, payload]);
    if (proposal?.key === key) {
      const {token} = proposal;
      reset();
      return {saved: await ui.api(route, {...payload, token})};
    }
    reset();
    const result = await ui.api(route, route === "plan/membership" ? payload : {...payload, preview: true});
    renderImpact(ui, box, change, result);
    if (result.changed && result.token) {
      proposal = {key, token:result.token};
      submit.textContent = change.confirm || confirm;
    }
    box.scrollIntoView({block:"nearest"});
    return null;
  };
}
