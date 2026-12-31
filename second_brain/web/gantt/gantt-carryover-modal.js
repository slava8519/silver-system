import {uiText} from "../shared/i18n.js";
import {openFormActionDialog} from "../shared/editor-dialog.js";

const FINISHED_STATUS_GROUPS = new Set(["completed", "done", "cancelled", "archived"]);
const FINISHED_TERMINAL_STATES = new Set(["completion", "completed", "finished", "closed", "cancelled", "archived"]);
const FINISHED_RESOLUTIONS = new Set(["cancelled", "accepted_by_stakeholder"]);
const FINISHED_STATUSES = new Set([
  "completed", "complete", "done", "finished", "closed",
  "cancelled", "canceled", "archived",
]);

export function nextQuarterPeriod(plan) {
  const m = String(plan?.period || "").trim().match(/^(\d{4})-Q([1-4])$/);
  if (m) {
    const year = Number(m[1]), q = Number(m[2]);
    return q < 4 ? year + "-Q" + (q + 1) : (year + 1) + "-Q1";
  }
  const now = new Date();
  const q = Math.floor(now.getUTCMonth() / 3) + 1;
  return q < 4 ? now.getUTCFullYear() + "-Q" + (q + 1) : (now.getUTCFullYear() + 1) + "-Q1";
}

export function isFinishedTask(task) {
  if (!task || typeof task !== "object") return false;
  if (task.completed || task.archived) return true;
  if (FINISHED_STATUS_GROUPS.has(task.statusGroup)) return true;
  const terminal = task.terminalState && typeof task.terminalState === "object"
    ? task.terminalState.kind
    : task.terminalState;
  if (FINISHED_TERMINAL_STATES.has(terminal)) return true;
  const resolution = task.resolution && typeof task.resolution === "object"
    ? task.resolution.status
    : (task.resolution ?? task.resolutionStatus);
  if (FINISHED_RESOLUTIONS.has(resolution)) return true;
  if (String(task.path || "").startsWith("Archive/")) return true;
  const normalizedStatus = String(task.status || "").trim().toLowerCase().replace(/[\s-]+/g, "_");
  return FINISHED_STATUSES.has(normalizedStatus);
}

function defaultPeriodTitle(period) {
  return uiText("План на ") + period;
}

function buildSelectionPayload(goalNodes) {
  const selection = [];
  for (const g of goalNodes) {
    if (!g.cb.checked) continue;
    const results = [];
    for (const kr of g.results) {
      if (!kr.cb.checked) continue;
      results.push({
        resultId: kr.id,
        mode: kr.mode.value || "keep",
        taskIds: kr.tasks.filter(t => t.cb.checked).map(t => t.id),
      });
    }
    selection.push({objectiveId: g.id, results});
  }
  return selection;
}

