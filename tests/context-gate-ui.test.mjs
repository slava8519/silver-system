import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {createInterface} from "node:readline";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {enMessages} from "../second_brain/web/shared/i18n.js";
import {personalizationPage, proposalInbox} from "../second_brain/web/personalization/panel.js";
import {draftKindLabel, showDraftsPanel} from "../second_brain/web/overview/drafts-panel.js";
import {opCommandLabel, showOpsPanel} from "../second_brain/web/overview/ops-panel.js";
import {buildAttentionModel, renderOverviewAttention} from "../second_brain/web/overview/overview-attention.js";

const flush = (ms = 20) => new Promise(resolve => setTimeout(resolve, ms));

function sampleGateReport(overrides = {}) {
  return {
    gateVersion: "v1",
    executor: "client_subagents",
    bodyHash: "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
    iterations: 1,
    securityVerdict: "pass",
    clarityScore: 91,
    conflictStatus: "none",
    triggerF1: 0.94,
    triggerUnclearRate: 0.0,
    abEval: {
      scenariosRun: 2,
      baselinePassRate: 0.5,
      candidatePassRate: 1.0,
      netLift: 0.5,
      regressions: 0,
      tokenOverheadPct: 6,
    },
    metrics: {bodyTokens: 145, maxTokens: 500, atomicRules: 3, maxRules: 7},
    summaryBullets: [
      "Разделяет договорённый срок, прогноз и факт завершения",
      "Запрещает статус «в срок» без замера свежее 14 дней",
    ],
    verdict: "pass",
    ...overrides,
  };
}

