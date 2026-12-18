import {uiText} from "../shared/i18n.js";
import {createRequest} from "../shared/api.js";
import {isConflictError} from "../shared/conflict.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {dateText} from "./gantt-axis.js";
import {appendRelated} from "./gantt-detail-text.js";
import {planSourceLink} from "../shared/note-links.js";

export function newWorkForm(ui, plan, trigger, finish) {
  const {node, option, labelled, button, notice} = ui;
  if (editorDialogOpen()) return;
  const project = plan.scope === "project";
  const form = node("form", "gantt-form dialog-form");
  const create = createRequest(ui.api);
  const title = node("input"); title.name = project ? "taskTitle" : "milestoneTitle"; title.required = true;
  const due = node("input"); due.type = "date"; due.name = "due";
  const kind = node("select"), scope = node("select");
  form.append(labelled(project ? uiText("Название работы") : uiText("Название вехи"), title));
  if (project) {
    kind.append(option("task", uiText("Задача")), option("milestone", uiText("Веха")));
    form.append(labelled(uiText("Тип работы"), kind));
  } else {
    const scopes = new Map();
    for (const row of plan.items) {
      for (const [field, label] of [["direction", uiText("Направление")], ["project", uiText("Проект")]]) {
        if (row[field]) scopes.set(field + "/" + row[field], label + " · " + row[field + "Title"]);
      }
    }
    scope.append(option("", uiText("Без привязки")));
    for (const [key, name] of scopes) scope.append(option(key, name));
    if (scopes.size) form.append(labelled(uiText("Связать с направлением или проектом из плана"), scope));
  }
  form.append(labelled(uiText("Согласованный срок (необязательно)"), due));
  const tools = node("div", "work-tools");
  const submit = node("button", "button button-primary", project ? uiText("Добавить в проект") : uiText("Добавить в план")); submit.type = "submit";
  tools.append(submit, button(uiText("Отменить"), "button button-secondary", () => dialog.requestClose()));
  const output = node("div");
  form.append(tools, output);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!title.value.trim() || submit.disabled) return;
    const payload = {
      title: title.value.trim(),
      ...(project ? {projectId: plan.id, kind: kind.value} : {planId: plan.id}),
      ...(due.value ? {due: due.value} : {}),
    };
    if (scope.value) {
      const [field, id] = scope.value.split("/");
      payload[field] = id;
    }
    for (const control of form.elements) control.disabled = true;
    try {
      const item = await create(project ? "plan/project-work" : "plan/milestone", payload);
      dialog.close();
      await finish(item);
    } catch (error) { output.replaceChildren(notice(error.message)); }
    finally { for (const control of form.elements) control.disabled = false; }
  });
  const dialog = openEditorDialog({title: project ? uiText("Новая работа") : uiText("Новая веха"), context: plan.title, trigger,
    content: form, size: "compact", initialFocus: title, isBusy: () => submit.disabled});
}

