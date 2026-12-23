import {uiText} from "../shared/i18n.js";
import {node, el, labelled, button, link, notice, pageHead} from "../shared/dom.js";
import {icon} from "../shared/icons.js";
import {obsidianOpenUrl} from "../shared/obsidian.js";
import {actions, aspects, dateTime, describeError, operations, origins, scopeLabel, states, valueLabel} from "./labels.js";
import {scopeCode, scopeFields, scopePicker, selectField} from "./controls.js";
import {previewExample, review} from "./review.js";
import {buildTargetTitlesMap, describeContextError, mergeTargetTitles, mountContextPanel, renderContextProposalCard} from "./context-panel.js";

const primary = "button button-primary";
const secondary = "button button-secondary";
const tabTitles = {
  active:uiText("Действующие"),
  proposed:uiText("Предложения"),
  history:uiText("История")
};

export function tabFor(item) {
  if (item.status === "proposed") return "proposed";
  if (["active", "paused", "needs_review"].includes(item.status)) return "active";
  return "history";
}

function modePanel(ctx) {
  const panel = el("section", {className:"pref-modes", "aria-label":uiText("Режимы работы")},
    node("h2", "work-heading", uiText("Режимы работы")));
  const settings = {enabled:ctx.enabled, proposals:ctx.proposals, learning:ctx.learning};
  const rows = [
    ["enabled", uiText("Применять настройки"),
      uiText("Только в ответах для вас. Пауза останавливает и пополнение.")],
    ["proposals", uiText("Предложения из чата"),
      uiText("Просьбы запомнить попадут во Входящие и ждут вашего решения.")],
    ["learning", uiText("Учитывать правки"),
      uiText("Только отмеченные вами. Две задачи за 30 дней дают повод предложить правило.")]
  ];
  for (const [key, title, description] of rows) {
    const next = !ctx[key];
    const question = {
      enabled: next ? uiText("Включить персонализацию?") : uiText("Приостановить персонализацию?"),
      proposals: next ? uiText("Принимать предложения из чата?") : uiText("Остановить приём предложений?"),
      learning: next ? uiText("Учитывать мои правки?") : uiText("Остановить сбор правок?")
    };
    const toggle = button("", "pref-switch", () => review(ctx, "configure", null, {
      settings:{...settings, [key]:next},
      title:question[key], description:next ? description : ""
    }));
    toggle.dataset.mode = key;
    toggle.setAttribute("role", "switch");
    toggle.setAttribute("aria-label", title);
    toggle.setAttribute("aria-checked", String(ctx[key]));
    toggle.disabled = key !== "enabled" && !ctx.enabled;
    const state = toggle.disabled && ctx[key] ? uiText("На паузе") : ctx[key] ? uiText("Вкл") : uiText("Выкл");
    const help = node("p", "", description);
    help.id = "pref-mode-" + key;
    toggle.setAttribute("aria-describedby", help.id);
    toggle.append(node("span", "", state), el("i", {"aria-hidden":"true"}));
    panel.append(el("div", {className:"pref-mode"}, el("div", {className:"pref-line"},
      node("strong", "", title), toggle), help));
  }
  return panel;
}

function correctionGroup(ctx) {
  const group = node("section", "work-panel pref-learning");
  const signals = ctx.signals;
  const details = el("details", {}, node("summary", "", uiText("Мои правки") + " · " + signals.length));
  if (ctx.cleaned_at) details.append(node("p", "muted", uiText("Последняя очистка · ") + dateTime(ctx.cleaned_at)));
  if (!signals.length) details.append(node("p", "muted", uiText("Изменили подачу ответа? Отметьте здесь, как вам удобнее.")));
  for (const signal of signals) {
    const row = el("div", {className:"pref-signal"},
      el("div", {}, node("strong", "", [operations[signal.operation], valueLabel(signal)].join(" · ")),
        node("p", "muted", [scopeLabel(ctx, signal), dateTime(signal.at), signal.task_id.slice(0, 8)].join(" · "))),
      button(uiText("Удалить отметку"), "pager-action", () => review(ctx, "clear_signals", signal)));
    details.append(row);
  }
  if (signals.length) details.append(button(uiText("Удалить все отметки"), "pager-action", () => review(ctx, "clear_signals")));
  if (signals.some(signal => signal.conflict)) {
    group.append(node("p", "pref-caution", uiText("Правки различаются. Предложение по ним приостановлено.")));
    details.open = true;
  }
  group.append(details);
  if (ctx.enabled && ctx.learning) {
    const add = button(uiText("Я изменил подачу"), secondary, () => review(ctx, "signal"));
    add.dataset.action = "signal";
    group.append(add);
  }
  return group;
}

