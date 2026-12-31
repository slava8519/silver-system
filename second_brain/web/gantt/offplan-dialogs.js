import {uiText} from "../shared/i18n.js";
import {createRequest} from "../shared/api.js";
import {showToast} from "../shared/toast.js";
import {openFormActionDialog} from "../shared/editor-dialog.js";

async function refreshSaved(onSaved, result = undefined) {
  try {
    await onSaved?.(result);
  } catch (error) {
    showToast(uiText("Сохранено. Не удалось обновить страницу. ") + error.message, {kind: "error"});
  }
}

export function openPromoteDialog(ui, candidate, trigger, onSaved) {
  const {api, node, labelled} = ui;
  const create = createRequest(api, "promote");
  return openFormActionDialog(ui, {
    title: uiText("Выделить проект из направления"),
    context: candidate.directionTitle || "",
    trigger,
    submitLabel: uiText("Создать проект"),
    onReload: dialog => dialog.requestClose(() => (onSaved ? onSaved() : ui.go?.(location.hash))),
    build(form) {
      const titleInput = node("input");
      titleInput.type = "text";
      titleInput.required = true;
      titleInput.value = candidate.suggestedTitle || "";
      const summaryInput = node("input");
      summaryInput.type = "text";
      summaryInput.placeholder = uiText("Короткая цель проекта (необязательно)");
      const dueInput = node("input");
      dueInput.type = "date";
      const closeDesk = node("input");
      closeDesk.type = "checkbox";
      closeDesk.checked = true;
      const closeLabel = node("label", "activity-okr-filter");
      closeLabel.append(closeDesk, node("span", "", uiText("Закрыть перенесённые пункты «На столе» в направлении")));
      const hint = node("p", "gantt-context",
        uiText("Проект будет создан вне планов и OKR по умолчанию и сразу появится в общем Ганте «Проекты вне планов»."));
      form.append(
        labelled(uiText("Название проекта"), titleInput),
        labelled(uiText("Коротко о проекте"), summaryInput),
        labelled(uiText("Согласованный срок"), dueInput),
        closeLabel,
        hint,
      );
      return {
        focus: titleInput,
        async onSubmit({dialog}) {
          const payload = {
            id: candidate.directionId,
            revision: candidate.directionRevision,
            title: titleInput.value.trim(),
            closeDeskItems: closeDesk.checked,
          };
          if (candidate.entryIds?.length) payload.entryIds = candidate.entryIds;
          if (candidate.deskTexts?.length) payload.deskTexts = candidate.deskTexts;
          if (summaryInput.value.trim()) payload.summary = summaryInput.value.trim();
          if (dueInput.value) payload.due = dueInput.value;
          const result = await create("lifecycle/promote-to-project", payload);
          dialog.close();
          showToast(uiText("Проект создан вне планов."), {kind: "ok"});
          await refreshSaved(onSaved, result);
          return true;
        },
      };
    },
  });
}

export function openCreateKrTaskDialog(ui, candidate, trigger, onSaved) {
  const {api, node, labelled} = ui;
  const create = createRequest(api, "okr-init");
  return openFormActionDialog(ui, {
    title: uiText("Добавить задачу в КР"),
    context: candidate.krTitle || "",
    trigger,
    submitLabel: uiText("Создать и привязать"),
    onReload: dialog => dialog.requestClose(() => (onSaved ? onSaved() : ui.go?.(location.hash))),
    build(form) {
      const titleInput = node("input");
      titleInput.type = "text";
      titleInput.required = true;
      titleInput.value = candidate.suggestedTaskTitle || candidate.text || "";
      const hint = node("p", "gantt-context", uiText("План · ") + (candidate.planTitle || ""));
      form.append(labelled(uiText("Название задачи"), titleInput), hint);
      return {
        focus: titleInput,
        async onSubmit({dialog}) {
          await create("plan/okr/initiative", {
            id: candidate.krId,
            title: titleInput.value.trim(),
            revision: candidate.krRevision,
          });
          dialog.close();
          showToast(uiText("Задача добавлена в КР и Гант плана."), {kind: "ok"});
          await refreshSaved(onSaved);
          return true;
        },
      };
    },
  });
}

