import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {editorDialogOpen, leaveEditor, openFormActionDialog} from "../second_brain/web/shared/editor-dialog.js";
import {
  openCreateKrTaskDialog,
  openIncludeProjectDialog,
  openLinkTaskDialog,
  openPromoteDialog,
} from "../second_brain/web/gantt/offplan-dialogs.js";
import {
  buildDirectionProjectSelects,
  buildToggleSwitch,
  createPreviewTransaction,
  populateScopeSelect,
} from "../second_brain/web/personalization/preview-transaction.js";
import {
  DIFF_CHUNK,
  PAGE_SIZE,
  buildOverviewHash,
  draftKindLabel,
  formatOpsStamp,
  opCommandLabel,
  renderOpsBanner,
  renderOpsConflicts,
  renderOpsEntries,
  renderPagedDiff,
  runBusyButton,
} from "../second_brain/web/overview/ops-shared.js";
import {pagerRangeText, renderPager} from "../second_brain/web/shared/pager.js";
import {openPromptCopyDialog} from "../second_brain/web/shared/clipboard.js";
import {cardLinks} from "../second_brain/web/shared/obsidian.js";
import {fetchContextCatalog, isOwnerSession, postContextAction} from "../second_brain/web/shared/api.js";
import {formatBytes, formatMediumDateTime} from "../second_brain/web/shared/date-format.js";
import {recordFields, renderSourceCitation, typeNames} from "../second_brain/web/shared/record-document.js";
import {kindPrefix, planQuarter, terminalState} from "../second_brain/web/gantt/gantt-axis.js";
import {planQuarter as draftPlanQuarter} from "../second_brain/web/gantt/draft-mode.js";
import {kindPrefix as treeKindPrefix} from "../second_brain/web/gantt/gantt-tree.js";
import {
  appendSpanBand,
  handleTimelineKeydown,
  makeFoldToggle,
  renderPercentCell,
} from "../second_brain/web/gantt/gantt-rows.js";
import {formatCriterionThreshold, formatReadingValue} from "../second_brain/web/gantt/gantt-okr-values.js";
import {personURL, renderManagerLine, teamURL} from "../second_brain/web/people/team-context.js";
import {createOcrButton} from "../second_brain/web/intake/capture.js";

