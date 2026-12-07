import {uiText} from "./workspace-language.js";
import {createReportEditor} from "./report-draft-store.js";
import {sourceList} from "./report-source-list.js";

const secondary = "button button-secondary";

function restoreIssueSelection(draft, templates, initialId, hasSeries, params) {
  let selection = draft?.selection;
  const oneOff = draft?.oneOff;
  if (!selection && draft?.version) {
    // Older drafts stored the last loaded version separately from the selected ID.
    const current = templates.find(row => row.id === initialId);
    const foreignRevision = templates.some(row => row.id !== initialId && row.revision === draft.revision)
      || (oneOff?.revision && oneOff.revision === draft.revision && oneOff.templateId !== initialId);
    if (!foreignRevision && current && draft.version <= current.version) {
      selection = {templateId: initialId, version: draft.version, revision: draft.revision};
    } else if (!hasSeries && oneOff?.templateId === initialId) {
      selection = oneOff;
    }
  }
  if (!selection && params.get("template") === initialId && !hasSeries) {
    selection = {templateId: initialId, version: params.get("version")};
  }
  return selection;
}

async function selectIssueTemplate(state, ctx, first = false, retry = false) {
  const {view, ui, e, params, templates, seriesList, seriesField, templateField, start, end, asOf, body, dates, dateSummary, periodNote, instructions, ruleHeading, rules} = ctx;
  const {node, get, route, period, link} = ui;
  const seq = ++state.token, previous = state.template, previousSeries = state.series;
  state.loading = true;
  state.template = null;
  rules.replaceChildren();
  ruleHeading.textContent = uiText("Загрузка правил шаблона…");
  state.series = seriesList.find(row => row.id === seriesField.input.value) || null;
  templateField.input.disabled = Boolean(state.series);
  if (state.series) {
    if (!previousSeries && !(first && e.draft?.fields.seriesId)) {
      state.oneOff = {...state.selection, templateId: templateField.input.value, start: start.input.value, end: end.input.value};
    }
    templateField.input.value = state.series.templateId;
    if (!(first && e.draft)) {
      start.input.value = state.series.nextStart || "";
      end.input.value = state.series.nextEnd || "";
    }
  } else if (previousSeries) {
    templateField.input.value = state.oneOff?.templateId || params.get("template") || templates[0]?.id || "";
    start.input.value = state.oneOff?.start || "";
    end.input.value = state.oneOff?.end || "";
  }
  const id = templateField.input.value;
  const saved = first || retry ? state.selection : !state.series && previousSeries ? state.oneOff : null;
  state.selection = saved?.templateId === id
    ? {templateId: id, version: saved.version, revision: saved.revision}
    : {templateId: id};
  if (previous && body.input.value === previous.body) {
    body.input.value = "";
    body.input.dispatchEvent(new Event("input"));
  }
  dates.open = Boolean(state.series || start.input.value || end.input.value || asOf.input.value);
  dateSummary.textContent = state.series ? uiText("Период серии · ") + period(start.input.value, end.input.value) : uiText("Период отчёта и дата проверки данных");
  periodNote.replaceChildren();
  if (state.series && (start.input.value !== state.series.nextStart || end.input.value !== state.series.nextEnd)) {
    const browse = link(uiText("Посмотреть выпуски серии"), route("series-detail", {id: state.series.id}), "text-link");
    browse.target = "_blank"; browse.rel = "noopener";
    periodNote.append(uiText("У серии уже другой очередной период. В черновике сохранены прежние даты. "), browse);
  }
  start.input.readOnly = end.input.readOnly = Boolean(state.series);
  try {
    const next = await get("template", state.selection.version ? {id, version: state.selection.version} : {id});
    if (seq !== state.token || !view.isConnected) return;
    state.template = next;
    state.selection = {templateId: id, version: next.version, revision: state.selection.revision || next.revision};
    if (!body.input.value) {
      body.input.value = next.body; body.input.dispatchEvent(new Event("input"));
    }
    rules.replaceChildren(node("p", "report-value", next.audience), node("p", "report-value", next.guidance));
    if (state.selection.revision !== next.revision) {
      instructions.open = true;
      rules.append(ui.notice(uiText("Файл шаблона изменился после начала работы. Сверьте текущие правила с текстом черновика.")),
        ui.button(uiText("Использовать проверенные правила"), secondary, () => {
          state.selection = {...state.selection, revision: next.revision};
          rules.replaceChildren(node("p", "report-value", next.audience), node("p", "report-value", next.guidance));
          e.form.dispatchEvent(new Event("change"));
        }));
    }
    const open = link(uiText("Открыть шаблон в новой вкладке"), route("template", {id: next.id, version: next.version}), "text-link");
    open.target = "_blank"; open.rel = "noopener"; rules.append(open);
    ruleHeading.textContent = uiText("Правила шаблона · версия ") + next.version;
    if (!first) e.form.dispatchEvent(new Event("change"));
  } catch (error) {
    if (seq === state.token) {
      ruleHeading.textContent = uiText("Правила шаблона");
      rules.replaceChildren(ui.notice(error.message), ui.button(uiText("Загрузить снова"), secondary, () => selectIssueTemplate(state, ctx, first, true)));
      instructions.open = true;
    }
  } finally { if (seq === state.token) state.loading = false; }
}

