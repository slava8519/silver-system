import test from "node:test";
import assert from "node:assert/strict";
import {installDOM} from "./helpers/dom-fake.mjs";
import {
  buildEditorPayload,
  describeContextError,
  formatSnapshotSummary,
  initEditorBaseSnapshot,
} from "../second_brain/web/personalization/context-labels.js";
import {
  renderComparisonBlock,
  renderContextDiff,
  renderContextPreview,
  renderFirstApprovalExample,
  renderForgetPlan,
} from "../second_brain/web/personalization/context-preview.js";
import {mountSkillPicker} from "../second_brain/web/personalization/context-picker.js";
import {
  checkDetailConflictStatus,
  extractSnapshotFromDetail,
  mergeThreeWayFields,
  refreshConflictRevision,
  renderConflictResolution,
} from "../second_brain/web/personalization/context-conflict.js";
import {openContextEditor} from "../second_brain/web/personalization/context-editor.js";
import {
  openContextSimulation,
  renderCandidateInputs,
  renderSimulationOutcome,
} from "../second_brain/web/personalization/context-simulate.js";
import {
  appendDetailLifecycleActions,
  openContextDetail,
  renderBindingFieldsBox,
} from "../second_brain/web/personalization/context-detail.js";

const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return {promise, resolve, reject};
};

test("D07 & D13: context-picker pins initialSkillId, paginates server search, exposes empty option, and blocks stale detail", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const form = doc.createElement("form");
    doc.body.append(form);
    const viewCalls = [];
    const detailDeferreds = new Map();
    const ctx = {
      request: async (ep, payload) => {
        if (ep === "view") {
          viewCalls.push(payload);
          if (payload.query === "Pinned") {
            return {
              items: [{id: "s-pin", kind: "context_skill", status: "active", version: 3, title: "Pinned Skill"}],
              nextOffset: null,
            };
          }
          if ((payload.offset ?? 0) === 0) {
            return {
              items: [
                {id: "s-1", kind: "context_skill", status: "active", version: 1, title: "Alpha"},
                {id: "s-rev", kind: "context_skill", status: "revoked", version: 1, title: "Revoked"},
              ],
              nextOffset: 2,
            };
          }
          return {
            items: [
              {id: "s-1", kind: "context_skill", status: "active", version: 1, title: "Alpha"},
              {id: "s-2", kind: "context_skill", status: "paused", version: 2, title: "Beta"},
            ],
            nextOffset: null,
          };
        }
        if (ep === "detail") {
          if (detailDeferreds.has(payload.id)) return detailDeferreds.get(payload.id).promise;
          return {id: payload.id, kind: "context_skill", status: "active", version: 3, fields: {title: "Pinned Skill"}, body: "Pinned body"};
        }
        return {};
      },
    };

    const changes = [];
    let ctl = null;
    ctl = mountSkillPicker(form, ctx, "s-pin", {
      debounceMs: 10,
      pageSize: 2,
      onSelectionChange: () => { if (ctl) changes.push(ctl.isReady()); },
    });
    assert.equal(ctl.isReady(), false);
    await flush();
    await flush();

    // Pinned initialSkillId is present even though absent from page 1
    assert.equal(ctl.read(), "s-pin");
    assert.equal(ctl.isReady(), true);
    assert.equal(ctl.previewBox.textContent, "Pinned body");
    assert.equal(ctl.moreBtn.hidden, false);
    assert.equal(viewCalls[0].kind, "context_skill");

    // Pagination "Показать ещё" appends page 2 without duplicates
    await ctl.moreBtn.click();
    await flush();
    assert.equal(ctl.moreBtn.hidden, true);
    assert.deepEqual([...ctl.picker.options].map(o => o.value), ["s-pin", "s-1", "s-2"]);

    // Race on picker selection: slow Alpha vs fast Beta
    const dAlpha = deferred();
    const dBeta = deferred();
    detailDeferreds.set("s-1", dAlpha);
    detailDeferreds.set("s-2", dBeta);
    ctl.picker.value = "s-1";
    ctl.picker.dispatch("change");
    assert.equal(ctl.isReady(), false);

    ctl.picker.value = "s-2";
    ctl.picker.dispatch("change");
    dBeta.resolve({id: "s-2", status: "active", version: 2, fields: {title: "Beta"}, body: "Body Beta"});
    await flush();
    assert.equal(ctl.previewBox.textContent, "Body Beta");
    assert.equal(ctl.isReady(), true);

    dAlpha.resolve({id: "s-1", status: "active", version: 1, fields: {title: "Alpha"}, body: "Body Alpha STALE"});
    await flush();
    assert.equal(ctl.previewBox.textContent, "Body Beta");
    assert.equal(ctl.isReady(), true);

    // Server search with Enter and empty "" option when unselected
    const form2 = doc.createElement("form");
    doc.body.append(form2);
    const ctl2 = mountSkillPicker(form2, ctx, "", {debounceMs: 5, pageSize: 2});
    await flush();
    assert.equal(ctl2.picker.options[0].value, "");
    assert.equal(ctl2.read(), "");
    assert.equal(ctl2.isReady(), false);
    ctl2.search.value = "Pinned";
    ctl2.search.dispatch("keydown", {key: "Enter"});
    await flush();
    assert.equal(viewCalls.at(-1).query, "Pinned");
    assert.equal(ctl2.picker.options[0].value, "");
    assert.equal(ctl2.picker.options[1].value, "s-pin");
  } finally {
    cleanup();
  }
});

