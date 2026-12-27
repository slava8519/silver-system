import test from "node:test";
import assert from "node:assert/strict";
import {installDOM} from "./helpers/dom-fake.mjs";
import {
  glossaryApply, glossaryLookup, glossaryPreview, glossaryProposals, glossaryView,
} from "../second_brain/web/shared/api.js";
import {
  GLOSSARY_RECONCILE_MODES, GLOSSARY_SCOPES, GLOSSARY_STATUSES, buildGlossaryPayload, buildScopeTitleMap,
  describeGlossaryError, emptyGlossaryMessage, formatAliasesPreview, formatGlossaryDateTime,
  formatLineList, formatScopeLabel, glossaryActions, glossaryCardPath, glossaryConsequenceText,
  glossaryEditorTitle, glossaryFieldLabels, glossaryOrigins, glossaryReconcileModes, glossaryScopeNames,
  glossaryStatuses, glossaryTabLabels, isQueueOnlyProposal, parseLineList, parseScopeCode, scopeCode,
} from "../second_brain/web/personalization/glossary-labels.js";
import {
  checkGlossaryConflictStatus, extractGlossarySnapshot, mergeGlossaryFields, mountGlossaryMergePicker,
  renderGlossaryConflictResolution, renderGlossaryDiff, resolveGlossaryConflict,
} from "../second_brain/web/personalization/glossary-conflict.js";
import {
  buildScopeSelect, openGlossaryEditor, openGlossaryLookupModal,
} from "../second_brain/web/personalization/glossary-editor.js";
import {
  mountGlossaryPanel, renderGlossaryInboxSection, renderGlossaryProposalCard,
} from "../second_brain/web/personalization/glossary-panel.js";
import {personalizationPage, proposalInbox} from "../second_brain/web/personalization/panel.js";
import {quickCommands} from "../second_brain/web/app/command-palette.js";
import {parentView} from "../second_brain/web/app/workspace-navigation.js";

const flush = () => new Promise(resolve => setTimeout(resolve, 0));

test("shared/api glossary helpers route to /api/glossary/* endpoints with binding", async () => {
  const calls = [];
  const send = async (path, payload, binding) => {
    calls.push([path, payload, binding]);
    return {ok: true};
  };
  await glossaryView({status: "active"}, send, "b1");
  await glossaryProposals({limit: 10}, send, "b1");
  await glossaryLookup({term: "РГ"}, send, "b1");
  await glossaryPreview({payload: {action: "save"}, revision: "r1"}, send, "b1");
  await glossaryApply({payload: {action: "save"}, revision: "r1", token: "t1"}, send, "b1");
  assert.deepEqual(calls, [
    ["glossary/view", {status: "active"}, "b1"],
    ["glossary/proposals", {limit: 10}, "b1"],
    ["glossary/lookup", {term: "РГ"}, "b1"],
    ["glossary/preview", {payload: {action: "save"}, revision: "r1"}, "b1"],
    ["glossary/apply", {payload: {action: "save"}, revision: "r1", token: "t1"}, "b1"],
  ]);
});

