import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {intakeViews} from "../second_brain/web/intake/intake.js";
import {openInboxView} from "../second_brain/web/intake/intake-inbox.js";
import {openIntakeForm} from "../second_brain/web/intake/intake-review.js";
import {batchViews} from "../second_brain/web/intake/batch.js";
import {capturePanel} from "../second_brain/web/intake/capture.js";

test("intakeViews composes inbox, people directory, and person views with shared draft state", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const api = async endpoint => {
      if (endpoint === "inbox") return {items: [], triageOpen: 2, technicalOpen: 1};
      if (endpoint.startsWith("people/context")) return {revision: "r1", owner: null, team: null};
      if (endpoint.startsWith("org/tree")) return {totalUnits: 0, roots: []};
      if (endpoint.startsWith("people?")) return {items: [{id: "p1", name: "Анна", path: "People/Anna.md"}], total: 1};
      if (endpoint.startsWith("person?")) return {id: "p1", name: "Анна", path: "People/Anna.md", revision: "r1", facts: []};
      if (endpoint.startsWith("org/chain")) return null;
      if (endpoint.startsWith("person/teams")) return {items: [], total: 0};
      return {};
    };
    const ui = makeUI(doc, {api, go: () => {}});
    const views = intakeViews(ui);
    const view = doc.createElement("div");
    doc.body.append(view);

    await views.inbox(view, {params: new URLSearchParams(), vault: "V", binding: "b1", directions: []});
    assert.ok(view.querySelector(".inbox-capture"));
    assert.ok(view.textAll().includes("Вопросы владельцу · 2"));
    assert.ok(view.textAll().includes("Технические проверки · 1"));

    view.replaceChildren();
    await views.people(view, {params: new URLSearchParams(), vault: "V", binding: "b1", directions: []});
    assert.ok(view.textAll().includes("Анна"));

    view.replaceChildren();
    await views.person(view, {id: "p1", params: new URLSearchParams(), vault: "V", binding: "b1", directions: []});
    assert.ok(view.textAll().includes("Анна"));
  } finally {
    cleanup();
  }
});

test("openInboxView handles OCR action success/error, routing to triage/rules, and cached composer", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let ocrShouldFail = true;
    let items = [
      {path: "Inbox/scan.png", attachment: true, processed: false},
      {path: "Inbox/note.md", attachment: false, remainingQueued: true},
    ];
    const api = async (endpoint, payload) => {
      if (endpoint === "inbox") return {items, triageOpen: 1};
      if (endpoint === "inbox/ocr") {
        if (ocrShouldFail) throw new Error("OCR сервис недоступен");
        items = [{path: "Inbox/scan.png", attachment: true, processed: true}];
        return {path: "Inbox/scan.md", payload};
      }
      if (endpoint === "planning-vault") return {name: "V", binding: "b1"};
      if (endpoint.startsWith("inbox/preview")) return {revision: "r1", total: 1, lines: [{n: 1, text: "Строка 1"}]};
      if (endpoint.startsWith("people?")) return {items: [], truncated: false};
      return {};
    };
    const ui = makeUI(doc, {api, go: () => {}});
    const state = {composers: new Map(), reviewDrafts: new Map(), correctionDrafts: new Map(), setLastSave: () => {}, getLastSave: () => null};
    const view = doc.createElement("div");
    doc.body.append(view);

    let openedForm = 0;
    await openInboxView(ui, state, {page: async () => {}}, async () => { openedForm += 1; }, view, {
      params: new URLSearchParams(), vault: "V", binding: "b1", directions: [],
    });
    assert.equal(state.composers.size, 1);

    const ocrBtn = view.querySelector(".inbox-materials button.intake-action");
    assert.ok(ocrBtn);
    await ocrBtn.trigger("click");
    assert.equal(ocrBtn.disabled, false); // restored on error
    assert.ok(doc.body.textAll().includes("OCR сервис недоступен"));

    ocrShouldFail = false;
    await ocrBtn.trigger("click");
    assert.ok(view.querySelector(".inbox-materials").textAll().includes("Оригинал сохранён"));

    // ?path=... delegates to openIntakeForm when view is connected
    await openInboxView(ui, state, {page: async () => {}}, async () => { openedForm += 1; }, view, {
      params: new URLSearchParams("path=Inbox/note.md"), vault: "V", binding: "b1", directions: [],
    });
    assert.equal(openedForm, 1);
  } finally {
    cleanup();
  }
});