test("D05: mergeThreeWayFields auto-merges untouched fields, flags conflicts, and handles revoked/needs_review/missing", async () => {
  const baseB = {
    skillId: "s1", target: {kind: "project", id: "p1"}, coverage: "self", operations: ["analyze"],
    purpose: "owner", match: "when", condition: "Base cond", group: "g1", order: 100, validUntil: null,
  };
  const serverB = {...baseB, operations: ["prepare"], purpose: "deliverable", order: 50};
  const localB = {...baseB, condition: "Edited cond"};
  const m1 = mergeThreeWayFields(baseB, serverB, localB, "save_binding");
  assert.equal(m1.hasConflicts, false);
  assert.equal(m1.merged.condition, "Edited cond");
  assert.equal(m1.merged.purpose, "deliverable");
  assert.deepEqual(m1.merged.operations, ["prepare"]);
  assert.equal(m1.merged.order, 50);
  assert.deepEqual(m1.autoMerged.map(x => x.field).sort(), ["operations", "order", "purpose"]);

  // Same field edited differently -> conflict
  const m2 = mergeThreeWayFields(baseB, {...baseB, condition: "Server cond"}, localB, "save_binding");
  assert.equal(m2.hasConflicts, true);
  assert.equal(m2.conflicts[0].field, "condition");
  assert.equal(m2.merged.condition, "Edited cond");

  // Save skill merge & null base fail-safe
  const m3 = mergeThreeWayFields(
    {title: "Old", body: "Line 1\r\n"},
    {title: "New title", body: "Line 1"},
    {title: "Old", body: "Line 1\nLine 2"},
    "save_skill",
  );
  assert.equal(m3.hasConflicts, false);
  assert.equal(m3.merged.title, "New title");
  assert.equal(m3.merged.body, "Line 1\nLine 2");
  assert.equal(mergeThreeWayFields(null, {title: "A", body: "B"}, {title: "A", body: "C"}, "save_skill").hasConflicts, true);

  // Explicit error checks on detail statuses
  assert.equal(checkDetailConflictStatus({status: "revoked"}).ok, false);
  assert.equal(checkDetailConflictStatus({status: "needs_review"}).status, "needs_review");
  assert.equal(checkDetailConflictStatus(null).status, "missing");
  assert.equal(checkDetailConflictStatus({status: "active"}).ok, true);
  assert.equal(extractSnapshotFromDetail("save_skill", {fields: {title: "T"}, body: "B"}).body, "B");

  const {doc, cleanup} = installDOM();
  let session = null;
  try {
    // Full editor conflict auto-merge for save_binding
    let applyCount = 0;
    const appliedPayloads = [];
    const ctx = {
      revision: "rev-1",
      targetTitles: new Map([["project:p1", "Проект 1"]]),
      refresh: async () => {},
      request: async (ep, payload) => {
        if (ep === "preview") return {token: "tok-" + payload.revision, revision: payload.revision, affected: []};
        if (ep === "view") return {revision: "rev-2", items: []};
        if (ep === "detail") {
          return {
            id: "b1", kind: "context_binding", status: "active", revision: "b-rev-2",
            fields: {...baseB, purpose: "deliverable", operations: ["prepare"]},
          };
        }
        if (ep === "apply") {
          appliedPayloads.push(payload);
          applyCount += 1;
          if (applyCount === 1) {
            const err = new Error("stale");
            err.status = 409;
            err.payload = {code: "stale_revision"};
            throw err;
          }
          return {status: "active", revision: "rev-3", changed: true};
        }
        return {};
      },
    };
    session = openContextEditor(ctx, "save_binding", {binding: {id: "b1", revision: "b-rev-1", ...baseB}});
    const condEl = doc.body.querySelector('input[name="condition"]');
    condEl.value = "Edited cond";
    condEl.dispatch("input");
    await doc.body.querySelector('[data-context-preview="save_binding"]').click();
    await flush();
    await doc.body.querySelector('[data-context-apply="save_binding"]').click();
    await flush();

    const refreshBtn = doc.body.querySelector(".pref-preview button");
    assert.ok(refreshBtn);
    await refreshBtn.click();
    await flush();

    // Purpose and operations were auto-merged into form DOM while condition stayed intact
    assert.equal(doc.body.querySelector('select[name="purpose"]').value, "deliverable");
    assert.equal(doc.body.querySelector('input[name="op_prepare"]').checked, true);
    assert.equal(doc.body.querySelector('input[name="op_analyze"]').checked, false);
    assert.equal(condEl.value, "Edited cond");

    await doc.body.querySelector('[data-context-preview="save_binding"]').click();
    await flush();
    await doc.body.querySelector('[data-context-apply="save_binding"]').click();
    await flush();
    assert.equal(appliedPayloads[1].payload.binding.purpose, "deliverable");
    assert.deepEqual(appliedPayloads[1].payload.binding.operations, ["prepare"]);
    assert.equal(appliedPayloads[1].payload.binding.condition, "Edited cond");

    // Per-field conflict UI and revoked detail error
    const box = doc.createElement("div");
    let chosenVal = null;
    renderConflictResolution(box, {
      mode: "save_skill",
      mergeResult: mergeThreeWayFields({title: "T", body: "Base"}, {title: "T", body: "Srv"}, {title: "T", body: "Loc"}, "save_skill"),
      serverSnapshot: {title: "T", body: "Srv"},
      draftSnapshot: {title: "T", body: "Loc"},
      targetTitles: new Map(),
      onChoose: (_f, _c, v) => { chosenVal = v; },
    });
    const srvChoiceBtn = [...box.querySelectorAll(".ctx-conflict-choices button")].find(b => b.textContent === "Из хранилища");
    assert.ok(srvChoiceBtn);
    srvChoiceBtn.click();
    assert.equal(chosenVal, "Srv");

    const errBox = doc.createElement("div");
    doc.body.append(errBox);
    const resRevoked = await refreshConflictRevision({
      ctx: {
        targetTitles: new Map(),
        request: async ep => (ep === "view" ? {revision: "r2"} : {id: "s1", status: "revoked"}),
      },
      mode: "save_skill",
      opts: {skill: {id: "s1"}},
      readDraft: () => ({title: "T", body: "B"}),
      applyDraft: () => {},
      getBaseSnapshot: () => ({title: "T", body: "B"}),
      previewBox: errBox,
      onRevisions: () => {},
    });
    assert.equal(resRevoked.ok, false);
    assert.match(errBox.textContent, /отозвана/);
  } finally {
    session?.close();
    cleanup();
  }
});

