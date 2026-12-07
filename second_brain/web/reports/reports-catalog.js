import {uiText} from "../shared/i18n.js";
import {formatUtcDateRange} from "../shared/date-format.js";
import {cardLinks} from "../gantt/gantt-detail.js";
import {copyControls} from "../shared/report-document.js";
import {recordDocument} from "../shared/record-document.js";
import {renderAiPromptCard} from "../shared/ai-prompt-card.js";
import {renderShowMore} from "../shared/pager.js";
import {showToast} from "../shared/toast.js";

const primary = "button button-primary", secondary = "button button-secondary";
export const cadenceNames = {daily: uiText("Ежедневно"), weekly: uiText("Еженедельно"), biweekly: uiText("Раз в две недели"), monthly: uiText("Ежемесячно"), quarterly: uiText("Ежеквартально"), yearly: uiText("Ежегодно")};
export const sections = {issues: uiText("Выпуски"), series: uiText("Серии"), templates: uiText("Шаблоны")};
export const issueStatusNames = {draft: uiText("Черновик"), final: uiText("Готовый выпуск"), posted: uiText("Опубликован")};
const templateOrigins = {custom: uiText("Пользовательские"), builtin: uiText("Коробочные")};
const issueFilters = {draft: uiText("Черновики"), final: uiText("Готовые"), posted: uiText("Опубликованные")};

export function publicationLabel(issue) {
  if (issue.publicationState === "changed") return uiText("Опубликован · локальная правка");
  if (issue.publicationState === "unknown") return uiText("Опубликован · редакция не сверена");
  return issueStatusNames[issue.editorialStatus];
}

export function period(start, end) {
  return formatUtcDateRange(start, end);
}

export function route(name, args = {}) {
  const query = new URLSearchParams(Object.entries(args).filter(([, v]) => v !== null && v !== undefined && v !== ""));
  return "#reports" + (name === "issues" ? "" : "/" + name) + (query.size ? "?" + query : "");
}

export function reportRequestText(vault, {template, series, start, end, title, asOf, body, sources = []}, scope = "") {
  const lines = [uiText("Подготовь черновик отчёта по записям этого хранилища.")];
  if (title) lines.push(uiText("Название выпуска: ") + title);
  if (template) lines.push(uiText("Шаблон «") + template.title + uiText("», ID ") + template.id + uiText(", версия ") + template.version + ".");
  if (series) lines.push(uiText("Серия «") + series.title + uiText("», ID ") + series.id + ".");
  if (scope.trim()) lines.push(uiText("Тема, направление или участник: ") + scope.trim());
  if (start || end) lines.push(uiText("Период: ") + [start, end].filter(Boolean).join(" — ") + ".");
  if (asOf) lines.push(uiText("Данные на ") + asOf + ".");
  if (body?.trim() && body.trim() !== template?.body?.trim()) lines.push("", uiText("Текст владельца"), body);
  if (sources.length) {
    lines.push("", uiText("Выбранные основания"));
    sources.forEach(source => {
      lines.push(source.path + uiText(" · строка ") + source.line);
      if (source.quote) lines.push(uiText("Цитата: ") + source.quote);
      if (source.claim) lines.push(uiText("Тезис: ") + source.claim);
    });
  }
  lines.push(uiText("Сверь факты и даты с источниками. Сохрани текст и основания в хранилище командой report-save с флагом --draft. Дай ссылку на черновик, чтобы я мог проверить и финализировать его в разделе «Отчёты»."), "", uiText("Путь к хранилищу"), vault.root);
  return lines.join("\n");
}

function getReport(ui, name, args = {}) {
  return ui.api("reports/" + name + "?" + new URLSearchParams(args));
}

async function allReports(ui, name) {
  const items = [];
  let offset = 0;
  do {
    const page = await getReport(ui, name, {offset, limit: 20});
    items.push(...page.items);
    offset = page.nextOffset;
  } while (offset);
  return items;
}

