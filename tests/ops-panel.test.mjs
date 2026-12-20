import assert from "node:assert/strict";
import test from "node:test";

import {enMessages} from "../second_brain/web/shared/i18n.js";
import {
  formatBytes,
  opCommandLabel,
  opStatusInfo,
  showOpsPanel,
} from "../second_brain/web/overview/ops-panel.js";
import {buildAttentionModel, renderOverviewAttention} from "../second_brain/web/overview/overview-attention.js";
import {showVaultCheck} from "../second_brain/web/overview/vault-check.js";
import {systemPage} from "../second_brain/web/app/system-pages.js";
import {installDOM, makeElement, makeUI} from "./helpers/dom-fake.mjs";

async function flush() {
  await new Promise(resolve => setTimeout(resolve, 10));
}

test("opStatusInfo, opCommandLabel, formatBytes, and EN translations cover all variants", () => {
  assert.deepEqual(opStatusInfo("COMMITTED"), {label: "Подтверждена", tone: "is-ok"});
  assert.deepEqual(opStatusInfo("PREPARED"), {label: "Подготовлена", tone: "is-warn"});
  assert.deepEqual(opStatusInfo("INCOMPLETE"), {label: "Не завершена", tone: "is-danger"});
  assert.deepEqual(opStatusInfo("ABORTED"), {label: "Прервана", tone: "is-info"});
  assert.deepEqual(opStatusInfo("OTHER"), {label: "OTHER", tone: "is-info"});
  assert.deepEqual(opStatusInfo(""), {label: "Неизвестно", tone: "is-info"});

  assert.equal(opCommandLabel({command: "close_with_cascade"}), "Каскадное закрытие");
  assert.equal(opCommandLabel({command: "ops.undo"}), "Отмена операции");
  assert.equal(opCommandLabel({command: "custom", summary: {label: "Своё действие"}}), "Своё действие");
  assert.equal(opCommandLabel({command: "custom"}), "custom");
  assert.equal(opCommandLabel(null), "Операция");

  assert.equal(formatBytes(512), "512 Б");
  assert.equal(formatBytes(2048), "2.0 КиБ");
  assert.equal(formatBytes(2 * 1024 * 1024), "2.00 МиБ");

  for (const key of [
    "Журнал операций",
    "Каскадное закрытие",
    "Отмена операции",
    "Оставить текущее состояние",
    "Отменить операцию",
    "Очистить старые версии",
    "Отсоединить старый журнал",
    "Незавершённые инциденты (INCOMPLETE)",
  ]) {
    assert.ok(typeof enMessages[key] === "string" && enMessages[key].length > 0, key);
  }
});

