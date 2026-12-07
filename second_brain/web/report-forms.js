import {uiText} from "./workspace-language.js";
import {randomRequestId} from "./shared/api.js";
import {isConflictError} from "./shared/conflict.js";
import {readSessionJson, writeStorage} from "./shared/storage.js";
import {markdownEditor} from "./markdown-editor.js";
import {documentForm} from "./document-form.js";
import {sourcePicker} from "./gantt-okr-source.js";

const drafts = new Map();
const unpersisted = new Set();
const secondary = "button button-secondary";

function protectDrafts(event) {
  event.preventDefault();
  event.returnValue = "";
}

function editor(ui, view, vault, heading, key) {
  const {node, button, labelled, notice, go, api} = ui;
  const form = node("form", "report-form");
  if (heading) form.append(node("h2", "report-form-title", heading));
  const feedback = node("div", "report-feedback");
  view.append(form);
  const cacheKey = "second-brain:report-form:" + JSON.stringify([vault.root, key]);
  let draft = null;
  try {
    draft = drafts.has(cacheKey) ? JSON.parse(drafts.get(cacheKey)) : readSessionJson(cacheKey, null);
  } catch { /* Browser storage is optional. */ }
  const fields = {};
  function field(name, label, tag = "input", value = "", required = false) {
    const input = node(tag);
    input.name = name; input.required = required;
    if (tag === "textarea") input.rows = 4;
    input.value = draft?.fields[name] ?? value;
    fields[name] = input;
    if (name === "body") return {input, label:markdownEditor(ui, input, {label, render:text => ui.prose(vault, text)})};
    return {input, label: labelled(label, input)};
  }
  let requestId = draft?.requestId || randomRequestId();
  let sentSignature = draft?.sentSignature;
  let attempts = draft?.attempts || [];
  let retryRevision = draft?.retryRevision;
  const receipt = () => api("reports/issue-request?" + new URLSearchParams({requestId}));
  function watchDraft(extra) {
    function remember() {
      const values = Object.fromEntries(Object.entries(fields).map(([key, input]) => [key, input.value]));
      const saved = JSON.stringify({fields:values, requestId, sentSignature, attempts, retryRevision, ...extra?.()});
      drafts.set(cacheKey, saved);
      if (writeStorage(cacheKey, saved, globalThis.sessionStorage)) {
        unpersisted.delete(cacheKey);
        if (!unpersisted.size) window.removeEventListener("beforeunload", protectDrafts);
      } else {
        unpersisted.add(cacheKey);
        window.addEventListener("beforeunload", protectDrafts);
      }
      return saved;
    }
    form.addEventListener("input", remember);
    form.addEventListener("change", remember);
    return remember;
  }
  function finish(verb, endpoint, payload, target, settings = {}) {
    const remember = settings.remember || watchDraft();
    const submit = node("button", "button button-primary", verb);
    submit.type = "submit";
    const actions = node("div", "work-tools");
    const status = node("p", "report-status");
    status.setAttribute("role", "status");
    if (draft) status.textContent = uiText("Черновик восстановлен в этой вкладке.");
    actions.append(submit);
    if (settings.alternateSubmit) actions.append(settings.alternateSubmit);
    actions.append(status); form.append(feedback, actions);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true;
      // Keep the live status and error feedback exposed while the fields are locked.
      const locked = Array.from(form.children).filter(child => child !== actions && child !== feedback && !child.inert);
      for (const child of locked) child.inert = true;
      if (settings.alternateSubmit) settings.alternateSubmit.disabled = true;
      let knownIssue, sentOneOff = false;
      try {
        feedback.replaceChildren();
        const body = payload(event.submitter);
        status.textContent = event.submitter && event.submitter === settings.alternateSubmit
          ? uiText("Сохраняем готовый выпуск…") : settings.pendingLabel || uiText("Сохраняем…");
        const signature = JSON.stringify(body);
        const changed = sentSignature && sentSignature !== signature;
        if ((changed || attempts.length > 1) && endpoint === "issue" && !JSON.parse(sentSignature).seriesId) {
          knownIssue = await receipt();
          if (!form.isConnected) return;
          if (knownIssue.found && (body.seriesId || !knownIssue.canRevise || !attempts.includes(knownIssue.attempt))) {
            throw new Error(uiText("Этот выпуск уже сохранён. Откройте его, чтобы сверить и внести правку."));
          }
          if (knownIssue.found) retryRevision = knownIssue.revision;
          if (changed && knownIssue.found) attempts = [knownIssue.attempt];
        } else if (changed) {
          requestId = randomRequestId();
          attempts = []; retryRevision = undefined;
        }
        sentOneOff = endpoint === "issue" && !body.seriesId;
        if (sentOneOff && (!attempts.length || changed)) attempts = [...attempts, randomRequestId()];
        sentSignature = signature;
        const submitted = remember();
        const result = await api("reports/" + endpoint, body.id ? body : {...body, requestId,
          ...(sentOneOff && {draftAttempt:attempts.at(-1), retryRevision})});
        if (drafts.get(cacheKey) !== submitted) return;
        drafts.delete(cacheKey);
        writeStorage(cacheKey, null, globalThis.sessionStorage);
        unpersisted.delete(cacheKey);
        if (!unpersisted.size) window.removeEventListener("beforeunload", protectDrafts);
        if (form.isConnected) go(target(result));
      } catch (error) {
        if (!form.isConnected) return;
        feedback.replaceChildren(notice(error.message));
        if (sentOneOff && (!error.status || error.status >= 500 || isConflictError(error))) {
          knownIssue = await receipt().catch(() => null);
          if (!form.isConnected) return;
        }
        if (knownIssue?.found) {
          const open = ui.link(uiText("Открыть сохранённый выпуск"), ui.route("issue", {id:knownIssue.id}), "text-link");
          open.target = "_blank"; open.rel = "noopener";
          feedback.append(open);
        } else if (sentOneOff && !error.status && knownIssue) {
          feedback.append(notice(uiText("Выпуск пока не найден. Можно повторить сохранение.")));
        } else if (isConflictError(error) && settings.conflict) {
          try { await settings.conflict(feedback); } catch (readError) { feedback.append(notice(readError.message)); }
        }
        feedback.scrollIntoView({block: "nearest"});
      } finally {
        for (const child of locked) child.inert = false;
        status.textContent = "";
        submit.disabled = false;
        if (settings.alternateSubmit) settings.alternateSubmit.disabled = false;
      }
    });
  }
  return {field, form, draft, watchDraft, finish};
}