test("D04: context-editor discards stale preview on mid-flight edit, enforces hydrating lock, and limits refresh button to conflict codes", async () => {
  const {doc, cleanup} = installDOM();
  let session = null;
  let hydSession = null;
  let errSession = null;
  try {
    const prevDef = deferred();
    const ctx = {
      revision: "rev-1",
      targetTitles: new Map([["project:p1", "Проект 1"]]),
      request: async ep => {
        if (ep === "preview") return prevDef.promise;
        return {};
      },
    };
    session = openContextEditor(ctx, "save_pair", {target: {kind: "project", id: "p1"}});
    const titleEl = doc.body.querySelector('input[name="title"]');
    const bodyEl = doc.body.querySelector('textarea[name="body"]');
    const condEl = doc.body.querySelector('input[name="condition"]');
    titleEl.value = "Timing";
    bodyEl.value = "AAA";
    condEl.value = "When";
    titleEl.dispatch("input");

    const previewBtn = doc.body.querySelector('[data-context-preview="save_pair"]');
    const applyBtn = doc.body.querySelector('[data-context-apply="save_pair"]');
    const previewCall = previewBtn.click();

    // Edit while preview is in flight -> editSeq increments and invalidates
    bodyEl.value = "BBB";
    bodyEl.dispatch("input");
    prevDef.resolve({status: "preview", revision: "rev-1", token: "stale-tok", affected: []});
    await previewCall;
    await flush();

    // Late response MUST NOT enable apply button
    assert.equal(applyBtn.disabled, true);
    assert.match(doc.body.querySelector(".pref-preview").textContent, /Форма изменилась во время проверки/);
    session.close();
    session = null;

    // Hydrating lock on save_skill with body == null
    const detDef = deferred();
    hydSession = openContextEditor({
      revision: "r1",
      targetTitles: new Map(),
      request: async () => detDef.promise,
    }, "save_skill", {skill: {id: "s1", title: "Skill"}});
    const pBtn2 = doc.body.querySelector('[data-context-preview="save_skill"]');
    assert.equal(pBtn2.disabled, true);
    detDef.resolve({id: "s1", revision: "rec-1", fields: {title: "Skill"}, body: "Loaded body"});
    await flush();
    await flush();
    assert.equal(pBtn2.disabled, false);
    assert.equal(doc.body.querySelector('textarea[name="body"]').value, "Loaded body");
    hydSession.close();
    hydSession = null;

    // Non-conflict error (invalid_fields) must NOT show "Обновить ревизию" button
    errSession = openContextEditor({
      revision: "r1",
      targetTitles: new Map(),
      request: async () => {
        const err = new Error("bad");
        err.status = 400;
        err.payload = {code: "invalid_fields"};
        throw err;
      },
    }, "save_skill", {skill: {id: "s1", title: "Skill", body: "Body"}});
    await doc.body.querySelector('[data-context-preview="save_skill"]').click();
    await flush();
    assert.equal(doc.body.querySelector(".pref-preview button"), null);
    assert.ok(initEditorBaseSnapshot("configure", {}) === null);
    assert.equal(buildEditorPayload("configure", {enabled: true, proposals: false}, {}).action, "configure");
  } finally {
    session?.close();
    hydSession?.close();
    errSession?.close();
    cleanup();
  }
});

