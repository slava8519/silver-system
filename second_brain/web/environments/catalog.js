import {catalogSearchText, uiText} from "../shared/i18n.js";
import {button, labelled, link, node, notice, pageHead, recordURL} from "../shared/dom.js";
import {renderPager} from "../shared/pager.js";
import {environmentNav, environmentsURL, isEnvironment, newEnvironmentURL, userAliases} from "../shared/environment.js";
import {icon} from "../shared/icons.js";
export {renderComparison} from "./compare.js";

function environmentRows(matches, rows, byId, href, selected, scopeName) {
  const identities = new Map();
  const identity = record => catalogSearchText(record.title) + "\n" + catalogSearchText(scopeName(byId, record));
  for (const record of matches) {
    const key = identity(record);
    identities.set(key, (identities.get(key) || 0) + 1);
  }
  return rows.map(record => {
    const row = link("", href(record.id), "environment-row");
    row.dataset.recordId = record.id;
    if (record.id === selected) row.setAttribute("aria-current", "page");
    const mark = node("span", "environment-symbol");
    mark.append(icon("environments", 20));
    const area = node("span", "catalog-scope", scopeName(byId, record));
    const aliases = userAliases(record);
    row.append(mark, node("span", "row-title", record.title), area);
    if (aliases.length) row.append(node("span", "environment-aliases", aliases.join(" · ")));
    if (identities.get(identity(record)) > 1) row.append(node("span", "record-path", record.path || record.id));
    row.append(icon("arrow-right", 17));
    return row;
  });
}

function environmentIntro(create, compare) {
  const panel = node("section", "work-panel environment-intro");
  const actions = node("div", "work-tools");
  actions.append(create, compare);
  panel.append(icon("environments", 32), node("h2", "work-heading", uiText("Окружений пока нет")),
    node("p", "", uiText("Соберите в окружении документы и проекты, к которым часто возвращаетесь. Например, для проверки заказа добавьте описание сервиса и журналы ошибок.")),
    node("p", "muted", uiText("Для начала достаточно заметок хранилища. Настройки внешних источников находятся на вкладке «Подключения».")), actions);
  return panel;
}

export async function renderEnvironmentCatalog(main, {data, byId, directions, openRecord}, params, sharedFilters) {
  const {catalogFilters, filterMatches, scopeName, showCatalogWarnings} = sharedFilters;
  const environments = data.records.filter(isEnvironment);
  const {keyword, area} = catalogFilters(directions, params);
  const create = link(uiText("Создать окружение"), "", "button button-primary");
  create.prepend(icon("plus", 17));
  const compare = link(uiText("Сравнить записи"), "#records?view=compare", "button button-secondary");
  const title = uiText("Окружения");
  main.append(pageHead(data.name, title, ...(environments.length ? [compare, create] : [])), environmentNav("environments"));
  showCatalogWarnings(main, data);
  const direction = () => directions.some(row => row.id === area.value) ? area.value : "";
  if (!environments.length) {
    create.href = newEnvironmentURL(direction());
    main.append(environmentIntro(create, compare));
    const hash = environmentsURL(direction());
    if (location.hash !== hash) history.replaceState(history.state, "", hash);
    return;
  }
  keyword.placeholder = uiText("Имя или алиас");
  const layout = node("div", "environment-catalog");
  const sidebar = node("section", "environment-picker");
  const detail = node("div", "environment-detail");
  const choose = link(uiText("Выбрать окружение"), "", "text-link environment-switch");
  const region = node("div", "environment-region");
  region.append(choose, detail);
  const filters = node("div", "environment-filters");
  const search = labelled(uiText("Поиск"), keyword, "work-field environment-search");
  search.append(icon("search", 17));
  filters.append(search, labelled(uiText("Направление"), area));
  const status = node("div", "work-tools");
  const count = node("span", "muted");
  count.setAttribute("role", "status");
  const reset = button(uiText("Сбросить фильтры"), "text-link", () => {
    keyword.value = "";
    area.value = "";
    applyFilters();
    keyword.focus();
  });
  const list = node("div", "record-list");
  const controls = node("div");
  status.append(count, reset);
  sidebar.append(filters, status, list, controls);
  layout.append(sidebar, region);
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
    const href = id => environmentsURL(area.value, {q:keyword.value, page:page > 1 ? page : null, id});
    const hash = href(selected);
    if (location.hash !== hash) history.replaceState(history.state, "", hash);
    choose.href = href();
    create.href = newEnvironmentURL(direction());
    reset.hidden = !keyword.value && !area.value;
    count.textContent = matches.length ? uiText("Найдено · ") + matches.length : uiText("Совпадений нет.");
    list.replaceChildren(...environmentRows(matches, rows, byId, href, selected, scopeName));
    layout.classList.toggle("has-selection", Boolean(selected));
    if (!selected) detail.replaceChildren();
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
