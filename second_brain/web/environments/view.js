import {uiText} from "../shared/i18n.js";
import {node, button, link, notice, recordURL} from "../shared/dom.js";
import {environmentNav, environmentsURL, newEnvironmentURL, environmentKeys, mcpSourceKeys, referenceText, userAliases} from "../shared/environment.js";
import {recordDocument} from "../shared/record-document.js";
import {openPrompt} from "./question.js";
import {contextStates, sourceProse} from "./source-context.js";
import {icon} from "../shared/icons.js";
import {mountTargetContextSkills} from "../personalization/context-card.js";

export {mountTargetContextSkills};

export function displayRole(record) {
  if (record.environment) return uiText("Окружение");
  if (record.analysis) return uiText("Разбор");
  return "";
}

export function visibleAliases(record) {
  return userAliases(record);
}

function askButton(record, mode = "ask") {
  const title = mode === "ask" ? uiText("Подготовить вопрос") :
    mode === "check" ? uiText("Подготовить проверку") : uiText("План изменения MCP");
  const control = button(title, "button button-" + (mode === "ask" ? "primary" : "secondary"),
    () => openPrompt({record, root:record.root}, control, mode));
  control.dataset.prompt = mode;
  if (mode === "ask") control.prepend(icon("message-square", 16));
  return control;
}

function section(host, record, title, value, kind = "") {
  if (!value?.trim()) return;
  const block = node("section", "env-block " + kind);
  block.append(node("h3", "", title), recordDocument(record, value, {link}));
  host.append(block);
}

function environmentLinks(rows, showAsk) {
  const list = node("div", "env-related-list");
  const counts = new Map();
  for (const {title} of rows) counts.set(title, (counts.get(title) || 0) + 1);
  for (const row of rows) {
    const entry = node("div", "env-related-row");
    const open = link(row.title, recordURL(row.id), "text-link");
    entry.append(open);
    if (counts.get(row.title) > 1) {
      entry.append(node("span", "record-path", row.path));
    }
    if (showAsk) entry.append(link(uiText("Подготовить вопрос"), recordURL(row.id, {action:"question"}), "text-link"));
    list.append(entry);
  }
  return list;
}

export function streamEnvironments(record, panel, meta) {
  const direction = record.type === "direction" ? record.id : record.direction;
  const create = newEnvironmentURL(direction || "", record.type === "project" ? record.id : "");
  const rows = record.environments || [];
  if (!rows.length) {
    meta.append(link(uiText("Создать окружение"), create, "text-link"));
    return;
  }
  const block = node("section", "env-related");
  const tools = node("div", "work-tools");
  tools.append(node("h2", "work-heading", uiText("Окружения") + " · " + rows.length),
    link(uiText("Создать окружение"), create, "text-link"));
  if (direction) tools.append(link(uiText("Окружения направления"), environmentsURL(direction), "text-link"));
  block.append(tools, environmentLinks(rows, true));
  panel.append(block);
}

function sourceHints(record, rows) {
  const block = node("section", "env-block env-contexts");
  block.append(node("h3", "", uiText("Подсказки MCP")),
    node("p", "muted", uiText("Актуальность указана в карточке. Доступ к данным проверяется отдельно.")));
  const groups = new Map();
  for (const hint of rows) {
    if (!groups.has(hint.source)) {
      const group = node("section", "env-context-group");
      group.append(node("h4", "", hint.source));
      groups.set(hint.source, group);
      block.append(group);
    }
    const row = node("article", "env-context-row");
    const identity = node("div");
    identity.append(node("strong", "", hint.instance), node("code", "", hint.resource));
    const meta = node("div", "env-context-meta");
    const status = node("span", "env-context-status", contextStates.get(hint.status));
    status.dataset.status = hint.status;
    meta.append(status);
    if (hint.checked && hint.checked !== "-") {
      const checked = node("time", "", hint.checked);
      checked.dateTime = hint.checked;
      checked.title = uiText("Дата проверки");
      meta.append(checked);
    }
    const target = {line:hint.line};
    if (record.revision) Object.assign(target, {revision:record.revision, via:"citation"});
    meta.append(link(uiText("Строка ") + hint.line, recordURL(record.id, target), "text-link"));
    row.append(identity, node("p", "", hint.purpose), meta);
    groups.get(hint.source).append(row);
  }
  return block;
}