export async function templateForm(view, ui, vault, params, trigger) {
  const {node, route, get} = ui;
  const id = params.get("id"), version = params.get("version");
  const current = id ? await get("template", {id}) : null;
  const selected = version && Number(version) !== current?.version ? await get("template", {id, version}) : current;
  if (!view.isConnected) return;
  const e = editor(ui, view, vault, current ? "" : uiText("Новый шаблон"), ["template", id, version]);
  if (current) e.form.append(node("p", "report-meta", uiText("Основа — версия ") + selected.version + uiText(". Текущая версия — ") + current.version + "."));
  const title = e.field("title", uiText("Название шаблона"), "input", selected?.title, true);
  const audience = e.field("audience", uiText("Для кого предназначен отчёт"), "input", selected?.audience);
  const guidance = e.field("guidance", uiText("Правила отбора и подачи"), "textarea", selected?.guidance);
  guidance.input.rows = guidance.input.value.length > 900 ? 12 : 5;
  const body = e.field("body", uiText("Структура текста в Markdown"), "textarea", selected?.body, true);
  body.input.rows = 10;
  e.form.append(title.label, audience.label, guidance.label, body.label);
  const target = saved => route("template", {id:saved.id, version:saved.version});
  const fields = {title:title.input, audience:audience.input, guidance:guidance.input, body:body.input};
  if (current) {
    documentForm(ui, {form:e.form, fields, original:current, read:() => get("template", {id}),
      valuesOf:item => Object.fromEntries(Object.keys(fields).map(key => [key, String(item[key] ?? "").replace(/\r\n?/g, "\n")])),
      save:(values, baseline, revision) => ui.api("reports/template", {...values, id, revision}),
      onSaved:saved => ui.go(target(saved)), saveLabel:uiText("Сохранить новую версию"),
      dialog:{title:uiText("Новая версия шаблона"), context:selected.title, trigger, initialFocus:body.input}
    });
  } else {
    e.finish(uiText("Создать шаблон"), "template", () => Object.fromEntries(
      Object.entries(fields).map(([key, field]) => [key, field.value])), target);
  }
}