test("D03 & D06: context-preview & context-labels render untruncated bodies, full comparison, and anonymizedSnapshots", () => {
  const {doc, cleanup} = installDOM();
  try {
    const longTail = "TAIL_AFTER_350";
    const longBody = "X".repeat(350) + longTail;
    const titles = new Map([["project:p1", "Проект Альфа"]]);

    const summary = formatSnapshotSummary({
      skillId: "s1",
      target: {kind: "project", id: "p1"},
      coverage: "subtree",
      operations: ["analyze", "prepare"],
      purpose: "deliverable",
      match: "when",
      condition: "Когда релиз",
      group: "release",
      order: 42,
      validUntil: "2026-12-01T10:00:00Z",
      brokenScope: true,
      body: longBody,
    }, titles);
    assert.ok(summary.includes(longTail));
    assert.match(summary, /Для внешнего результата/);
    assert.match(summary, /Порядок: 42/);
    assert.match(summary, /Группа правил: release/);
    assert.match(summary, /Нарушена область/);

    const exWrap = doc.createElement("div");
    renderFirstApprovalExample(exWrap, {title: "Ex", scope: {kind: "project", id: "p1"}, body: longBody}, titles);
    assert.ok(exWrap.textContent.includes(longTail));

    const forgetWrap = doc.createElement("div");
    renderForgetPlan(forgetWrap, {
      deleteIds: ["s1", "b1"],
      deletedSnapshots: [{id: "s1", kind: "context_skill", versions: [1, 2]}],
      anonymizedSnapshots: [{id: "b2", kind: "context_binding", target: {kind: "project", id: "p1"}, currentVersion: 3, versions: [1, 2]}],
      versionsCount: 4,
      bindingsCount: 1,
      anonymizedBindingsCount: 1,
      proposalsCount: 0,
    }, {kind: "context_skill"}, titles);
    assert.match(forgetWrap.textContent, /Снимков версий: 4/);
    assert.match(forgetWrap.textContent, /v1, v2/);
    assert.match(forgetWrap.textContent, /Проект Альфа/);
    assert.match(forgetWrap.textContent, /Текущая версия v3/);

    const previewBox = doc.createElement("div");
    const cmpBox = doc.createElement("div");
    renderComparisonBlock(cmpBox, {
      beforeSkill: null,
      afterSkill: {title: "Новый", status: "active", version: 1, body: longBody},
    }, titles);
    assert.match(cmpBox.textContent, /Ещё не создано/);
    assert.ok(cmpBox.textContent.includes(longTail));

    renderContextPreview(previewBox, "save_pair", {
      comparison: {
        beforeSkill: {title: "Старый", status: "active", version: 1, body: "Before body"},
        afterSkill: {title: "Новый", status: "active", version: 2, body: longBody},
        beforeBinding: {target: {kind: "project", id: "p1"}, purpose: "owner", operations: ["analyze"], match: "always"},
        afterBinding: {target: {kind: "project", id: "p1"}, purpose: "deliverable", operations: ["prepare"], match: "always"},
      },
      before: {enabled: true},
      after: {enabled: true},
      affected: [],
    }, titles);
    assert.ok(previewBox.textContent.includes(longTail));
    assert.match(previewBox.textContent, /Для внешнего результата/);
    assert.ok(renderContextDiff("A", "1", "B", "2").classList.contains("ctx-diff"));
    assert.match(describeContextError({payload: {code: "missing"}}), /Запись не найдена/);
  } finally {
    cleanup();
  }
});