test("showOpsPanel handles empty, list/detail/diff pagination, undo apply, pending history, conflicts, keep_current, detach, and GC", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#ops"});
  try {
    const view = doc.createElement("main");
    doc.body.append(view);
    const navigated = [];
    const pinned = [];

    // 1. Empty state + fetch error recovery
    await showOpsPanel(view, new URLSearchParams(), {
      go: href => navigated.push(href),
      pin: url => pinned.push(url),
      api: async path => {
        if (path.startsWith("ops?")) throw new Error("DB error");
        return {};
      },
    });
    assert.ok(view.textContent.includes("DB error"));

    // 2. Populated listing + INCOMPLETE incident + bindingMismatch + detail/diff pagination + undo apply
    const opsItems = [
      {
        opId: "op-1",
        seq: 5,
        status: "COMMITTED",
        command: "close_with_cascade",
        interface: "web",
        targetKind: "project",
        targetId: "proj-1",
        createdAt: "2026-12-20T10:00:00Z",
        committedAt: "2026-12-20T10:00:01Z",
        summary: {entryCount: 2},
        entries: [{action: "update", relPath: "Projects/P.md", pairedPath: "Settings/State/projects/proj-1.json"}],
      },
      {
        opId: "op-inc",
        seq: 4,
        status: "INCOMPLETE",
        command: "close_with_cascade",
        interface: "cli",
        targetKind: "task",
        targetId: "task-9",
        createdAt: "2026-12-20T09:00:00Z",
      },
    ];
    let recoveryState = {
      needsRecovery: true,
      pendingJournal: true,
      bindingMismatch: true,
      dbError: null,
      previewRevision: "rec-rev-1",
      prepared: [{opId: "op-prep"}],
      incomplete: [opsItems[1]],
      unresolvedIncompleteCount: 1,
      foreignReceipts: [{relPath: "Settings/State/op_receipts/abc.json"}],
    };
    let undoMode = "ok";
    const calls = [];
    const api = async (path, body) => {
      calls.push({path, body});
      if (path.startsWith("ops?")) {
        return {items: opsItems, total: 25, truncated: true};
      }
      if (path === "ops/recover" && body?.apply === false) return recoveryState;
      if (path === "ops/recover" && body?.apply === true) {
        return {conflictError: null, actionsTaken: [{opId: "op-prep", action: "finalized_committed"}]};
      }
      if (path === "ops/recover" && body?.resolution === "keep_current") {
        recoveryState = {...recoveryState, incomplete: [], unresolvedIncompleteCount: 0, needsRecovery: false};
        return {resolved: {opId: body.opId, resolution: "keep_current"}};
      }
      if (path === "ops/detach") {
        return {exists: true, operationCount: 2, archivedPath: "/tmp/old.sqlite3", detached: Boolean(body?.apply)};
      }
      if (path === "ops/gc" && !body?.applyRevision) {
        return {totalOperations: 2100, protectedCount: 2000, pruneCount: 100, freedLogicalBytes: 4096, budgetExceeded: true, previewRevision: "gc-rev-1"};
      }
      if (path === "ops/gc" && body?.applyRevision) {
        return {totalOperations: 2000, protectedCount: 2000, pruneCount: 0, prunedCount: 100, freedLogicalBytes: 0, budgetExceeded: false};
      }
      if (path.startsWith("ops/show?")) {
        const u = new URLSearchParams(path.split("?")[1]);
        const off = Number(u.get("offset") || "0");
        return {
          operation: opsItems[0],
          canUndo: undoMode !== "conflict",
          previewRevision: "undo-rev-1",
          conflicts: undoMode === "conflict" ? [{code: "file_modified", relPath: "Projects/P.md", message: "Изменён"}] : [],
          diff: {
            suppressed: false,
            text: off === 0 ? "--- a/Projects/P.md\n+++ b/Projects/P.md\n" : "@@ chunk 2 @@\n",
            offset: off,
            nextOffset: off + 16384,
            truncated: off === 0,
          },
        };
      }
      if (path === "ops/undo" && !body?.applyRevision) {
        if (undoMode === "conflict") {
          return {canUndo: false, conflicts: [{code: "file_modified", relPath: "Projects/P.md", message: "Изменён"}]};
        }
        return {canUndo: true, previewRevision: "undo-rev-1", entryCount: 2};
      }
      if (path === "ops/undo" && body?.applyRevision) {
        if (undoMode === "pending") {
          return {status: "applied_pending_history", appliedPendingHistory: true, opId: "op-undo-p", warning: "Журнал не подтвердил"};
        }
        if (undoMode === "error") {
          throw new Error("Undo 409 conflict");
        }
        return {undone: true, opId: "op-undo-1", status: "COMMITTED"};
      }
      return {};
    };

    await showOpsPanel(view, new URLSearchParams({opId: "op-1"}), {
      go: href => navigated.push(href),
      pin: url => pinned.push(url),
      api,
    });
    assert.ok(pinned.includes("#ops?opId=op-1"));
    assert.ok(view.querySelector(".ops-detail"));
    assert.ok(view.querySelector(".ops-diff"));
    assert.ok(view.querySelector(".pager"));

    // Load more diff chunk
    const moreBtn = [...view.querySelectorAll("button")].find(b => b.textContent.includes("Показать ещё"));
    assert.ok(moreBtn);
    moreBtn.click();
    await flush();
    assert.ok(view.querySelector(".ops-diff").textContent.includes("chunk 2"));

    // Detach preview + apply
    const detachPrevBtn = [...view.querySelectorAll("button")].find(b => b.textContent.includes("Проверить отсоединение"));
    detachPrevBtn.click();
    await flush();
    assert.ok(view.textContent.includes("/tmp/old.sqlite3"));

    const detachApplyBtn = [...view.querySelectorAll("button")].find(b => b.textContent.includes("Отсоединить старый журнал"));
    detachApplyBtn.click();
    await flush();
    assert.ok(view.textContent.includes("Прежний журнал перенесён в архив"));

    // GC preview + apply
    const gcBtn = [...view.querySelectorAll("button")].find(b => b.textContent.includes("Оценить очистку"));
    gcBtn.click();
    await flush();
    assert.ok(view.textContent.includes("4.0 КиБ"));
    assert.ok(view.textContent.includes("Защищённый набор превышает"));

    const applyGcBtn = [...view.querySelectorAll("button")].find(b => b.textContent.includes("Очистить старые версии"));
    applyGcBtn.click();
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("Очистка журнала выполнена"));

    // Recover apply
    const recoverBtn = [...view.querySelectorAll("button")].find(b => b.textContent.includes("Проверить и восстановить"));
    recoverBtn.click();
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("Проверка и восстановление выполнены"));

    // keep_current submit
    const incForm = view.querySelector(".ops-incident-form");
    assert.ok(incForm);
    incForm.dispatchEvent({type: "submit"});
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("keep_current"));

    // Undo apply -> ok
    const undoBtn = [...view.querySelectorAll("button")].find(b => b.textContent === "Отменить операцию");
    undoBtn.click();
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("op-undo-1"));

    // Undo apply -> applied_pending_history
    undoMode = "pending";
    const undoBtn2 = [...view.querySelectorAll("button")].find(b => b.textContent === "Отменить операцию");
    undoBtn2.click();
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("журнал ожидает фиксации"));

    // Undo apply -> error banner
    undoMode = "error";
    const undoBtn3 = [...view.querySelectorAll("button")].find(b => b.textContent === "Отменить операцию");
    undoBtn3.click();
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("Undo 409 conflict"));

    // Conflict view
    undoMode = "conflict";
    await showOpsPanel(view, new URLSearchParams({opId: "op-1"}), {go: href => navigated.push(href), pin: () => {}, api});
    assert.ok(view.querySelector(".ops-conflicts"));

    // Close detail navigates to #ops
    const hideBtn = [...view.querySelectorAll("button")].find(b => b.textContent === "Скрыть детали");
    hideBtn.click();
    assert.equal(navigated.at(-1), "#ops");

    // systemPage routes #ops and #check?view=ops to Ops panel
    const sysView = doc.createElement("main");
    await systemPage(sysView, "ops", new URLSearchParams(), {api, go: () => {}, pin: () => {}});
    assert.ok(sysView.querySelector(".ops-history"));
    const sysView2 = doc.createElement("main");
    await systemPage(sysView2, "check", new URLSearchParams({view: "ops"}), {api, go: () => {}, pin: () => {}});
    assert.ok(sysView2.querySelector(".ops-history"));
  } finally {
    cleanup();
  }
});

