import {uiText} from "./workspace-language.js";
import {showToast} from "./toast.js";
import {openEditorDialog} from "./editor-dialog.js";
import {
  calendarYear,
  dateText,
  dayOf,
  fitWindow,
  intervalEnd,
  monthBands,
  progressText,
  scheduleMarks,
  scheduleState,
  shortDay,
  ticks,
  todayDay,
  windowTitle,
} from "./gantt-axis.js";
import {boardURL} from "./gantt-okr-values.js";

function randomRequestId(prefix) {
  const token = globalThis.crypto?.randomUUID?.() || (Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8));
  return prefix + "-" + token;
}

function offplanFitWindow(data, today) {
  const pseudoRows = [];
  for (const proj of data.projects || []) {
    if (proj.projectStart || proj.due || proj.start || proj.end) {
      pseudoRows.push({start: proj.projectStart || proj.start, due: proj.due || proj.end});
    }
    for (const task of proj.tasks || []) pseudoRows.push(task);
  }
  for (const task of data.standaloneTasks || []) pseudoRows.push(task);
  return fitWindow(pseudoRows, today);
}

function spanBar(node, startVal, endVal, period, className, titleText) {
  const first = dayOf(startVal), last = dayOf(endVal);
  if (first === null && last === null) return null;
  const a = first ?? last;
  const b = last ?? first;
  const lo = Math.min(a, b);
  const hi = Math.max(a, b);
  const visStart = Math.max(lo, period.start);
  const visEnd = Math.min(hi + 1, period.start + period.size);
  if (visEnd <= visStart) return null;
  const left = ((visStart - period.start) / period.size) * 100;
  const width = Math.max(1.2, ((visEnd - visStart) / period.size) * 100);
  const bar = node("div", className);
  bar.style.left = left.toFixed(3) + "%";
  bar.style.width = width.toFixed(3) + "%";
  if (titleText) bar.title = titleText;
  return bar;
}

function openPromoteDialog(ui, candidate, trigger, onSaved) {
  const {api, node, button, labelled, notice} = ui;
  const form = node("form", "plan-project-form");
  let saving = false;
  const dialog = openEditorDialog({
    title: uiText("Выделить проект из направления"),
    context: candidate.directionTitle || "",
    trigger,
    content: form,
    isBusy: () => saving,
  });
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
  const errorBox = node("div");
  const controls = node("div", "work-tools");
  const submit = node("button", "button button-primary", uiText("Создать проект"));
  submit.type = "submit";
  const cancel = button(uiText("Отменить"), "button button-secondary", () => dialog.requestClose());
  controls.append(submit, cancel);
  form.append(
    labelled(uiText("Название проекта"), titleInput),
    labelled(uiText("Коротко о проекте"), summaryInput),
    labelled(uiText("Согласованный срок"), dueInput),
    closeLabel,
    hint,
    controls,
    errorBox,
  );
  titleInput.focus({preventScroll: true});
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (saving) return;
    saving = submit.disabled = cancel.disabled = true;
    errorBox.replaceChildren();
    try {
      const payload = {
        id: candidate.directionId,
        revision: candidate.directionRevision,
        title: titleInput.value.trim(),
        closeDeskItems: closeDesk.checked,
        requestId: randomRequestId("promote"),
      };
      if (candidate.entryIds?.length) payload.entryIds = candidate.entryIds;
      if (candidate.deskTexts?.length) payload.deskTexts = candidate.deskTexts;
      if (summaryInput.value.trim()) payload.summary = summaryInput.value.trim();
      if (dueInput.value) payload.due = dueInput.value;
      const result = await api("lifecycle/promote-to-project", payload);
      dialog.close();
      showToast(uiText("Проект создан вне планов."), {kind: "ok"});
      await onSaved?.(result);
    } catch (error) {
      errorBox.replaceChildren(notice(error.message));
    } finally {
      saving = submit.disabled = cancel.disabled = false;
    }
  });
}

