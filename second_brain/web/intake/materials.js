import {catalogSearchText, uiLocale, uiText} from "../shared/i18n.js";
import {icon} from "../shared/icons.js";
import {showToast} from "../shared/toast.js";
import {renderShowMore} from "../shared/pager.js";
import {supportsOcr} from "./capture.js";

const pageSize = 30;
const groups = {
  all: {label: uiText("Все"), include: () => true},
  pending: {label: uiText("На разбор"), include: item => !item.processed || item.remainingQueued},
  reviewed: {label: uiText("Разобранные"), include: item => item.processed && !item.remainingQueued},
  attachments: {label: uiText("Вложения"), include: item => item.attachment}
};
const sizes = ["byte", "kilobyte", "megabyte"].map(unit =>
  new Intl.NumberFormat(uiLocale, {style: "unit", unit, unitDisplay: "narrow", maximumFractionDigits: 1}));

function displaySize(size) {
  if (!Number.isFinite(size)) return "";
  const scale = size < 1000 ? 0 : size < 1_000_000 ? 1 : 2;
  return sizes[scale].format(size / (1000 ** scale));
}

function recognizeAction({button, api}, binding, path, refresh) {
  const title = uiText("Распознать текст (OCR)");
  const action = button(title, "intake-action", async () => {
    if (action.disabled) return;
    action.disabled = true;
    action.textContent = uiText("Распознаём текст…");
    try {
      await api("inbox/ocr", {path}, binding);
      showToast(uiText("Текст распознан и сохранён в Inbox"), {kind: "ok"});
      await refresh();
    } catch (error) {
      showToast(error.message, {kind: "error"});
    } finally {
      action.disabled = false;
      action.textContent = title;
    }
  });
  return action;
}

function materialRow(helpers, binding, item, refresh) {
  const {node, link} = helpers;
  const {attachment, path, size, remainingQueued} = item;
  const row = attachment ? node("div", "inbox-material") :
    link("", "#inbox?" + new URLSearchParams({path}), "inbox-material");
  if (attachment) row.tabIndex = -1;
  const glyph = node("span", attachment ? "material-file" : "material-text");
  glyph.append(icon(attachment ? "paperclip" : "file", 17));
  const copy = node("span", "material-name", path.split("/").pop());
  copy.title = path;
  const status = remainingQueued ? uiText("Остальные строки ждут Codex") :
    item.processed ? uiText("Оригинал сохранён") : uiText("Ожидает разбора");
  const label = node("span", "material-status", status);
  if (groups.reviewed.include(item)) label.classList.add("reviewed");
  const bytes = node("span", "material-size", displaySize(size));
  if (attachment) bytes.prepend(uiText("Вложение · "));
  row.append(glyph, copy, bytes, label);
  if (attachment && supportsOcr(path)) row.append(recognizeAction(helpers, binding, path, refresh));
  else if (!attachment) row.append(icon("chevron-right", 16));
  return row;
}

// The existing Inbox endpoint returns file metadata. Filter it in memory and only
// mount a page at a time, keeping the query and scope when a capture completes.
export function materialBrowser(helpers, binding, refresh, saved = {}) {
  const {node, button} = helpers;
  const panel = node("section", "material-browser");
  panel.setAttribute("aria-label", uiText("Материалы во входящих"));
  const tools = node("div", "material-tools");
  const filters = node("div", "material-filters");
  const field = node("label", "material-search");
  const query = node("input");
  query.type = "search";
  query.value = saved.query || "";
  query.placeholder = uiText("Поиск по имени файла");
  query.setAttribute("aria-label", query.placeholder);
  field.append(icon("search", 16), query);
  const list = node("div", "inbox-materials");
  const count = node("span", "sr-only");
  count.setAttribute("role", "status");
  const more = renderShowMore({buttonFn: button, onClick: () => renderPage(true)});
  tools.append(filters, field);
  panel.append(tools, count, list, more);

  const buttons = new Map();
  let items = [], matches = [], scope = saved.scope || "all", shown = 0;
  function renderPage(append = false) {
    const limit = append ? pageSize : Math.max(pageSize, saved.shown || 0);
    const next = matches.slice(shown, shown + limit);
    const rows = next.map(item => materialRow(helpers, binding, item, refresh));
    list.append(...rows);
    shown += rows.length;
    saved.shown = shown;
    more.hidden = shown === matches.length;
    if (append) rows[0]?.focus();
  }
  function filter() {
    if (saved.query !== query.value || saved.scope !== scope) saved.shown = 0;
    saved.query = query.value;
    saved.scope = scope;
    const term = catalogSearchText(query.value.trim());
    const filtered = term ? items.filter(item => catalogSearchText(item.path.split("/").pop()).includes(term)) : items;
    for (const [key, {include}] of Object.entries(groups)) {
      const current = filtered.filter(include);
      const control = buttons.get(key);
      control.button.setAttribute("aria-pressed", String(key === scope));
      control.count.textContent = current.length;
      if (key === scope) matches = current;
    }
    shown = 0;
    count.textContent = uiText("Найдено материалов · ") + matches.length;
    list.replaceChildren();
    renderPage();
    if (matches.length) return;
    const empty = node("div", "material-empty");
    if (items.length) {
      const clear = button(uiText("Сбросить фильтры"), "intake-action", () => {
        query.value = "";
        scope = "all";
        query.focus();
        filter();
      });
      empty.append(uiText("Совпадений не найдено."), " ", clear);
    } else {
      empty.append(icon("inbox", 26), node("p", "", uiText("Здесь появятся сохранённые материалы.")));
    }
    list.append(empty);
  }
  for (const [key, {label}] of Object.entries(groups)) {
    const control = button(label, "material-filter", () => { scope = key; filter(); });
    const badge = node("span");
    control.append(badge);
    filters.append(control);
    buttons.set(key, {button: control, count: badge});
  }
  query.addEventListener("input", filter);
  function update(data) {
    tools.hidden = !data.length && !query.value && scope === "all";
    items = data;
    filter();
  }
  function error(message) {
    tools.hidden = true;
    more.hidden = true;
    count.textContent = "";
    list.replaceChildren(helpers.notice(message), button(uiText("Обновить список"), "intake-action", refresh));
  }
  tools.hidden = true;
  return {panel, update, error};
}