test("glossary-labels formats scopes, aliases, paths, consequences, and errors", () => {
  assert.deepEqual(GLOSSARY_SCOPES, ["vault", "direction", "project"]);
  assert.deepEqual(GLOSSARY_STATUSES, ["active", "proposed", "archived"]);
  assert.equal(GLOSSARY_RECONCILE_MODES.length, 4);
  assert.equal(glossaryTabLabels.proposed, "На уточнении");
  assert.equal(glossaryStatuses.active, "Подтверждён");
  assert.equal(glossaryScopeNames.vault, "Всё хранилище");
  assert.equal(glossaryOrigins.agent_proposal, "Предложение из чата");
  assert.equal(glossaryActions.merge_alias, "Добавить алиасом");
  assert.equal(glossaryReconcileModes.rebind_scope, "Уточнить область");

  assert.equal(scopeCode("vault"), "vault");
  assert.equal(scopeCode("direction", "d-it"), "direction:d-it");
  assert.deepEqual(parseScopeCode("vault"), {scope: "vault", scopeId: null});
  assert.deepEqual(parseScopeCode("project:p-1"), {scope: "project", scopeId: "p-1"});

  const map = buildScopeTitleMap([{id: "d-it", title: "ИТ-проекты"}], [{id: "p-1", title: "Релиз"}]);
  assert.equal(formatScopeLabel({scope: "vault"}, map), "Всё хранилище");
  assert.equal(formatScopeLabel({scope: "direction", scopeId: "d-it"}, map), "Направление · ИТ-проекты");
  assert.equal(formatScopeLabel({scope: "project", scopeId: "p-1"}, map), "Проект · Релиз");

  assert.deepEqual(formatAliasesPreview(["a", "b", "c", "d", "e"], 4), {
    visible: ["a", "b", "c", "d"], overflow: 1, rest: ["e"],
  });
  assert.deepEqual(parseLineList("  РГ \n\n релиз гейт "), ["РГ", "релиз гейт"]);
  assert.equal(formatLineList(["a", "", "b"]), "a\nb");
  assert.ok(formatGlossaryDateTime("2026-06-01T12:00:00Z").length > 0);
  assert.equal(glossaryCardPath({id: "id-1"}), "Settings/Glossary/id-1.md");
  assert.match(emptyGlossaryMessage("archived", false), /Архив словаря пуст/);
  assert.match(emptyGlossaryMessage("active", true), /По этим фильтрам/);
  assert.equal(glossaryEditorTitle("create"), "Новый термин словаря");
  assert.match(glossaryConsequenceText("forget"), /без возможности отмены/);
  assert.match(describeGlossaryError({payload: {code: "alias_exists"}}), /алиас или термин уже используется/);
  assert.match(describeGlossaryError({status: 403}), /авторизованной сессии/);
});

test("glossary-editor builds payloads, drives preview->apply, preserves draft on stale_revision, and runs lookup", async () => {
  const dirs = [{id: "d-it", title: "ИТ-проекты"}, {id: "d-life", title: "Личное"}];
  const projs = [{id: "p-perf", title: "Парфюмерия"}];

  assert.deepEqual(buildGlossaryPayload("create", {
    term: " Release Gate ", scopeCode: "vault", aliasesText: "РГ\nрелиз гейт",
    definition: " Точка контроля ", outputForm: "Release Gate", sourcesText: "Notes/A.md",
  }), {
    action: "save", term: "Release Gate", aliases: ["РГ", "релиз гейт"],
    definition: "Точка контроля", outputForm: "Release Gate", sources: ["Notes/A.md"], scope: "vault",
  });
  assert.deepEqual(buildGlossaryPayload("merge_alias", {
    targetTermId: "t-1", aliasesText: "изо е\nIES",
  }, {id: "prop-1"}), {
    action: "merge_alias", targetTermId: "t-1", aliases: ["изо е", "IES"], sourceId: "prop-1",
  });
  assert.deepEqual(buildGlossaryPayload("reconcile", {
    reconcileMode: "rebind_scope", scopeCode: "direction:d-it",
  }, {id: "t-2"}), {
    action: "reconcile", id: "t-2", mode: "rebind_scope", scope: "direction", scopeId: "d-it",
  });

  const {doc, cleanup} = installDOM();
  let session = null;
  let lookupSession = null;
  try {
    const sel = buildScopeSelect("scope", dirs, projs, "direction:d-it", "Все области");
    assert.equal(sel.value, "direction:d-it");
    assert.ok(sel.querySelector('option[value="project:p-perf"]'));

    let failStale = true;
    let refreshed = 0;
    const ctx = {
      vault: "Test", revision: "rev-1", directions: dirs, projects: projs, items: [],
      refresh: async () => { refreshed += 1; },
      api: async (ep, body) => {
        if (ep === "glossary/view") return {revision: "rev-2", items: []};
        if (ep === "glossary/preview") {
          return {revision: body.revision, valid: true, conflicts: [], token: "tok-" + body.revision};
        }
        if (ep === "glossary/apply") {
          if (failStale) {
            failStale = false;
            const err = new Error("stale");
            err.status = 409;
            err.payload = {code: "stale_revision"};
            throw err;
          }
          return {changed: true, revision: "rev-3", id: "new-1"};
        }
        if (ep === "glossary/lookup") {
          return {
            status: "ok", dataOnly: true, unknown: [],
            matches: [{
              index: 0, id: "m-1", term: "Изо Е Супер", matchedBy: "alias", status: "proposed",
              definition: "", outputForm: "Iso E Super", question: "Уточнить процент ввода",
              scope: "direction", scopeId: "d-life",
            }],
          };
        }
        return {};
      },
    };

    session = openGlossaryEditor(ctx, "create");
    assert.ok(session);
    const termInput = doc.body.querySelector('input[name="term"]');
    const defArea = doc.body.querySelector('textarea[name="definition"]');
    termInput.value = "Изо Е Супер";
    defArea.value = "Древесный компонент";
    termInput.dispatch("input");

    await doc.body.querySelector('[data-gl-preview="create"]').click();
    await flush();
    const applyBtn = doc.body.querySelector('[data-gl-apply="create"]');
    assert.equal(applyBtn.disabled, false);

    await applyBtn.click();
    await flush();
    assert.equal(termInput.value, "Изо Е Супер");
    assert.match(doc.body.querySelector(".pref-preview").textContent, /Обновите ревизию/);

    await doc.body.querySelector(".pref-preview button").click();
    await flush();
    assert.equal(ctx.revision, "rev-2");

    await doc.body.querySelector('[data-gl-preview="create"]').click();
    await flush();
    await doc.body.querySelector('[data-gl-apply="create"]').click();
    await flush();
    // GL-A03: resolveGlossaryConflict refreshes table/revision on stale_revision, then apply refreshes again.
    assert.equal(refreshed, 2);

    lookupSession = openGlossaryLookupModal(ctx);
    assert.ok(lookupSession);
    const lookupTerm = doc.body.querySelector('input[name="lookupTerm"]');
    lookupTerm.value = "изо е";
    await doc.body.querySelector("dialog form").trigger("submit");
    await flush();
    assert.match(doc.body.querySelector(".gl-lookup-results").textContent, /Кандидат на уточнении/);
    assert.match(doc.body.querySelector(".gl-lookup-results").textContent, /Iso E Super/);
  } finally {
    session?.close();
    lookupSession?.close();
    cleanup();
  }
});

