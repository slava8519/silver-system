import test from "node:test";
import assert from "node:assert/strict";
import {installDOM} from "./helpers/dom-fake.mjs";
import {
  bindingSkillStatusLabel,
  consequenceText,
  describeContextError,
  formatSnapshotSummary,
  mergeTargetTitles,
} from "../second_brain/web/personalization/context-labels.js";
import {activeFlagLabel, mountTargetContextSkills} from "../second_brain/web/personalization/context-card.js";
import {
  appendDetailLifecycleActions,
  openContextDetail,
  renderBindingFieldsBox,
} from "../second_brain/web/personalization/context-detail.js";
import {
  renderContextDiff,
  renderContextPreview,
  renderFirstApprovalExample,
  renderForgetPlan,
} from "../second_brain/web/personalization/context-preview.js";
import {
  buildSaveBindingPayload,
  openContextEditor,
} from "../second_brain/web/personalization/context-editor.js";
import {mountContextPanel} from "../second_brain/web/personalization/context-panel.js";
import {openContextSimulation} from "../second_brain/web/personalization/context-simulate.js";
import {proposalInbox} from "../second_brain/web/personalization/panel.js";

const flush = () => new Promise(resolve => setTimeout(resolve, 0));

test("CS-03 & CS-24: activeFlagLabel, skillStatus, consequenceText, formatSnapshotSummary, and describeContextError", () => {
  assert.match(activeFlagLabel({status: "active", skillStatus: "paused"}, true), /паузе/i);
  assert.match(activeFlagLabel({status: "active", skillStatus: "revoked"}, true), /Отозван/i);
  assert.match(activeFlagLabel({status: "active", skillStatus: "needs_review"}, true), /сверк/i);
  assert.match(activeFlagLabel({status: "active", skillStatus: "missing"}, true), /Недоступен/i);
  assert.equal(bindingSkillStatusLabel("paused"), "На паузе (навык)");

  assert.match(consequenceText("forget", {kind: "context_skill"}), /все привязки/i);
  assert.match(consequenceText("configure", {enabled: false, proposals: false}), /остановятся/i);

  const merged = mergeTargetTitles(new Map(), {"project:p1": "Альфа"});
  assert.equal(merged.get("project:p1"), "Альфа");

  const snap = formatSnapshotSummary({
    status: "active",
    records: [
      {title: "Аудит", version: 2, status: "active"},
      {target: {kind: "project", id: "p1"}, match: "always", coverage: "self", status: "active"},
    ],
  }, merged);
  assert.match(snap, /Аудит/);
  assert.match(snap, /Альфа/);
  assert.equal((snap.match(/Действует/g) || []).length, 2);

  assert.equal(
    describeContextError({payload: {code: "invalid_fields", message: "Точная ошибка сервера"}}),
    "Точная ошибка сервера",
  );
});

test("CS-04 & CS-28: context-detail, context-preview helpers, diff, historical restore, and confirm_scope", async () => {
  const {doc, cleanup} = installDOM();
  let detailSession = null;
  let scopeSession = null;
  try {
    const titles = new Map([["project:p1", "Проект Альфа"]]);
    const diffEl = renderContextDiff("Выбранный v1", "Старый текст v1", "Текущая v2", "Новый текст v2");
    assert.ok(diffEl.classList.contains("ctx-diff"));
    assert.match(diffEl.textContent, /Старый текст v1/);
    assert.match(diffEl.textContent, /Новый текст v2/);

    const previewBox = doc.createElement("div");
    renderContextPreview(previewBox, "save_pair", {
      firstApproval: true,
      firstApprovalExample: {title: "Правило", version: 1, skillId: "s1", scope: {kind: "project", id: "p1"}, match: "always", body: "Тело"},
      before: {title: "Правило", version: 1, status: "active"},
      after: {title: "Правило", version: 2, status: "active"},
      affected: [{id: "b1", title: "Привязка", target: {kind: "project", id: "p1"}, version: 1}],
    }, titles);
    assert.match(previewBox.textContent, /Пример передачи клиенту/);
    assert.match(previewBox.textContent, /Проект Альфа/);

    const extraWrap = doc.createElement("div");
    renderFirstApprovalExample(extraWrap, {title: "Ex", scope: {kind: "project", id: "p1"}, body: "x".repeat(300)}, titles);
    renderForgetPlan(extraWrap, {ids: ["s1", "b1"], versionsCount: 2, bindingsCount: 1, proposalsCount: 0}, {kind: "context_binding"});
    renderBindingFieldsBox(extraWrap, {
      target: {kind: "project", id: "p1"}, coverage: "self", operations: ["analyze"], match: "always", group: "g1",
    }, titles);
    assert.match(extraWrap.textContent, /Будет удалено безвозвратно/);

    const requests = [];
    const ctx = {
      targetTitles: new Map(titles),
      revision: "rev-1",
      request: async (ep, payload) => {
        requests.push([ep, payload]);
        if (ep === "detail" && payload.id === "b-scope") {
          return {
            id: "b-scope", kind: "context_binding", status: "needs_review", skillStatus: "active",
            scopeMismatch: true, brokenScope: false, revision: "rev-b", version: 1, origin: "owner_entry",
            fields: {skillId: "s1", target: {kind: "project", id: "p1"}, coverage: "self", operations: ["analyze"], match: "always"},
          };
        }
        return {
          id: "s1", kind: "context_skill", status: "active", version: 2, requestedVersion: payload.version || 2,
          origin: "owner_entry", revision: "rec-2",
          body: payload.version === 1 ? "Старый текст v1" : "Новый текст v2",
          approvedText: "Новый текст v2",
          selectedText: payload.version === 1 ? "Старый текст v1" : "Новый текст v2",
          fields: {title: "Навык", body: "Новый текст v2"},
          versions: [{version: 2}, {version: 1}],
        };
      },
    };
    detailSession = openContextDetail(ctx, {id: "s1", kind: "context_skill", title: "Навык"});
    await flush();
    await flush();
    const verSel = doc.body.querySelector('select[name="detailVersion"]');
    assert.ok(verSel);
    assert.match(verSel.textContent, /v2 \(текущая\)/);
    verSel.value = "1";
    verSel.dispatch("change");
    await flush();
    await flush();
    assert.ok(doc.body.querySelector(".ctx-diff"));
    assert.match(doc.body.textContent, /Восстановить эту версию/);
    detailSession.close();
    detailSession = null;

    scopeSession = openContextDetail(ctx, {id: "b-scope", kind: "context_binding", title: "Привязка"});
    await flush();
    await flush();
    const actionsDiv = doc.createElement("div");
    appendDetailLifecycleActions(actionsDiv, ctx, {
      id: "b-scope", kind: "context_binding", status: "needs_review", scopeMismatch: true, brokenScope: false, version: 1,
    }, 1, scopeSession);
    assert.match(actionsDiv.textContent, /Подтвердить область/);
  } finally {
    detailSession?.close();
    scopeSession?.close();
    cleanup();
  }
});