function recordDetails(ctx, item) {
  const details = el("details", {className:"pref-details"}, node("summary", "", uiText("Версия и решения")));
  const folder = {glossary:"Glossary", workflow:"Workflows"}[item.operation] || "Preferences";
  const file = "Settings/" + folder + "/" + item.id + ".md";
  const href = ctx.root ? obsidianOpenUrl({root:ctx.root, path:file}) : obsidianOpenUrl({vault:ctx.vault, file});
  details.append(node("code", "pref-version", item.id + " · " + item.revision), link(uiText("Открыть в Obsidian"), href, "text-link"));
  if (item.channel && item.channel !== "owner_web") details.append(node("p", "", uiText("Источник") + " · " + item.channel.toUpperCase()));
  if (item.replaces) details.append(node("p", "", uiText("Предыдущая версия · ") + item.replaces));
  if (item.approved_at) details.append(node("p", "", uiText("Подтверждено в панели · ") + dateTime(item.approved_at)));
  if (item.contract) details.append(node("p", "", uiText("Версия сценария · ") + item.contract));
  for (const event of item.events || []) {
    const label = actions[event.action] || {propose:tabTitles.proposed, replace:states.superseded}[event.action] || event.action;
    details.append(node("p", "", dateTime(event.at) + " · " + label));
  }
  return details;
}

function itemTools(ctx, item) {
  const tools = node("div", "work-tools");
  function add(action, label = actions[action], style = secondary, target = item) {
    const control = button(label, style, () => review(ctx, action, target));
    control.dataset.action = action;
    if (!ctx.enabled && ["save", "accept", "resume", "restore"].includes(action)) control.disabled = true;
    tools.append(control);
  }
  if (item.status === "proposed") {
    add("accept", actions.accept, primary);
    add("save", uiText("Уточнить область"));
    add("reject");
  } else if (item.status === "active" || item.status === "paused") {
    add("save", uiText("Изменить"));
    add(item.status === "active" ? "pause" : "resume");
    add("revoke", actions.revoke, "pager-action");
  } else if (item.status === "needs_review") {
    add("save", uiText("Сверить и сохранить"), secondary, {...item, ...item.edited});
    add("revoke");
  } else if (tabFor(item) === "history") add("restore");
  if (!ctx.inbox) add("forget", actions.forget, "pager-action pref-forget");
  return tools;
}

function ruleCard(ctx, item) {
  const status = !ctx.enabled && item.status === "active" ? states.paused : states[item.status];
  const title = [operations[item.operation], aspects[item.key]].join(" · ");
  const card = el("article", {className:"pref-card", dataset:{status:item.status, id:item.id}});
  if (!ctx.enabled && item.status === "active") card.classList.add("pref-paused");
  card.append(el("div", {className:"pref-labels"}, node("span", "pref-tag", status),
    ctx.inbox ? node("span", "pref-tag", uiText("предпочтение P5")) : null,
    node("strong", "", scopeLabel(ctx, item)),
    node("span", "muted", title)), node("h3", "", valueLabel(item)));
  const origin = origins[item.origin] + (item.signal_count ? " · " + item.signal_count : "");
  const end = item.valid_until ? uiText("До ") + dateTime(item.valid_until) : uiText("Без срока");
  card.append(node("p", "muted", [origin, end].join(" · ")));
  if (item.status === "needs_review") {
    const edited = item.edited;
    card.append(node("p", "pref-caution", edited
      ? uiText("В файле · ") + [scopeLabel(ctx, edited), operations[edited.operation], valueLabel(edited), edited.valid_until && dateTime(edited.valid_until)].filter(Boolean).join(" · ")
      : uiText("Проверьте карточку и её связи. До сверки правило пропущено.")));
  }
  const example = el("details", {}, node("summary", "", uiText("Показать пример")), previewExample(item));
  const links = el("div", {className:"pref-links"}, example, recordDetails(ctx, item));
  if (item.status === "active" && ctx.enabled) {
    links.append(button(uiText("Почему так?"), "pager-action", () => review(ctx, "resolve", item)));
  }
  card.append(links, itemTools(ctx, item));
  return card;
}

