import {uiText} from "../shared/i18n.js";
import {isConflictError} from "../shared/conflict.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {markdownEditor} from "../shared/markdown-editor.js";
import {dateText} from "../gantt/gantt-axis.js";
import {recordDocument} from "../shared/record-document.js";
import {updateByline, updateDocument} from "../shared/update-document.js";

// Each mounted workspace has its own vault-bound API. A desk can be
// redrawn by a sibling action or a Gantt refresh while the owner types.
const deskDrafts = new WeakMap();

function addByline(node, container, item, options) {
  const text = updateByline(item, options);
  if (text) container.append(node("small", "muted", text));
}

export function projectUpdatesPanel(ui, project, afterSave, {compact = false} = {}) {
  const panel = ui.node("section", "project-updates");
  panel.setAttribute("aria-label", project.type === "direction" ? uiText("Состояние и события направления") : uiText("Состояние и события проекта"));
  const {warnings, brief, desk, history} = projectUpdateSections(ui, project, afterSave, {compact});
  panel.append(...warnings, brief);
  if (desk) panel.append(desk);
  panel.append(history);
  return panel;
}

export function projectUpdateSections(ui, project, afterSave, {compact = false} = {}) {
  const {node, button, notice} = ui;
  const isDir = project.type === "direction";
  const current = project.projectUpdates;
  const warnings = (current.warnings || []).map(message => notice(message));
  const brief = node("section", "project-brief");
  const header = node("div", "project-updates-heading");
  const title = node("div", "project-update-meta");
  title.append(node("h2", "work-heading", uiText("Коротко")));
  if (current.brief?.text) addByline(node, title, current.brief, {summary:true, compact});
  header.append(title);
  if (afterSave) {
    const edit = button(uiText("Изменить"), "text-link", () => briefEditor(ui, project, edit, afterSave));
    header.append(edit);
  }
  brief.append(header);
  if (!current.brief?.text) brief.append(node("p", "empty-state", current.warnings?.length
    ? uiText("Сводка недоступна.")
    : isDir ? uiText("Сводка направления пока не записана.") : uiText("Сводка проекта пока не записана.")));
  else {
    brief.append(updateDocument(project, current.brief.text, ui));
    appendSources(ui, brief, current.brief);
  }
  const hasDraft = afterSave && deskDrafts.get(ui.api)?.has(project.id);
  const desk = isDir || current.desk?.length || hasDraft ? streamDeskPanel(ui, project, afterSave) : null;
  return {warnings, brief, desk, history: projectEvents(ui, project, {compact})};
}

function streamDeskPanel(ui, card, afterSave) {
  const {node, button, notice, api} = ui;
  const current = card.projectUpdates;
  const items = current.desk || [];
  const section = node("section", "stream-desk");
  section.append(node("h2", "work-heading", uiText("На столе")));
  const messages = node("div");
  messages.setAttribute("aria-live", "polite");
  if (!items.length) {
    section.append(node("p", "empty-state", uiText("На столе пока пусто.")));
  } else {
    const list = node("ul", "stream-desk-list");
    for (const item of items) {
      const li = node("li", "stream-desk-item");
      const row = node("div", "stream-desk-row");
      const content = node("div", "stream-desk-content");
      if (item.date) {
        const stamp = node("time", "project-event-date", dateText(item.date));
        stamp.dateTime = item.date;
        content.append(stamp);
      }
      content.append(recordDocument(card, item.text, ui));
      addByline(node, content, item);
      row.append(content);
      if (afterSave) {
        const tools = node("div", "stream-desk-actions");
        const runClose = async recordEvent => {
          if (section.inert) return;
          section.inert = true;
          messages.replaceChildren();
          try {
            const payload = {action: "close", id: card.id, revision: card.revision, recordEvent};
            if (item.entryId) payload.entryId = item.entryId;
            else payload.text = item.text;
            await api("stream/desk", payload);
            if (section.isConnected) await afterSave();
          } catch (error) {
            if (section.isConnected) messages.append(notice(error.message));
          } finally { section.inert = false; }
        };
        const done = button(uiText("Закрыть"), "text-link", () => runClose(true));
        done.title = uiText("Убрать со стола и записать в события");
        const drop = button(uiText("Убрать"), "text-link", () => runClose(false));
        drop.title = uiText("Убрать со стола без записи в события");
        tools.append(done, drop);
        row.append(tools);
      }
      li.append(row);
      appendSources(ui, li, item);
      list.append(li);
    }
    section.append(list);
  }
  if (afterSave) mountDeskEntry(ui, card, section, messages, afterSave);
  section.append(messages);
  return section;
}

