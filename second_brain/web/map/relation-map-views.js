import {icon} from "../shared/icons.js";
import {uiText} from "../shared/i18n.js";
import {renderPager} from "../shared/pager.js";
import {
  cardType,
  countForms,
  createSourceDetails,
  MAP_PAGE_SIZE,
  mapURL,
  relationCaption,
  relationCardURL,
  relationNumber,
  showMapProblem
} from "./relation-map-source.js";

export function searchField(ui, caption, value, global = false) {
  const {node} = ui;
  const label = node("label", global ? "rm-search rm-global" : "rm-search rm-filter");
  const field = node("input");
  field.type = "search";
  field.autocomplete = "off";
  field.placeholder = global ? uiText("Карточка, связь или основание на карте…") : uiText("Поиск в этой группе");
  field.setAttribute("aria-label", caption);
  field.value = value || "";
  label.append(field);
  return {label, field};
}

export function setMapOffset(next, offset) {
  if (offset > 0) next.set("offset", String(offset));
  else next.delete("offset");
  return next;
}

export function readMapOffset(state) {
  const value = Number(state.get("offset"));
  return Number.isSafeInteger(value) && value >= 0 ? value : 0;
}

export function renderMapNav(ui, content, state, parent) {
  const {node, link} = ui;
  if (!parent && !state.size) return;
  const bar = node("nav", "rm-nav");
  bar.setAttribute("aria-label", uiText("Навигация по карте"));
  if (/^#map(?:\?|$)/.test(history.state?.mapParent || "")) {
    const back = link(uiText("← Назад"), history.state.mapParent, "back-link");
    back.dataset.back = "true";
    bar.append(back);
  }
  if (parent) bar.append(link(uiText("Все направления"), "#map", "back-link"));
  if (bar.childElementCount) content.append(bar);
}

export function cardAnnotation(card) {
  const aliases = new Set([card.matchedAlias, ...(card.aliases || [])].filter(Boolean));
  const values = [cardType(card), ...aliases];
  if (card.type === "plan" && card.status === "closed") values.push(uiText("Закрыт"));
  if (card.type === "plan" && card.status === "unavailable") values.push(uiText("Состав недоступен"));
  if (card.missing) values.push(uiText("Карточка недоступна"));
  return values.filter(Boolean).join(" · ");
}

function marker(node, type) {
  const box = node("span", "rm-marker");
  const kind = {task:"check", plan:"calendar", note:"note", direction:"direction", project:"folder", root:"database"}[type] || "file";
  box.dataset.type = type;
  box.append(icon(kind, 18));
  return box;
}

function tree(node, content, heading) {
  const graph = node("div", "rm-tree");
  const branches = node("div", "rm-branches");
  graph.append(heading, branches);
  content.append(graph);
  return branches;
}

export function renderMapRow(ui, card, caption, evidence = false, showPath = false, onDraw) {
  const {node, link} = ui;
  const li = node("li", "list-row rm-row");
  const item = card.missing ? node("span", "rm-item rm-missing") : link("", mapURL({id: card.id}), "rm-item");
  item.append(marker(node, card.type), node("strong", "", card.title || card.id));
  if (caption) item.append(node("small", "rm-caption", caption));
  if (showPath) item.append(node("small", "record-path", card.path));
  li.append(item);
  if (evidence && card.source) li.append(createSourceDetails(ui, card.source, onDraw));
  else if (!card.missing) {
    const arrow = node("span", "rm-next", "›");
    arrow.setAttribute("aria-hidden", "true");
    li.append(arrow);
  }
  return li;
}

export function renderRelatedRow(ui, card, onDraw) {
  const relation = relationCaption(card.relation);
  const caption = [relation !== cardType(card) && relation, cardAnnotation(card)].filter(Boolean).join(" · ");
  return renderMapRow(ui, card, caption, Boolean(card.relation), false, onDraw);
}

export function renderMapPage(ui, parent, result, make, change, emptyText) {
  const {node, button} = ui;
  parent.replaceChildren();
  const {items, total, offset, limit} = result;
  if (items.length) {
    const list = node("ul", "rm-list");
    list.append(...items.map(make));
    parent.append(list);
  } else parent.append(node("p", "empty-state", total ? uiText("На этой странице больше нет карточек.") : emptyText));
  if (offset === 0 && total <= limit) return;
  const last = Math.max(0, Math.floor((total - 1) / limit) * limit);
  const pager = renderPager({
    offset,
    limit,
    total,
    shown: items.length,
    hasPrev: offset > 0,
    hasNext: offset + items.length < total,
    prevLabel: uiText("← Предыдущие"),
    nextLabel: uiText("Следующие →"),
    navClass: "pager rm-pager",
    buttonClass: "rm-action",
    rangeClass: "pager-range",
    rangeText: items.length ? relationNumber.format(offset + 1) + "–" + relationNumber.format(offset + items.length) + uiText(" из ") + relationNumber.format(total) : "",
    onPrev: () => change(Math.min(last, Math.max(0, offset - limit))),
    onNext: () => change(offset + limit),
    nodeFn: node,
    buttonFn: button
  });
  if (pager) parent.append(pager);
}