function openCreateKrTaskDialog(ui, candidate, trigger, onSaved) {
  const {api, node, button, labelled, notice} = ui;
  const form = node("form", "plan-project-form");
  let saving = false;
  const dialog = openEditorDialog({
    title: uiText("Добавить задачу в КР"),
    context: candidate.krTitle || "",
    trigger,
    content: form,
    isBusy: () => saving,
  });
  const titleInput = node("input");
  titleInput.type = "text";
  titleInput.required = true;
  titleInput.value = candidate.suggestedTaskTitle || candidate.text || "";
  const hint = node("p", "gantt-context", uiText("План · ") + (candidate.planTitle || ""));
  const errorBox = node("div");
  const controls = node("div", "work-tools");
  const submit = node("button", "button button-primary", uiText("Создать и привязать"));
  submit.type = "submit";
  const cancel = button(uiText("Отменить"), "button button-secondary", () => dialog.requestClose());
  controls.append(submit, cancel);
  form.append(labelled(uiText("Название задачи"), titleInput), hint, controls, errorBox);
  titleInput.focus({preventScroll: true});
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (saving) return;
    saving = submit.disabled = cancel.disabled = true;
    errorBox.replaceChildren();
    try {
      await api("plan/okr/initiative", {
        id: candidate.krId,
        title: titleInput.value.trim(),
        revision: candidate.krRevision,
        requestId: randomRequestId("okr-init"),
      });
      dialog.close();
      showToast(uiText("Задача добавлена в КР и Гант плана."), {kind: "ok"});
      await onSaved?.();
    } catch (error) {
      errorBox.replaceChildren(notice(error.message));
    } finally {
      saving = submit.disabled = cancel.disabled = false;
    }
  });
}

function openIncludeProjectDialog(ui, project, data, trigger, onSaved) {
  const {api, node, button, option, labelled, notice} = ui;
  const form = node("form", "plan-project-form");
  let saving = false;
  const dialog = openEditorDialog({
    title: uiText("Включить проект в план или КР"),
    context: project.title,
    trigger,
    content: form,
    isBusy: () => saving,
  });
  const activePlans = data.activePlans || [];
  const activeKrs = (data.activeKeyResults || []).filter(
    kr => !project.direction || !kr.direction || kr.direction === project.direction
  );
  const errorBox = node("div");
  const cancel = button(uiText("Отменить"), "button button-secondary", () => dialog.requestClose());
  if (!activePlans.length) {
    form.append(node("p", "gantt-context", uiText("Нет активных планов для включения проекта.")), cancel);
    return;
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
  const controls = node("div", "work-tools");
  const submit = node("button", "button button-primary", uiText("Включить в план"));
  submit.type = "submit";
  controls.append(submit, cancel);
  form.append(
    labelled(uiText("Активный план"), planSelect),
    labelled(uiText("Ключевой результат (необязательно)"), krSelect),
    controls,
    errorBox,
  );
  planSelect.focus({preventScroll: true});
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (saving) return;
    saving = submit.disabled = cancel.disabled = true;
    errorBox.replaceChildren();
    try {
      const selectedPlan = activePlans.find(p => p.id === planSelect.value);
      await api("plan/project-membership", {
        id: selectedPlan.id,
        projectId: project.id,
        present: true,
        revision: selectedPlan.revision,
      });
      if (krSelect.value) {
        const selectedKr = activeKrs.find(k => k.id === krSelect.value);
        if (selectedKr) {
          await api("plan/okr/context", {
            id: selectedKr.id,
            projectId: project.id,
            present: true,
            revision: selectedKr.revision,
          });
        }
      }
      dialog.close();
      showToast(uiText("Проект перенесён в выбранный план."), {kind: "ok"});
      await onSaved?.();
    } catch (error) {
      errorBox.replaceChildren(notice(error.message));
    } finally {
      saving = submit.disabled = cancel.disabled = false;
    }
  });
}

