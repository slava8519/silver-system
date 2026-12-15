import {uiText} from "../shared/i18n.js";
import {node, button, labelled, option} from "../shared/dom.js";
import {sourceKeys} from "../shared/environment.js";
import {
  contextStates, contextLine, contextRows, contextProblems, insertSources,
  unsafeContextField, contextValue, contextIdentity
} from "./source-context.js";

// Placeholder examples never go to the Markdown body or determine access or status.
const examples = [
  [uiText("Универсальный"), uiText("Название системы или пространства"), uiText("Имя или идентификатор"),
    uiText("В каких случаях нужен этот ресурс и что помогает его найти")],
  ["Grafana", uiText("Экземпляр и организация"), "dashboard:delivery-flow",
    uiText("Папка, панель, переменные и UID источника данных")],
  ["Prometheus", uiText("Источник метрик"), "metric:delivery_queue_depth",
    uiText("Что измеряет метрика, единица измерения и метки")],
  [uiText("Логи"), uiText("Loki или Elastic и набор данных"), "stream:assembly",
    uiText("Значимые поля и ключ корреляции")],
  [uiText("Трассы"), "Tempo", "service:assembly", uiText("Операция и поле связи")],
  ["Git", uiText("Площадка или организация"), "repo:shop/orders", uiText("Путь к коду и источник SHA")],
  ["Second Brain", uiText("Логическое имя хранилища"), "note:ID", uiText("Роль документа и область применения")]
];

function contextForm(initial, update, remove) {
  const row = node("details", "env-context-form");
  const summary = node("summary");
  const grid = node("div", "env-context-fields");
  const fields = {};
  let submitted = false, identity = contextIdentity(initial), pendingInput = null;
  function field(key, label, type = "text") {
    const input = node(type === "select" ? "select" : "input");
    input.name = "context" + key[0].toUpperCase() + key.slice(1);
    if (type !== "select") input.type = type;
    input.required = key !== "checked";
    input.autocomplete = "off";
    input.addEventListener("input", () => {
      const values = read();
      // Only a draft typed here is missing from Markdown. Invalid text that
      // came from the textarea must remain editable in that textarea.
      pendingInput = fields[unsafeContextField(values)] || null;
      const next = contextIdentity(values);
      if (next !== identity && (status.value !== "candidate" || checked.value)) {
        status.value = "candidate";
        checked.value = "";
        reminder.hidden = false;
      } else if (key === "status" || key === "checked") reminder.hidden = true;
      identity = next;
      update();
    });
    input.addEventListener("invalid", () => {
      submitted = true;
      row.open = true;
      refresh(currentKeys, lastProblem);
    });
    fields[key] = input;
    grid.append(labelled(label, input));
    return input;
  }
  const source = field("source", uiText("Ключ MCP"), "select");
  const template = node("select");
  template.name = "contextTemplate";
  examples.forEach(([name], index) => template.append(option(String(index), name)));
  template.value = "0";
  grid.append(labelled(uiText("Пример заполнения"), template));
  const instance = field("instance", uiText("Экземпляр"));
  const resource = field("resource", uiText("Ресурс"));
  const purpose = field("purpose", uiText("Когда использовать"));
  const status = field("status", uiText("Актуальность"), "select");
  for (const [value, name] of contextStates) status.append(option(value, name));
  const checked = field("checked", uiText("Дата проверки"), "date");
  checked.max = "9999-12-31";
  const issue = node("p", "field-error");
  issue.id = "env-context-error-" + initial.index;
  issue.setAttribute("role", "status");
  const reminder = node("p", "muted", uiText("Источник, экземпляр или ресурс изменился. Проверьте подсказку заново и укажите дату проверки."));
  reminder.setAttribute("role", "status");
  reminder.hidden = true;
  const discard = button(uiText("Удалить подсказку"), "text-link", remove);
  row.append(summary, grid, reminder, issue, discard);
  for (const [key, input] of Object.entries(fields)) {
    if (key !== "source") input.value = key === "checked" && initial.checked === "-" ? "" : initial[key];
  }
  function illustrate() {
    const [, where, what, why] = examples[Number(template.value)];
    instance.placeholder = where;
    resource.placeholder = what;
    purpose.placeholder = why;
  }
  illustrate();
  template.addEventListener("change", illustrate);
  let currentKeys = null, lastProblem = null;
  function refresh(keys, problem) {
    if (currentKeys !== keys) {
      const selected = currentKeys ? source.value : initial.source;
      const options = [option("", uiText("Выберите источник"))];
      if (selected && !keys.has(selected)) options.push(option(selected, selected + uiText(" · нет в карточке")));
      for (const key of keys) options.push(option(key, key));
      source.replaceChildren(...options);
      source.value = selected;
      currentKeys = keys;
    }
    const label = [source.value, instance.value.trim(), resource.value.trim()].filter(Boolean).join(" · ");
    summary.textContent = label || uiText("Новая подсказка");
    const state = node("span", "env-context-status", contextStates.get(status.value));
    state.dataset.status = status.value;
    summary.append(state);
    checked.required = status.value === "current";
    lastProblem = problem;
    // Let the owner fill required fields without flagging each empty field in turn.
    const show = problem && (submitted || fields[problem[0]]?.value || problem[0] === "checked");
    issue.textContent = show ? problem[1] : "";
    issue.hidden = !show;
    if (show) row.open = true;
    for (const [key, input] of Object.entries(fields)) {
      const invalid = problem?.[0] === key;
      input.setCustomValidity?.(invalid ? problem[1] : "");
      input.setAttribute("aria-invalid", String(Boolean(invalid && show)));
      if (invalid && show) input.setAttribute("aria-describedby", issue.id);
      else input.removeAttribute("aria-describedby");
    }
  }
  function read() {
    return {
      source: contextValue(source.value),
      instance: contextValue(instance.value),
      resource: contextValue(resource.value),
      purpose: contextValue(purpose.value),
      status: contextValue(status.value),
      checked: contextValue(checked.value) || "-",
      editable: true
    };
  }
  return {row, read, refresh, unsafeInput:() => pendingInput,
    focus() { row.open = true; (source.value ? instance : source).focus(); }};
}