export function mountGroupList(ctx, holder, key, id, total, initial) {
  const {ui, getState, save, apiPage, showWarnings, draw} = ctx;
  const {node} = ui;
  const entries = node("div", "rm-entries");
  const filter = searchField(ui, uiText("Поиск в группе «") + holder.getAttribute("aria-label") + uiText("»"), getState().get("filter"));
  let version = 0;
  let delay;
  if (total > MAP_PAGE_SIZE || getState().has("filter")) holder.append(filter.label);
  holder.append(entries);
  const active = token => token === version && entries.isConnected && !holder.hidden && getState().get("group") === key;
  function display(result) {
    renderMapPage(ui, entries, result, card => renderRelatedRow(ui, card, draw), value => {
      save(setMapOffset(new URLSearchParams(getState()), value));
      load();
    }, filter.field.value ? uiText("Совпадений в группе нет.") : uiText("В группе пока нет карточек."));
  }
  async function load() {
    const token = ++version;
    entries.setAttribute("aria-busy", "true");
    const fields = {group: key, query: filter.field.value.trim(), offset: readMapOffset(getState())};
    if (id) fields.id = id;
    try {
      const result = await apiPage("group", fields);
      if (!active(token)) return;
      showWarnings(result);
      display(result);
    } catch (error) {
      if (active(token)) showMapProblem(ui, entries, error, load);
    } finally {
      if (active(token)) entries.removeAttribute("aria-busy");
    }
  }
  filter.field.addEventListener("input", () => {
    ++version;
    clearTimeout(delay);
    const next = setMapOffset(new URLSearchParams(getState()), 0);
    if (filter.field.value) next.set("filter", filter.field.value);
    else next.delete("filter");
    save(next);
    delay = setTimeout(() => { if (entries.isConnected && !holder.hidden) load(); }, 200);
  });
  if (initial) display(initial);
  else load();
}

export function renderFocusPage(ctx, result) {
  const {ui, content, getState, save, draw} = ctx;
  const {node, link, button} = ui;
  const card = result.focus;
  const heading = node("header", "rm-focus");
  const text = node("div");
  text.append(node("small", "rm-kind", cardAnnotation(card)), node("h2", "work-heading", card.title));
  const href = relationCardURL(card, result.root);
  const markdown = href.startsWith("obsidian:");
  const open = link(markdown ? uiText("Открыть карточку в Obsidian ↗") : uiText("Открыть карточку"), href, "text-link rm-open");
  heading.append(marker(node, card.type), text, open);
  const branches = tree(node, content, heading);
  if (!result.groups.length && card.status !== "unavailable") content.append(node("p", "muted",
    result.warningTotal ? uiText("В прочитанных записях прямых связей этой карточки не найдено.")
      : uiText("У этой карточки пока нет прямых связей на карте.")));
  const large = new Map();
  for (const group of result.groups) {
    const small = group.total <= 3;
    const box = node("section", "rm-group");
    const trigger = button("", "rm-toggle", toggle);
    const title = node("h3");
    trigger.append(node("span", "", relationCaption(group.label)), node("span", "rm-total", relationNumber.format(group.total)));
    title.append(trigger);
    const body = node("div", "rm-children");
    body.id = "rm-group-" + group.key;
    body.setAttribute("aria-label", relationCaption(group.label));
    trigger.setAttribute("aria-controls", body.id);
    box.append(title, body);
    branches.append(box);
    function expand(isOpen) {
      trigger.setAttribute("aria-expanded", String(isOpen));
      body.hidden = !isOpen;
      body.replaceChildren();
      if (!isOpen) return;
      if (small) {
        const list = node("ul", "rm-list");
        list.append(...group.items.map(item => renderRelatedRow(ui, item, draw)));
        body.append(list);
      } else mountGroupList(ctx, body, group.key, card.id, group.total);
    }
    function toggle() {
      const isOpen = body.hidden;
      const next = new URLSearchParams(getState());
      if (small) {
        const hidden = new Set(next.getAll("hide"));
        if (isOpen) hidden.delete(group.key);
        else hidden.add(group.key);
        next.delete("hide");
        hidden.forEach(key => next.append("hide", key));
      } else {
        for (const [key, close] of large) if (key !== group.key) close(false);
        next.delete("filter");
        next.delete("offset");
        if (isOpen) next.set("group", group.key);
        else next.delete("group");
      }
      save(next);
      expand(isOpen);
    }
    if (!small) large.set(group.key, expand);
    expand(small ? !getState().getAll("hide").includes(group.key) : getState().get("group") === group.key);
  }
}

export function renderDirectoryPage(ctx, result) {
  const {ui, content, changePage, draw} = ctx;
  const {node, link, counted} = ui;
  const heading = node("header", "rm-focus");
  heading.append(marker(node, "root"), node("small", "rm-kind", result.name), node("h2", "work-heading", uiText("Направления")));
  const entries = tree(node, content, heading);
  renderMapPage(ui, entries, result, card => {
    const counts = Object.entries(card.counts).filter(([key, n]) => countForms[key] && n)
      .map(([key, n]) => counted(n, countForms[key]));
    return renderMapRow(ui, card, counts.join(" · ") || uiText("Связанных карточек пока нет"), false, false, draw);
  }, changePage, uiText("Направления пока не созданы."));
  const tools = node("nav", "rm-extra");
  tools.setAttribute("aria-label", uiText("Другие карточки"));
  for (const [key, title] of [["unassigned", uiText("Без направления")], ["broken", uiText("Направление не найдено")]]) {
    if (result[key]) tools.append(link(title + " · " + relationNumber.format(result[key]), mapURL({group: key}), "text-link"));
  }
  if (!result.total) tools.append(link(uiText("Создать направление"), "#new/direction", "button button-primary"));
  if (tools.childElementCount) content.append(tools);
}
