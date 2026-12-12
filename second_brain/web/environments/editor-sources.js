import {uiText} from "../shared/i18n.js";
import {node, button, labelled, option, notice} from "../shared/dom.js";
import {localNote} from "../shared/note-links.js";
import {sourceTextLines} from "../shared/source-lines.js";
import {isEnvironment, isAnalysis, directSourceLines, SOURCE_KEY_PATTERN} from "../shared/environment.js";
import {noteLink, relationLine} from "./editor-markdown.js";
import {contextEditor} from "./editor-contexts.js";
import {insertSources, unsafeSourceValue} from "./source-context.js";

function appendLine(text, line) {
  return text + (text && !text.endsWith("\n") ? "\n" : "") + line;
}

function sourceControl(caption, name, placeholder) {
  const input = node("input");
  input.name = name;
  input.placeholder = placeholder;
  const label = labelled(caption, input);
  const issue = notice("");
  issue.hidden = true;
  label.append(issue);
  // Keep the editable draft in the control. Only a single, visible line may
  // reach Markdown, even when another control or source is changed.
  let value = "";
  input.addEventListener("input", () => {
    const invalid = unsafeSourceValue(input.value);
    if (!invalid) value = input.value.trim();
    issue.textContent = invalid ? uiText("Уберите переносы строк и разметку комментариев.") : "";
    issue.hidden = !invalid;
    input.setCustomValidity?.(issue.textContent);
    input.setAttribute("aria-invalid", String(invalid));
  });
  return {input, label, read:() => value};
}

function externalSource(remove, update) {
  const row = node("div", "env-editor-external");
  const title = sourceControl(uiText("Понятное имя"), "sourceName", uiText("Журнал заказов"));
  const key = sourceControl(uiText("Ключ в профиле"), "sourceKey", "logs-lab");
  key.input.required = true;
  key.input.maxLength = 96;
  key.input.pattern = SOURCE_KEY_PATTERN;
  key.input.title = uiText("Начните с латинской буквы или цифры. Далее можно добавить точки, дефисы и подчёркивания.");
  const data = sourceControl(uiText("Какие данные нужны"), "sourceData", uiText("Время запроса и код ответа"));
  row.append(title.label, key.label, data.label, button(uiText("Убрать из этой карточки"), "text-link", remove));
  for (const {input} of [title, key, data]) input.addEventListener("input", update);
  const line = () => {
    const description = [title.read(), data.read()].filter(Boolean).join(" · ");
    return "- mcp: " + key.read() + (description ? " — " + description : "");
  };
  return {row, line, focus:() => title.input.focus()};
}

function selectedLine(line, projects, path) {
  if (projects) {
    const id = /^- project: ([^\s\[\]]+)(?: \[([^\]]+)\]\([^\s()]+\))?$/.exec(line);
    if (id) return {id:id[1], label:id[2] || id[1]};
    const old = /^Проект «[^»]+» \[(.+)\]\(.+\), ID ([^\s\[\]]+)\.[ \t]*$/.exec(line);
    if (old) return {id:old[2], label:old[1]};
    return null;
  }
  const doc = /^- \[([^\]]+)\]\(([^\s()]+)\)$/.exec(line);
  if (doc) {
    const target = localNote(path, doc[2]);
    const number = /^#L([1-9]\d*)@[a-f0-9]{64}$/.exec(target?.subpath)?.[1];
    if (target) return {path:target.path, label:doc[1] + (number ? uiText(" · строка ") + number : "")};
  }
  if (/^- mcp: \S+/.test(line)) return {label:line.slice(7)};
  return null;
}

function candidateList(catalog, projects) {
  const available = catalog.filter(record => projects ? record.type === "project" && /^[^\s\[\]]+$/.test(record.id) :
    record.type === "note" && !isEnvironment(record) && !isAnalysis(record));
  const areas = new Map(catalog.filter(r => r.type === "direction").map(r => [r.id, r.title]));
  const names = new Set(), repeated = new Set();
  for (const record of available) {
    if (names.has(record.title)) repeated.add(record.title);
    names.add(record.title);
  }
  return available.map(record => {
    const area = areas.get(record.direction);
    const label = [record.title, area, repeated.has(record.title) ? record.path : ""].filter(Boolean).join(" · ");
    return {record, entry:option(record.id, label)};
  });
}

