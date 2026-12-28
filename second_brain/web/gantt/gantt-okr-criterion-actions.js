import {uiText} from "../shared/i18n.js";
import {renderConflictAction} from "../shared/conflict.js";
import {editorDialogOpen, openEditorDialog, rememberFocus, restoreFocus} from "../shared/editor-dialog.js";
import {isoDay, todayDay} from "./gantt-axis.js";
import {sourcePicker} from "./gantt-okr-source.js";

function runCriterionDialog(ui, {title, context, trigger, submitLabel, build, reloadLabel = uiText("Перечитать карточку")}) {
  if (editorDialogOpen()) return null;
  const {node, button} = ui;
  const form = node("form", "gantt-form dialog-form");
  const {focus, onSubmit} = build(form);
  const errors = node("div");
  errors.setAttribute("role", "alert");
  const actions = node("div", "work-tools");
  const submit = node("button", "button button-primary", submitLabel);
  submit.type = "submit";
  actions.append(submit, button(uiText("Отмена"), "button button-secondary", () => dialog.requestClose()));
  form.append(errors, actions);
  const dialog = openEditorDialog({
    title,
    context,
    trigger,
    content: form,
    size: "compact",
    initialFocus: focus,
    isBusy: () => submit.disabled,
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled || !form.reportValidity()) return;
    const previousFocus = rememberFocus(form);
    errors.replaceChildren();
    submit.disabled = form.inert = true;
    try {
      const keepOpen = await onSubmit(submit, dialog, errors);
      if (!keepOpen) dialog.close();
    } catch (error) {
      renderConflictAction(errors, error, {
        reloadLabel,
        buttonClass: "text-link",
        onReload: () => dialog.requestClose(() => ui.go(location.hash)),
        noticeFn: ui.notice,
        buttonFn: ui.button,
      });
      errors.scrollIntoView?.({block: "nearest"});
    } finally {
      submit.disabled = form.inert = false;
      if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => errors.querySelector("button") || submit});
    }
  });
  return dialog;
}

export function openCriterionWeightModal(ui, result, criterion, done, trigger = null) {
  return runCriterionDialog(ui, {
    title: uiText("Вес критерия"),
    context: criterion.title,
    trigger,
    submitLabel: uiText("Сохранить вес"),
    build(form) {
      const weight = ui.node("input");
      weight.type = "text";
      weight.name = "weight";
      weight.inputMode = "decimal";
      weight.required = true;
      weight.value = criterion.weight != null ? String(criterion.weight) : "";
      form.append(ui.labelled(uiText("Вес критерия от 0 до 1"), weight));
      return {
        focus: weight,
        async onSubmit() {
          const saved = await ui.api("plan/okr/criterion-weight", {
            id: result.id,
            criterionId: criterion.id,
            weight: weight.value.trim(),
            revision: result.revision,
          });
          await done?.(uiText("Вес критерия обновлён."), "criteria", saved);
        },
      };
    },
  });
}

export function openCriterionShortLabelModal(ui, plan, result, criterion, done, trigger = null) {
  if (!plan?.id) return null;
  return runCriterionDialog(ui, {
    title: uiText("Короткая подпись в Ганте"),
    context: criterion.title,
    trigger,
    submitLabel: uiText("Сохранить"),
    build(form) {
      const label = ui.node("input");
      label.type = "text";
      label.name = "shortLabel";
      label.maxLength = 80;
      label.value = criterion.shortLabel || "";
      form.append(ui.labelled(uiText("Короткая подпись в Ганте"), label));
      const critKey = criterion.primary ? "primary" : criterion.id;
      const binding = (plan.metricBindings || []).find(
        b => b.resultId === result.id && (b.criterionId === critKey || b.criterionId === criterion.id),
      );
      const metricEntry = !binding ? (plan.metrics || []).find(
        m => m.resultId === result.id && (m.id === criterion.id || (criterion.primary && m.primary)),
      ) : null;
      const owner = binding?.owner
        || (metricEntry?.ownerKey ? metricEntry.ownerKey.split("/")[0] : null)
        || (criterion.ownerKey ? criterion.ownerKey.split("/")[0] : "result");
      const rawPoints = binding?.points || metricEntry?.points || criterion.points || [];
      const points = rawPoints.map(p => ({taskId: p.taskId, target: p.useTarget ? null : (p.target ?? null)}));
      return {
        focus: label,
        async onSubmit() {
          const saved = await ui.api("plan/metric", {
            id: plan.id,
            resultId: result.id,
            criterionId: criterion.id,
            owner,
            points,
            shortLabel: label.value.trim(),
            revision: plan.revision,
          });
          await done?.(uiText("Короткая подпись сохранена."), "criteria", saved);
        },
      };
    },
  });
}

export function openCriterionRenameModal(ui, result, criterion, done, trigger = null) {
  return runCriterionDialog(ui, {
    title: uiText("Переименовать критерий"),
    context: criterion.title,
    trigger,
    submitLabel: uiText("Сохранить"),
    build(form) {
      const title = ui.node("input");
      title.type = "text";
      title.name = "title";
      title.required = true;
      title.value = criterion.title || "";
      const shortLabel = ui.node("input");
      shortLabel.type = "text";
      shortLabel.name = "shortLabel";
      shortLabel.maxLength = 80;
      shortLabel.value = criterion.shortLabel || "";
      form.append(
        ui.labelled(uiText("Название критерия"), title),
        ui.labelled(uiText("Короткая подпись в Ганте"), shortLabel),
      );
      return {
        focus: title,
        async onSubmit() {
          const payload = {
            id: result.id,
            criterionId: criterion.id,
            title: title.value.trim(),
            revision: result.revision,
          };
          if (shortLabel.value.trim() !== (criterion.shortLabel || "")) {
            payload.shortLabel = shortLabel.value.trim();
          }
          const saved = await ui.api("plan/okr/criterion-rename", payload);
          await done?.(uiText("Критерий переименован."), "criteria", saved);
        },
      };
    },
  });
}