function openLinkTaskDialog(ui, task, data, trigger, onSaved) {
  const {api, node, button, option, labelled, notice} = ui;
  const form = node("form", "plan-project-form");
  let saving = false;
  const dialog = openEditorDialog({
    title: uiText("Привязать задачу к КР"),
    context: task.title,
    trigger,
    content: form,
    isBusy: () => saving,
  });
  const activeKrs = (data.activeKeyResults || []).filter(
    kr => !task.direction || !kr.direction || kr.direction === task.direction
  );
  const errorBox = node("div");
  const cancel = button(uiText("Отменить"), "button button-secondary", () => dialog.requestClose());
  if (!activeKrs.length) {
    form.append(node("p", "gantt-context", uiText("Нет подходящих активных КР.")), cancel);
    return;
  }
  const krSelect = node("select");
  krSelect.required = true;
  for (const kr of activeKrs) {
    krSelect.append(option(kr.id, kr.planTitle + " · " + kr.title));
  }
  const controls = node("div", "work-tools");
  const submit = node("button", "button button-primary", uiText("Привязать к КР"));
  submit.type = "submit";
  controls.append(submit, cancel);
  form.append(labelled(uiText("Ключевой результат"), krSelect), controls, errorBox);
  krSelect.focus({preventScroll: true});
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (saving) return;
    saving = submit.disabled = cancel.disabled = true;
    errorBox.replaceChildren();
    try {
      const selectedKr = activeKrs.find(k => k.id === krSelect.value);
      await api("plan/okr/link", {id: selectedKr.id, taskId: task.id, revision: selectedKr.revision});
      dialog.close();
      showToast(uiText("Задача привязана к КР."), {kind: "ok"});
      await onSaved?.();
    } catch (error) {
      errorBox.replaceChildren(notice(error.message));
    } finally {
      saving = submit.disabled = cancel.disabled = false;
    }
  });
}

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