// Load only the chosen document on request. The preview and insertion must refer
// to the same selection and file version, even after a slow read or a route change.
function evidencePicker(api, select, add, tools, insert) {
  const number = node("input");
  number.name = "evidenceLine";
  number.inputMode = "numeric";
  number.placeholder = uiText("Необязательно");
  const preview = node("div", "env-editor-line");
  preview.setAttribute("role", "status");
  tools.classList.add("env-editor-citation");
  tools.append(labelled(uiText("Номер строки"), number), add, preview);
  let version = 0;
  function reset(clear) {
    version++;
    preview.replaceChildren();
    if (clear) number.value = "";
    add.textContent = number.value.trim() ? uiText("Сверить строку") : uiText("Добавить запись");
  }
  for (const event of ["input", "change"]) {
    select.addEventListener(event, () => reset(true));
    number.addEventListener(event, () => reset(false));
  }
  number.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    if (!event.repeat) add.click();
  });
  return async record => {
    const value = number.value.trim();
    if (!value) { reset(true); insert(record); return; }
    const line = Number(value);
    if (!/^[1-9]\d*$/.test(value) || !Number.isSafeInteger(line)) {
      preview.replaceChildren(notice(uiText("Укажите целый номер строки, начиная с 1.")));
      return;
    }
    const request = ++version, route = location.hash;
    const current = () => request === version && route === location.hash && select.isConnected &&
      select.value === record.id && number.value.trim() === value && !select.closest("form")?.inert;
    preview.replaceChildren(node("span", "muted", uiText("Читаем строку…")));
    try {
      const note = await api("record?" + new URLSearchParams({id:record.id}));
      if (!current()) return;
      const source = sourceTextLines(note.raw ?? "")[line - 1];
      if (note.id !== record.id || note.type !== "note" || isEnvironment(note) || isAnalysis(note) ||
          !note.path || !source?.trim() || !/^[0-9a-f]{64}$/.test(note.revision)) {
        throw Error(uiText("Исходная строка недоступна."));
      }
      const confirm = button(uiText("Вставить ссылку"), "button button-secondary", () => {
        if (!current() || !confirm.isConnected) return;
        reset(true);
        insert(note, line);
      });
      preview.replaceChildren(node("span", "record-path", note.path + uiText(" · строка ") + line),
        node("pre", "record-body", source), confirm);
      confirm.focus();
    } catch (error) {
      if (current()) preview.replaceChildren(notice(error.message));
    }
  };
}

// Keep authored prose and inline links editable. Removal buttons apply only to a
// complete line generated by the picker, never to surrounding manual Markdown.
export function sourcePicker({key, text, catalog, path, change, api}) {
  const projects = key === "verification";
  const outer = node("section", "env-editor-sources");
  const selected = node("div", "env-editor-selection");
  const options = candidateList(catalog, projects);
  const select = node("select");
  select.name = projects ? "project" : "document";
  select.append(option("", projects ? uiText("Выбрать проект") : uiText("Выбрать запись")),
    ...options.map(item => item.entry));
  select.value = "";
  const choice = labelled(projects ? uiText("Связанные проекты") : uiText("Записи хранилища"), select);
  const tools = node("div", "env-editor-pick");
  const pending = new Set();
  const contexts = key === "sources" ? contextEditor(text, write, redraw) : null;
  function write(rebuild) {
    const source = pending.size ? insertSources(text.value, [...pending].map(item => item.line()), true) : text.value;
    contexts?.sync(source, rebuild === true);
    change(source);
  }
  function redraw() {
    const lines = text.value.split("\n");
    const direct = contexts ? directSourceLines(text.value) : lines;
    selected.replaceChildren();
    const seen = new Set();
    direct.forEach((line, i) => {
      if (lines[i] !== line) return;
      const match = selectedLine(line, projects, path);
      if (!match) return;
      seen.add(projects ? match.id : match.path);
      const row = node("div", "env-editor-item");
      const remove = button(uiText("Убрать из этой карточки"), "text-link", () => {
        if (contexts && !contexts.canRebuild()) return;
        const lines = text.value.split("\n");
        lines.splice(i, 1);
        text.value = lines.join("\n");
        redraw();
        select.focus();
      });
      remove.setAttribute("aria-label", remove.textContent + " · " + match.label);
      row.append(node("span", "", match.label), remove);
      selected.append(row);
    });
    for (const {record, entry} of options) {
      entry.disabled = key !== "evidence" && seen.has(projects ? record.id : record.path);
    }
    write(true);
  }
  function insert(record, line) {
    if (contexts && !contexts.canRebuild()) return;
    const row = projects ? relationLine("project", path, record) : "- " + noteLink(path, record, line);
    if (!text.value.split("\n").includes(row)) {
      text.value = projects ? row + (text.value ? "\n" + text.value : "") :
        contexts ? insertSources(text.value, [row]) : appendLine(text.value, row);
    }
    select.value = "";
    redraw();
    select.focus();
  }
  const add = button(projects ? uiText("Связать проект") : uiText("Добавить запись"), "button button-secondary");
  tools.append(choice);
  const choose = key === "evidence" ? evidencePicker(api, select, add, tools, insert) : insert;
  if (key !== "evidence") tools.append(add);
  add.addEventListener("click", () => {
    const target = options.find(item => item.record.id === select.value && !item.entry.disabled);
    if (!target) { select.focus(); return; }
    return choose(target.record);
  });
  if (options.length) outer.append(tools);
  outer.append(selected);
  if (key === "sources") {
    const external = node("div", "env-editor-external-list");
    const more = button(uiText("Добавить внешний источник"), "text-link", () => {
      const item = externalSource(() => {
        pending.delete(item);
        item.row.remove();
        write();
        more.focus();
      }, write);
      external.append(item.row);
      pending.add(item);
      write();
      item.focus();
    });
    outer.append(more, external, node("p", "muted", uiText("Доступ проверяйте в ИИ-клиенте. Пароли, токены и настройки подключения оставьте вне заметки.")),
      contexts.element);
  }
  text.addEventListener("input", redraw);
  redraw();
  return outer;
}