test("proposalInbox renders 4-line GateReport card, v1 fallback, Before/After diff & collapsed spoiler, >=80% queue badge, migration banner, and bulk forget", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#inbox?view=questions"});
  try {
    const view = doc.createElement("main");
    doc.body.append(view);
    const appliedPayloads = [];

    const api = async (ep, body) => {
      if (ep === "glossary/proposals") {
        return {
          dataOnly: true, enabled: true, proposals: true, revision: "rev-gl-1",
          settings: {inboxMinSources: 2, proposedTtlDays: 45, autoArchiveExpired: true, allowAgentRejectProposed: false},
          proposalCounts: {inbox: 0, backlog: 0, stale: 0, collisions: 0, legacyMigration: 0, all: 0},
          pendingTriageDrafts: [], directions: [{id: "d-it", title: "ИТ-проекты"}], projects: [{id: "p-1", title: "Релиз"}],
          items: [], total: 0, nextOffset: null,
        };
      }
      if (ep === "personalization/context/proposals") {
        return {
          enabled: true,
          proposals: true,
          allowInteractiveSkills: false,
          proposalLimit: 20,
          openCount: 17,
          revision: "rev-ctx-1",
          pendingMigrationDrafts: [
            {draftId: "d-mig-21", status: "validated", generation: 1, summary: "Миграция 21 записи в v2"},
          ],
          items: [
            {
              id: "ctx-v2-1",
              kind: "context_proposal",
              status: "proposed",
              action: "save_skill",
              title: "Проверка рисков срыва срока",
              target: {kind: "vault"},
              origin: "agent_proposal",
              createdAt: "2026-12-30T10:00:00Z",
              specVersion: "skill-spec/v2",
              escalationReasons: ["scope_vault", "session_tainted"],
              gateReport: sampleGateReport(),
              beforeCondition: "Оценка сроков",
              afterCondition: "Оцениваем реалистичность сроков или риски срыва",
              afterWhenNot: "Просто спрашивают дату срока без оценки риска",
              beforeBody: "Старый длинный текст методики.",
              afterBody: "### Правила\n1. ОБЯЗАТЕЛЬНО разделять due, forecast и completed.",
            },
            {
              id: "ctx-v1-legacy",
              kind: "context_proposal",
              status: "proposed",
              action: "save_pair",
              title: "Старое предложение без гейта",
              target: {kind: "project", id: "p-1"},
              origin: "agent_proposal",
              createdAt: "2026-12-25T09:00:00Z",
              specVersion: "skill-spec/v1",
              escalationReasons: [],
              gateReport: null,
              snippet: "Краткий фрагмент v1.",
            },
          ],
        };
      }
      if (ep === "personalization/context/preview") {
        return {
          status: "preview", action: body.payload.action, revision: body.revision,
          forgottenCount: body.payload.ids?.length || 0, items: [{id: "ctx-v2-1", title: "Проверка рисков срыва срока"}],
          warnings: [], token: "tok-ctx-bulk",
        };
      }
      if (ep === "personalization/context/apply") {
        appliedPayloads.push(body.payload);
        return {
          changed: true, forgottenCount: body.payload.ids?.length || 0,
          opId: "op-ctx-forget-1", canUndo: true, revision: "rev-ctx-2",
        };
      }
      return {};
    };

    await proposalInbox(view, api, "b-stage4");
    await flush();

    // 1. Queue capacity badge (17 / 20 -> >=80% warning) & pending migration draft banner
    const queueBadge = view.querySelector("[data-ctx-queue-badge]");
    assert.ok(queueBadge, "Expected context queue capacity badge");
    assert.match(queueBadge.textContent, /17\s*\/\s*20/);
    assert.equal(queueBadge.dataset.queueWarn, "1");
    assert.ok(view.querySelector('a[href="#drafts?draftId=d-mig-21"]'), "Expected link to pending skill-migration draft");

    // 2. 4-line GateReport card structure, escalation badges, Before/After diff, collapsed body spoiler, and v1 fallback
    const cards = [...view.querySelectorAll(".ctx-proposal-card")];
    assert.equal(cards.length, 2);
    const v2Card = cards[0];
    for (const ln of ["1", "2", "3", "4"]) {
      assert.ok(v2Card.querySelector(`[data-prop-line="${ln}"]`), `Expected line ${ln} on 4-line proposal card`);
    }
    assert.ok(v2Card.textContent.includes("Область vault"));
    assert.ok(v2Card.textContent.includes("Сессия после чтения недоверенных данных"));
    assert.ok(v2Card.textContent.includes("Токены (145/500)"));
    assert.ok(v2Card.textContent.includes("Правил (3/7)"));
    assert.ok(v2Card.textContent.includes("Clarity (91/100)"));
    assert.ok(v2Card.textContent.includes("Trigger F1 (0.94)"));
    assert.ok(v2Card.textContent.includes("A/B Net Lift (+50%)"));
    assert.ok(v2Card.textContent.includes("Security: PASS"));
    assert.ok(v2Card.textContent.includes("Оценка сроков → Оцениваем реалистичность сроков или риски срыва"));
    assert.ok(v2Card.textContent.includes("Просто спрашивают дату срока без оценки риска"));

    const spoiler = v2Card.querySelector("details[data-ctx-body-spoiler]");
    assert.ok(spoiler, "Expected collapsible body spoiler");
    assert.equal(spoiler.open, false, "Full skill prose must be collapsed by default");
    assert.ok(spoiler.textContent.includes("Было") && spoiler.textContent.includes("Стало"));
    assert.ok(cards[1].querySelector("[data-gate-legacy]"), "Expected graceful v1 fallback chip when gateReport is absent");

    // 3. Select all + bulk «Забыть выбранные (2)» -> confirmation modal preview -> apply -> #ops?opId=... link
    const selectAll = view.querySelector('input[data-ctx-select-all="1"]');
    assert.ok(selectAll, "Expected select-all checkbox in context proposals bar");
    selectAll.checked = true;
    selectAll.dispatch("change");
    await flush();

    const bulkBtn = view.querySelector('[data-ctx-bulk-action="bulk_forget_proposals"]');
    assert.ok(bulkBtn && bulkBtn.textContent.includes("2"), "Expected 'Забыть выбранные (2)' button");
    bulkBtn.click();
    await flush(30);

    const dialog = doc.body.querySelector("dialog[open]") || doc.body.querySelector("dialog");
    assert.ok(dialog, "Expected confirmation dialog for bulk_forget_proposals");
    const applyBtn = dialog.querySelector('[data-context-apply="bulk_forget_proposals"]');
    assert.ok(applyBtn, "Expected apply button in bulk forget modal");
    applyBtn.click();
    await flush(30);

    assert.equal(appliedPayloads.length, 1);
    assert.deepEqual(appliedPayloads[0], {action: "bulk_forget_proposals", ids: ["ctx-v2-1", "ctx-v1-legacy"]});
    assert.ok(view.querySelector('a[href="#ops?opId=op-ctx-forget-1"]'), "Expected undo link to #ops after bulk forget");
  } finally {
    cleanup();
  }
});