function reportBar(ui, view, active, vault, action, reader = false) {
  const {node, link, pageHead} = ui;
  if (reader) view.append(node("p", "work-vault report-reader-vault", vault.name));
  else view.append(pageHead(vault.name, uiText("Отчёты"), ...(action ? [action] : [])));
  const nav = node("nav", "report-nav");
  nav.setAttribute("aria-label", uiText("Разделы отчётов"));
  for (const [key, title] of Object.entries(sections)) {
    const a = link(reader && key === "issues" ? uiText("Все выпуски") : title, route(key));
    if (key === active) a.setAttribute("aria-current", "page");
    nav.append(a);
  }
  view.append(nav);
}

function reportCrumb(ui, view, section, label) {
  view.append(ui.link("← " + label, route(section), "report-back"));
}

function titledNotice(ui, title, text) {
  const section = ui.node("section", "empty-state report-empty");
  section.append(ui.node("h3", "", title), ui.node("p", "", text));
  return section;
}

function fillTemplateOptions(ui, select, templates) {
  for (const [origin, label] of Object.entries(templateOrigins)) {
    const group = ui.node("optgroup");
    group.label = label;
    for (const item of templates.filter(template => template.origin === origin)) {
      group.append(ui.option(item.id, item.title));
    }
    if (group.childElementCount) select.append(group);
  }
}

function templateCard(ui, item) {
  const {node, link} = ui;
  const card = node("article", "report-template-card");
  const a = link(item.title, route("template", {id: item.id}), "report-item-name");
  const heading = node("h3");
  heading.append(a);
  const version = (item.origin === "builtin" && item.version > 1 ? uiText("Своя редакция · версия ") : uiText("Версия ")) + item.version;
  card.append(node("span", "report-version", version), heading);
  if (item.audience) card.append(node("p", "", item.audience));
  const compose = link(uiText("Подготовить отчёт →"), route("new", {template: item.id}), "text-link");
  compose.setAttribute("aria-label", uiText("Подготовить отчёт по шаблону «") + item.title + uiText("»"));
  card.append(compose);
  return card;
}

function issueRow(ui, item) {
  const {node, link} = ui;
  const row = link("", route("issue", {id: item.id}), "list-row report-row");
  let kind = item.seriesTitle || (item.seriesId ? uiText("Выпуск серии") : uiText("Разовый отчёт"));
  if (item.kind === "weekly_review") kind = uiText("Недельный обзор плана");
  const details = node("div");
  const status = item.approvalState === "legacy" ? uiText("Готовый выпуск · редакция не сверена") : publicationLabel(item);
  details.append(node("h3", "", item.title), node("small", "", [status, kind].filter(Boolean).join(" · ")));
  row.append(details, node("span", "report-period", period(item.start, item.end)), node("span", "report-arrow", "→"));
  row.lastElementChild.setAttribute("aria-hidden", "true");
  return row;
}

function seriesRow(ui, item) {
  const {node, link} = ui;
  const row = link("", route("series-detail", {id: item.id}), "list-row report-row");
  const title = node("div");
  title.append(node("h3", "", item.title), node("small", "", cadenceNames[item.cadence]));
  row.append(title, node("span", "report-period", uiText("Следующий период · ") + period(item.nextStart, item.nextEnd)), node("span", "report-arrow", "→"));
  row.lastElementChild.setAttribute("aria-hidden", "true");
  return row;
}

