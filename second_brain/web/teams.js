import {uiText} from "./workspace-language.js";
import {randomRequestId} from "./shared/api.js";
import {renderConflictAction} from "./shared/conflict.js";
import {renderOrgBreadcrumbs, renderOrgChainPanel, renderOrgTree} from "./org-tree.js";
const teamURL = id => "#people?" + new URLSearchParams({team:id});
const personURL = id => "#person/" + encodeURIComponent(id);
const teamsURL = "#people?view=teams";
const pageSize = 20;

export function teamViews(ui) {
  const {node, link, button, labelled, notice, section, api, go, pageHead, counted} = ui;
  const reload = () => go(location.hash);
  const endpoint = (name, args) => name + "?" + new URLSearchParams(args);

  function identity(row, kind) {
    const identity = node("div", "team-identity");
    if (row.missing) {
      identity.append(node("strong", "", uiText("Карточка недоступна")), node("small", "record-path", row.id));
    } else {
      const dest = kind === "team" ? teamURL(row.id) : personURL(row.id);
      identity.append(link(row.name, dest, "text-link"));
      if (row.role) identity.append(node("span", "muted org-inline-role", " · " + row.role));
      identity.append(node("small", "record-path", row.path));
    }
    return identity;
  }

  function action(label, style, feedback, save) {
    const control = button(label, style, async () => {
      if (control.disabled) return;
      control.disabled = true;
      feedback.replaceChildren();
      const origin = location.hash;
      try {
        const destination = await save();
        if (destination !== false && control.isConnected && location.hash === origin) {
          go(typeof destination === "string" ? destination : origin);
        }
      } catch (error) {
        renderConflictAction(feedback, error, {
          reloadLabel: uiText("Перечитать страницу"),
          buttonClass: "intake-action",
          onReload: reload,
          noticeFn: notice,
          buttonFn: button
        });
      } finally {
        control.disabled = false;
      }
    });
    return control;
  }

  function namedForm(caption, label, submit, initial, save) {
    const details = node("details", "team-form");
    details.append(node("summary", "text-link", caption));
    const form = node("form", "people-search");
    const input = node("input");
    input.value = initial;
    input.required = true;
    const feedback = node("div", "editor-feedback");
    const control = action(submit, "button button-primary", feedback,
      () => form.reportValidity() ? save(input.value.trim()) : false);
    form.addEventListener("submit", e => { e.preventDefault(); control.click(); });
    form.append(labelled(label, input), control);
    details.append(form, feedback);
    return details;
  }

  function createForm(kind) {
    const team = kind === "team";
    const name = team ? uiText("Создать команду") : uiText("Создать карточку человека");
    let key, lastName;
    return namedForm(name, team ? uiText("Название команды") : uiText("Имя человека"), uiText("Создать"), "", async value => {
      if (value !== lastName) { key = randomRequestId(); lastName = value; }
      const card = await api((team ? "teams" : "people") + "/create", {name:value, requestId:key});
      return team ? teamURL(card.id) : personURL(card.id);
    });
  }

  // Searches and page turns share the same request counter so a late reply cannot replace newer choices.
  async function pages(host, {load, row, empty, searchLabel, first, itemsKey="items", directoryParams}) {
    const list = node("div", "team-list");
    list.setAttribute("aria-live", "polite");
    let sequence = 0, match = directoryParams?.get("match") || "";
    function selectPage(offset) {
      if (!directoryParams) return show(offset);
      const next = new URLSearchParams(directoryParams);
      if (match) next.set("match", match); else next.delete("match");
      if (offset) next.set("offset", offset); else next.delete("offset");
      go("#people" + (next.size ? "?" + next : ""));
    }
    if (searchLabel) {
      const form = node("form", "people-search");
      const input = node("input");
      input.type = "search";
      input.value = match;
      const find = node("button", "button button-secondary", uiText("Найти"));
      form.append(labelled(searchLabel, input), find);
      form.addEventListener("submit", event => {
        event.preventDefault(); match = input.value.trim(); selectPage(0);
      });
      host.append(form);
    }
    host.append(list);
    async function show(offset, cached) {
      const run = ++sequence;
      try {
        const page = cached || await load({limit:pageSize, offset, match});
        if (run !== sequence || !list.isConnected) return;
        const items = page[itemsKey];
        list.replaceChildren(...items.map(item => row(item, page)));
        if (page.warning) list.append(notice(page.warning));
        if (!items.length) list.append(node("p", "muted", match ? uiText("Совпадений не найдено.") : empty));
        if (offset || offset + items.length < page.total) {
          const nav = node("div", "work-tools intake-pager");
          if (offset) nav.append(button(uiText("Назад"), "intake-action", () => selectPage(Math.max(0,offset-pageSize))));
          if (offset + items.length < page.total) nav.append(button(uiText("Дальше"), "intake-action", () => selectPage(offset+items.length)));
          list.append(nav);
        }
      } catch (error) { if (run === sequence) list.replaceChildren(notice(error.message)); }
    }
    const offset = Number(directoryParams?.get("offset") || 0);
    await show(Number.isSafeInteger(offset) && offset >= 0 ? offset : 0, first);
  }

  function picker(searchFor, caption, choose) {
    const team = searchFor === "team";
    const details = node("details", "team-picker");
    details.append(node("summary", "text-link", caption));
    const host = node("div");
    details.append(host);
    details.addEventListener("toggle", () => {
      if (!details.open || host.childNodes.length) return;
      pages(host, {
        searchLabel: team ? uiText("Найти команду") : uiText("Найти человека"),
        load: args => api(endpoint(team ? "teams" : "people", args)),
        row: item => {
          const group = node("div", "team-item"), feedback = node("div", "editor-feedback");
          group.append(identity(item, searchFor), action(uiText("Выбрать"), "intake-action", feedback, () => choose(item)), feedback);
          return group;
        },
        empty: team ? uiText("Сначала создайте команду в разделе «Люди».") : uiText("Сначала создайте карточку человека в разделе «Люди».")
      });
    });
    return details;
  }

  function setContext(context, field, value) {
    return api("people/context", {revision:context.revision, [field]:value});
  }

  async function readContext() {
    try { return await api("people/context?limit=1"); }
    catch (error) { return {error:error.message}; }
  }

  function contextPanel(context) {
    const box = section(uiText("Я и моя команда"), "work-panel team-context");
    if (context.error) {
      box.append(notice(context.error), button(uiText("Перечитать профиль"), "intake-action", reload));
      return box;
    }
    if (context.orgPath?.length) {
      box.append(renderOrgBreadcrumbs(context.orgPath, ui));
    }
    if (context.manager && !context.manager.missing) {
      const mgrRow = node("p", "org-manager-line");
      mgrRow.append(node("span", "muted", uiText("Руководитель: ")), link(context.manager.name, personURL(context.manager.id), "text-link"));
      if (context.manager.role) mgrRow.append(node("span", "muted", " · " + context.manager.role));
      box.append(mgrRow);
    }
    const fields = node("div", "team-context-fields");
    for (const [field,title] of [["owner",uiText("Я")],["team",uiText("Моя команда")]]) {
      const group = node("div");
      const value = context[field], isTeam = field === "team";
      const kind = isTeam ? "team" : "person";
      group.append(node("h3", "", title), value ? identity(value, kind) : node("p", "muted", isTeam ? uiText("Команда не выбрана.") : uiText("Карточка не выбрана.")));
      if (isTeam && value && !value.missing) {
        group.append(node("small", "muted", counted(context.total, [uiText("участник"),uiText("участника"),uiText("участников")])));
      }
      const choices = node("div", "team-choices"), feedback = node("div", "editor-feedback");
      const caption = isTeam ? (value ? uiText("Сменить команду") : uiText("Выбрать команду")) : (value ? uiText("Сменить карточку") : uiText("Выбрать себя"));
      choices.append(picker(kind, caption, item => setContext(context, field, item.id)));
      if (value) choices.append(action(uiText("Снять выбор"), "intake-action", feedback, () => setContext(context, field, null)));
      group.append(choices, feedback);
      fields.append(group);
    }
    box.append(fields);
    return box;
  }

  function orgTreePanel(treeData) {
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

  function scopeBar(activeScope) {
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

  function directoryNav(active) {
    const nav = node("nav", "team-nav");
    nav.setAttribute("aria-label", uiText("Справочник"));
    for (const [title,href] of [[uiText("Люди"),"#people"],[uiText("Команды"),teamsURL]]) {
      const a = link(title, href, "text-link");
      if (title === active) a.setAttribute("aria-current","page");
      nav.append(a);
    }
    return nav;
  }

  async function directory(view, {params,vault,directions}, personRow) {
    const id = params.get("team");
    if (id) return teamCard(view, id, vault);
    const teams = params.get("view") === "teams";
    const direction = params.get("direction");
    const scope = params.get("scope") || "all";
    const area = directions.find(d => d.id === direction);
    view.append(pageHead(vault, area ? uiText("Люди · ") + area.title : uiText("Люди и оргструктура")));
    const [context, treeData] = await Promise.all([
      readContext(),
      api("org/tree?depth=5").catch(() => null),
    ]);
    if (!view.isConnected) return;
    view.append(contextPanel(context));
    if (treeData && treeData.totalUnits > 0) {
      view.append(orgTreePanel(treeData));
    }
    const box = node("section", "work-panel");
    box.append(directoryNav(teams ? uiText("Команды") : uiText("Люди")), createForm(teams ? "team" : "person"));
    if (!teams && !direction) {
      box.append(scopeBar(scope));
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
    await pages(box, {
      directoryParams:params,
      searchLabel:teams ? uiText("Название команды") : uiText("Имя, роль или подразделение"),
      load:args => api(endpoint(teams ? "teams" : "people", {...args, ...peopleFilter})),
      row: item => {
        if (!teams) return personRow(item,direction);
        const row = node("div", "team-item");
        row.append(identity(item,"team"), node("span", "record-side", counted(item.total,[uiText("участник"),uiText("участника"),uiText("участников")])));
        return row;
      },
      empty:teams ? uiText("Команд пока нет.") : uiText("Карточек людей пока нет.")
    });
  }

  function changeMember(id, person, present, revision) {
    return api("teams/member", {id,person,present,revision});
  }

  async function teamCard(view, id, vault) {
    const load = ({limit,offset}) => api(endpoint("team",{id,limit,offset}));
    const [team, context, chain] = await Promise.all([
      load({limit:pageSize,offset:0}),
      readContext(),
      api(endpoint("org/chain", {id})).catch(() => null),
    ]);
    if (!view.isConnected) return;
    const mine = context.team?.id === id;
    view.append(pageHead(vault + uiText(" · Команды"), team.name, link(uiText("Все команды"), teamsURL, "button button-secondary")));
    const settings = node("section", "work-panel team-settings");
    if (chain?.orgPath?.length > 1) {
      settings.append(renderOrgBreadcrumbs(chain.orgPath, ui));
    }
    settings.append(node("p","record-path",team.path));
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
    const info = node("div","work-tools"), feedback = node("div","editor-feedback");
    if (mine) info.append(node("strong", "", uiText("Моя команда")));
    if (context.error) info.append(notice(context.error));
    else info.append(action(mine ? uiText("Снять выбор моей команды") : uiText("Указать как мою команду"), "intake-action", feedback,
      () => setContext(context,"team",mine ? null : id)));
    settings.append(info,feedback,namedForm(uiText("Переименовать команду"),uiText("Название команды"),uiText("Сохранить название"),team.name,
      name => api("teams/rename",{id,name,revision:team.revision})));
    view.append(settings);
    const members = section(uiText("Участники"));
    members.append(picker("person",uiText("Добавить участника"),item => changeMember(id,item.id,true,team.revision)));
    view.append(members);
    await pages(members,{
      load, first:team, itemsKey:"members", empty:uiText("В команде пока нет участников."),
      row:(item,page) => {
        const row = node("div", "team-item"), feedback = node("div","editor-feedback");
        row.append(identity(item,"person"), action(uiText("Убрать из команды"), "intake-action", feedback,
          () => changeMember(id,item.id,false,page.revision)),feedback);
        return row;
      }
    });
  }

  async function personTeams(view, person) {
    const [context, chain] = await Promise.all([
      readContext(),
      api(endpoint("org/chain", {id: person.id})).catch(() => null),
    ]);
    if (!view.isConnected) return;
    const mine = context.owner?.id === person.id;
    const box = section(uiText("Оргструктура и команды"));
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
    const tools = node("div","team-choices"), feedback = node("div","editor-feedback");
    if (mine) tools.append(node("strong", "", uiText("Моя карточка")));
    if (context.error) tools.append(notice(context.error));
    else tools.append(action(mine ? uiText("Снять отметку «Я»") : uiText("Это я"), "intake-action", feedback,
      () => setContext(context,"owner",mine ? null : person.id)));
    tools.append(picker("team",uiText("Добавить в команду"),team => changeMember(team.id,person.id,true,team.revision)));
    box.append(tools,feedback);
    view.querySelector(".work-head").after(box);
    await pages(box,{
      load:({limit,offset}) => api(endpoint("person/teams",{id:person.id,limit,offset})),
      empty:uiText("Человек пока не входит в команды."),
      row:team => {
        const row = node("div", "team-item"), feedback = node("div","editor-feedback");
        row.append(identity(team,"team"),action(uiText("Убрать из команды"),"intake-action",feedback,
          () => changeMember(team.id,person.id,false,team.revision)),feedback);
        return row;
      }
    });
  }

  return {directory,personTeams};
}