test("#personalization supports allowInteractiveSkills opt-in switch, deadSkills 60d filter, chat_gate_verified badge, and v2 whenNot editor", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#personalization?section=context"});
  try {
    const host = doc.createElement("main");
    doc.body.append(host);
    const applied = [];

    const api = async (ep, body) => {
      if (ep === "planning-vault") return {name: "Stage4Vault", root: "/tmp/Stage4Vault", binding: "b-ctx"};
      if (ep === "personalization/context/view") {
        return {
          enabled: true,
          proposals: true,
          allowInteractiveSkills: false,
          proposalLimit: 20,
          legacySpecCount: 1,
          deadSkills: [{id: "sk-dead", title: "Забытый регламент", daysSinceLastUse: 72}],
          revision: "rev-view-1",
          issues: [],
          counts: {},
          total: 2,
          offset: 0,
          limit: 20,
          nextOffset: null,
          items: [
            {
              id: "sk-v2-chat",
              kind: "context_skill",
              status: "active",
              version: 1,
              origin: "agent_proposal",
              approvedVia: "chat_gate_verified",
              specVersion: "skill-spec/v2",
              title: "Авто-навык из чата",
              bodyTokens: 145,
              bindingCount: 1,
              isDead: false,
            },
            {
              id: "sk-dead",
              kind: "context_skill",
              status: "active",
              version: 1,
              origin: "owner_entry",
              approvedVia: "owner_web",
              specVersion: "skill-spec/v1",
              title: "Забытый регламент",
              bodyTokens: 280,
              bindingCount: 1,
              isDead: true,
            },
          ],
        };
      }
      if (ep === "personalization/context/preview") {
        return {status: "preview", action: body.payload.action, revision: body.revision, warnings: [], token: "tok-cfg-1"};
      }
      if (ep === "personalization/context/apply") {
        applied.push(body.payload);
        return {changed: true, revision: "rev-view-2", ...body.payload};
      }
      return {};
    };

    await personalizationPage(host, new URLSearchParams("section=context"), api);
    await flush();

    assert.ok(host.querySelector('[data-audit-badge="chat_gate_verified"]'), "Expected 'из чата · проверено гейтом' badge on skill card");
    assert.ok(host.querySelector('[data-spec-version="skill-spec/v2"]'));
    assert.ok(host.querySelector('[data-ctx-dead-banner="1"]'));
    assert.ok(host.querySelector('[data-ctx-legacy-count="1"]'));

    // 1. Toggle allowInteractiveSkills switch -> confirm in configure modal
    const optInSwitch = host.querySelector('[data-ctx-mode="allowInteractiveSkills"]');
    assert.ok(optInSwitch, "Expected allowInteractiveSkills toggle in #personalization");
    optInSwitch.click();
    await flush(30);
    const cfgDialog = doc.body.querySelector("dialog[open]") || doc.body.querySelector("dialog");
    assert.ok(cfgDialog, "Expected configure dialog for allowInteractiveSkills");
    cfgDialog.querySelector('[data-context-apply="configure"]').click();
    await flush(30);
    assert.ok(applied.some(p => p.action === "configure" && p.allowInteractiveSkills === true));

    // 2. Open "Привязать к карточке" / "Создать навык" editor and verify v2 default + whenNot input (maxLength=180)
    const createBtn = [...host.querySelectorAll("button")].find(b => b.textContent.includes("Создать навык"));
    createBtn.click();
    await flush(20);
    let editorDlg = doc.body.querySelector("dialog[open]") || doc.body.querySelector("dialog");
    const specSel = editorDlg.querySelector('select[name="specVersion"]');
    assert.equal(specSel?.value, "skill-spec/v2");
    [...editorDlg.querySelectorAll("button")].find(b => b.textContent.includes("Отменить")).click();
    await flush(20);

    const bindBtn = [...host.querySelectorAll("button")].find(b => b.textContent.includes("Привязать к карточке"));
    bindBtn.click();
    await flush(20);
    editorDlg = doc.body.querySelector("dialog[open]") || doc.body.querySelector("dialog");
    const whenNotInput = editorDlg.querySelector('input[name="whenNot"]');
    assert.ok(whenNotInput, "Expected whenNot input in binding editor");
    assert.equal(Number(whenNotInput.maxLength), 180);
  } finally {
    cleanup();
  }
});