export function contextEditor(text, write, redraw) {
  const element = node("section", "env-context-editor");
  const list = node("div");
  const warning = node("p", "field-error");
  warning.setAttribute("role", "status");
  let keys = new Set(), forms = [];
  // An unsafe value lives only in the control. Rebuilding from Markdown would
  // quietly restore its previous value. The owner can still remove that row.
  function canRebuild(removing) {
    for (const form of forms) {
      if (form === removing) continue;
      const field = form.unsafeInput();
      if (!field) continue;
      form.row.open = true;
      field.focus();
      return false;
    }
    return true;
  }
  const add = button(uiText("Добавить подсказку"), "text-link", () => {
    if (!canRebuild()) return;
    const source = keys.size === 1 ? [...keys][0] : "";
    const line = contextLine({source, instance:"", resource:"", purpose:"", checked:"-", status:"candidate"});
    text.value = insertSources(text.value, [line]);
    redraw();
    forms.at(-1)?.focus();
  });
  const title = node("div", "env-context-head");
  title.append(node("strong", "", uiText("Подсказки MCP")), add);
  element.append(title, node("p", "muted", uiText("Опишите, где искать данные и когда они полезны. Не указывайте команды, настройки подключения или секреты.")),
    warning, list);
  function mount(item) {
    const form = contextForm(item, () => {
      const values = form.read();
      if (!unsafeContextField(values)) {
        const lines = text.value.split("\n");
        lines[item.index] = contextLine(values);
        text.value = lines.join("\n");
      }
      write();
    }, () => {
      if (!canRebuild(form)) return;
      const lines = text.value.split("\n");
      lines.splice(item.index, 1);
      text.value = lines.join("\n");
      redraw();
      add.focus();
    });
    form.refresh(keys, item.problem);
    return form;
  }
  function sync(body, rebuild) {
    const next = sourceKeys(body);
    if (next.length !== keys.size || next.some(key => !keys.has(key))) keys = new Set(next);
    if (rebuild) {
      const rows = contextRows(text.value, next);
      const invalid = rows.find(row => !row.editable);
      warning.hidden = !invalid;
      warning.textContent = invalid?.problem[1] || "";
      forms = rows.filter(row => row.editable).map(mount);
      list.replaceChildren(...forms.map(form => form.row));
    } else {
      const issues = contextProblems(forms.map(form => form.read()), keys);
      forms.forEach((form, index) => form.refresh(keys, issues[index]));
    }
    element.hidden = !keys.size && !forms.length && warning.hidden;
    add.disabled = !keys.size;
    text.readOnly = forms.some(form => form.unsafeInput());
  }
  return {element, sync, canRebuild};
}
