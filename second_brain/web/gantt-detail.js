import {uiLocale, uiText} from "./workspace-language.js";
import {isConflictError} from "./shared/conflict.js";
import {obsidianOpenUrl} from "./shared/obsidian.js";
import {openEditorDialog} from "./editor-dialog.js";
import {markdownEditor} from "./markdown-editor.js";
import {resultURL} from "./gantt-okr-values.js";
import {recordedSpan} from "./gantt-rows.js";
import {workEvents} from "./gantt-work-events.js";
import {progressText, dateLabels, dateText, dayOf, isoDay, todayDay} from "./gantt-axis.js";
import {dependencySection, scenarioForm} from "./gantt-dependencies.js";
import {inspectorText, readinessText} from "./gantt-detail-text.js";
import {planScopeLabel} from "./gantt-scope.js";

function authorText(entry) {
  if (!entry) return "";
  if (entry.acceptedByOwner) return uiText("ИИ · принято владельцем");
  if (entry.author === "ai") return uiText("ИИ");
  if (entry.manual || entry.author === "manual") return uiText("Вручную");
  return "";
}

export function cardLinks(ui, root) {
  return function markdownLink(name, path, source, line, subpath) {
    const href = obsidianOpenUrl({root, path, subpath});
    return ui.link(name, href, "text-link");
  };
}

export function evidenceLink(ui, root, source, label) {
  if (source.unavailable) return null;
  let href;
  if (source.path.startsWith("Sources/Originals/")) {
    const match = /^Sources\/Originals\/([a-f0-9]{64})\.(?:md|txt)$/.exec(source.path);
    if (!match || source.id !== match[1] || !Number.isSafeInteger(source.line) || source.line < 1) return null;
    href = `/original/${source.id}?start=${source.line}`;
    label = uiText("Открыть оригинал");
  } else {
    if (!source.href) return null;
    let url;
    try { url = new URL(source.href, location.href); } catch { return null; }
    if (url.origin !== location.origin || !url.pathname.startsWith("/source/")) return null;
    href = url.href;
  }
  const a = ui.link(label || uiText("Проверить источник ↗"), href, "text-link");
  a.target = "_blank";
  a.rel = "noopener";
  return a;
}

