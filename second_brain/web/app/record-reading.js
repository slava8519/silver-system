import {obsidianOpenUrl} from "../shared/obsidian.js";
import {icon} from "../shared/icons.js";
import {uiText} from "../shared/i18n.js";
import {node, link, notice, recordURL} from "../shared/dom.js";
import {renderSourceLines, sourceTextLines} from "../shared/source-lines.js";
import {recordDocument, recordSection} from "../shared/record-document.js";
import {mountTargetContextSkills} from "../personalization/context-card.js";

const fields = {status: uiText("Статус"), projectStart: uiText("Согласованное начало"), due: uiText("Срок"), nextStep: uiText("Следующий шаг")};

export function recordActions(record, edit) {
  const {id, root, path, type} = record;
  const actions = [];
  if (type === "project") {
    const gantt = link(uiText("Гант проекта"), "#project-gantt/" + encodeURIComponent(id), "button button-primary");
    gantt.prepend(icon("chart", 16));
    actions.push(gantt);
  }
  if (type !== "markdown") {
    edit.prepend(icon("edit", 16));
    const map = link(uiText("Показать связи"), "#map?" + new URLSearchParams({id}), "button button-secondary");
    map.prepend(icon("map", 16));
    actions.push(edit, map);
  } else if (record.project_id) actions.push(link(uiText("К проекту"), recordURL(record.project_id), "text-link"));
  else if (record.direction) actions.push(link(uiText("К направлению"), recordURL(record.direction), "text-link"));
  if (root && path) {
    const obsidian = link(uiText("Открыть в Obsidian ↗"), obsidianOpenUrl({root, path}), "button button-secondary obsidian-open-link");
    obsidian.title = path;
    actions.push(obsidian);
  }
  return actions;
}

function fieldValue(record, key) {
  const value = record[key];
  if (!value) return node("span", "unknown-value", key === "projectStart" ? uiText("Не указано") : key === "nextStep" ? uiText("Не задан") : uiText("Не указан"));
  if (!record.fieldSources?.[key]) return node("span", "", value);
  const a = link(value, recordURL(record.id, {field: key}), "field-source");
  a.title = record.fieldSources[key].path + uiText(" · строка ") + record.fieldSources[key].line;
  return a;
}

export function recordFacts(record) {
  const facts = node("dl", "record-facts");
  const visible = record.type === "direction" ? {nextStep: fields.nextStep} : fields;
  for (const [key, caption] of Object.entries(visible)) {
    const wrap = node("div");
    const dd = node("dd");
    dd.append(fieldValue(record, key));
    wrap.append(node("dt", "", caption), dd);
    facts.append(wrap);
  }
  return facts;
}

export function showRecordText(main, record, params, panel, meta) {
  const selectedField = params.get("field");
  const requestedLine = record.resolvedLine || Number(params.get("line"));
  const outdated = !record.resolvedLine && params.has("revision") && params.get("revision") !== record.revision;
  const selectedLine = record.fieldSources?.[selectedField]?.line ||
    (!outdated && Number.isSafeInteger(requestedLine) && requestedLine > 0 && requestedLine <= sourceTextLines(record.raw).length
      ? requestedLine : null);
  if (outdated && (params.has("path") || params.has("via"))) {
    const current = record.id ? recordURL(record.id) : "#record?" + new URLSearchParams({path: record.path});
    panel.append(notice(uiText("Версия карточки не совпадает со ссылкой. Сверьте текст перед использованием.")),
      link(uiText("Открыть текущую версию"), current, "text-link"));
  } else if (outdated) panel.append(notice(uiText("Карточка изменилась после открытия обзора. Сверьте новую версию.")),
    link(uiText("Вернуться к обзору"), "#overview", "text-link"));
  if (selectedField && !selectedLine) panel.append(node("p", "muted", uiText("Поле сейчас не задано.")));
  const sourceBox = node("details", "record-source");
  sourceBox.open = Boolean(selectedLine) || params.get("source") === "1";
  const sourceSummary = node("summary", "text-link", uiText("Исходник") + (selectedLine ? uiText(" · строка ") + selectedLine : ""));
  sourceSummary.title = record.path;
  sourceBox.append(sourceSummary, node("p", "record-path", record.path));
  const sourceLines = renderSourceLines({raw: record.raw, path: record.path, selectedLine});
  const lines = sourceLines.element;
  function showSource() {
    if (sourceBox.open) sourceLines.populate();
  }
  showSource();
  sourceBox.addEventListener("toggle", showSource);
  sourceBox.append(lines);
  meta.append(sourceBox);
  if (record.body?.trim()) {
    const body = recordDocument(record, record.body, {link}, {omitTitle: record.title});
    body.hidden = sourceBox.open;
    sourceBox.addEventListener("toggle", () => { body.hidden = sourceBox.open; });
    panel.append(body);
  }
  if (!record.body && !record.aliases?.length && record.type !== "project") panel.append(node("p", "muted", uiText("Текст карточки пока пуст.")));
  if (selectedLine) {
    sourceLines.scrollToHighlight();
  } else if (params.get("section")) {
    const heading = recordSection(main, params.get("section"));
    if (heading) heading.scrollIntoView({block: "start"});
    else meta.append(node("p", "muted", uiText("Раздел «") + params.get("section") + uiText("» не найден.")));
  }
}

export async function mountRecordContextSkills(main, ctx, record, version, directionTitle = "") {
  if (!record || (record.type !== "project" && record.type !== "direction")) return;
  if (globalThis.document?.querySelector?.('meta[name="brain-vault"]')?.getAttribute?.("data-owner") === "0") return;
  if (ctx.getPageVersion && version !== ctx.getPageVersion()) return;
  await mountTargetContextSkills(main, {
    api: ctx.api,
    target: {kind: record.type, id: record.id},
    targetTitle: record.title || record.id,
    directionId: record.type === "project" ? (record.direction || "") : "",
    directionTitle,
    root: record.root || "",
    vaultName: record.vaultName || "",
    getPageVersion: ctx.getPageVersion,
    pageVersion: version,
  });
}
