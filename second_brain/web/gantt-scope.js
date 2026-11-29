import {openEditorDialog} from "./editor-dialog.js";

export function planScopeLabel(exclusion) {
  return exclusion ? "Вне расчёта · " + exclusion.reason : "";
}

export function planScopeButton(ui, {plan, kind, id, title, exclusion, refresh}) {
  if (!plan?.revision || plan.scope === "project" || plan.status === "closed" ||
      !["objective", "key_result", "task", "group"].includes(kind)) return null;
  const decision = plan.exclusions?.find(item => item.kind === kind && item.id === id) ||
    (exclusion?.kind === kind && exclusion.id === id ? exclusion : null);
  if (exclusion && !decision) return null;
  const label = decision ? "Вернуть в расчёт" : "Исключить из расчёта";
  const trigger = ui.button(label, "gantt-action gantt-scope-action", () => {
    const form = ui.node("form", "gantt-form gantt-decision-form");
    form.append(ui.node("p", "gantt-decision-context", "План · " + plan.title));
    const reason = ui.node("input");
    if (decision) {
      form.append(ui.node("p", "", planScopeLabel(decision)));
      form.append(ui.node("p", "gantt-form-hint", "Строка снова войдёт в расчёт. Доли пересчитаются по исходным весам."));
    } else {
      reason.type = "text";
      reason.name = "reason";
      reason.required = true;
      reason.maxLength = 240;
      reason.placeholder = "Например, перенос на следующий квартал";
      const hint = kind === "objective"
        ? "Готовность цели сохранится. Доля каждой оставшейся цели в итоге периода будет одинаковой."
        : "Готовность строки сохранится. Доли оставшихся строк пересчитаются пропорционально их исходным весам.";
      form.append(ui.labelled("Причина исключения", reason), ui.node("p", "gantt-form-hint", hint));
    }
    const submit = ui.node("button", "button button-primary", label);
    submit.type = "submit";
    const commands = ui.node("div", "work-tools");
    const feedback = ui.node("div", "gantt-form-feedback");
    feedback.setAttribute("role", "status");
    commands.append(submit, ui.button("Отменить", "button button-secondary", () => dialog.requestClose()));
    form.append(commands, feedback);
    const dialog = openEditorDialog({title:label, context:title, trigger, content:form,
      initialFocus:decision ? submit : reason, isBusy:() => submit.disabled});
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = reason.disabled = true;
      try {
        await ui.api("plan/scope", {id:plan.id, kind, rowId:id, revision:plan.revision,
          reason:decision ? null : reason.value.trim()});
        dialog.close();
        await refresh(decision ? "Строка возвращена в расчёт." : "Строка исключена из расчёта.");
      } catch (error) {
        feedback.replaceChildren(ui.notice(error.message));
        if (error.status === 409) feedback.append(ui.button("Перечитать план", "gantt-action", () => {
          dialog.requestClose(() => refresh("План перечитан."));
        }));
      } finally { submit.disabled = reason.disabled = false; }
    });
  });
  return trigger;
}
