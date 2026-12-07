import {uiText} from "../shared/i18n.js";
import {randomRequestId} from "../shared/api.js";
import {renderOrgTree} from "./org-tree.js";
import {
  endpoint,
  personURL,
  readTeamContext,
  renderContextPanel,
  teamIdentity,
  teamNamedForm,
  teamPages,
  teamsURL,
  teamURL
} from "./team-context.js";

function createEntityForm(ui, kind) {
  const team = kind === "team";
  const name = team ? uiText("Создать команду") : uiText("Создать карточку человека");
  let key, lastName;
  return teamNamedForm(ui, name, team ? uiText("Название команды") : uiText("Имя человека"), uiText("Создать"), "", async value => {
    if (value !== lastName) { key = randomRequestId(); lastName = value; }
    const card = await ui.api((team ? "teams" : "people") + "/create", {name: value, requestId: key});
    return team ? teamURL(card.id) : personURL(card.id);
  });
}

function orgTreePanel(ui, treeData) {
  const {node, section, labelled} = ui;
  const box = section(uiText("Оргструктура"), "work-panel org-tree-panel");
  const filterInput = node("input", "org-filter-input");
  filterInput.type = "search";
  filterInput.placeholder = uiText("Фильтр по отделу, ФИО или роли");
  const host = node("div", "org-tree-host");
  const render = () => host.replaceChildren(renderOrgTree(treeData, ui, {query: filterInput.value}));
  filterInput.addEventListener("input", render);
  box.append(labelled(uiText("Быстрый фильтр"), filterInput), host);
  render();
  return box;
}

function scopeBar(ui, activeScope) {
  const {node, link} = ui;
  const bar = node("nav", "org-scope-bar");
  bar.setAttribute("aria-label", uiText("Фильтр справочника"));
  const tabs = [
    ["mine", uiText("Моя команда"), "#people?scope=mine"],
    ["all", uiText("Весь справочник"), "#people"],
    ["inactive", uiText("Архивные"), "#people?scope=inactive"],
  ];
  for (const [key, label, href] of tabs) {
    const a = link(label, href, "intake-action org-scope-tab");
    if (activeScope === key) a.setAttribute("aria-current", "page");
    bar.append(a);
  }
  return bar;
}

function directoryNav(ui, active) {
  const {node, link} = ui;
  const nav = node("nav", "team-nav");
  nav.setAttribute("aria-label", uiText("Справочник"));
  for (const [title, href] of [[uiText("Люди"), "#people"], [uiText("Команды"), teamsURL]]) {
    const a = link(title, href, "text-link");
    if (title === active) a.setAttribute("aria-current", "page");
    nav.append(a);
  }
  return nav;
}

export async function renderTeamsDirectory(ui, openTeamCard, view, {params, vault, directions}, personRow) {
  const {node, link, api, pageHead, counted} = ui;
  const id = params.get("team");
  if (id) return openTeamCard(view, id, vault);
  const teams = params.get("view") === "teams";
  const direction = params.get("direction");
  const scope = params.get("scope") || "all";
  const area = directions.find(d => d.id === direction);
  view.append(pageHead(vault, area ? uiText("Люди · ") + area.title : uiText("Люди и оргструктура")));
  const [context, treeData] = await Promise.all([
    readTeamContext(ui),
    api("org/tree?depth=5").catch(() => null),
  ]);
  if (!view.isConnected) return;
  view.append(renderContextPanel(ui, context));
  if (treeData && treeData.totalUnits > 0) {
    view.append(orgTreePanel(ui, treeData));
  }
  const box = node("section", "work-panel");
  box.append(directoryNav(ui, teams ? uiText("Команды") : uiText("Люди")), createEntityForm(ui, teams ? "team" : "person"));
  if (!teams && !direction) {
    box.append(scopeBar(ui, scope));
  }
  if (area) box.append(link(uiText("Все люди"), "#people", "text-link"));
  view.append(box);
  const peopleFilter = {};
  if (!teams) {
    if (direction) peopleFilter.direction = direction;
    if (scope === "inactive") {
      peopleFilter.status = "inactive";
    } else if (scope === "mine") {
      if (context.team && !context.team.missing) {
        peopleFilter.teamId = context.team.id;
        peopleFilter.subtree = "1";
      } else {
        peopleFilter.placement = "root";
      }
    }
  }
  await teamPages(ui, box, {
    directoryParams: params,
    searchLabel: teams ? uiText("Название команды") : uiText("Имя, роль или подразделение"),
    load: args => api(endpoint(teams ? "teams" : "people", {...args, ...peopleFilter})),
    row: item => {
      if (!teams) return personRow(item, direction);
      const row = node("div", "list-row team-item");
      row.append(teamIdentity(ui, item, "team"), node("span", "record-side", counted(item.total, [uiText("участник"), uiText("участника"), uiText("участников")])));
      return row;
    },
    empty: teams ? uiText("Команд пока нет.") : uiText("Карточек людей пока нет.")
  });
}