test("Inbox search links reveal the matching page and line without modifying a review draft", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const starts = [];
    const views = intakeViews(makeUI(doc, {api: async endpoint => {
      if (endpoint === "planning-vault") return {name: "V", binding: "b1"};
      if (endpoint.startsWith("people?")) return {items: []};
      const start = Number(new URLSearchParams(endpoint.split("?")[1]).get("start"));
      starts.push(start);
      return {revision: "r1", total: 90, lines: Array.from({length: 30}, (_, i) => ({n: start + i, text: "Материал " + (start + i)}))};
    }}));
    const view = doc.createElement("div");
    doc.body.append(view);
    async function open(line) {
      view.replaceChildren();
      const params = new URLSearchParams({path: "Inbox/call.md", line});
      await views.inbox(view, {params, vault: "V", binding: "b1", directions: [{id: "d1", title: "ИТ"}]});
    }
    await open("67");
    assert.equal(view.querySelector('.intake-line[aria-current="location"] button').dataset.line, "67");
    assert.equal(view.querySelector(".intake-entry"), null);
    view.querySelector(".intake-pick").click();
    await open("30");
    assert.deepEqual(starts, [61, 1]);
    assert.equal(view.querySelector('.intake-line[aria-current="location"] button').dataset.line, "30");
    assert.equal(view.querySelector(".intake-entry textarea").value, "Материал 61");
    await open("-1");
    assert.equal(view.querySelector('.intake-line[aria-current="location"]'), null);
  } finally { cleanup(); }
});

test("openIntakeForm handles line selection, relink, revision mismatch, verbatim validation, and submit", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let previewVer = "rev-1";
    const apiCalls = [];
    const api = async (endpoint, payload) => {
      apiCalls.push({endpoint, payload});
      if (endpoint.startsWith("inbox/preview")) {
        return {
          revision: previewVer,
          processed: false,
          remainingQueued: true,
          total: 2,
          lines: [
            {n: 1, text: "Анна отвечает за выпуск"},
            {n: 2, text: "   "},
          ],
        };
      }
      if (endpoint.startsWith("people?")) {
        return {items: [{id: "p1", name: "Анна", path: "People/Anna.md"}], truncated: false};
      }
      if (endpoint === "inbox/process") {
        return {personId: "p-new", remainingQueued: false, check: {status: "ok", issues: {total: 0, items: []}}};
      }
      return {};
    };
    const navigated = [];
    let lastSave = null;
    const ui = makeUI(doc, {api, go: h => navigated.push(h)});
    const draftStore = {reviewDrafts: new Map(), setLastSave: v => { lastSave = v; }};
    const view = doc.createElement("div");
    doc.body.append(view);

    await openIntakeForm(ui, draftStore, view, "V", [{id: "d1", title: "ИТ"}], "Inbox/meeting.md", "b1");

    // Pick line 1 -> creates entry & saves draft marker on input
    view.querySelector("button.intake-pick").click();
    assert.equal(draftStore.reviewDrafts.size, 1);
    const form = view.querySelector("form.intake-form");
    const entry = form.querySelector("fieldset.intake-entry");
    const [kindSel, dirSel] = entry.querySelectorAll("select");
    kindSel.value = "role";
    dirSel.value = "d1";

    // Select "+" new person
    const personSel = form.querySelector('select[name="person"]');
    personSel.value = "+";
    personSel.dispatchEvent(new Event("change"));
    assert.equal(form.querySelector(".new-person-fields").hidden, false);
    form.querySelector('input[name="name"]').value = "Борис";

    // Non-verbatim edit blocks submit without calling API
    const excerpt = entry.querySelector("textarea");
    excerpt.value = "Искажённый текст";
    await form.trigger("submit");
    assert.ok(form.querySelector(".editor-feedback").textAll().includes("дословный фрагмент"));
    assert.equal(apiCalls.some(c => c.endpoint === "inbox/process"), false);

    // Restore verbatim fragment and submit
    excerpt.value = "отвечает за выпуск";
    const processing = form.trigger("submit");
    assert.equal(view.querySelector(".intake-layout").inert, true);
    await processing;
    assert.equal(view.querySelector(".intake-layout").inert, false);
    const proc = apiCalls.find(c => c.endpoint === "inbox/process");
    assert.equal(proc.payload.person.name, "Борис");
    assert.equal(proc.payload.person.new, true);
    assert.equal(proc.payload.facts[0].kind, "role");
    assert.equal(draftStore.reviewDrafts.size, 0);
    assert.equal(lastSave.id, "p-new");
    assert.deepEqual(navigated, ["#person/p-new"]);

    // Draft resume when revision changes marks entries unverified
    const view2 = doc.createElement("div");
    doc.body.append(view2);
    await openIntakeForm(ui, draftStore, view2, "V", [{id: "d1", title: "ИТ"}], "Inbox/meeting2.md", "b1");
    view2.querySelector("button.intake-pick").click();
    previewVer = "rev-3";
    await openIntakeForm(ui, draftStore, view2, "V", [{id: "d1", title: "ИТ"}], "Inbox/meeting2.md", "b1");
    assert.ok(view2.querySelector("form.intake-form button[type='submit']").disabled);
    assert.ok(view2.querySelector(".editor-feedback").textAll().includes("Материал изменился"));
  } finally {
    cleanup();
  }
});

