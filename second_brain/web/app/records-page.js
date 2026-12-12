import {catalogSearchText, uiText} from "../shared/i18n.js";
import {button, labelled, link, node, notice, option, pageHead, recordURL} from "../shared/dom.js";
import {renderPager} from "../shared/pager.js";
import {environmentsURL, isAnalysis, isEnvironment, newEnvironmentURL, userAliases} from "../shared/environment.js";
import {renderComparison} from "../environments/compare.js";

export const typeNames = {direction: uiText("Направление"), project: uiText("Проект"), note: uiText("Заметка")};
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

export function showCatalogWarnings(main, data) {
  for (const warning of data.warnings || []) main.append(notice(warning));
  if (data.warningTotal > (data.warnings?.length || 0)) {
    main.append(link(uiText("Все замечания к карточкам"), "#check"));
  }
}

function recordRow(byId, record) {
  const a = link("", recordURL(record.id), "list-row record-row");
  a.dataset.recordId = record.id;
  const label = node("div", "record-main");
  const role = isEnvironment(record) ? uiText("Окружение") : isAnalysis(record) ? uiText("Разбор") : "";
  const scope = record.type === "direction" ? typeNames.direction : scopeName(byId, record);
  label.append(node("span", "row-title", record.title),
    node("span", "catalog-scope", [role, scope].filter(Boolean).join(" · ")),
    node("span", "record-path", record.path));
  const caption = role || typeNames[record.type];
  const icon = node("span", "type-icon type-" + record.type, caption?.slice(0, 1) || "•");
  icon.title = caption;
  a.append(icon, label);
  return a;
}

function catalogFilters(directions, params) {
  const keyword = node("input");
  keyword.type = "search";
  keyword.placeholder = uiText("Фильтр по названию или другому имени");
  keyword.value = params.get("q") || "";
  const area = node("select");
  area.append(option("", uiText("Все направления")), option("none", uiText("Без направления")), ...directions.map(d => option(d.id, d.title)));
  area.value = params.get("direction") || "";
  if (params.get("direction") && !area.value) {
    area.append(option(params.get("direction"), uiText("Направление не найдено")));
    area.value = params.get("direction");
  }
  return {keyword, area};
}

function filterMatches(record, area, term) {
  if (area === "none" && (record.direction || record.type === "direction")) return false;
  if (area && area !== "none" && record.direction !== area && record.id !== area) return false;
  return [record.title, ...userAliases(record)].some(t => catalogSearchText(t).includes(term));
}

export function recordsPage(main, context, params) {
  if (params.get("view") === "compare") return renderComparison(main, context, params);
  if (params.get("view") === "environments") return environmentCatalog(main, context, params);
  const {data, byId, directions} = context;
  const create = newLink();
  const environments = link(uiText("Окружения"), environmentsURL(), "button button-secondary");
  const compare = link(uiText("Сравнить записи"), "#records?view=compare", "text-link");
  main.append(pageHead(data.name, recordsTitle, compare, environments, create));
  showCatalogWarnings(main, data);
  const sectionNode = node("section", "work-panel");
  const filters = node("div", "filter-row");
  const {keyword, area} = catalogFilters(directions, params);
  const type = node("select");
  type.append(option("", uiText("Все типы")), ...Object.entries(typeNames).map(([k, v]) => option(k, v)));
  type.value = params.get("type") || "";
  filters.append(labelled(uiText("Фильтр списка карточек"), keyword), labelled(uiText("Тип"), type), labelled(uiText("Направление"), area));
  const list = node("div", "record-list");
  const pageSize = 100;
  const controls = node("div");
  let page = Number(params.get("page")) || 1;
  function filter() {
    create.href = newRecordURL(type.value || "note", type.value === "direction" || area.value === "none" ? "" : area.value);
    environments.href = environmentsURL(area.value);
    const term = catalogSearchText(keyword.value.trim());
    const matches = data.records.filter(r => (!type.value || r.type === type.value) && filterMatches(r, area.value, term));
    const last = Math.max(1, Math.ceil(matches.length / pageSize));
    page = Number.isSafeInteger(page) ? Math.min(last, Math.max(1, page)) : 1;
    const offset = (page - 1) * pageSize;
    const rows = matches.slice(offset, offset + pageSize);
    list.replaceChildren(...rows.map(r => recordRow(byId, r)));
    if (!matches.length) list.append(node("p", "empty-state", data.records.length ? uiText("По этому фильтру карточек не найдено.") : uiText("В хранилище пока нет карточек.")));
    const turn = delta => {
      page += delta;
      filter();
      const first = list.querySelector("a");
      first?.focus({preventScroll: true});
      first?.scrollIntoView({block: "nearest"});
    };
    const pager = renderPager({offset, total: matches.length, shown: rows.length, hasNext: page < last,
      onPrev: () => turn(-1), onNext: () => turn(1)});
    controls.replaceChildren(...(pager ? [pager] : []));
    const query = new URLSearchParams();
    for (const [key, field] of [["type", type], ["direction", area], ["q", keyword]]) {
      if (field.value) query.set(key, field.value);
    }
    if (page > 1) query.set("page", String(page));
    const hash = "#records" + (query.size ? "?" + query : "");
    if (location.hash !== hash) history.replaceState(history.state, "", hash);
  }
  function applyFilters() {
    page = 1;
    filter();
  }
  [type, area].forEach(control => control.addEventListener("change", applyFilters));
  keyword.addEventListener("input", applyFilters);
  filter();
  sectionNode.append(filters, list, controls);
  main.append(sectionNode);
}

