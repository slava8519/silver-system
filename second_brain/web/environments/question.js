import {uiText} from "../shared/i18n.js";
import {node, button, labelled, option} from "../shared/dom.js";
import {copyText} from "../shared/clipboard.js";
import {environmentKeys, SOURCE_KEY_PATTERN} from "../shared/environment.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";

// Only fixed instructions, the selected IDs and the owner's input go to the
// clipboard. Markdown, previous answers and connection details stay in the vault.
export function promptText(context, {mode, question, period, external, operation, key}) {
  const {root, record, cards} = context;
  const lines = [uiText("Хранилище · ") + root];
  if (cards) {
    lines.push(uiText("ID заметок · ") + cards.map(card => card.id).join(", "));
  } else {
    lines.push(uiText("ID окружения · ") + record.id,
      uiText("Перечитай карточку по ID. Сверь объект и контур. При неоднозначности сначала уточни выбор."));
    if (mode === "check" || (mode === "ask" && external)) {
      lines.push(uiText("Сначала локально перечитай контекст источников через CLI source-context. Сверь ID, ключ, строки и ревизию. До внешнего чтения проверь актуальность и разрешения."));
    }
  }
  if (mode === "check") {
    lines.push(uiText("Проверь настройки через brain-environment. Для внешних источников используй отдельный сеанс Gateway. Укажи настройку, сверку схемы и результат разрешённого чтения отдельно. Ничего не меняй."));
  } else if (mode === "change") {
    lines.push(uiText("Подготовь только план изменения через brain-environment. Уточни клиент и область. Покажи влияние на другие окружения, права и способ отката. Не запрашивай секреты и ничего не применяй."),
      operation + " · " + key.trim());
  } else {
    lines.push(!cards && external
      ? uiText("Подготовь для отдельного сеанса Gateway вопрос без пути к хранилищу и текста карточки. Используй только разрешённые источники одного проверенного профиля. При нехватке доступа укажи пробелы. Не переключай контур.")
      : uiText("Используй только записи выбранного хранилища. Не обращайся к внешним системам."),
    uiText("Сопоставь данные через brain-analyze. Приведи основания и строки источников, отдели факты от гипотез. Только чтение."),
    question.trim());
    if (period.trim()) lines.push(uiText("Период и часовой пояс · ") + period.trim());
  }
  return lines.join("\n");
}

function promptFields(content, context, mode) {
  const fields = {};
  const keys = environmentKeys(context.record?.environment);
  function add(name, label, element) {
    fields[name] = element;
    element.name = name;
    content.append(labelled(label, element));
    return element;
  }
  if (mode === "change") {
    const operation = add("operation", uiText("Действие"), node("select"));
    for (const [id, label] of [["add", uiText("Добавить источник")], ["replace", uiText("Заменить подключение")],
      ["detach", uiText("Отвязать от окружения")], ["disable", uiText("Отключить сервер в клиенте")]]) {
      operation.append(option(id, label));
    }
    const key = add("key", uiText("Логический ключ источника"), node("input"));
    key.placeholder = "metrics-lab";
    key.pattern = SOURCE_KEY_PATTERN;
    const suggestions = node("datalist");
    suggestions.id = "env-source-keys";
    for (const name of keys) suggestions.append(option(name, name));
    key.setAttribute("list", suggestions.id);
    content.append(suggestions);
    content.append(node("p", "muted", uiText("Только имя источника. Не вставляйте адреса, команды, пароли и токены.")));
  } else if (mode === "ask") {
    const question = add("question", uiText("Что выяснить?"), node("textarea"));
    question.rows = 3;
    question.placeholder = context.cards ? uiText("Какие факты изменились между записями?") : uiText("Что изменилось и чем это подтверждается?");
    if (!context.cards) {
      if (keys.length) {
        const area = add("access", uiText("Доступ к данным"), node("select"));
        area.append(option("local", uiText("Только записи хранилища")), option("external", uiText("Локальные записи и отдельный вопрос для Gateway")));
      }
      const period = add("period", uiText("Период и часовой пояс, если важны"), node("input"));
      period.maxLength = 200;
    }
  }
  return fields;
}

export function openPrompt(context, trigger, mode = "ask") {
  if (editorDialogOpen()) return;
  const {record, cards} = context;
  const title = mode === "check" ? uiText("Проверка источников") :
    mode === "change" ? uiText("План изменения подключения") : uiText("Подготовить вопрос");
  const content = node("div", "env-prompt");
  const scope = record?.environment?.sections?.scope;
  if (scope) content.append(node("p", "env-scope", scope));
  if (cards) {
    const chosen = node("ul", "env-chosen");
    for (const card of cards) chosen.append(node("li", "", card.path));
    content.append(chosen);
  }
  const fields = promptFields(content, context, mode);
  const preview = node("textarea", "env-preview");
  preview.rows = 7;
  preview.readOnly = true;
  const status = node("p", "env-status");
  status.setAttribute("role", "status");
  const actions = node("div", "work-tools");
  let busy = false, copied = "";
  const copy = button(uiText("Скопировать для чата"), "button button-primary", async () => {
    if (busy || copy.disabled) return;
    busy = true;
    const value = preview.value;
    copy.disabled = true;
    try {
      const {ok} = await copyText(value, {focusTarget:copy});
      if (preview.value !== value) return;
      if (ok) {
        copied = value;
        status.textContent = uiText("Скопировано. Вставьте запрос в локальный чат.");
      } else {
        preview.focus();
        preview.select();
        status.textContent = uiText("Текст выделен. Скопируйте его вручную.");
      }
    } finally { busy = false; copy.disabled = !preview.value; }
  });
  const close = button(uiText("Закрыть"), "button button-secondary", () => session.requestClose());
  actions.append(copy, close);
  content.append(labelled(uiText("Текст для локального чата"), preview), actions, status);
  function refresh() {
    const question = fields.question?.value || "";
    const key = fields.key?.value || "";
    const valid = mode === "ask" ? question.trim() : mode === "check" || (key && fields.key.validity.valid);
    preview.value = valid ? promptText(context, {mode, question, key, period:fields.period?.value || "",
      external:fields.access?.value === "external", operation:fields.operation?.selectedOptions[0].textContent}) : "";
    copy.disabled = !valid || busy;
    const external = mode === "check" || fields.access?.value === "external";
    status.textContent = valid && external ? uiText("Вставьте запрос в локальный чат. В сеанс Gateway передавайте только проверенный вопрос без пути и содержимого хранилища.")
      : valid ? uiText("Вставьте запрос в локальный чат.")
      : mode === "ask" ? uiText("Введите вопрос для предпросмотра.") : uiText("Начните с латинской буквы или цифры. Далее можно добавить точки, дефисы и подчёркивания.");
  }
  content.addEventListener("input", refresh);
  refresh();
  const session = openEditorDialog({title, trigger, context:record?.title || uiText("Сравнить записи"),
    content, size:"compact", initialFocus:fields.question || fields.operation || preview, isBusy:() => busy,
    isDirty:() => Boolean(fields.question?.value.trim() || fields.key?.value.trim()) && (!preview.value || preview.value !== copied)});
}
