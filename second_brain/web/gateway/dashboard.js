import {uiText, uiLocale} from "../shared/i18n.js";
import {node, button, labelled, link, option, notice, pageHead, recordURL, svgIcon} from "../shared/dom.js";
import {environmentsURL, environmentKeys} from "../shared/environment.js";
import {showToast} from "../shared/toast.js";
import {preparePlan, confirmToggle, validSourceKey} from "./actions.js";
import {access, activity, badge, groupLimits, journal, permissions} from "./status.js";
import {localPanel} from "./local.js";
import {checkButton} from "./setup.js";

const primary = "button button-primary";
const secondary = "button button-secondary";

function setupButton(context) {
  const add = button(uiText("Добавить источник"), primary, () => preparePlan(add, context));
  add.prepend(svgIcon(["M8 3v10M3 8h10"], 16, "gateway-icon"));
  return add;
}

function firstRun(setup, context, bindingRequired) {
  const panel = node("section", "work-panel gateway-empty");
  const guide = node("div");
  const actions = node("div", "work-tools");
  setup.className = secondary;
  actions.append(checkButton(context, true), setup);
  guide.append(node("h2", "work-heading", uiText("Один вход для всех MCP")),
    node("p", "", bindingRequired
      ? uiText("Привязка потеряна. Проверьте путь к исходному хранилищу и повторно активируйте проверенную ревизию.")
      : uiText("Начните с локальных заметок, планов и веба. Внешние источники и карточка окружения необязательны.")), actions);
  const steps = node("ol", "gateway-steps");
  for (const [title, body] of [
    [uiText("Проверить установку"), uiText("Сверьте версии обеих программ и настройки проекта.")],
    [uiText("Посмотреть изменения"), uiText("Убедитесь, что план отключает прямой сервер и сохраняет остальные подключения. Сохраните квитанцию для отката.")],
    [uiText("Подключите Gateway"), uiText("Согласуйте профиль в чате. Оставьте в клиенте один шлюз, затем обновите этот экран.")],
  ]) {
    const row = node("li");
    row.append(node("strong", "", title), node("p", "muted", body));
    steps.append(row);
  }
  panel.append(guide, steps);
  return panel;
}

export function connectionsFor(sources, keys, requested) {
  const indexed = new Map(sources.map(source => [source.id, source]));
  const matches = keys === null ? sources : keys.filter(key => indexed.has(key)).map(key => indexed.get(key));
  const missing = (keys || []).filter(key => !indexed.has(key));
  const selected = requested ? matches.find(row => row.id === requested) : matches[0];
  return {matches, missing, selected};
}

function scopePanel(record, missing) {
  const block = node("section", "gateway-scope");
  const row = node("div", "work-tools");
  row.append(link(record.title, recordURL(record.id, {tab:"sources"}), "text-link"),
    link(uiText("Все подключения"), "#gateway", "text-link"));
  block.append(row, node("p", "muted",
    uiText("Совпадение ключей не подтверждает доступ. Статистика и пауза относятся ко всем сеансам профиля.")));
  if (missing.length) {
    block.append(node("p", "gateway-warning", uiText("В профиле нет ключей · ") + missing.join(", ")));
  }
  return block;
}

function picker(matches, selected, environmentId) {
  const sidebar = node("aside", "work-panel gateway-picker");
  const list = node("nav");
  list.setAttribute("aria-label", uiText("Источники"));
  const mobile = node("select");
  if (!selected) {
    const placeholder = option("", uiText("Выберите источник"));
    placeholder.disabled = true;
    mobile.append(placeholder);
  }
  for (const source of matches) {
    const query = new URLSearchParams({source:source.id});
    if (environmentId) query.set("environment", environmentId);
    const href = "#gateway?" + query;
    const row = link("", href, "gateway-row");
    const choice = option(href, source.id + " · " + access(source));
    if (source === selected) {
      row.setAttribute("aria-current", "page");
      choice.selected = true;
    }
    row.append(node("strong", "", source.id), badge(source));
    list.append(row);
    mobile.append(choice);
  }
  mobile.addEventListener("change", () => { if (mobile.value) location.hash = mobile.value; });
  sidebar.append(node("h2", "", uiText("Источники") + " · " + matches.length), list, labelled(uiText("Источник"), mobile));
  return sidebar;
}