test("#ops, #overview, and #drafts skill_migration render audit badges, GateReport cards, attention chips/undo, and selective commit", async () => {
  assert.equal(draftKindLabel({kind: "skill_migration"}), "Миграция навыков (v2)");
  assert.equal(opCommandLabel({command: "context.interactive_apply"}), "Применение навыка из чата");
  assert.equal(opCommandLabel({command: "context.bulk_forget"}), "Массовое удаление предложений навыков");

  // 1. #overview attention chips & 1-click undo link for lastInteractiveSkillOp
  const attPayload = {
    inboxNew: 0, inboxQuestions: 0, ganttFeedback: 0, upcoming: [],
    lastCheck: {snapshot: "s1", status: "ok", scope: "vault", issuesTotal: 0, sync: {version: 1, complete: true}},
    snapshotReadError: null, pendingDrafts: {count: 1, conflicts: 0, draftReadError: null, items: []},
    personalization: {
      contextProposals: 2, contextProposalLimit: 20,
      contextLegacySpecCount: 10, contextDeadSkillsCount: 3, pendingSkillMigrationDrafts: 1,
      lastInteractiveSkillOp: {opId: "op-chat-7", skillId: "sk-1", skillTitle: "Проверка сроков", auditBadge: "chat_gate_verified", count: 1},
      glossaryInbox: 0, glossaryBacklog: 0, glossaryStale: 0, pendingGlossaryTriageDrafts: 0,
      lastAutoArchive: {opId: null, count: 0, at: null}, lastAgentReject: {opId: null, count: 0, at: null},
    },
  };
  const attModel = buildAttentionModel(attPayload);
  assert.equal(attModel.calm, false);
  const attPanel = renderOverviewAttention(makeUI({}), async url => (url === "overview/attention" ? attPayload : {items: []}));
  await flush();
  assert.ok(attPanel.querySelector('[data-pers-chip="legacy_skills"]'));
  assert.ok(attPanel.querySelector('[data-pers-chip="dead_skills"]'));
  assert.ok(attPanel.querySelector('[data-pers-chip="skill_migration_drafts"]'));
  assert.ok(attPanel.querySelector('[data-pers-undo="interactive_skill"] a[href="#ops?opId=op-chat-7"]'));

  // 2. #ops renders 'из чата · проверено гейтом' badge + structured GateReport card + 1-click undo
  const domOps = installDOM({initialHref: "http://127.0.0.1:8765/#ops?opId=op-chat-7"});
  try {
    const view = domOps.doc.createElement("main");
    domOps.doc.body.append(view);
    const undoCalls = [];
    const opRecord = {
      opId: "op-chat-7", seq: 7, status: "COMMITTED", command: "context.interactive_apply",
      targetKind: "context_skill", targetId: "sk-1", interface: "cli",
      createdAt: "2026-12-30T10:00:00Z", committedAt: "2026-12-30T10:00:01Z",
      summary: {
        auditBadge: "chat_gate_verified", skillId: "sk-1", skillTitle: "Проверка сроков",
        entryCount: 3, gateReport: sampleGateReport(),
      },
      entries: [{action: "create", relPath: "Settings/Workflows/Context/Skills/sk-1.md"}],
    };
    const opsApi = async (path, body) => {
      if (path.startsWith("ops?")) return {items: [opRecord], total: 1, truncated: false};
      if (path === "ops/recover") return {needsRecovery: false, prepared: [], unresolvedIncompleteCount: 0, foreignReceipts: []};
      if (path.startsWith("ops/show?")) return {operation: opRecord, diff: {suppressed: false, text: "+### Правила", truncated: false}};
      if (path === "ops/undo") {
        undoCalls.push(body);
        if (body.applyRevision) return {undone: true, opId: "op-undo-8"};
        return {canUndo: true, previewRevision: "prev-undo-7", entryCount: 3};
      }
      return {};
    };
    await showOpsPanel(view, new URLSearchParams({opId: "op-chat-7"}), {api: opsApi, go: () => {}, pin: () => {}});
    await flush();
    assert.ok(view.querySelectorAll('[data-audit-badge="chat_gate_verified"]').length >= 2, "Expected audit badge in list & detail");
    const gateCard = view.querySelector('[data-gate-report-card="1"]');
    assert.ok(gateCard, "Expected structured GateReport card in #ops detail");
    assert.ok(gateCard.textContent.includes("bodyHash:"));
    const undoBtn = [...view.querySelectorAll("button")].find(b => b.textContent.includes("Отменить операцию"));
    assert.ok(undoBtn, "Expected undo button in #ops detail");
    undoBtn.click();
    await flush();
    assert.ok(undoCalls.some(c => c.opId === "op-chat-7" && c.applyRevision === "prev-undo-7"));
  } finally {
    domOps.cleanup();
  }

  // 3. #drafts skill_migration renders token savings summary, grouped tables, split replacements, stale guard, and selective commit
  const domDrafts = installDOM({initialHref: "http://127.0.0.1:8765/#drafts?draftId=d-mig-1"});
  try {
    const view = domDrafts.doc.createElement("main");
    domDrafts.doc.body.append(view);
    const commitBodies = [];
    const migPayload = {
      summary: {
        totalOps: 4, byAction: {migrate_skill: 1, split_skill: 1, migrate_proposal: 1, disable_redundant: 1},
        totalBeforeTokens: 1200, totalAfterTokens: 390, tokenSavedPct: 68, zeroNetLiftCount: 1, conflictCount: 1,
      },
      items: [
        {
          opKey: "skill:s1", action: "migrate_skill", title: "Релиз v2", targetLabel: "project: Релиз",
          beforeTokens: 420, afterTokens: 145, beforeBody: "Старое", afterBody: "### Правила\n1. ОБЯЗАТЕЛЬНО ...",
          when: "Оценка релиза", whenNot: "Справка", gateReport: sampleGateReport(),
          rationale: "Сжат до 145 токенов", warnings: [], stale: false, defaultSelected: true, replacements: null,
        },
        {
          opKey: "split:s2", action: "split_skill", title: "Монолит ИТ", targetLabel: "direction: ИТ",
          beforeTokens: 580, afterTokens: 245, beforeBody: "Монолит", afterBody: "",
          rationale: "Разбит на 2 модуля", warnings: [], stale: false, defaultSelected: true,
          replacements: [
            {title: "Модуль А", body: "### Правила\n1. ОБЯЗАТЕЛЬНО А.", bodyTokens: 120, when: "А", whenNot: "Не А", gateReport: sampleGateReport()},
            {title: "Модуль Б", body: "### Правила\n1. ОБЯЗАТЕЛЬНО Б.", bodyTokens: 125, when: "Б", whenNot: "Не Б", gateReport: sampleGateReport()},
          ],
        },
        {
          opKey: "disable:s3", action: "disable_redundant", title: "Избыточный совет", targetLabel: "vault",
          beforeTokens: 110, afterTokens: 0, beforeBody: "Пиши ясно", afterBody: "",
          rationale: "Net Lift = 0%", warnings: [], stale: false, defaultSelected: true, replacements: null,
        },
        {
          opKey: "proposal:p4", action: "migrate_proposal", title: "Устаревшая строка", targetLabel: "vault",
          beforeTokens: 90, afterTokens: 90, beforeBody: "Старое", afterBody: "Новое",
          rationale: "Конфликт ревизии", warnings: [], stale: true, defaultSelected: false, replacements: null,
        },
      ],
    };
    const draftsApi = async (path, body) => {
      if (path.startsWith("drafts?")) {
        return {items: [{draftId: "d-mig-1", kind: "skill_migration", status: "validated", generation: 1, approvalMode: "owner_review"}], total: 1};
      }
      if (path.startsWith("drafts/diff?")) {
        return {
          draftId: "d-mig-1", kind: "skill_migration", generation: 1, status: "validated",
          approvalMode: "owner_review", ownerReviewRequired: true, reviewRevision: "rev-mig-1",
          entries: [], total: 0, diff: {suppressed: false, text: "", truncated: false},
          conflicts: [], warnings: [], reviewItems: [], skillMigration: migPayload,
        };
      }
      if (path === "drafts/commit") {
        commitBodies.push(body);
        return {committed: true, status: "committed", opId: "op-mig-55", appliedCount: body.selectedIds?.length || 0};
      }
      return {};
    };
    await showDraftsPanel(view, new URLSearchParams({draftId: "d-mig-1"}), {go: () => {}, pin: () => {}, api: draftsApi});
    await flush();

    assert.ok(view.querySelector('[data-mig-token-savings="68"]'), "Expected 68% token savings pill");
    assert.ok(view.querySelector('[data-mig-zero-net-lift="1"]'));
    assert.equal(view.querySelector('input[data-mig-select="proposal:p4"]').disabled, true);

    // Uncheck disable:s3 -> selective commit applies 2 of 4 rows
    const cbDisable = view.querySelector('input[data-mig-select="disable:s3"]');
    cbDisable.checked = false;
    cbDisable.dispatch("change");
    await flush();

    const commitBtn = view.querySelector('button[data-mig-commit="1"]');
    assert.match(commitBtn.textContent, /2\s+из\s+4/);
    commitBtn.click();
    await flush();
    assert.equal(commitBodies.length, 1);
    assert.deepEqual(commitBodies[0].selectedIds, ["skill:s1", "split:s2"]);
    assert.ok(view.querySelector('a[href="#ops?opId=op-mig-55"]'));
  } finally {
    domDrafts.cleanup();
  }
});

