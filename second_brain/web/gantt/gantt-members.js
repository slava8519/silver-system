import {uiText} from "../shared/i18n.js";
import {createRequest} from "../shared/api.js";
import {formatUtcDate} from "../shared/date-format.js";
import {editorDialogOpen} from "../shared/editor-dialog.js";
import {dateText, progressText, terminalState} from "./gantt-axis.js";
import {inspectorText} from "./gantt-detail-text.js";
import {initiativeIndex, workWarning, taskDueText} from "./gantt-initiatives.js";
import {eventCard} from "./gantt-work-events.js";

function workOptions(ui, plan, index, form) {
  const {node, option, labelled, notice} = ui;
  const query = node("input"); query.type = "search";
  const select = node("select"); select.required = true; select.name = "taskId";
  const hint = node("div", "gantt-context"); hint.setAttribute("role", "status");
  const unavailable = new Set(plan.items.flatMap(row => row.parentId ? [row.id, row.parentId] : []));
  function options(items) {
    select.replaceChildren(option("", uiText("Выберите задачу")));
    for (const item of items) {
      if (item.missing || item.kind === "milestone" || unavailable.has(item.id) || index.initiatives.has(item.id)) continue;
      select.append(option(item.id, item.title + (item.path ? " · " + item.path : "")));
    }
  }
  options(plan.items);
  let pending = 0, timer;
  query.addEventListener("input", () => {
    const version = ++pending;
    clearTimeout(timer);
    const match = query.value.trim();
    if (!match) { hint.textContent = ""; options(plan.items); return; }
    options([]);
    hint.textContent = uiText("Поиск…");
    timer = setTimeout(async () => {
      try {
        const page = await ui.api("plan/tasks?" + new URLSearchParams({match, limit: "20"}));
        if (version !== pending || !form.isConnected) return;
        options(page.items);
        hint.textContent = page.truncated ? uiText("Показаны первые 20 результатов. Уточните название.") : "";
      } catch (error) {
        if (version === pending && form.isConnected) hint.replaceChildren(notice(error.message));
      }
    }, 180);
  });
  form.append(labelled(uiText("Поиск по всем планам и задачам"), query), labelled(uiText("Задача"), select), hint);
  return select;
}

function editMembers(ui, settings, tools, index, operation, trigger) {
  if (editorDialogOpen()) return;
  const {plan, row, planApi} = settings;
  const {openForm, actions, refresh} = tools;
  const {node, labelled, notice} = ui;
  const adding = operation === "add", linking = operation === "link";
  const action = adding ? uiText("Добавить работу") : linking ? uiText("Привязать задачу") : uiText("Убрать из состава");
  const form = openForm(action);
  const title = node("input"); title.name = "taskTitle"; title.required = true;
  const due = node("input"); due.type = "date"; due.name = "due";
  let select;
  if (adding) {
    form.append(labelled(uiText("Название работы"), title), labelled(uiText("Согласованный срок"), due));
  } else if (linking) select = workOptions(ui, plan, index, form);
  else form.append(node("p", "", uiText("Задача останется в плане, её карточка и история сохранятся.")));
  const {submit, feedback} = actions(form, action, trigger, adding ? title : null);
  const create = createRequest(planApi);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled || adding && !title.value.trim() || linking && !select.value) return;
    const target = {id: plan.id, parentId: row.id, revision: plan.revision};
    for (const control of form.elements) control.disabled = true;
    try {
      if (adding) await create("plan/initiative-work", {...target, title: title.value.trim(), due: due.value || null});
      else if (linking) await planApi("plan/initiative-work", {...target, taskId: select.value});
      else await planApi("plan/parent", {...target, taskId: row.id, parentId: null});
      await refresh(uiText("Состав работ обновлён."));
    } catch (error) { feedback.replaceChildren(notice(error.message)); }
    finally { for (const control of form.elements) control.disabled = false; }
  });
}

// Strip only a legacy subtask prefix, and only from a display label. Card
// titles, references and the links between records use their original values.
function memberLabel(title) {
  // A numeric dotted prefix on its own may be a version or an address.
  return title.replace(/^\d+(?:\.\d+)+\.[\p{L}]\d+(?:\.[\p{L}]?\d+)*\s*[·:–—-]\s*(?=\S)/u, "");
}

function percentage(row) {
  const progress = row.readiness;
  return progress?.value == null ? "" : (progress.kind === "estimate" ? "≈" : "") + progressText(progress.value);
}

export function memberStatus(ui, row, initiative = false) {
  const state = terminalState(row);
  if (state?.kind === "completion") {
    const date = ui.node("time", "gantt-member-status is-complete", "✓ " + uiText("Закрыта") + " " + formatUtcDate(row.completed, "numeric"));
    date.dateTime = row.completed;
    date.title = dateText(row.completed);
    return date;
  }
  const value = percentage(row);
  const progress = value ? uiText("Готовность") + " " + value : uiText("Готовность не указана");
  const pending = [value, taskDueText(row) || uiText("Нет даты завершения")].filter(Boolean).join(" · ");
  return ui.node("span", "gantt-member-status", state?.text || (initiative ? progress : pending));
}

function memberSummary(row) {
  const values = [];
  const progress = percentage(row);
  if (progress) values.push(uiText("Готовность") + " " + progress);
  if (row.completed) values.push(uiText("Факт завершения") + " " + dateText(row.completed));
  else {
    if (row.due) values.push(uiText("Согласованный срок") + " " + dateText(row.due));
    if (row.forecast) values.push(uiText("Прогноз") + " " + dateText(row.forecast));
    if (terminalState(row)) values.push(terminalState(row).text);
  }
  return values.join(" · ");
}