test("openFormActionDialog manages busy/inert, unified cancel button, 409 Conflict reload, and keepOpen two-step flow", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let reloaded = false;
    let step = 0;
    const ui = makeUI(doc, {
      go: () => { reloaded = true; },
    });
    openFormActionDialog(ui, {
      title: "Тест формы",
      context: "Контекст",
      submitLabel: "Сохранить",
      build(form) {
        const inp = ui.node("input");
        inp.name = "title";
        inp.value = "Черновик";
        form.append(inp);
        return {
          focus: inp,
          async onSubmit({submit}) {
            step += 1;
            if (step === 1) {
              assert.equal(form.inert, true);
              assert.equal(submit.disabled, true);
              const err = new Error("Конфликт ревизии");
              err.status = 409;
              throw err;
            }
            if (step === 2) {
              submit.textContent = "Подтвердить";
              return true;
            }
            return false;
          },
        };
      },
    });

    assert.equal(editorDialogOpen(), true);
    const form = doc.body.querySelector("form.dialog-form");
    const buttons = form.querySelectorAll("button");
    assert.equal(buttons[0].textContent, "Сохранить");
    assert.equal(buttons[1].textContent, "Отмена");

    // Step 1: 409 renders conflict reload button and keeps form + value intact
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), true);
    assert.equal(form.inert, false);
    assert.equal(form.querySelector('input[name="title"]').value, "Черновик");
    const alertBox = form.querySelector('[role="alert"]');
    assert.match(alertBox.textAll(), /Конфликт ревизии/);
    const reloadBtn = alertBox.querySelector("button");
    assert.ok(reloadBtn);

    // Step 2: keepOpen=true keeps dialog open and updates submit label
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), true);
    assert.equal(buttons[0].textContent, "Подтвердить");

    // Step 3: normal return closes dialog
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), false);

    // Verify reload button triggers onReload when clicked on 409
    openFormActionDialog(ui, {
      title: "Проверка 409 reload",
      submitLabel: "Применить",
      build(form2) {
        form2.append(ui.node("p", "", "Body"));
        return {
          async onSubmit() {
            const err = new Error("Stale");
            err.status = 409;
            throw err;
          },
        };
      },
    });
    const form2 = doc.body.querySelector("form.dialog-form");
    await form2.trigger("submit");
    form2.querySelector('[role="alert"] button').click();
    assert.equal(reloaded, true);
    assert.equal(editorDialogOpen(), false);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("all 4 dialogs in offplan-dialogs.js handle 409 Conflict with reload action and unified Отмена button", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const conflictApi = async () => {
      const err = new Error("Карточка изменилась");
      err.status = 409;
      throw err;
    };

    const cases = [
      {
        name: "openPromoteDialog",
        open: (ui, onSaved) => openPromoteDialog(ui, {
          directionId: "dir-1", directionRevision: "r1", directionTitle: "IT", suggestedTitle: "Новый проект",
        }, null, onSaved),
      },
      {
        name: "openCreateKrTaskDialog",
        open: (ui, onSaved) => openCreateKrTaskDialog(ui, {
          krId: "kr-1", krRevision: "r2", krTitle: "KR 1", planTitle: "Q1", suggestedTaskTitle: "Задача",
        }, null, onSaved),
      },
      {
        name: "openIncludeProjectDialog",
        open: (ui, onSaved) => openIncludeProjectDialog(ui, {id: "p1", title: "Проект 1"}, {
          activePlans: [{id: "plan-1", title: "План Q1", revision: "r3"}],
          activeKeyResults: [{id: "kr-1", planId: "plan-1", title: "КР 1", revision: "r4"}],
        }, null, onSaved),
      },
      {
        name: "openLinkTaskDialog",
        open: (ui, onSaved) => openLinkTaskDialog(ui, {id: "t1", title: "Задача 1"}, {
          activeKeyResults: [{id: "kr-1", planTitle: "Q1", title: "КР 1", revision: "r5"}],
        }, null, onSaved),
      },
    ];

    for (const c of cases) {
      let reloaded = false;
      const ui = makeUI(doc, {api: conflictApi});
      c.open(ui, () => { reloaded = true; });
      const form = doc.body.querySelector("form.dialog-form");
      assert.ok(form, `${c.name} should mount form`);
      const cancelBtn = [...form.querySelectorAll("button")].find(b => b.textContent === "Отмена");
      assert.ok(cancelBtn, `${c.name} should render unified Отмена button`);

      await form.trigger("submit");
      assert.equal(editorDialogOpen(), true, `${c.name} stays open on 409`);
      const alertBox = form.querySelector('[role="alert"]');
      assert.match(alertBox.textAll(), /Карточка изменилась/, `${c.name} shows conflict notice`);
      const reloadBtn = alertBox.querySelector("button");
      assert.ok(reloadBtn, `${c.name} renders 409 reload action button`);
      reloadBtn.click();
      assert.equal(editorDialogOpen(), false, `${c.name} closes on reload`);
      assert.equal(reloaded, true, `${c.name} calls onSaved on reload`);
    }
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("personalization/preview-transaction.js drives preview -> token -> apply, conflict refresh, switches, and scope selects", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);
    const host = ui.node("div");
    const previewBox = ui.node("div");
    host.append(previewBox);
    doc.body.append(host);

    let rev = "rev-1";
    let draftTitle = "Skill A";
    let previewCalls = 0;
    let applyCalls = 0;
    let refreshed = false;
    let appliedResult = null;
    let failApplyOnce = true;

    const tx = createPreviewTransaction({
      host,
      previewBox,
      getRevision: () => rev,
      setRevision: next => { rev = next; },
      buildPayload: () => ({title: draftTitle}),
      requestPreview: async ({payload, revision}) => {
        previewCalls += 1;
        return {revision: revision + "-p", token: "tok-" + previewCalls, echoed: payload.title};
      },
      requestApply: async ({payload, revision, token}) => {
        applyCalls += 1;
        if (failApplyOnce) {
          failApplyOnce = false;
          const err = new Error("stale");
          err.payload = {code: "stale_revision"};
          throw err;
        }
        return {ok: true, payload, revision, token};
      },
      renderPreview: res => {
        previewBox.replaceChildren(ui.node("p", "", "Preview: " + res.echoed));
      },
      describeError: err => "ERR: " + (err.payload?.code || err.message),
      onApplied: res => { appliedResult = res; },
      onRefreshConflict: async () => {
        refreshed = true;
        rev = "rev-2";
        previewBox.replaceChildren(ui.node("p", "", "Refreshed"));
      },
    });

    assert.equal(tx.canApply(), false);
    await tx.runPreview();
    assert.equal(tx.canApply(), true);
    assert.equal(rev, "rev-1-p");
    assert.match(previewBox.textAll(), /Preview: Skill A/);

    // Untrusted event is ignored
    await tx.runApply({isTrusted: false});
    assert.equal(applyCalls, 0);

    // Edit invalidates reviewed token
    draftTitle = "Skill B";
    tx.invalidate(true);
    assert.equal(tx.canApply(), false);

    // Re-preview then hit stale_revision conflict on apply
    await tx.runPreview();
    assert.equal(tx.canApply(), true);
    await tx.runApply({isTrusted: true});
    assert.equal(tx.canApply(), false);
    assert.match(previewBox.textAll(), /ERR: stale_revision/);
    const refreshBtn = previewBox.querySelector("button");
    assert.equal(refreshBtn.textContent, "Обновить ревизию");
    await refreshBtn.trigger("click");
    assert.equal(refreshed, true);
    assert.equal(rev, "rev-2");

    // Re-preview and apply cleanly
    await tx.runPreview();
    await tx.runApply({isTrusted: true});
    assert.equal(appliedResult?.ok, true);
    assert.equal(appliedResult?.revision, "rev-2-p");
    assert.equal(appliedResult?.payload.title, "Skill B");

    // Toggle switch & scope selects
    let toggled = false;
    const sw = buildToggleSwitch({
      title: "Включить", checked: true, disabled: true, dataset: {ctxMode: "proposals"},
      describedBy: "help-1", onClick: () => { toggled = true; },
    });
    assert.equal(sw.getAttribute("role"), "switch");
    assert.equal(sw.getAttribute("aria-checked"), "true");
    assert.equal(sw.getAttribute("aria-describedby"), "help-1");
    assert.equal(sw.dataset.ctxMode, "proposals");
    assert.match(sw.textAll(), /На паузе/);
    assert.equal(toggled, false);

    const {dirSel, projSel} = buildDirectionProjectSelects({
      directions: [{id: "d1", title: "IT"}],
      projects: [{id: "p1", title: "Core"}],
      dirAllLabel: "Все направления",
      projAllLabel: "Все проекты",
    });
    assert.equal(dirSel.options.length, 2);
    assert.equal(projSel.options.length, 2);
    dirSel.value = "d1";
    populateScopeSelect(dirSel, [{id: "d1", title: "IT"}, {id: "d2", title: "Life"}], {preserveValue: true});
    assert.equal(dirSel.value, "d1");
    assert.equal(dirSel.options.length, 2);
  } finally {
    cleanup();
  }
});

