import {uiText} from "../shared/i18n.js";
import {renderPager} from "../shared/pager.js";

const kinds = {role: uiText("Роль"), fact: uiText("Факт"), observation: uiText("Наблюдение")};
const access = {personal: uiText("Личное"), shared: uiText("Для общего поиска")};
const personURL = id => "#person/" + encodeURIComponent(id);
const paramsFor = data => new URLSearchParams(data).toString();

function createPersonPicker(helpers, binding) {
  const {node, button, option, labelled, notice, api} = helpers;
  const searchName = node("input");
  searchName.type = "search";
  const selector = node("select");
  selector.name = "person";
  selector.required = true;
  const newOption = () => option("+", uiText("Создать отдельную карточку человека"));
  selector.append(option("", uiText("Выберите человека")), newOption());
  const name = node("input");
  name.name = "name";
  const key = node("input");
  key.name = "personKey";
  const namesake = node("details", "person-history");
  namesake.append(node("summary", "", uiText("В материале два человека с одинаковым именем")),
    labelled(uiText("Ключ этого участника для повторного разбора"), key));
  const newName = node("div", "new-person-fields");
  newName.append(labelled(uiText("Имя нового человека"), name), namesake);
  const candidatesFeedback = node("div");
  const searchRow = node("div", "people-search");
  const searchButton = button(uiText("Найти человека"), "button button-secondary", () => loadCandidates());
  searchRow.append(labelled(uiText("Найти по имени или другому названию"), searchName), searchButton);
  newName.hidden = true;
  selector.addEventListener("change", () => { newName.hidden = selector.value !== "+"; name.required = !newName.hidden; });
  searchName.addEventListener("keydown", event => { if (event.key === "Enter") { event.preventDefault(); loadCandidates(); } });
  let candidateRequest = 0;
  async function loadCandidates(offset = 0, match = searchName.value.trim()) {
    const request = ++candidateRequest;
    try {
      const {items, truncated} = await api("people?" + paramsFor({match, offset}), undefined, binding);
      if (request !== candidateRequest) return;
      const previous = selector.value;
      selector.replaceChildren(option("", uiText("Выберите человека")), ...items.map(p => option(p.id, p.name + " · " + p.path)), newOption());
      if (previous === "+" || items.some(p => p.id === previous)) selector.value = previous;
      selector.dispatchEvent(new Event("change"));
      candidatesFeedback.replaceChildren();
      if (offset) candidatesFeedback.append(button(uiText("Предыдущие участники"), "intake-action", () => loadCandidates(Math.max(0, offset - 20), match)));
      if (truncated) candidatesFeedback.append(button(uiText("Следующие участники"), "intake-action", () => loadCandidates(offset + items.length, match)));
      if (!items.length && searchName.value.trim()) candidatesFeedback.append(node("p", "muted", uiText("Совпадений нет. Можно создать отдельную карточку.")));
    } catch (error) {
      if (request === candidateRequest) candidatesFeedback.replaceChildren(notice(error.message));
    }
  }
  return {selector, name, key, searchRow, candidatesFeedback, newName, loadCandidates};
}

function createEntryBuilder(helpers, state, callbacks) {
  const {node, button, option, labelled} = helpers;
  function pickLine(line) {
    callbacks.remember();
    if (state.reselect) {
      state.reselect.line = line.n;
      state.reselect.quote.textContent = line.text;
      state.reselect.verified = true;
      state.reselect.legend.textContent = uiText("Строка ") + line.n;
      state.reselect.relink.textContent = uiText("Сменить строку");
      state.reselect.text.focus();
      state.reselect = null;
    } else {
      const fieldset = node("fieldset", "intake-entry");
      const legend = node("legend", "", uiText("Строка ") + line.n);
      const quote = node("blockquote", "intake-quote", line.text);
      const kind = node("select");
      kind.required = true;
      kind.append(option("", uiText("Выберите тип")));
      for (const [key, label] of Object.entries(kinds)) kind.append(option(key, label));
      const direction = node("select");
      direction.required = true;
      direction.append(option("", uiText("Выберите направление")), ...state.directions.map(d => option(d.id, d.title)));
      const visibility = node("select");
      for (const [key, label] of Object.entries(access)) visibility.append(option(key, label));
      const text = node("textarea");
      text.rows = 2;
      text.required = true;
      text.value = line.text.trim();
      const properties = node("div", "intake-properties");
      properties.append(labelled(uiText("Тип"), kind), labelled(uiText("Направление"), direction), labelled(uiText("Доступ"), visibility));
      const relink = button(uiText("Сменить строку"), "intake-action", () => {
        state.reselect = entry;
        callbacks.onStartRelink();
      });
      const entry = {line: line.n, legend, quote, text, kind, direction, visibility, relink, verified: true};
      state.entries.push(entry);
      const tools = node("div", "work-tools");
      tools.append(relink, button(uiText("Убрать"), "intake-action", () => {
        state.entries.splice(state.entries.indexOf(entry), 1);
        if (state.reselect === entry) state.reselect = null;
        fieldset.remove();
        callbacks.updateSubmit();
      }));
      fieldset.append(legend, quote, properties, labelled(uiText("Дословная выдержка из строки"), text), tools);
      callbacks.drafts.append(fieldset);
    }
    callbacks.onLineSelected(line.n);
    callbacks.updateSubmit();
  }
  return pickLine;
}