test("glossary-panel renders table, alias overflow, XSS-safe content, tabs, and panel.js navigation", async () => {
  const {doc, hist, loc, cleanup} = installDOM({initialHref: "http://localhost/#personalization"});
  try {
    const xss = '<img src=x onerror="window.__xss=1">';
    const longDef = "Очень длинное описание термина. ".repeat(8);
    const host = doc.createElement("main");
    doc.body.append(host);
    const viewCalls = [];

    const api = async (ep, payload) => {
      if (ep === "planning-vault") return {name: "TestVault", root: "/tmp/TestVault", binding: "b1"};
      if (ep === "glossary/view") {
        viewCalls.push(payload);
        const st = payload.status || "active";
        return {
          enabled: true, proposals: true, revision: "rev-gl",
          counts: {active: 1, proposed: 1, archived: 0},
          directions: [{id: "it", title: "ИТ-проекты"}, {id: "life", title: "Личное"}],
          projects: [{id: "perf", title: "Парфюмерия"}],
          issues: [], legacyP5Count: 1,
          items: st === "proposed" ? [{
            id: "g-prop", status: "proposed", scope: "direction", scopeId: "life",
            term: "ТТ", aliases: ["трекер тренировок"], definition: "", question: "Это трекер тренировок?",
            origin: "agent_proposal",
          }] : [{
            id: "g-act", status: "active", scope: "project", scopeId: "perf",
            term: xss, aliases: ["а1", "а2", "а3", "а4", "а5"],
            definition: longDef, outputForm: "Iso E Super", sources: ["Notes/Perfume.md"],
            origin: "owner_entry",
          }],
          total: 1, nextOffset: null,
        };
      }
      if (ep === "personalization/context/view") {
        return {enabled: true, proposals: true, revision: "rev-ctx", issues: [], total: 0, items: [], nextOffset: null};
      }
      if (ep === "glossary/proposals") {
        return {enabled: true, proposals: true, revision: "rev-p", items: [{
          id: "g-prop", proposalId: "g-prop", action: "save_term", status: "proposed",
          scope: "vault", term: "Release Gate", aliases: ["РГ"], question: "Уточнить?",
        }]};
      }
      if (ep === "personalization/context/proposals") {
        return {enabled: true, proposals: true, revision: "rev-cp", items: []};
      }
      return {};
    };

    // 1. Default tab is Context Skills ("Ситуативные навыки"), page title is "Навыки и словарь"
    await personalizationPage(host, new URLSearchParams(), api);
    assert.equal(host.querySelector("h1").textContent, "Навыки и словарь");
    assert.equal(host.querySelector('.ctx-section-nav [aria-current]').dataset.ctxSection, "context");

    // 2. Switch to Glossary tab ("Словарь")
    host.querySelector('.ctx-section-nav [data-ctx-section="glossary"]').click();
    await flush();
    await flush();
    assert.equal(loc.hash, "#personalization?section=glossary");
    assert.equal(hist.state, null);
    assert.equal(host.querySelectorAll("img").length, 0);
    assert.ok(host.textContent.includes(xss));
    assert.match(host.textContent, /устаревшие файлы P5: 1/);

    // Expand "+ещё 1" alias chip and long definition
    const moreChip = host.querySelector(".gl-chip-more");
    assert.equal(moreChip.textContent, "+ещё 1");
    moreChip.click();
    assert.ok(host.textContent.includes("а5"));

    const defToggle = host.querySelector(".gl-def-toggle");
    assert.ok(defToggle);
    defToggle.click();
    assert.equal(defToggle.textContent, "Свернуть");

    // Switch to "На уточнении" tab
    host.querySelector('[data-gl-tab="proposed"]').click();
    await flush();
    assert.equal(viewCalls.at(-1).status, "proposed");
    assert.match(host.textContent, /Уточнить и принять/);
    assert.match(host.textContent, /Сделать алиасом/);

    // 3. Direct mountGlossaryPanel + renderGlossaryProposalCard + proposalInbox + nav aliases
    const glHost = doc.createElement("div");
    doc.body.append(glHost);
    await mountGlossaryPanel(glHost, {api, binding: "b1", vault: "V", root: "/V"});
    const searchInput = glHost.querySelector('input[name="glQuery"]');
    searchInput.value = "Iso";
    searchInput.dispatch("keydown", {key: "Enter"});
    await flush();
    assert.equal(viewCalls.at(-1).query, "Iso");

    const pCard = renderGlossaryProposalCard({directions: [], projects: []}, {
      id: "p-alias", action: "add_alias", status: "proposed", scope: "vault", term: "Release Gate", aliases: ["РГ"],
    });
    assert.match(pCard.textContent, /Словарь · алиас/);

    const inbox = doc.createElement("main");
    doc.body.append(inbox);
    await proposalInbox(inbox, api, "b1");
    assert.match(inbox.textContent, /Предложения: навыки и словарь/);
    assert.equal(inbox.querySelectorAll(".gl-proposal-card").length, 1);

    assert.equal(parentView("#glossary"), "#overview");
    assert.ok(quickCommands({go() {}}).some(c => c.title === "Навыки и словарь"));
    assert.ok(quickCommands({go() {}}).some(c => c.id === "nav-glossary"));
  } finally {
    cleanup();
  }
});

