import {uiText} from "../shared/i18n.js";
import {projectUpdateSections} from "../overview/project-updates.js";
import {eventCard, workEvents} from "./gantt-work-events.js";
import {dependencySection, scenarioForm} from "./gantt-dependencies.js";
import {authorText, byline, inspectorText} from "./gantt-detail-text.js";
import {appendGroupFacts, appendParticipationScope, appendTaskFacts, cardLinks, evidence} from "./gantt-detail-facts.js";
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

function createHistoryPane(ui, {task, group, root, readOnly, journal, settings, markdownLink, onAddEvent, onEditEvent}) {
  const {node, button, notice} = ui;
  const latest = node("div", "gantt-pane gantt-history");
  const latestHead = node("div", "gantt-pane-heading");
  latestHead.append(node("h3", "", uiText("История")));
  if (!readOnly) latestHead.append(button(uiText("Добавить"), "gantt-action", event => onAddEvent(event.currentTarget)));
  latest.append(latestHead);
  const events = node("div", "gantt-events");
  latest.append(events);
  const display = {markdownLink, authorText, evidence: entry => evidence(ui, root, entry)};
  const renderCard = item => eventCard(ui, item, {
    ...display, path: task.textPath || task.path, onEditEvent: readOnly ? null : onEditEvent,
  });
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
      ...display,
    }));
  }
  return latest;
}

function mountInspector(ui, {panel, task, label, tabLabel, openCard, deselect, facts, brief, latest, initialPane}) {
  const {node, button} = ui;
  const identity = node("div", "gantt-pane gantt-identity");
  const sectionHeader = node("div", "gantt-inspector-head");
  const heading = node("div", "gantt-pane-heading");
  const actions = node("div", "gantt-pane-actions");
  if (openCard) {
    const action = uiText("Открыть карточку в Obsidian ↗");
    const chip = openCard("Obsidian ↗", task.path);
    chip.className = "gantt-obsidian-chip";
    chip.title = action + " · " + task.path;
    chip.setAttribute("aria-label", action + " · " + task.title);
    actions.append(chip);
  }
  const close = button("×", "gantt-close", deselect);
  close.setAttribute("aria-label", uiText("Снять выделение"));
  actions.append(close);
  heading.append(node("span", "gantt-kind", label), actions);
  const title = node("h2", "", task.title);
  title.title = task.title;
  title.tabIndex = -1;
  const sections = node("div", "gantt-inspector-switch");
  sections.setAttribute("role", "group");
  sections.setAttribute("aria-label", uiText("Раздел выбранной работы"));
  const mobilePanes = [["work", tabLabel, facts], ["brief", uiText("Коротко"), brief], ["history", uiText("История"), latest]];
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
  sectionHeader.append(heading, title, sections);
  identity.append(sectionHeader, facts);
  panel.append(identity, brief, latest);
  return selectPane;
}

export function projectInspector(ui, {project, facts, root, deselect, afterSave, pane}) {
  const label = project.type === "direction" ? uiText("Направление") : uiText("Проект");
  const panel = ui.node("section", "gantt-inspector gantt-project-inspector project-updates");
  panel.setAttribute("aria-label", label);
  const {warnings, brief, desk, history} = projectUpdateSections(ui, project, afterSave, {compact: true});
  brief.classList.add("gantt-pane", "gantt-brief");
  history.classList.add("gantt-pane", "gantt-history");
  brief.prepend(...warnings);
  if (desk) facts.append(desk);
  mountInspector(ui, {
    panel, task: project, label, tabLabel: label, facts, brief, latest: history, initialPane: pane, deselect,
    openCard: root && project.path ? cardLinks(ui, root) : null,
  });
  return panel;
}

export function rowInspector(ui, settings) {
  const {node, link, api} = ui;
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
  const markdownLink = cardLinks(ui, root);
  const hasCard = task.path && task.stored !== false;
  const facts = node("div", "gantt-identity-body");
  const scope = [row?.directionTitle, row?.projectTitle].filter(Boolean).join(" / ");
  if (scope) facts.append(node("p", "gantt-context", scope));
  const prose = (text, style) => inspectorText(ui, style, text, task.textPath || task.path, markdownLink);
  const cardActions = node("div", "work-tools");
  if (hasCard && readOnly) cardActions.append(markdownLink(uiText("Открыть снимок в Obsidian ↗"), task.path));
  if (!readOnly && group?.kind !== "group") cardActions.append(link(uiText("Показать связи"), "#map?" + new URLSearchParams({id: task.id}), "text-link"));

  let editDate = null, editReadiness = null;
  const formCtx = {
    ui, task, group, journal, prose, settings, milestone,
    session: {dialog: null},
    selectPane: name => selectPane(name),
    getEditDate: () => editDate,
    getEditReadiness: () => editReadiness,
  };
  const openForm = formTitle => openInspectorForm(ui, formTitle);
  const actions = formActions.bind(null, formCtx);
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
    task, group, root, readOnly, journal, settings, markdownLink,
    onAddEvent: trigger => textForm(formCtx, "latest", null, trigger),
    onEditEvent: (item, trigger) => textForm(formCtx, "latest", item, trigger),
  });
  const kind = group?.kind === "key_result" ? uiText("Ключевой результат")
    : group?.label || (milestone ? uiText("Веха") : uiText("Задача"));
  const selectPane = mountInspector(ui, {
    panel, task, label: readOnly ? kind + uiText(" · снимок плана") : kind,
    tabLabel: group?.label || uiText("Работа"), openCard: hasCard && !readOnly ? markdownLink : null,
    deselect, facts, brief, latest, initialPane: settings.pane,
  });
  if (!group) panel.append(dependencySection(ui, {...settings, markdownLink, openForm, actions, refresh}));

  return {
    element: panel,
    dateForm: dragged => dateForm(formCtx, dragged),
    readinessForm: trigger => readinessForm(formCtx, trigger),
  };
}