export function dependencySection(ui, settings) {
  const {node, button, option, labelled, notice, api} = ui;
  const {task, plan, openForm, actions, refresh, markdownLink, selectRelated} = settings;
  const group = node("section", "gantt-dependencies");
  const header = node("div", "gantt-pane-heading");
  header.append(node("h3", "", uiText("Зависимости")));
  group.append(header);
  const relations = task.relations;
  if (relations.error) {
    group.append(notice(relations.error));
    return group;
  }
  const {predecessors, successors} = relations;
  const add = button(uiText("Добавить предшественника"), "gantt-action", () => editRelation("add", add));
  header.append(add);
  for (const [name, rows] of [[uiText("Сначала завершить"), predecessors], [uiText("Затем можно начать"), successors]]) {
    if (!rows.length) continue;
    const line = node("div", "gantt-relation");
    line.append(node("span", "gantt-byline", name));
    const list = node("ul");
    for (const related of rows) {
      const li = node("li");
      if (!related.path || related.missing) {
        li.append(node("span", "gantt-context", uiText("Недоступная карточка · ") + related.id));
      } else if (plan.items.some(row => row.id === related.id && !row.missing)) {
        li.append(button(related.title, "gantt-action", () => selectRelated(related.id)));
      } else li.append(markdownLink(related.title + " ↗", related.path));
      if (related.kind === "milestone") li.append(node("small", "gantt-byline", uiText("Веха")));
      if (related.linkPath && Number.isInteger(related.linkLine)) {
        const successor = rows === predecessors ? task.id : related.id;
        const predecessor = rows === predecessors ? related.id : task.id;
        const source = planSourceLink(ui, uiText("Строка ") + related.linkLine + " ↗", "dependency", successor, predecessor);
        source.classList.add("gantt-link-source");
        source.title = related.linkPath + uiText(" · строка ") + related.linkLine;
        source.setAttribute("aria-label", uiText("Запись зависимости · ") + source.title);
        li.append(source);
      }
      list.append(li);
    }
    line.append(list);
    group.append(line);
  }
  if (!predecessors.length && !successors.length) group.append(node("p", "gantt-context", uiText("Связи с другими работами пока не заданы.")));
  if (predecessors.length) {
    const remove = button(uiText("Убрать связь"), "gantt-action", () => editRelation("remove", remove));
    group.append(remove);
  }
  function editRelation(action, trigger) {
    const adding = action === "add";
    const form = openForm(adding ? uiText("Что должно завершиться до начала этой работы?") : uiText("Какую зависимость убрать?"));
    const select = node("select"); select.name = "predecessor"; select.required = true;
    const query = node("input"); query.type = "search"; query.name = "taskSearch";
    const hint = node("small", "gantt-byline"); hint.setAttribute("role", "status");
    const effect = node("div", "gantt-date-preview");
    effect.setAttribute("aria-live", "polite");
    select.addEventListener("change", () => {
      effect.replaceChildren();
      if (!select.value) return;
      const selected = select.selectedOptions[0].textContent;
      const row = plan.items.find(item => item.id === select.value);
      effect.append(node("strong", "", selected + " → " + task.title),
        node("p", "", adding ? uiText("Связь появится во всех планах. Даты работ не сдвинутся автоматически.")
          : uiText("Связь исчезнет во всех планах. Даты работ сохранятся.")));
      const finish = row?.completed || row?.forecast;
      if (adding && finish && task.start && finish > task.start) {
        effect.append(node("p", "gantt-impact-state is-changed", uiText("Проверьте последовательность дат") + " · " +
          dateText(finish) + " → " + dateText(task.start)));
      }
      appendRelated(ui, effect, {successors});
    });
    const excluded = new Set([task.id, ...predecessors.map(item => item.id)]);
    function options(list) {
      effect.replaceChildren();
      const items = adding ? list.filter(item => !excluded.has(item.id) && !item.missing) : list;
      const counts = new Map();
      for (const item of items) counts.set(item.title, (counts.get(item.title) || 0) + 1);
      select.replaceChildren(option("", items.length ? uiText("Выберите работу") : uiText("Нет подходящих работ")));
      for (const item of items) {
        const label = item.missing ? uiText("Недоступная карточка · ") + item.id : (item.kind === "milestone" ? uiText("Веха · ") : "") + item.title;
        select.append(option(item.id, item.path && counts.get(item.title) > 1 ? label + " · " + item.path : label));
      }
    }
    options(adding ? plan.items : predecessors);
    let pending = 0, timer;
    if (adding) {
      form.append(labelled(uiText("Поиск по всем планам и задачам"), query));
      query.addEventListener("input", () => {
        const version = ++pending;
        clearTimeout(timer);
        if (!query.value.trim()) { hint.textContent = ""; options(plan.items); return; }
        options([]); hint.textContent = uiText("Поиск…");
        timer = setTimeout(async () => {
          try {
            const page = await api("plan/tasks?" + new URLSearchParams({match: query.value.trim(), limit: "20"}));
            if (version !== pending || !form.isConnected) return;
            options(page.items);
            hint.textContent = page.total > page.items.length ? uiText("Показаны первые 20 результатов. Уточните название.") : "";
          } catch (error) {
            if (version === pending && form.isConnected) hint.replaceChildren(notice(error.message));
          }
        }, 180);
      });
    }
    form.append(labelled(uiText("Предшественник"), select), hint, effect);
    const {submit, feedback} = actions(form, adding ? uiText("Добавить связь") : uiText("Убрать связь"), trigger, null, "compact");
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled || !select.value) return;
      for (const control of form.elements) control.disabled = true;
      try {
        await api("plan/dependency", {id: task.id, predecessor: select.value, action, revision: relations.revision ?? task.revision});
        await refresh(adding ? uiText("Зависимость добавлена.") : uiText("Зависимость убрана."));
      } catch (error) { feedback.replaceChildren(notice(error.message)); }
      finally { for (const control of form.elements) control.disabled = false; }
    });
  }
  return group;
}