test("glossary-editor handles accept add_alias, merge_alias async load, reconcile, configure, and lookup edge states", async () => {
  assert.deepEqual(buildGlossaryPayload("configure", {enabled: false, proposals: true}), {
    action: "configure", enabled: false, proposals: true,
  });
  assert.deepEqual(buildGlossaryPayload("archive", {}, {id: "g-1"}), {action: "archive", id: "g-1"});
  assert.deepEqual(buildGlossaryPayload("restore", {}, {id: "g-1"}), {action: "restore", id: "g-1"});
  assert.deepEqual(buildGlossaryPayload("forget", {}, {proposalId: "p-1"}), {action: "forget", id: "p-1"});
  assert.deepEqual(buildGlossaryPayload("accept", {aliasesText: "А1\nА2"}, {
    proposalId: "p-2", action: "add_alias",
  }), {action: "accept", id: "p-2", aliases: ["А1", "А2"]});
  assert.deepEqual(buildGlossaryPayload("edit", {
    term: "КП", scopeCode: "project:p-1", aliasesText: "контрольный пункт",
    definition: "Финальная проверка", outputForm: "", sourcesText: "",
  }, {id: "g-2"}), {
    action: "save", id: "g-2", term: "КП", aliases: ["контрольный пункт"],
    definition: "Финальная проверка", outputForm: null, sources: [], scope: "project", scopeId: "p-1",
  });

  const dirs = [{id: "d-it", title: "ИТ-проекты"}];
  const projs = [{id: "p-1", title: "Релиз"}];
  const {doc, cleanup} = installDOM();
  let session = null;
  try {
    let viewItems = [];
    let lookupResp = {status: "none", matches: []};
    const ctx = {
      vault: "Test", revision: "rev-1", directions: dirs, projects: projs, items: [],
      refresh: async () => {},
      api: async ep => {
        if (ep === "glossary/view") return {revision: "rev-2", items: viewItems};
        if (ep === "glossary/preview") {
          return {
            revision: "rev-2", valid: true, token: "tok-2",
            conflicts: [{term: "РГ", matchedKey: "рг"}],
            item: {term: "РГ", scope: "vault", aliases: ["релиз гейт"], definition: "Проверка"},
          };
        }
        if (ep === "glossary/apply") return {changed: true, revision: "rev-3"};
        if (ep === "glossary/lookup") {
          if (lookupResp instanceof Error) throw lookupResp;
          return lookupResp;
        }
        return {};
      },
    };

    // accept add_alias
    session = openGlossaryEditor(ctx, "accept", {
      proposalId: "p-alias", action: "add_alias", term: "Release Gate",
      aliases: ["РГ"], question: "Добавить алиас?",
    });
    assert.ok(doc.body.querySelector('textarea[name="aliases"]'));
    session.close();

    // merge_alias async load when empty -> note shown, apply disabled
    session = openGlossaryEditor(ctx, "merge_alias", {id: "g-prop", term: "КП", aliases: ["кп"]});
    await flush();
    assert.match(doc.body.querySelector("dialog form").textContent, /Сначала подтвердите/);
    session.close();

    // merge_alias async load when active items exist
    viewItems = [{id: "g-act", status: "active", term: "Release Gate", scope: "vault"}];
    session = openGlossaryEditor(ctx, "merge_alias", {id: "g-prop", term: "КП", aliases: ["кп"], targetTermId: "g-act"});
    await flush();
    assert.equal(doc.body.querySelector('select[name="targetTermId"]').value, "g-act");
    await doc.body.querySelector('[data-gl-preview="merge_alias"]').click();
    await flush();
    assert.match(doc.body.querySelector(".pref-preview").textContent, /РГ: рг/);
    session.close();

    // reconcile with brokenScope + change to rebind_scope
    session = openGlossaryEditor(ctx, "reconcile", {id: "g-brk", brokenScope: true});
    await flush();
    const recSel = doc.body.querySelector('select[name="reconcileMode"]');
    assert.equal(recSel.value, "rebind_scope");
    recSel.value = "accept_card";
    recSel.dispatch("change");
    await flush();
    session.close();

    // configure
    session = openGlossaryEditor(ctx, "configure", {enabled: false, proposals: false});
    await flush();
    assert.match(doc.body.querySelector(".pref-preview").textContent, /Выкл/);
    session.close();

    // lookup edge cases: none, empty matches, error
    session = openGlossaryLookupModal(ctx);
    const input = doc.body.querySelector('input[name="lookupTerm"]');
    input.value = "неизвестно";
    await doc.body.querySelector("dialog form").trigger("submit");
    await flush();
    assert.match(doc.body.querySelector(".gl-lookup-results").textContent, /Словарь пуст/);

    lookupResp = {status: "ok", matches: []};
    await doc.body.querySelector("dialog form").trigger("submit");
    await flush();
    assert.match(doc.body.querySelector(".gl-lookup-results").textContent, /не найдено/);

    lookupResp = new Error("lookup fail");
    await doc.body.querySelector("dialog form").trigger("submit");
    await flush();
    assert.match(doc.body.querySelector(".gl-lookup-results").textContent, /lookup fail/);
    session.close();
  } finally {
    session?.close();
    cleanup();
  }
});

