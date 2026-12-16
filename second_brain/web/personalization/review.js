import {uiText} from "../shared/i18n.js";
import {node, el, button, notice} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {buildFields} from "./controls.js";
import {actions, aspects, dateTime, describeError, example, operations, scopeLabel, scopeNames, valueLabel} from "./labels.js";

const explanations = {
  none: uiText("По умолчанию"),
  disabled: uiText("Персонализация выключена"),
  partial: uiText("Часть настроек недоступна"),
  invalid_scope: uiText("Область недоступна")
};

function workflowChecks(item) {
  const requirements = {
    confirmed_membership: uiText("Подтвердить привязку к области"),
    dated_receipts: uiText("Проверить даты поступлений"),
    matching_paths: uiText("Найти связанные материалы"),
    source_lines: uiText("Сверить строки источников"),
    claims_with_citations: uiText("Связать выводы с источниками")
  };
  const list = node("ol");
  for (const check of item.checks) {
    list.append(el("li", {}, requirements[check.requires], check.tool ? node("code", "", " · " + check.tool) : null));
  }
  return el("div", {}, list, uiText("Если область не совпала, нет источника или инструмента, остановиться."));
}

export function describeResolution(response, detail = false) {
  const box = node("div", "pref-resolution");
  if (response.status !== "ok") box.append(node("strong", "", explanations[response.status] || "—"));
  for (const item of response.selected || []) {
    const row = node("div");
    row.append(node("strong", "", valueLabel(item)), " · ", scopeNames[item.reason] || item.reason);
    if (detail) {
      if (item.key === "workflow.steps") row.append(item.checks ? workflowChecks(item) : node("p", "", example(item)));
      row.append(node("code", "pref-version", item.id + " · " + item.revision));
    }
    box.append(row);
  }
  for (const omitted of response.omitted || []) {
    const reason = omitted.reason === "current_request" ? uiText("Задано в запросе")
      : omitted.reason === "incompatible" ? uiText("Версия или инструменты несовместимы")
      : uiText("Пропущено до сверки");
    box.append(node("p", "", [aspects[omitted.key], reason].join(" · ")));
  }
  return box;
}

export function previewExample(item) {
  return el("div", {className:"pref-example"},
    node("strong", "", item.key === "workflow.steps" ? aspects[item.key]
      : item.key === "glossary.term" ? uiText("Запись словаря") : uiText("Пример ответа")),
    node("p", "", example(item)));
}

function compare(context, payload, item, result) {
  const summary = node("div", "pref-grid");
  const rule = payload.key ? payload : item;
  if (rule?.key) {
    summary.append(node("strong", "", [operations[rule.operation], scopeLabel(context, rule), valueLabel(rule)].join(" · ")));
    if (rule.valid_until && payload.action !== "restore") summary.append(node("span", "", uiText("До ") + dateTime(rule.valid_until)));
    if (["save", "signal", "restore", "resume", "accept"].includes(payload.action)) summary.append(previewExample(rule));
  }
  if (payload.action === "signal") {
    summary.append(result.count ? node("p", "", uiText("Разных задач с такой правкой · ") + result.count)
      : node("p", "pref-caution", uiText("Правки различаются. Предложение по ним приостановлено.")));
    if (result.status === "proposed") summary.append(node("strong", "", uiText("Появится предложение во Входящих.")));
  }
  if (result.replaces && (result.replaces !== item?.id || item?.status !== "proposed")) {
    const other = context.items.find(entry => entry.id === result.replaces);
    summary.append(node("p", "pref-caution", uiText("Заменит действующую версию · ") +
      (other ? [operations[other.operation], scopeLabel(context, other), valueLabel(other)].join(" · ") : result.replaces)));
  }
  if (result.before && result.after) {
    const pair = node("div", "pref-pair");
    for (const [label, resolution] of [[uiText("Сейчас"), result.before], [uiText("После"), result.after]]) {
      pair.append(el("div", {}, node("span", "muted", label), describeResolution(resolution)));
    }
    summary.append(pair);
  }
  if (payload.action === "forget") {
    const affected = el("details", {}, node("summary", "", uiText("Затронутые записи · ") + result.affected.length));
    for (const id of result.affected) {
      const row = context.items.find(entry => entry.id === id);
      affected.append(node("p", "", (row ? valueLabel(row) + " · " : "") + id));
    }
    summary.append(affected, node("span", "", uiText("Связанные отметки правок · ") + result.affected_signals));
  }
  return summary;
}