function renderGoalTree(ui, treeBox, board) {
  const {node, option} = ui;
  treeBox.replaceChildren();
  const objectives = board?.objectives || [];
  if (!objectives.length) {
    treeBox.append(node("p", "gantt-context", uiText("В исходном плане нет целей для переноса.")));
    return [];
  }
  const itemMap = new Map((board.items || []).map(item => [item.id, item]));
  const goalNodes = [];
  for (const goal of objectives) {
    const excludedGoal = Boolean(goal.exclusion);
    const goalCard = node("fieldset", "kr-carryover-goal");
    const goalHead = node("label", "kr-carryover-check");
    const goalCb = node("input");
    goalCb.type = "checkbox";
    goalCb.name = "goal_" + goal.id;
    goalHead.append(goalCb, node("span", "kr-carryover-title", goal.title));
    if (excludedGoal) goalHead.append(node("span", "kr-carryover-badge", uiText("Исключено")));
    goalCard.append(goalHead);

    const krNodes = [];
    let anyKrChecked = false;
    for (const kr of goal.results || []) {
      const excludedKr = Boolean(kr.exclusion);
      const krBox = node("div", "kr-carryover-kr");
      const krHead = node("div", "kr-carryover-kr-head");
      const krLabel = node("label", "kr-carryover-check");
      const krCb = node("input");
      krCb.type = "checkbox";
      krCb.name = "kr_" + kr.id;
      const modeSel = node("select", "kr-carryover-mode");
      modeSel.name = "mode_" + kr.id;
      modeSel.setAttribute("aria-label", kr.title + " · " + uiText("Режим переноса"));
      modeSel.append(
        option("keep", uiText("Продолжить метрику (keep)")),
        option("new_kr", uiText("Новый КР (new_kr)")),
      );
      krLabel.append(krCb, node("span", "", kr.title));
      if (excludedKr) krLabel.append(node("span", "kr-carryover-badge", uiText("Исключено")));
      krHead.append(krLabel, modeSel);
      krBox.append(krHead);

      const taskList = node("div", "kr-carryover-tasks");
      const taskNodes = [];
      for (const tid of kr.taskIds || []) {
        const task = itemMap.get(tid) || {id: tid, title: tid};
        const finished = isFinishedTask(task);
        const tLabel = node("label", "kr-carryover-task" + (finished ? " is-finished" : ""));
        const tCb = node("input");
        tCb.type = "checkbox";
        tCb.name = "task_" + kr.id + "_" + tid;
        tCb.checked = !excludedGoal && !excludedKr && !finished;
        const meta = [task.due || "", finished ? uiText("завершена") : ""].filter(Boolean).join(" · ");
        tLabel.append(tCb, node("span", "", task.title || tid));
        if (meta) tLabel.append(node("span", "kr-carryover-meta", meta));
        tCb.addEventListener("change", () => {
          if (tCb.checked) { krCb.checked = true; goalCb.checked = true; }
        });
        taskList.append(tLabel);
        taskNodes.push({id: tid, cb: tCb, finished});
      }
      if (taskNodes.length) krBox.append(taskList);

      const krHasOpenTask = taskNodes.some(t => !t.finished);
      const krChecked = !excludedGoal && !excludedKr && (krHasOpenTask || !(kr.taskIds || []).length);
      krCb.checked = krChecked;
      modeSel.disabled = !krChecked;
      if (krChecked) anyKrChecked = true;
      krCb.addEventListener("change", () => {
        modeSel.disabled = !krCb.checked;
        if (krCb.checked) {
          goalCb.checked = true;
          for (const t of taskNodes) if (!t.finished) t.cb.checked = true;
        } else {
          for (const t of taskNodes) t.cb.checked = false;
        }
      });
      goalCard.append(krBox);
      krNodes.push({id: kr.id, cb: krCb, mode: modeSel, tasks: taskNodes});
    }
    goalCb.checked = !excludedGoal && (anyKrChecked || !(goal.results || []).length);
    goalCb.addEventListener("change", () => {
      if (!goalCb.checked) {
        for (const kr of krNodes) {
          kr.cb.checked = false;
          kr.mode.disabled = true;
          for (const t of kr.tasks) t.cb.checked = false;
        }
      }
    });
    treeBox.append(goalCard);
    goalNodes.push({id: goal.id, cb: goalCb, results: krNodes});
  }
  return goalNodes;
}

function renderPreviewBox(ui, box, preview) {
  const {node} = ui;
  box.replaceChildren();
  const counts = preview.counts || {};
  box.append(node("p", "kr-carryover-summary",
    uiText("К переносу: цели — ") + (counts.objectives ?? 0) +
    uiText(", КР — ") + (counts.results ?? 0) +
    uiText(", задачи — ") + (counts.tasks ?? 0) +
    ((counts.skippedTasks || 0) ? uiText(", пропущено — ") + counts.skippedTasks : "")));
  for (const w of preview.warnings || []) box.append(ui.notice(w));
  if (preview.staleDueTasks?.length) {
    const staleList = node("ul", "kr-carryover-list");
    for (const item of preview.staleDueTasks) {
      staleList.append(node("li", "", (item.title || item.id) + " (" + uiText("срок до переноса: ") + item.due + ")"));
    }
    box.append(node("p", "gantt-context", uiText("Задачи с истёкшим сроком (потребуется перепланирование):")), staleList);
  }
  if (preview.skippedTasks?.length) {
    const skipList = node("ul", "kr-carryover-list");
    for (const item of preview.skippedTasks) {
      skipList.append(node("li", "", (item.title || item.id) + " — " + (item.reason || "")));
    }
    box.append(node("p", "gantt-context", uiText("Пропущенные завершённые/архивные задачи:")), skipList);
  }
  box.hidden = false;
}

