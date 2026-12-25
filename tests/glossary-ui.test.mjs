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
  glossaryEditorTitle, glossaryOrigins, glossaryReconcileModes, glossaryScopeNames,
  glossaryStatuses, glossaryTabLabels, parseLineList, parseScopeCode, scopeCode,
} from "../second_brain/web/personalization/glossary-labels.js";
import {
  buildScopeSelect, openGlossaryEditor, openGlossaryLookupModal,
} from "../second_brain/web/personalization/glossary-editor.js";
import {mountGlossaryPanel, renderGlossaryProposalCard} from "../second_brain/web/personalization/glossary-panel.js";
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
    assert.equal(refreshed, 1);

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
