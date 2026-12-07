import {uiText} from "../shared/i18n.js";
import {button, counted, labelled, link, node, notice, pageHead, recordURL, section} from "../shared/dom.js";
import {obsidianOpenUrl} from "../shared/obsidian.js";
import {renderSourceLines} from "../shared/source-lines.js";
import {editorDialogOpen} from "../shared/editor-dialog.js";
import {recordDocument, recordSection} from "../shared/record-document.js";
import {projectArchiveControl, projectEvents, projectUpdatesPanel} from "../overview/project-updates.js";
import {editPage} from "./record-editor.js";

export {editPage};

const typeNames = {direction: uiText("Направление"), project: uiText("Проект"), note: uiText("Заметка")};
const fields = {status: uiText("Статус"), projectStart: uiText("Согласованное начало"), due: uiText("Срок"), nextStep: uiText("Следующий шаг")};

function fieldValue(record, key) {
  const value = record[key];
  if (!value) return node("span", "unknown-value", key === "projectStart" ? uiText("Не указано") : key === "nextStep" ? uiText("Не задан") : uiText("Не указан"));
  if (!record.fieldSources?.[key]) return node("span", "", value);
  const a = link(value, recordURL(record.id, {field: key}), "field-source");
  a.title = record.fieldSources[key].path + uiText(" · строка ") + record.fieldSources[key].line;
  return a;
}

function recordFacts(record) {
  const facts = node("dl", "record-facts");
  for (const [key, caption] of Object.entries(fields)) {
    const wrap = node("div");
    const dd = node("dd");
    dd.append(fieldValue(record, key));
    wrap.append(node("dt", "", caption), dd);
    facts.append(wrap);
  }
  return facts;
}

