import {uiText} from "../shared/i18n.js";
import {projectUpdateSections} from "../overview/project-updates.js";
import {eventCard, workEvents} from "./gantt-work-events.js";
import {dependencySection, scenarioForm} from "./gantt-dependencies.js";
import {authorText, byline, inspectorText, okrTitle, progressCaption} from "./gantt-detail-text.js";
import {appendGroupFacts, appendParticipationScope, appendTaskFacts, cardLinks, evidence} from "./gantt-detail-facts.js";
import {dateForm, appendGroupOutcome, formActions, openInspectorForm, readinessForm, refreshInspector, textForm} from "./gantt-detail-forms.js";
import {appendMembers, memberStatus} from "./gantt-members.js";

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

function mountInspector(ui, {panel, task, label, tabLabel, openCard, deselect, facts, brief, latest, initialPane, okr = null}) {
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
    (okr?.cardActions || actions).append(chip);
  }
  const close = button("×", "gantt-close", deselect);
  close.setAttribute("aria-label", uiText("Снять выделение"));
  actions.append(close);
  const title = node("h2", "", okr?.title || task.title);
  title.title = task.title;
  title.tabIndex = -1;
  if (okr) {
    const caption = node("div", "gantt-initiative-caption");
    caption.append(title, okr.status);
    heading.append(caption, actions);
    panel.classList.add("gantt-initiative-panel");
    panel.setAttribute("aria-label", title.textContent);
  } else heading.append(node("span", "gantt-kind", label), actions);
  const sections = node("div", "gantt-inspector-switch");
  sections.setAttribute("role", "group");
  sections.setAttribute("aria-label", uiText("Раздел выбранной работы"));
  const panes = [["work", tabLabel, facts], ["brief", uiText("Коротко"), brief], ["history", uiText("История"), latest]];
  function selectPane(name) {
    panel.setAttribute("data-pane", name);
    for (const control of sections.children) control.setAttribute("aria-pressed", String(control.value === name));
    if (sections.offsetWidth) panel.closest(".gantt-detail-place")?.scrollTo(0, 0);
  }
  for (const [name, label, pane] of panes) {
    pane.id = "gantt-" + task.id + "-" + name;
    const control = button(label, "gantt-inspector-tab", () => selectPane(name));
    control.value = name;
    control.setAttribute("aria-controls", pane.id);
    sections.append(control);
  }
  selectPane(initialPane || (okr ? "work" : "brief"));
  sectionHeader.append(heading);
  if (!okr) sectionHeader.append(title);
  sectionHeader.append(sections);
  identity.append(sectionHeader, facts);
  panel.append(identity, brief, latest);
  return selectPane;
}

function okrWorkPane(ui, work, facts, dependencies) {
  const body = ui.node("div", "gantt-identity-body");
  body.append(work);
  facts.className = "gantt-initiative-facts";
  const more = ui.node("details", "gantt-initiative-more");
  more.append(ui.node("summary", "", uiText("Даты, связи и редактирование")), facts);
  if (dependencies) more.append(dependencies);
  (work.querySelector(".work-tools") || work).append(more);
  return body;
}

export function projectInspector(ui, {project, facts, root, deselect, afterSave, pane, mountContextSkills = null, api = null, vault = ""}) {
  const label = project.type === "direction" ? uiText("Направление") : uiText("Проект");
  const panel = ui.node("section", "gantt-inspector gantt-project-inspector project-updates");
  panel.setAttribute("aria-label", label);
  const {warnings, brief, desk, history} = projectUpdateSections(ui, project, afterSave, {compact: true});
  brief.classList.add("gantt-pane", "gantt-brief");
  history.classList.add("gantt-pane", "gantt-history");
  brief.prepend(...warnings);
  if (desk) facts.append(desk);
  if (mountContextSkills && project?.id && (api || ui.api)) {
    const skillsBox = ui.node("div");
    facts.append(skillsBox);
    mountContextSkills(skillsBox, {
      api: api || ui.api,
      target: {kind: project.type === "direction" ? "direction" : "project", id: project.id},
      targetTitle: project.title || project.id,
      directionId: project.direction || "",
      directionTitle: project.directionTitle || "",
      root: root || "",
      vaultName: vault || project.vaultName || "",
      compact: true,
    });
  }
  mountInspector(ui, {
    panel, task: project, label, tabLabel: label, facts, brief, latest: history, initialPane: pane, deselect,
    openCard: root && project.path ? cardLinks(ui, root) : null,
  });
  return panel;
}