export function rowInspector(ui, settings) {
  const {node, button, labelled, link, api, notice} = ui;
  const {task, row, root, deselect} = settings;
  const group = settings.group;
  const readOnly = !!task.readOnly;
  const milestone = row?.kind === "milestone";
  const journal = settings.journal || {
    current: () => api("plan/task?id=" + encodeURIComponent(task.id)),
    events: offset => api("plan/events?" + new URLSearchParams({id:task.id, offset})),
    edit: payload => api("plan/task/edit", payload)
  };
  const panel = node("section", "gantt-inspector");
  panel.setAttribute("aria-label", group?.label || (milestone ? uiText("Выбранная веха") : uiText("Выбранная задача")));
  const identity = node("div", "gantt-pane gantt-identity");
  const heading = node("div", "gantt-pane-heading");
  const title = node("h2", "", task.title);
  title.tabIndex = -1;
  const close = button("×", "gantt-close", deselect);
  close.setAttribute("aria-label", uiText("Снять выделение"));
  const headActions = node("div", "gantt-pane-actions");
  const markdownLink = cardLinks(ui, root);
  if (root && task.path && task.stored !== false) {
    const quickObsidian = markdownLink("Obsidian ↗", task.path);
    quickObsidian.className = "gantt-obsidian-chip";
    quickObsidian.title = uiText("Открыть в Obsidian · ") + task.path;
    quickObsidian.setAttribute("aria-label", uiText("Открыть в Obsidian · ") + task.title);
    headActions.append(quickObsidian);
  }
  headActions.append(close);
  heading.append(title, headActions);
  const sectionHeader = node("div", "gantt-inspector-head");
  sectionHeader.append(heading);
  identity.append(sectionHeader);
  const facts = node("div", "gantt-identity-body");
  identity.append(facts);
  const scope = [row?.directionTitle, row?.projectTitle].filter(Boolean).join(" / ");
  if (milestone || scope) facts.append(node("p", "gantt-context", [milestone ? uiText("Веха") : "", scope].filter(Boolean).join(" · ")));
  const prose = (text, style, journalEntry) => inspectorText(ui, style, text, task.textPath || task.path, markdownLink, journalEntry);
  const cardActions = node("div", "work-tools");
  if (task.path && task.stored !== false) cardActions.append(markdownLink(readOnly ? uiText("Открыть снимок в Obsidian ↗") : uiText("Открыть карточку в Obsidian ↗"), task.path));
  if (!readOnly && group?.kind !== "group") cardActions.append(link(uiText("Показать связи"), "#map?" + new URLSearchParams({id:task.id}), "text-link"));

  function byline(entry) {
    const parts = [authorText(entry)];
    if (entry.updated) {
      const stamp = new Date(entry.updated);
      if (!Number.isNaN(stamp.valueOf())) parts.push(stamp.toLocaleDateString(uiLocale, {day: "numeric", month: "short", year: "numeric"}));
    }
    return parts.filter(Boolean).join(" · ");
  }

  function evidence(entry) {
    const sources = node("div", "gantt-evidence");
    for (const source of entry.sources || []) {
      const details = node("details");
      const name = source.path.startsWith("Sources/Originals/") ? uiText("Оригинал") : source.path.split("/").pop().replace(/\.md$/i, "");
      const summary = node("summary", "", name + uiText(" · строка ") + source.line);
      summary.title = source.path;
      details.append(summary);
      if (source.quote) details.append(node("blockquote", "", source.quote));
      if (source.unavailable) details.append(node("p", "gantt-byline", uiText("Исходная строка недоступна.")));
      const a = evidenceLink(ui, root, source);
      if (a) details.append(a);
      sources.append(details);
    }
    return sources;
  }

  let editDate, editReadiness;
  if (group) {
    facts.append(node("p", "gantt-context", readOnly ? group.label + uiText(" · снимок плана") : group.label));
    const measures = node("dl", "gantt-facts");
    if (group.progress?.value != null) {
      const value = (group.progress.hasEstimates ? "≈" : "") + progressText(group.progress.value);
      measures.append(node("dt", "", uiText("Готовность работ")), node("dd", "", value));
    }
    measures.append(node("dt", "", uiText("Работ в составе")), node("dd", "", String(group.rows.length)));
    const span = recordedSpan(group.rows);
    if (span) measures.append(node("dt", "", uiText("Даты работ")), node("dd", "", dateText(span.start) + " — " + dateText(span.end)));
    if (group.kind === "key_result") cardActions.append(link(uiText("Критерии и замеры"), resultURL(group.id, settings.plan.id), "text-link"));
    facts.append(measures, cardActions);
    if (group.rows.length) {
      const members = node("details", "gantt-members");
      members.append(node("summary", "", uiText("Работы в составе")));
      members.addEventListener("toggle", () => {
        if (!members.open || members.querySelector("ul")) return;
        const list = node("ul");
        for (const item of group.rows) {
          const line = node("li");
          if (item.missing && !readOnly) line.append(node("span", "gantt-context", item.title || uiText("Карточка недоступна")));
          else line.append(button(item.title || item.id, "gantt-action", () => settings.selectMember(item.id)));
          list.append(line);
        }
        members.append(list);
      });
      facts.append(members);
    }
  } else appendTaskFacts();
  if (settings.exclusion || settings.scopeButton) {
    const participation = node("div", "gantt-row-scope");
    if (settings.exclusion) participation.append(node("p", "gantt-scope-label", planScopeLabel(settings.exclusion)));
    if (settings.scopeButton) participation.append(settings.scopeButton);
    facts.append(participation);
  }

  function appendTaskFacts() {
    const dates = node("dl", "gantt-facts");
    const state = task.readiness;
    const readiness = node("dd", "", readinessText(state));
    if (!readOnly) {
      editReadiness = button(state?.value != null ? uiText("Изменить") : uiText("Указать"), "gantt-action gantt-readiness-edit",
        () => readinessForm(editReadiness));
      editReadiness.setAttribute("aria-label", uiText("Изменить готовность"));
      readiness.append(editReadiness);
    }
    if (state?.reason || state?.source) {
      const basis = node("details", "gantt-schedule-history");
      basis.append(node("summary", "", uiText("Основание готовности")));
      if (state.reason) basis.append(prose(state.reason, "gantt-event-text"));
      if (state.source) basis.append(evidence({sources: [state.source]}));
      readiness.append(basis);
    }
    dates.append(node("dt", "", uiText("Готовность")), readiness);
    if (task.resolution && typeof task.resolution === "object") {
      const resLabel = task.resolution.status === "accepted_by_stakeholder"
        ? uiText("Принято заказчиком (100% в ОКР)")
        : task.resolution.status === "cancelled"
          ? uiText("Отменено (вне расчёта ОКР)")
          : uiText("Закрыто по замерам");
      const resCell = node("dd", "", resLabel);
      if (task.resolution.reason || task.resolution.source) {
        const resBasis = node("details", "gantt-schedule-history");
        resBasis.append(node("summary", "", uiText("Основание решения")));
        if (task.resolution.reason) resBasis.append(prose(task.resolution.reason, "gantt-event-text"));
        if (task.resolution.source) resBasis.append(evidence({sources: [task.resolution.source]}));
        resCell.append(resBasis);
      }
      dates.append(node("dt", "", uiText("Приёмка / статус")), resCell);
    }
    const detailLabels = task.baseline
      ? {start: dateLabels.start, baseline: uiText("Базовая дата плана"), ...dateLabels}
      : dateLabels;
    for (const [field, label] of Object.entries(detailLabels)) {
      if (field === "start" && milestone) continue;
      const value = node("dd", task[field] ? "" : "gantt-missing-date", task[field] ? dateText(task[field]) : uiText("Нет даты"));
      const day = dayOf(task[field]), due = dayOf(task.due);
      if (day !== null && due !== null && (field === "forecast" || field === "completed")) {
        const delta = day - due;
        const difference = !delta ? uiText("Совпадает со сроком") : (delta > 0 ? uiText("Позже на ") : uiText("Раньше на ")) + Math.abs(delta) + uiText(" дн.");
        value.append(node("small", "gantt-difference", difference));
      }
      const baseline = dayOf(task.baseline);
      if (field === "forecast" && day !== null && baseline !== null) {
        const days = day - baseline;
        const offset = days > 0 ? "+" + days : String(days);
        value.append(node("small", "gantt-difference", uiText("От базовой даты · ") + offset + uiText(" дн.")));
      }
      dates.append(node("dt", "", label), value);
    }
    editDate = button(uiText("Изменить даты"), "gantt-action", () => dateForm());
    const dateActions = node("div", "gantt-date-actions");
    const scenario = button(uiText("Что если…"), "gantt-action", () => {
      const form = openForm(uiText("Что изменится при переносе прогноза?"));
      scenarioForm(ui, {task, form, actions, trigger: scenario, markdownLink, refresh});
    });
    dateActions.append(editDate);
    if (!task.completed) dateActions.append(scenario);
    facts.append(dates, dateActions, cardActions);
    if (settings.plan.scope === "project") {
      const plans = node("details", "gantt-members");
      const links = node("div", "gantt-plan-links");
      plans.append(node("summary", "", uiText("Участие работы в планах")), links);
      let loaded = false;
      plans.addEventListener("toggle", async () => {
        if (!plans.open || loaded) return;
        loaded = true;
        links.textContent = uiText("Загружаем планы…");
        try {
          const data = await api("plan/task-location?id=" + encodeURIComponent(task.id));
          links.replaceChildren(node("p", "gantt-context", data.plans.length ?
            uiText("Откройте период, чтобы изменить участие работы в расчёте ОКР.") : uiText("Работа пока не входит в активные планы.")));
          for (const period of data.plans) links.append(link(period.title, settings.urlFor(period.id, task.id), "text-link"));
        } catch (error) { loaded = false; links.replaceChildren(notice(error.message)); }
      });
      facts.append(plans);
    }
    const recorded = ["baseline", "due", "forecast", "completed"].filter(field => task[field] && task[field + "Line"]);
    if (recorded.length || task.scheduleHistory?.length) {
      const basis = node("details", "gantt-schedule-history");
      basis.append(node("summary", "", uiText("Основания дат")));
      for (const field of recorded) {
        basis.append(node("p", "", detailLabels[field] + " · " + task.path + uiText(" · строка ") + task[field + "Line"]));
      }
      if (task.scheduleHistory?.length) {
        const shown = task.scheduleHistory.length;
        const title = shown < task.scheduleHistoryTotal ? uiText("Последние изменения · ") + shown + uiText(" из ") + task.scheduleHistoryTotal : uiText("История изменений");
        basis.append(node("strong", "", title));
      }
      for (const change of task.scheduleHistory || []) {
        const article = node("article");
        article.append(node("strong", "", dateLabels[change.field] + " · " + dateText(change.before) + " → " + dateText(change.after)));
        const author = byline({author: change.actor, updated: change.updated});
        if (author) article.append(node("p", "gantt-byline", author));
        if (change.reason) article.append(node("p", "", change.reason));
        article.append(evidence(change));
        basis.append(article);
      }
      facts.append(basis);
    }
  }
  const brief = node("div", "gantt-pane gantt-brief");
  const briefHead = node("div", "gantt-pane-heading");
  const briefTitle = node("div", "gantt-section-title");
  briefTitle.append(node("h3", "", uiText("Коротко")));
  const attribution = task.brief?.text && byline(task.brief);
  if (attribution) briefTitle.append(node("span", "gantt-byline", attribution));
  briefHead.append(briefTitle);
  if (!readOnly) briefHead.append(button(uiText("Изменить"), "gantt-action", event => textForm("brief", task.brief, event.currentTarget)));
  brief.append(briefHead);
  if (task.brief?.text) {
    brief.append(prose(task.brief.text, "gantt-summary-text"), evidence(task.brief));
  } else brief.append(node("p", "gantt-empty", readOnly ? uiText("В снимке нет сводки этой строки.") : uiText("Краткая сводка пока не записана.")));

  const latest = node("div", "gantt-pane gantt-history");
  const latestHead = node("div", "gantt-pane-heading");
  latestHead.append(node("h3", "", uiText("История")));
  if (!readOnly) latestHead.append(button(uiText("Добавить"), "gantt-action", event => textForm("latest", null, event.currentTarget)));
  latest.append(latestHead);
  const events = node("div", "gantt-events");
  latest.append(events);
  function eventCard(item) {
    const article = node("article", "gantt-event");
    const meta = node("div", "gantt-event-head");
    const operation = /^(сводка|прогноз|готовность|заметка|старт|план|риск(?: снят)?|зависимость) · /i.exec(item.text);
    if (operation) meta.append(node("strong", "gantt-event-kind", operation[1]));
    const date = node(item.date ? "time" : "span", "gantt-event-date", dateText(item.date));
    if (item.date) date.dateTime = item.date;
    meta.append(date);
    const author = authorText(item);
    if (author) meta.append(node("span", "gantt-byline", author));
    if (!readOnly) meta.append(button(uiText("Исправить"), "gantt-action", event => textForm("latest", item, event.currentTarget)));
    article.append(meta, prose(item.text.slice(operation?.[0].length || 0), "gantt-event-text", !!operation), evidence(item));
    return article;
  }
  events.append(...task.latest.map(eventCard));
  let shown = task.latest.length;
  if (shown < task.latestTotal) {
    const output = node("div", "gantt-page-feedback");
    const more = button(uiText("Предыдущие события"), "gantt-action", async () => {
      more.disabled = true; output.replaceChildren();
      try {
        const page = await journal.events(shown);
        if (!more.isConnected) return;
        if (page.revision !== task.revision) throw Error(uiText("История изменилась. Нажмите «Обновить», чтобы перечитать строку."));
        const cards = page.items.map(eventCard);
        events.append(...cards);
        shown += cards.length;
        if (!page.truncated) more.hidden = true;
        if (cards.length) {
          cards[0].tabIndex = -1; cards[0].focus({preventScroll: true});
          cards[0].scrollIntoView({block: "nearest"});
        }
      } catch (error) { output.replaceChildren(notice(error.message)); }
      finally { more.disabled = false; }
    });
    latest.append(more, output);
  }
  if (!task.latest.length) latest.append(node("p", "gantt-empty", group ? (readOnly ? uiText("В снимке нет событий этой строки.") : uiText("Событий по этой строке пока нет.")) : uiText("Здесь появятся события по задаче.")));
  if (group?.rows.length && !readOnly && journal.workEvents) {
    latest.append(workEvents(ui, {load:journal.workEvents, open:task.latestTotal === 0,
      selectMember:settings.selectMember, evidence, markdownLink, authorText}));
  }
  let dialog;

  const sections = node("div", "gantt-inspector-switch");
  sections.setAttribute("role", "group");
  sections.setAttribute("aria-label", uiText("Раздел выбранной работы"));
  const mobilePanes = [["work", group?.label || uiText("Работа"), facts], ["brief", uiText("Коротко"), brief], ["history", uiText("История"), latest]];
  function selectPane(name) {
    panel.setAttribute("data-pane", name);
    for (const control of sections.children) control.setAttribute("aria-pressed", String(control.value === name));
    if (sections.offsetWidth) panel.closest(".gantt-detail-place")?.scrollTo(0, 0);
  }
  for (const [name, label, pane] of mobilePanes) {
    pane.id = "gantt-" + task.id + "-" + name;
    const control = button(label, "gantt-inspector-tab", () => selectPane(name));
    control.value = name;
    control.setAttribute("aria-controls", pane.id);
    sections.append(control);
  }
  selectPane(settings.pane || "brief");
  sectionHeader.append(sections);
  panel.append(identity, brief, latest);
  if (!group) panel.append(dependencySection(ui, {...settings, markdownLink, openForm, actions, refresh}));

  function refresh(message) {
    dialog.close();
    return settings.refresh(message);
  }
  function openForm(title) {
    const form = node("form", "gantt-form");
    form.setAttribute("aria-label", title);
    return form;
  }
  function readinessForm(trigger = editReadiness) {
    selectPane("work");
    const form = openForm(uiText("Изменить готовность"));
    form.classList.add("gantt-decision-form");
    const value = node("input");
    value.type = "number"; value.name = "value"; value.min = "0"; value.max = "100";
    value.step = "any"; value.inputMode = "decimal"; value.required = true;
    value.value = task.readiness?.value ?? "";
    const date = node("input");
    date.type = "date"; date.name = "date"; date.required = true; date.value = isoDay(todayDay());
    const kind = node("select"); kind.name = "kind";
    kind.append(ui.option("estimate", uiText("Оценка")), ui.option("fact", uiText("Подтверждённый факт")));
    kind.value = task.readiness?.kind || "estimate";
    const reason = node("input");
    reason.type = "text"; reason.name = "reason";
    const fields = node("div", "gantt-decision-fields");
    fields.append(labelled(uiText("Готовность, %"), value), labelled(uiText("Тип значения"), kind), labelled(uiText("На дату"), date));
    form.append(fields, labelled(uiText("Комментарий (необязательно)"), reason));
    const {submit, feedback} = actions(form, uiText("Сохранить готовность"), trigger, value);
    value.select();
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      form.inert = submit.disabled = true;
      try {
        const saved = await api("plan/okr/readiness", {id:task.id, revision:task.revision, value:value.value,
          date:date.value, kind:kind.value, reason:reason.value.trim() || uiText("Ручная правка в Ганте.")});
        await refresh(saved.readiness.date > date.value ? uiText("Готовность за ") + dateText(date.value) +
          uiText(" внесена в историю. Текущее значение — ") + readinessText(saved.readiness) + "." : uiText("Готовность сохранена."));
        settings.restoreReadinessFocus?.(trigger);
      } catch (error) {
        await displayError(error, feedback);
      } finally { form.inert = submit.disabled = false; }
    });
  }
  function actions(form, label, trigger, initialFocus) {
    const commands = node("div", "work-tools");
    const submit = node("button", "button button-primary", label);
    submit.type = "submit";
    commands.append(submit, button(uiText("Отменить"), "button button-secondary", () => dialog.requestClose()));
    const feedback = node("div", "gantt-form-feedback");
    feedback.setAttribute("aria-live", "polite");
    form.append(commands, feedback);
    dialog = openEditorDialog({title: form.getAttribute("aria-label"), context: task.title, trigger, content: form,
      initialFocus: initialFocus || form.querySelector("textarea, input, select"), isBusy: () => submit.disabled});
    return {submit, feedback};
  }
  function textForm(field, entry, trigger) {
    const form = openForm(field === "brief" ? uiText("Редактировать сводку") : entry ? uiText("Исправить событие") : uiText("Новое событие"));
    const text = node("textarea");
    text.name = "text"; text.value = entry?.text || "";
    text.required = field === "latest";
    form.append(markdownEditor(ui, text, {label: field === "brief" ? uiText("Коротко") : uiText("Текст события"), minHeading:3,
      render: value => prose(value, field === "brief" ? "gantt-summary-text" : "gantt-event-text")}));
    const date = node("input");
    if (field === "latest") {
      date.type = "date"; date.name = "date"; date.value = entry?.date || "";
      form.append(labelled(uiText("Дата события, если известна"), date));
    }
    const references = node("details", "gantt-edit-sources");
    const paths = node("textarea");
    paths.name = "sources"; paths.rows = 2;
    paths.value = (entry?.sources || []).map(s => s.path + ":" + s.line).join("\n");
    const initialPaths = paths.value;
    references.append(node("summary", "", uiText("Источники")), labelled(uiText("Путь.md:строка, один источник на строку"), paths));
    form.append(references);
    const {submit, feedback} = actions(form, uiText("Сохранить"), trigger);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      form.inert = submit.disabled = true;
      feedback.replaceChildren();
      try {
        const payload = {id: task.id, revision: task.revision, field, text: text.value};
        if (field === "latest") {
          if (entry) payload.entryId = entry.id;
          payload.date = date.value || null;
        }
        if (paths.value !== initialPaths) payload.sources = paths.value.split("\n").filter(v => v.trim()).map(v => {
          const parts = v.trim().match(/^(.+):(\d+)$/);
          if (!parts || +parts[2] < 1) throw Error(uiText("Укажите путь и номер строки для каждого источника."));
          return {path: parts[1], line: Number(parts[2])};
        });
        await journal.edit(payload);
        await refresh(uiText("Изменения сохранены."));
      } catch (error) {
        await displayError(error, feedback);
      } finally { form.inert = submit.disabled = false; }
    });
  }
  async function displayError(error, feedback) {
    feedback.replaceChildren(notice(error.message));
    if (!isConflictError(error)) return;
    const current = await journal.current().catch(() => null);
    if (!current || !feedback.isConnected) return;
    const info = node("details", "gantt-conflict");
    info.open = true;
    info.append(node("summary", "", uiText("Текущая карточка")));
    if (!group) {
      info.append(node("p", "", uiText("Готовность · ") + readinessText(current.readiness)));
      info.append(node("p", "", Object.entries(dateLabels).map(([field, label]) => label + " · " + dateText(current[field])).join(" / ")));
    }
    info.append(prose(current.brief?.text || uiText("Сводка пока не записана."), "gantt-summary-text"));
    for (const entry of current.latest) info.append(prose(dateText(entry.date) + " · " + entry.text, "gantt-event-text"));
    feedback.append(info, button(uiText("Отбросить правку и перечитать карточку"), "button button-secondary", () => refresh(uiText("Карточка перечитана."))));
  }

  function dateForm(dragged) {
    if (dragged) selectPane("work");
    const form = openForm(milestone ? uiText("Даты вехи") : uiText("Даты задачи"));
    const field = node("select");
    for (const key of milestone ? ["due", "forecast", "completed"] : ["due", "forecast", "completed", "start"]) field.append(ui.option(key, dateLabels[key]));
    if (dragged) field.value = dragged.field;
    const date = node("input"); date.type = "date"; date.name = "value";
    const reason = node("input"); reason.type = "text"; reason.maxLength = 600; reason.name = "reason";
    const reasonBox = labelled(uiText("Основание"), reason);
    const preview = node("div", "gantt-date-preview");
    form.append(labelled(uiText("Поле карточки"), field), labelled(uiText("Дата"), date), reasonBox, preview);
    const labels = {start: uiText("Сохранить начало"), due: uiText("Проверить перенос"), forecast: uiText("Проверить прогноз"), completed: uiText("Проверить факт")};
    let proposal = null;
    function invalidate() {
      proposal = null;
      preview.replaceChildren();
      feedback.replaceChildren();
      submit.textContent = labels[field.value];
    }
    function fill() {
      date.value = task[field.value] || "";
      date.min = field.value === "due" ? task.start || "" : "";
      date.max = field.value === "start" ? task.due || "" : "";
      if (field.value === "completed") date.max = isoDay(todayDay());
      reason.value = "";
      reason.required = field.value === "completed";
      reasonBox.hidden = !["forecast", "completed"].includes(field.value);
      reasonBox.querySelector("span").textContent = reason.required ? uiText("Основание изменения факта завершения") : uiText("Основание прогноза (необязательно)");
    }
    fill();
    if (dragged) date.value = dragged.value;
    const {submit, feedback} = actions(form, labels[field.value], editDate, date);
    field.addEventListener("change", () => { fill(); invalidate(); });
    date.addEventListener("input", invalidate);
    reason.addEventListener("input", invalidate);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = field.disabled = date.disabled = reason.disabled = true;
      try {
        if (field.value === "start") {
          await api("plan/task/edit", {id: task.id, revision: task.revision, field: "start", value: date.value || null});
          await refresh(uiText("Дата начала сохранена."));
          return;
        }
        const agreed = field.value === "due";
        const route = agreed ? "plan/due/" : "plan/schedule/";
        const payload = agreed ? {id: task.id, due: date.value || null} :
          {id: task.id, field: field.value, value: date.value || null, reason: reason.value.trim()};
        if (proposal) {
          await api(route + "apply", {...payload, revision: proposal.revision});
          await refresh(dateLabels[field.value] + uiText(" · изменение сохранено."));
          return;
        }
        const result = await api(route + "preview", payload);
        if (!result.changed) { feedback.textContent = uiText("Это значение уже записано."); return; }
        proposal = result;
        preview.replaceChildren(node("strong", "", dateLabels[field.value] + " · " + dateText(result.before) + " → " + dateText(result.after)));
        if (!agreed) preview.append(node("p", "", uiText("Согласованный срок · ") + dateText(result.due)));
        if (result.plans.length) preview.append(node("p", "", uiText("Изменение увидят планы «") + result.plans.map(p => p.title).join(uiText("», «")) + uiText("».")));
        const confirm = {due: uiText("Подтвердить перенос"), forecast: uiText("Сохранить прогноз"), completed: uiText("Подтвердить факт")};
        submit.textContent = confirm[field.value];
      } catch (error) {
        invalidate();
        await displayError(error, feedback);
      } finally { submit.disabled = field.disabled = date.disabled = reason.disabled = false; }
    });
  }
  return {element: panel, dateForm, readinessForm};
}

export {rowInspector as taskInspector};
