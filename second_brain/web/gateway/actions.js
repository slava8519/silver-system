import {uiText} from "../shared/i18n.js";
import {node, button, labelled, notice, option} from "../shared/dom.js";
import {copyText} from "../shared/clipboard.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";

const keyPattern = "[a-z][a-z0-9\\-]{0,31}";
const keyRegex = new RegExp("^" + keyPattern + "$");

export function validSourceKey(value) {
  return typeof value === "string" && keyRegex.test(value) && !/^(?:second-?brain(?:-mcp|-gateway(?:-[a-z0-9-]+)?)?)$/.test(value);
}

const bounds = [
  ["window", uiText("Окно, мин"), 44640],
  ["rows", uiText("Строк за запрос"), 100000],
  ["timeout", uiText("Тайм-аут, с"), 120],
  ["concurrency", uiText("Параллельных запросов"), 64]
];

export function gatewayPlan({key, task, category, environmentId, profile, limits = {}}) {
  if (!validSourceKey(key)) return "";
  const intent = {
    add:uiText("Подготовь план подключения внешнего источника через Gateway."),
    edit:uiText("Подготовь план изменения ограничений действующего источника Gateway."),
    check:uiText("Проверь локальную конфигурацию Gateway и правила источника. Укажи, что осталось проверить на сервере.")
  }[task];
  if (typeof intent !== "string") return "";
  const scope = {
    metrics:uiText("Для метрик задай разрешённые селекторы, окно и минимальный шаг. Проверь вложенные диапазоны."),
    logs:uiText("Для логов ограничь сервис, окно и число строк. Оцени объём чтения отдельно от размера ответа."),
    code:uiText("Для кода ограничь репозитории, пути, версии и объём чтения."),
    other:uiText("Уточни назначение источника. Используй только известные операции с проверяемыми параметрами.")
  }[category];
  const lines = ["$brain-gateway " + intent, uiText("Ключ источника · ") + key];
  if (validSourceKey(profile)) lines.push(uiText("Профиль · ") + profile);
  if (environmentId && /^[a-zA-Z0-9_\-]{1,80}$/.test(environmentId)) {
    lines.push(uiText("ID окружения · ") + environmentId);
  }
  lines.push(uiText("Уточни профиль и контур. Для расследования проверь отдельный клиент с одним Gateway без доступа к хранилищу, оболочке и другим MCP."));
  if (task !== "check") {
    if (typeof scope !== "string") return "";
    lines.push(scope, uiText("Предложи доступ только для чтения, общую группу нагрузки и правила отказа. Покажи влияние на другие сеансы и способ отката."));
    const caps = [];
    for (const [field, label, maximum] of bounds) {
      const value = limits[field];
      if (value === undefined || value === "") continue;
      if (!/^[1-9][0-9]*$/.test(value) || Number(value) > maximum) return "";
      caps.push(label + " · " + value);
    }
    if (caps.length) lines.push(uiText("Предлагаемые верхние границы. Сохрани более строгие ограничения."), ...caps);
  }
  lines.push(uiText("Проверь узкий и слишком широкий запросы локально. Не вызывай внешние MCP, не запрашивай секреты и ничего не применяй."));
  return lines.join("\n");
}

function selector(name, choices) {
  const select = node("select");
  select.name = name;
  for (const [value, label] of choices) select.append(option(value, label));
  return select;
}

function limitFields() {
  const panel = node("details", "gateway-limits");
  const fields = node("div", "gateway-fields");
  const inputs = {};
  for (const [field, label, maximum] of bounds) {
    const input = node("input");
    input.name = field;
    input.type = "number";
    input.inputMode = "numeric";
    input.min = "1";
    input.max = String(maximum);
    input.placeholder = "1–" + maximum;
    fields.append(labelled(label, input));
    inputs[field] = input;
  }
  panel.append(node("summary", "text-link", uiText("Указать пределы для обсуждения")), fields);
  return {panel, inputs};
}

/**
 * @param {HTMLElement} trigger
 * @param {{source?: {id: string}, suggestedKey?: string, environmentId?: string, profile?: string}} [options]
 */
