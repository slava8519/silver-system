import {quickEntry} from "./quick-entry.js";
import {uiText} from "../shared/i18n.js";
import {node, button, link, counted, recordURL} from "../shared/dom.js";
import {icon} from "../shared/icons.js";
import {projectStatusGroup, formatProjectStatus, projectStatusSortRank} from "../shared/project-status.js";
import {renderOverviewCommands} from "./overview-commands.js";
import {renderOverviewFolders} from "./overview-folders.js";
import {mountTargetContextSkills} from "../personalization/context-card.js";

const drafts = new WeakMap();

export function overviewComposer(main, root, api, onSaved, binding) {
  const previous = drafts.get(main);
  if (!previous || previous.root !== root || previous.binding !== binding) {
    drafts.set(main, {root, binding, text: "", saving: false});
  }
  return quickEntry(api, drafts.get(main), onSaved);
}

export function firstSteps() {
  const panel = node("section", "work-panel first-steps");
  panel.append(node("h2", "work-heading", uiText("С чего начать")));
  const steps = [
    ["direction", "#new/direction", uiText("Создать направление"), uiText("Область жизни, которой вы занимаетесь постоянно. Например, работа или увлечения.")],
    ["project", "#new/project", uiText("Создать проект"), uiText("Дело с конкретным результатом. Например, переезд в новый дом.")],
    ["note", "#new/note", uiText("Создать заметку"), uiText("Запишите идею, решение или список. Направление можно выбрать позже.")]
  ];
  for (const [type, href, title, hint] of steps) {
    const row = link("", href, "project-shortcut");
    const mark = node("span", "metric-icon");
    mark.append(icon(type));
    const copy = node("span");
    copy.append(node("strong", "", title), node("small", "", hint));
    row.append(mark, copy, icon("chevron-right", 16));
    panel.append(row);
  }
  return panel;
}

export function projectShortcuts(data, directions) {
  const groupOf = r => r.statusGroup || projectStatusGroup(r.status);
  const projects = data.records.filter(r => r.type === "project")
    .filter(r => !["done","cancelled"].includes(groupOf(r)))
    .sort((a,b) => projectStatusSortRank(groupOf(a)) - projectStatusSortRank(groupOf(b)));
  const panel = node("section", "work-panel overview-projects");
  const title = node("h2", "work-heading", uiText("Проекты"));
  title.prepend(icon("folder", 20));
  const all = link(uiText("Все проекты"), "#activity?view=projects", "overview-open");
  all.append(icon("arrow-right", 15));
  const head = node("div", "project-shortcut-head");
  head.append(title, all);
  panel.append(head);
  const areas = new Map(directions.map(d => [d.id, d.title]));
  for (const project of projects.slice(0, 4)) {
    const row = link("", recordURL(project.id), "project-shortcut");
    const text = node("span");
    text.append(node("strong", "", project.title));
    const details = [project.direction && areas.get(project.direction), formatProjectStatus(project.status)].filter(Boolean);
    if (details.length) text.append(node("small", "", details.join(" · ")));
    row.append(text, icon("chevron-right", 16));
    panel.append(row);
  }
  if (!projects.length) {
    panel.append(link(uiText("Создать проект"), "#new/project", "button button-secondary"));
  }
  return panel;
}

export function overviewTools(data, api = null, binding = null) {
  const commands = node("details", "work-panel overview-commands-fold");
  const analysis = node("div", "work-tools");
  analysis.append(link(uiText("Окружения"), "#environments", "text-link"),
    link(uiText("Сравнить записи"), "#records?view=compare", "text-link"));
  const title = node("summary", "work-heading", uiText("Запросы для чата"));
  title.prepend(icon("message-square"));
  commands.append(title, analysis, renderOverviewCommands({node, button}, data.root));
  const folders = renderOverviewFolders({node, counted}, data.folders);
  folders.open = false;
  folders.firstElementChild.prepend(icon("database"));
  const tools = node("div", "overview-tools");
  tools.append(commands, folders);
  if (api) {
    const skillsBox = node("div", "overview-context-skills");
    tools.append(skillsBox);
    const boundApi = binding ? (endpoint, payload) => api(endpoint, payload, binding) : api;
    mountTargetContextSkills(skillsBox, {
      api: boundApi,
      target: {kind: "vault"},
      targetTitle: data?.name || uiText("Всё хранилище"),
      root: data?.root || "",
      vaultName: data?.name || "",
      compact: true,
    });
  }
  return tools;
}