export function sourceList(ui, form, initial, changed, pending) {
  const {node, button, labelled, notice} = ui;
  const sources = [...initial];
  const section = node("section", "report-source-editor");
  const header = node("div", "report-source-head"), rows = node("ul"), holder = node("div");
  let readPending;
  const add = button(uiText("Добавить источник"), secondary, () => { open(false); changed(); });
  header.append(node("h3", "report-subhead", uiText("Источники")), add);
  section.append(header, rows, holder); form.append(section);
  function draw() {
    rows.replaceChildren();
    for (const [index, source] of sources.entries()) {
      const item = node("li");
      const copy = node("div");
      if (source.claim) copy.append(node("strong", "", source.claim));
      copy.append(node("p", "", source.path + uiText(" · строка ") + source.line));
      if (source.quote) copy.append(node("blockquote", "", source.quote));
      const remove = button(uiText("Убрать"), "intake-action", () => { sources.splice(index, 1); draw(); changed(); add.focus(); });
      remove.setAttribute("aria-label", uiText("Убрать источник ") + source.path + uiText(", строка ") + source.line);
      item.append(copy, remove); rows.append(item);
    }
    rows.hidden = !sources.length;
  }
  function close() { readPending = null; add.hidden = false; holder.replaceChildren(); changed(); add.focus(); }
  function open(manual, saved, focus = true) {
    add.hidden = true; holder.replaceChildren();
    const fields = node("div", "report-source-fields");
    const feedback = node("div");
    holder.append(fields);
    const claim = node("input");
    claim.value = saved?.claim || "";
    let selected;
    if (manual) {
      const path = node("input"), line = node("input"), quote = node("input");
      line.type = "number"; line.min = 1;
      path.value = saved?.path || ""; line.value = saved?.line || ""; quote.value = saved?.quote || "";
      readPending = () => ({manual, path:path.value, line:line.value, quote:quote.value, claim:claim.value});
      fields.append(labelled(uiText("Путь к файлу от корня хранилища"), path), labelled(uiText("Номер строки"), line), labelled(uiText("Точная цитата (по желанию)"), quote));
      selected = () => {
        if (!path.value.trim() || !(Number(line.value) >= 1)) throw new Error(uiText("Укажите путь к файлу и номер строки."));
        return {path: path.value.trim(), line: Number(line.value), ...(quote.value ? {quote: quote.value} : {})};
      };
    } else {
      selected = sourcePicker(ui, fields, saved?.picker);
      readPending = () => ({manual, picker:selected.draft(), claim:claim.value});
    }
    fields.append(labelled(uiText("Какой тезис подтверждает источник (по желанию)"), claim));
    const tools = node("div", "work-tools");
    tools.append(button(uiText("Приложить источник"), secondary, () => {
      try {
        const src = selected();
        if (claim.value.trim()) src.claim = claim.value.trim();
        sources.push(src); draw(); close();
      } catch (error) { feedback.replaceChildren(notice(error.message)); }
    }), button(uiText("Отмена"), "intake-action", close));
    holder.append(button(manual ? uiText("Выбрать строку в заметке или проекте") : uiText("Указать путь и строку вручную"), "intake-action", () => {
      open(!manual, {claim:claim.value}); changed();
    }), feedback, tools);
    if (focus) fields.querySelector("input")?.focus();
  }
  draw();
  if (pending) open(pending.manual, pending, false);
  const getSources = (validate = true) => {
    if (validate && holder.childElementCount) throw new Error(uiText("Приложите выбранный источник или закройте его форму."));
    return sources;
  };
  getSources.pending = () => readPending?.();
  return getSources;
}