test("technical Inbox retries show reason codes without soliciting owner answers", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const api = async () => ({
      items: [{path:"Inbox/m.md", line:2, status:"open", revision:"r1", reason:"Карточка изменилась.",
        retryable:true, reasonCode:"revision_conflict"}], total:1
    });
    const view = doc.createElement("div");
    doc.body.append(view);
    await batchViews(makeUI(doc, {api})).page(view, "V", "triage", new URLSearchParams());
    assert.ok(view.textAll().includes("Техническая проверка ИИ"));
    assert.ok(view.textAll().includes("revision_conflict"));
    assert.equal(view.querySelector("form.batch-answer"), null);
    assert.ok(!view.textAll().includes("добавьте недостающие сведения"));
  } finally { cleanup(); }
});

test("batchViews handles rules coupled checkboxes, FormData submit, 409 conflict, and triage answers", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let ruleConflict = true;
    let rulesFetches = 0;
    const apiCalls = [];
    const api = async (endpoint, payload) => {
      apiCalls.push({endpoint, payload});
      if (endpoint.startsWith("inbox/rules")) {
        rulesFetches += 1;
        return {
          items: [{
            direction: "d1", title: "ИТ", revision: rulesFetches === 1 ? "rev-1" : "rev-2", instructions: "Новые правила",
            project_fields: ["status"], direction_fields: [], person_visibilities: ["shared"],
          }],
          total: 1,
          truncated: false,
        };
      }
      if (endpoint === "inbox/rule") {
        if (ruleConflict) {
          ruleConflict = false;
          const err = new Error("Конфликт правил");
          err.status = 409;
          throw err;
        }
        return {...payload, title: "ИТ", revision: "rev-3"};
      }
      if (endpoint.startsWith("inbox/triage")) {
        return {
          items: [
            {id: "q1", path: "Inbox/a.md", line: 3, revision: "r1", reason: "Кто заказчик?", status: "pending"},
            {id: "q2", path: "Inbox/b.md", reason: "Повреждена", status: "damaged", receipt_path: "Receipts/b.json"},
          ],
          total: 2,
          truncated: false,
        };
      }
      if (endpoint === "inbox/resolve") {
        return {clarification: payload.clarification, applying: false, clarification_revision: "cr-2"};
      }
      return {};
    };
    const ui = makeUI(doc, {api});
    const batch = batchViews(ui);
    const view = doc.createElement("div");
    doc.body.append(view);

    await batch.page(view, "V", "rules", new URLSearchParams());
    const form = view.querySelector("form.fact-correction");
    form.querySelector('textarea[name="instructions"]').value = "  Обновлённые правила  ";
    const summaryChk = form.querySelectorAll('fieldset')[0].querySelector('input[value="summary"]');
    const eventChk = form.querySelectorAll('fieldset')[0].querySelector('input[value="event"]');
    assert.equal(eventChk.checked, false);
    summaryChk.checked = true;
    summaryChk.dispatch("change");
    assert.equal(eventChk.checked, true);

    const dirSummaryChk = form.querySelectorAll('fieldset')[1].querySelector('input[value="summary"]');
    const dirEventChk = form.querySelectorAll('fieldset')[1].querySelector('input[value="event"]');
    assert.equal(dirEventChk.checked, false);
    dirSummaryChk.checked = true;
    dirSummaryChk.dispatch("change");
    assert.equal(dirEventChk.checked, true);

    // 409 triggers reload & review button; accepting allows retry with new revision and FormData fields
    const saving = form.trigger("submit");
    assert.equal(form.inert, true);
    await saving;
    assert.equal(form.inert, false);
    assert.ok(form.querySelector(".editor-feedback").textAll().includes("Текущие правила в файле"));
    form.querySelector(".editor-feedback button").click();
    await form.trigger("submit");
    assert.ok(view.querySelector('[role="status"]').textContent.includes("Правило сохранено"));

    const rulePosts = apiCalls.filter(c => c.endpoint === "inbox/rule");
    assert.equal(rulePosts.length, 2);
    assert.deepEqual(rulePosts[0].payload, {
      direction: "d1",
      instructions: "Обновлённые правила",
      project_fields: ["status", "event", "summary"],
      direction_fields: ["event", "summary"],
      person_visibilities: ["shared"],
      expected_revision: "rev-1",
    });
    assert.deepEqual(rulePosts[1].payload, {
      direction: "d1",
      instructions: "Обновлённые правила",
      project_fields: ["status", "event", "summary"],
      direction_fields: ["event", "summary"],
      person_visibilities: ["shared"],
      expected_revision: "rev-2",
    });

    // Triage empty validation and resolve
    view.replaceChildren();
    await batch.page(view, "V", "triage", new URLSearchParams());
    const triageForm = view.querySelector("form.batch-answer");
    const clarifyInput = triageForm.querySelector('input[name="clarification"]');
    clarifyInput.value = "   ";
    await triageForm.trigger("submit");
    assert.ok(triageForm.querySelector(".field-error").textContent.includes("Введите уточнение"));
    clarifyInput.value = "Иван Петров";
    const resolving = triageForm.trigger("submit");
    assert.equal(clarifyInput.readOnly, true);
    await resolving;
    assert.ok(view.querySelector(".batch-reply").textAll().includes("Иван Петров"));
  } finally {
    cleanup();
  }
});