test("glossary-conflict 3-way merge, status checks, diff, forgetPlan, and stale_revision edit/accept flows", async () => {
  const base = {
    term: "Release Gate", scope: "direction", scopeId: "d-it",
    aliases: ["РГ"], definition: "Старое описание", outputForm: "", sources: [],
  };
  const server = {
    term: "Release Gate", scope: "direction", scopeId: "d-it",
    aliases: ["РГ", "rg"], definition: "Серверное описание", outputForm: "Release Gate", sources: ["Notes/S.md"],
  };
  const draft = {
    term: "Release Gate", scope: "vault", scopeId: null,
    aliases: ["РГ"], definition: "Моё описание", outputForm: "", sources: [],
  };

  const snap = extractGlossarySnapshot(base);
  assert.equal(snap.scope, "direction");
  assert.deepEqual(extractGlossarySnapshot({action: "add_alias", aliases: ["а1"]}, "accept"), {aliases: ["а1"]});

  const merged = mergeGlossaryFields(base, server, draft, "edit");
  assert.equal(merged.hasConflicts, true);
  assert.deepEqual(merged.conflicts.map(c => c.field), ["definition"]);
  assert.deepEqual(merged.autoMerged.map(m => m.field), ["aliases", "outputForm", "sources"]);
  assert.equal(merged.merged.scope, "vault");
  assert.equal(merged.merged.scopeId, null);
  assert.equal(merged.merged.outputForm, "Release Gate");
  assert.deepEqual(merged.merged.sources, ["Notes/S.md"]);

  assert.equal(checkGlossaryConflictStatus(null).status, "missing");
  assert.equal(checkGlossaryConflictStatus({status: "needs_review"}).status, "needs_review");
  assert.equal(checkGlossaryConflictStatus({status: "archived"}, "edit").status, "archived");
  assert.equal(checkGlossaryConflictStatus({status: "active"}, "accept").status, "active");
  assert.equal(checkGlossaryConflictStatus({status: "proposed", targetStatus: "needs_review"}, "accept").status, "needs_review");
  assert.equal(checkGlossaryConflictStatus({status: "active"}, "edit").ok, true);

  assert.equal(isQueueOnlyProposal({action: "add_alias"}), true);
  assert.equal(glossaryCardPath({id: "p-1", action: "add_alias", targetTermId: "t-1"}), "Settings/Glossary/t-1.md");
  assert.equal(glossaryCardPath({id: "p-1", action: "add_alias"}), null);
  assert.equal(glossaryFieldLabels.outputForm, "В отчётах");
  assert.equal(buildGlossaryPayload("edit", {
    term: "Т", scopeCode: "vault", aliasesText: "", definition: "Оп", outputForm: "", sourcesText: "",
  }, {id: "g-1"}).scopeId, null);
  assert.equal(buildGlossaryPayload("accept", {
    term: "Т", scopeCode: "vault", aliasesText: "", definition: "Оп", outputForm: "", sourcesText: "",
  }, {id: "p-1"}).scopeId, null);

  const {doc, cleanup} = installDOM();
  let session = null;
  try {
    const titleMap = buildScopeTitleMap([{id: "d-it", title: "ИТ"}], []);
    const diffEl = renderGlossaryDiff("Сейчас", base, "После", server, titleMap);
    assert.match(diffEl.textContent, /Release Gate/);
    assert.match(diffEl.textContent, /Notes\/S\.md/);

    const previewBox = doc.createElement("div");
    doc.body.append(previewBox);
    const chosen = [];
    renderGlossaryConflictResolution(previewBox, {
      mergeResult: merged, serverSnapshot: server, draftSnapshot: merged.merged, titleMap,
      onChoose: (field, which, val) => chosen.push([field, which, val]),
    });
    const srvBtn = previewBox.querySelectorAll(".ctx-conflict-choices button")[1];
    srvBtn.click();
    assert.equal(srvBtn.getAttribute("aria-pressed"), "true");
    assert.deepEqual(chosen, [["definition", "server", "Серверное описание"]]);
    previewBox.remove();

    // End-to-end stale_revision in edit mode via openGlossaryEditor + resolveGlossaryConflict + close refresh
    let refreshCount = 0;
    let failOnce = true;
    const item = {id: "g-1", status: "active", ...base};
    let serverRecord = {id: "g-1", status: "active", ...server};
    const ctx = {
      vault: "V", revision: "rev-1", directions: [{id: "d-it", title: "ИТ"}], projects: [], items: [item],
      refresh: async () => { refreshCount += 1; },
      api: async (ep, body) => {
        if (ep === "glossary/view") return {revision: "rev-2", items: [serverRecord]};
        if (ep === "glossary/preview") {
          if (body.payload.action === "forget") {
            return {
              revision: body.revision, valid: true, token: "tok-f",
              before: serverRecord, item: serverRecord,
              forgetPlan: {id: "g-1", term: "Release Gate", dependentProposals: [{proposalId: "p-1"}], deletedCount: 1},
            };
          }
          if (failOnce) {
            failOnce = false;
            const err = new Error("stale");
            err.status = 409;
            err.payload = {code: "stale_revision"};
            throw err;
          }
          return {revision: body.revision, valid: true, token: "tok-2", before: serverRecord, item: body.payload};
        }
        if (ep === "glossary/apply") return {changed: true, revision: "rev-3", id: "g-1"};
        return {};
      },
    };

    session = openGlossaryEditor(ctx, "edit", item);
    const defArea = doc.body.querySelector('textarea[name="definition"]');
    defArea.value = "Моё описание";
    defArea.dispatch("input");
    await doc.body.querySelector('[data-gl-preview="edit"]').click();
    await flush();
    assert.match(doc.body.querySelector(".pref-preview").textContent, /Обновите ревизию/);

    await doc.body.querySelector(".pref-preview button").click();
    await flush();
    assert.equal(ctx.revision, "rev-2");
    assert.equal(doc.body.querySelector('input[name="outputForm"]').value, "Release Gate");
    assert.equal(doc.body.querySelector('textarea[name="sources"]').value, "Notes/S.md");
    doc.body.querySelectorAll("dialog .ctx-conflict-choices button")[1].click();
    assert.equal(defArea.value, "Серверное описание");

    await doc.body.querySelector('[data-gl-preview="edit"]').click();
    await flush();
    assert.match(doc.body.querySelector(".pref-preview").textContent, /Сейчас/);
    assert.match(doc.body.querySelector(".pref-preview").textContent, /После/);
    await doc.body.querySelector('[data-gl-apply="edit"]').click();
    await flush();
    assert.equal(refreshCount, 2);

    // Blocked status on stale_revision + refresh on close without saving
    serverRecord = {id: "g-1", status: "needs_review", ...server};
    failOnce = true;
    session = openGlossaryEditor(ctx, "edit", item);
    await doc.body.querySelector('[data-gl-preview="edit"]').click();
    await flush();
    await doc.body.querySelector(".pref-preview button").click();
    await flush();
    assert.match(doc.body.querySelector(".pref-preview").textContent, /требует сверки/);
    assert.equal(doc.body.querySelector('[data-gl-preview="edit"]').disabled, true);
    session.close();
    assert.equal(refreshCount, 4);

    // forgetPlan preview
    session = openGlossaryEditor(ctx, "forget", serverRecord);
    await flush();
    assert.match(doc.body.querySelector(".pref-preview").textContent, /Зависимых предложений: 1/);
    session.close();

    // Direct resolveGlossaryConflict for accept fallback to proposals
    const box2 = doc.createElement("div");
    doc.body.append(box2);
    const rAcc = await resolveGlossaryConflict({
      ctx: {
        ...ctx,
        api: async ep => ep === "glossary/proposals"
          ? {revision: "rev-9", items: [{id: "p-9", proposalId: "p-9", action: "add_alias", status: "proposed", aliases: ["а1", "а2"]}]}
          : {revision: "rev-8", items: []},
      },
      mode: "accept",
      item: {id: "p-9", proposalId: "p-9", action: "add_alias", aliases: ["а1"]},
      previewBox: box2,
      readDraft: () => ({aliasesText: "а1"}),
      applyDraft: () => {},
      getBase: () => ({aliases: ["а1"]}),
    });
    assert.equal(rAcc.ok, true);
    assert.deepEqual(rAcc.mergeResult.autoMerged.map(m => m.field), ["aliases"]);
  } finally {
    session?.close();
    cleanup();
  }
});