test("live local Python webserver end-to-end Stage 4 flow & English (/en/) localization parity", async () => {
  const pyScript = `
import json, os, sys, uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.personalization import api as p_api
from second_brain.vault import api as vault_api
from tests.context_skills_fixture import FIXED_NOW, build_context_skills_vault

with TemporaryDirectory() as tmp:
    os.environ["SECOND_BRAIN_STATE_HOME"] = str(Path(tmp) / "state_home")
    fx = build_context_skills_vault(Path(tmp) / "vault")
    root, targets = fx["root"], fx["targets"]
    rev0 = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
    vault_api.context_owner_apply(root, {"action": "configure", "enabled": True, "proposals": True, "allowInteractiveSkills": True}, rev0, now=FIXED_NOW)

    body = "### Rules\\n1. MUST compare due date, forecast, and verified completion.\\n2. MUST NOT report green without fresh evidence."
    eval_spec = {
        "triggerTests": {"should": ["Assess slip risk", "Are we on track?"], "shouldNot": ["List folders", "Show due date only"]},
        "abScenarios": [{"given": "Stale measurement", "when": "On track?", "then": "Flags gap", "assertions": ["Flags gap"]}],
    }
    gate = {
        "gateVersion": "v1", "executor": "client_subagents", "bodyHash": p_api.compute_context_body_hash(body),
        "iterations": 1, "securityVerdict": "pass", "clarityScore": 93, "conflictStatus": "none",
        "triggerF1": 0.95, "triggerUnclearRate": 0.0,
        "abEval": {"scenariosRun": 1, "baselinePassRate": 0.0, "candidatePassRate": 1.0, "netLift": 1.0, "regressions": 0, "tokenOverheadPct": 5.0},
        "summaryBullets": ["Separates due and forecast", "Blocks unverified green status"], "verdict": "pass",
    }
    chg_p = {
        "action": "save_pair", "skill": {"specVersion": "skill-spec/v2", "title": "Schedule Risk Guard", "body": body},
        "binding": {"target": targets["P"], "coverage": "self", "operations": ["analyze"], "purpose": "owner", "match": "when", "condition": "Assessing slip risk", "whenNot": "Simple date lookup"},
        "evalSpec": eval_spec,
    }
    p_rev = vault_api.context_preview(root, {"audience": "owner", "change": chg_p}, now=FIXED_NOW)["revision"]
    app_res = vault_api.context_apply(root, {"audience": "owner", "revision": p_rev, "requestId": str(uuid.uuid4()), "sessionContext": {"tainted": False, "source": "interactive_chat"}, "change": chg_p, "gateReport": gate}, now=FIXED_NOW)

    chg_v = {**chg_p, "skill": {"specVersion": "skill-spec/v2", "title": "Vault Governance Rule", "body": body}, "binding": {**chg_p["binding"], "target": {"kind": "vault"}}}
    v_rev = vault_api.context_preview(root, {"audience": "owner", "change": chg_v}, now=FIXED_NOW)["revision"]
    esc_res = vault_api.context_apply(root, {"audience": "owner", "revision": v_rev, "requestId": str(uuid.uuid4()), "sessionContext": {"tainted": False, "source": "interactive_chat"}, "change": chg_v, "gateReport": gate}, now=FIXED_NOW)

    draft = vault_api.create_draft(root, scenario="skill-migration", intent="Live migration check", actor="ai", interface="cli")
    p_det = vault_api.context_owner_detail(root, esc_res["proposalId"], now=FIXED_NOW)
    vault_api.stage_skill_migration_draft(root, draft_id=draft["draftId"], generation=0, payload={
        "audience": "owner", "requestId": str(uuid.uuid4()),
        "operations": [{"action": "migrate_proposal", "proposalId": esc_res["proposalId"], "proposalRevision": p_det["revision"], "decision": "reject", "reasonCode": "zero_net_lift", "rationale": "Redundant in live check"}],
    }, now=FIXED_NOW)
    vault_api.validate_draft(root, draft["draftId"], 1, persist=True)

    http, thread = start_background(root)
    try:
        print(json.dumps({"port": http.server_port, "cookie": http.owner.cookie, "binding": http.vault_binding, "opId": app_res["opId"], "draftId": draft["draftId"]}), flush=True)
        sys.stdin.readline()
    finally:
        stop_background(http, thread)
`;

  const proc = spawn("python3", ["-c", pyScript], {stdio: ["pipe", "pipe", "inherit"]});
  try {
    const rl = createInterface({input: proc.stdout});
    const firstLine = await new Promise((resolve, reject) => {
      rl.once("line", resolve);
      proc.once("exit", code => reject(new Error(`Python server exited early (${code})`)));
    });
    const srv = JSON.parse(firstLine);

    // 1. Verify live server serves translated /en/ HTML (<html lang="en">)
    const htmlEnRes = await fetch(`http://127.0.0.1:${srv.port}/en/`);
    assert.equal(htmlEnRes.status, 200);
    const htmlEnText = await htmlEnRes.text();
    assert.match(htmlEnText, /<html[^>]*\blang="en"/i);

    // 2. Mount Stage 4 UI in a fresh English-locale ESM process (globalThis.document.documentElement.lang = "en")
    //    against the LIVE Python server, and commit the migration draft over real HTTP!
    const enSubScript = `
      import assert from "node:assert/strict";
      const {installDOM} = await import("./tests/helpers/dom-fake.mjs");
      const srv = ${JSON.stringify(srv)};
      const domEn = installDOM({initialHref: \`http://127.0.0.1:\${srv.port}/en/#inbox?view=questions\`});
      domEn.doc.documentElement.lang = "en";
      const {proposalInbox} = await import("./second_brain/web/personalization/panel.js");
      const {showOpsPanel} = await import("./second_brain/web/overview/ops-panel.js");
      const {showDraftsPanel} = await import("./second_brain/web/overview/drafts-panel.js");

      const flush = (ms = 25) => new Promise(r => setTimeout(r, ms));
      let inFlight = 0;
      const liveApi = async (ep, body) => {
        inFlight += 1;
        try {
          const isPost = body !== undefined;
          const res = await fetch(\`http://127.0.0.1:\${srv.port}/api/\${ep}\`, {
            method: isPost ? "POST" : "GET",
            headers: {
              Cookie: srv.cookie,
              Origin: \`http://127.0.0.1:\${srv.port}\`,
              "X-Brain-Vault": srv.binding,
              ...(isPost ? {"Content-Type": "application/json"} : {}),
            },
            body: isPost ? JSON.stringify(body) : undefined,
          });
          const json = await res.json();
          assert.equal(res.status, 200, \`\${ep}: \${res.status} \${JSON.stringify(json)}\`);
          return json;
        } finally {
          inFlight -= 1;
        }
      };

      try {
        const inboxHost = domEn.doc.createElement("main");
        const opsHost = domEn.doc.createElement("main");
        const draftsHost = domEn.doc.createElement("main");
        domEn.doc.body.append(inboxHost, opsHost, draftsHost);

        await proposalInbox(inboxHost, liveApi, srv.binding);
        await showOpsPanel(opsHost, new URLSearchParams({opId: srv.opId}), {api: liveApi, go: () => {}, pin: () => {}});
        await showDraftsPanel(draftsHost, new URLSearchParams({draftId: srv.draftId}), {api: liveApi, go: () => {}, pin: () => {}});
        await flush(35);

        assert.ok(inboxHost.textContent.includes("Vault scope"), inboxHost.textContent);
        assert.ok(inboxHost.textContent.includes("Show skill text"), inboxHost.textContent);
        assert.ok(opsHost.textContent.includes("from chat · gate-verified"), opsHost.textContent);
        assert.ok(opsHost.textContent.includes("Quality gate passport"), opsHost.textContent);
        assert.ok(draftsHost.textContent.includes("Apply selected"), draftsHost.textContent);

        const commitBtn = draftsHost.querySelector('button[data-mig-commit="1"]');
        assert.ok(commitBtn && !commitBtn.disabled);
        commitBtn.click();
        for (let i = 0; i < 400 && (inFlight > 0 || !draftsHost.querySelector('a[href^="#ops?opId="]')); i += 1) {
          await flush(25);
        }
        assert.ok(draftsHost.querySelector('a[href^="#ops?opId="]'), draftsHost.textContent);
      } finally {
        for (let i = 0; i < 200 && inFlight > 0; i += 1) {
          await flush(25);
        }
        domEn.cleanup();
      }
    `;
    const enChild = spawn(process.execPath, ["--input-type=module", "-e", enSubScript], {stdio: "inherit"});
    const enCode = await new Promise(resolve => enChild.once("close", resolve));
    assert.equal(enCode, 0, "English live-server UI subprocess failed");
  } finally {
    proc.stdin.end("\n");
    await new Promise(resolve => proc.once("close", resolve));
  }

  for (const key of [
    "из чата · проверено гейтом",
    "Разрешить прямое применение навыков из чата (opt-in)",
    "Показать текст навыка",
    "Забыть выбранные",
    "Миграция навыков (v2)",
    "Экономия токенов",
  ]) {
    assert.ok(typeof enMessages[key] === "string" && enMessages[key].length > 0, `Missing EN key: ${key}`);
    assert.doesNotMatch(enMessages[key], /[а-яё]/i, `Cyrillic in EN translation for ${key}`);
  }
});
