import {english, uiText} from "../shared/i18n.js";
import {node, button, labelled, recordURL} from "../shared/dom.js";
import {isEnvironment, isAnalysis, userAliases, environmentsURL, ENVIRONMENT_MARKER, ANALYSIS_MARKER} from "../shared/environment.js";
import {noteTemplate, noteSections, mergeNoteSections, relationLine, analysisReference} from "./editor-markdown.js";
import {sourcePicker} from "./editor-sources.js";
import {contextRows} from "./source-context.js";

const environmentFields = [
  ["purpose", uiText("Назначение"), uiText("На какой вопрос вы хотите ответить?")],
  ["scope", uiText("Границы"), uiText("Что включить, что исключить, какой часовой пояс использовать")],
  ["sources", uiText("Источники"), uiText("Документы, ссылки и описания источников")],
  ["objects", uiText("Объекты"), uiText("Например, рейс R7 и бронь TR42")],
  ["matching", uiText("Сопоставление"), uiText("Как узнать один объект в разных источниках?")],
  ["verification", uiText("Связи и проверка"), uiText("Решения, ссылки и результаты последней проверки, если она была")]
];
const analysisFields = [
  ["question", uiText("Вопрос"), uiText("Что проверяли?")],
  ["conclusion", uiText("Вывод"), uiText("Что удалось установить?")],
  ["evidence", uiText("Основания"), uiText("Для каждого вывода укажите источник, строку или версию и дату наблюдения.")],
  ["limitations", uiText("Ограничения"), uiText("Что осталось неизвестным или противоречит выводу?")],
  ["next", uiText("Следующая проверка"), uiText("Как проверить предположение?")]
];

function fillFields(container, sections, settings, update) {
  const values = {};
  const {analysis, path, catalog, api} = settings;
  for (const [key, caption, placeholder] of analysis ? analysisFields : environmentFields) {
    const field = node("textarea");
    field.name = key;
    field.rows = key === "evidence" ? 5 : 2;
    field.placeholder = placeholder;
    field.value = sections.get(key);
    const label = labelled(caption, field);
    function change(value) {
      values[key] = value;
      update(sections.update(values));
    }
    if (["sources", "verification", "evidence"].includes(key)) {
      const group = node("div", "env-editor-group");
      const picker = sourcePicker({key, text:field, catalog, path, change, api});
      if (key === "evidence") group.append(label, picker);
      else {
        const details = node("details", "env-editor-text");
        const shown = picker.querySelectorAll(".env-editor-item, .env-context-form").length;
        details.open = field.value.split("\n").filter(line => line.trim()).length > shown && !picker.querySelector(".env-context-form");
        details.append(node("summary", "text-link", key === "sources" ?
          uiText("Изменить ссылки или добавить описание") : uiText("Другие связи и результаты проверки")), label);
        group.append(picker, details);
      }
      container.append(group);
    } else {
      field.addEventListener("input", () => change(field.value));
      container.append(label);
    }
  }
}

function mountNoteEditor(form, editor, {body, aliases}, settings) {
  form.classList.add("environment-editor");
  const properties = form.querySelector(".editor-property-fields");
  const names = node("details", "env-editor-names");
  names.append(node("summary", "text-link", uiText("Другие названия")), aliases.parentElement);
  properties.append(names);
  const fields = node("div", "env-editor-fields");
  const controls = node("div", "env-editor-modes");
  let writing = false;
  const structured = button(uiText("Поля"), "markdown-mode", () => { if (fields.hidden) show(false); });
  const raw = button(uiText("Markdown и предпросмотр"), "markdown-mode", () => {
    if (!fields.querySelector("input:invalid, select:invalid")) show(true);
    else form.reportValidity();
  });
  const hint = node("p", "muted", uiText("У заметки своя структура. Отредактируйте её в Markdown, сохраняя исходные разделы."));
  controls.append(structured, raw);
  if (settings.analysis) {
    const context = node("p", "env-editor-context");
    const source = node("strong");
    const path = node("span", "record-path");
    function showParent(parent) {
      source.textContent = parent ? uiText("Окружение") + " · " + parent.title : "";
      path.textContent = parent?.path || "";
    }
    showParent(settings.parent);
    body.addEventListener("input", () => {
      if (writing) return;
      const id = analysisReference(body.value);
      showParent(id && settings.catalog.find(record => isEnvironment(record) && record.id === id));
    });
    context.append(source, path);
    context.append(node("span", "muted", uiText("Сохраните только разрешённый итог. Не вставляйте секреты, полные журналы или код.")));
    form.append(context);
  }
  form.append(controls, hint, fields, editor);
  function refreshFields() {
    const sections = noteSections(body.value, settings.analysis);
    structured.hidden = !sections;
    hint.hidden = Boolean(sections);
    if (!sections) return false;
    fields.replaceChildren();
    fillFields(fields, sections, settings, value => {
      if (value === body.value) return;
      writing = true;
      try {
        body.value = value;
        body.dispatchEvent(new Event("input", {bubbles:true}));
      } finally { writing = false; }
    });
    return true;
  }
  function show(markdown) {
    const useRaw = markdown || !refreshFields();
    fields.hidden = useRaw;
    editor.hidden = !useRaw;
    structured.setAttribute("aria-pressed", String(!useRaw));
    raw.setAttribute("aria-pressed", String(useRaw));
    if (useRaw) fields.replaceChildren();
  }
  body.addEventListener("input", () => {
    if (writing) return;
    if (editor.hidden) show(false); // The shared conflict review may have applied a new file.
    else {
      structured.hidden = !noteSections(body.value, settings.analysis);
      hint.hidden = !structured.hidden;
    }
  });
  show(false);
}