test("D14: context-simulate discards stale resolve responses and context-detail closes cleanly with isDirty false", async () => {
  const {doc, cleanup} = installDOM();
  let simSession = null;
  let detSession = null;
  try {
    const target = {kind: "project", id: "p1"};
    const cBox = doc.createElement("div");
    const votes = new Map();
    renderCandidateInputs(cBox, [{
      bindingId: "b1", title: "Skill 1", version: 1, match: "when", condition: "When X",
      depth: 0, order: 10, group: "g", scope: target,
    }], new Map([["project:p1", "П1"]]), votes);
    assert.equal(votes.get("b1").value, "yes");
    const outBox = doc.createElement("div");
    renderSimulationOutcome(outBox, {status: "none", selected: [], omitted: []});
    assert.match(outBox.textContent, /Подходящих навыков нет/);

    const resolveDef = deferred();
    simSession = openContextSimulation({
      targetTitles: new Map([["project:p1", "П1"]]),
      request: async (ep, payload) => {
        if (ep === "candidates") {
          if (payload.operation === "answer") {
            return {status: "ok", revision: "rev-ans", chain: [target], candidates: [], nextOffset: null};
          }
          return {
            status: "ok", revision: "rev-ana", chain: [target],
            candidates: [{bindingId: "b1", skillId: "s1", version: 1, title: "S1", scope: target, depth: 0, order: 100, match: "always"}],
            nextOffset: null,
          };
        }
        return resolveDef.promise;
      },
    }, target, "analyze");
    await flush();
    await flush();

    const simBtn = [...doc.body.querySelectorAll("button")].find(b => b.textContent === "Смоделировать выбор");
    simBtn.click();

    // Switch operation while resolve for analyze is still in flight
    const opSel = doc.body.querySelector('select[name="simOperation"]');
    opSel.value = "answer";
    opSel.dispatch("change");
    await flush();
    await flush();
    assert.match(doc.body.querySelector(".ctx-sim-candidates").textContent, /Кандидаты · 0/);

    // Late resolve from analyze arrives -> MUST BE DISCARDED
    resolveDef.resolve({
      status: "ok", revision: "rev-ana",
      selected: [{skillId: "s1", version: 1, title: "STALE_ANALYZE", scope: target, reason: "always", body: "STALE"}],
      omitted: [],
    });
    await flush();
    assert.equal(doc.body.querySelector(".ctx-sim-outcome").textContent, "");
    simSession.close();
    simSession = null;

    // context-detail isDirty: () => false allows immediate close even after changing version selector
    detSession = openContextDetail({
      targetTitles: new Map([["project:p1", "П1"]]),
      request: async (_ep, payload) => ({
        id: "s1", kind: "context_skill", status: "active", version: 2, requestedVersion: payload.version || 2,
        origin: "owner_entry", revision: "r2", body: "Body " + (payload.version || 2),
        versions: [{version: 2}, {version: 1}],
      }),
    }, {id: "s1", kind: "context_skill", title: "S1"});
    await flush();
    await flush();
    const verSel = doc.body.querySelector('select[name="detailVersion"]');
    verSel.value = "1";
    verSel.dispatch("change");
    await flush();
    await flush();

    let closed = false;
    detSession.requestClose(() => { closed = true; });
    assert.equal(closed, true);
    assert.equal(doc.body.querySelector("dialog.editor-discard"), null);
    detSession = null;

    // Smoke-check exported helpers from context-detail
    const actDiv = doc.createElement("div");
    appendDetailLifecycleActions(actDiv, {}, {id: "p1", kind: "context_proposal", status: "proposed"}, 1, {close() {}});
    assert.match(actDiv.textContent, /Принять/);
    renderBindingFieldsBox(actDiv, {target, coverage: "self", operations: ["*"], match: "always"}, new Map());
  } finally {
    simSession?.close();
    detSession?.close();
    cleanup();
  }
});