export function openIncludeProjectDialog(ui, project, data, trigger, onSaved) {
  const {api, node, option, labelled} = ui;
  const activePlans = data.activePlans || [];
  const activeKrs = (data.activeKeyResults || []).filter(
    kr => !project.direction || !kr.direction || kr.direction === project.direction,
  );
  return openFormActionDialog(ui, {
    title: uiText("Включить проект в план или КР"),
    context: project.title,
    trigger,
    submitLabel: activePlans.length ? uiText("Включить в план") : null,
    onReload: dialog => dialog.requestClose(() => (onSaved ? onSaved() : ui.go?.(location.hash))),
    build(form, {cancel}) {
      if (!activePlans.length) {
        form.append(node("p", "gantt-context", uiText("Нет активных планов для включения проекта.")), cancel);
        return {focus: cancel, mountActions: false, mountFooter: false};
      }
      const planSelect = node("select");
      planSelect.required = true;
      for (const plan of activePlans) {
        planSelect.append(option(plan.id, plan.hasOKR ? plan.title + " · OKR" : plan.title));
      }
      const krSelect = node("select");
      function fillKrs() {
        krSelect.replaceChildren(option("", uiText("Без привязки к конкретному КР")));
        for (const kr of activeKrs.filter(item => item.planId === planSelect.value)) {
          krSelect.append(option(kr.id, kr.title));
        }
      }
      fillKrs();
      planSelect.addEventListener("change", fillKrs);
      form.append(
        labelled(uiText("Активный план"), planSelect),
        labelled(uiText("Ключевой результат (необязательно)"), krSelect),
      );
      return {
        focus: planSelect,
        async onSubmit({dialog}) {
          const selectedPlan = activePlans.find(p => p.id === planSelect.value);
          const kr = krSelect.value && activeKrs.find(k => k.id === krSelect.value && k.planId === selectedPlan.id);
          if (krSelect.value && !kr) throw new Error(uiText("Ключевой результат не входит в выбранный план."));
          await api("plan/project-membership", {
            id: selectedPlan.id,
            projectId: project.id,
            present: true,
            revision: selectedPlan.revision,
            ...(kr ? {krId: kr.id, krRevision: kr.revision} : {}),
          });
          dialog.close();
          showToast(uiText("Проект перенесён в выбранный план."), {kind: "ok"});
          await refreshSaved(onSaved);
          return true;
        },
      };
    },
  });
}

export function openLinkTaskDialog(ui, task, data, trigger, onSaved) {
  const {api, node, option, labelled} = ui;
  const activeKrs = (data.activeKeyResults || []).filter(
    kr => !task.direction || !kr.direction || kr.direction === task.direction,
  );
  return openFormActionDialog(ui, {
    title: uiText("Привязать задачу к КР"),
    context: task.title,
    trigger,
    submitLabel: activeKrs.length ? uiText("Привязать к КР") : null,
    onReload: dialog => dialog.requestClose(() => (onSaved ? onSaved() : ui.go?.(location.hash))),
    build(form, {cancel}) {
      if (!activeKrs.length) {
        form.append(node("p", "gantt-context", uiText("Нет подходящих активных КР.")), cancel);
        return {focus: cancel, mountActions: false, mountFooter: false};
      }
      const krSelect = node("select");
      krSelect.required = true;
      for (const kr of activeKrs) {
        krSelect.append(option(kr.id, kr.planTitle + " · " + kr.title));
      }
      form.append(labelled(uiText("Ключевой результат"), krSelect));
      return {
        focus: krSelect,
        async onSubmit({dialog}) {
          const selectedKr = activeKrs.find(k => k.id === krSelect.value);
          await api("plan/okr/link", {id: selectedKr.id, taskId: task.id, revision: selectedKr.revision});
          dialog.close();
          showToast(uiText("Задача привязана к КР."), {kind: "ok"});
          await refreshSaved(onSaved);
          return true;
        },
      };
    },
  });
}
