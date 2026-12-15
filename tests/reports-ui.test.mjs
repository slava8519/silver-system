import assert from "node:assert/strict";
import test from "node:test";

import {createMemoryStorage, installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {
  cadenceNames,
  createReportCatalog,
  period,
  publicationLabel,
  reportRequestText,
  route,
} from "../second_brain/web/reports/reports-catalog.js";
import {readIssue} from "../second_brain/web/reports/reports-issue.js";
import {readTemplate} from "../second_brain/web/reports/reports-template.js";
import {reportsView} from "../second_brain/web/reports/reports.js";
import {readSeries} from "../second_brain/web/reports/reports-series.js";
import {seriesForm, templateForm} from "../second_brain/web/reports/report-forms.js";
import {createReportEditor} from "../second_brain/web/reports/report-draft-store.js";
import {sourceList} from "../second_brain/web/reports/report-source-list.js";
import {issueForm} from "../second_brain/web/reports/report-issue-form.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("reports-catalog handles publicationLabel, route, pagination, search requestSubmit, and prompt", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#reports"});
  try {
    assert.equal(publicationLabel({publicationState: "changed"}), "Опубликован · локальная правка");
    assert.equal(publicationLabel({publicationState: "unknown"}), "Опубликован · редакция не сверена");
    assert.equal(publicationLabel({editorialStatus: "draft"}), "Черновик");
    assert.equal(route("issues", {status: "draft", empty: ""}), "#reports?status=draft");
    assert.equal(route("template", {id: "t1"}), "#reports/template?id=t1");
    assert.ok(period("2026-12-01", "2026-12-07").length > 3);
    assert.ok(reportRequestText({root: "/v"}, {title: "Отчёт"}, "ИТ").includes("Отчёт"));

    const calls = [];
    const api = async url => {
      calls.push(url);
      if (url.startsWith("reports/templates")) {
        const q = new URLSearchParams(url.split("?")[1]);
        const offset = Number(q.get("offset") || 0);
        if (q.get("limit") === "20") {
          return offset === 0
            ? {items: [{id: "t1", title: "T1", origin: "custom"}], nextOffset: 1}
            : {items: [{id: "t2", title: "T2", origin: "builtin"}], nextOffset: null};
        }
        return {items: [], total: 0, nextOffset: null};
      }
      if (url.startsWith("reports/issues")) {
        return {
          items: [{id: "i1", title: "Выпуск 1", editorialStatus: "draft", start: "2026-12-01", end: "2026-12-07"}],
          total: 1, nextOffset: null, conflicts: [], warnings: [],
        };
      }
      return {};
    };
    const navigated = [];
    const ui = makeUI(doc, {api, go: h => navigated.push(h)});
    const catalog = createReportCatalog(ui);

    const all = await catalog.all("templates");
    assert.equal(all.length, 2);

    const view = doc.createElement("div");
    doc.body.append(view);
    await catalog.catalog(view, "issues", {name: "V", root: "/v"}, new URLSearchParams());
    assert.ok(view.querySelector(".report-row"));

    // Filter change triggers search.requestSubmit() -> ui.go(...)
    const statusSel = view.querySelector('select[name="status"]');
    statusSel.value = "draft";
    statusSel.dispatch("change");
    assert.equal(navigated.at(-1), "#reports?status=draft");
  } finally {
    cleanup();
  }
});