export function preparePlan(trigger, {source, suggestedKey, environmentId, profile} = {}) {
  if (editorDialogOpen()) return;
  const content = node("div", "dialog-form gateway-dialog");
  const key = node("input");
  key.name = "source";
  key.pattern = keyPattern;
  key.maxLength = 32;
  key.autocomplete = "off";
  key.spellcheck = false;
  key.required = true;
  key.placeholder = "orders-logs";
  key.value = source?.id || suggestedKey || "";
  key.readOnly = Boolean(source);
  const task = selector("task", source
    ? [["edit", uiText("Изменить правила")], ["check", uiText("Проверить настройки")]]
    : [["add", uiText("Добавить источник")]]);
  const category = selector("category", [["other", uiText("Другой источник")], ["metrics", uiText("Метрики")],
    ["logs", uiText("Логи")], ["code", uiText("Код")]]);
  const fields = node("div", "gateway-fields");
  fields.append(labelled(uiText("Ключ источника"), key));
  if (source) fields.append(labelled(uiText("Действие"), task));
  const categoryField = labelled(uiText("Тип данных"), category);
  fields.append(categoryField);
  const hint = node("p", "muted", uiText("Укажите только короткий ключ. Адреса, команды и секреты остаются вне веба."));
  const {panel, inputs} = limitFields();
  const preview = node("textarea");
  preview.rows = 7;
  preview.readOnly = true;
  preview.name = "preview";
  const status = node("p", "muted");
  status.setAttribute("role", "status");
  const actions = node("div", "work-tools");
  let copying = false, copied = "";
  const copy = button(uiText("Скопировать для чата"), "button button-primary", async () => {
    if (copy.disabled || copying) return;
    const value = preview.value;
    copying = copy.disabled = true;
    try {
      const {ok} = await copyText(value, {focusTarget:copy});
      if (value !== preview.value) return;
      if (ok) {
        copied = value;
        status.textContent = uiText("Скопировано. Вставьте запрос в ИИ-клиент.");
      } else {
        preview.focus();
        preview.select();
        status.textContent = uiText("Скопируйте выделенный текст.");
      }
    } finally { copying = false; copy.disabled = !preview.value; }
  });
  actions.append(copy, button(uiText("Закрыть"), "button button-secondary", () => session.requestClose()));
  content.append(hint, fields, panel, labelled(uiText("Текст для ИИ-клиента"), preview), actions, status);
  function refresh() {
    panel.hidden = categoryField.hidden = task.value === "check";
    const limits = Object.fromEntries(Object.entries(inputs).map(([field, input]) => [field, input.value]));
    const invalid = !panel.hidden && Object.values(inputs).some(input => !input.validity.valid);
    preview.value = invalid ? "" : gatewayPlan({key:key.value, task:task.value, category:category.value, environmentId, profile, limits});
    copy.disabled = copying || !preview.value;
    status.textContent = preview.value ? uiText("Вы получите план в чате. Веб не меняет конфигурацию клиента.")
      : keyRegex.test(key.value) && !validSourceKey(key.value) ? uiText("Для Second Brain используйте локальный CLI. Введите ключ внешнего источника.")
      : validSourceKey(key.value) ? uiText("Проверьте пределы. Укажите целые числа в подсказанных диапазонах или оставьте поля пустыми.")
      : uiText("Начните с маленькой латинской буквы. Допустимы цифры и дефис, всего до 32 символов.");
    key.setAttribute("aria-invalid", String(Boolean(key.value && !validSourceKey(key.value))));
  }
  content.addEventListener("input", refresh);
  refresh();
  const initial = preview.value;
  const session = openEditorDialog({title:source ? uiText("Настроить через чат") : uiText("Добавить источник"),
    context:"$brain-gateway", content, trigger, size:"compact", initialFocus:source ? task : key,
    isBusy:() => copying, isDirty:() => Boolean(preview.value && preview.value !== initial && preview.value !== copied)});
}

export function confirmToggle(trigger, source, save, updated) {
  if (editorDialogOpen()) return;
  const content = node("div", "dialog-form gateway-dialog");
  const title = source.paused ? uiText("Возобновить доступ?") : uiText("Приостановить доступ?");
  const message = source.paused
    ? uiText("Все клиенты этого профиля снова смогут отправлять запросы по правилам источника. Лимиты и защитная пауза сохранятся.")
    : uiText("Gateway отклонит новые запросы к этому источнику во всех сеансах профиля. Уже отправленные запросы могут завершиться.");
  const cancel = button(uiText("Отмена"), "button button-secondary", () => session.requestClose());
  const actions = node("div", "work-tools");
  const error = node("div");
  let busy = false;
  const confirm = button(source.paused ? uiText("Возобновить") : uiText("Приостановить"), "button button-primary", async () => {
    if (busy) return;
    busy = confirm.disabled = cancel.disabled = true;
    let result;
    let stale = false;
    try {
      result = await save(!source.paused);
    } catch (reason) {
      stale = reason.status === 409;
      error.replaceChildren(notice(stale
        ? uiText("Профиль изменился. Закройте окно и обновите список перед повтором.") : reason.message));
      return;
    } finally {
      busy = cancel.disabled = false;
      confirm.disabled = stale;
      if (stale) cancel.focus();
    }
    session.close();
    updated(result);
  });
  actions.append(cancel, confirm);
  content.append(node("p", "", message), error, actions);
  const session = openEditorDialog({title, trigger, context:source.id, content, size:"compact", initialFocus:cancel, isBusy:() => busy});
}
