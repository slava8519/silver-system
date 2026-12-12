import {uiText, catalogSearchText} from "../shared/i18n.js";
import {node, link, labelled, button, pageHead, recordURL} from "../shared/dom.js";
import {isEnvironment, userAliases} from "../shared/environment.js";
import {openPrompt} from "./question.js";

export function comparisonCandidates(records, query) {
  const keyword = catalogSearchText(query.trim());
  return records.filter(card => card.type === "note" && !isEnvironment(card) &&
    [card.title, ...userAliases(card)].some(value => catalogSearchText(value).includes(keyword)));
}

export function renderComparison(main, {data, byId}, params) {
  const selected = new Set();
  const search = node("input");
  search.type = "search";
  search.value = params.get("q") || "";
  const form = node("section", "work-panel env-compare");
  const list = node("div", "record-list");
  const chosen = node("div", "work-tools");
  const status = node("p", "muted");
  status.setAttribute("role", "status");
  const ask = button(uiText("Подготовить вопрос"), "button button-primary", () => {
    const cards = [...selected].map(id => byId.get(id));
    openPrompt({root:data.root, cards}, ask);
  });
  const actions = node("div", "work-tools");
  actions.append(ask, link(uiText("Все карточки"), "#records", "text-link"));
  main.append(pageHead(data.name, uiText("Сравнить записи")), form);
  form.append(node("p", "", uiText("Выберите как минимум две заметки. В запрос попадут только их ID, путь к хранилищу и ваш вопрос.")),
    labelled(uiText("Название или другое имя"), search), chosen, actions, status, list);

  function updateSelection() {
    ask.disabled = selected.size < 2;
    chosen.replaceChildren();
    for (const id of selected) {
      const row = byId.get(id);
      const remove = button(row.title + " ×", "button button-secondary", () => {
        selected.delete(id);
        const box = [...list.querySelectorAll("input")].find(el => el.value === id);
        if (box) box.checked = false;
        updateSelection();
        (box || search).focus();
      });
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
  updateSelection();
  filter();
}