function reconcileNote({key, base, draft, current}, analysis) {
  const value = key === "body" ? mergeNoteSections(base, draft, current, analysis) : null;
  if (value !== null) return {value};
  return {warning:uiText("Одно поле изменено с обеих сторон. В редакторе ваш черновик. Перенесите нужные изменения из файла перед сохранением.")};
}

export async function noteEditor(api, record, kind, params) {
  const analysis = record ? isAnalysis(record) : kind === "analysis";
  if (!analysis && !(record ? isEnvironment(record) : kind === "environment")) return null;
  const {records:catalog} = await api("workspace");
  const path = record?.path || "Notes/new.md";
  const relationId = record ? record.analysis?.environmentId : params.get(analysis ? "environment" : "project");
  const parent = relationId && /^[^\s\[\]]+$/.test(relationId) && catalog.find(item => item.id === relationId &&
    (analysis ? isEnvironment(item) : item.type === "project"));
  if (!record && analysis && !parent) throw Error(uiText("Откройте нужное окружение и выберите «Записать разбор»."));
  if (!record && !analysis && relationId && !parent) throw Error(uiText("Проект не найден. Проверьте ссылку и выберите проект заново."));
  const relation = parent ? relationLine(analysis ? "environment" : "project", path, parent) : "";
  const direction = params.get("direction") || parent?.direction || "";
  const heading = analysis ? (record ? uiText("Редактировать разбор") : uiText("Новый разбор")) :
    (record ? uiText("Редактировать окружение") : uiText("Новое окружение"));
  let mounted;
  return {
    path, heading, direction, body: noteTemplate(analysis, english, relation),
    cancel: parent ? recordURL(parent.id) : environmentsURL(direction),
    aliases(item) {
      if (record && !(analysis ? isAnalysis(item) : isEnvironment(item))) {
        throw Error(uiText("Изменился тип заметки. Скопируйте свой черновик и откройте карточку заново."));
      }
      return userAliases(item);
    },
    mount(form, editor, controls) {
      mounted = form;
      mountNoteEditor(form, editor, controls, {analysis, parent, catalog, path, api});
    },
    reconcile: change => reconcileNote(change, analysis),
    prepare(payload) {
      if (payload.aliases.includes(analysis ? ENVIRONMENT_MARKER : ANALYSIS_MARKER)) {
        throw Error(uiText("Это служебное название другого типа заметки. Удалите его из списка других названий."));
      }
      const marker = analysis ? ANALYSIS_MARKER : ENVIRONMENT_MARKER;
      payload.aliases = [marker, ...payload.aliases.filter(alias => alias !== marker)];
      if (!analysis) {
        // Unsafe input never enters the Markdown draft. Also guard direct submits
        // which bypass the browser's native constraint validation.
        const field = mounted?.querySelector(".env-context-form [aria-invalid=true]");
        if (field) throw Error(field.closest(".env-context-form").querySelector(".field-error").textContent);
        const external = mounted?.querySelector(".env-editor-external [aria-invalid=true]");
        if (external) throw Error(external.closest("label").querySelector(".field-error").textContent);
        const sections = noteSections(payload.body, false);
        if (!sections && mounted?.querySelector(".env-editor-external")) {
          throw Error(uiText("Проверьте разделы карточки. Для собственной разметки откройте Markdown и проверьте текст перед сохранением."));
        }
        const sources = sections?.get("sources");
        if (sources && sources !== noteSections(record?.body || "", false)?.get("sources")) {
          const invalid = contextRows(sources).find(row => row.problem);
          if (invalid) throw Error(invalid.problem[1]);
        }
      }
      if (analysis && !record && analysisReference(payload.body) !== parent.id) {
        throw Error(uiText("Сохраните в разделе связей одну ссылку на выбранное окружение."));
      }
    }
  };
}