function createSourcePanel(helpers, state, callbacks) {
  const {node, link, button, section, notice, api} = helpers;
  const source = section(uiText("Текст материала"));
  const original = node("div");
  source.append(node("p", "record-path", state.path), original, node("p", "muted", uiText("Выберите строку, которая подтверждает роль, факт или наблюдение.")));
  const rows = node("div", "intake-lines");
  const pagerHost = node("div", "intake-pager");
  const sourceFeedback = node("div");
  sourceFeedback.setAttribute("role", "status");
  source.append(rows, pagerHost, sourceFeedback);
  const pickLine = createEntryBuilder(helpers, state, {
    ...callbacks,
    onStartRelink() {
      sourceFeedback.replaceChildren(node("p", "muted", uiText("Выберите строку для этой формулировки.")));
      source.scrollIntoView({block: "start"});
      rows.querySelector("button")?.focus({preventScroll: true});
    },
    onLineSelected(lineNumber) {
      sourceFeedback.replaceChildren(node("p", "muted", uiText("Выбрана строка ") + lineNumber + "."));
    }
  });
  async function showSource(next, targetLine = null) {
    if (targetLine) next = Math.floor((targetLine - 1) / 30) * 30 + 1;
    const request = ++state.sourceRequest;
    state.sourceReady = false;
    callbacks.updateSubmit();
    try {
      const preview = await api("inbox/preview?" + paramsFor({path: state.path, start: next, limit: 30}), undefined, state.binding);
      if (request !== state.sourceRequest) return;
      if (state.revision && state.revision !== preview.revision) {
        for (const entry of state.entries) {
          entry.verified = false;
          entry.relink.textContent = uiText("Сверить с новой версией");
        }
        state.reselect = null;
        callbacks.feedback.replaceChildren(notice(uiText("Материал изменился. Ваши формулировки сохранены в форме. Выберите для каждой строку в новой версии.")));
      }
      const newVersion = state.revision !== preview.revision;
      state.revision = preview.revision;
      callbacks.remaining.disabled = preview.processed && !preview.remainingQueued;
      if (callbacks.remaining.disabled) callbacks.remaining.value = "finish";
      else if (newVersion) callbacks.remaining.value = "queue";
      original.replaceChildren();
      if (preview.processed) original.append(link(uiText("Открыть сохранённый оригинал"), "/original/" + encodeURIComponent(state.revision), "text-link"));
      state.start = next;
      rows.replaceChildren();
      let target;
      for (const line of preview.lines) {
        const row = node("div", "intake-line");
        if (line.n === targetLine) {
          target = row;
          row.setAttribute("aria-current", "location");
        }
        if (line.text.trim()) {
          const pick = button("", "intake-pick", () => pickLine(line));
          pick.dataset.line = line.n;
          pick.title = uiText("Выбрать строку ") + line.n;
          pick.setAttribute("aria-label", uiText("Выбрать строку ") + line.n + ". " + line.text);
          pick.append(node("span", "intake-number", line.n), node("span", "", line.text));
          row.append(pick);
        } else row.append(node("span", "intake-blank", line.n));
        rows.append(row);
      }
      const pager = renderPager({
        hasPrev: state.start > 1,
        hasNext: state.start + 30 <= preview.total,
        prevLabel: uiText("Назад на 30 строк"),
        nextLabel: uiText("Следующие 30 строк"),
        navClass: "pager",
        buttonClass: "intake-action",
        rangeClass: "pager-range",
        rangeText: preview.lines.length ? uiText("Строки ") + state.start + "–" + preview.lines[preview.lines.length - 1].n + uiText(" из ") + preview.total : uiText("В материале нет строк."),
        alwaysRender: true,
        onPrev: () => showSource(Math.max(1, state.start - 30)),
        onNext: () => showSource(state.start + 30),
        nodeFn: node,
        buttonFn: button
      });
      pagerHost.replaceChildren(pager);
      sourceFeedback.replaceChildren();
      state.sourceReady = true;
      callbacks.updateSubmit();
      if (target?.isConnected) target.scrollIntoView({block: "center"});
    } catch (error) {
      if (request === state.sourceRequest) sourceFeedback.replaceChildren(notice(error.message), button(uiText("Перечитать начало"), "intake-action", () => showSource(1)));
    }
  }
  return {source, rows, showSource};
}