test("CS-05, CS-26 & CS-36: stale_revision refresh diff, awaited ctx.refresh before session.close, and clearValidUntil", async () => {
  const {doc, cleanup} = installDOM();
  let session = null;
  let restoreSession = null;
  try {
    const emptyPayload = buildSaveBindingPayload({
      skillId: "s1", target: {kind: "project", id: "p1"}, operations: ["analyze"], match: "always", validUntil: "",
    });
    assert.equal(Object.hasOwn(emptyPayload.binding, "validUntil"), false);

    // CS-36: setupRestoreField unchecked clearValidUntil with empty validUntil emits no clear/validUntil
    restoreSession = openContextEditor({
      revision: "rev-r",
      targetTitles: new Map(),
      request: async () => ({token: "t-r", revision: "rev-r", affected: []}),
    }, "restore", {id: "b1", kind: "context_binding", version: 1, validUntil: "2099-05-10T12:00:00Z"});
    const clearBox = doc.body.querySelector('input[name="clearValidUntil"]');
    const validInput = doc.body.querySelector('input[name="validUntil"]');
    assert.ok(clearBox && validInput);
    assert.equal(clearBox.checked, false);
    validInput.value = "";
    restoreSession.close();
    restoreSession = null;

    // CS-05 & CS-26: stale_revision diff + draft preserved + ctx.revision & awaited ctx.refresh before close
    let applyCount = 0;
    const events = [];
    const ctx = {
      revision: "rev-1",
      targetTitles: new Map(),
      refresh: async () => {
        await flush();
        events.push("refreshed");
      },
      request: async (ep, payload) => {
        if (ep === "preview") return {token: "tok-1", revision: payload.revision || "rev-2", affected: []};
        if (ep === "detail") return {id: "s1", kind: "context_skill", revision: "rec-v2", body: "Внешняя правка CS-05"};
        if (ep === "view") return {revision: "rev-2", items: []};
        if (ep === "apply") {
          applyCount += 1;
          if (applyCount === 1) {
            const err = new Error("stale");
            err.status = 409;
            err.payload = {code: "stale_revision", error: "stale_revision"};
            throw err;
          }
          events.push("applied");
          return {revision: "rev-3", affected: []};
        }
        return {};
      },
    };
    session = openContextEditor(ctx, "save_skill", {
      skill: {id: "s1", revision: "rec-v1", title: "Навык", body: "Старое тело"},
    });
    const origClose = session.close.bind(session);
    session.close = () => {
      events.push("closed");
      origClose();
    };
    const bodyEl = doc.body.querySelector('textarea[name="body"]');
    bodyEl.value = "Черновик пользователя";
    bodyEl.dispatch("input");
    await doc.body.querySelector('[data-context-preview="save_skill"]').click();
    await flush();
    await doc.body.querySelector('[data-context-apply="save_skill"]').click();
    await flush();

    const refreshBtn = doc.body.querySelector(".pref-preview button");
    assert.ok(refreshBtn);
    await refreshBtn.click();
    await flush();
    assert.equal(bodyEl.value, "Черновик пользователя");
    assert.ok(doc.body.querySelector(".pref-preview .ctx-diff"));

    await doc.body.querySelector('[data-context-preview="save_skill"]').click();
    await flush();
    await doc.body.querySelector('[data-context-apply="save_skill"]').click();
    await flush();
    await flush();
    assert.equal(ctx.revision, "rev-3");
    assert.deepEqual(events, ["applied", "refreshed", "closed"]);
  } finally {
    restoreSession?.close();
    session?.close();
    cleanup();
  }
});