test("overview/ops-shared.js exports shared constants, hash builder, banner, entries, conflicts, diff, and busy runner", async () => {
  const {doc, cleanup} = installDOM();
  try {
    assert.equal(PAGE_SIZE, 20);
    assert.equal(DIFF_CHUNK, 16384);
    assert.equal(opCommandLabel({command: "close_with_cascade"}), "Каскадное закрытие");
    assert.equal(opCommandLabel({command: "ops.undo"}), "Отмена операции");
    assert.equal(draftKindLabel({kind: "weekly_review"}), "Недельный обзор");
    assert.equal(draftKindLabel({kind: "inbox_batch"}), "Пакет Входящих");
    assert.equal(formatOpsStamp(""), "");
    assert.equal(formatOpsStamp("not-a-date"), "not-a-date");
    assert.equal(buildOverviewHash("#ops", {offset: 0, opId: ""}), "#ops");
    assert.equal(buildOverviewHash("#ops", {offset: 20, opId: "op-1"}), "#ops?offset=20&opId=op-1");

    const banner = renderOpsBanner("is-warn", "Внимание", "Детали");
    assert.equal(banner.getAttribute("role"), "alert");
    assert.match(banner.textAll(), /Внимание.*Детали/);

    const entries = renderOpsEntries([
      {action: "move", relPath: "Projects/a.md", pairedPath: "Archive/a.md", recordKind: "project", redacted: true},
    ], {showRecordMeta: true});
    assert.match(entries.textAll(), /move.*Projects\/a\.md.*Archive\/a\.md.*project.*Личное/);

    assert.equal(renderOpsConflicts([]), null);
    const conflicts = renderOpsConflicts([{code: "stale", message: "Changed", relPath: "Notes/x.md"}]);
    assert.match(conflicts.textAll(), /stale.*Changed.*Notes\/x\.md/);

    const host = doc.createElement("div");
    let moreOffset = null;
    renderPagedDiff(host, {text: "+line", truncated: true, nextOffset: 16384}, {
      onMore: off => { moreOffset = off; },
    });
    assert.match(host.textAll(), /\+line/);
    host.querySelector("button").click();
    assert.equal(moreOffset, 16384);

    const btn = doc.createElement("button");
    let seenError = null;
    await runBusyButton(btn, async () => {
      assert.equal(btn.disabled, true);
      throw new Error("boom");
    }, err => { seenError = err.message; });
    assert.equal(seenError, "boom");
    assert.equal(btn.disabled, false);
  } finally {
    cleanup();
  }
});