test("capturePanel handles text validation/save, file upload size guard/retry, OCR, and document paste listener", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const apiCalls = [];
    let failFile = true;
    const api = async (endpoint, payload) => {
      apiCalls.push({endpoint, payload});
      if (endpoint === "inbox/text") return {path: "Inbox/saved.md", alreadyProcessed: false};
      if (endpoint.startsWith("inbox/file")) {
        if (failFile) {
          failFile = false;
          throw new Error("Сбой записи");
        }
        return {path: "Inbox/shot.png", alreadyProcessed: false};
      }
      if (endpoint === "inbox/ocr") return {path: "Inbox/shot.md"};
      return {};
    };
    const ui = makeUI(doc, {api});
    let savedCount = 0;
    const panel = capturePanel(ui, () => { savedCount += 1; });
    doc.body.append(panel);

    // Paste plain text on non-editable target appends into textarea & prevents default
    const pasteEv = doc.dispatch("paste", {
      target: doc.body,
      clipboardData: {
        getData: () => "Вставленный текст",
        files: [],
        items: [],
      },
    });
    assert.equal(pasteEv.defaultPrevented, true);
    const textarea = panel.querySelector("textarea");
    assert.equal(textarea.value, "Вставленный текст");

    // Empty check vs valid submit
    const form = panel.querySelector("form.capture-form");
    await form.trigger("submit");
    assert.equal(savedCount, 1);
    assert.equal(textarea.value, "");
    assert.ok(form.querySelector(".capture-receipt").textAll().includes("Inbox/saved.md"));

    // Oversized file rejected; failed upload retries and exposes OCR button
    const bigFile = {name: "huge.bin", size: 33 * 1024 * 1024};
    const pngFile = {name: "shot.png", size: 1024, type: "image/png"};
    await panel.trigger("drop", {
      dataTransfer: {types: ["Files"], files: [bigFile, pngFile], dropEffect: ""},
    });
    const uploads = panel.querySelectorAll(".capture-uploads > li");
    assert.equal(uploads.length, 2);
    assert.ok(uploads[0].textAll().includes("больше 32 МиБ"));
    const retryBtn = uploads[1].querySelector("button.intake-action");
    await retryBtn.trigger("click");
    assert.equal(savedCount, 2);
    const ocrBtn = uploads[1].querySelector("button.intake-action");
    await ocrBtn.trigger("click");
    assert.equal(savedCount, 3);
    assert.ok(uploads[1].textAll().includes("Inbox/shot.md"));
  } finally {
    cleanup();
  }
});
