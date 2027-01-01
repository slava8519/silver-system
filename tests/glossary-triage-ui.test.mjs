import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {enMessages} from "../second_brain/web/shared/i18n.js";
import {personalizationPage, proposalInbox} from "../second_brain/web/personalization/panel.js";
import {mountGlossaryPanel} from "../second_brain/web/personalization/glossary-panel.js";
import {draftKindLabel, showDraftsPanel} from "../second_brain/web/overview/drafts-panel.js";
import {opCommandLabel} from "../second_brain/web/overview/ops-panel.js";
import {buildAttentionModel, renderOverviewAttention} from "../second_brain/web/overview/overview-attention.js";

const flush = () => new Promise(resolve => setTimeout(resolve, 15));

function makeSampleProposalsResponse(overrides = {}) {
  return {
    dataOnly: true,
    enabled: true,
    proposals: true,
    revision: "rev-gl-1",
    settings: {
      inboxMinSources: 2,
      proposedTtlDays: 45,
      autoArchiveExpired: true,
      allowAgentRejectProposed: false,
    },
    proposalCounts: {
      inbox: 2,
      backlog: 76,
      stale: 1,
      collisions: 1,
      legacyMigration: 1,
      all: 78,
    },
    pendingTriageDrafts: [
      {draftId: "d-triage-98", generation: 1, status: "validated", operationCount: 98, intent: "Разбор 98 терминов"},
    ],
    directions: [{id: "d-it", title: "ИТ-проекты"}, {id: "d-perf", title: "Парфюмерия"}],
    projects: [{id: "p-1", title: "Релиз"}],
    items: [
      {
        id: "prop-adp",
        proposalId: "prop-adp",
        action: "save_term",
        status: "proposed",
        lifecycleStatus: "proposed",
        term: "ADP",
        aliases: ["адп"],
        definition: "",
        question: "Q-TRM-001: Дубль ADP?",
        sources: ["Notes/M1.md", "Notes/M2.md"],
        sourceCount: 2,
        visibility: "inbox",
        origin: "legacy_migration",
        effectiveOrigin: "legacy_migration",
        lastSeenAt: "2026-10-01T10:00:00Z",
        stale: true,
        activeCollision: {id: "act-adp", term: "ADP", matchKind: "term", scope: "vault", scopeId: null},
        scope: "vault",
        scopeId: null,
      },
      {
        id: "prop-ies",
        proposalId: "prop-ies",
        action: "save_term",
        status: "proposed",
        lifecycleStatus: "proposed",
        term: "Амброксан",
        aliases: ["Ambroxan"],
        definition: "",
        question: "Уточнить дозировку?",
        sources: ["Notes/P1.md", "Notes/P2.md"],
        sourceCount: 2,
        visibility: "inbox",
        origin: "agent_intake",
        effectiveOrigin: "agent_intake",
        lastSeenAt: "2026-12-26T10:00:00Z",
        stale: false,
        activeCollision: null,
        scope: "direction",
        scopeId: "d-perf",
      },
    ],
    total: 2,
    nextOffset: null,
    ...overrides,
  };
}