function emptyView(ctx, tab, filters) {
  if (filters) return node("p", "muted", uiText("По этим фильтрам ничего нет."));
  if (tab === "proposed") return node("p", "muted", uiText("Нет предложений на проверку. Подтверждение возможно только здесь или во Входящих."));
  if (tab === "history") return node("p", "muted", uiText("Здесь будут заменённые, отозванные, отклонённые и истёкшие настройки."));
  if (!ctx.enabled && ctx.items.length) return node("p", "muted", uiText("Чтобы сохранить новую настройку, возобновите персонализацию."));
  const panel = el("div", {className:"pref-empty"},
    node("h2", "work-heading", uiText("Как вам удобнее читать ответы?")),
    node("p", "", uiText("Начните с одного выбора. Например, попросите короткие ответы только для рабочего проекта.")));
  const cards = node("div", "pref-starters");
  for (const [operation, caption, symbol] of [
    ["ask", uiText("Выбрать подробность"), "message-square"],
    ["arrivals", uiText("Упорядочить даты"), "calendar"],
    ["retrospective", uiText("Начать с рисков"), "history"]
  ]) {
    const preset = operation === "retrospective" ? {operation, key:"retrospective.order", value:"risks_first"} : {operation};
    const control = button("", "pref-starter", () => review(ctx, "save", preset));
    control.disabled = !ctx.enabled && ctx.items.length > 0;
    control.dataset.preset = operation;
    control.append(icon(symbol, 21), node("strong", "", caption), node("span", "muted", operations[operation]), icon("chevron-right", 17));
    cards.append(control);
  }
  panel.append(cards);
  return panel;
}

function renderList(ctx, host, filter) {
  const scopes = scopePicker(ctx, null, uiText("Все области"));
  const tasks = selectField("operation", operations, "", uiText("Все задачи"));
  scopes.value = filter.scope;
  tasks.value = filter.operation;
  const navbar = el("nav", {className:"pref-tabs", "aria-label":uiText("Настройки")});
  const list = el("div", {className:"pref-list"});
  const reset = button(uiText("Сбросить фильтры"), "text-link", () => {
    scopes.value = "";
    tasks.value = "";
    update();
    scopes.focus();
  });
  function update() {
    filter.scope = scopes.value;
    filter.operation = tasks.value;
    reset.hidden = !filter.scope && !filter.operation;
    const matches = ctx.items.filter(item => (!filter.scope || filter.scope === scopeCode(item)) &&
      (!filter.operation || filter.operation === item.operation));
    navbar.replaceChildren();
    for (const [tab, title] of Object.entries(tabTitles)) {
      const n = matches.filter(item => tabFor(item) === tab).length;
      const control = button(title, "", () => {
        filter.tab = tab;
        update();
        navbar.querySelector("[aria-current]")?.focus({preventScroll:true});
      });
      control.append(node("span", "pref-count", n));
      control.dataset.tab = tab;
      if (filter.tab === tab) control.setAttribute("aria-current", "page");
      navbar.append(control);
    }
    const rows = matches.filter(item => tabFor(item) === filter.tab);
    list.replaceChildren();
    if (!rows.length) list.append(emptyView(ctx, filter.tab, filter.scope || filter.operation));
    else {
      let count = 0;
      const more = button(uiText("Показать ещё"), secondary, append);
      function append() {
        for (const item of rows.slice(count, count + 20)) list.append(ruleCard(ctx, item));
        count += 20;
        if (count < rows.length) list.append(more);
        else more.remove();
      }
      append();
    }
  }
  ctx.selected = () => ({...scopeFields(scopes.value), operation:tasks.value || "ask"});
  scopes.addEventListener("change", update);
  tasks.addEventListener("change", update);
  const filters = el("div", {className:"pref-filters"}, labelled(uiText("Область"), scopes), labelled(uiText("Задача"), tasks), reset);
  filters.hidden = !ctx.items.length;
  host.append(navbar, filters, list);
  update();
}

function savedMessage(result) {
  if (result?.status === "proposed") return uiText("Предложение ждёт вашего решения.");
  if (result?.status === "forgotten") return uiText("Связанные записи удалены.");
  if (result?.status === "recorded") return uiText("Правка учтена.");
  return uiText("Изменения сохранены.");
}

