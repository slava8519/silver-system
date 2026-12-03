import {demoText} from "./demo-language.js";
import { mountCleanup } from "./demo-cleanup.js";

(() => {
  const home = document.getElementById("home");
  const detail = document.getElementById("detail");
  const guideError = document.getElementById("guide-error");
  const homeTitle = document.title;
  let guide;
  let seen = new Set();
  let progressKey;
  let justSaved;
  let draft = { title: "", noteTitle: "", body: "" };
  let pendingCreate;
  let resumedQuestion;

  function restoreLanguageSwitch() {
    try {
      const key = "second-brain.demo.switch." + guide.vaultId;
      const saved = JSON.parse(sessionStorage.getItem(key));
      sessionStorage.removeItem(key);
      if (!saved) return;
      for (const name of Object.keys(draft)) {
        if (typeof saved.draft?.[name] === "string") draft[name] = saved.draft[name];
      }
      pendingCreate = saved.pendingCreate;
      if (saved.hash === location.hash) resumedQuestion = saved.question;
    } catch { /* Session storage is optional. */ }
  }

  document.querySelector("[data-language-switch]")?.addEventListener("click", event => {
    if (!guide) return;
    const selected = detail.querySelector(".question-button[aria-pressed=true]");
    const question = selected && {id: selected.dataset.question,
      open: detail.querySelector(".source-button")?.getAttribute("aria-expanded") === "true"};
    try {
      sessionStorage.setItem("second-brain.demo.switch." + guide.vaultId,
        JSON.stringify({hash: location.hash, question, draft, pendingCreate}));
    } catch {
      if (Object.values(draft).some(Boolean) && !window.confirm(demoText(
        "Черновик не удастся перенести. Переключить язык и потерять введённый текст?",
        "This browser cannot keep your draft. Switch languages and discard the text?"))) event.preventDefault();
    }
  });

  function el(tag, className, content) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (content !== undefined) element.textContent = content;
    return element;
  }

  function link(text, href, className = "button button-secondary") {
    const a = el("a", className, text);
    a.href = href;
    return a;
  }

  function button(text, className) {
    const b = el("button", className, text);
    b.type = "button";
    return b;
  }

  async function api(path, payload) {
    let response;
    const headers = {"X-Brain-Language": document.documentElement.lang};
    try {
      response = await fetch("/api/" + path, payload === undefined
        ? { cache: "no-store", headers }
        : { method: "POST", headers: {...headers, "Content-Type": "application/json"}, body: JSON.stringify(payload) });
    } catch {
      throw new Error(demoText("Не удалось связаться с локальным хранилищем. Проверьте, что деморежим запущен.", "Could not reach the local vault. Check that the demo server is running."));
    }
    let data;
    try {
      data = await response.json();
    } catch {
      throw new Error(demoText("Хранилище вернуло неожиданный ответ. Попробуйте ещё раз.", "The vault returned an unexpected response. Try again."));
    }
    if (!response.ok) {
      const error = new Error(data.error || demoText("Не удалось выполнить запрос.", "The request failed."));
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function errorMessage(error) {
    const message = el("p", "field-error", error.message);
    message.setAttribute("role", "alert");
    return message;
  }

  function complete(scenario) {
    return scenario.questions.length > 0 && scenario.questions.every(q => seen.has(q.id));
  }

  function updateProgress() {
    const count = guide.scenarios.filter(complete).length;
    const total = guide.scenarios.length;
    const startLabel = document.querySelector(".hero-start")?.firstChild;
    if (startLabel?.nodeType === Node.TEXT_NODE) {
      let action = demoText("Начать знакомство", "Start the guide");
      if (count === total && total) action = demoText("Добавить своё направление", "Add your own area");
      else if (seen.size) action = demoText("Продолжить знакомство", "Continue the guide");
      startLabel.textContent = action + " ";
    }
    document.querySelectorAll("[data-progress]").forEach(node => {
      node.textContent = count + demoText(" из ", " of ") + total + demoText(" пройдено", " completed");
    });
    document.querySelectorAll("[data-progress-bar]").forEach(node => {
      node.style.width = (total ? count / total * 100 : 0) + "%";
      node.setAttribute("aria-valuenow", String(count));
      node.setAttribute("aria-valuemax", String(total));
    });
    document.querySelectorAll("[data-completed]").forEach(node => {
      const scenario = guide.scenarios.find(item => String(item.id) === node.dataset.completed);
      node.hidden = !scenario || !complete(scenario);
    });
  }

  function markSeen(id) {
    if (!seen.has(id)) {
      seen.add(id);
      try { localStorage.setItem(progressKey, JSON.stringify([...seen])); } catch { /* Optional browser storage. */ }
      updateProgress();
    }
  }

  function go(hash) {
    if (location.hash === hash) renderRoute();
    else location.hash = hash;
  }

  function header(backHref, backText, title, intro, eyebrow) {
    const h = el("header", "detail-header");
    h.append(link("← " + backText, backHref, "back-link"));
    if (eyebrow) h.append(el("p", "eyebrow", eyebrow));
    const heading = el("h1", "detail-title", title);
    heading.tabIndex = -1;
    h.append(heading);
    if (intro) h.append(el("p", "detail-intro", intro));
    return h;
  }

  function showSource(source) {
    const section = el("section", "source-view");
    section.setAttribute("aria-label", demoText("Фрагмент исходного Markdown-файла", "Excerpt from the Markdown source"));
    section.tabIndex = -1;
    const range = source.start === source.end
      ? demoText("строка ", "line ") + source.start : demoText("строки ", "lines ") + source.start + "–" + source.end;
    section.append(el("h3", "source-path", source.path), el("p", "source-range", range));
    const lines = el("div", "source-lines");
    for (const item of source.lines) {
      const matched = item.n >= source.start && item.n <= source.end;
      const row = el("div", "source-line" + (matched ? " highlight" : ""));
      row.append(el("span", "line-number", item.n), el("code", "line-text", item.text || " "));
      lines.append(row);
    }
    section.append(lines);
    return section;
  }

  function questionHash(query) {
    return "#ask?" + new URLSearchParams({ q: query });
  }

  function freeQuestionForm(value = "") {
    const form = document.getElementById("question-form").content.firstElementChild.cloneNode(true);
    const input = form.elements.query;
    input.value = value;
    input.addEventListener("input", () => input.setCustomValidity(""));
    form.addEventListener("submit", event => {
      event.preventDefault();
      const query = input.value.trim();
      if (query) go(questionHash(query));
      else {
        input.setCustomValidity(demoText("Введите вопрос или слова из записи.", "Enter a question or some words from the record."));
        input.reportValidity();
      }
    });
    const suggestion = form.querySelector(".suggested-query");
    if (guide?.suggestedQuery) suggestion.textContent = guide.suggestedQuery;
    suggestion.addEventListener("click", () => {
      input.value = suggestion.textContent;
      input.setCustomValidity("");
      form.requestSubmit();
    });
    return form;
  }

  function citationLink(query, item, position) {
    const wrapper = el("div", "citation");
    const fragment = el("div", "citation-fragment");
    fragment.id = "citation-" + position;
    fragment.hidden = true;
    const anchor = link("", "", "citation-link");
    anchor.setAttribute("aria-expanded", "false");
    anchor.setAttribute("aria-controls", fragment.id);
    wrapper.append(anchor, fragment);
    let source = item.source;

    function label() {
      anchor.textContent = source.path + demoText(" · строка ", " · line ") + source.start;
      anchor.href = source.href;
    }

    async function open() {
      fragment.setAttribute("aria-busy", "true");
      fragment.hidden = false;
      fragment.textContent = demoText("Открываем запись…", "Opening the record…");
      anchor.setAttribute("aria-expanded", "true");
      try {
        const fresh = await api("citation", {
          id: source.id || item.id, line: source.start, ref: source.ref,
          archivePlan: source.archivePlan, section: source.section
        });
        if (!wrapper.isConnected) return;
        source = fresh;
        label();
        fragment.replaceChildren(showSource(source));
      } catch (error) {
        const retry = button(demoText("Повторить вопрос", "Ask again"), "button button-secondary");
        retry.addEventListener("click", () => go(questionHash(query)));
        fragment.replaceChildren(errorMessage(error), retry);
      } finally {
        fragment.removeAttribute("aria-busy");
      }
    }
    anchor.addEventListener("click", event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (fragment.hasAttribute("aria-busy")) return;
      if (fragment.hidden) open();
      else {
        fragment.hidden = true;
        anchor.setAttribute("aria-expanded", "false");
      }
    });
    label();
    return wrapper;
  }

  async function queryResults(results, query) {
    const status = el("p", "query-status", demoText("Ищем в трёх направлениях…", "Searching all three areas…"));
    status.setAttribute("role", "status");
    results.append(status);
    try {
      const response = await api("ask", { query });
      if (!results.isConnected) return;
      if (response.items.length && !response.message) {
        status.className = "sr-only";
        status.textContent = demoText("Записей в ответе — ", "Records in this answer: ") + response.items.length + ".";
      } else {
        status.textContent = response.message || demoText("В записях нет ответа на этот вопрос.", "No record answers this question.");
      }
      if (response.items.length) {
        results.prepend(el("h2", "panel-heading", demoText("Ответ по записям", "Answer from your records")));
        const list = el("div", "answer-records");
        response.items.forEach((item, index) => {
          const card = el("article", "query-record");
          card.append(el("h3", "record-heading", item.label || item.title));
          card.append(el("p", item.supported ? "record-answer" : "record-missing", item.answer));
          if (item.source) card.append(citationLink(query, item, index));
          list.append(card);
        });
        results.append(list);
      }
    } catch (error) {
      if (!results.isConnected) return;
      const retry = button(demoText("Повторить поиск", "Search again"), "button button-secondary");
      retry.addEventListener("click", () => go(questionHash(query)));
      results.replaceChildren(errorMessage(error), retry);
    }
  }

  function askPage(params) {
    const query = (params.get("q") || "").trim();
    detail.append(header("#home", demoText("Все примеры", "All examples"), demoText("Спросить по записям", "Ask your records"),
      demoText("Задайте вопрос по одному или нескольким из трёх направлений.", "Ask about one or more of the three areas.")));
    const box = el("div", "panel query-form-panel");
    box.append(freeQuestionForm(query));
    detail.append(box);
    if (query) {
      const results = el("section", "query-results");
      results.setAttribute("aria-label", demoText("Ответ на вопрос", "Answer to the question"));
      detail.append(results);
      queryResults(results, query);
    }
  }

  // Re-read the answer and its source together when the reader opens the file.
  function answerPanel(placeholder) {
    const panel = el("section", "panel answer-panel");
    const heading = el("h2", "panel-heading", demoText("Ответ", "Answer"));
    const content = el("div", "answer-content");
    const status = el("span", "sr-only");
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    panel.append(heading, content, status);
    let revision = 0;

    function reset() {
      revision++;
      content.replaceChildren(el("p", "answer-placeholder", placeholder));
      panel.removeAttribute("aria-busy");
      status.textContent = "";
    }

    async function ask(payload, onSource, opened = false) {
      const version = ++revision;
      panel.setAttribute("aria-busy", "true");
      const loading = opened ? demoText("Открываем файл…", "Opening the file…") : demoText("Ищем в записях…", "Searching your records…");
      if (!opened) content.replaceChildren(el("p", "answer-placeholder", loading));
      status.textContent = loading;
      try {
        const result = await api("ask", payload);
        if (version !== revision || !panel.isConnected) return;
        content.replaceChildren(el("p", "answer-text", result.answer));
        panel.removeAttribute("aria-busy");
        status.textContent = result.answer;
        if (!result.source) return;

        const disclosure = button(opened ? demoText("Скрыть источник", "Hide source") : demoText("Открыть источник", "Open source"), "source-button");
        disclosure.setAttribute("aria-expanded", String(opened));
        const sourceId = "active-source";
        const source = showSource(result.source);
        source.id = sourceId;
        source.hidden = !opened;
        disclosure.setAttribute("aria-controls", sourceId);
        disclosure.addEventListener("click", () => {
          if (source.hidden) {
            disclosure.disabled = true;
            ask(payload, onSource, true);
          } else {
            source.hidden = true;
            disclosure.textContent = demoText("Открыть источник", "Open source");
            disclosure.setAttribute("aria-expanded", "false");
          }
        });
        content.append(disclosure, source);
        if (opened) {
          if (onSource) onSource();
          source.focus({ preventScroll: true });
          if (window.matchMedia("(max-width: 720px)").matches) source.scrollIntoView({ block: "nearest" });
        } else if (window.matchMedia("(max-width: 720px)").matches) {
          panel.scrollIntoView({ block: "nearest" });
        }
      } catch (error) {
        if (version !== revision || !panel.isConnected) return;
        panel.removeAttribute("aria-busy");
        status.textContent = "";
        const retry = button(opened ? demoText("Открыть ещё раз", "Open again") : demoText("Повторить поиск", "Search again"), "button button-secondary");
        retry.addEventListener("click", () => ask(payload, onSource, opened));
        content.replaceChildren(errorMessage(error), retry);
      }
    }
    reset();
    return { panel, ask, reset };
  }

  function scenarioPage(scenario) {
    const index = guide.scenarios.indexOf(scenario);
    const chapter = header("#home", demoText("Все примеры", "All examples"), scenario.title, scenario.description,
      demoText("Пример ", "Example ") + (index + 1) + demoText(" из ", " of ") + guide.scenarios.length);
    chapter.classList.add("chapter-header", "chapter-" + scenario.id);
    detail.append(chapter);
    const row = el("div", "detail-layout");
    const controls = el("section", "panel questions-panel");
    controls.append(el("h2", "panel-heading", demoText("Выберите вопрос", "Choose a question")));
    if (scenario.questions.some(q => q.sourceLanguage === "ru"))
      controls.append(el("p", "direction-note", "This vault contains the original Russian examples. Answers cite the Russian records."));
    const questions = el("div", "questions");
    const answers = answerPanel(demoText("Задайте вопрос и откройте строку, на которую опирается ответ.", "Choose a question to see the answer and its source line."));
    const actions = el("nav", "detail-actions");
    actions.setAttribute("aria-label", demoText("Продолжить знакомство", "Continue the guide"));
    const buttons = new Map();
    let selected;

    function syncQuestions() {
      for (const q of scenario.questions) {
        const b = buttons.get(q.id);
        b.setAttribute("aria-pressed", String(q.id === selected));
        const checked = seen.has(q.id);
        b.classList.toggle("was-read", checked);
        b.querySelector(".question-mark").textContent = checked ? "✓" : "↗";
        const description = [checked && demoText("Источник просмотрен.", "Source viewed."), q.goal && q.recordTitle, q.goal, q.text];
        b.setAttribute("aria-label", description.filter(Boolean).join(" "));
      }
    }

    function nextAction() {
      actions.replaceChildren();
      const nextQuestion = scenario.questions.find(q => !seen.has(q.id));
      if (nextQuestion && nextQuestion.id !== selected && selected && seen.has(selected)) {
        const next = button(demoText("Следующий вопрос →", "Next question →"), "button button-primary");
        next.addEventListener("click", () => {
          const target = buttons.get(nextQuestion.id);
          target.focus();
          target.click();
        });
        actions.append(next);
      }
      const later = [...guide.scenarios.slice(index + 1), ...guide.scenarios.slice(0, index)];
      const nextExample = later.find(s => !complete(s));
      const primary = complete(scenario) ? "button button-primary" : "button button-secondary";
      if (nextExample) actions.append(link(demoText("Следующий пример →", "Next example →"), "#example/" + nextExample.id, primary));
      else actions.append(link(demoText("Добавить своё направление →", "Add your own area →"), "#new", primary));
    }

    function chooseQuestion(id, open = false) {
      selected = id;
      syncQuestions();
      nextAction();
      answers.ask({ questionId: id }, () => {
        markSeen(id);
        syncQuestions();
        nextAction();
      }, open);
    }

    for (const question of scenario.questions) {
      const b = button("", "question-button");
      b.dataset.question = question.id;
      const mark = el("span", "question-mark");
      mark.setAttribute("aria-hidden", "true");
      const copy = el("span", "question-copy");
      if (question.goal) {
        copy.append(el("strong", "question-project", question.recordTitle), el("small", "question-goal", question.goal));
      }
      copy.append(el("span", "question-label", question.text));
      b.append(copy, mark);
      b.addEventListener("click", () => chooseQuestion(question.id));
      questions.append(b);
      buttons.set(question.id, b);
    }
    controls.append(questions, link(demoText("Задать свой вопрос по трём направлениям →", "Ask your own question across all three areas →"), "#ask", "ask-other"));
    row.append(controls, answers.panel);
    detail.append(row, actions);
    if (resumedQuestion && buttons.has(resumedQuestion.id)) {
      chooseQuestion(resumedQuestion.id, resumedQuestion.open);
      resumedQuestion = null;
    } else {
      syncQuestions();
      nextAction();
    }
  }

  function minePage() {
    detail.append(header("#home", demoText("Все примеры", "All examples"), demoText("Мои направления", "My areas"),
      demoText("Здесь собраны ваши направления и связанные с ними записи.", "Browse your areas and their records.")));
    if (guide.custom.length) {
      const list = el("div", "direction-list");
      for (const direction of guide.custom) {
        const a = link("", "#direction/" + encodeURIComponent(direction.id), "panel direction-link");
        a.append(el("h2", "panel-heading", direction.title));
        if (direction.notes.length) a.append(el("p", "direction-note", direction.notes.map(n => n.title).join(" · ")));
        a.append(el("span", "back-link", demoText("Открыть направление →", "Open area →")));
        list.append(a);
      }
      detail.append(list);
    }
    const cta = el("div", guide.custom.length ? "detail-actions" : "panel empty-state");
    if (!guide.custom.length) cta.append(el("h2", "panel-heading", demoText("Какую тему хотите запомнить?", "What would you like to keep track of?")),
      el("p", "detail-intro", demoText("Добавьте свою тему и сохраните в ней первый факт.", "Add a topic and save your first note about it.")));
    cta.append(link(demoText("Добавить направление", "Add an area"), "#new", "button button-primary"));
    detail.append(cta);
  }

  function field(form, name, labelText, placeholder, multiline) {
    const group = el("div", "form-field");
    const label = el("label", "", labelText);
    const input = el(multiline ? "textarea" : "input");
    input.name = name;
    input.id = "field-" + name;
    input.placeholder = placeholder;
    input.required = true;
    input.maxLength = multiline ? 6000 : 140;
    input.value = draft[name];
    if (multiline) input.rows = 4;
    label.htmlFor = input.id;
    group.append(label, input);
    form.append(group);
    input.addEventListener("input", () => { draft[name] = input.value; input.setCustomValidity(""); });
    return input;
  }

  function newPage() {
    detail.append(header("#mine", demoText("Мои направления", "My areas"), demoText("Своё направление", "Your own area"),
      demoText("Выберите тему и запишите одну подробность, к которой захотите вернуться.", "Choose a topic and write down a detail you want to find again.")));
    const form = el("form", "panel direction-form");
    const title = field(form, "title", demoText("Название направления", "Area name"), demoText("Например, «Сад»", "For example, Garden"), false);
    const note = field(form, "noteTitle", demoText("Название первой заметки", "First note title"), demoText("Например, «Рассада на окне»", "For example, Seedlings on the windowsill"), false);
    const body = field(form, "body", demoText("Что хотите запомнить?", "What would you like to remember?"), demoText("Запишите наблюдение своими словами", "Write an observation in your own words"), true);
    const errors = el("div", "form-feedback");
    const submit = el("button", "button button-primary", demoText("Сохранить направление", "Save area"));
    submit.type = "submit";
    form.append(errors, submit);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      for (const input of [title, note, body]) {
        if (!input.value.trim()) {
          input.setCustomValidity(demoText("Заполните это поле.", "Fill in this field."));
          input.reportValidity();
          return;
        }
      }
      const values = { title: title.value.trim(), noteTitle: note.value.trim(), body: body.value.trim() };
      const signature = JSON.stringify(values);
      if (pendingCreate?.signature !== signature)
        pendingCreate = { signature, id: crypto.randomUUID() };
      const requestId = pendingCreate.id;
      errors.replaceChildren();
      submit.disabled = true;
      submit.textContent = demoText("Сохраняем…", "Saving…");
      form.setAttribute("aria-busy", "true");
      try {
        const created = await api("directions", { ...values, requestId });
        const existing = guide.custom.findIndex(d => d.id === created.id);
        if (existing < 0) guide.custom.push(created);
        else guide.custom[existing] = created;
        if (pendingCreate?.id === requestId) pendingCreate = undefined;
        if (JSON.stringify({ title: draft.title.trim(), noteTitle: draft.noteTitle.trim(), body: draft.body.trim() }) === signature)
          draft = { title: "", noteTitle: "", body: "" };
        if (form.isConnected) {
          justSaved = created.id;
          go("#direction/" + encodeURIComponent(created.id));
        }
      } catch (error) {
        if (form.isConnected) errors.replaceChildren(errorMessage(error));
      } finally {
        form.removeAttribute("aria-busy");
        submit.disabled = false;
        submit.textContent = demoText("Сохранить направление", "Save area");
      }
    });
    detail.append(form);
  }

  function directionPage(direction) {
    const intro = justSaved === direction.id
      ? demoText("Направление и первая заметка сохранены. Теперь найдите свой факт.", "Your area and first note are saved. Try finding the detail you recorded.")
      : demoText("Найдите факт в заметке и проверьте строку источника.", "Find a fact in the note and check its source line.");
    justSaved = undefined;
    detail.append(header("#mine", demoText("Мои направления", "My areas"), direction.title, intro));
    if (!direction.notes.length) {
      detail.append(el("p", "panel empty-state", demoText("В направлении пока нет заметок.", "This area has no notes yet.")));
      return;
    }
    const row = el("div", "detail-layout");
    const form = el("form", "panel custom-search");
    form.append(el("h2", "panel-heading", demoText("Поиск по заметке", "Search a note")));
    const note = el("select");
    for (const item of direction.notes) {
      const option = el("option", "", item.title);
      option.value = item.id;
      note.append(option);
    }
    const noteField = el("div", "form-field");
    if (direction.notes.length === 1) {
      noteField.append(el("p", "direction-note", direction.notes[0].title));
    } else {
      const noteLabel = el("label", "", demoText("Заметка", "Note"));
      note.id = "note-choice";
      noteLabel.htmlFor = note.id;
      noteField.append(noteLabel, note);
    }
    const queryField = el("div", "form-field");
    const label = el("label", "", demoText("Ваш вопрос", "Your question"));
    const query = el("input");
    query.type = "search";
    query.required = true;
    query.maxLength = 1000;
    query.id = "custom-query";
    label.htmlFor = query.id;
    query.placeholder = demoText("Что вы хотите вспомнить?", "What would you like to find?");
    queryField.append(label, query);
    const search = el("button", "button button-primary", demoText("Найти ответ", "Find the answer"));
    search.type = "submit";
    form.append(noteField, queryField, search);
    const answers = answerPanel(demoText("Здесь появится найденный в заметке фрагмент.", "The matching passage from the note will appear here."));
    note.addEventListener("change", () => answers.reset());
    query.addEventListener("input", () => query.setCustomValidity(""));
    form.addEventListener("submit", event => {
      event.preventDefault();
      const text = query.value.trim();
      if (!text) {
        query.setCustomValidity(demoText("Введите вопрос или слова из заметки.", "Enter a question or some words from the note."));
        query.reportValidity();
        return;
      }
      answers.ask({ noteId: note.value, query: text });
    });
    row.append(form, answers.panel);
    detail.append(row);
  }

  function renderRoute() {
    if (!guide) return;
    const hash = location.hash.slice(1);
    const [locationPath] = hash.split("?");
    const [route = "home", id] = locationPath.split("/");
    if (route === "start") {
      const next = guide.scenarios.find(s => !complete(s));
      const to = next ? "#example/" + next.id : "#new";
      history.replaceState(null, "", to);
      return renderRoute();
    }
    const selected = guide.scenarios.find(s => String(s.id) === id);
    const custom = guide.custom.find(d => encodeURIComponent(d.id) === id);
    const showHome = !(route === "ask" || route === "mine" || route === "new" || (route === "example" && selected) || (route === "direction" && custom));
    home.hidden = !showHome;
    detail.hidden = showHome;
    detail.replaceChildren();
    const activeNav = showHome || route === "example" || route === "ask" ? "home" : "mine";
    document.querySelectorAll("[data-nav]").forEach(node => {
      if (node.dataset.nav === activeNav) node.setAttribute("aria-current", "page");
      else node.removeAttribute("aria-current");
    });
    if (showHome) document.title = homeTitle;
    else {
      if (route === "ask") askPage(new URLSearchParams(hash.slice(locationPath.length + 1)));
      if (route === "example") scenarioPage(selected);
      if (route === "mine") minePage();
      if (route === "new") newPage();
      if (route === "direction") directionPage(custom);
      const heading = detail.querySelector("h1");
      document.title = heading.textContent + demoText(" · Второй мозг", " · Second Brain");
      heading.focus({ preventScroll: true });
    }
    window.scrollTo(0, 0);
  }

  async function loadGuide() {
    if (guideError) guideError.hidden = true;
    try {
      guide = await api("guide");
      document.getElementById("home-question").replaceChildren(freeQuestionForm());
      progressKey = "second-brain.demo.progress.v1." + (guide.vaultId || location.host);
      restoreLanguageSwitch();
      try {
        const saved = JSON.parse(localStorage.getItem(progressKey));
        if (Array.isArray(saved)) seen = new Set(saved);
      } catch { /* The walkthrough also works without browser storage. */ }
      updateProgress();
      renderRoute();
    } catch (error) {
      if (guideError) {
        const retry = button(demoText("Повторить", "Try again"), "button button-secondary");
        retry.addEventListener("click", loadGuide);
        guideError.replaceChildren(errorMessage(error), retry);
        guideError.hidden = false;
      }
    }
  }

  document.querySelector(".skip-link")?.addEventListener("click", event => {
    event.preventDefault();
    document.getElementById("content").focus();
  });
  mountCleanup(document.getElementById("guide-cleanup"), api, el, {guide:true});
  window.addEventListener("hashchange", renderRoute);
  loadGuide();
})();