function appendInspectorContextSkills(ui, facts, settings, hasCard) {
  const {task, row, group, root, mountContextSkills} = settings;
  if (group?.kind === "group" && task.stored === false) {
    facts.append(ui.node("p", "ctx-virtual-hint",
      uiText("Связанные навыки: карточка группы создаётся при первом сохранении сводки, события или зависимости в плане.")));
    return;
  }
  const api = settings.planApi || ui.api;
  if (!mountContextSkills || !api) return;
  let target = null;
  if (!group && task?.id) target = {kind: "task", id: task.id};
  else if (group?.kind === "objective" && group.id) target = {kind: "objective", id: group.id};
  else if (group?.kind === "key_result" && group.id) target = {kind: "key_result", id: group.id};
  else if (group?.kind === "group" && hasCard && (task?.cardId || task?.id)) target = {kind: "gantt_group", id: task.cardId || task.id};
  if (!target) return;
  const skillsBox = ui.node("div");
  facts.append(skillsBox);
  mountContextSkills(skillsBox, {
    api,
    target,
    targetTitle: task.title || group?.title || target.id,
    directionId: row?.direction || task?.direction || group?.direction || "",
    directionTitle: row?.directionTitle || task?.directionTitle || group?.directionTitle || "",
    root: root || "",
    vaultName: settings.vault || "",
    compact: true,
  });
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

  const groupWork = ["objective", "key_result"].includes(group?.kind) ? node("div", "gantt-group-work") : null;
  if (group) {
    const controls = appendGroupFacts(ui, facts, {group, readOnly, cardActions, settings, work: groupWork});
    appendGroupOutcome(ui, facts, controls, group, settings, readOnly);
    if (group.kind === "key_result" && !readOnly && settings.addInitiative) {
      controls.append(ui.button(uiText("Добавить инициативу"), "gantt-action gantt-add-initiative",
        event => settings.addInitiative(event.currentTarget, group.id)));
    }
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
  appendInspectorContextSkills(ui, facts, settings, hasCard);

  const brief = createBriefPane(ui, {
    task, root, readOnly, prose,
    onEditBrief: trigger => textForm(formCtx, "brief", task.brief, trigger),
  });
  const latest = createHistoryPane(ui, {
    task, group, root, readOnly, journal, settings, markdownLink,
    onAddEvent: trigger => textForm(formCtx, "latest", null, trigger),
    onEditEvent: (item, trigger) => textForm(formCtx, "latest", item, trigger),
  });
  const initiative = !group && appendMembers(ui, settings, {
    facts, brief, openForm, actions, refresh,
    display: {markdownLink, authorText, evidence: entry => evidence(ui, root, entry)},
  });
  const work = initiative ? facts.querySelector(".gantt-initiative-members") : groupWork;
  const kind = group?.label || (milestone ? uiText("Веха") : uiText("Задача"));
  const snapshot = readOnly ? uiText(" · снимок плана") : "";
  const dependencies = !group && dependencySection(ui, {...settings, markdownLink, openForm, actions, refresh});
  const draftShowMode = Boolean(settings.draftShowMode ?? settings.plan?.draftShowMode);
  const selectPane = mountInspector(ui, {
    panel, task, label: kind + snapshot,
    tabLabel: group && !work ? group.label : uiText("Работа"), openCard: hasCard && !readOnly ? markdownLink : null,
    deselect, facts: work ? okrWorkPane(ui, work, facts, dependencies) : facts,
    okr: work && {
      title: okrTitle(group, task.title) + snapshot, cardActions,
      status: initiative ? memberStatus(ui, task, true)
        : node("span", "gantt-member-status", progressCaption(group.progress?.value, group.progress?.hasEstimates, draftShowMode)),
    },
    brief, latest, initialPane: settings.pane,
  });
  const back = facts.querySelector(".gantt-member-back");
  if (back) panel.querySelector(".gantt-inspector-head").append(back);
  if (dependencies && !initiative) panel.append(dependencies);

  return {
    element: panel,
    dateForm: dragged => dateForm(formCtx, dragged),
    readinessForm: trigger => readinessForm(formCtx, trigger),
  };
}
