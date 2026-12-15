import {uiText, catalogSearchText} from "../shared/i18n.js";
import {node, link, labelled, button, pageHead, recordURL} from "../shared/dom.js";
import {isEnvironment, userAliases} from "../shared/environment.js";
import {openPrompt} from "./question.js";
import {icon} from "../shared/icons.js";

function eligible(card) {
  return card?.type === "note" && !isEnvironment(card);
}

export function comparisonCandidates(records, query) {
  const keyword = catalogSearchText(query.trim());
  return records.filter(card => eligible(card) &&
    [card.title, ...userAliases(card)].some(value => catalogSearchText(value).includes(keyword)));
}

export function renderComparison(main, {data, byId}, params) {
  // Going back from a source should preserve the selection, but an edited
  // note may no longer be eligible and an old ID may have disappeared.
  const saved = history.state?.compareNotes;
  const ids = Array.isArray(saved?.ids) ? saved.ids : [];
  const selected = new Set(ids.filter(id => eligible(byId.get(id))));
  const search = node("input");
  search.type = "search";
  search.value = saved?.query ?? params.get("q") ?? "";
  const form = node("section", "env-compare");
  const library = node("div", "env-library");
  const selection = node("aside", "work-panel env-selection");
  const list = node("div", "record-list");
  const chosen = node("div", "env-selection-list");
  const status = node("h2", "work-heading");
  status.setAttribute("aria-live", "polite");
  const ask = button(uiText("Подготовить вопрос"), "button button-primary", () => {
    const cards = [...selected].map(id => byId.get(id));
    openPrompt({root:data.root, cards}, ask);
  });
  ask.prepend(icon("message-square", 16));
  const clear = button(uiText("Очистить выбор"), "text-link", () => {
    selected.clear();
    for (const box of list.querySelectorAll("input")) box.checked = false;
    updateSelection();
    search.focus();
  });
  const actions = node("div", "work-tools");
  actions.append(ask, clear);
  const back = link(uiText("Все карточки"), "#records", "button button-secondary");
  back.prepend(icon("arrow-left", 16));
  main.append(pageHead(data.name, uiText("Сравнить записи"), back), form);
  selection.append(status,
    node("p", "muted", uiText("Выберите как минимум две заметки. В запрос попадут только их ID, путь к хранилищу и ваш вопрос.")),
    chosen, actions);
  const keyword = labelled(uiText("Название или другое имя"), search, "work-field environment-search");
  keyword.append(icon("search", 17));
  library.append(keyword, list);
  form.append(library, selection);

  function remember() {
    const compareNotes = {ids: [...selected], query: search.value};
    try {
      history.replaceState({...history.state, compareNotes}, "");
    } catch {
      // Some browsers throttle frequent history writes. Keep the current selection usable.
    }
  }
  function updateSelection(persist = true) {
    if (persist) remember();
    ask.disabled = selected.size < 2;
    clear.hidden = !selected.size;
    chosen.replaceChildren();
    for (const id of selected) {
      const row = byId.get(id);
      const remove = button(row.title, "button button-secondary", () => {
        selected.delete(id);
        const box = [...list.querySelectorAll("input")].find(el => el.value === id);
        if (box) box.checked = false;
        updateSelection();
        (box || search).focus();
      });
      remove.append(icon("close", 15));
      remove.title = row.path;
      remove.setAttribute("aria-label", uiText("Убрать из сравнения · ") + row.path);
      chosen.append(remove);
    }
    status.textContent = uiText("Выбрано для сравнения · ") + selected.size;
  }
  function filter() {
    const results = comparisonCandidates(data.records, search.value);
    list.replaceChildren();
    if (!results.length) list.append(node("p", "empty-state", uiText("Подходящих заметок нет.")));
    let offset = 0;
    function more() {
      const chunk = results.slice(offset, offset + 40);
      for (const card of chunk) {
        const row = node("div", "env-choice");
        const box = node("input");
        box.type = "checkbox";
        box.value = card.id;
        box.checked = selected.has(card.id);
        const label = node("label");
        const text = node("span", "", card.title);
        const area = byId.get(card.direction)?.title;
        text.append(node("small", "record-path", [area, card.path].filter(Boolean).join(" · ")));
        label.append(box, text);
        box.addEventListener("change", () => {
          if (box.checked) selected.add(card.id);
          else selected.delete(card.id);
          updateSelection();
        });
        row.append(label, link(uiText("Открыть"), recordURL(card.id), "text-link"));
        list.append(row);
      }
      offset += chunk.length;
      if (offset < results.length) list.append(next);
      else next.remove();
    }
    const next = button(uiText("Показать ещё"), "button button-secondary", more);
    more();
  }
  search.addEventListener("input", filter);
  search.addEventListener("change", remember);
  updateSelection(false);
  filter();
}
