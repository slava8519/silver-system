import {uiText} from "../shared/i18n.js";
import {renderConflictAction} from "../shared/conflict.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";

export function planScopeLabel(exclusion) {
  return exclusion ? uiText("Вне расчёта · ") + exclusion.reason : "";
}

export function planScopeButton(ui, {plan, kind, id, title, exclusion, refresh}) {
  if (!plan?.revision || plan.scope === "project" || plan.status === "closed" ||
      !["objective", "key_result", "task", "group"].includes(kind)) return null;
  const decision = plan.exclusions?.find(item => item.kind === kind && item.id === id) ||
    (exclusion?.kind === kind && exclusion.id === id ? exclusion : null);
  if (exclusion && !decision) return null;
  const label = decision ? uiText("Вернуть в расчёт") : uiText("Исключить из расчёта");
  const trigger = ui.button(label, "gantt-action gantt-scope-action", () => {
    if (editorDialogOpen()) return;
    const form = ui.node("form", "gantt-form dialog-form");
    form.append(ui.node("p", "gantt-decision-context", uiText("План · ") + plan.title));
    const reason = ui.node("input");
    if (decision) {
      form.append(ui.node("p", "", planScopeLabel(decision)));
      form.append(ui.node("p", "gantt-form-hint", uiText("Строка снова войдёт в расчёт. Доли пересчитаются по исходным весам.")));
    } else {
      reason.type = "text";
      reason.name = "reason";
      reason.required = true;
      reason.maxLength = 240;
      reason.placeholder = uiText("Например, перенос на следующий квартал");
      const hint = kind === "objective"
        ? uiText("Готовность цели сохранится. Доля каждой оставшейся цели в итоге периода будет одинаковой.")
        : uiText("Готовность строки сохранится. Доли оставшихся строк пересчитаются пропорционально их исходным весам.");
      form.append(ui.labelled(uiText("Причина исключения"), reason), ui.node("p", "gantt-form-hint", hint));
    }
    const submit = ui.node("button", "button button-primary", label);
    submit.type = "submit";
    const commands = ui.node("div", "work-tools");
    const feedback = ui.node("div", "gantt-form-feedback");
    feedback.setAttribute("role", "status");
    commands.append(submit, ui.button(uiText("Отменить"), "button button-secondary", () => dialog.requestClose()));
    form.append(commands, feedback);
    const dialog = openEditorDialog({title:label, context:title, trigger, content:form, size:"compact",
      initialFocus:decision ? submit : reason, isBusy:() => submit.disabled});
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = reason.disabled = true;
      try {
        await ui.api("plan/scope", {id:plan.id, kind, rowId:id, revision:plan.revision,
          reason:decision ? null : reason.value.trim()});
        dialog.close();
        await refresh(decision ? uiText("Строка возвращена в расчёт.") : uiText("Строка исключена из расчёта."));
      } catch (error) {
        renderConflictAction(feedback, error, {
          reloadLabel: uiText("Перечитать план"),
          buttonClass: "gantt-action",
          onReload: () => dialog.requestClose(() => refresh(uiText("План перечитан."))),
          noticeFn: ui.notice,
          buttonFn: ui.button
        });
      } finally { submit.disabled = reason.disabled = false; }
    });
  });
  return trigger;
}