function mountDeskEntry({node, api, notice}, card, section, messages, afterSave) {
  const drafts = deskDrafts.get(api) || new Map();
  deskDrafts.set(api, drafts);
  const draft = drafts.get(card.id) || {text: ""};
  const form = node("form", "stream-desk-form");
  const input = node("input");
  input.type = "text";
  input.maxLength = 2400;
  input.required = true;
  input.placeholder = uiText("Добавить пункт «На столе»…");
  input.setAttribute("aria-label", uiText("Новый пункт «На столе»"));
  const submit = node("button", "button button-secondary", uiText("Добавить"));
  submit.type = "submit";
  form.append(input, submit);
  section.append(form);
  function remember() {
    draft.text = input.value;
    if (draft.text) drafts.set(card.id, draft);
    else drafts.delete(card.id);
  }
  function sync() {
    input.value = draft.text;
    section.inert = input.readOnly = submit.disabled = Boolean(draft.pending);
  }
  // Only keep a reference to the current panel during a write.
  const target = {section, messages, sync, afterSave};
  if (draft.pending) draft.pending = target;
  sync();
  input.addEventListener("input", remember);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || section.inert || draft.pending) return;
    remember();
    draft.pending = target;
    sync();
    messages.replaceChildren();
    try {
      await api("stream/desk", {action: "add", id: card.id, revision: card.revision, text});
      drafts.delete(card.id);
      draft.text = "";
      if (draft.pending.section.isConnected) await draft.pending.afterSave();
    } catch (error) {
      const current = draft.pending;
      if (current.section.isConnected) current.messages.append(notice(
        (draft.text ? "" : uiText("Сохранено. Не удалось обновить страницу. ")) + error.message));
    } finally {
      const current = draft.pending;
      delete draft.pending;
      current.sync();
    }
  });
}

function appendSources({node, link}, parent, entry) {
  if (!entry.sources?.length) return;
  const sources = node("div", "project-sources");
  for (const source of entry.sources) {
    const evidence = node("details", "project-source");
    const title = source.path.split("/").pop();
    const archived = source.path.startsWith("Sources/Originals/");
    const label = archived ? uiText("Оригинал") : title.replace(/\.md$/i, "");
    const summary = node("summary", "", label + uiText(" · строка ") + source.line);
    summary.title = source.path;
    evidence.append(summary);
    if (source.quote) evidence.append(node("blockquote", "", source.quote));
    if (source.sectionState === "legacy") evidence.append(node("small", "", uiText("Строка совпала. Исходный раздел в прежней ссылке не записан.")));
    if (source.available === false) {
      evidence.append(node("small", "", uiText("Источник изменился или недоступен.")));
      if (source.reviewRecordId) {
        evidence.append(link(uiText("Открыть карточку для сверки"), "#record/" + encodeURIComponent(source.reviewRecordId) + "?view=full", "text-link"),
          node("small", "", uiText("После сверки укажите в Codex путь, строку и цитату. Если у записи несколько оснований, попросите сохранить остальные.")));
      }
    } else if (/^\/(?:original|source)\//.test(source.href || "")) {
      evidence.append(link(archived ? uiText("Открыть полный оригинал") : uiText("Открыть источник"), source.href, "text-link"));
    }
    sources.append(evidence);
  }
  parent.append(sources);
}

export function projectEvents(ui, project, {includeArchived = false, compact = false} = {}) {
  const {node, button, link, notice, api} = ui;
  const current = project.projectUpdates;
  const history = node("section", "project-history");
  history.append(node("h2", "work-heading", compact ? uiText("История") : uiText("История событий")));
  const events = node("ol", "project-event-list");
  function appendEvents(rows) {
    for (const row of rows) {
      const li = node("li");
      const stamp = node(row.date ? "time" : "small", "project-event-date", dateText(row.date));
      if (row.date) stamp.dateTime = row.date;
      const location = row.archiveId ? {type:"markdown", path:row.path, vaultName:project.vaultName} : project;
      const meta = node("div", "project-update-meta");
      meta.append(stamp);
      addByline(node, meta, row, {compact});
      li.append(meta, updateDocument(location, row.text, ui, {eventDate: row.date}));
      appendSources(ui, li, row);
      if (row.archiveId) {
        const label = uiText("Архив · строка ") + row.line;
        li.append(link(label, "#record?" + new URLSearchParams({path:row.path, line:row.line}), "text-link"));
      }
      events.append(li);
    }
  }
  appendEvents(current.events);
  history.append(events);
  if (!current.total) history.append(node("p", "empty-state", current.warnings?.length
    ? uiText("Нет доступных записей.") : uiText("Событий пока нет.")));
  const messages = node("div");
  if (events.children.length < current.total) {
    const more = button(uiText("Показать ещё"), "text-link pager-more", async () => {
      more.disabled = true;
      messages.replaceChildren();
      try {
        const params = new URLSearchParams({id: project.id, offset: String(events.children.length), limit: "5"});
        if (!includeArchived) params.set("includeArchived", "0");
        const page = await api("project-updates?" + params);
        if (!more.isConnected) return;
        if (page.revision !== project.revision) {
          messages.append(notice(uiText("Карточка изменилась. Обновите страницу, чтобы открыть актуальную историю.")));
          return;
        }
        appendEvents(page.events);
        more.hidden = events.children.length >= page.total;
      } catch (error) {
        messages.append(notice(error.message));
      } finally {
        more.disabled = false;
      }
    });
    history.append(more, messages);
  }
  if (current.archives?.length) {
    const archives = node("section", "project-archives");
    const isDir = project.type === "direction";
    archives.append(node("h3", "", isDir ? uiText("Архив по месяцам") : uiText("Архив по кварталам")));
    const list = node("ul");
    for (const archive of current.archives) {
      const item = node("li");
      const open = link(archive.period || archive.quarter, "#record?" + new URLSearchParams({path:archive.path}), "text-link");
      open.title = archive.path;
      item.append(open);
      list.append(item);
    }
    archives.append(list);
    history.append(archives);
  }
  return history;
}

