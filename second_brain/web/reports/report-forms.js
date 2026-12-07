import {uiText} from "../shared/i18n.js";
import {documentForm} from "../shared/document-form.js";
import {createReportEditor} from "./report-draft-store.js";
import {sourceList} from "./report-source-list.js";
import {issueForm} from "./report-issue-form.js";

export {sourceList, issueForm};

export async function templateForm(view, ui, vault, params, trigger) {
  const {node, route, get} = ui;
  const id = params.get("id"), version = params.get("version");
  const current = id ? await get("template", {id}) : null;
  const selected = version && Number(version) !== current?.version ? await get("template", {id, version}) : current;
  if (!view.isConnected) return;
  const e = createReportEditor(ui, view, vault, current ? "" : uiText("Новый шаблон"), ["template", id, version]);
  if (current) e.form.append(node("p", "report-meta", uiText("Основа — версия ") + selected.version + uiText(". Текущая версия — ") + current.version + "."));
  const title = e.field("title", uiText("Название шаблона"), "input", selected?.title, true);
  const audience = e.field("audience", uiText("Для кого предназначен отчёт"), "input", selected?.audience);
  const guidance = e.field("guidance", uiText("Правила отбора и подачи"), "textarea", selected?.guidance);
  guidance.input.rows = guidance.input.value.length > 900 ? 12 : 5;
  const body = e.field("body", uiText("Структура текста в Markdown"), "textarea", selected?.body, true);
  body.input.rows = 10;
  e.form.append(title.label, audience.label, guidance.label, body.label);
  const target = saved => route("template", {id: saved.id, version: saved.version});
  const fields = {title: title.input, audience: audience.input, guidance: guidance.input, body: body.input};
  if (current) {
    documentForm(ui, {form: e.form, fields, original: current, read: () => get("template", {id}),
      valuesOf: item => Object.fromEntries(Object.keys(fields).map(key => [key, String(item[key] ?? "").replace(/\r\n?/g, "\n")])),
      save: (values, baseline, revision) => ui.api("reports/template", {...values, id, revision}),
      onSaved: saved => ui.go(target(saved)), saveLabel: uiText("Сохранить новую версию"),
      dialog: {title: uiText("Новая версия шаблона"), context: selected.title, trigger, initialFocus: body.input, size: "full"}
    });
  } else {
    e.finish(uiText("Создать шаблон"), "template", () => Object.fromEntries(
      Object.entries(fields).map(([key, field]) => [key, field.value])), target);
  }
}

export async function seriesForm(view, ui, vault, params) {
  const {option, all, route, node, cadenceNames} = ui;
  const templates = await all("templates");
  if (!view.isConnected) return;
  const e = createReportEditor(ui, view, vault, uiText("Новая серия"), ["series", params.toString()]);
  const title = e.field("title", uiText("Название серии"), "input", "", true);
  const template = e.field("templateId", uiText("Шаблон выпусков"), "select", "", true);
  ui.fillTemplateOptions(template.input, templates);
  template.input.value = e.draft?.fields.templateId || params.get("template") || templates[0]?.id || "";
  const cadence = e.field("cadence", uiText("Периодичность"), "select", "", true);
  Object.entries(cadenceNames).forEach(([key, name]) => cadence.input.append(option(key, name)));
  cadence.input.value = e.draft?.fields.cadence || "weekly";
  const start = e.field("start", uiText("Начало первого периода"), "input", "", true);
  start.input.type = "date";
  const row = node("div", "report-fields-row"); row.append(cadence.label, start.label);
  e.form.append(title.label, template.label, row, node("p", "report-meta", uiText("После сохранения серии можно подготовить первый выпуск или скопировать запрос для настройки расписания в Codex.")));
  e.finish(uiText("Создать серию"), "series", () => ({title: title.input.value, templateId: template.input.value, cadence: cadence.input.value, start: start.input.value}),
    saved => route("series-detail", {id: saved.id}));
}