export function openCarryoverModal(ui, {plan, trigger = null, onDone = null}) {
  if (!plan?.id || plan.status === "draft") return null;
  const {node, button, option} = ui;
  const initPeriod = nextQuarterPeriod(plan);

  return openFormActionDialog(ui, {
    title: uiText("Подготовить следующий квартал"),
    context: plan.title || plan.id,
    trigger,
    size: "full",
    formClass: "gantt-form dialog-form kr-carryover-modal",
    submitLabel: uiText("Проверить перенос"),
    submitClass: "button button-secondary",
    submitDisabled: true,
    build(form, {submit: previewBtn, errors, runBusy}) {
      const metaGrid = node("div", "kr-form-grid");
      const periodWrap = node("label");
      const periodInput = node("input");
      periodInput.type = "text"; periodInput.name = "period"; periodInput.required = true;
      periodInput.pattern = "\\d{4}-Q[1-4]"; periodInput.value = initPeriod;
      periodWrap.append(node("span", "", uiText("Целевой квартал (ГГГГ-Q1..Q4)")), periodInput);

      const targetWrap = node("label");
      const targetSelect = node("select");
      targetSelect.name = "targetPlanId";
      targetSelect.append(option("", uiText("Создать новый черновой план")));
      targetWrap.append(node("span", "", uiText("Целевой черновик")), targetSelect);

      const titleWrap = node("label");
      const titleInput = node("input");
      titleInput.type = "text"; titleInput.name = "title";
      titleInput.value = defaultPeriodTitle(initPeriod);
      titleWrap.append(node("span", "", uiText("Название нового черновика")), titleInput);
      let titleEdited = false;
      titleInput.addEventListener("input", () => { titleEdited = true; });
      periodInput.addEventListener("input", () => {
        if (!titleEdited && !targetSelect.value) titleInput.value = defaultPeriodTitle(periodInput.value.trim() || initPeriod);
      });
      targetSelect.addEventListener("change", () => {
        titleInput.disabled = Boolean(targetSelect.value);
        titleWrap.hidden = Boolean(targetSelect.value);
      });

      metaGrid.append(periodWrap, targetWrap, titleWrap);
      const treeBox = node("div", "kr-carryover-tree");
      treeBox.append(node("p", "gantt-context", uiText("Загрузка целей и задач…")));
      const previewBox = node("div", "kr-carryover-preview");
      previewBox.hidden = true;
      form.append(metaGrid, treeBox, previewBox);

      const confirmBtn = button(uiText("Создать черновик и перенести"), "button button-primary", () => {
        if (!form.inert && pendingPreview?.token && lastPayload) runCarryover(false);
      });
      confirmBtn.type = "button";
      confirmBtn.hidden = true;

      let goalNodes = [];
      let pendingPreview = null;
      let lastPayload = null;
      let loaded = false;
      const resetPreview = () => {
        pendingPreview = null;
        lastPayload = null;
        previewBox.hidden = true;
        previewBox.replaceChildren();
        confirmBtn.hidden = true;
      };
      form.addEventListener("input", resetPreview);
      form.addEventListener("change", resetPreview);

      Promise.all([
        ui.api("plan/okr-board?id=" + encodeURIComponent(plan.id)),
        ui.api("plans"),
      ]).then(([board, catalog]) => {
        if (!form.isConnected) return;
        for (const item of catalog?.items || []) {
          if (item.status === "draft") {
            targetSelect.append(option(item.id, item.title + (item.period ? " (" + item.period + ")" : "")));
          }
        }
        goalNodes = renderGoalTree(ui, treeBox, board);
        loaded = true;
        previewBtn.disabled = false;
      }).catch(error => {
        if (!form.isConnected) return;
        treeBox.replaceChildren();
        errors.replaceChildren(ui.notice(error?.message || uiText("Не удалось загрузить данные плана.")));
      });

      function runCarryover(previewOnly) {
        return runBusy(async ({dialog}) => {
          const period = periodInput.value.trim();
          const targetPlanId = targetSelect.value.trim();
          const title = titleInput.value.trim();
          if (!/^\d{4}-Q[1-4]$/.test(period)) {
            throw new Error(uiText("Укажите период в формате ГГГГ-Q1..Q4, например 2027-Q1."));
          }
          if (!targetPlanId && !title) {
            throw new Error(uiText("Укажите название нового плана."));
          }
          const payload = {
            sourcePlanId: plan.id,
            period,
            ...(targetPlanId ? {targetPlanId} : {title}),
            selection: buildSelectionPayload(goalNodes),
            preview: previewOnly,
            ...(!previewOnly && pendingPreview?.token ? {token: pendingPreview.token} : {}),
          };
          const res = await ui.api("plan/carryover", payload);
          if (previewOnly) {
            pendingPreview = res;
            lastPayload = payload;
            renderPreviewBox(ui, previewBox, res);
            confirmBtn.textContent = targetPlanId ? uiText("Перенести в черновик") : uiText("Создать черновик и перенести");
            confirmBtn.hidden = false;
          } else {
            dialog.close();
            if (typeof onDone === "function") await onDone(res);
          }
        }, {
          extraButtons: [confirmBtn],
          keepSubmitDisabled: () => !loaded,
          fallbackFocus: () => (confirmBtn.hidden ? previewBtn : confirmBtn),
        });
      }

      form.addEventListener("submit", async event => {
        event.preventDefault();
        if (!form.inert && loaded) await runCarryover(true);
      });

      return {
        focus: periodInput,
        extraActions: [confirmBtn],
      };
    },
  });
}