test("proposalInbox renders split Context/Glossary sections, queue badge, collision & stale badges, filters, pause switch, and bulk archive/defer", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#inbox?view=questions"});
  try {
    const view = doc.createElement("main");
    doc.body.append(view);

    const proposalCalls = [];
    const applyPayloads = [];
    const api = async (ep, body) => {
      if (ep === "glossary/proposals") {
        proposalCalls.push(body);
        return makeSampleProposalsResponse();
      }
      if (ep === "personalization/context/proposals") {
        return {
          enabled: true,
          proposals: true,
          revision: "rev-ctx-1",
          limit: 50,
          maxOpenProposals: 50,
          total: 2,
          items: [
            {
              id: "ctx-p1",
              proposalId: "ctx-p1",
              kind: "context_proposal",
              status: "proposed",
              action: "save_pair",
              title: "Проверка рисков срока",
              target: {kind: "direction", id: "d-it"},
              operations: ["analyze"],
              purpose: "owner",
              match: "always",
            },
            {
              id: "ctx-p2",
              proposalId: "ctx-p2",
              kind: "context_proposal",
              status: "proposed",
              action: "save_pair",
              title: "Формат дневника проб",
              target: {kind: "direction", id: "d-perf"},
              operations: ["ask"],
              purpose: "owner",
              match: "always",
            },
          ],
        };
      }
      if (ep === "glossary/preview") {
        return {
          revision: body.revision,
          action: body.payload.action,
          valid: true,
          count: body.payload.ids?.length || 1,
          items: [{id: "prop-adp", term: "ADP", status: "proposed", scope: "vault", scopeId: null}],
          conflicts: [],
          token: "tok-bulk-1",
        };
      }
      if (ep === "glossary/apply") {
        applyPayloads.push(body.payload);
        return {
          changed: true,
          action: body.payload.action,
          archivedCount: body.payload.ids?.length || 1,
          deferredCount: body.payload.ids?.length || 1,
          opId: "op-bulk-99",
          canUndo: true,
          revision: "rev-gl-2",
        };
      }
      return {};
    };

    await proposalInbox(view, api, "b-inbox");
    await flush();

    // 1. Default fetch requests inbox visibility, and Context section renders BEFORE Glossary section
    assert.equal(proposalCalls[0]?.visibility, "inbox");
    const fullText = view.textContent;
    const ctxHeadingIdx = fullText.indexOf("Ситуативные навыки");
    const glHeadingIdx = fullText.indexOf("Словарь терминов");
    assert.ok(ctxHeadingIdx >= 0 && glHeadingIdx > ctxHeadingIdx, "Context skills section must appear above Glossary section");
    assert.match(fullText, /2\s*\/\s*50/);
    assert.equal(view.querySelectorAll('[data-kind="context_proposal"]').length, 2);
    assert.equal(view.querySelectorAll(".gl-proposal-card").length, 2);

    // 2. Backlog link (76), pending triage draft link (#drafts?draftId=d-triage-98), active collision badge (ADP), stale badge
    const backlogLink = [...view.querySelectorAll("a")].find(a =>
      (a.getAttribute("href") || "").includes("#personalization?section=glossary") &&
      (a.getAttribute("href") || "").includes("visibility=backlog"),
    );
    assert.ok(backlogLink, "Expected link to glossary backlog");
    assert.match(fullText, /76/);
    assert.ok(view.querySelector('a[href="#drafts?draftId=d-triage-98"]'));
    assert.match(fullText, /Уже есть в активном словаре:\s*ADP/);
    assert.ok(
      fullText.includes("Будет заархивировано по TTL") || fullText.includes("Устарело"),
      "Expected TTL stale indicator on expired card",
    );

    // 3. Pause proposals control exists in Inbox header
    const pauseControl = [...view.querySelectorAll("button, input")].find(el =>
      (el.textContent || "").includes("Приостановить") ||
      (el.getAttribute("title") || "").includes("Приостановить") ||
      (el.getAttribute("aria-label") || "").includes("Приостановить") ||
      el.dataset?.glMode === "proposals",
    );
    assert.ok(pauseControl, "Expected pause new proposals control in Inbox section header");

    // 4. Quick filter chips trigger glossary/proposals reload with matching filter criteria
    const chipButtons = [...view.querySelectorAll("button")];
    const collisionsChip = chipButtons.find(b => b.textContent.includes("Дубли активных"));
    assert.ok(collisionsChip, "Expected 'Дубли активных' filter chip");
    collisionsChip.click();
    await flush();
    assert.equal(proposalCalls.at(-1)?.hasActiveCollision, true);

    const singleSourceChip = [...view.querySelectorAll("button")].find(b => b.textContent.includes("1 источник"));
    assert.ok(singleSourceChip, "Expected '1 источник' filter chip");
    singleSourceChip.click();
    await flush();
    assert.ok(
      proposalCalls.at(-1)?.maxSources === 1 || proposalCalls.at(-1)?.visibility === "backlog",
      "Expected 1-source chip to filter single-source/backlog proposals",
    );

    // 5. Bulk selection + bulk archive confirmation -> sends bulk_archive and surfaces #ops?opId=op-bulk-99
    const selectAllBtn = [...view.querySelectorAll("button, input[type='checkbox']")].find(el =>
      (el.textContent || "").includes("Выбрать все") ||
      (el.getAttribute("aria-label") || "").includes("Выбрать все") ||
      el.dataset?.glSelectAll === "1",
    );
    if (selectAllBtn) {
      if (selectAllBtn.tag === "input") {
        selectAllBtn.checked = true;
        selectAllBtn.dispatch("change");
      } else {
        selectAllBtn.click();
      }
    } else {
      for (const cb of view.querySelectorAll('.gl-proposal-card input[type="checkbox"]')) {
        cb.checked = true;
        cb.dispatch("change");
      }
    }
    await flush();

    const bulkArchiveBtn = [...view.querySelectorAll("button")].find(b =>
      b.textContent.includes("Отклонить / в архив") || b.dataset?.glBulk === "bulk_archive",
    );
    assert.ok(bulkArchiveBtn, "Expected bulk archive action button");
    bulkArchiveBtn.click();
    await flush();

    // Confirm inside dialog if confirmation modal opened
    const dialog = doc.body.querySelector("dialog[open]") || doc.body.querySelector("dialog");
    if (dialog) {
      const previewBtn = dialog.querySelector("[data-gl-preview]") || [...dialog.querySelectorAll("button")].find(b => b.textContent.includes("Проверить"));
      if (previewBtn) {
        await previewBtn.click();
        await flush();
      }
      const confirmBtn =
        dialog.querySelector("[data-gl-apply]") ||
        dialog.querySelector('button[type="submit"]') ||
        [...dialog.querySelectorAll("button")].find(b => b.textContent.includes("Отклонить") || b.textContent.includes("Применить") || b.textContent.includes("Архивировать"));
      assert.ok(confirmBtn, "Expected confirmation button in bulk archive dialog");
      await confirmBtn.click();
      await flush();
    }

    assert.ok(
      applyPayloads.some(p => p.action === "bulk_archive" && Array.isArray(p.ids) && p.ids.length >= 1),
      `Expected bulk_archive apply call, got ${JSON.stringify(applyPayloads)}`,
    );
  } finally {
    cleanup();
  }
});

