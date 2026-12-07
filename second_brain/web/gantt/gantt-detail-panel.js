import {uiText} from "../shared/i18n.js";
import {workEvents} from "./gantt-work-events.js";
import {dateText} from "./gantt-axis.js";
import {dependencySection, scenarioForm} from "./gantt-dependencies.js";
import {inspectorText} from "./gantt-detail-text.js";
import {appendGroupFacts, appendParticipationScope, appendTaskFacts, authorText, byline, cardLinks, evidence} from "./gantt-detail-facts.js";
import {dateForm, formActions, openInspectorForm, readinessForm, refreshInspector, textForm} from "./gantt-detail-forms.js";

function createBriefPane(ui, {task, root, readOnly, prose, onEditBrief}) {
  const {node, button} = ui;
  const brief = node("div", "gantt-pane gantt-brief");
  const briefHead = node("div", "gantt-pane-heading");
  const briefTitle = node("div", "gantt-section-title");
  briefTitle.append(node("h3", "", uiText("Коротко")));
  const attribution = task.brief?.text && byline(task.brief);
  if (attribution) briefTitle.append(node("span", "gantt-byline", attribution));
  briefHead.append(briefTitle);
  if (!readOnly) briefHead.append(button(uiText("Изменить"), "gantt-action", event => onEditBrief(event.currentTarget)));
  brief.append(briefHead);
  if (task.brief?.text) {
    brief.append(prose(task.brief.text, "gantt-summary-text"), evidence(ui, root, task.brief));
  } else brief.append(node("p", "empty-state gantt-empty", readOnly ? uiText("В снимке нет сводки этой строки.") : uiText("Краткая сводка пока не записана.")));
  return brief;
}

function createEventCard(ui, {item, root, readOnly, prose, onEditEvent}) {
  const {node, button} = ui;
  const article = node("article", "gantt-event");
  const meta = node("div", "gantt-event-head");
  const operation = /^(сводка|прогноз|готовность|заметка|старт|план|риск(?: снят)?|зависимость) · /i.exec(item.text);
  if (operation) meta.append(node("strong", "gantt-event-kind", operation[1]));
  const date = node(item.date ? "time" : "span", "gantt-event-date", dateText(item.date));
  if (item.date) date.dateTime = item.date;
  meta.append(date);
  const author = authorText(item);
  if (author) meta.append(node("span", "gantt-byline", author));
  if (!readOnly) meta.append(button(uiText("Исправить"), "gantt-action", event => onEditEvent(item, event.currentTarget)));
  article.append(meta, prose(item.text.slice(operation?.[0].length || 0), "gantt-event-text", !!operation), evidence(ui, root, item));
  return article;
}

function createHistoryPane(ui, {task, group, root, readOnly, journal, settings, markdownLink, prose, onAddEvent, onEditEvent}) {
  const {node, button, notice} = ui;
  const latest = node("div", "gantt-pane gantt-history");
  const latestHead = node("div", "gantt-pane-heading");
  latestHead.append(node("h3", "", uiText("История")));
  if (!readOnly) latestHead.append(button(uiText("Добавить"), "gantt-action", event => onAddEvent(event.currentTarget)));
  latest.append(latestHead);
  const events = node("div", "gantt-events");
  latest.append(events);
  const renderCard = item => createEventCard(ui, {item, root, readOnly, prose, onEditEvent});
  events.append(...task.latest.map(renderCard));
  let shown = task.latest.length;
  if (shown < task.latestTotal) {
    const output = node("div", "gantt-page-feedback");
    const more = button(uiText("Предыдущие события"), "gantt-action", async () => {
      more.disabled = true; output.replaceChildren();
      try {
        const page = await journal.events(shown);
        if (!more.isConnected) return;
        if (page.revision !== task.revision) throw Error(uiText("История изменилась. Нажмите «Обновить», чтобы перечитать строку."));
        const cards = page.items.map(renderCard);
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
  if (!task.latest.length) latest.append(node("p", "empty-state gantt-empty", group ? (readOnly ? uiText("В снимке нет событий этой строки.") : uiText("Событий по этой строке пока нет.")) : uiText("Здесь появятся события по задаче.")));
  if (group?.rows.length && !readOnly && journal.workEvents) {
    latest.append(workEvents(ui, {
      load: journal.workEvents,
      open: task.latestTotal === 0,
      selectMember: settings.selectMember,
      evidence: entry => evidence(ui, root, entry),
      markdownLink,
      authorText,
    }));
  }
  return latest;
}

function createPaneTabs(ui, {panel, task, group, facts, brief, latest, initialPane}) {
  const {node, button} = ui;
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
  selectPane(initialPane || "brief");
  return {sections, selectPane};
}

export function rowInspector(ui, settings) {
  const {node, button, link, api} = ui;
  const {task, row, root, deselect, group} = settings;
  const readOnly = !!task.readOnly;
  const milestone = row?.kind === "milestone";
  const journal = settings.journal || {
    current: () => api("plan/task?id=" + encodeURIComponent(task.id)),
    events: offset => api("plan/events?" + new URLSearchParams({id: task.id, offset})),
    edit: payload => api("plan/task/edit", payload),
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
  if (!readOnly && group?.kind !== "group") cardActions.append(link(uiText("Показать связи"), "#map?" + new URLSearchParams({id: task.id}), "text-link"));

  let editDate = null, editReadiness = null;
  let selectPane = () => {};
  const formCtx = {
    ui, task, group, journal, prose, settings, milestone,
    session: {dialog: null},
    selectPane: name => selectPane(name),
    getEditDate: () => editDate,
    getEditReadiness: () => editReadiness,
  };
  const openForm = formTitle => openInspectorForm(ui, formTitle);
  const actions = (form, label, trigger, initialFocus, size = "compact") => formActions(formCtx, form, label, trigger, initialFocus, size);
  const refresh = message => refreshInspector(formCtx, message);

  if (group) {
    appendGroupFacts(ui, facts, {group, readOnly, cardActions, settings});
  } else {
    ({editReadiness, editDate} = appendTaskFacts(ui, facts, {
      task, root, readOnly, milestone, cardActions, settings, prose,
      onEditReadiness: trigger => readinessForm(formCtx, trigger),
      onEditDates: () => dateForm(formCtx),
      onOpenScenario: trigger => {
        const form = openForm(uiText("Что изменится при переносе прогноза?"));
        scenarioForm(ui, {task, form, actions, trigger, markdownLink, refresh});
      },
    }));
  }
  appendParticipationScope(ui, facts, settings);

  const brief = createBriefPane(ui, {
    task, root, readOnly, prose,
    onEditBrief: trigger => textForm(formCtx, "brief", task.brief, trigger),
  });
  const latest = createHistoryPane(ui, {
    task, group, root, readOnly, journal, settings, markdownLink, prose,
    onAddEvent: trigger => textForm(formCtx, "latest", null, trigger),
    onEditEvent: (item, trigger) => textForm(formCtx, "latest", item, trigger),
  });
  let sections;
  ({sections, selectPane} = createPaneTabs(ui, {panel, task, group, facts, brief, latest, initialPane: settings.pane}));
  sectionHeader.append(sections);
  panel.append(identity, brief, latest);
  if (!group) panel.append(dependencySection(ui, {...settings, markdownLink, openForm, actions, refresh}));

  return {
    element: panel,
    dateForm: dragged => dateForm(formCtx, dragged),
    readinessForm: trigger => readinessForm(formCtx, trigger),
  };
}