function sectionNav(active, onSelect) {
  const nav = el("nav", {className:"ctx-section-nav", "aria-label":uiText("Разделы персонализации")});
  for (const [id, label] of [["preferences", uiText("Предпочтения и сценарии")], ["context", uiText("Ситуативные навыки")]]) {
    const tab = button(label, "", () => onSelect(id));
    tab.dataset.ctxSection = id;
    if (active === id) tab.setAttribute("aria-current", "page");
    nav.append(tab);
  }
  return nav;
}

export async function personalizationPage(view, params, api) {
  const {name, root, binding} = await api("planning-vault");
  if (!view.isConnected) return;
  const request = (endpoint, payload = {}) => api("personalization/" + endpoint, payload, binding);
  const ctxRequest = (endpoint, payload = {}) => api("personalization/context/" + endpoint, payload, binding);
  const filter = {scope:"", operation:"", tab:Object.hasOwn(tabTitles, params.get("view")) ? params.get("view") : "active"};
  let activeSection = params.get("section") === "context" || params.get("view") === "context" ? "context" : "preferences";
  let currentParams = params;
  let cachedAreas = null;
  let revision = 0;

  function switchSection(next) {
    if (activeSection === next) return;
    activeSection = next;
    currentParams = new URLSearchParams();
    if (typeof globalThis.location === "object" && globalThis.location.hash?.startsWith("#personalization")) {
      globalThis.history?.replaceState?.(globalThis.history.state, "", next === "context" ? "#personalization?section=context" : "#personalization");
    }
    refresh();
  }

  async function refresh(action = "", result = null) {
    if (!view.isConnected) return;
    const ticket = ++revision;
    try {
      if (activeSection === "context") {
        const areas = cachedAreas || await request("view").catch(() => ({directions:[], projects:[]}));
        if (!view.isConnected || ticket !== revision) return;
        cachedAreas = {directions: areas.directions || [], projects: areas.projects || []};
        const head = pageHead(name, uiText("Персонализация"));
        head.classList.add("pref-head");
        const ctxHost = node("div", "ctx-host");
        view.replaceChildren(head, sectionNav("context", switchSection), ctxHost);
        await mountContextPanel(ctxHost, {
          request: ctxRequest, vault: name, root,
          directions: cachedAreas.directions, projects: cachedAreas.projects,
          params: currentParams,
        });
        return;
      }
      const data = await request("view");
      if (!view.isConnected || ticket !== revision) return;
      cachedAreas = {directions: data.directions || [], projects: data.projects || []};
      const updated = data.items.find(row => row.id === result?.id);
      if (updated && ["save", "accept", "signal", "restore"].includes(action)) {
        filter.tab = tabFor(updated);
        if (filter.scope && filter.scope !== scopeCode(updated)) filter.scope = "";
        if (filter.operation && filter.operation !== updated.operation) filter.operation = "";
      }
      const ctx = {...data, vault:name, root, request, refresh};
      const why = button(uiText("Почему так?"), secondary, () => review(ctx, "resolve", ctx.selected()));
      const add = button(uiText("Добавить настройку"), primary, () => review(ctx, "save", ctx.selected()));
      add.prepend(icon("plus", 17));
      add.dataset.action = "new";
      why.dataset.action = "resolve";
      const head = pageHead(name, uiText("Персонализация"), why, add);
      head.classList.add("pref-head");
      view.replaceChildren(head, sectionNav("preferences", switchSection));
      const paused = !ctx.enabled && ctx.items.length > 0;
      const modes = modePanel(ctx);
      add.disabled = paused;
      if (paused) {
        const resume = button(uiText("Режимы работы"), "text-link pref-jump", () => {
          modes.querySelector("[data-mode=enabled]").focus();
          modes.scrollIntoView({block:"start"});
        });
        view.append(el("p", {className:"pref-caution"},
          uiText("Персонализация на паузе. Чтобы создавать и принимать настройки, включите их применение."), " ", resume));
      }
      if (ctx.issues.length) view.append(el("p", {className:"pref-caution"}, uiText("Есть записи, требующие сверки. "), link(uiText("Проверить хранилище"), "#check", "text-link")));
      const host = node("section", "pref-library");
      renderList(ctx, host, filter);
      const aside = el("aside", {className:"pref-sidebar"}, modes);
      const layout = el("div", {className:"pref-layout"}, host, aside);
      view.append(layout);
      const extras = el("div", {className:"pref-extras"}, node("strong", "", uiText("Для направления или проекта")));
      for (const [operation, label] of [["glossary", uiText("Добавить термин")], ["workflow", uiText("Создать сценарий")]]) {
        const create = button(label, secondary, () => review(ctx, "save", {...ctx.selected(), operation}));
        create.prepend(icon(operation === "glossary" ? "file-text" : "layers", 16));
        create.dataset.action = operation;
        create.disabled = paused;
        extras.append(create);
      }
      if (ctx.learning || ctx.signals.length) aside.append(correctionGroup(ctx));
      aside.append(extras);
      if (result) {
        const saved = el("span", {role:"status", className:"pref-saved"});
        head.firstElementChild.append(saved);
        saved.textContent = savedMessage(result);
        const row = updated && [...view.querySelectorAll(".pref-card")].find(card => card.dataset.id === updated.id);
        const target = row || (action === "configure" ? view.querySelector("[data-mode=enabled]") : host);
        if (target === row || target === host) target.tabIndex = -1;
        target.focus({preventScroll:true});
      }
    } catch (error) {
      if (!view.isConnected || ticket !== revision) return;
      view.replaceChildren(notice(describeError(error)), button(uiText("Повторить"), secondary, () => refresh()));
    }
  }
  await refresh();
}