test("#personalization Glossary settings UI and ?visibility=backlog support configure preview->apply", async () => {
  const {doc, cleanup} = installDOM({
    initialHref: "http://127.0.0.1:8765/#personalization?section=glossary&status=proposed&visibility=backlog",
  });
  try {
    const host = doc.createElement("main");
    doc.body.append(host);
    const viewCalls = [];
    const applied = [];

    const api = async (ep, body) => {
      if (ep === "planning-vault") return {name: "PerfVault", root: "/tmp/PerfVault", binding: "b-gl"};
      if (ep === "glossary/view") {
        viewCalls.push(body);
        return makeSampleProposalsResponse({
          counts: {active: 10, proposed: 98, archived: 4},
          legacyP5Count: 0,
          issues: [],
        });
      }
      if (ep === "glossary/preview") {
        return {revision: body.revision, action: body.payload.action, valid: true, conflicts: [], token: "tok-cfg"};
      }
      if (ep === "glossary/apply") {
        applied.push(body.payload);
        return {changed: true, revision: "rev-gl-next", settings: body.payload};
      }
      return {};
    };

    await personalizationPage(
      host,
      new URLSearchParams("section=glossary&status=proposed&visibility=backlog"),
      api,
    );
    await flush();

    assert.equal(viewCalls[0]?.status, "proposed");
    assert.equal(viewCalls[0]?.visibility, "backlog");

    // 1. Submit updated queue thresholds (inboxMinSources=3, proposedTtlDays=30) via settings form -> configure modal
    const minSrcInput = host.querySelector('input[name="inboxMinSources"]');
    const ttlInput = host.querySelector('input[name="proposedTtlDays"]');
    const agentRejSwitch = host.querySelector('[data-gl-mode="allowAgentRejectProposed"]');
    assert.ok(minSrcInput && ttlInput && agentRejSwitch, "Expected inboxMinSources, proposedTtlDays, and allowAgentRejectProposed controls");

    minSrcInput.value = "3";
    minSrcInput.dispatch("input");
    ttlInput.value = "30";
    ttlInput.dispatch("input");
    const settingsForm = host.querySelector("form.gl-settings-form");
    assert.ok(settingsForm, "Expected glossary settings form");
    await settingsForm.trigger("submit");
    await flush();

    let cfgDialog = doc.body.querySelector("dialog[open]") || doc.body.querySelector("dialog");
    assert.ok(cfgDialog, "Expected configure confirmation dialog for queue thresholds");
    let cfgApplyBtn = cfgDialog.querySelector('[data-gl-apply="configure"]') || cfgDialog.querySelector("[data-gl-apply]");
    assert.ok(cfgApplyBtn, "Expected apply button in configure dialog");
    await cfgApplyBtn.click();
    await flush();

    // 2. Toggle allowAgentRejectProposed switch -> confirm in configure dialog
    agentRejSwitch.click();
    await flush();
    cfgDialog = doc.body.querySelector("dialog[open]") || doc.body.querySelector("dialog");
    cfgApplyBtn = cfgDialog?.querySelector('[data-gl-apply="configure"]') || cfgDialog?.querySelector("[data-gl-apply]");
    assert.ok(cfgApplyBtn, "Expected apply button for allowAgentRejectProposed toggle");
    await cfgApplyBtn.click();
    await flush();

    assert.ok(
      applied.some(p => p.action === "configure" && Number(p.inboxMinSources) === 3 && Number(p.proposedTtlDays) === 30),
      `Expected configure payload for thresholds, got ${JSON.stringify(applied)}`,
    );
    assert.ok(
      applied.some(p => p.action === "configure" && Boolean(p.allowAgentRejectProposed) === true),
      `Expected configure payload for allowAgentRejectProposed=true, got ${JSON.stringify(applied)}`,
    );
  } finally {
    cleanup();
  }
});