test("damaged catalog entries keep warnings, readable template versions and series history", async () => {
  const {doc, cleanup} = installDOM({trackTimers: true});
  try {
    const vault = {name: "V", root: "/reports-test"};
    const history = [{version: 1, title: "Сводка"}];
    const warning = {path: "Reports/Templates/t1/v2.md", reason: "Ошибка шаблона"};
    const template = {id: "t1", title: "Сводка", version: 1, latestVersion: 2, history,
      revision: "v1", body: "Структура выпуска", warnings: [warning]};
    const ui = makeUI(doc, {api: async url => {
      if (url === "planning-vault") return vault;
      if (url.startsWith("reports/series?") && url.includes("id=s1")) {
        return {id: "s1", title: "Утро", cadence: "weekly", templateId: "t1"};
      }
      if (url.startsWith("reports/series?")) {
        return {items: [], total: 0, conflictCount: 1, conflicts: [{paths: ["a.md", "b.md"]}]};
      }
      if (url.startsWith("reports/issues?")) return {items: [{id: "i1", title: "Первый выпуск"}], total: 1};
      if (url.startsWith("reports/templates?")) return {items: [], total: 0, warningCount: 1, warnings: [warning]};
      if (url.startsWith("reports/template?") && url.includes("id=t1") && url.includes("version=1")) return template;
      throw new Error("Ошибка шаблона");
    }});
    const catalog = createReportCatalog(ui);
    const formUI = {...ui, ...catalog, route, cadenceNames, period};
    const view = doc.createElement("div");
    doc.body.append(view);
    await catalog.catalog(view, "series", vault, new URLSearchParams());
    assert.match(view.textAll(), /Один ID серии/);
    assert.doesNotMatch(view.textAll(), /Пока нет серий/);
    view.replaceChildren();
    await catalog.catalog(view, "templates", vault, new URLSearchParams("match=итоги"));
    assert.equal(view.querySelector(".report-template-group").hidden, false);
    assert.match(view.textAll(), /Ошибка шаблона/);
    view.replaceChildren();
    await readSeries(ui, catalog, view, "s1", vault);
    assert.match(view.textAll(), /Первый выпуск/);
    assert.match(view.textAll(), /Ошибка шаблона/);
    assert.equal(view.querySelector(".report-prompt"), null);
    view.replaceChildren();
    await readTemplate(ui, catalog, formUI, view, "t1", 1, vault);
    assert.match(view.textAll(), /v2.md/);
    assert.doesNotMatch(view.textAll(), /текущая|Редактировать шаблон|Создать серию/);
    view.replaceChildren();
    await reportsView(ui)(view, "edit-template", new URLSearchParams("id=t1&version=1"));
    assert.match(view.textAll(), /Ошибка шаблона/);
    assert.equal(view.querySelector("[data-edit-template]"), null);
    view.replaceChildren();
    await issueForm(view, formUI, vault, new URLSearchParams("template=t1&version=1"));
    const select = view.querySelector('select[name="templateId"]');
    assert.ok(select.querySelectorAll("option").some(o => o.value === "t1"));
    assert.equal(select.value, "t1");
    assert.equal(view.querySelector('textarea[name="body"]').value, template.body);
  } finally { cleanup(); }
});

