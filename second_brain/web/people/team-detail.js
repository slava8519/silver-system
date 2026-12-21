import {uiText} from "../shared/i18n.js";
import {renderOrgBreadcrumbs, renderOrgChainPanel} from "./org-tree.js";
import {mountTargetContextSkills} from "../personalization/context-card.js";
import {
  endpoint,
  pageSize,
  personURL,
  readTeamContext,
  setTeamContext,
  teamAction,
  teamIdentity,
  teamNamedForm,
  teamPages,
  teamPicker,
  teamsURL
} from "./team-context.js";

function changeMember(ui, id, person, present, revision) {
  return ui.api("teams/member", {id, person, present, revision});
}

export async function renderTeamCard(ui, view, id, vault) {
  const {node, link, notice, section, api, pageHead} = ui;
  const load = ({limit, offset}) => api(endpoint("team", {id, limit, offset}));
  const [team, context, chain] = await Promise.all([
    load({limit: pageSize, offset: 0}),
    readTeamContext(ui),
    api(endpoint("org/chain", {id})).catch(() => null),
  ]);
  if (!view.isConnected) return;
  const mine = context.team?.id === id;
  view.append(pageHead(vault + uiText(" · Команды"), team.name, link(uiText("Все команды"), teamsURL, "button button-secondary")));
  const layout = node("div", "profile-layout");
  const settings = section(uiText("О команде"), "work-panel team-settings");
  if (chain?.orgPath?.length > 1) {
    settings.append(renderOrgBreadcrumbs(chain.orgPath, ui));
  }
  settings.append(node("p", "record-path", team.path));
  if (team.summary) settings.append(node("p", "", team.summary));
  if (team.leads?.length) {
    const leadLine = node("p", "org-manager-line");
    leadLine.append(node("span", "muted", uiText("Руководитель: ")));
    team.leads.forEach((lead, idx) => {
      if (idx > 0) leadLine.append(", ");
      leadLine.append(lead.missing ? node("span", "muted", lead.id) : link(lead.name, personURL(lead.id), "text-link"));
    });
    settings.append(leadLine);
  }
  const info = node("div", "team-choices"), feedback = node("div", "editor-feedback");
  if (mine) info.append(node("strong", "profile-selected", uiText("Моя команда")));
  if (context.error) info.append(notice(context.error));
  else info.append(teamAction(ui, mine ? uiText("Снять выбор моей команды") : uiText("Указать как мою команду"), "intake-action", feedback,
    () => setTeamContext(ui, context, "team", mine ? null : id)));
  settings.append(info, feedback, teamNamedForm(ui, uiText("Переименовать команду"), uiText("Название команды"), uiText("Сохранить название"), team.name,
    name => api("teams/rename", {id, name, revision: team.revision})));
  const members = section(uiText("Участники"));
  members.querySelector(".work-heading").append(node("span", "directory-total", team.total));
  members.append(teamPicker(ui, "person", uiText("Добавить участника"), item => changeMember(ui, id, item.id, true, team.revision)));
  layout.append(members, settings);
  view.append(layout);
  await teamPages(ui, members, {
    load, first: team, itemsKey: "members", empty: uiText("В команде пока нет участников."),
    row: (item, page) => {
      const row = node("div", "list-row team-item"), rowFeedback = node("div", "editor-feedback");
      row.append(teamIdentity(ui, item, "person"), teamAction(ui, uiText("Убрать из команды"), "intake-action", rowFeedback,
        () => changeMember(ui, id, item.id, false, page.revision)), rowFeedback);
      return row;
    }
  });
  const skillsHost = node("div");
  view.append(skillsHost);
  await mountTargetContextSkills(skillsHost, {
    api,
    target: {kind: "team", id},
    targetTitle: team.name || id,
    vaultName: vault || "",
  });
}

export async function renderPersonTeams(ui, view, person) {
  const {node, link, notice, section, api} = ui;
  const [context, chain] = await Promise.all([
    readTeamContext(ui),
    api(endpoint("org/chain", {id: person.id})).catch(() => null),
  ]);
  if (!view.isConnected) return;
  const mine = context.owner?.id === person.id;
  const box = section(uiText("Оргструктура и команды"), "work-panel person-teams");
  if (person.role || person.focus) {
    const meta = node("p", "org-profile-meta");
    if (person.role) meta.append(node("strong", "", person.role));
    if (person.role && person.focus) meta.append(" · ");
    if (person.focus) meta.append(node("span", "muted", person.focus));
    box.append(meta);
  }
  if (chain?.orgPath?.length) {
    box.append(renderOrgBreadcrumbs(chain.orgPath, ui));
  }
  if (chain?.manager && !chain.manager.missing) {
    const mgrLine = node("p", "org-manager-line");
    mgrLine.append(node("span", "muted", uiText("Руководитель: ")), link(chain.manager.name, personURL(chain.manager.id), "text-link"));
    if (chain.manager.role) mgrLine.append(node("span", "muted", " · " + chain.manager.role));
    box.append(mgrLine);
  }
  if (chain) {
    const chainWrap = node("details", "org-chain-toggle");
    chainWrap.append(node("summary", "text-link", uiText("Цепочка подчинения")), renderOrgChainPanel(chain, ui));
    box.append(chainWrap);
  }
  const tools = node("div", "team-choices"), feedback = node("div", "editor-feedback");
  if (mine) tools.append(node("strong", "profile-selected", uiText("Моя карточка")));
  if (context.error) tools.append(notice(context.error));
  else tools.append(teamAction(ui, mine ? uiText("Снять отметку «Я»") : uiText("Это я"), "intake-action", feedback,
    () => setTeamContext(ui, context, "owner", mine ? null : person.id)));
  tools.append(teamPicker(ui, "team", uiText("Добавить в команду"), team => changeMember(ui, team.id, person.id, true, team.revision)));
  box.append(tools, feedback);
  view.append(box);
  await teamPages(ui, box, {
    load: ({limit, offset}) => api(endpoint("person/teams", {id: person.id, limit, offset})),
    empty: uiText("Человек пока не входит в команды."),
    row: team => {
      const row = node("div", "list-row team-item"), rowFeedback = node("div", "editor-feedback");
      row.append(teamIdentity(ui, team, "team"), teamAction(ui, uiText("Убрать из команды"), "intake-action", rowFeedback,
        () => changeMember(ui, team.id, person.id, false, team.revision)), rowFeedback);
      return row;
    }
  });
}