function memberPiece(ui, settings, tools, work, warning) {
  const {node, button, notice} = ui;
  const item = node("li");
  if (work.missing) {
    item.append(node("span", "gantt-member-warning", work.id + " · " + warning));
    return item;
  }
  const piece = node("details", "gantt-member-piece");
  const summary = node("summary");
  const label = memberLabel(work.title);
  summary.title = work.title;
  summary.append(node("span", "gantt-member-title", label), memberStatus(ui, work));
  const body = node("div", "gantt-member-body");
  const preview = node("div");
  body.append(preview);
  const facts = memberSummary(work);
  if (facts) body.append(node("p", "gantt-context", facts));
  const open = button(uiText("Открыть задачу"), "gantt-action gantt-member-open", () => settings.choose(work.id));
  open.setAttribute("aria-label", open.textContent + " · " + work.title);
  body.append(open);
  piece.append(summary, body);
  if (warning) item.append(node("span", "gantt-member-warning", warning));
  item.append(piece);

  // A sealed plan never needs to retrieve a live card to show its members.
  if (!settings.planApi || settings.plan.status === "closed") return item;
  let loaded = false;
  piece.addEventListener("toggle", async () => {
    if (!piece.open || loaded) return;
    loaded = true;
    preview.replaceChildren();
    try {
      const task = await settings.planApi("plan/task?id=" + encodeURIComponent(work.id));
      if (!piece.isConnected) return;
      const path = task.textPath || task.path;
      if (task.brief?.text) {
        preview.append(inspectorText(ui, "gantt-summary-text", task.brief.text, path, tools.display.markdownLink),
          tools.display.evidence(task.brief));
      } else if (task.latest?.length) {
        preview.append(eventCard(ui, task.latest[0], {...tools.display, path}));
      }
    } catch (error) {
      loaded = false;
      if (piece.isConnected) preview.replaceChildren(notice(error.message));
    }
  });
  return item;
}

function appendWorkContext(ui, settings, tools, members, notices) {
  const {row, plan, choose, planApi} = settings;
  const {node, button, notice} = ui;
  const card = node("section", "gantt-work-context");
  card.append(node("h4", "", uiText("Из работ этого плана")));
  tools.brief.append(card);
  for (const {work, warning} of notices.slice(0, 2)) {
    const line = node("div", "gantt-member-warning");
    const text = warning + " · " + memberLabel(work.title || work.id);
    line.append(work.missing ? node("span", "", text) : button(text, "gantt-action", () => choose(work.id)));
    card.append(line);
  }
  const link = button(uiText("Работы в составе") + " · " + members.length, "gantt-action",
    () => choose(row.id, {field: "members"}));
  const events = node("div");
  card.append(events, link);
  if (!planApi || !settings.isInitiative) return;
  const address = new URLSearchParams({id: row.id, planId: plan.id, kind: "initiative", limit: "2"});
  planApi("plan/row/work-events?" + address).then(page => {
    if (!card.isConnected) return;
    for (const event of page.items) {
      if (!members.some(member => member.id === event.taskId)) continue;
      events.append(eventCard(ui, {...event, taskTitle: memberLabel(event.taskTitle)}, {
        ...tools.display, path: event.taskPath, selectMember: id => choose(id),
      }));
    }
    if (!events.childElementCount && !notices.length) {
      for (const work of members.slice(0, 2)) {
        const summary = memberSummary(work);
        if (!summary || work.missing) continue;
        events.append(button(memberLabel(work.title) + " · " + summary, "gantt-action", () => choose(work.id)));
      }
    }
  }).catch(error => { if (card.isConnected) events.replaceChildren(notice(error.message)); });
}

export function appendMembers(ui, settings, tools) {
  const {row, plan, choose, presenting, today} = settings;
  const {node, button} = ui;
  const index = initiativeIndex(plan);
  if (!index.enabled || !row || !choose) return false;
  const {facts} = tools;
  const owner = index.owners.get(row.id);
  const members = index.members.get(row.id) || [];
  const isInitiative = index.initiatives.has(row.id) && row.kind !== "milestone";
  const writable = tools.actions && !presenting && plan.status !== "closed";
  const action = (label, type) => button(label, "gantt-action gantt-member-" + type,
    event => editMembers(ui, settings, tools, index, type, event.currentTarget));
  if (owner) {
    const back = button("← " + owner.title, "gantt-action gantt-member-back", () => choose(owner.id, {field: "members"}));
    facts.prepend(back);
    if (writable) facts.append(action(uiText("Убрать из состава"), "remove"));
  }
  if (!isInitiative && !members.length) return false;
  const section = node("section", "gantt-initiative-members");
  section.tabIndex = -1;
  const heading = uiText("Работы в составе") + " · " + members.length;
  section.setAttribute("aria-label", heading);
  const notices = [];
  if (members.length) {
    section.append(node("h3", "", heading));
    const list = node("ul");
    for (const work of members) {
      const warning = workWarning(row, work, today);
      if (warning) notices.push({work, warning});
      list.append(memberPiece(ui, settings, tools, work, warning));
    }
    section.append(list);
    if (tools.brief) appendWorkContext(ui, {...settings, isInitiative}, tools, members, notices);
  } else section.append(node("p", "gantt-context", uiText("В составе нет отдельных работ.")));
  if (writable && isInitiative) {
    const controls = node("div", "work-tools");
    controls.append(action(uiText("Добавить работу"), "add"), action(uiText("Привязать задачу"), "link"));
    section.append(controls);
  }
  facts.prepend(section);
  return isInitiative;
}
