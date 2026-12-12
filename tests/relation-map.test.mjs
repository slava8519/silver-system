import assert from "node:assert/strict";
import test from "node:test";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {mountRelationMap, relationCardURL, relationSourceLabel} from "../second_brain/web/map/relation-map.js";
import {
  cardType,
  createSourceDetails,
  mapURL,
  relationCaption,
  showMapProblem,
  showMapWarnings,
} from "../second_brain/web/map/relation-map-source.js";
import {
  cardAnnotation,
  mountGroupList,
  readMapOffset,
  renderDirectoryPage,
  renderFocusPage,
  renderMapNav,
  renderMapPage,
  setMapOffset,
} from "../second_brain/web/map/relation-map-views.js";

test("direction, project and note open their workspace cards and plans open their Gantt", () => {
  for (const type of ["direction", "project", "note"]) {
    assert.equal(relationCardURL({id:"A/B", type}), "#record/A%2FB");
  }
  assert.equal(relationCardURL({id:"week", type:"plan", status:"closed"}), "#plan/week");
});

test("a task opens selected in its project, or in its active plan", () => {
  const task = {id:"task+2", type:"task", planId:"week"};
  assert.equal(relationCardURL({...task, projectId:"mayak"}), "#project-gantt/mayak?task=task%2B2");
  assert.equal(relationCardURL(task), "#plan/week?task=task%2B2");
});

test("a standalone task opens its own Markdown in the selected vault", () => {
  const root = "/Volumes/Мои записи";
  const task = {id:"task", type:"task", path:"Tasks/А & Б #1.md"};
  const url = new URL(relationCardURL(task, root));
  assert.equal(url.protocol, "obsidian:");
  assert.equal(url.host, "open");
  assert.equal(url.searchParams.get("path"), root + "/" + task.path);
});

test("a damaged closed plan opens the Markdown file for inspection", () => {
  const href = relationCardURL({id:"plan", type:"plan", path:"Plans/План.md", status:"unavailable"}, "/vault");
  assert.equal(new URL(href).searchParams.get("path"), "/vault/Plans/План.md");
});

test("plan membership evidence exposes an escaped link label independently of a long encoded destination", () => {
  const link = String.raw`- [Проба \[3\] &amp; &lt;кедр&gt;](../Tasks/%D0%9F.md) <!-- task-id: abc -->`;
  assert.equal(relationSourceLabel(link), "Проба [3] & <кедр>");
  assert.equal(relationSourceLabel('direction: "abc"'), "");
});

test("mountRelationMap renders directory, focus, group, search debounce, delegated navigation, and error state", async () => {
  const {doc, win, loc, pushed, cleanup} = installDOM({
    initialHref: "http://127.0.0.1:8765/#map",
    trackTimers: true,
  });
  try {
    let failSearch = false;
    const apiCalls = [];
    const api = async endpoint => {
      apiCalls.push(endpoint);
      const q = new URLSearchParams(endpoint.split("?")[1]);
      const action = q.get("action");
      if (action === "home") {
        return {
          name: "Тест",
          warnings: [{path: "Notes/Bad.md", message: "Битая ссылка"}],
          warningTotal: 2,
          items: [{id: "d1", type: "direction", title: "ИТ", counts: {project: 2, note: 1}}],
          total: 1,
          offset: 0,
          limit: 5,
          unassigned: 3,
          broken: 1,
        };
      }
      if (action === "focus") {
        return {
          name: "Тест",
          root: "/vault",
          warnings: [],
          focus: {id: "d1", type: "direction", title: "ИТ", aliases: ["IT"]},
          groups: [
            {key: "projects", label: "Проекты направления", total: 1, items: [{id: "p1", type: "project", title: "Маяк", relation: "В этом направлении", source: {id: "p1", line: 4, revision: "r1"}}]},
            {key: "notes", label: "Заметки направления", total: 6, items: []},
          ],
        };
      }
      if (action === "group") {
        return {
          name: "Тест",
          label: "Заметки направления",
          warnings: [],
          items: [{id: "n1", type: "note", title: "Заметка 1", relation: "В направлении"}],
          total: 6,
          offset: Number(q.get("offset") || 0),
          limit: 5,
        };
      }
      if (action === "search") {
        if (failSearch) throw new Error("Поиск упал");
        return {
          name: "Тест",
          warnings: [],
          items: [{id: "p1", type: "project", title: "Маяк", path: "Projects/Mayak.md"}],
          total: 1,
          offset: 0,
          limit: 5,
        };
      }
      if (endpoint.startsWith("map/source?")) {
        return {path: "Projects/Mayak.md", line: 4, text: "- [ИТ](../Directions/IT.md)", truncatedFields: ["text"]};
      }
      return {};
    };
    const ui = makeUI(doc, {api, params: new URLSearchParams()});
    const view = doc.createElement("div");
    doc.body.append(view);

    await mountRelationMap(view, ui);
    assert.equal(view.querySelector(".activity-help-link").getAttribute("href"), "/guide?page=guide&lang=ru#карта-связей");
    assert.ok(view.querySelector(".section-hint").textContent.includes("Выберите карточку"));
    assert.ok(view.querySelector(".rm-warnings").textAll().includes("Показано 1 из 2."));
    assert.ok(view.querySelector(".rm-extra").textAll().includes("Без направления · 3"));

    // Delegated click pushes state and fires hashchange
    let hashChanges = 0;
    win.addEventListener("hashchange", () => { hashChanges += 1; });
    view.querySelector('a.rm-item[href="#map?id=d1"]').click();
    assert.equal(hashChanges, 1);
    assert.ok(pushed.includes("#map?id=d1"));

    // Focus view + lazy source details
    const focusUI = makeUI(doc, {api, params: new URLSearchParams("id=d1")});
    view.replaceChildren();
    await mountRelationMap(view, focusUI);
    const sourceDetails = view.querySelector("details.rm-source");
    assert.ok(sourceDetails);
    sourceDetails.open = true;
    await sourceDetails.trigger("toggle");
    assert.ok(sourceDetails.textAll().includes("Фрагмент строки Markdown"));

    // Expanding large group loads group page via mountGroupList
    const largeToggle = view.querySelectorAll("button.rm-toggle")[1];
    largeToggle.click();
    await new Promise(r => setTimeout(r, 20));
    assert.ok(view.querySelector(".rm-entries .rm-pager"));

    // Rapid double input ("ab" then "abc" before 200ms) cancels first timer so only "abc" fires after 200ms
    const beforeSearchCalls = apiCalls.length;
    const globalSearch = view.querySelector(".rm-global input");
    globalSearch.value = "ab";
    globalSearch.dispatch("input");
    await new Promise(r => setTimeout(r, 30));
    assert.equal(apiCalls.slice(beforeSearchCalls).filter(u => u.includes("action=search")).length, 0);
    globalSearch.value = "abc";
    globalSearch.dispatch("input");
    assert.equal(loc.hash, "#map?q=abc");
    await new Promise(r => setTimeout(r, 230));
    const searchCalls = apiCalls.slice(beforeSearchCalls).filter(u => u.includes("action=search"));
    assert.equal(searchCalls.length, 1);
    assert.equal(new URLSearchParams(searchCalls[0].split("?")[1]).get("query"), "abc");
    assert.equal(searchCalls.some(u => new URLSearchParams(u.split("?")[1]).get("query") === "ab"), false);

    // Debounced search error state
    failSearch = true;
    globalSearch.value = "маяк";
    globalSearch.dispatch("input");
    assert.equal(loc.hash, "#map?q=%D0%BC%D0%B0%D1%8F%D0%BA");
    await new Promise(r => setTimeout(r, 230));
    assert.equal(view.querySelector(".rm-error").textContent, "Поиск упал");
  } finally {
    cleanup();
  }
});