async function reportList(ui, box, name, args = {}, onTotal) {
  const {node, button, notice} = ui;
  const renderers = {issues: issueRow, series: seriesRow, templates: templateCard};
  const renderRow = item => renderers[name](ui, item);
  const rows = node("div", name === "templates" ? "report-template-grid" : "report-list");
  const status = node("div");
  const more = renderShowMore({
    label: uiText("Показать ещё"),
    className: secondary + " pager-more",
    hidden: true,
    ariaLabel: name === "templates" ? uiText("Показать ещё шаблоны · ") + templateOrigins[args.origin] : "",
    onClick: () => load(true),
    buttonFn: button
  });
  box.append(rows, status, more);
  const stateKey = JSON.stringify([location.hash, name, args]);
  const previous = history.state?.reportLists?.[stateKey];
  function remember(href) {
    const lists = {...history.state?.reportLists, [stateKey]: {count: rows.childElementCount, href}};
    history.replaceState({...history.state, reportLists: lists}, "");
  }
  rows.addEventListener("click", event => {
    const target = event.target.closest("a");
    if (target && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) remember(target.href);
  });
  let offset = 0;
  async function load(append) {
    if (more.disabled) return;
    more.disabled = true;
    try {
      const page = await getReport(ui, name, {...args, offset, limit: name === "templates" ? 6 : 12});
      if (!box.isConnected) return;
      const added = page.items.map(renderRow);
      rows.append(...added);
      if (append && added.length) (added[0].matches("a") ? added[0] : added[0].querySelector("a")).focus();
      status.replaceChildren();
      for (const conflict of page.conflicts || []) {
        status.append(notice(uiText("Один ID выпуска найден в нескольких файлах: ") + conflict.paths.join(", ")));
      }
      for (const warning of page.warnings || []) {
        status.append(notice(warning.path + " — " + warning.reason));
      }
      more.hidden = !page.nextOffset;
      offset = page.nextOffset;
      if (append) remember(null);
      onTotal?.(page.total);
      if (!page.total) {
        if (name === "issues" && (args.match || args.status)) {
          status.append(titledNotice(ui, uiText("Выпуски не найдены"), uiText("Измените название или сбросьте фильтры.")));
        } else if (name === "issues" && !page.conflictCount && !page.warningCount) {
          status.append(titledNotice(ui, uiText("Пока нет выпусков"), args.seriesId ? uiText("Подготовьте первый отчёт за указанный период.") : uiText("Выберите шаблон для первого отчёта.")));
          if (!args.seriesId) await renderTemplateGroups(ui, status);
        } else if (name === "series") status.append(titledNotice(ui, uiText("Пока нет серий"), uiText("Для повторяющегося отчёта задайте шаблон, периодичность и дату начала. У каждого периода будет свой выпуск.")));
        else if (!args.match) status.append(node("p", "report-meta", uiText("Здесь появятся созданные вами шаблоны.")));
      }
    } catch (error) {
      status.replaceChildren(notice(error.message), button(uiText("Повторить загрузку"), secondary, () => load(append)));
      return false;
    } finally { more.disabled = false; }
    return true;
  }
  do {
    if (!await load(false)) return;
  } while (offset && rows.childElementCount < previous?.count);
  if (previous?.href) {
    Array.from(rows.querySelectorAll("a")).find(a => a.href === previous.href)?.focus();
  }
}

async function renderTemplateGroups(ui, box, {origin, match} = {}) {
  const {node} = ui;
  const groups = Object.entries(templateOrigins).filter(([key]) => !origin || key === origin);
  const panels = groups.map(([key, label]) => {
    const section = node("section", "report-template-group");
    const heading = node("h2", "work-heading", label);
    const count = node("span", "report-group-count");
    heading.append(" ", count);
    section.append(heading);
    box.append(section);
    return {key, section, count};
  });
  const empty = titledNotice(ui, uiText("Шаблоны не найдены"), uiText("Измените поисковый запрос или сбросьте фильтры."));
  empty.hidden = true;
  if (match) box.append(empty);
  await Promise.all(panels.map(({key, section, count}) =>
    reportList(ui, section, "templates", {origin: key, ...(match ? {match} : {})}, total => {
      count.textContent = String(total);
      section.hidden = Boolean(match) && total === 0;
      empty.hidden = panels.some(panel => !panel.section.hidden);
    })));
}

function reportProse(ui, vault, body, path, legacySnapshotLinks) {
  const doc = recordDocument({path, vaultName: vault.name}, body, ui, {nativeLink: cardLinks(ui, vault.root),
    reportLinks: true, legacySnapshotLinks});
  doc.className = "report-prose";
  return doc;
}