export async function issueForm(view, ui, vault, params) {
  const {node, labelled, option, get, all, route, period, prompt, link} = ui;
  const [templates, seriesList] = await Promise.all([all("templates"), all("series")]);
  if (!view.isConnected) return;
  const e = editor(ui, view, vault, uiText("Новый отчёт"), ["issue", params.toString()]);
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
  let template = null, series = null, token = 0, loading = false;
  let oneOff = e.draft?.oneOff;
  const initialId = templateField.input.value;
  let selection = e.draft?.selection;
  if (!selection && e.draft?.version) {
    // Older drafts stored the last loaded version separately from the selected ID.
    const current = templates.find(row => row.id === initialId);
    const foreignRevision = templates.some(row => row.id !== initialId && row.revision === e.draft.revision)
      || (oneOff?.revision && oneOff.revision === e.draft.revision && oneOff.templateId !== initialId);
    if (!foreignRevision && current && e.draft.version <= current.version) {
      selection = {templateId:initialId, version:e.draft.version, revision:e.draft.revision};
    } else if (!seriesField.input.value && oneOff?.templateId === initialId) {
      selection = oneOff;
    }
  }
  if (!selection && params.get("template") === initialId && !seriesField.input.value) {
    selection = {templateId:initialId, version:params.get("version")};
  }
  async function select(first = false, retry = false) {
    const seq = ++token, previous = template, previousSeries = series;
    loading = true;
    template = null;
    rules.replaceChildren();
    ruleHeading.textContent = uiText("Загрузка правил шаблона…");
    series = seriesList.find(row => row.id === seriesField.input.value) || null;
    templateField.input.disabled = Boolean(series);
    if (series) {
      if (!previousSeries && !(first && e.draft?.fields.seriesId)) {
        oneOff = {...selection, templateId:templateField.input.value, start:start.input.value, end:end.input.value};
      }
      templateField.input.value = series.templateId;
      if (!(first && e.draft)) {
        start.input.value = series.nextStart || "";
        end.input.value = series.nextEnd || "";
      }
    } else if (previousSeries) {
      templateField.input.value = oneOff?.templateId || params.get("template") || templates[0]?.id || "";
      start.input.value = oneOff?.start || "";
      end.input.value = oneOff?.end || "";
    }
    const id = templateField.input.value;
    const saved = first || retry ? selection : !series && previousSeries ? oneOff : null;
    selection = saved?.templateId === id
      ? {templateId:id, version:saved.version, revision:saved.revision}
      : {templateId:id};
    if (previous && body.input.value === previous.body) {
      body.input.value = "";
      body.input.dispatchEvent(new Event("input"));
    }
    dates.open = Boolean(series || start.input.value || end.input.value || asOf.input.value);
    dateSummary.textContent = series ? uiText("Период серии · ") + period(start.input.value, end.input.value) : uiText("Период отчёта и дата проверки данных");
    periodNote.replaceChildren();
    if (series && (start.input.value !== series.nextStart || end.input.value !== series.nextEnd)) {
      const browse = link(uiText("Посмотреть выпуски серии"), route("series-detail", {id: series.id}), "text-link");
      browse.target = "_blank"; browse.rel = "noopener";
      periodNote.append(uiText("У серии уже другой очередной период. В черновике сохранены прежние даты. "), browse);
    }
    start.input.readOnly = end.input.readOnly = Boolean(series);
    try {
      const next = await get("template", selection.version ? {id, version:selection.version} : {id});
      if (seq !== token || !view.isConnected) return;
      template = next;
      selection = {templateId:id, version:next.version, revision:selection.revision || next.revision};
      if (!body.input.value) {
        body.input.value = next.body; body.input.dispatchEvent(new Event("input"));
      }
      rules.replaceChildren(node("p", "report-value", next.audience), node("p", "report-value", next.guidance));
      if (selection.revision !== next.revision) {
        instructions.open = true;
        rules.append(ui.notice(uiText("Файл шаблона изменился после начала работы. Сверьте текущие правила с текстом черновика.")),
          ui.button(uiText("Использовать проверенные правила"), secondary, () => {
            selection = {...selection, revision:next.revision};
            rules.replaceChildren(node("p", "report-value", next.audience), node("p", "report-value", next.guidance));
            e.form.dispatchEvent(new Event("change"));
          }));
      }
      const open = link(uiText("Открыть шаблон в новой вкладке"), route("template", {id: next.id, version: next.version}), "text-link");
      open.target = "_blank"; open.rel = "noopener"; rules.append(open);
      ruleHeading.textContent = uiText("Правила шаблона · версия ") + next.version;
      if (!first) e.form.dispatchEvent(new Event("change"));
    } catch (error) {
      if (seq === token) {
        ruleHeading.textContent = uiText("Правила шаблона");
        rules.replaceChildren(ui.notice(error.message), ui.button(uiText("Загрузить снова"), secondary, () => select(first, true)));
        instructions.open = true;
      }
    } finally { if (seq === token) loading = false; }
  }
  seriesField.input.addEventListener("change", () => select());
  templateField.input.addEventListener("change", () => select());
  const scope = node("input");
  scope.value = e.draft?.scope || "";
  const remember = e.watchDraft(() => ({selection, sources: getSources(false), pendingSource:getSources.pending(), scope: scope.value, oneOff}));
  await select(true);
  if (!view.isConnected) return;
  const ready = node("button", secondary, uiText("Сохранить готовый выпуск"));
  ready.type = "submit";
  e.finish(uiText("Сохранить черновик"), "issue", submitter => {
    if (loading || !template) throw new Error(uiText("Дождитесь загрузки шаблона."));
    if (!series && Boolean(start.input.value) !== Boolean(end.input.value)) throw new Error(uiText("Для периода укажите обе даты."));
    if (body.input.value.trim() === template.body.trim()) throw new Error(uiText("Заполните текст выпуска по выбранному шаблону."));
    return {title: title.input.value, body: body.input.value, templateId: template.id, templateVersion: template.version, templateRevision: selection.revision, sources: getSources(),
      ...(submitter === ready ? {} : {draft: true}),
      ...(series ? {seriesId: series.id} : {}), ...(asOf.input.value ? {asOf: asOf.input.value} : {}),
      ...(start.input.value ? {start: start.input.value, end: end.input.value} : {})};
  }, result => route("issue", {id: result.id}), {
    alternateSubmit: ready,
    pendingLabel: uiText("Сохраняем черновик…"),
    remember,
    conflict: async feedback => {
      const open = link(uiText("Сверить шаблон"), route("template", {id: template.id, version: template.version}), "text-link");
      open.target = "_blank"; open.rel = "noopener";
      feedback.append(open, node("p", "report-meta", uiText("Черновик сохранён в этой вкладке. Обновите форму, чтобы сверить изменения.")));
      feedback.append(ui.button(uiText("Перечитать форму"), secondary, () => ui.go(location.hash)));
    }
  });
  scope.addEventListener("input", remember);
  view.append(prompt(vault, () => ({template, series, title: title.input.value, start: start.input.value, end: end.input.value, asOf: asOf.input.value,
    body: body.input.value, sources: getSources(false)}), scope));
}

export async function seriesForm(view, ui, vault, params) {
  const {option, all, route, node, cadenceNames} = ui;
  const templates = await all("templates");
  if (!view.isConnected) return;
  const e = editor(ui, view, vault, uiText("Новая серия"), ["series", params.toString()]);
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