test("merge_alias search/pagination (101+ targets), Inbox pagination, and independent error/retry queues", async () => {
  const {doc, cleanup} = installDOM();
  let session = null;
  try {
    const viewQueries = [];
    const page1 = Array.from({length: 50}, (_, i) => ({id: `t-${i}`, status: "active", term: `Term ${i}`, scope: "vault"}));
    const page2 = [{id: "t-100", status: "active", term: "Target 101", scope: "vault"}];
    const ctx = {
      vault: "V", revision: "rev-1", directions: [], projects: [], items: [],
      refresh: async () => {},
      api: async (ep, body) => {
        if (ep === "glossary/view") {
          viewQueries.push(body);
          if (body.query === "Target 101") return {revision: "rev-1", items: page2, nextOffset: null};
          if (body.query === "empty") return {revision: "rev-1", items: [], nextOffset: null};
          if (body.offset === 50) return {revision: "rev-1", items: page2, nextOffset: null};
          return {revision: "rev-1", items: page1, nextOffset: 50};
        }
        return {};
      },
    };
    session = openGlossaryEditor(ctx, "merge_alias", {id: "p-new", term: "Алиас101"});
    await flush();
    const previewBtn = doc.body.querySelector('[data-gl-preview="merge_alias"]');
    assert.equal(previewBtn.disabled, false);
    const moreBtn = doc.body.querySelector(".gl-picker-tools button");
    assert.equal(moreBtn.hidden, false);
    moreBtn.click();
    await flush();
    assert.ok(doc.body.querySelector('select[name="targetTermId"] option[value="t-100"]'));

    const searchInput = doc.body.querySelector('input[name="targetTermSearch"]');
    searchInput.value = "Target 101";
    searchInput.dispatch("keydown", {key: "Enter"});
    await flush();
    assert.equal(doc.body.querySelector('select[name="targetTermId"]').value, "t-100");

    searchInput.value = "empty";
    searchInput.dispatch("keydown", {key: "Enter"});
    await flush();
    assert.equal(previewBtn.disabled, true);
    assert.match(doc.body.textContent, /Нет подходящих подтверждённых терминов/);
    session.close();

    // Direct mountGlossaryMergePicker error branch
    const fb = doc.createElement("div");
    doc.body.append(fb);
    let readyState = true;
    mountGlossaryMergePicker(fb, {
      ...ctx,
      api: async () => { throw new Error("picker fail"); },
    }, {id: "p-x", term: "X"}, flag => { readyState = flag; });
    await flush();
    assert.equal(readyState, false);
    assert.match(fb.textContent, /picker fail/);

    // Independent Inbox queues + pagination + needs_review target block
    const inbox = doc.createElement("main");
    doc.body.append(inbox);
    let failGl = true;
    const propOffsets = [];
    const inboxApi = async (ep, body) => {
      if (ep === "glossary/proposals") {
        propOffsets.push(body?.offset ?? 0);
        if (failGl) {
          const e = new Error("damaged");
          e.status = 409;
          e.payload = {code: "damaged"};
          throw e;
        }
        return {
          enabled: true, proposals: true, revision: "r-p",
          directions: [{id: "d-it", title: "ИТ"}], projects: [],
          total: 21, offset: body?.offset ?? 0, limit: 20, nextOffset: (body?.offset ?? 0) === 0 ? 20 : null,
          items: (body?.offset ?? 0) === 0
            ? [{id: "p-1", proposalId: "p-1", action: "save_term", status: "proposed", scope: "direction", scopeId: "d-it", term: "Кандидат 1"}]
            : [{id: "p-21", proposalId: "p-21", action: "add_alias", targetTermId: "t-brk", targetStatus: "needs_review", status: "proposed", scope: "vault", term: "ТТ", aliases: ["тт-2"]}],
        };
      }
      if (ep === "personalization/context/proposals") {
        return {
          enabled: true, revision: "r-c",
          items: [{id: "cp-1", kind: "context_proposal", status: "proposed", action: "save_skill", title: "Навык из чата", origin: "agent_proposal"}],
        };
      }
      return {};
    };
    await proposalInbox(inbox, inboxApi, "b1");
    assert.equal(inbox.querySelector("section").hidden, false);
    assert.equal(inbox.querySelectorAll('[data-kind="context_proposal"]').length, 1);
    assert.match(inbox.querySelector(".gl-inbox-err").textContent, /проверить целостность/);

    failGl = false;
    inbox.querySelector(".gl-inbox-err button").click();
    await flush();
    assert.equal(inbox.querySelectorAll(".gl-proposal-card").length, 1);
    assert.ok(inbox.querySelector('[data-gl-inbox-pager="1"]'));
    inbox.querySelector('[data-gl-inbox-pager="1"] button').click();
    await flush();
    assert.deepEqual(propOffsets, [0, 0, 20]);
    assert.match(inbox.textContent, /Целевой термин требует сверки/);
    assert.equal(inbox.querySelector(".gl-proposal-card button").disabled, true);

    const errHost = doc.createElement("div");
    doc.body.append(errHost);
    let retried = 0;
    renderGlossaryInboxSection(errHost, {directions: [], projects: []}, null, new Error("boom"), {onRetry: () => { retried += 1; }});
    errHost.querySelector(".gl-inbox-err button").click();
    assert.equal(retried, 1);
  } finally {
    session?.close();
    cleanup();
  }
});
