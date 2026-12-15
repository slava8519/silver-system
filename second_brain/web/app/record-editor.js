import {uiText} from "../shared/i18n.js";
import {randomRequestId} from "../shared/api.js";
import {button, labelled, link, node, notice, option, pageHead, recordURL} from "../shared/dom.js";
import {documentForm} from "../shared/document-form.js";
import {markdownEditor} from "../shared/markdown-editor.js";
import {canonicalProjectStatuses} from "../shared/project-status.js";
import {recordDocument} from "../shared/record-document.js";
import {noteEditor} from "../environments/editor.js";

const typeNames = {direction: uiText("Направление"), project: uiText("Проект"), note: uiText("Заметка")};
const fields = {status: uiText("Статус"), projectStart: uiText("Согласованное начало"), due: uiText("Срок"), nextStep: uiText("Следующий шаг")};

export async function editPage(main, ctx, id, kind, params, version, trigger) {
  const {api, go, refreshAfterEdit, getPageVersion} = ctx;
  const read = () => api("record?" + new URLSearchParams({id}));
  const [context, record] = await Promise.all([api("workspace/context?directions=1"), id ? read() : null]);
  const note = await noteEditor(api, record, kind, params);
  if (version !== getPageVersion() || (trigger && !trigger.isConnected)) return;
  const form = node("form", "work-panel work-editor");
  const properties = node("div", "editor-property-fields");
  if (record && !note) {
    const details = node("details", "editor-properties");
    details.append(node("summary", "", uiText("Свойства карточки")), properties);
    form.append(details);
    properties.addEventListener("invalid", () => { details.open = true; }, true);
  } else {
    if (!record) main.replaceChildren(pageHead(context.name, note?.heading || uiText("Новая карточка")), form);
    form.append(properties);
  }
  const type = node("select");
  for (const [k, v] of Object.entries(typeNames)) type.append(option(k, v));
  type.value = note ? "note" : record?.type || kind || "note";
  if (!type.value) type.value = "note";
  type.disabled = Boolean(id);
  const controls = {};
  function input(key, caption, tag = "input", parent = properties) {
    const field = node(tag);
    field.name = key;
    controls[key] = field;
    parent.append(labelled(caption, field));
    return field;
  }
  const title = input("title", uiText("Название"));
  title.required = true;
  if (!note) {
    properties.classList.add("card-properties");
    properties.append(labelled(uiText("Тип карточки"), type));
  }
  const area = input("direction", uiText("Направление"), "select");
  area.append(option("", uiText("Без направления")), ...context.directions.map(r => option(r.id, r.title)));
  const initialDir = record ? record.direction : note?.direction || params.get("direction");
  if (initialDir && !context.directions.some(r => r.id === initialDir)) area.append(option(initialDir, uiText("Направление не найдено · ") + initialDir));
  const aliases = input("aliases", uiText("Другие названия (по одному в строке)"), "textarea");
  aliases.rows = 2;
  if (!note && !record) {
    const more = node("details", "card-aliases");
    const field = aliases.parentElement;
    const caption = field.firstElementChild;
    const summary = node("summary", "", caption.textContent);
    caption.className = "sr-only";
    more.append(summary, field);
    properties.append(more);
  }
  const meta = node("div", "editor-metadata");
  const statusList = node("datalist");
  statusList.id = "project-status-list";
  for (const item of canonicalProjectStatuses()) statusList.append(option(item.value, item.label));
  for (const [key, caption] of Object.entries(fields)) {
    const field = input(key, caption, "input", meta);
    if (key === "projectStart") field.type = "date";
    if (key === "status") {
      field.setAttribute("list", statusList.id);
      field.placeholder = uiText("active, planned, on_hold, done…");
    }
  }
  meta.append(statusList);
  properties.append(meta);
  function syncType() {
    const isDir = type.value === "direction";
    const isProj = type.value === "project";
    area.parentElement.hidden = isDir;
    meta.hidden = !isProj && !isDir;
    for (const key of Object.keys(fields)) {
      controls[key].parentElement.hidden = isDir && key !== "nextStep";
    }
  }
  type.addEventListener("change", syncType);
  syncType();
  const body = node("textarea");
  body.name = "body";
  controls.body = body;
  const editor = markdownEditor({node, button}, body, {label: uiText("Текст карточки"), render: text =>
    recordDocument(record || note || {}, text, {link})});
  if (!note) form.append(editor);
  function valuesOf(item) {
    const names = note ? note.aliases(item) : item.aliases;
    return Object.fromEntries(Object.keys(controls).map(key => {
      const value = key === "aliases" ? names?.join("\n") : item[key];
      return [key, String(value ?? "").replace(/\r\n?/g, "\n")];
    }));
  }
  const initial = valuesOf(record || {direction: initialDir, body: note?.body});
  for (const [key, field] of Object.entries(controls)) field.value = initial[key];
  note?.mount(form, editor, controls);
  let requestId = randomRequestId(), sentSignature;
  documentForm({node, button, notice}, {form, fields: controls, original: record, valuesOf,
    read: record && read,
    reconcile: note?.reconcile,
    dialog: record && {title: note?.heading || uiText("Редактировать карточку"), context: record.title,
      initialFocus: note ? title : body, trigger, size: "full"},
    cancel: !record && link(uiText("Отменить"), note?.cancel || "#records", "button button-secondary"),
    save(values, baseline, revision) {
      const payload = {title: values.title.trim(), body: values.body, aliases: values.aliases.split("\n").map(v => v.trim()).filter(Boolean),
        direction: type.value === "direction" ? null : values.direction || null};
      note?.prepare(payload);
      if (type.value === "project") for (const key of Object.keys(fields)) payload[key] = values[key].trim() || null;
      else if (type.value === "direction") payload.nextStep = values.nextStep.trim() || null;
      if (record) {
        for (const key of Object.keys(payload)) if (values[key] === baseline[key]) delete payload[key];
        return api("records/edit", {...payload, id, revision});
      }
      payload.type = type.value;
      const signature = JSON.stringify(payload);
      if (sentSignature && sentSignature !== signature) requestId = randomRequestId();
      sentSignature = signature;
      return api("records/create", {...payload, requestId});
    },
    onSaved(saved) {
      if (type.value === "direction") ctx.refreshAreas?.();
      return record ? refreshAfterEdit(saved) : go(recordURL(saved.id));
    }
  });
}