function sourceSkills(record, api, keys) {
  const block = node("section", "env-block env-source-skills");
  block.append(node("h3", "", uiText("Навыки источников MCP")));
  for (const key of keys) {
    const item = node("div", "env-source-skill-group");
    item.dataset.sourceKey = key;
    item.append(node("h4", "", key));
    if (api && record.id) {
      mountTargetContextSkills(item, {
        api,
        target: {kind:"source", id:record.id, sourceKey:key},
        targetTitle: record.title || record.id,
        directionId: record.direction || "",
        root: record.root || "",
        vaultName: record.vaultName || "",
        compact: true,
      });
    }
    block.append(item);
  }
  return block;
}

function sourceView(record, api) {
  const {sources, objects} = record.environment.sections;
  const hints = record.environment.sourceContexts || [];
  const mcpKeys = mcpSourceKeys(record.environment);
  const view = node("div", "env-tab-content");
  if (!sources.trim()) view.append(node("p", "muted", uiText("Источники пока не указаны. Добавьте документы или ключи в редакторе.")));
  else section(view, record, uiText("Источники из карточки"), referenceText(sourceProse(sources, hints), {keepFences:true}));
  if (hints.length) view.append(sourceHints(record, hints));
  if (mcpKeys.length) view.append(sourceSkills(record, api, mcpKeys));
  section(view, record, uiText("Объекты"), objects);
  if (!environmentKeys(record.environment).length) return view;
  const external = node("details", "env-access");
  external.open = true;
  external.append(node("summary", "text-link", uiText("Внешние подключения")),
    node("p", "muted", uiText("Текущий доступ неизвестен. ИИ-клиент проверяет настройки, схему инструментов и чтение данных отдельно.")));
  const controls = node("div", "work-tools");
  controls.append(askButton(record, "check"), askButton(record, "change"),
    link(uiText("Подключения"), "#gateway?" + new URLSearchParams({environment:record.id}), "text-link"));
  external.append(controls);
  view.append(external);
  return view;
}

function rulesView(record) {
  const view = node("div", "env-tab-content");
  const {sections, projects} = record.environment;
  section(view, record, uiText("Назначение"), sections.purpose);
  section(view, record, uiText("Границы"), sections.scope);
  section(view, record, uiText("Сопоставление"), sections.matching);
  if (projects.length) view.append(node("h3", "", uiText("Проекты")), environmentLinks(projects, false));
  const check = sections.verification.split("\n").filter(line =>
    !projects.some(p => line === "- project: " + p.id || line.startsWith("- project: " + p.id + " ["))).join("\n");
  section(view, record, uiText("Связи и проверка"), check);
  if (!view.childElementCount) view.append(node("p", "muted", uiText("Правила пока не описаны.")));
  return view;
}

function renderAnalysis(view, record) {
  const {sections:s} = record.analysis;
  section(view, record, uiText("Вопрос"), s.question);
  section(view, record, uiText("Вывод"), s.conclusion, "env-conclusion");
  section(view, record, uiText("Основания"), s.evidence);
  section(view, record, uiText("Ограничения"), s.limitations);
  section(view, record, uiText("Следующая проверка"), s.next);
  if (![s.question, s.conclusion, s.evidence, s.limitations, s.next].some(text => text.trim())) {
    view.append(recordDocument(record, record.body, {link}, {omitTitle:record.title}));
  }
}