test("readIssue, readTemplate, and readSeries render details, lazy published text, template history, and finalize 409 conflict", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let finalizeConflict = true;
    let currentRevision = "ir-1";
    const api = async (url, payload) => {
      if (url.startsWith("reports/issue?")) {
        return {
          id: "i1", title: "Итоги недели", kind: "report_issue", editorialStatus: "draft",
          approvalState: "changed", publicationState: "unknown",
          start: "2026-12-01", end: "2026-12-07", path: "Reports/I1.md",
          publishedPath: "Published/I1.md", publishedBody: "Опубликовано",
          body: "## Итоги недели\nТекст", revision: currentRevision,
          templateId: "t1", templateVersion: 2, seriesId: "s1", seriesTitle: "Недельная",
          sources: [{path: "Notes/A.md", line: 3, available: false, quote: "Цитата"}],
        };
      }
      if (url === "reports/finalize") {
        if (finalizeConflict) {
          finalizeConflict = false;
          currentRevision = "ir-external";
          const err = new Error("Conflict");
          err.status = 409;
          throw err;
        }
        return {revision: "ir-2", editorialStatus: "final"};
      }
      if (url.startsWith("reports/template?")) {
        return {
          id: "t1", title: "Еженедельный", version: 2, path: "Templates/T1.md",
          audience: "Команда", guidance: "Г".repeat(1450), body: "## Пункты",
          history: [{version: 1}, {version: 2}],
        };
      }
      if (url.startsWith("reports/series?")) {
        return {id: "s1", title: "Недельная", cadence: "weekly", templateId: "t1", start: "2026-01-01", nextStart: "2099-01-01", nextEnd: "2099-01-07"};
      }
      if (url.startsWith("reports/issues")) return {items: [], total: 0, nextOffset: null};
      return {ok: true, payload};
    };
    const navigated = [];
    const ui = makeUI(doc, {api, go: h => navigated.push(h)});
    const catalog = createReportCatalog(ui);
    const formUI = {...ui, ...catalog, route, cadenceNames, period};
    const view = doc.createElement("div");
    doc.body.append(view);

    await readIssue(ui, catalog, view, "i1", {name: "V", root: "/v"});
    assert.ok(view.querySelector(".report-paper"));
    // Lazy publishedBody toggle
    const pubDetails = view.querySelectorAll("details.report-sources")[0];
    pubDetails.open = true;
    pubDetails.dispatch("toggle");
    assert.ok(pubDetails.textAll().includes("Опубликовано"));

    // A source not yet attached to the issue can contain a typed claim.
    view.querySelector(".report-side button.button-secondary").click();
    doc.body.querySelector(".report-source-head button").click();
    const claim = doc.body.querySelectorAll(".report-source-fields input").at(-1);
    claim.value = "Проверить срок";
    leaveEditor(() => {});
    assert.ok(doc.body.querySelector(".editor-discard"));
    doc.body.querySelector(".editor-discard .button-primary").click();
    assert.equal(claim.isConnected, true);
    assert.equal(claim.value, "Проверить срок");
    leaveEditor(() => {});
    doc.body.querySelector(".editor-discard .button-secondary").click();

    // Finalize 409 conflict displays reload action; clicking it navigates to issue reload
    const finBtn = view.querySelector(".report-side button.button-primary");
    await finBtn.trigger("click");
    assert.ok(view.querySelector(".report-side").textAll().includes("Перечитать выпуск"));
    assert.equal(finBtn.disabled, true);
    view.querySelector(".report-side button.button-secondary:last-child, .report-side div button")?.click();
    assert.equal(navigated.at(-1), "#reports/issue?id=i1");

    // readTemplate long guidance collapse + sorted history
    view.replaceChildren();
    await readTemplate(ui, catalog, formUI, view, "t1", null, {name: "V", root: "/v"});
    assert.ok(view.querySelector("details.report-long-guidance"));
    assert.equal(view.querySelector('ul.report-history a[aria-current="true"]').textContent, "Версия 2 · текущая");

    // readSeries future period hint
    view.replaceChildren();
    await readSeries(ui, catalog, view, "s1", {name: "V", root: "/v"});
    assert.ok(view.textAll().includes("Период ещё не начался."));
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("report-draft-store, report-source-list, templateForm, seriesForm, and issueForm handle drafts, SecurityError beforeunload, sources, and submissions", async () => {
  const session = createMemoryStorage();
  const {doc, win, cleanup} = installDOM({sessionStorage: session, trackTimers: true});
  try {
    const calls = [];
    const api = async (url, payload) => {
      calls.push({url, payload});
      if (url === "reports/templates?offset=0&limit=20") {
        return {items: [{id: "t1", title: "Шаблон 1", origin: "custom", version: 2, revision: "tr-2"}], nextOffset: null};
      }
      if (url === "reports/series?offset=0&limit=20") {
        return {items: [{id: "s1", title: "Серия 1", templateId: "t1", nextStart: "2026-12-01", nextEnd: "2026-12-07"}], nextOffset: null};
      }
      if (url.startsWith("reports/template?")) {
        return {id: "t1", title: "Шаблон 1", version: 2, revision: "tr-2", audience: "Все", guidance: "Правила", body: "## План"};
      }
      if (url.startsWith("plan/okr-sources")) {
        return {items: [{id: "n1", title: "Note", path: "Notes/N1.md"}], total: 1};
      }
      if (url.startsWith("plan/okr-source-lines")) {
        return {items: [{line: 2, ref: "l2", quote: "Факт подтверждён"}], total: 1};
      }
      return {id: "created-1", version: 1, ...payload};
    };
    const navigated = [];
    const ui = makeUI(doc, {api, go: h => navigated.push(h)});
    const catalog = createReportCatalog(ui);
    const formUI = {...ui, ...catalog, route, cadenceNames, period};
    const view = doc.createElement("div");
    doc.body.append(view);

    // 1. sourceList manual validation + picker toggle + pending open error
    const slForm = doc.createElement("form");
    doc.body.append(slForm);
    let slChanges = 0;
    const getSources = sourceList(ui, slForm, [{path: "Notes/Old.md", line: 1, claim: "Старый"}], () => { slChanges += 1; });
    assert.equal(getSources().length, 1);
    slForm.querySelector(".report-source-head button").click();
    assert.throws(() => getSources(true), /Приложите выбранный источник/);
    // Switch to manual mode
    slForm.querySelectorAll("button.intake-action").find(b => b.textContent.includes("вручную")).click();
    const [pIn, lIn, qIn, cIn] = slForm.querySelectorAll(".report-source-fields input");
    pIn.value = "Notes/New.md";
    lIn.value = "5";
    qIn.value = "Цитата";
    cIn.value = "Тезис";
    slForm.querySelector(".work-tools button").click();
    assert.equal(getSources().length, 2);
    assert.ok(slChanges >= 2);

    // 2. createReportEditor SecurityError on sessionStorage protects beforeunload & clears on submit
    Object.defineProperty(globalThis, "sessionStorage", {
      value: {getItem() { throw new Error("SecurityError"); }, setItem() { throw new Error("SecurityError"); }},
      configurable: true,
    });
    const ed = createReportEditor(formUI, view, {name: "V", root: "/v"}, "Тест", ["k"]);
    const f = ed.field("title", "Заголовок", "input", "A", true);
    ed.form.append(f.label);
    ed.finish("Создать", "series", () => ({title: f.input.value}), () => "#reports/series");
    f.input.dispatch("input");
    const unloadEv = {type: "beforeunload", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }};
    win.dispatchEvent(unloadEv);
    assert.equal(unloadEv.defaultPrevented, true);
    await ed.form.trigger("submit");
    assert.equal(navigated.at(-1), "#reports/series");

    // Restore working sessionStorage
    Object.defineProperty(globalThis, "sessionStorage", {value: session, configurable: true});

    // 3. templateForm create mode & seriesForm
    view.replaceChildren();
    await templateForm(view, formUI, {name: "V", root: "/v"}, new URLSearchParams());
    const tf = view.querySelector("form.report-form");
    tf.querySelector('input[name="title"]').value = "Новый шаблон";
    tf.querySelector('textarea[name="body"]').value = "## Тело";
    await tf.trigger("submit");
    assert.ok(calls.some(c => c.url === "reports/template"));

    view.replaceChildren();
    await seriesForm(view, formUI, {name: "V", root: "/v"}, new URLSearchParams());
    const sf = view.querySelector("form.report-form");
    sf.querySelector('input[name="title"]').value = "Еженедельная серия";
    sf.querySelector('input[name="start"]').value = "2026-12-01";
    await sf.trigger("submit");
    assert.ok(calls.some(c => c.url === "reports/series"));

    // 4. issueForm series switching, partial date validation, unchanged template validation, and alternateSubmit (final)
    view.replaceChildren();
    await issueForm(view, formUI, {name: "V", root: "/v"}, new URLSearchParams());
    const isForm = view.querySelector("form.report-form");
    const seriesSel = isForm.querySelector('select[name="seriesId"]');
    seriesSel.value = "s1";
    seriesSel.dispatch("change");
    await new Promise(r => setTimeout(r, 20));
    assert.equal(isForm.querySelector('select[name="templateId"]').disabled, true);
    assert.equal(isForm.querySelector('input[name="start"]').readOnly, true);

    // Switch back to one-off and test partial start/end validation
    seriesSel.value = "";
    seriesSel.dispatch("change");
    await new Promise(r => setTimeout(r, 20));
    isForm.querySelector('input[name="title"]').value = "Отчёт за неделю";
    isForm.querySelector('input[name="start"]').value = "2026-12-01";
    await isForm.trigger("submit");
    assert.ok(isForm.querySelector(".report-feedback").textAll().includes("укажите обе даты"));

    // Fix dates, keep template body unchanged -> blocks submit
    isForm.querySelector('input[name="end"]').value = "2026-12-07";
    await isForm.trigger("submit");
    assert.ok(isForm.querySelector(".report-feedback").textAll().includes("Заполните текст выпуска"));

    // Edit body and submit with alternateSubmit ("Сохранить готовый выпуск" -> omits draft:true)
    isForm.querySelector('textarea[name="body"]').value = "## Готовый текст отчёта";
    const readyBtn = isForm.querySelectorAll('button[type="submit"]')[1];
    isForm.requestSubmit(readyBtn);
    await new Promise(r => setTimeout(r, 20));
    const issueCall = calls.find(c => c.url === "reports/issue");
    assert.ok(issueCall);
    assert.equal("draft" in issueCall.payload, false);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("replacing a vault at the same path does not expose a report draft", () => {
  const session = createMemoryStorage();
  const {doc, cleanup} = installDOM({sessionStorage:session});
  try {
    const root = "/v-replaced";
    const key = ["issue", ""];
    session.setItem("second-brain:report-form:" + JSON.stringify([root, key]),
      JSON.stringify({fields:{title:"Previous client"}}));
    const ui = makeUI(doc);
    const mount = binding => createReportEditor(ui, doc.body, {root, binding}, "", key);
    const first = mount("first");
    assert.equal(first.draft, null);
    const title = first.field("title", "Title");
    first.form.append(title.label);
    first.watchDraft();
    title.input.value = "Private draft";
    title.input.dispatch("input");
    assert.equal(mount("second").draft, null);
    assert.equal(mount("first").draft.fields.title, title.input.value);
  } finally { cleanup(); }
});

test("issueForm keeps a missing series in the draft until an explicit choice and waits for template rules before copying", async () => {
  const session = createMemoryStorage();
  const {doc, cleanup} = installDOM({sessionStorage: session, trackTimers: true});
  try {
    const vault = {root: "/missing-series", binding: "d1"};
    const key = "second-brain:report-form:" + JSON.stringify([vault.root, vault.binding, ["issue", ""]]);
    session.setItem(key, JSON.stringify({
      fields: {seriesId: "gone", templateId: "t1", title: "Выпуск", body: "Текст выпуска", start: "2026-01-01", end: "2026-01-07"},
    }));
    const saved = [];
    const template = {id: "t1", title: "Шаблон", version: 1, origin: "custom", body: "Структура"};
    const ui = makeUI(doc, {go: () => {}, api: async (url, payload) => {
      if (url.startsWith("reports/templates?")) return {items: [template]};
      if (url.startsWith("reports/series?")) return {items: []};
      if (url.startsWith("reports/template?")) return template;
      saved.push(payload);
      return {id: "issue"};
    }});
    const view = doc.createElement("div");
    doc.body.append(view);
    await issueForm(view, {...ui, ...createReportCatalog(ui), route, period}, vault, new URLSearchParams());
    const form = view.querySelector("form.report-form");
    const series = form.querySelector('select[name="seriesId"]');
    const prompt = view.querySelector(".report-prompt");
    assert.ok(series.querySelectorAll("option").some(o => o.value === "gone" && o.disabled));
    assert.equal(series.value, "gone");
    assert.equal(prompt.hidden, true);
    await form.trigger("submit");
    assert.equal(saved.length, 0);
    assert.match(form.querySelector(".report-feedback").textAll(), /Серия недоступна/);
    series.value = "";
    const changing = series.trigger("change");
    assert.equal(prompt.hidden, true);
    await changing;
    assert.equal(prompt.hidden, false);
    await form.trigger("submit");
    assert.equal(saved.length, 1);
    assert.equal(saved[0].seriesId, undefined);
    assert.equal(saved[0].body, "Текст выпуска");
    assert.equal(saved[0].start, "2026-01-01");
  } finally { cleanup(); }
});

test("issueForm warns on template revision drift from restored draft and updates revision on confirmation", async () => {
  const session = createMemoryStorage();
  const {doc, cleanup} = installDOM({sessionStorage: session, trackTimers: true});
  try {
    const cacheKey = "second-brain:report-form:" + JSON.stringify(["/v-drift", "d1", ["issue", ""]]);
    session.setItem(cacheKey, JSON.stringify({
      fields: {seriesId: "", templateId: "t1", title: "Черновик", body: "## Мой текст", start: "", end: "", asOf: ""},
      selection: {templateId: "t1", version: 2, revision: "tr-old"},
      sources: [],
      scope: "",
    }));
    const calls = [];
    const api = async (url, payload) => {
      calls.push({url, payload});
      if (url === "reports/templates?offset=0&limit=20") {
        return {items: [{id: "t1", title: "Шаблон 1", origin: "custom", version: 2, revision: "tr-new"}], nextOffset: null};
      }
      if (url === "reports/series?offset=0&limit=20") {
        return {items: [], nextOffset: null};
      }
      if (url.startsWith("reports/template?")) {
        return {id: "t1", title: "Шаблон 1", version: 2, revision: "tr-new", audience: "Все", guidance: "Обновлённые правила", body: "## План"};
      }
      return {id: "created-drift", ...payload};
    };
    const navigated = [];
    const ui = makeUI(doc, {api, go: h => navigated.push(h)});
    const catalog = createReportCatalog(ui);
    const formUI = {...ui, ...catalog, route, cadenceNames, period};
    const view = doc.createElement("div");
    doc.body.append(view);

    await issueForm(view, formUI, {name: "V", root: "/v-drift", binding: "d1"}, new URLSearchParams());
    const instructions = view.querySelector("details.report-instructions");
    assert.equal(instructions.open, true);
    const driftNotice = instructions.querySelector(".field-error");
    assert.ok(driftNotice);
    assert.ok(driftNotice.textContent.includes("Файл шаблона изменился после начала работы"));
    const acceptBtn = instructions.querySelectorAll("button").find(b => b.textContent === "Использовать проверенные правила");
    assert.ok(acceptBtn);

    assert.equal(view.querySelector(".report-prompt").hidden, true);
    acceptBtn.click();
    assert.equal(view.querySelector(".report-prompt").hidden, false);
    assert.equal(instructions.querySelector(".field-error"), null);
    assert.equal(instructions.querySelectorAll("button").length, 0);
    assert.ok(instructions.textAll().includes("Обновлённые правила"));
    assert.equal(JSON.parse(session.getItem(cacheKey)).selection.revision, "tr-new");

    const form = view.querySelector("form.report-form");
    await form.trigger("submit");
    const issueCall = calls.find(c => c.url === "reports/issue");
    assert.ok(issueCall);
    assert.equal(issueCall.payload.templateRevision, "tr-new");
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});