test("#drafts renders 4 collapsible glossary-triage groups, scopeWidened & stale guards, inline edits, and selective commit", async () => {
  assert.equal(draftKindLabel({kind: "glossary_triage"}), "Разбор словаря");
  for (const cmd of ["glossary.auto_archive", "glossary.bulk_archive", "glossary.bulk_defer", "glossary.reject_proposed"]) {
    const label = opCommandLabel({command: cmd});
    assert.notEqual(label, cmd, `Expected localized opCommandLabel for ${cmd}`);
  }

  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#drafts?draftId=d-gl-1"});
  try {
    const view = doc.createElement("main");
    doc.body.append(view);
    const commitCalls = [];

    const triagePayload = {
      totalOperations: 6,
      validCount: 5,
      staleCount: 1,
      byAction: {approve: 3, merge_alias: 1, defer: 1, reject: 1},
      directions: [{id: "d-perf", title: "Парфюмерия"}],
      projects: [],
      groups: {
        approve: [
          {
            proposedId: "p-app-1",
            proposedRevision: "r1",
            action: "approve",
            term: "Амброксан",
            aliases: ["Ambroxan"],
            definition: "Синтетический амбровый компонент.",
            outputForm: "Ambroxan",
            scope: "direction",
            scopeId: "d-perf",
            sources: ["Notes/P1.md", "Notes/P2.md"],
            rationale: "Встречается в 2 формулах.",
            scopeWidened: false,
            defaultSelected: true,
            rowStatus: "valid",
            conflicts: [],
          },
          {
            proposedId: "p-app-wide",
            proposedRevision: "r2",
            action: "approve",
            term: "ШирокийТермин",
            aliases: [],
            definition: "Расширено до vault.",
            outputForm: null,
            scope: "vault",
            scopeId: null,
            currentScope: "project",
            sources: ["Notes/P1.md"],
            rationale: "Расширение области.",
            scopeWidened: true,
            defaultSelected: false,
            rowStatus: "valid",
            conflicts: [],
          },
          {
            proposedId: "p-app-stale",
            proposedRevision: "r3",
            action: "approve",
            term: "УстаревшаяСтрока",
            aliases: [],
            definition: "Изменено извне.",
            outputForm: null,
            scope: "vault",
            scopeId: null,
            sources: [],
            rationale: "Конфликт ревизии.",
            scopeWidened: false,
            defaultSelected: false,
            rowStatus: "stale_revision",
            conflicts: [{code: "stale_revision", message: "Запись изменилась"}],
          },
        ],
        merge_alias: [
          {
            proposedId: "p-mrg-1",
            proposedRevision: "r4",
            action: "merge_alias",
            term: "ВМС",
            targetActiveId: "act-wms",
            targetActiveTerm: "WMS",
            targetActiveDefinition: "Warehouse Management System.",
            targetActiveAliases: [],
            aliasesToAdd: ["ВМС", "BMS"],
            sourcesToAdd: ["Notes/M1.md"],
            rationale: "Алиас к WMS.",
            defaultSelected: true,
            rowStatus: "valid",
            conflicts: [],
          },
        ],
        defer: [
          {
            proposedId: "p-def-1",
            proposedRevision: "r5",
            action: "defer",
            term: "ОтложенныйТермин",
            sourceCount: 1,
            rationale: "Подождём второго упоминания.",
            defaultSelected: true,
            rowStatus: "valid",
            conflicts: [],
          },
        ],
        reject: [
          {
            proposedId: "p-rej-1",
            proposedRevision: "r6",
            action: "reject",
            term: "ADP",
            reasonCode: "duplicate_active",
            duplicateOfActiveId: "act-adp",
            duplicateOfActiveTerm: "ADP",
            rationale: "Точный дубль активного ADP.",
            defaultSelected: true,
            rowStatus: "valid",
            conflicts: [],
          },
        ],
      },
    };

    const api = async (path, body) => {
      if (path.startsWith("drafts?")) {
        return {
          items: [{
            draftId: "d-gl-1", kind: "glossary_triage", status: "validated", generation: 1,
            intent: "Разбор словаря", approvalMode: "owner_review", updatedAt: "2026-12-28T10:00:00Z",
          }],
          total: 1, limit: 20, offset: 0, truncated: false,
        };
      }
      if (path.startsWith("drafts/diff?")) {
        return {
          draftId: "d-gl-1",
          kind: "glossary_triage",
          generation: 1,
          status: "validated",
          approvalMode: "owner_review",
          ownerReviewRequired: true,
          reviewRevision: "rev-triage-1",
          entries: [],
          total: 0,
          diff: {suppressed: false, text: "", offset: 0, nextOffset: 0, limit: 16384, total: 0, truncated: false},
          conflicts: [],
          warnings: [],
          reviewItems: [],
          glossaryTriage: triagePayload,
        };
      }
      if (path === "drafts/commit") {
        commitCalls.push(body);
        return {committed: true, status: "committed", opId: "op-triage-77", appliedCount: body.selectedIds?.length || 0};
      }
      return {};
    };

    await showDraftsPanel(view, new URLSearchParams({draftId: "d-gl-1"}), {go: () => {}, pin: () => {}, api});
    await flush();

    // 1. Verify 4 collapsible <details> groups: approve & merge_alias open by default; defer & reject collapsed by default
    const detailsEls = [...view.querySelectorAll("details")];
    assert.ok(detailsEls.length >= 4, `Expected 4 <details> groups, found ${detailsEls.length}`);
    assert.equal(detailsEls[0].open, true);
    assert.equal(detailsEls[1].open, true);
    assert.equal(detailsEls[2].open, false);
    assert.equal(detailsEls[3].open, false);

    // 2. Verify row checkboxes: p-app-1 checked, p-app-wide unchecked (scopeWidened), p-app-stale disabled (stale_revision)
    const findRowCheckbox = id =>
      view.querySelector(`input[type="checkbox"][data-triage-select="${id}"]`) ||
      view.querySelector(`input[type="checkbox"][data-proposed-id="${id}"]`) ||
      view.querySelector(`[data-triage-row="${id}"] input[type="checkbox"]`);

    const cbApp1 = findRowCheckbox("p-app-1");
    const cbWide = findRowCheckbox("p-app-wide");
    const cbStale = findRowCheckbox("p-app-stale");
    const cbRej1 = findRowCheckbox("p-rej-1");
    assert.ok(cbApp1 && cbWide && cbStale && cbRej1, "Expected row selection checkboxes by proposedId");
    assert.equal(cbApp1.checked, true);
    assert.equal(cbWide.checked, false);
    assert.equal(cbStale.disabled, true);

    // 3. Edit definition & outputForm inline on p-app-1, and uncheck p-rej-1
    const defField =
      view.querySelector('[data-triage-field="definition"][data-triage-id="p-app-1"]') ||
      view.querySelector('[data-triage-row="p-app-1"] textarea[name="definition"]');
    const outField =
      view.querySelector('[data-triage-field="outputForm"][data-triage-id="p-app-1"]') ||
      view.querySelector('[data-triage-row="p-app-1"] input[name="outputForm"]');
    assert.ok(defField, "Expected inline editable definition input on approve row");
    defField.value = "Уточнённое владельцем определение амброксана.";
    defField.dispatch("input");
    defField.dispatch("change");
    if (outField) {
      outField.value = "Ambroxan Pure";
      outField.dispatch("input");
      outField.dispatch("change");
    }

    cbRej1.checked = false;
    cbRej1.dispatch("change");
    await flush();

    // 4. Selective commit button sends selectedIds (p-app-1, p-mrg-1, p-def-1) + inline overrides and links #ops?opId=op-triage-77
    const selectiveBtn = [...view.querySelectorAll("button")].find(b =>
      b.textContent.includes("Применить выбранные") || b.dataset?.action === "selective-commit",
    );
    assert.ok(selectiveBtn, "Expected 'Применить выбранные' button");
    assert.match(selectiveBtn.textContent, /3/);
    selectiveBtn.click();
    await flush();

    assert.equal(commitCalls.length, 1);
    assert.deepEqual(new Set(commitCalls[0].selectedIds), new Set(["p-app-1", "p-mrg-1", "p-def-1"]));
    assert.equal(
      commitCalls[0].overrides?.["p-app-1"]?.definition,
      "Уточнённое владельцем определение амброксана.",
    );
    assert.ok(
      view.querySelector('a[href="#ops?opId=op-triage-77"]') || view.textContent.includes("op-triage-77"),
      "Expected operation journal link after selective commit",
    );
  } finally {
    cleanup();
  }
});