function reportPrompt(ui, vault, values = () => ({}), scope = ui.node("input")) {
  const make = () => reportRequestText(vault, values(), scope.value);
  return renderAiPromptCard({
    tag: "aside",
    title: uiText("Подготовить в Codex"),
    description: uiText("Скопируйте запрос в чат. Codex сохранит черновик с источниками. Вы сможете проверить и финализировать его в разделе «Выпуски»."),
    className: "ai-prompt-card report-prompt",
    headingTag: "h3",
    headingClass: "",
    body: [ui.labelled(uiText("Тема, направление или участник (по желанию)"), scope)],
    actions: [copyControls(ui, [{label: uiText("Скопировать запрос для Codex"), text: make, success: uiText("Запрос скопирован.")}])],
    nodeFn: ui.node
  });
}

async function reportCatalog(ui, view, screen, vault, params) {
  const {node, link} = ui;
  const actions = {
    issues: () => link(uiText("Создать отчёт"), route("new"), primary),
    series: () => link(uiText("Создать серию"), route("new-series"), primary),
    templates: () => link(uiText("Создать шаблон"), route("edit-template"), primary)
  };
  reportBar(ui, view, screen, vault, actions[screen]());
  const box = node("section", "report-catalog");
  box.append(node("h2", "sr-only", sections[screen]));
  view.append(box);
  const match = params?.get("match")?.trim() || "";
  if (screen === "series") return reportList(ui, box, screen);
  const isTemplate = screen === "templates";
  const filterName = isTemplate ? "origin" : "status";
  const choices = isTemplate ? templateOrigins : issueFilters;
  const selection = params?.get(filterName);
  const selected = Object.hasOwn(choices, selection) ? selection : "";
  const search = node("form", "report-search");
  search.setAttribute("role", "search");
  const input = node("input");
  input.type = "search"; input.name = "match"; input.value = match; input.maxLength = 180;
  search.append(ui.labelled(screen === "issues" ? uiText("Поиск по названию выпуска") : uiText("Поиск по названию или адресату"), input));
  const filter = node("select");
  filter.name = filterName;
  filter.append(ui.option("", isTemplate ? uiText("Все шаблоны") : uiText("Все выпуски")));
  for (const [key, label] of Object.entries(choices)) filter.append(ui.option(key, label));
  filter.value = selected;
  search.append(ui.labelled(isTemplate ? uiText("Происхождение") : uiText("Статус"), filter, "work-field report-catalog-filter"));
  filter.addEventListener("change", () => search.requestSubmit());
  const submit = node("button", secondary, uiText("Найти")); submit.type = "submit";
  search.append(submit);
  if (match || selected) search.append(link(uiText("Сбросить"), route(screen), "text-link"));
  search.addEventListener("submit", event => {
    event.preventDefault();
    ui.go(route(screen, {match: input.value.trim(), [filterName]: filter.value}));
  });
  box.append(search);
  if (isTemplate) return renderTemplateGroups(ui, box, {origin: selected, match});
  await reportList(ui, box, screen, {...(match ? {match} : {}), ...(selected ? {status: selected} : {})});
  view.append(reportPrompt(ui, vault));
}

export function createReportCatalog(ui) {
  return {
    get: (name, args) => getReport(ui, name, args),
    all: name => allReports(ui, name),
    bar: (view, active, vault, action, reader) => reportBar(ui, view, active, vault, action, reader),
    crumb: (view, section, label) => reportCrumb(ui, view, section, label),
    fillTemplateOptions: (select, templates) => fillTemplateOptions(ui, select, templates),
    list: (box, name, args, onTotal) => reportList(ui, box, name, args, onTotal),
    prose: (vault, body, path, legacySnapshotLinks) => reportProse(ui, vault, body, path, legacySnapshotLinks),
    prompt: (vault, values, scope) => reportPrompt(ui, vault, values, scope),
    toast: (msg, opts) => showToast(msg, opts),
    catalog: (view, screen, vault, params) => reportCatalog(ui, view, screen, vault, params)
  };
}