export async function proposalInbox(view, api, binding) {
  // A public Inbox page can still show its ordinary questions.
  if (document.querySelector?.('meta[name="brain-vault"]')?.getAttribute("data-owner") === "0") return;
  const request = (endpoint, payload = {}) => api("personalization/" + endpoint, payload, binding);
  const ctxRequest = (endpoint, payload = {}) => api("personalization/context/" + endpoint, payload, binding);
  const panel = node("section", "work-panel pref-library");
  view.append(panel);
  let revision = 0;
  async function refresh(action, result) {
    if (!panel.isConnected) return;
    const ticket = ++revision;
    try {
      const [data, ctxData] = await Promise.all([
        request("proposals"),
        ctxRequest("proposals").catch(error => ({_err: error})),
      ]);
      if (!panel.isConnected || ticket !== revision) return;
      const p5Items = Array.isArray(data?.items) ? data.items : [];
      const ctxItems = (Array.isArray(ctxData?.items) ? ctxData.items : []).filter(item => item?.kind === "context_proposal");
      const ctx = {...data, request, refresh, inbox:true};
      const ctxCtx = {
        request: ctxRequest,
        refresh,
        revision: ctxData?.revision || "",
        directions: data?.directions || [],
        projects: data?.projects || [],
        targetTitles: mergeTargetTitles(buildTargetTitlesMap(data?.directions || [], data?.projects || []), ctxData?.targetTitles),
        items: ctxItems,
        vault: data?.vault || "",
      };
      const ctxErr = ctxData?._err && (
        ctxData._err.payload?.code || ctxData._err.payload?.error
        || (ctxData._err.status !== 403 && ctxData._err.status !== 404)
      ) ? ctxData._err : null;
      panel.hidden = !p5Items.length && !ctxItems.length && !result && !ctxErr;
      panel.replaceChildren(el("div", {className:"pref-bar"}, node("h2", "work-heading", uiText("Предложения по персонализации")),
        el("div", {className:"work-tools"},
          link(uiText("Все настройки"), "#personalization?view=proposed", "text-link"),
          link(uiText("Ситуативные навыки"), "#personalization?section=context", "text-link"))));
      if (!data?.enabled && p5Items.length) panel.append(node("p", "pref-caution", uiText("Персонализация на паузе. Чтобы создавать и принимать настройки, включите их применение.")));
      if (ctxData && !ctxData._err && !ctxData.enabled && ctxItems.length) {
        panel.append(node("p", "pref-caution", uiText("Ситуативные навыки на паузе. После принятия они не применятся, пока режим не включён.")));
      }
      if (ctxErr) panel.append(notice(describeContextError(ctxErr)));
      if (result) panel.append(el("p", {role:"status", className:"pref-saved"}, savedMessage(result)));
      for (const item of p5Items) panel.append(ruleCard(ctx, item));
      for (const item of ctxItems) panel.append(renderContextProposalCard(ctxCtx, item));
    } catch (error) {
      if (!panel.isConnected || ticket !== revision) return;
      panel.hidden = false;
      panel.replaceChildren(notice(describeError(error)), button(uiText("Повторить"), secondary, () => refresh()));
    }
  }
  await refresh();
}