test("overview-attention surfaces separate personalization signals without inflating inboxQuestions and provides EN translations", async () => {
  const cleanSync = {
    version: 1, complete: true, anomalies: 0, conflicts: 0, damaged: 0, orphans: 0, drift: 0, uncertain: 0, incompleteFields: [],
  };
  const base = {
    inboxNew: 0,
    inboxQuestions: 0,
    ganttFeedback: 0,
    upcoming: [],
    lastCheck: {snapshot: "s1", status: "ok", scope: "vault", issuesTotal: 0, sync: cleanSync},
    snapshotReadError: null,
    pendingDrafts: {count: 0, conflicts: 0, draftReadError: null, items: []},
  };

  // 1. Quiet backlog alone (contextProposals=0, glossaryInbox=0, glossaryBacklog=76) does not trigger false warn signal
  const quietBacklogModel = buildAttentionModel({
    ...base,
    personalization: {
      contextProposals: 0,
      contextProposalLimit: 50,
      glossaryInbox: 0,
      glossaryBacklog: 76,
      glossaryStale: 0,
      pendingGlossaryTriageDrafts: 0,
      lastAutoArchive: {opId: null, count: 0, at: null},
      lastAgentReject: {opId: null, count: 0, at: null},
    },
  });
  assert.equal(quietBacklogModel.signals.some(s => s.kind === "questions"), false);
  assert.equal(quietBacklogModel.calm, true);

  // 2. Active contextProposals (11) & glossaryInbox (22) emit separate signals while inboxQuestions remains 0
  const activePayload = {
    ...base,
    personalization: {
      contextProposals: 11,
      contextProposalLimit: 50,
      glossaryInbox: 22,
      glossaryBacklog: 76,
      glossaryStale: 3,
      pendingGlossaryTriageDrafts: 1,
      lastAutoArchive: {opId: "op-auto-45", count: 5, at: "2026-12-28T08:00:00Z"},
      lastAgentReject: {opId: "op-rej-12", count: 12, at: "2026-12-28T09:00:00Z"},
    },
  };
  const activeModel = buildAttentionModel(activePayload);
  assert.equal(activeModel.calm, false);
  assert.equal(activeModel.signals.some(s => s.kind === "questions"), false);
  assert.ok(activeModel.signals.some(s => s.count === 11));
  assert.ok(activeModel.signals.some(s => s.count === 22));

  const ui = makeUI({});
  const panel = renderOverviewAttention(ui, async url => (url === "overview/attention" ? activePayload : {items: []}));
  await flush();
  assert.ok(panel.textContent.includes("11"));
  assert.ok(panel.textContent.includes("22"));
  assert.ok(
    panel.querySelector('a[href="#ops?opId=op-auto-45"]') || panel.querySelector('a[href="#ops?opId=op-rej-12"]'),
    "Expected quick audit/undo link to #ops?opId=... for recent auto-archive or agent-reject",
  );

  // 3. EN localization check: core new UI keys exist in enMessages without Cyrillic characters
  for (const key of [
    "Разбор словаря",
    "Ситуативные навыки (правила поведения)",
    "Словарь терминов (на уточнении)",
    "Дубли активных",
  ]) {
    assert.ok(typeof enMessages[key] === "string" && enMessages[key].length > 0, `Missing EN translation for: ${key}`);
    assert.doesNotMatch(enMessages[key], /[а-яё]/i, `Cyrillic found in EN translation for: ${key}`);
  }
});