test("shared/pager.js supports localized separator via pagerRangeText and localizedRange option", () => {
  const {doc, cleanup} = installDOM();
  try {
    assert.equal(pagerRangeText(0, 20, 55), "1–20 из 55");
    assert.equal(pagerRangeText(20, 20, 55, " / "), "21–40 / 55");
    assert.equal(pagerRangeText(0, 0, 0), "");

    const localized = renderPager({
      offset: 0, limit: 20, total: 42, shown: 20, hasNext: true, localizedRange: true, onNext: () => {},
    });
    assert.equal(localized.querySelector(".pager-range").textContent, "1–20 из 42");

    const slashDefault = renderPager({
      offset: 0, limit: 20, total: 42, shown: 20, hasNext: true, onNext: () => {},
    });
    assert.equal(slashDefault.querySelector(".pager-range").textContent, "1–20 / 42");
  } finally {
    cleanup();
  }
});

test("shared/clipboard.js openPromptCopyDialog copies via clipboard or falls back to manual selection", async () => {
  const {doc, cleanup} = installDOM();
  const prevNav = globalThis.navigator;
  try {
    let written = "";
    Object.defineProperty(globalThis, "navigator", {
      configurable: true,
      value: {clipboard: {writeText: async text => { written = text; }}},
    });
    const content = doc.createElement("div");
    const input = doc.createElement("input");
    content.append(input);

    const dlg = openPromptCopyDialog({
      title: "Запрос",
      content,
      onInput: d => {
        d.setText(input.value ? "PROMPT: " + input.value : "");
      },
    });
    assert.ok(dlg);
    assert.equal(dlg.copy.disabled, true);

    input.value = "hello";
    content.dispatch("input");
    assert.equal(dlg.copy.disabled, false);
    assert.equal(dlg.preview.value, "PROMPT: hello");

    await dlg.copy.trigger("click");
    assert.equal(written, "PROMPT: hello");
    assert.equal(dlg.copied, "PROMPT: hello");

    // Manual fallback when clipboard rejects
    Object.defineProperty(globalThis, "navigator", {
      configurable: true,
      value: {clipboard: {writeText: async () => { throw new Error("denied"); }}},
    });
    doc.execCommand = () => false;
    await dlg.copy.trigger("click");
    assert.match(dlg.status.textContent, /Скопируйте выделенный текст/);
    dlg.session.close();
    assert.equal(editorDialogOpen(), false);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    Object.defineProperty(globalThis, "navigator", {configurable: true, value: prevNav});
    cleanup();
  }
});