export function projectArchiveControl({node, button, notice, api, counted}, project, refresh) {
  const control = node("section", "project-archive-control");
  const result = node("div", "project-archive-preview");
  result.setAttribute("aria-live", "polite");
  const endpoint = "project-history/archive";
  const preview = button(uiText("Архивировать историю"), "button button-secondary", async () => {
    preview.disabled = true;
    result.replaceChildren();
    try {
      const plan = await api(endpoint + "?" + new URLSearchParams({id:project.id}));
      if (!control.isConnected) return;
      result.append(node("p", "", uiText("К переносу в архив — ") + counted(plan.moved, [uiText("запись"), uiText("записи"), uiText("записей")]) + "."));
      if (plan.skippedLinks) {
        result.append(node("p", "", uiText("Останутся в карточке из-за ссылок или якорей — ") +
          counted(plan.skippedLinks, [uiText("запись"), uiText("записи"), uiText("записей")]) + "."));
      }
      if (plan.archives.length) {
        const list = node("ul");
        for (const archive of plan.archives) {
          list.append(node("li", "", (archive.period || archive.quarter) + " · " + counted(archive.entries, [uiText("запись"), uiText("записи"), uiText("записей")])));
        }
        result.append(list);
      }
      const apply = button(uiText("Подтвердить перенос"), "button button-primary", async () => {
        apply.disabled = cancel.disabled = true;
        try {
          const saved = await api(endpoint, {id:project.id, revision:plan.revision, asOf:plan.asOf});
          if (!control.isConnected) return;
          if (!saved.applied) throw new Error(uiText("Проверьте актуальный предпросмотр."));
          await refresh();
        } catch (error) {
          if (!control.isConnected) return;
          result.replaceChildren(notice(error.message));
          preview.disabled = false;
          preview.focus();
        }
      });
      apply.disabled = !plan.moved;
      const cancel = button(uiText("Отмена"), "text-link", () => {
        result.replaceChildren();
        preview.disabled = false;
        preview.focus();
      });
      result.append(apply, cancel);
      (apply.disabled ? cancel : apply).focus();
    } catch (error) {
      result.append(notice(error.message));
      preview.disabled = false;
    }
  });
  control.append(preview, result);
  return control;
}

function briefEditor(ui, project, trigger, afterSave) {
  if (editorDialogOpen()) return;
  const {node, button, api, notice} = ui;
  const form = node("form", "project-brief-editor dialog-form");
  const input = node("textarea");
  input.maxLength = 2400;
  input.required = true;
  input.placeholder = uiText("Итог. • Сделано: … • Дальше: …");
  input.value = project.projectUpdates.brief?.text || "";
  const messages = node("div");
  const save = node("button", "button button-primary", uiText("Сохранить"));
  save.type = "submit";
  const actions = node("div", "work-tools");
  actions.append(save, button(uiText("Отменить"), "button button-secondary", () => dialog.requestClose()));
  const isDir = project.type === "direction";
  form.append(markdownEditor(ui, input, {
    label: isDir ? uiText("Коротко о направлении · одна строка до 2400 символов") : uiText("Коротко о проекте · одна строка до 2400 символов"),
    inlineOnly:true}),
    actions, messages);
  const dialog = openEditorDialog({
    title: isDir ? uiText("Редактировать сводку направления") : uiText("Редактировать сводку проекта"),
    context:project.title, trigger, content:form, size:"full", initialFocus:input, isBusy:() => save.disabled});
  let revision = project.revision;
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (save.disabled) return;
    form.inert = save.disabled = true;
    messages.replaceChildren();
    try {
      await api("project-brief", {id:project.id, revision, text:input.value.trim()});
      if (form.isConnected) {
        dialog.close();
        await afterSave();
      }
    } catch (error) {
      if (!form.isConnected) return;
      messages.append(notice(error.message));
      if (isConflictError(error)) {
        try {
          const fresh = await api("project-updates?" + new URLSearchParams({id: project.id, limit: "1"}));
          messages.append(node("p", "", uiText("Текущая сводка: ") + (fresh.brief?.text || uiText("пока не записана"))));
          revision = fresh.revision;
          save.textContent = uiText("Сохранить после сверки");
        } catch (readError) { messages.append(notice(readError.message)); }
      }
    } finally {
      if (!form.isConnected) dialog.close();
      form.inert = save.disabled = false;
    }
  });
}
