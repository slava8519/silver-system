import {uiText} from "../shared/i18n.js";
import {randomRequestId} from "../shared/api.js";
import {icon} from "../shared/icons.js";
import {renderOrgTree} from "./org-tree.js";
import {
  endpoint,
  personURL,
  readTeamContext,
  renderContextPanel,
  teamNamedForm,
  teamPages,
  teamsURL,
  teamURL
} from "./team-context.js";

function createEntityForm(ui, kind) {
  const team = kind === "team";
  const name = team ? uiText("Создать команду") : uiText("Создать карточку человека");
  let key, lastName;
  const form = teamNamedForm(ui, name, team ? uiText("Название команды") : uiText("Имя человека"), uiText("Создать"), "", async value => {
    if (value !== lastName) { key = randomRequestId(); lastName = value; }
    const card = await ui.api((team ? "teams" : "people") + "/create", {name: value, requestId: key});
    return team ? teamURL(card.id) : personURL(card.id);
  });
  form.classList.add("directory-create");
  const toggle = form.querySelector("summary");
  toggle.className = "button button-primary";
  toggle.prepend(icon("plus", 16));
  form.addEventListener("toggle", () => {
    if (form.open) form.querySelector("input").focus();
  });
  return form;
}

function orgTreePanel(ui) {
  const {node, labelled, api, button, notice} = ui;
  const box = node("details", "work-panel org-tree-panel");
  const heading = node("summary", "work-heading");
  const total = node("span", "directory-total");
  heading.append(icon("map"), uiText("Оргструктура"), total, icon("chevron-down", 16));
  const filterInput = node("input", "org-filter-input");
  filterInput.type = "search";
  filterInput.placeholder = uiText("Отдел, руководитель или его роль");
  const filter = labelled(uiText("Быстрый фильтр"), filterInput);
  filter.hidden = true;
  const host = node("div", "org-tree-host");
  box.append(heading, filter, host);
  // The full hierarchy can be much larger than one page of people.
  let loading = false, loaded = false;
  async function load() {
    if (!box.open || loading || loaded) return;
    loading = true;
    host.setAttribute("aria-busy", "true");
    host.replaceChildren(node("p", "loading-state", uiText("Загрузка…")));
    try {
      const data = await api("org/tree?depth=5");
      if (!box.isConnected) return;
      const render = () => host.replaceChildren(renderOrgTree(data, ui, {query: filterInput.value}));
      render();
      total.textContent = data.totalUnits;
      filter.hidden = !data.totalUnits;
      filterInput.addEventListener("input", render);
      loaded = true;
    } catch (error) {
      host.replaceChildren(notice(error.message), button(uiText("Повторить"), "intake-action", load));
    } finally {
      loading = false;
      host.removeAttribute("aria-busy");
    }
  }
  box.addEventListener("toggle", load);
  return box;
}

function scopeBar(ui, activeScope) {
  const {node, link} = ui;
  const bar = node("nav", "org-scope-bar");
  bar.setAttribute("aria-label", uiText("Фильтр справочника"));
  const tabs = [
    ["all", uiText("Весь справочник"), "#people"],
    ["mine", uiText("Моя команда"), "#people?scope=mine"],
    ["inactive", uiText("Архивные"), "#people?scope=inactive"],
  ];
  for (const [key, label, href] of tabs) {
    const a = link(label, href, "intake-action org-scope-tab");
    if (activeScope === key) a.setAttribute("aria-current", "page");
    bar.append(a);
  }
  return bar;
}

function directoryNav(ui, teams) {
  const {node, link} = ui;
  const nav = node("nav", "team-nav");
  nav.setAttribute("aria-label", uiText("Справочник"));
  for (const [title, href, glyph] of [[uiText("Люди"), "#people", "user"], [uiText("Команды"), teamsURL, "users"]]) {
    const a = link("", href, "directory-tab");
    a.append(icon(glyph, 16), title);
    if (href === (teams ? teamsURL : "#people")) a.setAttribute("aria-current", "page");
    nav.append(a);
  }
  return nav;
}

function teamRow({node, link, counted}, item) {
  const row = link("", teamURL(item.id), "list-row record-row directory-row");
  const badge = node("span", "directory-avatar");
  badge.append(icon("users"));
  const copy = node("div", "record-main");
  copy.append(node("strong", "row-title", item.name), node("span", "record-path", item.path));
  const count = counted(item.total, [uiText("участник"), uiText("участника"), uiText("участников")]);
  row.append(badge, copy, node("span", "record-side", count), icon("chevron-right", 16));
  return row;
}

export async function renderTeamsDirectory(ui, openTeamCard, view, {params, vault, directions}, personRow) {
  const {node, link, api, pageHead} = ui;
  const id = params.get("team");
  if (id) return openTeamCard(view, id, vault);
  const teams = params.get("view") === "teams";
  const direction = params.get("direction");
  const scope = params.get("scope") || "all";
  const area = directions.find(d => d.id === direction);
  view.append(pageHead(vault, area ? uiText("Люди · ") + area.title : uiText("Люди и оргструктура")));
  const context = await readTeamContext(ui);
  if (!view.isConnected) return;
  const layout = node("div", "directory-layout");
  const side = node("aside", "directory-aside");
  side.append(renderContextPanel(ui, context));
  const box = node("section", "directory-content");
  const controls = node("div", "directory-controls");
  controls.append(directoryNav(ui, teams), createEntityForm(ui, teams ? "team" : "person"));
  box.append(controls);
  if (!teams && !direction) {
    box.append(scopeBar(ui, scope));
  }
  if (area) box.append(link(uiText("Все люди"), "#people", "text-link"));
  layout.append(box, side, orgTreePanel(ui));
  view.append(layout);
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
        box.append(node("p", "empty-state", uiText("Команда не выбрана.")));
        return;
      }
    }
  }
  await teamPages(ui, box, {
    directoryParams: params,
    searchLabel: teams ? uiText("Название команды") : uiText("Имя, роль или подразделение"),
    load: args => api(endpoint(teams ? "teams" : "people", {...args, ...peopleFilter})),
    row: item => teams ? teamRow(ui, item) : personRow(item, direction),
    empty: teams ? uiText("Команд пока нет.") : uiText("Карточек людей пока нет.")
  });
}