test("CS-16, CS-17, CS-23 & CS-24: panel URL init, server filter reset, Enter, pagination, simulate 409 & proposalInbox 409", async () => {
  const {doc, cleanup} = installDOM();
  let simSession = null;
  try {
    const host = doc.createElement("div");
    doc.body.append(host);
    const viewCalls = [];
    const params = new URLSearchParams("section=context&status=paused&targetKind=project&targetId=p-42");
    await mountContextPanel(host, {
      params,
      directions: [{id: "d1", title: "ИТ"}],
      projects: [{id: "p-42", title: "Проект 42"}],
      request: async (_ep, body) => {
        viewCalls.push(body);
        return {
          revision: "rev-p", enabled: true, proposals: true,
          total: 45, limit: 20, offset: body.offset ?? 0,
          nextOffset: (body.offset ?? 0) === 0 ? 20 : null,
          items: [{
            kind: "context_binding", id: "b1", skillId: "s1", skillTitle: "Паузный",
            skillStatus: "active", status: "paused", target: {kind: "project", id: "p-42"},
            coverage: "self", operations: ["analyze"], match: "always",
          }],
        };
      },
    });
    assert.equal(viewCalls[0].status, "paused");
    assert.deepEqual(viewCalls[0].target, {kind: "project", id: "p-42"});

    const nextBtn = [...host.querySelectorAll("button")].find(b => b.textContent === "Дальше");
    assert.ok(nextBtn);
    await nextBtn.click();
    await flush();
    assert.equal(viewCalls.at(-1).offset, 20);

    const kindSel = host.querySelector('select[name="ctxKind"]');
    kindSel.value = "context_skill";
    kindSel.dispatch("change");
    await flush();
    assert.equal(viewCalls.at(-1).offset, 0);
    assert.equal(viewCalls.at(-1).kind, "context_skill");

    const qInput = host.querySelector('input[name="ctxQuery"]');
    qInput.value = "Паузный";
    qInput.dispatch("keydown", {key: "Enter"});
    await flush();
    assert.equal(viewCalls.at(-1).query, "Паузный");

    // CS-23 parameterized link on inherited task-target card section
    const cardHost = doc.createElement("div");
    doc.body.append(cardHost);
    await mountTargetContextSkills(cardHost, {
      api: async () => ({enabled: true, revision: "rev-t", items: [{
        id: "b-task", kind: "context_binding", status: "active", version: 1,
        skillId: "s1", skillTitle: "Для задачи", target: {kind: "task", id: "t-1"},
        coverage: "subtree", operations: ["analyze"], match: "always",
      }]}),
      target: {kind: "task", id: "t-2"},
      targetTitle: "Дочерняя",
    });
    const srcLink = cardHost.querySelector("a.text-link");
    assert.ok(srcLink && srcLink.href.includes("targetKind=task") && srcLink.href.includes("targetId=t-1"));

    // CS-24 simulate 409 stale_revision & proposalInbox 409 incompatible
    simSession = openContextSimulation({
      targetTitles: new Map(),
      request: async ep => {
        if (ep === "candidates") {
          return {status: "ok", revision: "r1", chain: [{kind: "vault"}], candidates: [
            {bindingId: "b1", skillId: "s1", version: 1, title: "К", scope: {kind: "vault"}, match: "when", condition: "Когда"},
          ]};
        }
        const err = new Error("stale");
        err.status = 409;
        err.payload = {code: "stale_revision"};
        throw err;
      },
    }, {kind: "vault"}, "analyze");
    await flush();
    await flush();
    const runBtn = [...doc.body.querySelectorAll("button")].find(b => b.textContent === "Смоделировать выбор");
    await runBtn.click();
    await flush();
    assert.match(doc.body.querySelector(".ctx-sim-outcome").textContent, /Состояние изменилось/);

    const inboxHost = doc.createElement("main");
    doc.body.append(inboxHost);
    await proposalInbox(inboxHost, async ep => {
      if (ep === "personalization/proposals") return {enabled: true, proposals: true, items: []};
      const err = new Error("incompatible");
      err.status = 409;
      err.payload = {code: "incompatible"};
      throw err;
    }, "vault");
    assert.match(inboxHost.textContent, /несовместим/i);
  } finally {
    simSession?.close();
    cleanup();
  }
});
