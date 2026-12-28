import {uiText} from "../shared/i18n.js";
import {evidenceLink} from "./gantt-detail.js";

export function evidence(ui, root, source) {
  const {node} = ui;
  const box = node("details", "okr-proof");
  const label = source.path + uiText(" · строка ") + source.line;
  box.append(node("summary", "text-link", source.unavailable ? uiText("Сохранённая цитата · строка недоступна") : uiText("Источник · строка ") + source.line));
  box.append(node("blockquote", "", source.quote));
  if (source.unavailable) box.append(node("small", "record-path", label));
  const a = evidenceLink(ui, root, source, label);
  if (a) box.append(a);
  return box;
}

// Select the exact line from the same stored note that the write will verify.
export function sourcePicker(ui, form, draft, {legend = uiText("Источник"), required = true} = {}) {
  const {node, labelled, option, button, api, notice} = ui;
  const group = node("fieldset", "okr-picker okr-proof-picker");
  group.append(node("legend", "", legend));
  form.append(group);
  let currentFile = draft?.files?.selected, currentLine = draft?.lines?.selected;
  function selector(title, searchLabel, getPath, labelOf, matches, onChange) {
    const section = node("div", "okr-proof-step");
    const query = node("input"); query.type = "search";
    const select = node("select"); select.required = required;
    const pages = node("div", "okr-pager"), errors = node("div");
    const placeholder = option("", title);
    select.append(placeholder);
    section.append(labelled(searchLabel, query), labelled(title, select), pages, errors);
    group.append(section);
    let rows = [], offset = 0, request = 0, timer;
    const limit = 10;
    function pageBy(step) {
      offset += step; load();
      group.dispatchEvent(new Event("change", {bubbles:true}));
    }
    async function load(selected) {
      const token = ++request, path = getPath();
      rows = [];
      select.replaceChildren(placeholder);
      select.disabled = true;
      pages.replaceChildren();
      errors.replaceChildren();
      if (!selected) onChange(null);
      else {
        const stored = option("stored", uiText("Сохранённый выбор · ") + labelOf(selected));
        stored.disabled = true; select.append(stored);
      }
      select.value = selected ? "stored" : "";
      if (!path) return;
      try {
        const params = new URLSearchParams({match: query.value.trim(), offset: String(offset), limit: String(limit)});
        const page = await api(path + (path.includes("?") ? "&" : "?") + params);
        if (token !== request || !section.isConnected) return;
        rows = page.items;
        const index = selected ? rows.findIndex(row => matches(row, selected)) : -1;
        if (index >= 0) select.replaceChildren(placeholder);
        rows.forEach((item, index) => select.append(option(String(index), labelOf(item))));
        if (index >= 0) select.value = String(index);
        select.disabled = false;
        if (page.total > limit) {
          const prev = button(uiText("Назад"), "text-link", () => pageBy(-limit));
          const next = button(uiText("Дальше"), "text-link", () => pageBy(limit));
          prev.disabled = offset === 0;
          next.disabled = !page.truncated;
          pages.append(prev,node("small", "", (offset + 1) + "–" + (offset + rows.length) + uiText(" из ") + page.total),next);
        } else if (!rows.length) pages.append(node("small", "", uiText("Совпадений нет.")));
      } catch (error) {
        if (token === request) errors.replaceChildren(notice(error.message),button(uiText("Повторить поиск"), "text-link", () => load(selected)));
      }
    }
    function reset(state) {
      offset = state?.offset || 0; query.value = state?.query || "";
      clearTimeout(timer); load(state?.selected);
    }
    query.addEventListener("input", () => {
      ++request; offset = 0; select.disabled = true; onChange(null);
      clearTimeout(timer); timer = setTimeout(load, 160);
    });
    query.addEventListener("keydown", event => { if (event.key === "Enter") event.preventDefault(); });
    select.addEventListener("change", () => onChange(select.value === "" ? null : rows[Number(select.value)]));
    return {section, reset, draft:selected => ({query:query.value, offset, selected})};
  }
  const files = selector(uiText("Запись-источник"), uiText("Найти заметку или проект"), () => "plan/okr-sources", row => row.title + " · " + row.path,
    (row, saved) => row.id === saved.id && row.path === saved.path, row => {
    currentFile = row; currentLine = null; lines.section.hidden = !row; lines.reset();
  });
  const lines = selector(uiText("Строка источника"), uiText("Найти текст в записи"), () => currentFile && "plan/okr-source-lines?id=" + encodeURIComponent(currentFile.id),
    row => row.line + " · " + row.quote.slice(0, 160), (row, saved) => row.line === saved.line && row.ref === saved.ref, row => {
      currentLine = row;
      quote.value = row?.quote || "";
      quoteField.hidden = !row;
    });
  const quote = node("textarea");
  quote.rows = 2;
  const quoteField = labelled(uiText("Точная цитата из выбранной строки"), quote);
  group.append(quoteField);
  files.reset(draft?.files);
  if (currentFile) {
    lines.reset(draft?.lines);
    quote.value = draft?.quote ?? currentLine?.quote ?? "";
    quoteField.hidden = !currentLine;
  }
  const selectedSource = () => {
    if (!currentFile || !currentLine) throw new Error(uiText("Выберите запись и точную строку источника."));
    const excerpt = quote.value.trim();
    if (!excerpt || !currentLine.quote.includes(excerpt)) throw new Error(uiText("Оставьте в цитате точную фразу из выбранной строки."));
    return {id: currentFile.id, path: currentFile.path, ...currentLine, quote: excerpt};
  };
  selectedSource.draft = () => ({files:files.draft(currentFile), lines:lines.draft(currentLine), quote:quote.value});
  return selectedSource;
}