export function openCriterionResolveModal(ui, result, criterion, done, trigger = null) {
  return runCriterionDialog(ui, {
    title: uiText("Статус критерия"),
    context: criterion.title,
    trigger,
    submitLabel: uiText("Сохранить статус"),
    build(form) {
      const resSelect = ui.node("select");
      resSelect.name = "resolution";
      resSelect.required = true;
      for (const [val, text] of [
        ["measured", uiText("Закрыто по замерам")],
        ["accepted_by_stakeholder", uiText("Принято заказчиком (100% в ОКР)")],
        ["cancelled", uiText("Отменено (вне расчёта ОКР)")],
      ]) resSelect.append(ui.option(val, text));
      resSelect.value = criterion.resolution?.status || "accepted_by_stakeholder";
      const date = ui.node("input");
      date.type = "date";
      date.name = "date";
      date.required = true;
      date.max = isoDay(todayDay());
      date.value = criterion.resolution?.date || isoDay(todayDay());
      const reason = ui.node("input");
      reason.type = "text";
      reason.name = "reason";
      reason.value = criterion.resolution?.reason || "";
      const confirmed = ui.node("input");
      confirmed.type = "checkbox";
      confirmed.name = "ownerConfirmed";
      confirmed.checked = true;
      const confirmLabel = ui.node("label", "okr-tick");
      confirmLabel.append(confirmed, ui.node("span", "", uiText("Подтверждаю решение вручную")));
      const attach = ui.node("input");
      attach.type = "checkbox";
      attach.name = "withSource";
      const attachLabel = ui.node("label", "okr-tick");
      attachLabel.append(attach, ui.node("span", "", uiText("Приложить источник")));
      const holder = ui.node("div");
      let getSource = null;
      attach.addEventListener("change", () => {
        holder.replaceChildren();
        getSource = attach.checked ? sourcePicker(ui, holder) : null;
      });
      form.append(
        ui.labelled(uiText("Приёмка / статус"), resSelect),
        ui.labelled(uiText("Дата решения"), date),
        ui.labelled(uiText("Основание решения"), reason),
        confirmLabel,
        attachLabel,
        holder,
      );
      return {
        focus: resSelect,
        async onSubmit() {
          const payload = {
            id: result.id,
            criterionId: criterion.id,
            resolution: resSelect.value,
            date: date.value,
            ownerConfirmed: confirmed.checked,
            revision: result.revision,
            ...(reason.value.trim() ? {reason: reason.value.trim()} : {}),
            ...(getSource ? {source: getSource()} : {}),
          };
          const saved = await ui.api("plan/okr/criterion-resolve", payload);
          await done?.(uiText("Статус критерия сохранён."), "criteria", saved);
        },
      };
    },
  });
}

export function openCriterionDeleteModal(ui, result, criterion, done, trigger = null) {
  return runCriterionDialog(ui, {
    title: uiText("Удалить критерий"),
    context: criterion.title,
    trigger,
    submitLabel: uiText("Проверить удаление"),
    build(form) {
      const box = ui.node("div", "gantt-date-preview");
      box.append(ui.node("p", "", uiText("Удаление доступно только для критерия без замеров, исходных точек и статусов.")));
      form.append(box);
      let token = null;
      return {
        focus: null,
        async onSubmit(submit) {
          const base = {id: result.id, criterionId: criterion.id, revision: result.revision};
          if (!token) {
            const preview = await ui.api("plan/okr/criterion-delete", {...base, preview: true});
            token = preview.token;
            box.replaceChildren(
              ui.node("strong", "", uiText("Предпросмотр удаления")),
              ui.node("p", "", preview.primaryCleared
                ? uiText("Основной критерий будет удалён вместе с привязкой к КР.")
                : uiText("Критерий будет удалён без потери других критериев и задач.")),
            );
            submit.textContent = uiText("Удалить критерий");
            return true;
          }
          const saved = await ui.api("plan/okr/criterion-delete", {...base, token});
          await done?.(uiText("Критерий удалён."), "criteria", saved);
          return false;
        },
      };
    },
  });
}

export function criterionRowActions(ui, {plan = null, result, criterion, done, historical = false, draftShowMode = false}) {
  if (historical || !result || !criterion) return null;
  const wrap = ui.node("div", "kr-criterion-actions");
  const {button} = ui;
  wrap.append(
    button(uiText("Вес"), "okr-row-action", e => openCriterionWeightModal(ui, result, criterion, done, e.currentTarget)),
    button(uiText("Переименовать"), "okr-row-action", e => openCriterionRenameModal(ui, result, criterion, done, e.currentTarget)),
  );
  if (plan?.id) {
    wrap.append(button(uiText("Подпись"), "okr-row-action", e => openCriterionShortLabelModal(ui, plan, result, criterion, done, e.currentTarget)));
  }
  if (!draftShowMode) {
    wrap.append(button(uiText("Статус"), "okr-row-action", e => openCriterionResolveModal(ui, result, criterion, done, e.currentTarget)));
  }
  wrap.append(button(uiText("Удалить"), "okr-row-action", e => openCriterionDeleteModal(ui, result, criterion, done, e.currentTarget)));
  return wrap;
}