function sourceDetail(state, source, environmentId, save, updated) {
  const block = node("article", "work-panel gateway-detail");
  const group = state.groups.find(row => row.id === source.group);
  const members = state.sources.filter(row => row.group === source.group).map(row => row.id);
  const head = node("header", "gateway-detail-head");
  const title = node("div", "work-tools");
  title.append(node("h2", "work-heading", source.id), badge(source));
  const controls = node("div", "work-tools");
  const plan = button(uiText("Настроить через чат"), secondary, () => preparePlan(plan, {source, environmentId, profile:state.profile}));
  const toggle = button(source.paused ? uiText("Возобновить") : uiText("Приостановить"), secondary,
    () => confirmToggle(toggle, source, paused => save({source:source.id, paused, revision:state.revision}), updated));
  toggle.dataset.action = "toggle-access";
  controls.append(plan, toggle);
  head.append(title, controls);
  block.append(head);
  if (source.cooldown) {
    block.append(node("p", "gateway-warning", uiText("Защитная пауза на момент обновления · ") + source.cooldown + uiText(" с")));
  }
  block.append(activity(source), groupLimits(group, members), permissions(source),
    journal(state.events.filter(row => row.source === source.id)));
  return block;
}

function draw(view, state, context) {
  const {vault, params, record, refresh, apply} = context;
  const keys = record ? environmentKeys(record.environment) : null;
  const {matches, selected, missing} = connectionsFor(state.sources || [], keys, params.get("source"));
  const suggestedKey = missing.find(validSourceKey);
  const setup = setupButton({environmentId:record?.id, suggestedKey, profile:state.profile});
  const update = button(uiText("Обновить"), secondary, () => refresh(update));
  update.dataset.action = "refresh";
  update.prepend(svgIcon(["M13 8a5 5 0 1 1-1.6-3.7L13 6", "M13 2v4H9"], 16, "gateway-icon"));
  const actions = [update];
  if (state.configured) actions.push(setup);
  const header = pageHead(vault.name, uiText("Подключения"), ...actions);
  const meta = node("div", "gateway-meta");
  meta.append(link(uiText("Окружения"), environmentsURL(), "text-link"));
  if (state.configured) {
    meta.append(node("strong", "", uiText("Профиль · ") + state.profile),
      node("span", "", uiText("Обновлено в ") + new Date().toLocaleTimeString(uiLocale, {hour12:false})));
  }
  const alert = node("div", "gateway-alert");
  view.replaceChildren(header, meta, alert);
  if (record) view.append(scopePanel(record, missing));
  if (!state.configured) {
    view.append(firstRun(setup, context, state.bindingRequired));
    return;
  }
  const save = payload => context.api("gateway", payload, vault.binding);
  if (state.local && !record) {
    view.append(localPanel(state, context, save));
    if (!matches.length) return;
  }
  if (!matches.length) {
    view.append(node("p", "muted", uiText("В профиле нет совпадений с этой карточкой.")));
    return;
  }
  const layout = node("div", "gateway-layout");
  layout.append(picker(matches, selected, record?.id), selected
    ? sourceDetail(state, selected, record?.id, save, result => {
      apply(result, "toggle-access");
      if (view.isConnected) showToast(selected.paused ? uiText("Пауза снята.") : uiText("Источник приостановлен"), {kind:"ok"});
    })
    : notice(uiText("Источник не найден. Выберите другой из списка.")));
  view.append(layout, node("p", "gateway-footnote muted",
    uiText("Показаны настройки доступа и локальный журнал. Обновление не отправляет запросов к внешним MCP и не проверяет их доступность.")));
}

export async function gatewayPage(view, params, api) {
  view.classList.add("gateway");
  const vault = await api("planning-vault");
  async function snapshot() {
    const id = params.get("environment");
    const [state, record] = await Promise.all([api("gateway", undefined, vault.binding),
      id ? api("record?" + new URLSearchParams({id}), undefined, vault.binding) : null]);
    if (params.has("environment") && (!id || record?.id !== id || !record.environment)) {
      throw Error(uiText("Окружение не найдено. Откройте подключение из актуальной карточки."));
    }
    return {state, record};
  }
  const initial = await snapshot();
  const context = {vault, params, api, record:initial.record, refresh, apply};
  function apply(state, focus) {
    draw(view, state, context);
    const current = view.querySelector(".gateway-row[aria-current]");
    if (current?.offsetTop) {
      const list = current.parentElement;
      if (current.offsetTop + current.offsetHeight > list.clientHeight) {
        list.scrollTop = current.offsetTop - (list.clientHeight - current.offsetHeight) / 2;
      }
    }
    if (focus && view.isConnected) view.querySelector('[data-action="' + focus + '"]')?.focus({preventScroll:true});
  }
  async function refresh(trigger) {
    if (trigger.disabled) return;
    trigger.disabled = true;
    const toggle = view.querySelector('[data-action="toggle-access"]');
    if (toggle) toggle.disabled = true;
    const local = view.querySelector('[data-action="toggle-local"]');
    if (local) local.disabled = true;
    try {
      const {state, record} = await snapshot();
      context.record = record;
      apply(state, "refresh");
      if (view.isConnected) showToast(uiText("Список обновлён."), {kind:"ok"});
    } catch (reason) {
      view.querySelector(".gateway-alert").replaceChildren(notice(reason.message));
      trigger.disabled = false;
    }
  }
  apply(initial.state);
}