test("overview-attention and vault-check surface op_log alerts, read errors, and #ops links", async () => {
  const cleanSync = {version: 1, complete: true, anomalies: 0, conflicts: 0, damaged: 0, orphans: 0, drift: 0, uncertain: 0, incompleteFields: []};
  const base = {
    inboxNew: 0,
    inboxQuestions: 0,
    ganttFeedback: 0,
    upcoming: [],
    lastCheck: {snapshot: "s1", status: "ok", scope: "vault", issuesTotal: 0, sync: cleanSync},
    snapshotReadError: null,
  };

  // readError blocks calm and renders alert
  const errModel = buildAttentionModel({...base, ops: {readError: "Corrupt sqlite"}});
  assert.equal(errModel.calm, false);
  assert.equal(errModel.opsStatus.state, "read_error");

  // needsRecovery adds ops_recovery signal and blocks calm
  const recModel = buildAttentionModel({
    ...base,
    ops: {needsRecovery: true, unresolvedIncompleteCount: 1, preparedCount: 1, foreignReceiptCount: 0, items: []},
  });
  assert.equal(recModel.calm, false);
  assert.ok(recModel.signals.some(s => s.kind === "ops_recovery" && s.href === "#ops"));

  const ui = makeUI({});
  const panelOk = renderOverviewAttention(ui, async url => {
    if (url === "overview/attention") return base;
    return {
      items: [{opId: "op-9", seq: 9, command: "close_with_cascade", status: "COMMITTED"}],
      needsRecovery: false,
    };
  });
  await flush();
  assert.ok(panelOk.querySelector(".attention-ops"));
  assert.ok(panelOk.querySelector('a[href="#ops?opId=op-9"]'));

  const panel403 = renderOverviewAttention(ui, async url => {
    if (url === "overview/attention") return base;
    const err = new Error("Forbidden");
    err.status = 403;
    throw err;
  });
  await flush();
  assert.equal(panel403.querySelector(".attention-ops-alert"), null);
  assert.ok(panel403.querySelector(".attention-calm"));

  const panel500 = renderOverviewAttention(ui, async url => {
    if (url === "overview/attention") return base;
    const err = new Error("Local journal corrupt");
    err.status = 500;
    throw err;
  });
  await flush();
  assert.ok(panel500.querySelector(".attention-ops-alert"));
  assert.equal(panel500.querySelector(".attention-calm"), null);

  // vault-check shows .vault-check-ops on op_log.* issues/warnings
  const vcView = makeElement("main");
  await showVaultCheck(vcView, new URLSearchParams(), {
    node: makeElement,
    section: () => makeElement("section"),
    pageHead: (...items) => makeElement("div", "head", String(items.length)),
    button: (label, cls, action) => Object.assign(makeElement("button", cls, label), {action}),
    link: (label, href) => Object.assign(makeElement("a", "", label), {href}),
    counted: n => String(n),
    rerun: () => {},
    pin: () => {},
    api: async () => ({
      status: "issues",
      scope: "vault",
      checkedAt: "2026-12-20T10:00:00Z",
      snapshot: "s-ops",
      sync: cleanSync,
      checked: {cards: 1, receipts: 0, originals: 0, rules: 0},
      issues: {items: [{code: "op_log.incomplete", path: "Settings/State/op_receipts", line: 0, message: "Незавершённая операция"}], total: 1, truncated: false},
      warnings: [{code: "op_log.foreign_receipt", path: "Settings/State/op_receipts/aa.json", line: 0, message: "Чужая метка"}],
    }),
  });
  const opsNotice = vcView.querySelector(".vault-check-ops");
  assert.ok(opsNotice);
  assert.ok(opsNotice.querySelector('a[href="#ops"]'));
});