export async function offplanGanttView(ui, view) {
  const {api, node, link, button, option, counted, notice, go} = ui;
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  let selectedDirection = params.get("direction") || "";
  let includeStandalone = params.get("standalone") === "1";
  let includeCompleted = params.get("completed") === "1";
  const today = todayDay();
  let period = null;
  let data = null;
  let suggestions = null;
  const collapsedDirs = new Set();

  function syncUrl() {
    const q = new URLSearchParams();
    if (selectedDirection) q.set("direction", selectedDirection);
    if (includeStandalone) q.set("standalone", "1");
    if (includeCompleted) q.set("completed", "1");
    const next = "#offplan-gantt" + (q.size ? "?" + q : "");
    if (next !== location.hash) history.replaceState(history.state, "", next);
  }

  async function load(resetPeriod = false) {
    const q = new URLSearchParams();
    if (selectedDirection) q.set("direction", selectedDirection);
    if (includeStandalone) q.set("includeStandalone", "1");
    if (includeCompleted) q.set("includeCompleted", "1");
    const sq = new URLSearchParams({limit: "15"});
    if (selectedDirection) sq.set("direction", selectedDirection);
    const [ganttData, sugData] = await Promise.all([
      api("plan/offplan-gantt" + (q.size ? "?" + q : "")),
      api("plan/suggestions?" + sq).catch(() => ({projectCandidates: [], okrCandidates: []})),
    ]);
    if (!view.isConnected) return;
    data = ganttData;
    suggestions = sugData;
    if (!period || resetPeriod) period = offplanFitWindow(data, today);
    draw();
  }

  function setZoom(zoom) {
    if (zoom === "fit") period = offplanFitWindow(data, today);
    else if (zoom === "year") period = calendarYear(today);
    else if (zoom === "today") {
      const size = period?.size || 30;
      period = {start: today - Math.floor(size / 2), size, zoom: String(size)};
    } else {
      const size = Number(zoom);
      period = {start: today - Math.floor(size / 3), size, zoom: String(size)};
    }
    draw();
  }

  function renderTimeline(container) {
    const stage = node("section", "gantt-stage offplan-stage");
    const toolbar = node("div", "gantt-toolbar");

    // Direction filter
    const dirSelect = node("select", "offplan-dir-filter");
    dirSelect.setAttribute("aria-label", uiText("Направление"));
    dirSelect.append(option("", uiText("Все направления")));
    for (const dir of data.directions || []) dirSelect.append(option(dir.id, dir.title));
    dirSelect.value = selectedDirection;
    dirSelect.addEventListener("change", () => {
      selectedDirection = dirSelect.value;
      syncUrl();
      load(true).catch(err => container.prepend(notice(err.message)));
    });

    // Standalone tasks toggle (off by default per owner choice)
    const standaloneBox = node("input");
    standaloneBox.type = "checkbox";
    standaloneBox.checked = includeStandalone;
    standaloneBox.addEventListener("change", () => {
      includeStandalone = standaloneBox.checked;
      syncUrl();
      load(true).catch(err => container.prepend(notice(err.message)));
    });
    const standaloneLabel = node("label", "activity-okr-filter");
    const standaloneCount = data.summary?.standaloneTaskCount || 0;
    standaloneLabel.append(
      standaloneBox,
      node("span", "", uiText("Самостоятельные задачи") + (standaloneCount ? " (" + standaloneCount + ")" : "")),
    );

    // Completed projects toggle
    const doneBox = node("input");
    doneBox.type = "checkbox";
    doneBox.checked = includeCompleted;
    doneBox.addEventListener("change", () => {
      includeCompleted = doneBox.checked;
      syncUrl();
      load(true).catch(err => container.prepend(notice(err.message)));
    });
    const doneLabel = node("label", "activity-okr-filter");
    const doneCount = data.summary?.completedProjectCount || 0;
    doneLabel.append(
      doneBox,
      node("span", "", uiText("Завершённые") + (doneCount ? " (" + doneCount + ")" : "")),
    );

    // Zoom buttons
    const zoomGroup = node("div", "gantt-zoom");
    for (const [z, label] of [
      ["14", uiText("2 нед")],
      ["30", uiText("Месяц")],
      ["90", uiText("Квартал")],
      ["year", uiText("Год")],
      ["fit", uiText("По данным")],
      ["today", uiText("Сегодня")],
    ]) {
      const b = button(label, "gantt-tool", () => setZoom(z));
      if (period.zoom === z) b.setAttribute("aria-pressed", "true");
      zoomGroup.append(b);
    }

    toolbar.append(dirSelect, standaloneLabel, doneLabel, zoomGroup);
    stage.append(toolbar);

    const hasProjects = (data.projects || []).length > 0;
    const hasStandalone = includeStandalone && (data.standaloneTasks || []).length > 0;
    if (!hasProjects && !hasStandalone) {
      stage.append(node("p", "gantt-empty",
        uiText("Активных проектов вне планов пока нет. Новые проекты без плана или выделенные из направлений появятся здесь автоматически.")));
      container.append(stage);
      return;
    }

    const board = node("div", "gantt-board");
    const table = node("table", "gantt-table offplan-table");
    const thead = table.createTHead();
    const headRow = thead.insertRow();
    const titleTh = node("th", "gantt-title-col", uiText("Проект или работа"));
    const laneTh = node("th", "gantt-lane-head");
    const bandBar = node("div", "gantt-months");
    for (const band of monthBands(period)) {
      const el = node("span", "gantt-month", band.label);
      el.style.left = ((band.start - period.start) / period.size * 100).toFixed(3) + "%";
      el.style.width = ((band.size) / period.size * 100).toFixed(3) + "%";
      bandBar.append(el);
    }
    const tickBar = node("div", "gantt-ticks");
    for (const t of ticks(period)) {
      const el = node("span", "gantt-tick", t.label);
      el.style.left = ((t.day - period.start) / period.size * 100).toFixed(3) + "%";
      tickBar.append(el);
    }
    laneTh.append(node("div", "offplan-window-title", windowTitle(period)), bandBar, tickBar);
    headRow.append(titleTh, laneTh);

    const tbody = table.createTBody();
    const todayPct = today >= period.start && today < period.start + period.size
      ? ((today - period.start + 0.5) / period.size) * 100
      : null;

    function makeLaneCell(barNode, emptyLabel = "") {
      const td = node("td", "gantt-lane");
      if (todayPct !== null) {
        const cursor = node("div", "gantt-today");
        cursor.style.left = todayPct.toFixed(3) + "%";
        td.append(cursor);
      }
      if (barNode) td.append(barNode);
      else if (emptyLabel) td.append(node("span", "offplan-nodates", emptyLabel));
      return td;
    }

    // Group projects by direction
    const groups = new Map();
    for (const proj of data.projects || []) {
      const key = proj.direction || "";
      if (!groups.has(key)) {
        groups.set(key, {id: key, title: proj.directionTitle || uiText("Без направления"), projects: []});
      }
      groups.get(key).projects.push(proj);
    }

    for (const group of groups.values()) {
      const gRow = tbody.insertRow();
      gRow.className = "gantt-group";
      const gTh = node("td", "gantt-group-cell");
      gTh.colSpan = 2;
      const collapsed = collapsedDirs.has(group.id);
      const toggle = button(
        (collapsed ? "▸ " : "▾ ") + group.title + " · " + group.projects.length,
        "text-link offplan-dir-toggle",
        () => {
          if (collapsedDirs.has(group.id)) collapsedDirs.delete(group.id);
          else collapsedDirs.add(group.id);
          draw();
        },
      );
      gTh.append(toggle);
      if (group.id) {
        gTh.append(" ", link(uiText("Карточка направления"), "#record/" + encodeURIComponent(group.id), "text-link offplan-inline-link"));
      }
      gRow.append(gTh);
      if (collapsed) continue;

      for (const proj of group.projects) {
        const pRow = tbody.insertRow();
        pRow.className = "offplan-project-row" + (proj.closed ? " is-closed" : "");
        const pCell = node("td", "offplan-title-cell");
        const pHead = node("div", "offplan-row-head");
        pHead.append(link(proj.title, "#project-gantt/" + encodeURIComponent(proj.id), "offplan-project-link"));
        const pActions = node("div", "offplan-row-actions");
        pActions.append(link(uiText("Карточка"), "#record/" + encodeURIComponent(proj.id), "text-link"));
        if ((data.activePlans || []).length) {
          const includeBtn = button(uiText("В план / КР"), "text-link offplan-action-btn", () => {
            openIncludeProjectDialog(ui, proj, data, includeBtn, () => load(false));
          });
          pActions.append(includeBtn);
        }
        pHead.append(pActions);
        const pMeta = node("div", "offplan-row-meta");
        const metaParts = [];
        if (proj.status) metaParts.push(proj.status);
        if (proj.taskCount) metaParts.push(counted(proj.taskCount, [uiText("работа"), uiText("работы"), uiText("работ")]));
        if (proj.projectStart || proj.due) {
          metaParts.push([proj.projectStart ? dateText(proj.projectStart) : "", proj.due ? dateText(proj.due) : ""].filter(Boolean).join(" — "));
        }
        if (metaParts.length) pMeta.textContent = metaParts.join(" · ");
        pCell.append(pHead);
        if (metaParts.length) pCell.append(pMeta);
        const barTitle = proj.start || proj.end
          ? [proj.title, proj.start ? dateText(proj.start) : "", proj.end ? dateText(proj.end) : ""].filter(Boolean).join(" · ")
          : proj.title;
        const pBar = spanBar(node, proj.start, proj.end, period, "gantt-bar offplan-project-bar", barTitle);
        pRow.append(pCell, makeLaneCell(pBar, proj.start || proj.end ? "" : uiText("Без дат")));

        for (const task of proj.tasks || []) {
          const tRow = tbody.insertRow();
          tRow.className = "offplan-task-row";
          const tCell = node("td", "offplan-title-cell offplan-task-indent");
          const tLink = link(task.title, "#project-gantt/" + encodeURIComponent(proj.id) + "?task=" + encodeURIComponent(task.id), "text-link");
          tCell.append(tLink);
          const readinessVal = task.readiness?.value != null ? progressText(task.readiness.value) : null;
          if (readinessVal || task.due) {
            const sub = node("span", "offplan-task-meta",
              [readinessVal, task.due ? shortDay(dayOf(task.due)) : ""].filter(Boolean).join(" · "));
            tCell.append(" ", sub);
          }
          const state = scheduleState(task, today);
          const endVal = intervalEnd(task);
          const tBar = spanBar(
            node,
            task.start || endVal,
            endVal || task.start,
            period,
            "gantt-bar offplan-task-bar" + (state.kind ? " is-" + state.kind : ""),
            task.title + (state.text ? " · " + state.text : ""),
          );
          tRow.append(tCell, makeLaneCell(tBar));
        }
      }
    }

    if (hasStandalone) {
      const sHead = tbody.insertRow();
      sHead.className = "gantt-group";
      const sTh = node("td", "gantt-group-cell");
      sTh.colSpan = 2;
      sTh.textContent = uiText("Самостоятельные задачи вне планов") + " · " + data.standaloneTasks.length;
      sHead.append(sTh);
      for (const task of data.standaloneTasks) {
        const tRow = tbody.insertRow();
        tRow.className = "offplan-task-row";
        const tCell = node("td", "offplan-title-cell");
        const rowHead = node("div", "offplan-row-head");
        const sourceHref = "/source/" + encodeURIComponent(task.id) + "?kind=task";
        const tLink = link(task.title, sourceHref, "text-link");
        tLink.target = "_blank";
        tLink.rel = "noopener";
        rowHead.append(tLink);
        if ((data.activeKeyResults || []).length) {
          const linkBtn = button(uiText("В КР"), "text-link offplan-action-btn", () => {
            openLinkTaskDialog(ui, task, data, linkBtn, () => load(false));
          });
          rowHead.append(linkBtn);
        }
        tCell.append(rowHead);
        if (task.directionTitle || task.due) {
          tCell.append(node("div", "offplan-row-meta",
            [task.directionTitle, task.due ? dateText(task.due) : ""].filter(Boolean).join(" · ")));
        }
        const state = scheduleState(task, today);
        const endVal = intervalEnd(task);
        const tBar = spanBar(
          node,
          task.start || endVal,
          endVal || task.start,
          period,
          "gantt-bar offplan-task-bar" + (state.kind ? " is-" + state.kind : ""),
          task.title + (state.text ? " · " + state.text : ""),
        );
        tRow.append(tCell, makeLaneCell(tBar));
      }
    }

    board.append(table);
    stage.append(board);
    container.append(stage);
  }

  function renderSuggestions(container) {
    const projCands = suggestions?.projectCandidates || [];
    const okrCands = suggestions?.okrCandidates || [];
    if (!projCands.length && !okrCands.length) return;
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
            openPromoteDialog(ui, cand, promoteBtn, () => load(true));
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
      for (const cand of okrCands) list.append(renderOkrCandidateItem(ui, cand, () => load(false)));
      sub.append(list);
      panel.append(sub);
    }
    container.append(panel);
  }

  function draw() {
    if (!view.isConnected || !data) return;
    view.classList.add("gantt-workspace", "offplan-workspace");
    const planSwitch = node("select", "gantt-plan-chooser");
    planSwitch.setAttribute("aria-label", uiText("Перейти к Ганту"));
    planSwitch.append(option("__offplan__", uiText("Проекты вне планов")));
    for (const p of data.activePlans || []) {
      planSwitch.append(option(p.id, p.hasOKR ? p.title + " · OKR" : p.title));
    }
    planSwitch.value = "__offplan__";
    planSwitch.addEventListener("change", () => {
      if (planSwitch.value && planSwitch.value !== "__offplan__") {
        go("#plan/" + encodeURIComponent(planSwitch.value));
      }
    });
    const createBtn = link(uiText("Создать проект"), "#new/project", "button button-primary");
    const refreshBtn = button(uiText("Обновить"), "button button-secondary", () => load(false));
    const head = ui.pageHead(
      data.name + " · " + uiText("Вне основной отчётности OKR"),
      uiText("Проекты вне планов"),
      planSwitch,
      createBtn,
      refreshBtn,
    );
    const back = link(uiText("← Проекты и Гант"), "#activity", "back-link");
    const okrQuick = (data.activePlans || []).find(p => p.hasOKR);
    const navRow = node("div", "work-tools gantt-navigation");
    navRow.append(back);
    if (okrQuick) navRow.append(link(uiText("OKR: ") + okrQuick.title, boardURL(okrQuick.id), "text-link"));
    const summaryBar = node("p", "gantt-context",
      counted(data.summary.offplanProjectCount, [uiText("внеплановый проект"), uiText("внеплановых проекта"), uiText("внеплановых проектов")])
      + " · "
      + counted(data.summary.offplanTaskCount, [uiText("работа"), uiText("работы"), uiText("работ")]),
    );
    const body = node("div", "offplan-body");
    view.replaceChildren(navRow, head, summaryBar, body);
    renderTimeline(body);
    renderSuggestions(body);
  }

  view.replaceChildren(node("p", "gantt-context", uiText("Загрузка…")));
  try {
    await load(true);
  } catch (error) {
    if (view.isConnected) view.replaceChildren(notice(error.message));
  }
}