function savedView(record, api) {
  const view = node("div", "env-tab-content");
  const rows = record.environment.analyses;
  if (!rows.length) {
    view.append(node("p", "muted", uiText("Здесь появятся только сохранённые вами разборы. Ответы из чата автоматически не записываются.")));
  }
  for (const row of rows) {
    const fold = node("details", "env-result");
    const summary = node("summary", "", row.title);
    const detail = node("div", "env-result-detail");
    const open = link(uiText("Открыть разбор"), recordURL(row.id), "text-link");
    fold.append(summary, detail, open);
    view.append(fold);
    let loaded = false;
    fold.addEventListener("toggle", async () => {
      if (!fold.open || loaded) return;
      loaded = true;
      detail.replaceChildren(node("p", "muted", uiText("Загружаем разбор…")));
      try {
        const item = await api("record?" + new URLSearchParams({id:row.id}));
        if (item.id !== row.id || item.analysis?.environment?.id !== record.id) {
          detail.replaceChildren(notice(uiText("Связь изменилась. Откройте актуальную карточку.")));
          return;
        }
        detail.replaceChildren();
        renderAnalysis(detail, item);
      } catch (error) {
        loaded = false;
        detail.replaceChildren(notice(error.message));
      }
    });
    fold.open = rows.length === 1;
  }
  return view;
}

function tabs(record, panel, api, requested) {
  const count = record.environment.analyses.length;
  const panes = [
    ["sources", uiText("Источники"), () => sourceView(record, api)],
    ["saved", uiText("Разборы") + " · " + count, () => savedView(record, api)],
    ["rules", uiText("Правила"), () => rulesView(record)]
  ];
  const controls = node("div", "env-tabs");
  controls.setAttribute("role", "group");
  controls.setAttribute("aria-label", uiText("Разделы окружения"));
  const body = node("div", "env-tab-body");
  function choose(key) {
    for (const trigger of controls.children) trigger.setAttribute("aria-pressed", String(key === trigger.dataset.tab));
    const pane = panes.find(([id]) => id === key);
    body.replaceChildren(pane[2]());
  }
  for (const [id, label] of panes) {
    const control = button(label, "env-tab", () => choose(id));
    control.dataset.tab = id;
    controls.append(control);
  }
  panel.append(controls, body);
  choose(panes.some(([id]) => id === requested) ? requested : count ? "saved" : "sources");
}

export function showEnvironment(record, {api, nested}, params, header, panel, meta, full) {
  const info = record.environment || record.analysis;
  for (const warning of info?.warnings || record.warnings || []) panel.append(notice(warning));
  if (!info) return false;
  if (!nested) header.after(environmentNav("environments"));
  const back = recordURL(record.id);
  if (full) {
    meta.prepend(link(uiText("К карточке"), back, "text-link"));
    return false;
  }
  panel.classList.add("env-sheet");
  const actions = header.querySelector(".work-tools");
  const tools = node("details", "env-tools");
  const other = node("div", "work-tools");
  other.append(...actions.children, link(uiText("Полный текст"), recordURL(record.id, {view:"full"}), "text-link"),
    link(uiText("Исходник"), recordURL(record.id, {source:"1"}), "text-link"));
  tools.append(node("summary", "text-link", uiText("Действия с карточкой")), other);
  meta.append(tools);
  if (record.analysis) {
    if (info.environment) {
      meta.prepend(link(info.environment.title, recordURL(info.environment.id, {tab:"saved"}), "text-link"));
      actions.append(link(uiText("Подготовить вопрос"), recordURL(info.environment.id, {action:"question"}), "button button-primary"));
    }
    renderAnalysis(panel, record);
    return true;
  }
  const ask = askButton(record);
  const save = link(uiText("Записать разбор"), "#new/analysis?" + new URLSearchParams({environment:record.id}), "button button-secondary");
  save.prepend(icon("plus", 16));
  actions.append(save, ask);
  const scope = info.sections.scope;
  if (scope) header.firstElementChild.append(node("p", "env-scope", scope));
  tabs(record, panel, api, params.get("tab"));
  if (params.get("action") === "question") {
    if (!nested && location.hash.split("?")[0] === back) {
      const rest = new URLSearchParams(params);
      rest.delete("action");
      history.replaceState(history.state, "", back + (rest.size ? "?" + rest : ""));
    }
    openPrompt({root:record.root, record}, ask);
  }
  return true;
}
