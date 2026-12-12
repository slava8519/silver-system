import {catalogSearchText, uiText} from "../shared/i18n.js";
import {labelled, link, node, notice, option, pageHead, recordURL} from "../shared/dom.js";
import {renderPager} from "../shared/pager.js";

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
  const label = node("div", "record-main");
  label.append(node("span", "row-title", record.title), node("span", "record-path", record.path));
  a.append(node("span", "type-icon type-" + record.type, typeNames[record.type]?.slice(0, 1) || "•"), label,
    node("span", "record-side", record.type === "direction" ? typeNames.direction : scopeName(byId, record)));
  return a;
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
  const pageSize = 100;
  const controls = node("div");
  let page = Number(params.get("page")) || 1;
  function filter() {
    create.href = newRecordURL(type.value || "note", type.value === "direction" || area.value === "none" ? "" : area.value);
    const term = catalogSearchText(keyword.value.trim());
    const matches = data.records.filter(r => (!type.value || r.type === type.value) &&
      (!area.value || (area.value === "none" ? !r.direction && r.type !== "direction" : r.direction === area.value || r.id === area.value)) &&
      [r.title, ...(r.aliases || [])].some(t => catalogSearchText(t).includes(term)));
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