export function scenarioForm(ui, settings) {
  const {node, labelled, counted, api, notice} = ui;
  const {task, form, actions, trigger, markdownLink, refresh} = settings;
  const forecast = node("input"); forecast.type = "date"; forecast.name = "scenarioForecast"; forecast.required = true;
  forecast.value = task.forecast || "";
  const result = node("section", "gantt-scenario-result");
  result.setAttribute("aria-live", "polite");
  form.append(labelled(uiText("Предполагаемая дата завершения"), forecast), result);
  const {submit, feedback} = actions(form, uiText("Рассчитать"), trigger, null, "compact");
  let revision = null;
  function reset() {
    revision = null;
    result.replaceChildren();
    feedback.replaceChildren();
    submit.textContent = uiText("Рассчитать");
  }
  forecast.addEventListener("input", reset);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled || !forecast.value) return;
    for (const control of form.elements) control.disabled = true;
    const payload = {id: task.id, forecast: forecast.value};
    try {
      if (revision) {
        await api("plan/scenario/apply", {...payload, revision});
        await refresh(uiText("Прогнозы сохранены в карточках."));
        return;
      }
      const preview = await api("plan/scenario/preview", payload);
      const total = counted(preview.changed, [uiText("изменение"), uiText("изменения"), uiText("изменений")]);
      result.replaceChildren(node("h4", "", uiText("Предпросмотр · ") + total));
      const list = node("ol");
      const labels = {changed: uiText("Сдвиг прогноза"), unchanged: uiText("Без изменения"), blocked: uiText("Нужны данные"), completed: uiText("Завершено")};
      for (const row of preview.rows) {
        const item = node("li", "gantt-impact");
        const head = node("div", "gantt-impact-heading");
        head.append(node("strong", "", row.title), node("span", "gantt-impact-state is-" + row.status, labels[row.status]));
        item.append(head);
        if (row.status === "changed") {
          item.append(node("p", "gantt-impact-date", dateText(row.before) + " → " + dateText(row.after)));
        } else if (row.status === "completed") {
          item.append(node("p", "gantt-impact-date", uiText("Факт · ") + dateText(row.completed)));
        } else if (row.status === "unchanged" && row.after) {
          item.append(node("p", "gantt-impact-date", uiText("Прогноз · ") + dateText(row.after)));
        }
        const deadline = row.due ? [uiText("Согласованный срок ") + dateText(row.due)] : [uiText("Срок не согласован")];
        if (Number.isInteger(row.slackDays)) {
          deadline.push(row.slackDays === 0 ? uiText("точно в срок") : (row.slackDays < 0 ? uiText("позже на ") : uiText("запас ")) + Math.abs(row.slackDays) + uiText(" дн."));
        }
        item.append(node("p", "gantt-byline", deadline.join(" · ")));
        if (row.reason) item.append(node("p", "", row.reason));
        const foot = node("div", "gantt-impact-foot");
        if (row.plans.length) foot.append(node("span", "", row.plans.map(p => p.title).join(" · ")));
        foot.append(markdownLink(uiText("Карточка ↗"), row.path));
        item.append(foot); list.append(item);
      }
      result.append(list);
      if (preview.changed) {
        revision = preview.revision;
        submit.textContent = uiText("Применить прогнозы");
      } else feedback.textContent = uiText("Записывать изменения не требуется.");
    } catch (error) {
      reset();
      feedback.replaceChildren(notice(isConflictError(error) ? error.message + uiText(" Рассчитайте сценарий ещё раз.") : error.message));
    } finally { for (const control of form.elements) control.disabled = false; }
  });
}
