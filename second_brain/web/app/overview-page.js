import {uiText} from "../shared/i18n.js";
import {button, counted, labelled, link, node, notice, option, pageHead, recordURL, section} from "../shared/dom.js";
import {catalogSearchText} from "../gantt/project-activity.js";
import {mountDirectionStates} from "../overview/direction-states.js";
import {mountInboxActivity} from "../overview/inbox-activity.js";
import {renderOverviewAttention} from "../overview/overview-attention.js";
import {renderOverviewCommands} from "../overview/overview-commands.js";
import {renderOverviewFolders} from "../overview/overview-folders.js";

const typeNames = {direction: uiText("Направление"), project: uiText("Проект"), note: uiText("Заметка")};
const overviewTitle = uiText("Обзор хранилища");
const recordsTitle = uiText("Карточки");

export function newRecordURL(kind = "note", direction = "") {
  return "#new/" + kind + (direction ? "?" + new URLSearchParams({direction}) : "");
}

export function newLink(kind, direction) {
  return link(uiText("Создать карточку"), newRecordURL(kind, direction), "button button-primary");
}

function scopeName(byId, record) {
  if (!record.direction) return uiText("Без направления");
  return byId.get(record.direction)?.title || uiText("Направление не найдено");
}

function showCatalogWarnings(main, data) {
  for (const warning of data.warnings || []) main.append(notice(warning));
  if (data.warningTotal > (data.warnings?.length || 0)) {
    main.append(link(uiText("Все замечания к карточкам"), "#check"));
  }
}

function recordRow(byId, record) {
  const a = link("", recordURL(record.id), "list-row record-row");
  const label = node("div", "record-main");
  label.append(node("span", "row-title", record.title), node("span", "record-path", record.path));
  a.append(node("span", "type-icon type-" + record.type, typeNames[record.type]?.slice(0, 1) || "•"), label,
    node("span", "record-side", record.type === "direction" ? typeNames.direction : scopeName(byId, record)));
  return a;
}

export async function overviewPage(main, {data, directions, api, render}) {
  main.append(pageHead(data.name, overviewTitle, link(uiText("Проверить хранилище"), "#check", "button button-secondary"),
    button(uiText("Обновить обзор"), "button button-secondary", render), newLink()));
  showCatalogWarnings(main, data);
  const stats = node("nav", "work-stats");
  stats.setAttribute("aria-label", uiText("Состав хранилища"));
  for (const [type, caption] of [["direction", uiText("Направления")], ["project", uiText("Проекты")], ["note", uiText("Заметки")], ["person", uiText("Люди")]]) {
    const href = type === "person" ? "#people" : "#records?type=" + type;
    const count = type === "person" ? data.peopleCount : data.records.filter(r => r.type === type).length;
    const metric = link("", href, "work-stat");
    metric.append(node("span", "metric-name", caption), node("strong", "metric-count", count));
    stats.append(metric);
  }

  const layout = node("div", "overview-layout");
  const primary = node("div", "overview-primary");
  const arrivals = section(uiText("Последние входящие"), "work-panel inbox-activity");
  const states = node("details", "work-panel overview-states");
  const stateSummary = node("summary", "work-heading", uiText("Состояние направлений"));
  stateSummary.append(node("span", "overview-total", directions.length));
  states.append(stateSummary);
  states.addEventListener("toggle", () => {
    if (states.open && states.childElementCount === 1) {
      mountDirectionStates(states, {node, link, button, notice, api, recordURL, counted});
    }
  });
  const sidebar = node("div", "overview-sidebar");
  const commandsFold = node("details", "work-panel overview-commands-fold");
  commandsFold.append(node("summary", "", uiText("Запросы для чата")), renderOverviewCommands({node, button}, data.root));
  sidebar.append(renderOverviewAttention({node, link}, api), renderOverviewFolders({node, counted}, data.folders), commandsFold);
  primary.append(arrivals, states);
  layout.append(primary, sidebar);
  main.append(stats, layout);
  await mountInboxActivity(arrivals, {node, link, button, option, notice, api});
}

export function recordsPage(main, {data, byId, directions}, params) {
  const create = newLink();
  main.append(pageHead(data.name, recordsTitle, create));
  showCatalogWarnings(main, data);
  const sectionNode = node("section", "work-panel");
  const filters = node("div", "filter-row");
  const keyword = node("input");
  keyword.type = "search";
  keyword.placeholder = uiText("Фильтр по названию или другому имени");
  keyword.value = params.get("q") || "";
  const type = node("select"), area = node("select");
  type.append(option("", uiText("Все типы")), ...Object.entries(typeNames).map(([k, v]) => option(k, v)));
  type.value = params.get("type") || "";
  area.append(option("", uiText("Все направления")), option("none", uiText("Без направления")), ...directions.map(d => option(d.id, d.title)));
  area.value = params.get("direction") || "";
  filters.append(labelled(uiText("Фильтр списка карточек"), keyword), labelled(uiText("Тип"), type), labelled(uiText("Направление"), area));
  const list = node("div", "record-list");
  function filter() {
    create.href = newRecordURL(type.value || "note", type.value === "direction" || area.value === "none" ? "" : area.value);
    const term = catalogSearchText(keyword.value.trim());
    const matches = data.records.filter(r => (!type.value || r.type === type.value) &&
      (!area.value || (area.value === "none" ? !r.direction && r.type !== "direction" : r.direction === area.value || r.id === area.value)) &&
      [r.title, ...(r.aliases || [])].some(t => catalogSearchText(t).includes(term)));
    list.replaceChildren(...matches.map(r => recordRow(byId, r)));
    if (!matches.length) list.append(node("p", "empty-state", data.records.length ? uiText("По этому фильтру карточек не найдено.") : uiText("В хранилище пока нет карточек.")));
  }
  function applyFilters() {
    const query = new URLSearchParams();
    for (const [key, field] of [["type", type], ["direction", area], ["q", keyword]]) {
      if (field.value) query.set(key, field.value);
    }
    history.replaceState(history.state, "", "#records" + (query.size ? "?" + query : ""));
    filter();
  }
  [type, area].forEach(control => control.addEventListener("change", applyFilters));
  keyword.addEventListener("input", applyFilters);
  filter();
  sectionNode.append(filters, list);
  main.append(sectionNode);
}
