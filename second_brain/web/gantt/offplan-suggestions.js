import {uiText} from "../shared/i18n.js";
import {showToast} from "../shared/toast.js";
import {openCreateKrTaskDialog, openPromoteDialog} from "./offplan-dialogs.js";

export function renderOkrCandidateItem(ui, cand, onApplied) {
  const {api, node, link, button} = ui;
  const li = node("li", "offplan-suggestion-item");
  const info = node("div", "offplan-suggestion-body");
  const titleLine = node("div", "offplan-suggestion-title");
  if (cand.kind === "task") {
    titleLine.append(node("span", "offplan-badge", uiText("Задача")), node("strong", "", cand.taskTitle));
  } else if (cand.kind === "project") {
    titleLine.append(
      node("span", "offplan-badge", uiText("Проект")),
      link(cand.projectTitle, "#project-gantt/" + encodeURIComponent(cand.projectId), "text-link"),
    );
  } else {
    titleLine.append(
      node("span", "offplan-badge", cand.kind === "direction_desk" ? uiText("На столе") : uiText("Событие")),
      link(cand.text, "#record/" + encodeURIComponent(cand.directionId) + "?line=" + cand.line, "text-link"),
    );
  }
  const meta = node("p", "okr-sub",
    uiText("КР: ") + cand.krTitle + " · " + cand.planTitle + " — " + cand.reason);
  info.append(titleLine, meta);

  const actions = node("div", "offplan-suggestion-actions");
  if (cand.suggestedAction === "link_task_to_kr") {
    const btn = button(uiText("Привязать к КР"), "button button-secondary", async () => {
      btn.disabled = true;
      try {
        await api("plan/okr/link", {id: cand.krId, taskId: cand.taskId, revision: cand.krRevision});
        showToast(uiText("Задача привязана к КР."), {kind: "ok"});
        await onApplied?.();
      } catch (error) {
        showToast(error.message, {kind: "error"});
        btn.disabled = false;
      }
    });
    actions.append(btn);
  } else if (cand.suggestedAction === "link_project_to_kr") {
    const btn = button(uiText("Связать с КР и планом"), "button button-secondary", async () => {
      btn.disabled = true;
      try {
        await api("plan/project-membership", {
          id: cand.planId, projectId: cand.projectId, present: true, revision: cand.planRevision,
        });
        await api("plan/okr/context", {
          id: cand.krId, projectId: cand.projectId, present: true, revision: cand.krRevision,
        });
        showToast(uiText("Проект связан с КР и включён в план."), {kind: "ok"});
        await onApplied?.();
      } catch (error) {
        showToast(error.message, {kind: "error"});
        btn.disabled = false;
      }
    });
    actions.append(btn);
  } else if (cand.suggestedAction === "create_task_for_kr") {
    const btn = button(uiText("Создать задачу в КР"), "button button-secondary", () => {
      openCreateKrTaskDialog(ui, cand, btn, onApplied);
    });
    actions.append(btn);
  }
  li.append(info, actions);
  return li;
}

export async function mountOkrBoardSuggestions(ui, host, {planId, onApplied}) {
  const {api, node} = ui;
  try {
    const data = await api("plan/suggestions?planId=" + encodeURIComponent(planId) + "&limit=10");
    if (!host.isConnected) return;
    const items = data.okrCandidates || [];
    if (!items.length) return;
    const box = node("details", "okr-extra-work offplan-okr-candidates");
    box.append(node("summary", "text-link", uiText("Кандидаты в КР вне расчёта · ") + items.length));
    const list = node("ul", "offplan-suggestion-list");
    for (const cand of items) list.append(renderOkrCandidateItem(ui, cand, onApplied));
    box.append(list);
    host.append(box);
  } catch { /* Non-blocking suggestions panel on OKR board. */ }
}

export function renderOffplanSuggestions(ui, container, suggestions, onReload, {showEmpty = false} = {}) {
  const {node, link, button} = ui;
  const projCands = suggestions?.projectCandidates || [];
  const okrCands = suggestions?.okrCandidates || [];
  if (!projCands.length && !okrCands.length) {
    if (showEmpty) {
      container.append(node("p", "empty-state gantt-empty", uiText("Новых предложений по проектам и КР сейчас нет.")));
    }
    return;
  }
  const panel = node("section", "work-panel offplan-suggestions");
  panel.append(node("h2", "offplan-suggestions-heading", uiText("Предложения: проекты и КР")));

  if (projCands.length) {
    const sub = node("div", "offplan-suggestions-group");
    sub.append(node("h3", "", uiText("Можно оформить в проект (вне OKR по умолчанию) · ") + projCands.length));
    const list = node("ul", "offplan-suggestion-list");
    for (const cand of projCands) {
      const li = node("li", "offplan-suggestion-item");
      const body = node("div", "offplan-suggestion-body");
      const head = node("div", "offplan-suggestion-title");
      head.append(
        node("span", "offplan-badge", cand.directionTitle || uiText("Направление")),
        node("strong", "", cand.suggestedTitle),
      );
      body.append(head);
      if (cand.reasons?.length) body.append(node("p", "okr-sub", cand.reasons.join(" · ")));
      const actions = node("div", "offplan-suggestion-actions");
      if (cand.kind === "direction_initiative") {
        const promoteBtn = button(uiText("Выделить проект"), "button button-primary", () => {
          openPromoteDialog(ui, cand, promoteBtn, () => onReload(true));
        });
        actions.append(promoteBtn);
      } else {
        actions.append(link(
          uiText("Создать проект"),
          "#new/project?" + new URLSearchParams({direction: cand.directionId || ""}),
          "button button-secondary",
        ));
      }
      li.append(body, actions);
      list.append(li);
    }
    sub.append(list);
    panel.append(sub);
  }

  if (okrCands.length) {
    const sub = node("div", "offplan-suggestions-group");
    sub.append(node("h3", "", uiText("Кандидаты в существующие КР и OKR-Гант · ") + okrCands.length));
    const list = node("ul", "offplan-suggestion-list");
    for (const cand of okrCands) list.append(renderOkrCandidateItem(ui, cand, () => onReload(false)));
    sub.append(list);
    panel.append(sub);
  }
  container.append(panel);
}