function environmentRows(matches, rows, byId, url, selected) {
  const identities = new Map();
  const identity = record => catalogSearchText(record.title) + "\n" + catalogSearchText(scopeName(byId, record));
  for (const record of matches) {
    const key = identity(record);
    identities.set(key, (identities.get(key) || 0) + 1);
  }
  return rows.map(record => {
    const row = link("", url + "&id=" + encodeURIComponent(record.id), "list-row record-row environment-row");
    row.dataset.recordId = record.id;
    if (record.id === selected) row.setAttribute("aria-current", "page");
    row.append(node("span", "row-title", record.title), node("span", "catalog-scope", scopeName(byId, record)));
    if (identities.get(identity(record)) > 1) row.append(node("span", "record-path", record.path || record.id));
    return row;
  });
}

function environmentIntro(hasEnvironments, hasMatches) {
  const panel = node("section", "work-panel environment-intro");
  panel.append(node("h1", "work-heading", hasMatches ? uiText("Выберите окружение") : uiText("Окружения")));
  const copy = !hasEnvironments ? uiText("Соберите источники для повторяющегося вопроса.")
    : hasMatches ? uiText("Сверьте название и направление в списке.") : uiText("По этому фильтру карточек не найдено.");
  panel.append(node("p", "muted", copy), link(uiText("Сравнить записи"), "#records?view=compare", "text-link"));
  return panel;
}

async function environmentCatalog(main, {data, byId, directions, openRecord}, params) {
  const environments = data.records.filter(isEnvironment);
  const {keyword, area} = catalogFilters(directions, params);
  keyword.placeholder = uiText("Имя или алиас");
  const layout = node("div", "environment-catalog");
  const sidebar = node("aside", "work-panel environment-picker");
  const detail = node("div", "environment-detail");
  const choose = link(uiText("Выбрать окружение"), "", "text-link environment-switch");
  const region = node("div", "environment-region");
  region.append(choose, detail);
  const all = link(uiText("Все карточки"), "#records", "text-link");
  const create = link(uiText("Создать окружение"), "", "button button-primary");
  const title = node("h2", "work-heading", uiText("Окружения"));
  const count = node("span", "environment-count");
  count.setAttribute("role", "status");
  title.append(count);
  const reset = button(uiText("Сбросить фильтры"), "text-link", () => {
    keyword.value = "";
    area.value = "";
    applyFilters();
    keyword.focus();
  });
  const list = node("div", "record-list");
  const controls = node("div");
  sidebar.append(all, title, labelled(uiText("Поиск"), keyword),
    labelled(uiText("Направление"), area), reset, list, controls, create,
    link(uiText("Подключения"), "#gateway", "text-link"));
  layout.append(sidebar, region);
  showCatalogWarnings(main, data);
  main.append(layout);

  const pageSize = 20;
  let page = Number(params.get("page")) || 1;
  let selected = params.get("id");
  function filter(initial = false) {
    const term = catalogSearchText(keyword.value.trim());
    const matches = environments.filter(record => filterMatches(record, area.value, term));
    const last = Math.max(1, Math.ceil(matches.length / pageSize));
    if (initial && selected) {
      const index = matches.findIndex(record => record.id === selected);
      if (index >= 0) page = Math.floor(index / pageSize) + 1;
    }
    page = Number.isSafeInteger(page) ? Math.min(last, Math.max(1, page)) : 1;
    const offset = (page - 1) * pageSize;
    const rows = matches.slice(offset, offset + pageSize);
    if (!rows.some(record => record.id === selected)) selected = null;
    const suffix = new URLSearchParams();
    if (keyword.value) suffix.set("q", keyword.value);
    if (page > 1) suffix.set("page", String(page));
    const url = environmentsURL(area.value) + (suffix.size ? "&" + suffix : "");
    const hash = url + (selected ? "&id=" + encodeURIComponent(selected) : "");
    if (location.hash !== hash) history.replaceState(history.state, "", hash);
    choose.href = url;
    create.href = newEnvironmentURL(directions.some(row => row.id === area.value) ? area.value : "");
    reset.hidden = !keyword.value && !area.value;
    count.textContent = String(matches.length);
    list.replaceChildren(...environmentRows(matches, rows, byId, url, selected));
    if (environments.length && !matches.length) list.append(node("p", "empty-state", uiText("Совпадений нет.")));
    layout.classList.toggle("has-selection", Boolean(selected));
    if (!selected) detail.replaceChildren(environmentIntro(environments.length, matches.length));
    function turn(delta) {
      page += delta;
      filter();
      const first = list.querySelector("a");
      first?.focus({preventScroll: true});
      first?.scrollIntoView?.({block: "nearest"});
    }
    const pager = renderPager({offset, total: matches.length, shown: rows.length, hasNext: page < last,
      onPrev: () => turn(-1), onNext: () => turn(1)});
    controls.replaceChildren(...(pager ? [pager] : []));
  }
  function applyFilters() {
    page = 1;
    filter();
  }
  keyword.addEventListener("input", applyFilters);
  area.addEventListener("change", applyFilters);
  filter(true);
  if (!selected) return;

  // A filter change can detach this host while the card request is still in flight.
  const host = node("div");
  host.append(node("p", "loading-state", uiText("Открываем карточку…")));
  detail.append(host);
  list.querySelector('[aria-current="page"]')?.scrollIntoView?.({block: "nearest"});
  try {
    await openRecord(host, selected);
  } catch (error) {
    if (host.isConnected) host.replaceChildren(notice(error.message), link(uiText("Открыть карточку"), recordURL(selected), "text-link"));
  }
}
