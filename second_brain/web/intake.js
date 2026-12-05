import {uiText} from "./workspace-language.js";
import { batchViews } from "./batch.js";
import { capturePanel } from "./capture.js";
import { teamViews } from "./teams.js";
import { showToast } from "./toast.js";
import { checkSummary, issueLocation } from "./vault-check.js";

const OCR_EXT = /\.(?:png|jpe?g|webp|heic|heif|tiff?|bmp|gif|pdf)$/i;

const kinds = {role: uiText("Роль"), fact: uiText("Факт"), observation: uiText("Наблюдение")};
const access = {personal: uiText("Личное"), shared: uiText("Для общего поиска")};
const personURL = id => "#person/" + encodeURIComponent(id);
const paramsFor = data => new URLSearchParams(data).toString();

export function intakeViews(helpers) {
  const {node, link, button, option, section, labelled, notice, api, go, counted, pageHead, recordURL} = helpers;
  const batch = batchViews(helpers);
  const teams = teamViews(helpers);
  // Keep the composer for the lifetime of this workspace, including pending uploads.
  const composers = new Map();
  const reviewDrafts = new Map();
  const correctionDrafts = new Map();
  function personRow(person, direction) {
    const row = link("", personURL(person.id) + (direction ? "?" + paramsFor({direction}) : ""), "record-row");
    const copy = node("div", "record-main");
    copy.append(node("strong", "row-title", person.name), node("span", "record-path", person.path));
    row.append(node("span", "type-icon", person.name.slice(0, 1)), copy);
    return row;
  }

  function people(view, options) {
    return teams.directory(view, options, personRow);
  }

  async function inbox(view, {params, vault, binding, directions}) {
    const path = params.get("path");
    if (path) {
      const identity = await api("planning-vault");
      if (view.isConnected) await intakeForm(view, identity.name, directions, path, identity.binding);
      return;
    }
    const mode = params.get("view");
    if (mode === "triage" || mode === "questions" || mode === "rules") {
      await batch.page(view, vault, mode === "questions" ? "triage" : mode, params);
      return;
    }
    view.append(pageHead(vault, uiText("Входящие")));
    const panel = section(uiText("Материалы во входящих"));
    const list = node("div", "inbox-materials");
    panel.append(list);
    const review = section(uiText("Разбор в Codex"), "work-panel batch-start");
    const hint = node("p", "batch-instruction");
    hint.append(uiText("В чате хранилища напишите "), node("strong", "", uiText("«Разбери всё новое»")), ".");
    const controls = node("div", "work-tools");
    const questions = link(uiText("Вопросы владельцу"), "#inbox?view=triage", "button button-secondary");
    controls.append(questions, link(uiText("Правила направлений"), "#inbox?view=rules", "text-link"));
    review.append(hint, controls);
    const bottom = node("div", "inbox-bottom");
    bottom.append(panel, review);
    let request = 0;
    async function refresh() {
      const sequence = ++request;
      try {
        const {items, triageOpen} = await api("inbox");
        if (sequence !== request) return;
        questions.textContent = triageOpen ? uiText("Вопросы владельцу · ") + triageOpen : uiText("Вопросы владельцу");
        list.replaceChildren();
        for (const item of items) {
          const row = item.attachment ? node("div", "record-row") : link("", "#inbox?" + paramsFor({path: item.path}), "record-row");
          const copy = node("div", "record-main");
          copy.append(node("strong", "row-title", item.path.split("/").pop()), node("span", "record-path", item.path));
          const status = item.remainingQueued ? uiText("Остальные строки ждут Codex") : item.processed ? uiText("Оригинал сохранён") : uiText("Ожидает разбора");
          const side = node("span", "record-side", item.attachment ? uiText("Вложение · ") + status : status);
          if (item.attachment && OCR_EXT.test(item.path)) {
            const ocrBtn = button(uiText("Распознать текст (OCR)"), "intake-action", async event => {
              event.preventDefault();
              event.stopPropagation();
              if (ocrBtn.disabled) return;
              ocrBtn.disabled = true;
              ocrBtn.textContent = uiText("Распознаём текст…");
              try {
                await api("inbox/ocr", {path: item.path}, binding);
                showToast(uiText("Текст распознан и сохранён в Inbox"), {kind: "ok"});
                await refresh();
              } catch (error) {
                ocrBtn.disabled = false;
                ocrBtn.textContent = uiText("Распознать текст (OCR)");
                showToast(error.message, {kind: "error"});
              }
            });
            side.append(" ", ocrBtn);
          }
          row.append(node("span", "type-icon " + (item.attachment ? "type-attachment" : "type-note"), item.attachment ? "◇" : "↳"), copy, side);
          list.append(row);
        }
        if (!items.length) list.append(node("p", "muted", uiText("Здесь появятся сохранённые материалы.")));
      } catch (error) {
        if (sequence === request) list.replaceChildren(notice(error.message), button(uiText("Обновить список"), "intake-action", refresh));
      }
    }
    let composer = composers.get(binding);
    if (!composer) {
      const boundApi = (path, payload) => api(path, payload, binding);
      composer = capturePanel({...helpers, api:boundApi}, () => composer.dispatchEvent(new Event("inbox-saved", {bubbles:true})));
      composers.set(binding, composer);
    }
    view.addEventListener("inbox-saved", refresh);
    view.append(composer, bottom);
    await refresh();
  }

  async function intakeForm(view, vault, directions, path, binding) {
    view.append(pageHead(vault + uiText(" · Входящие"), path.split("/").pop(), link(uiText("Ко входящим"), "#inbox", "button button-secondary")));
    const draftKey = JSON.stringify([binding, path]);
    const previous = reviewDrafts.get(draftKey);
    if (previous) {
      await previous.resume(view, directions);
      return;
    }
    const source = section(uiText("Текст материала"));
    const original = node("div");
    source.append(node("p", "record-path", path), original, node("p", "muted", uiText("Выберите строку, которая подтверждает роль, факт или наблюдение.")));
    const rows = node("div", "intake-lines");
    const pages = node("div", "work-tools intake-pager");
    const sourceFeedback = node("div");
    source.append(rows, pages, sourceFeedback);

    const form = node("form", "work-panel intake-form");
    form.append(node("h2", "work-heading", uiText("Разбор материала")));
    const searchName = node("input");
    searchName.type = "search";
    const selector = node("select");
    selector.name = "person";
    selector.required = true;
    const newOption = () => option("+", uiText("Создать отдельную карточку человека"));
    selector.append(option("", uiText("Выберите человека")), newOption());
    const name = node("input");
    name.name = "name";
    const newName = node("div", "new-person-fields");
    const key = node("input");
    key.name = "personKey";
    const namesake = node("details", "person-history");
    namesake.append(node("summary", "", uiText("В материале два человека с одинаковым именем")),
      labelled(uiText("Ключ этого участника для повторного разбора"), key));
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
        if (offset) candidatesFeedback.append(button(uiText("Предыдущие участники"), "intake-action", () => loadCandidates(Math.max(0, offset-20), match)));
        if (truncated) candidatesFeedback.append(button(uiText("Следующие участники"), "intake-action", () => loadCandidates(offset+items.length, match)));
        if (!items.length && searchName.value.trim()) candidatesFeedback.append(node("p", "muted", uiText("Совпадений нет. Можно создать отдельную карточку.")));
      } catch (error) {
        if (request === candidateRequest) candidatesFeedback.replaceChildren(notice(error.message));
      }
    }

    const drafts = node("div", "intake-drafts");
    const empty = node("p", "muted", uiText("Пока не выбрано ни одной строки."));
    const feedback = node("div", "editor-feedback");
    feedback.setAttribute("aria-live", "polite");
    const submit = node("button", "button button-primary", uiText("Сохранить разбор"));
    submit.type = "submit";
    const remaining = node("select");
    remaining.name = "remaining";
    remaining.append(option("queue", uiText("Оставить остальные строки для Codex")), option("finish", uiText("Завершить разбор материала")));
    const actions = node("div", "work-tools");
    actions.append(submit);
    form.append(searchRow, candidatesFeedback, labelled(uiText("Карточка человека"), selector), newName, drafts, empty,
      labelled(uiText("После сохранения выбранных строк"), remaining), feedback, actions);
    const layout = node("div", "intake-layout");
    layout.append(source, form);
    view.append(layout);
    const entries = [];
    let revision = null, start = 1, sourceRequest = 0, reselect = null, saving = false, sourceReady = false;

    async function resume(nextView, currentDirections) {
      directions = currentDirections;
      for (const entry of entries) {
        const selected = entry.direction.value;
        entry.direction.replaceChildren(option("", uiText("Выберите направление")), ...directions.map(d => option(d.id, d.title)));
        entry.direction.value = selected;
      }
      nextView.append(layout);
      await showSource(start);
    }
    function remember() { reviewDrafts.set(draftKey, {resume}); }
    form.addEventListener("input", remember);
    form.addEventListener("change", remember);

    function updateSubmit() {
      empty.hidden = entries.length > 0;
      submit.disabled = saving || !sourceReady || !entries.length || !directions.length || entries.some(entry => !entry.verified);
      const selected = new Set(entries.filter(entry => entry.verified).map(entry => entry.line));
      for (const pick of rows.querySelectorAll("button[data-line]")) {
        pick.classList.toggle("line-in-use", selected.has(Number(pick.dataset.line)));
      }
    }
    function pickLine(line) {
      remember();
      if (reselect) {
        reselect.line = line.n;
        reselect.quote.textContent = line.text;
        reselect.verified = true;
        reselect.legend.textContent = uiText("Строка ") + line.n;
        reselect.relink.textContent = uiText("Сменить строку");
        reselect.text.focus();
        reselect = null;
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
        direction.append(option("", uiText("Выберите направление")), ...directions.map(d => option(d.id, d.title)));
        const visibility = node("select");
        for (const [key, label] of Object.entries(access)) visibility.append(option(key, label));
        const text = node("textarea");
        text.rows = 2;
        text.required = true;
        text.value = line.text.trim();
        const properties = node("div", "intake-properties");
        properties.append(labelled(uiText("Тип"), kind), labelled(uiText("Направление"), direction), labelled(uiText("Доступ"), visibility));
        const relink = button(uiText("Сменить строку"), "intake-action", () => {
          reselect = entry;
          sourceFeedback.replaceChildren(node("p", "muted", uiText("Выберите строку для этой формулировки.")));
          source.scrollIntoView({block:"start"});
          rows.querySelector("button")?.focus({preventScroll:true});
        });
        const entry = {line:line.n, legend, quote, text, kind, direction, visibility, relink, verified:true};
        entries.push(entry);
        const tools = node("div", "work-tools");
        tools.append(relink, button(uiText("Убрать"), "intake-action", () => {
          entries.splice(entries.indexOf(entry), 1);
          if (reselect === entry) reselect = null;
          fieldset.remove();
          updateSubmit();
        }));
        fieldset.append(legend, quote, properties, labelled(uiText("Дословная выдержка из строки"), text), tools);
        drafts.append(fieldset);
      }
      sourceFeedback.replaceChildren(node("p", "muted", uiText("Выбрана строка ") + line.n + "."));
      updateSubmit();
    }

    async function showSource(next) {
      const request = ++sourceRequest;
      sourceReady = false;
      updateSubmit();
      try {
        const preview = await api("inbox/preview?" + paramsFor({path, start:next, limit:30}), undefined, binding);
        if (request !== sourceRequest) return;
        if (revision && revision !== preview.revision) {
          for (const entry of entries) {
            entry.verified = false;
            entry.relink.textContent = uiText("Сверить с новой версией");
          }
          reselect = null;
          feedback.replaceChildren(notice(uiText("Материал изменился. Ваши формулировки сохранены в форме. Выберите для каждой строку в новой версии.")));
        }
        const newVersion = revision !== preview.revision;
        revision = preview.revision;
        remaining.disabled = preview.processed && !preview.remainingQueued;
        if (remaining.disabled) remaining.value = "finish";
        else if (newVersion) remaining.value = "queue";
        original.replaceChildren();
        if (preview.processed) original.append(link(uiText("Открыть сохранённый оригинал"), "/original/" + encodeURIComponent(revision), "text-link"));
        start = next;
        rows.replaceChildren();
        for (const line of preview.lines) {
          const row = node("div", "intake-line");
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
        pages.replaceChildren();
        if (start > 1) pages.append(button(uiText("Назад на 30 строк"), "intake-action", () => showSource(Math.max(1, start - 30))));
        pages.append(node("span", "muted", preview.lines.length ? uiText("Строки ") + start + "–" + preview.lines[preview.lines.length-1].n + uiText(" из ") + preview.total : uiText("В материале нет строк.")));
        if (start + 30 <= preview.total) pages.append(button(uiText("Следующие 30 строк"), "intake-action", () => showSource(start + 30)));
        sourceFeedback.replaceChildren();
        sourceReady = true;
        updateSubmit();
      } catch (error) {
        if (request === sourceRequest) sourceFeedback.replaceChildren(notice(error.message), button(uiText("Перечитать начало"), "intake-action", () => showSource(1)));
      }
    }
    if (!directions.length) form.append(node("p", "muted", uiText("Для разбора потребуется направление.")), link(uiText("Создать направление"), "#new/direction", "text-link"));
    updateSubmit();
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      const invalid = entries.find(e => !e.text.value.trim() || !e.quote.textContent.includes(e.text.value.trim()));
      if (invalid) {
        feedback.replaceChildren(notice(uiText("Проверьте выдержку из строки ") + invalid.line + uiText(". Для разбора нужен дословный фрагмент.")));
        invalid.text.focus();
        return;
      }
      const person = selector.value === "+" ? {name:name.value.trim(), new:true} : {id:selector.value};
      if (person.new && key.value.trim()) person.key = key.value.trim();
      const facts = entries.map(e => ({line:e.line, text:e.text.value.trim(), direction:e.direction.value, visibility:e.visibility.value, kind:e.kind.value}));
      saving = true;
      updateSubmit();
      feedback.replaceChildren();
      try {
        const result = await api("inbox/process", {path, revision, person, facts, remaining:remaining.value}, binding);
        reviewDrafts.delete(draftKey);
        if (layout.isConnected) {
          lastSave = {id:result.personId, personal:facts.some(f => f.visibility === "personal"),
            remainingQueued:result.remainingQueued, check:result.check, archiveIssue:result.archiveIssue};
          go(personURL(result.personId));
        }
      } catch (error) {
        feedback.append(notice(error.message));
        if (error.status === 409) await showSource(1);
      } finally {
        saving = false;
        updateSubmit();
      }
    });
    await Promise.all([showSource(1), loadCandidates()]);
  }

  async function person(view, {id, params, vault, binding, directions}) {
    const personal = params.get("personal") === "1";
    const direction = params.get("direction");
    const scope = direction ? {direction} : {};
    const args = {id, ...scope, ...(personal ? {personal:1} : {})};
    const endpoint = "person?" + paramsFor(args);
    let current = await api(endpoint);
    const draftKey = "second-brain:person-correction:" + JSON.stringify([binding, id, personal, direction]);
    let draft = correctionDrafts.get(draftKey);
    if (!draft) {
      try { draft = JSON.parse(sessionStorage.getItem(draftKey)); } catch { /* Browser storage is optional. */ }
    }
    function remember(value) {
      draft = value;
      if (value) correctionDrafts.set(draftKey, value);
      else correctionDrafts.delete(draftKey);
      try {
        if (value) sessionStorage.setItem(draftKey, JSON.stringify(value));
        else sessionStorage.removeItem(draftKey);
      } catch { /* The draft stays available for navigation inside this workspace. */ }
    }
    const listURL = "#people" + (direction ? "?" + paramsFor(scope) : "");
    const changeScope = personal ? scope : {...scope, personal:1};
    const toggle = link(personal ? uiText("Скрыть личные сведения") : uiText("Показать личные сведения"), personURL(id) + (Object.keys(changeScope).length ? "?" + paramsFor(changeScope) : ""), "button button-secondary");
    const caption = direction ? directions.find(d => d.id === direction)?.title || uiText("Направление") : vault;
    view.append(pageHead(caption + uiText(" · Люди"), current.name, toggle, link(uiText("К списку"), listURL, "text-link")));
    const panel = section(uiText("Сведения о человеке"));
    panel.append(node("p", "record-path", current.path));
    if (personal) panel.append(node("p", "muted", uiText("Открыты общие и личные сведения.")));
    view.append(panel);
    const list = node("div", "person-facts");
    panel.append(list);
    if (lastSave && lastSave.id === id) {
      const status = node("p", "intake-success", lastSave.personal && !personal ? uiText("Разбор сохранён. Личные сведения доступны по кнопке выше.") : uiText("Разбор сохранён."));
      if (lastSave.remainingQueued) status.append(uiText(" Остальные строки ждут разбора в Codex."));
      if (lastSave.archiveIssue) status.append(uiText(" Перенос в архив отложен. ") + lastSave.archiveIssue.reason);
      status.append(" " + checkSummary(lastSave.check, counted));
      if (lastSave.check.status !== "ok") {
        const first = lastSave.check.issues.items[0];
        if (first) status.append(" " + first.message, node("code", "record-path", issueLocation(first)));
        status.append(" ", link(uiText("Проверить хранилище"), "#check", "text-link"));
      }
      status.setAttribute("role", "status");
      panel.prepend(status);
      lastSave = null;
    }
    function renderFacts() {
      list.replaceChildren();
      if (!current.facts.length) list.append(node("p", "muted", personal ? uiText("В этой области пока нет подтверждённых сведений.") : uiText("В этой области пока нет общих сведений.")));
      let resume;
      for (const fact of current.facts) {
        const card = node("article", "person-fact");
        const tags = node("div", "person-scope");
        tags.append(node("strong", "", kinds[fact.kind] || fact.kind));
        const area = directions.find(d => d.id === fact.direction);
        tags.append(area ? link(area.title, recordURL(area.id), "text-link") : node("span","",uiText("Направление отсутствует")));
        tags.append(node("span", fact.visibility === "personal" ? "personal-mark" : "", access[fact.visibility]));
        const text = node("blockquote", "intake-quote", fact.text);
        const actions = node("div", "work-tools");
        const source = "/evidence/" + encodeURIComponent(id) + "/" + encodeURIComponent(fact.id) + (personal && fact.visibility === "personal" ? "?personal=1" : "");
        actions.append(link(uiText("Оригинал · строка ") + fact.line, source, "text-link"));
        const edit = button(uiText("Уточнить"), "intake-action", () => {
          edit.hidden = true;
          const otherEdits = [...list.querySelectorAll(".edit-person-fact")].filter(b => b !== edit);
          otherEdits.forEach(b => { b.disabled = true; });
          const editor = correctionForm(fact, () => {
            remember(null);
            editor.remove();
            edit.hidden = false;
            otherEdits.forEach(b => { b.disabled = false; });
            edit.focus();
          });
          card.append(editor);
          editor.querySelector("textarea").focus();
        });
        edit.classList.add("edit-person-fact");
        if (draft?.factId === fact.id) resume = edit;
        actions.append(edit);
        card.append(tags, text, actions);
        if (fact.history?.length) {
          const history = node("details", "person-history");
          history.append(node("summary", "", uiText("История формулировки")));
          const versions = node("ol");
          for (const change of fact.history) {
            const item = node("li");
            const actions = {imported:uiText("При разборе"), corrected:uiText("После уточнения"), observed:uiText("После правки в файле")};
            item.append(node("small","muted", actions[change.action] || uiText("Формулировка")), node("p","",change.text));
            versions.append(item);
          }
          history.append(versions);
          card.append(history);
        }
        list.append(card);
      }
      resume?.click();
    }

    function correctionForm(fact, cancel) {
      const restored = draft?.factId === fact.id ? draft : null;
      let revision = restored?.revision || current.revision;
      const form = node("form", "fact-correction");
      const input = node("textarea");
      input.rows = 3;
      input.required = true;
      input.value = restored?.text ?? fact.text;
      function saveDraft() { remember({factId:fact.id, revision, text:input.value}); }
      input.addEventListener("input", saveDraft);
      const feedback = node("div", "editor-feedback");
      feedback.setAttribute("aria-live", "polite");
      const save = node("button", "button button-primary", uiText("Сохранить уточнение"));
      save.type = "submit";
      const controls = node("div", "work-tools");
      controls.append(save, button(uiText("Отмена"), "intake-action", cancel));
      form.append(labelled(uiText("Уточнённая формулировка"), input), feedback, controls);
      form.addEventListener("submit", async event => {
        event.preventDefault();
        if (save.disabled) return;
        save.disabled = true;
        feedback.replaceChildren();
        try {
          await api("person/correct", {id, factId:fact.id, revision, text:input.value.trim(), personal}, binding);
          remember(null);
          current = await api(endpoint);
          renderFacts();
        } catch (error) {
          feedback.append(notice(error.message));
          if (error.status !== 409) { save.disabled = false; return; }
          try {
            const latest = await api(endpoint);
            const updated = latest.facts.find(f => f.id === fact.id);
            if (!updated) { feedback.append(node("p","muted",uiText("Сведение больше не доступно в этой области."))); return; }
            feedback.append(node("strong","",uiText("Текущая формулировка в файле")), node("blockquote","intake-quote", updated.text),
              button(uiText("Сверил с файлом — продолжить"), "button button-secondary", () => {
                revision = latest.revision;
                saveDraft();
                feedback.replaceChildren(node("p","muted",uiText("Проверьте свой текст перед сохранением.")));
                save.disabled = false;
                input.focus();
              }));
          } catch (latestError) {
            feedback.append(notice(latestError.message));
            save.disabled = false;
          }
        }
      });
      return form;
    }
    renderFacts();
    await teams.personTeams(view, current);
  }

  let lastSave = null;
  return {inbox, people, person};
}