export async function issueForm(view, ui, vault, params) {
  const {node, option, all, route, prompt, link} = ui;
  const [templates, seriesList] = await Promise.all([all("templates"), all("series")]);
  if (!view.isConnected) return;
  const e = createReportEditor(ui, view, vault, uiText("Новый отчёт"), ["issue", params.toString()]);
  const seriesField = e.field("seriesId", uiText("Серия"), "select");
  seriesField.input.append(option("", uiText("Разовый отчёт")));
  seriesList.forEach(item => seriesField.input.append(option(item.id, item.title)));
  seriesField.input.value = e.draft?.fields.seriesId ?? params.get("series") ?? "";
  const templateField = e.field("templateId", uiText("Шаблон"), "select", "", true);
  ui.fillTemplateOptions(templateField.input, templates);
  templateField.input.value = e.draft?.fields.templateId || params.get("template") || templates[0]?.id || "";
  const head = node("div", "report-fields-row"); head.append(seriesField.label, templateField.label);
  const title = e.field("title", uiText("Название выпуска"), "input", "", true);
  const body = e.field("body", uiText("Текст выпуска в Markdown"), "textarea", "", true);
  body.input.rows = 12;
  const dates = node("details", "report-period-form");
  const dateSummary = node("summary", "", uiText("Период отчёта (по желанию)"));
  const dateRow = node("div", "report-fields-row");
  const start = e.field("start", uiText("С"), "input"), end = e.field("end", uiText("По"), "input");
  const asOf = e.field("asOf", uiText("Данные на (по желанию)"), "input");
  asOf.input.type = "date";
  start.input.type = "date"; end.input.type = "date";
  dateRow.append(start.label, end.label, asOf.label); dates.append(dateSummary, dateRow);
  const instructions = node("details", "report-instructions");
  const ruleHeading = node("summary", "", uiText("Правила шаблона"));
  const rules = node("div"); instructions.append(ruleHeading, rules);
  const periodNote = node("p", "report-status");
  dates.append(periodNote);
  e.form.append(head, title.label, dates, instructions, body.label);
  const getSources = sourceList(ui, e.form, e.draft?.sources || [], () => e.form.dispatchEvent(new Event("change")), e.draft?.pendingSource);
  const state = {
    template: null,
    series: null,
    token: 0,
    loading: false,
    oneOff: e.draft?.oneOff,
    selection: restoreIssueSelection(e.draft, templates, templateField.input.value, Boolean(seriesField.input.value), params),
  };
  const ctx = {view, ui, e, params, templates, seriesList, seriesField, templateField, start, end, asOf, body, dates, dateSummary, periodNote, instructions, ruleHeading, rules};
  seriesField.input.addEventListener("change", () => selectIssueTemplate(state, ctx));
  templateField.input.addEventListener("change", () => selectIssueTemplate(state, ctx));
  const scope = node("input");
  scope.value = e.draft?.scope || "";
  const remember = e.watchDraft(() => ({selection: state.selection, sources: getSources(false), pendingSource: getSources.pending(), scope: scope.value, oneOff: state.oneOff}));
  await selectIssueTemplate(state, ctx, true);
  if (!view.isConnected) return;
  const ready = node("button", secondary, uiText("Сохранить готовый выпуск"));
  ready.type = "submit";
  e.finish(uiText("Сохранить черновик"), "issue", submitter => {
    if (state.loading || !state.template) throw new Error(uiText("Дождитесь загрузки шаблона."));
    if (!state.series && Boolean(start.input.value) !== Boolean(end.input.value)) throw new Error(uiText("Для периода укажите обе даты."));
    if (body.input.value.trim() === state.template.body.trim()) throw new Error(uiText("Заполните текст выпуска по выбранному шаблону."));
    return {title: title.input.value, body: body.input.value, templateId: state.template.id, templateVersion: state.template.version, templateRevision: state.selection.revision, sources: getSources(),
      ...(submitter === ready ? {} : {draft: true}),
      ...(state.series ? {seriesId: state.series.id} : {}), ...(asOf.input.value ? {asOf: asOf.input.value} : {}),
      ...(start.input.value ? {start: start.input.value, end: end.input.value} : {})};
  }, result => route("issue", {id: result.id}), {
    alternateSubmit: ready,
    pendingLabel: uiText("Сохраняем черновик…"),
    remember,
    conflict: async feedback => {
      const open = link(uiText("Сверить шаблон"), route("template", {id: state.template.id, version: state.template.version}), "text-link");
      open.target = "_blank"; open.rel = "noopener";
      feedback.append(open, node("p", "report-meta", uiText("Черновик сохранён в этой вкладке. Обновите форму, чтобы сверить изменения.")));
      feedback.append(ui.button(uiText("Перечитать форму"), secondary, () => ui.go(location.hash)));
    }
  });
  scope.addEventListener("input", remember);
  view.append(prompt(vault, () => ({template: state.template, series: state.series, title: title.input.value, start: start.input.value, end: end.input.value, asOf: asOf.input.value,
    body: body.input.value, sources: getSources(false)}), scope));
}