function showRecordText(main, record, params, panel, meta) {
  const selectedField = params.get("field");
  const requestedLine = record.resolvedLine || Number(params.get("line"));
  const outdated = !record.resolvedLine && params.has("revision") && params.get("revision") !== record.revision;
  const selectedLine = record.fieldSources?.[selectedField]?.line ||
    (!outdated && Number.isSafeInteger(requestedLine) && requestedLine > 0 && requestedLine <= record.raw.split(/\r?\n/).length
      ? requestedLine : null);
  if (outdated) panel.append(notice(uiText("Карточка изменилась после открытия обзора. Сверьте новую версию.")),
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

async function loadRecordRelations(main, ctx, record, id, version, areaLine) {
  const {api, getPageVersion} = ctx;
  if (!record.direction && record.type !== "direction") return;
  const mapURL = "#map?" + new URLSearchParams({id});
  if (record.type !== "direction") {
    const area = link(uiText("Открыть направление"), recordURL(record.direction), "text-link");
    areaLine.append(area);
    const context = await api("workspace/context?directions=1").catch(() => null);
    if (version !== getPageVersion() || !context) return;
    const direction = context.directions.find(item => item.id === record.direction);
    if (direction) area.textContent = direction.title;
    else area.replaceWith(uiText("Направление не найдено"));
    return;
  }
  const related = section(uiText("Связанные карточки"));
  const shortcuts = node("div", "work-tools");
  shortcuts.append(link(uiText("Создать карточку"), "#new/project?" + new URLSearchParams({direction: id}), "button button-primary"),
    link(uiText("Люди направления"), "#people?" + new URLSearchParams({direction: id}), "text-link"));
  related.append(shortcuts);
  main.append(related);
  const context = await api("map?" + new URLSearchParams({action: "focus", id})).catch(() => null);
  if (version !== getPageVersion()) return;
  if (!context) { related.prepend(link(uiText("Открыть карту связей"), mapURL, "text-link")); return; }
  const links = node("div", "record-list");
  for (const group of context.groups) {
    for (const child of group.items) {
      if (!child.missing && (child.type === "project" || child.type === "note")) {
        links.append(link(child.title, recordURL(child.id), "list-row record-row text-link"));
      }
    }
  }
  const count = context.groups.reduce((sum, group) => sum + group.total, 0);
  if (count > links.childElementCount) links.append(link(uiText("Все связи · ") + count, mapURL, "list-row record-row text-link"));
  if (!count) links.append(node("p", "empty-state", uiText("Связанных карточек пока нет.")));
  shortcuts.before(links);
}

export async function recordPage(main, ctx, recordId, params, version, openEditor = false) {
  const {api, go, render, getPageVersion} = ctx;
  const selector = recordId ? {id: recordId} : {path: params.get("path"), short: params.get("short") || ""};
  const full = params.get("view") === "full" || params.get("source") === "1" ||
    ["line", "field", "section", "revision"].some(key => params.has(key));
  if (!full) selector.view = "current";
  if (recordId && params.has("revision") && /^[1-9]\d*$/.test(params.get("line") || "")) {
    selector.revision = params.get("revision");
    selector.line = params.get("line");
  }
  const record = await api("record?" + new URLSearchParams(selector));
  const id = record.id;
  if (version !== getPageVersion()) return;
  const destination = {person: "#person/", plan: "#plan/", report_issue: "#reports/issue?id=", weekly_review: "#reports/issue?id="}[record.type];
  if (destination) {
    history.replaceState(history.state, "", destination + encodeURIComponent(id));
    return render();
  }
  const actions = [];
  const edit = button(uiText("Редактировать"), "button button-secondary", () => openCardEditor());
  edit.dataset.editDocument = "";
  async function openCardEditor() {
    if (edit.disabled || editorDialogOpen()) return;
    edit.disabled = true;
    try { await editPage(main, ctx, id, null, params, version, edit); }
    catch (error) { if (edit.isConnected) edit.after(notice(error.message)); }
    finally { edit.disabled = false; }
  }
  if (record.root && record.path) {
    const obsidianHref = obsidianOpenUrl({root: record.root, path: record.path});
    const obsidianLink = link(uiText("Открыть в Obsidian ↗"), obsidianHref, "button button-secondary obsidian-open-link");
    obsidianLink.title = record.path;
    actions.push(obsidianLink);
  }
  if (record.type !== "markdown") actions.push(link(uiText("Показать связи"), "#map?" + new URLSearchParams({id}), "text-link"), edit);
  if (record.type === "markdown" && record.project_id) actions.push(link(uiText("К проекту"), recordURL(record.project_id), "text-link"));
  else if (record.type === "markdown" && record.direction) actions.push(link(uiText("К направлению"), recordURL(record.direction), "text-link"));
  if (record.type === "project") actions.unshift(link(uiText("Гант проекта"), "#project-gantt/" + encodeURIComponent(id), "button button-primary"));
  const header = pageHead((typeNames[record.type] || "Markdown") + " · " + record.vaultName, record.title, ...actions);
  header.classList.add("record-head");
  main.replaceChildren(header);
  const panel = node("section", "work-panel record-panel");
  const meta = node("div", "record-meta");
  panel.append(meta);
  const areaLine = node("p", "muted");
  if (record.type !== "direction" && record.type !== "markdown") {
    areaLine.textContent = record.direction ? uiText("Направление · ") : uiText("Без направления");
    meta.append(areaLine);
  }
  if (record.aliases?.length) meta.append(node("p", "muted", uiText("Другие названия · ") + record.aliases.join(", ")));
  const isStream = record.type === "project" || record.type === "direction";
  if (isStream) {
    meta.append(full
      ? link(record.type === "direction" ? uiText("К рабочему столу") : uiText("К сводке проекта"), recordURL(id), "text-link")
      : link(uiText("Полный текст и история"), recordURL(id, {view: "full"}), "text-link"));
    const ui = {node, button, link, notice, api, labelled, counted};
    if (!full) {
      panel.append(projectUpdatesPanel(ui, record, () => go(recordURL(id))));
    } else {
      for (const warning of record.projectUpdates.warnings || []) panel.append(notice(warning));
      const history = node("details", "project-full-history");
      history.append(node("summary", "text-link", uiText("Хронология событий · ") + record.projectUpdates.total),
        projectEvents(ui, record, true));
      panel.append(history, projectArchiveControl(ui, record, render));
    }
    if (record.type === "project") {
      panel.append(recordFacts(record));
    } else if (record.nextStep) {
      const facts = node("dl", "record-facts");
      const wrap = node("div");
      const dd = node("dd");
      dd.append(fieldValue(record, "nextStep"));
      wrap.append(node("dt", "", fields.nextStep), dd);
      facts.append(wrap);
      panel.append(facts);
    }
  }
  main.append(panel);
  if (!isStream || full) showRecordText(main, record, params, panel, meta);
  if (openEditor && edit.isConnected) await openCardEditor();
  await loadRecordRelations(main, ctx, record, id, version, areaLine);
}
