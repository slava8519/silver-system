import {uiText} from "../shared/i18n.js";
import {renderConflictAction} from "../shared/conflict.js";
import {renderPager} from "../shared/pager.js";
import {renderOrgBreadcrumbs} from "./org-tree.js";
import {icon} from "../shared/icons.js";

export const teamURL = id => "#people?" + new URLSearchParams({team: id});
export const personURL = id => "#person/" + encodeURIComponent(id);
export const teamsURL = "#people?view=teams";
export const pageSize = 20;
export const endpoint = (name, args) => name + "?" + new URLSearchParams(args);

export function teamIdentity(ui, row, kind) {
  const {node, link} = ui;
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

export function teamAction(ui, label, style, feedback, save) {
  const {button, notice, go} = ui;
  const reload = () => go(location.hash);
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

export function teamNamedForm(ui, caption, label, submit, initial, save) {
  const {node, labelled} = ui;
  const details = node("details", "team-form");
  details.append(node("summary", "text-link", caption));
  const form = node("form", "people-search");
  const input = node("input");
  input.value = initial;
  input.required = true;
  const feedback = node("div", "editor-feedback");
  const control = teamAction(ui, submit, "button button-primary", feedback,
    () => form.reportValidity() ? save(input.value.trim()) : false);
  form.addEventListener("submit", e => { e.preventDefault(); control.click(); });
  form.append(labelled(label, input), control);
  details.append(form, feedback);
  return details;
}

// Searches and page turns share the same request counter so a late reply cannot replace newer choices.
export async function teamPages(ui, host, {
  load, row, empty, searchLabel = "", first = null, itemsKey = "items", directoryParams = null
}) {
  const {node, button, notice, go} = ui;
  const list = node("div", "team-list");
  list.setAttribute("aria-live", "polite");
  let sequence = 0, match = directoryParams?.get("match") || "";
  function selectPage(offset) {
    if (!directoryParams) return show(offset);
    const next = new URLSearchParams(directoryParams);
    if (match) next.set("match", match); else next.delete("match");
    if (offset) next.set("offset", String(offset)); else next.delete("offset");
    go("#people" + (next.size ? "?" + next : ""));
  }
  if (searchLabel) {
    const form = node("form", "people-search");
    form.setAttribute("role", "search");
    const input = node("input");
    input.type = "search";
    input.value = match;
    const find = node("button", "button button-secondary", uiText("Найти"));
    input.placeholder = searchLabel;
    input.setAttribute("aria-label", searchLabel);
    const label = node("label", "directory-search");
    label.append(icon("search", 16), input);
    form.append(label, find);
    if (match) {
      form.append(button(uiText("Сбросить"), "intake-action", () => {
        input.value = match = "";
        selectPage(0);
      }));
    }
    form.addEventListener("submit", event => {
      event.preventDefault(); match = input.value.trim(); selectPage(0);
    });
    host.append(form);
  }
  host.append(list);
  async function show(offset, cached) {
    const run = ++sequence;
    try {
      const page = cached || await load({limit: pageSize, offset, match});
      if (run !== sequence || !list.isConnected) return;
      const items = page[itemsKey];
      list.replaceChildren(...items.map(item => row(item, page)));
      if (page.warning) list.append(notice(page.warning));
      if (!items.length) list.append(node("p", "empty-state", match ? uiText("Совпадений не найдено.") : empty));
      const pager = renderPager({
        offset,
        limit: pageSize,
        total: page.total,
        shown: items.length,
        hasPrev: offset > 0,
        hasNext: offset + items.length < page.total,
        navClass: "pager intake-pager",
        buttonClass: "intake-action",
        onPrev: () => selectPage(Math.max(0, offset - pageSize)),
        onNext: () => selectPage(offset + items.length),
        nodeFn: node,
        buttonFn: button
      });
      if (pager) list.append(pager);
    } catch (error) { if (run === sequence) list.replaceChildren(notice(error.message)); }
  }
  const offset = Number(directoryParams?.get("offset") || 0);
  await show(Number.isSafeInteger(offset) && offset >= 0 ? offset : 0, first);
}

export function teamPicker(ui, searchFor, caption, choose) {
  const {node} = ui;
  const team = searchFor === "team";
  const details = node("details", "team-picker");
  const toggle = node("summary", "text-link");
  toggle.append(icon("chevron-right", 14), caption);
  details.append(toggle);
  const host = node("div");
  details.append(host);
  details.addEventListener("toggle", () => {
    if (!details.open || host.childNodes.length) return;
    teamPages(ui, host, {
      searchLabel: team ? uiText("Найти команду") : uiText("Найти человека"),
      load: args => ui.api(endpoint(team ? "teams" : "people", args)),
      row: item => {
        const group = node("div", "list-row team-item"), feedback = node("div", "editor-feedback");
        group.append(teamIdentity(ui, item, searchFor), teamAction(ui, uiText("Выбрать"), "intake-action", feedback, () => choose(item)), feedback);
        return group;
      },
      empty: team ? uiText("Сначала создайте команду в разделе «Люди».") : uiText("Сначала создайте карточку человека в разделе «Люди».")
    });
  });
  return details;
}

export function setTeamContext(ui, context, field, value) {
  return ui.api("people/context", {revision: context.revision, [field]: value});
}

export async function readTeamContext(ui) {
  try { return await ui.api("people/context?limit=1"); }
  catch (error) { return {error: error.message}; }
}

export function renderManagerLine(ui, manager) {
  if (!manager || manager.missing) return null;
  const {node, link} = ui;
  const line = node("p", "org-manager-line");
  line.append(node("span", "muted", uiText("Руководитель: ")), link(manager.name, personURL(manager.id), "text-link"));
  if (manager.role) line.append(node("span", "muted", " · " + manager.role));
  return line;
}

export function renderContextPanel(ui, context) {
  const {node, button, notice, section, counted, go} = ui;
  const box = section(uiText("Я и моя команда"), "work-panel team-context");
  if (context.error) {
    box.append(notice(context.error), button(uiText("Перечитать профиль"), "intake-action", () => go(location.hash)));
    return box;
  }
  if (context.orgPath?.length && (context.orgPath.length > 1 || context.orgPath[0].id !== context.team?.id)) {
    box.append(renderOrgBreadcrumbs(context.orgPath, ui));
  }
  const mgrRow = renderManagerLine(ui, context.manager);
  if (mgrRow) box.append(mgrRow);
  const fields = node("div", "team-context-fields");
  for (const [field, title] of [["owner", uiText("Я")], ["team", uiText("Моя команда")]]) {
    const group = node("div");
    const value = context[field], isTeam = field === "team";
    const kind = isTeam ? "team" : "person";
    const heading = node("h3");
    heading.append(icon(isTeam ? "users" : "user", 16), title);
    group.append(heading, value ? teamIdentity(ui, value, kind) : node("p", "muted", isTeam ? uiText("Команда не выбрана.") : uiText("Карточка не выбрана.")));
    if (isTeam && value && !value.missing) {
      group.append(node("small", "muted", counted(context.total, [uiText("участник"), uiText("участника"), uiText("участников")])));
    }
    const choices = node("div", "team-choices"), feedback = node("div", "editor-feedback");
    const caption = isTeam ? (value ? uiText("Сменить команду") : uiText("Выбрать команду")) : (value ? uiText("Сменить карточку") : uiText("Выбрать себя"));
    choices.append(teamPicker(ui, kind, caption, item => setTeamContext(ui, context, field, item.id)));
    if (value) choices.append(teamAction(ui, uiText("Снять выбор"), "intake-action", feedback, () => setTeamContext(ui, context, field, null)));
    group.append(choices, feedback);
    fields.append(group);
  }
  box.append(fields);
  return box;
}