test("shared/obsidian.js cardLinks, shared/api.js owner/context helpers, date-format, record-document, gantt, people, and intake helpers", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);

    // cardLinks
    const makeLink = cardLinks(ui, "/vault");
    const a = makeLink("Открыть", "Notes/a.md", null, null, "#Heading");
    assert.match(a.href, /^obsidian:\/\/open\?path=%2Fvault%2FNotes%2Fa\.md%23Heading$/);

    // isOwnerSession + fetchContextCatalog + postContextAction
    assert.equal(isOwnerSession(), true);
    const meta = doc.createElement("meta");
    meta.setAttribute("name", "brain-vault");
    meta.setAttribute("data-owner", "0");
    doc.head.append(meta);
    assert.equal(isOwnerSession(), false);
    meta.setAttribute("data-owner", "1");
    assert.equal(isOwnerSession(), true);

    const apiCalls = [];
    const fakeSend = (ep, payload, binding) => { apiCalls.push({ep, payload, binding}); return {ok: true}; };
    fetchContextCatalog({limit: 10}, fakeSend, "b1");
    postContextAction("preview", {x: 1}, fakeSend, "b1");
    assert.deepEqual(apiCalls, [
      {ep: "personalization/context/view", payload: {limit: 10}, binding: "b1"},
      {ep: "personalization/context/preview", payload: {x: 1}, binding: "b1"},
    ]);

    // formatMediumDateTime + formatBytes
    assert.equal(formatMediumDateTime(""), "");
    assert.equal(formatMediumDateTime("invalid"), "invalid");
    assert.ok(formatMediumDateTime("2026-06-01T12:00:00Z").length > 0);
    assert.equal(formatBytes(512), "512 Б");
    assert.equal(formatBytes(undefined, {emptyIfMissing: true}), "");

    // record-document typeNames, recordFields, renderSourceCitation
    assert.equal(typeNames.project, "Проект");
    assert.equal(recordFields.due, "Срок");
    const citation = renderSourceCitation(ui, {
      path: "Sources/Originals/meeting.md", line: 12, quote: "Договорились на май",
    }, {detailsClass: "project-source", body: [ui.node("small", "", "ok")]});
    assert.equal(citation.className, "project-source");
    assert.match(citation.querySelector("summary").textContent, /Оригинал · строка 12/);
    assert.equal(citation.querySelector("blockquote").textContent, "Договорились на май");

    // gantt-axis: planQuarter parity, kindPrefix parity, terminalState trusts server-translated ts.text
    assert.deepEqual(draftPlanQuarter({period: "2026-Q2"}), planQuarter({period: "2026-Q2"}));
    assert.equal(treeKindPrefix("КР", "Задача 1"), kindPrefix("КР", "Задача 1"));
    assert.deepEqual(
      terminalState({terminalState: {kind: "finished", source: "resolution", text: "Accepted by stakeholder (100% in OKR)"}}),
      {kind: "finished", text: "Accepted by stakeholder (100% in OKR)"},
    );
    assert.deepEqual(
      terminalState({terminalState: {kind: "cancelled", source: "resolution", text: ""}}),
      {kind: "cancelled", text: "Отменено (вне расчёта ОКР)"},
    );

    // gantt-rows shared helpers
    const table = doc.createElement("table");
    const tr = table.createTBody().insertRow();
    const cell = renderPercentCell(ui, tr, 45, {estimated: true});
    assert.equal(cell.textContent, "≈45%");
    const toggle = makeFoldToggle(ui, {key: "g1", label: "Группа", collapsed: true, onToggle: () => {}});
    assert.equal(toggle.getAttribute("aria-expanded"), "false");
    const lane = ui.node("div");
    appendSpanBand(ui, lane, {start: 20500, size: 30}, "2026-02-20", "2026-02-25", 50);
    assert.ok(lane.children.length >= 1);
    let selectedKey = null;
    const b1 = ui.button("Row 1", "", () => {}); b1.dataset.selection = "r1";
    const b2 = ui.button("Row 2", "", () => {}); b2.dataset.selection = "r2";
    const box = ui.node("div"); box.append(b1, b2);
    handleTimelineKeydown(box, {
      target: b1, key: "ArrowDown", preventDefault() {},
    }, {onSelect: k => { selectedKey = k; }});
    assert.equal(selectedKey, "r2");

    // gantt-okr-values shared threshold & reading formatters
    assert.equal(formatCriterionThreshold(">=", 90, "%"), "≥ 90 %");
    assert.equal(formatCriterionThreshold(">=", 90, "%", {spaced: false}), "≥90%");
    assert.equal(formatReadingValue({value: null, denominator: 0}, "%"), "Нет базы для расчёта");

    // people manager-line & URLs
    assert.equal(personURL("p 1"), "#person/p%201");
    assert.equal(teamURL("t1"), "#people?team=t1");
    const mgrLine = renderManagerLine(ui, {id: "m1", name: "Иван", role: "CTO"});
    assert.match(mgrLine.textAll(), /Руководитель: .*Иван.*CTO/);
    assert.equal(renderManagerLine(ui, {id: "m2", missing: true}), null);

    // intake shared OCR button
    let ocrDone = false;
    const ocrBtn = createOcrButton({
      button: ui.button,
      api: async (ep, payload) => {
        assert.equal(ep, "inbox/ocr");
        assert.equal(payload.path, "Inbox/scan.png");
        return {path: "Inbox/scan.ocr.md"};
      },
    }, {
      path: "Inbox/scan.png",
      onDone: () => { ocrDone = true; },
    });
    await ocrBtn.trigger("click");
    assert.equal(ocrDone, true);
  } finally {
    cleanup();
  }
});