export async function openIntakeForm(helpers, draftStore, view, vault, directions, path, binding, line = null) {
  const {node, link, option, labelled, notice, api, go, pageHead} = helpers;
  view.append(pageHead(vault + uiText(" · Входящие"), path.split("/").pop(), link(uiText("Ко входящим"), "#inbox", "button button-secondary")));
  const draftKey = JSON.stringify([binding, path]);
  const previous = draftStore.reviewDrafts.get(draftKey);
  if (previous) {
    await previous.resume(view, directions, line);
    return;
  }
  const form = node("form", "work-panel intake-form");
  form.append(node("h2", "work-heading", uiText("Разбор материала")));
  const picker = createPersonPicker(helpers, binding);
  const drafts = node("div", "intake-drafts");
  const empty = node("p", "empty-state", uiText("Пока не выбрано ни одной строки."));
  const feedback = node("div", "editor-feedback");
  feedback.setAttribute("aria-live", "polite");
  const submit = node("button", "button button-primary", uiText("Сохранить разбор"));
  submit.type = "submit";
  const remaining = node("select");
  remaining.name = "remaining";
  remaining.append(option("queue", uiText("Оставить остальные строки для Codex")), option("finish", uiText("Завершить разбор материала")));
  const actions = node("div", "work-tools");
  actions.append(submit);
  form.append(picker.searchRow, picker.candidatesFeedback, labelled(uiText("Карточка человека"), picker.selector), picker.newName, drafts, empty,
    labelled(uiText("После сохранения выбранных строк"), remaining), feedback, actions);
  const state = {path, binding, directions, entries: [], revision: null, start: 1, sourceRequest: 0, reselect: null, saving: false, sourceReady: false};
  let sourcePanel;
  function updateSubmit() {
    empty.hidden = state.entries.length > 0;
    submit.disabled = state.saving || !state.sourceReady || !state.entries.length || !state.directions.length || state.entries.some(entry => !entry.verified);
    const selected = new Set(state.entries.filter(entry => entry.verified).map(entry => entry.line));
    for (const pick of sourcePanel.rows.querySelectorAll("button[data-line]")) {
      pick.classList.toggle("line-in-use", selected.has(Number(pick.dataset.line)));
    }
  }
  function remember() { draftStore.reviewDrafts.set(draftKey, {resume}); }
  sourcePanel = createSourcePanel(helpers, state, {drafts, feedback, remaining, remember, updateSubmit});
  const layout = node("div", "intake-layout");
  layout.append(sourcePanel.source, form);
  view.append(layout);
  async function resume(nextView, currentDirections, targetLine) {
    state.directions = currentDirections;
    for (const entry of state.entries) {
      const selected = entry.direction.value;
      entry.direction.replaceChildren(option("", uiText("Выберите направление")), ...state.directions.map(d => option(d.id, d.title)));
      entry.direction.value = selected;
    }
    nextView.append(layout);
    await sourcePanel.showSource(state.start, targetLine);
  }
  form.addEventListener("input", remember);
  form.addEventListener("change", remember);
  if (!state.directions.length) form.append(node("p", "muted", uiText("Для разбора потребуется направление.")), link(uiText("Создать направление"), "#new/direction", "text-link"));
  updateSubmit();
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const invalid = state.entries.find(e => !e.text.value.trim() || !e.quote.textContent.includes(e.text.value.trim()));
    if (invalid) {
      feedback.replaceChildren(notice(uiText("Проверьте выдержку из строки ") + invalid.line + uiText(". Для разбора нужен дословный фрагмент.")));
      invalid.text.focus();
      return;
    }
    const person = picker.selector.value === "+" ? {name: picker.name.value.trim(), new: true} : {id: picker.selector.value};
    if (person.new && picker.key.value.trim()) person.key = picker.key.value.trim();
    const facts = state.entries.map(e => ({line: e.line, text: e.text.value.trim(), direction: e.direction.value, visibility: e.visibility.value, kind: e.kind.value}));
    // Both the source picker and the form can change the submitted facts.
    layout.inert = state.saving = true;
    updateSubmit();
    feedback.replaceChildren();
    try {
      const result = await api("inbox/process", {path, revision: state.revision, person, facts, remaining: remaining.value}, binding);
      draftStore.reviewDrafts.delete(draftKey);
      if (layout.isConnected) {
        draftStore.setLastSave({id: result.personId, personal: facts.some(f => f.visibility === "personal"),
          remainingQueued: result.remainingQueued, check: result.check, archiveIssue: result.archiveIssue});
        go(personURL(result.personId));
      }
    } catch (error) {
      feedback.append(notice(error.message));
      if (error.status === 409) await sourcePanel.showSource(1);
    } finally {
      layout.inert = state.saving = false;
      updateSubmit();
    }
  });
  await Promise.all([sourcePanel.showSource(1, line), picker.loadCandidates()]);
}
