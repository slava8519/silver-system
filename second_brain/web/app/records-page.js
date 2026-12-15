import {icon} from "../shared/icons.js";
import {readStorage, writeStorage} from "../shared/storage.js";
import {catalogSearchText, uiText} from "../shared/i18n.js";
import {button, labelled, link, node, notice, option, pageHead, recordURL} from "../shared/dom.js";
import {renderPager} from "../shared/pager.js";
import {isAnalysis, isEnvironment, userAliases} from "../shared/environment.js";
import {renderEnvironmentCatalog} from "../environments/catalog.js";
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

const displayKey = "second-brain:catalog-view";

function repeatedTitles(records) {
  const seen = new Set();
  const duplicates = new Set();
  for (const record of records) {
    const key = catalogSearchText(record.title);
    if (seen.has(key)) duplicates.add(key);
    seen.add(key);
  }
  return duplicates;
}

function recordRow(byId, record, duplicates) {
  const row = link("", recordURL(record.id), "list-row record-row");
  row.dataset.recordId = record.id;
  row.title = record.path;
  const label = node("div", "record-main");
  const caption = isEnvironment(record) ? uiText("Окружение") : isAnalysis(record) ? uiText("Разбор") : typeNames[record.type];
  const mark = node("span", "type-icon type-" + record.type);
  mark.append(icon(isEnvironment(record) ? "environments" : isAnalysis(record) ? "layers" : record.type));
  const path = node("span", "record-path", record.path);
  if (duplicates.has(catalogSearchText(record.title))) path.classList.add("disambiguate");
  label.append(node("span", "row-title", record.title), path);
  const scope = node("span", "catalog-scope", record.type === "direction" ? "" : scopeName(byId, record));
  const meta = node("span", "catalog-meta");
  meta.append(node("span", "catalog-type", caption), scope);
  row.append(mark, label, meta, icon("chevron-right", 16));
  return row;
}

function catalogDisplay(section, reset) {
  const bar = node("div", "catalog-display");
  const count = node("span", "catalog-count");
  count.setAttribute("role", "status");
  const clear = button(uiText("Сбросить фильтры"), "text-link", reset);
  const views = node("div", "catalog-views");
  views.setAttribute("role", "group");
  views.setAttribute("aria-label", uiText("Вид каталога"));
  function activate(key) {
    section.dataset.layout = key === "grid" ? "grid" : "list";
    for (const item of views.children) item.setAttribute("aria-pressed", String(item.dataset.view === section.dataset.layout));
  }
  for (const [key, caption, image] of [["list", uiText("Списком"), "list"], ["grid", uiText("Плиткой"), "overview"]]) {
    const item = button("", "icon-action", () => {
      activate(key);
      writeStorage(displayKey, key);
    });
    item.title = caption;
    item.setAttribute("aria-label", caption);
    item.dataset.view = key;
    item.append(icon(image, 16));
    views.append(item);
  }
  const pathsLabel = uiText("Пути к файлам");
  const paths = button(pathsLabel, "catalog-paths", () => {
    const show = paths.getAttribute("aria-pressed") !== "true";
    togglePaths(show);
    history.replaceState({...history.state, catalogPaths: show}, "");
  });
  function togglePaths(show) {
    paths.setAttribute("aria-pressed", String(show));
    section.classList.toggle("show-paths", show);
  }
  paths.title = pathsLabel;
  paths.setAttribute("aria-label", pathsLabel);
  togglePaths(history.state?.catalogPaths === true);
  paths.prepend(icon("folder", 15));
  bar.append(count, clear, paths, views);
  activate(readStorage(displayKey));
  return {bar, count, clear};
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
  const {data, byId, directions} = context;
  const create = newLink();
  create.prepend(icon("plus", 16));
  const compare = link(uiText("Сравнить записи"), "#records?view=compare", "button button-secondary");
  compare.prepend(icon("layers", 16));
  main.append(pageHead(data.name, recordsTitle, compare, create));
  showCatalogWarnings(main, data);
  const sectionNode = node("section", "catalog");
  const filters = node("div", "filter-row");
  const {keyword, area} = catalogFilters(directions, params);
  const type = node("select");
  type.append(option("", uiText("Все типы")), ...Object.entries(typeNames).map(([k, v]) => option(k, v)));
  type.value = params.get("type") || "";
  filters.append(labelled(uiText("Фильтр списка карточек"), keyword), labelled(uiText("Тип"), type), labelled(uiText("Направление"), area));
  filters.firstElementChild.append(icon("search"));
  const list = node("div", "record-list");
  const duplicates = repeatedTitles(data.records);
  const {bar, count, clear} = catalogDisplay(sectionNode, () => {
    type.value = area.value = keyword.value = "";
    applyFilters();
    keyword.focus();
  });
  const tools = node("div", "catalog-tools");
  tools.append(filters, bar);
  const pageSize = 100;
  const controls = node("div");
  let page = Number(params.get("page")) || 1;
  function filter() {
    create.href = newRecordURL(type.value || "note", type.value === "direction" || area.value === "none" ? "" : area.value);
    const term = catalogSearchText(keyword.value.trim());
    const matches = data.records.filter(r => (!type.value || r.type === type.value) && filterMatches(r, area.value, term));
    const last = Math.max(1, Math.ceil(matches.length / pageSize));
    page = Number.isSafeInteger(page) ? Math.min(last, Math.max(1, page)) : 1;
    const offset = (page - 1) * pageSize;
    const rows = matches.slice(offset, offset + pageSize);
    count.textContent = uiText("Найдено · ") + matches.length;
    clear.hidden = !keyword.value && !type.value && !area.value;
    list.replaceChildren(...rows.map(r => recordRow(byId, r, duplicates)));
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
  sectionNode.append(tools, list, controls);
  main.append(sectionNode);
}

export function environmentCatalog(main, context, params) {
  return renderEnvironmentCatalog(main, context, params, {catalogFilters, filterMatches, scopeName, showCatalogWarnings});
}