test("relation-map-source and relation-map-views unit helpers handle captions, offsets, missing cards, and warnings", () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc, {api: async () => ({})});
    assert.equal(cardType({type: "task", kind: "milestone"}), "Веха");
    assert.equal(cardType({type: "note", noteRole: "environment"}), "Окружение");
    assert.equal(cardType({type: "note", noteRole: "analysis"}), "Разбор");
    assert.equal(relationCaption("Проекты"), "Проекты");
    assert.equal(relationCaption("Custom"), "Custom");
    assert.equal(mapURL({group: "broken"}), "#map?group=broken");
    assert.equal(readMapOffset(new URLSearchParams("offset=-5")), 0);
    assert.equal(readMapOffset(new URLSearchParams("offset=10")), 10);
    assert.equal(setMapOffset(new URLSearchParams(), 0).has("offset"), false);

    assert.ok(cardAnnotation({type: "plan", status: "closed", aliases: ["A"], missing: true}).includes("Закрыт"));
    assert.ok(cardAnnotation({type: "plan", status: "unavailable"}).includes("Состав недоступен"));

    const host = doc.createElement("div");
    doc.body.append(host);
    const warnings = doc.createElement("aside");
    showMapWarnings(ui, warnings, {warnings: []});
    assert.equal(warnings.hidden, true);
    showMapProblem(ui, host, new Error("Ошибка"), () => {});
    assert.equal(host.querySelector('[role="alert"]').textContent, "Ошибка");

    // Empty page at offset > 0 shows out-of-range message and prev pager button
    let movedTo = null;
    renderMapPage(ui, host, {items: [], total: 10, offset: 15, limit: 5}, () => ui.node("li"), v => { movedTo = v; }, "Пусто");
    assert.ok(host.textAll().includes("На этой странице больше нет карточек."));
    host.querySelector("button.rm-action").click();
    assert.equal(movedTo, 5);

    // renderMapNav & createSourceDetails sanity
    renderMapNav(ui, host, new URLSearchParams("group=broken"), true);
    const details = createSourceDetails(ui, {id: "r1", line: 1}, () => {});
    assert.equal(details.className, "rm-source");

    // Direct call checks for renderDirectoryPage, renderFocusPage, mountGroupList
    const dirCtx = {
      ui, content: host, getState: () => new URLSearchParams(), save: () => {},
      apiPage: async () => ({items: [], total: 0, offset: 0, limit: 5}),
      showWarnings: () => {}, changePage: () => {}, draw: () => {},
    };
    host.replaceChildren();
    renderDirectoryPage(dirCtx, {items: [], total: 0, offset: 0, limit: 5, unassigned: 0, broken: 0});
    assert.ok(host.textAll().includes("Направления пока не созданы."));
    renderFocusPage(dirCtx, {focus: {id: "x", type: "note", title: "X"}, root: "/v", groups: [], warningTotal: 1});
    assert.ok(host.textAll().includes("прямых связей этой карточки не найдено"));
    const grpHolder = doc.createElement("div");
    grpHolder.setAttribute("aria-label", "Г");
    host.append(grpHolder);
    mountGroupList(dirCtx, grpHolder, "g1", null, 1, {items: [], total: 0, offset: 0, limit: 5});
    assert.ok(grpHolder.textAll().includes("В группе пока нет карточек."));
  } finally {
    cleanup();
  }
});