test("D04, D05 & D13 extra edge cases: debounced picker search, picker blocks editor preview, match-always merge, and conflict error codes", async () => {
  const {doc, cleanup} = installDOM();
  let session = null;
  try {
    // Debounced search + editor preview blocked while picker detail is loading
    const detDef = deferred();
    const viewQueries = [];
    const ctx = {
      revision: "rev-1",
      targetTitles: new Map([["project:p1", "П1"]]),
      request: async (ep, payload) => {
        if (ep === "view") {
          viewQueries.push(payload.query || "");
          return {items: [{id: "s-1", kind: "context_skill", status: "active", version: 1, title: "Alpha"}], nextOffset: null};
        }
        if (ep === "detail") return detDef.promise;
        return {};
      },
    };
    session = openContextEditor(ctx, "save_binding", {target: {kind: "project", id: "p1"}});
    await flush();
    const previewBtn = doc.body.querySelector('[data-context-preview="save_binding"]');
    assert.equal(previewBtn.disabled, true);

    const searchInput = doc.body.querySelector('input[name="skillSearch"]');
    searchInput.value = "Alpha";
    searchInput.dispatch("input");
    await new Promise(r => setTimeout(r, 220));
    assert.ok(viewQueries.includes("Alpha"));

    const picker = doc.body.querySelector('select[name="skillId"]');
    picker.value = "s-1";
    picker.dispatch("change");
    assert.equal(previewBtn.disabled, true);
    detDef.resolve({id: "s-1", status: "active", version: 1, fields: {title: "Alpha"}, body: "Ready"});
    await flush();
    assert.equal(previewBtn.disabled, false);
    session.close();
    session = null;

    // match -> always auto-merges condition cleanly
    const base = {skillId: "s1", target: {kind: "vault"}, coverage: "self", operations: ["*"], purpose: "owner", match: "when", condition: "Cond", group: "", order: 100, validUntil: null};
    const m = mergeThreeWayFields(base, {...base, match: "always", condition: ""}, {...base, order: 10}, "save_binding");
    assert.equal(m.hasConflicts, false);
    assert.equal(m.merged.match, "always");
    assert.equal(m.merged.condition, "");
    assert.equal(m.merged.order, 10);

    // needs_review & missing detail error handling in refreshConflictRevision
    const box = doc.createElement("div");
    doc.body.append(box);
    const nrRes = await refreshConflictRevision({
      ctx: {targetTitles: new Map(), request: async ep => (ep === "view" ? {revision: "r2"} : {id: "s1", status: "needs_review"})},
      mode: "save_skill", opts: {skill: {id: "s1"}},
      readDraft: () => ({title: "T", body: "B"}), applyDraft: () => {}, getBaseSnapshot: () => ({title: "T", body: "B"}),
      previewBox: box, onRevisions: () => {},
    });
    assert.equal(nrRes.ok, false);
    assert.match(box.textContent, /требует сверки/);

    const missRes = await refreshConflictRevision({
      ctx: {targetTitles: new Map(), request: async ep => {
        if (ep === "view") return {revision: "r2"};
        const err = new Error("missing");
        err.payload = {code: "missing"};
        throw err;
      }},
      mode: "save_skill", opts: {skill: {id: "s1"}},
      readDraft: () => ({title: "T", body: "B"}), applyDraft: () => {}, getBaseSnapshot: () => ({title: "T", body: "B"}),
      previewBox: box, onRevisions: () => {},
    });
    assert.equal(missRes.ok, false);
    assert.match(box.textContent, /не найдена/);

    // Refresh button appears on review_required and NOT on disabled
    for (const [code, expectBtn] of [["review_required", true], ["disabled", false]]) {
      session = openContextEditor({
        revision: "r1", targetTitles: new Map(),
        request: async () => {
          const err = new Error(code);
          err.status = code === "disabled" ? 403 : 409;
          err.payload = {code};
          throw err;
        },
      }, "save_skill", {skill: {id: "s1", title: "T", body: "B"}});
      await doc.body.querySelector('[data-context-preview="save_skill"]').click();
      await flush();
      assert.equal(Boolean(doc.body.querySelector(".pref-preview button")), expectBtn, code);
      session.close();
      session = null;
    }
  } finally {
    session?.close();
    cleanup();
  }
});