function guidance(context, payload) {
  const messages = {
    restore: uiText("Появится предложение. Для применения нужно принять его отдельно."),
    pause: uiText("Версия сохранится. Более общая настройка может вступить в силу."),
    revoke: uiText("Правило перестанет действовать. Его можно будет вернуть из истории как предложение."),
    reject: uiText("Предложение останется в истории. Повтор по тем же отметкам исключён."),
    signal: uiText("Две одинаковые правки в разных задачах за 30 дней могут создать предложение. Вы решаете, применять ли его."),
    forget: uiText("Удалятся связанные версии, предложения и отметки. Защита от повторов хранит ID операций 30 дней. Чаты, журналы шлюза, отчёты и резервные копии останутся."),
    clear_signals: payload.event_id ? uiText("Эта правка больше не участвует в подсчёте.") : uiText("Все сохранённые отметки правок будут удалены."),
    resolve: uiText("Проверяется выбор сейчас. Разовая просьба важнее настроек проекта, затем направления и хранилища. Предыдущие ответы не меняются.")
  };
  if (payload.action === "configure") {
    if (!payload.enabled) return uiText("Применение настроек и сбор новых предложений остановятся. Сохранённые записи останутся.");
    if (!payload.learning && context.learning) return uiText("Прежние отметки можно удалить в разделе «Мои правки».");
    if (!payload.proposals && context.proposals) return uiText("Предложения, полученные ранее, останутся во Входящих.");
  }
  if (payload.action === "save" && !context.enabled) return uiText("При сохранении включится персонализация. Проверьте также сохранённые настройки.");
  return messages[payload.action];
}

export function review(context, action, item, config) {
  if (editorDialogOpen()) return;
  const explain = action === "resolve";
  const form = node("form", "pref-form");
  const dynamic = ["save", "signal", "resolve"].includes(action);
  const title = explain ? uiText("Почему так?")
    : action === "save" ? item?.id ? uiText("Изменить настройку") : uiText("Новая настройка")
    : config?.title || actions[action];
  const fixed = {action};
  if (action === "configure") Object.assign(fixed, config.settings);
  else if (action === "clear_signals" && item) fixed.event_id = item.event_id;
  else if (item?.id) fixed.id = item.id;
  const read = dynamic ? buildFields(form, context, action, item) : () => fixed;
  const hint = guidance(context, fixed);
  if (hint) form.append(node("p", ["forget", "revoke", "clear_signals"].includes(action) ? "pref-caution" : "muted", hint));
  if (config?.description) form.append(node("p", "", config.description));
  if ((action === "configure" && fixed.enabled || action === "save") && !context.enabled) {
    form.append(node("p", "muted", uiText("ИИ-клиент получит значение, область, ID и версию подходящей настройки, например answer.detail = brief. Они могут остаться в истории чата.")));
  }
  const preview = el("div", {className:"pref-preview", role:"status"});
  const cancel = button(explain ? uiText("Закрыть") : uiText("Отменить"), "button button-secondary", () => session.requestClose());
  const confirmLabel = action === "save" && !context.enabled ? uiText("Включить и сохранить")
    : action === "save" && item?.status === "proposed" ? uiText("Принять с изменениями")
    : action === "clear_signals" && item ? uiText("Удалить отметку") : actions[action];
  const confirm = button(confirmLabel || "", ["forget", "clear_signals"].includes(action) ? "button pref-danger" : "button button-primary");
  confirm.dataset.review = action;
  form.append(preview, el("div", {className:"work-tools"}, cancel, explain ? null : confirm));
  let busy = false, dirty = false, sequence = 0, timer, reviewed;
  const session = openEditorDialog({title, context:context.vault, content:form, size:"compact",
    initialFocus:() => form.querySelector("select"), isDirty:() => dirty && !explain, isBusy:() => busy,
    onClose:() => { clearTimeout(timer); sequence++; }});
  async function check(id) {
    if (id !== sequence) return;
    try {
      const payload = read();
      if (!payload) { preview.replaceChildren(); return; }
      const request = {payload, revision:context.revision};
      const response = explain ? await context.request("resolve", payload) : await context.request("preview", request);
      if (id !== sequence) return;
      preview.replaceChildren(explain ? describeResolution(response, true) : compare(context, payload, item, response));
      if (!explain) {
        reviewed = {...request, token:response.token};
        confirm.disabled = false;
      }
    } catch (error) {
      if (id !== sequence) return;
      preview.replaceChildren(notice(describeError(error)));
      if (error.message === "stale_revision") preview.append(button(uiText("Обновить список"), "pager-action", () => session.requestClose(context.refresh)));
    }
  }
  function update(delay = 0) {
    clearTimeout(timer);
    confirm.disabled = true;
    reviewed = null;
    preview.replaceChildren(node("span", "muted", uiText("Сверяем…")));
    const id = ++sequence;
    timer = setTimeout(() => check(id), delay);
  }
  form.addEventListener("input", () => { dirty = true; update(180); });
  form.addEventListener("submit", event => event.preventDefault());
  confirm.addEventListener("click", async event => {
    if (busy || !reviewed || !event.isTrusted || navigator.userActivation?.isActive === false) return;
    if (JSON.stringify(read()) !== JSON.stringify(reviewed.payload)) { update(); return; }
    busy = true;
    confirm.disabled = cancel.disabled = true;
    const inputs = form.querySelectorAll("input,textarea,select");
    for (const input of inputs) input.disabled = true;
    try {
      const result = await context.request("apply", reviewed);
      session.close();
      await context.refresh(action, result);
    } catch (error) {
      preview.replaceChildren(notice(describeError(error)));
      if (error.message === "review_required") preview.append(button(uiText("Сверить заново"), "pager-action", () => update()));
      else preview.append(button(uiText("Обновить список"), "pager-action", () => session.requestClose(context.refresh)));
      for (const input of inputs) input.disabled = false;
      busy = cancel.disabled = false;
    }
  });
  update();
}
