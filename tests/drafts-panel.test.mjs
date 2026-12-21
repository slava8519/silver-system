import assert from "node:assert/strict";
import test from "node:test";

import {enMessages} from "../second_brain/web/shared/i18n.js";
import {
  commitDraft,
  discardDraft,
  fetchDraftDiff,
  fetchDrafts,
  resolveDraftItem,
  validateDraft,
} from "../second_brain/web/shared/api.js";
import {
  draftGanttHref,
  draftInboxBadges,
  draftKindLabel,
  draftStatusInfo,
  showDraftsPanel,
} from "../second_brain/web/overview/drafts-panel.js";
import {buildAttentionModel, renderOverviewAttention} from "../second_brain/web/overview/overview-attention.js";
import {systemPage} from "../second_brain/web/app/system-pages.js";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";

async function flush() {
  await new Promise(resolve => setTimeout(resolve, 10));
}

test("draftStatusInfo, draftKindLabel, draftGanttHref, and EN translations cover all variants", () => {
  assert.deepEqual(draftStatusInfo("open"), {label: "Открыт", tone: "is-info"});
  assert.deepEqual(draftStatusInfo("validated"), {label: "Проверен", tone: "is-ok"});
  assert.deepEqual(draftStatusInfo("conflicted"), {label: "Конфликт", tone: "is-danger"});
  assert.deepEqual(draftStatusInfo("committing"), {label: "Применяется", tone: "is-warn"});
  assert.deepEqual(draftStatusInfo("committed"), {label: "Применён", tone: "is-ok"});
  assert.deepEqual(draftStatusInfo("discarded"), {label: "Отклонён", tone: "is-info"});
  assert.deepEqual(draftStatusInfo("other"), {label: "other", tone: "is-info"});
  assert.deepEqual(draftStatusInfo(""), {label: "Неизвестно", tone: "is-info"});

  assert.equal(draftKindLabel({kind: "weekly_review"}), "Недельный обзор");
  assert.equal(draftKindLabel({kind: "inbox_batch"}), "Пакет Входящих");
  assert.equal(draftKindLabel({kind: "custom_kind"}), "custom_kind");
  assert.equal(draftKindLabel(null), "Черновик");

  assert.deepEqual(
    draftInboxBadges({kind: "inbox_batch"}, {windows: [[1, 10], [11, 20]], archiveCopy: true}),
    ["2 окна", "Архив: Archive/Inbox"],
  );
  assert.deepEqual(
    draftInboxBadges({kind: "inbox_batch"}, {windows: [[1, 5]], archiveCopy: false}),
    ["1 окно", "Архив: только оригинал"],
  );
  assert.deepEqual(draftInboxBadges({kind: "inbox_batch", redacted: true}, {windows: [[1, 5]], archiveCopy: true}), []);
  assert.deepEqual(draftInboxBadges({kind: "weekly_review"}, {planId: "p1"}), []);

  assert.equal(draftGanttHref(null), "");
  assert.equal(draftGanttHref({start: "2026-12-14"}), "");
  assert.equal(draftGanttHref({planId: "plan/1"}), "#plan/plan%2F1?tab=report");
  assert.equal(
    draftGanttHref({planId: "plan-q4", start: "2026-12-14", end: "2026-12-20"}),
    "#plan/plan-q4?tab=report&asOf=2026-12-20&start=2026-12-14",
  );

  for (const key of [
    "Черновики на проверке",
    "Черновики на проверке недоступны",
    "Не удалось прочитать ожидающие черновики.",
    "Открыть черновики",
    "Конфликты: ",
    "Проверить черновик",
    "Одобрить и применить",
    "Отклонить черновик",
    "Открыть отчёт плана в Ганте",
    "Требуется сеанс владельца",
    "Обновить сравнение",
    "Изменения применены, журнал ожидает фиксации",
    "Пакет Входящих",
    "Архив: Archive/Inbox",
    "Архив: только оригинал",
  ]) {
    assert.ok(typeof enMessages[key] === "string" && enMessages[key].length > 0, key);
    assert.doesNotMatch(enMessages[key], /[а-яё]/i, key);
  }
});

test("shared/api draft helpers build expected endpoints and payloads", async () => {
  const calls = [];
  const fakeSend = async (path, payload) => {
    calls.push({path, payload});
    return {ok: true};
  };

  await fetchDrafts({limit: 10, offset: 20, status: "validated", kind: "weekly_review"}, fakeSend);
  assert.equal(calls[0].path, "drafts?limit=10&offset=20&status=validated&kind=weekly_review");
  assert.equal(calls[0].payload, undefined);

  await fetchDraftDiff({draftId: "d-1", generation: 2, limit: 5, offset: 1, diffLimit: 1024, diffOffset: 512}, fakeSend);
  assert.equal(calls[1].path, "drafts/diff?draftId=d-1&limit=5&offset=1&diffLimit=1024&diffOffset=512&generation=2");

  await fetchDraftDiff({draftId: "d-2"}, fakeSend);
  assert.equal(calls[2].path, "drafts/diff?draftId=d-2&limit=20&offset=0&diffLimit=16384&diffOffset=0");

  await validateDraft({draftId: "d-1", generation: 2}, fakeSend);
  assert.deepEqual(calls[3], {path: "drafts/validate", payload: {persist: true, draftId: "d-1", generation: 2}});

  await commitDraft({draftId: "d-1", reviewRevision: "rev-1"}, fakeSend);
  assert.equal(calls[4].path, "drafts/commit");
  assert.equal(calls[4].payload.draftId, "d-1");
  assert.equal(calls[4].payload.reviewRevision, "rev-1");
  assert.ok(calls[4].payload.requestId.startsWith("draft-commit-"));

  await discardDraft({draftId: "d-1", reviewRevision: "rev-1", reason: "outdated"}, fakeSend);
  assert.deepEqual(calls[5], {path: "drafts/discard", payload: {reason: "outdated", draftId: "d-1", reviewRevision: "rev-1"}});

  await resolveDraftItem({draftId: "d-1", itemId: "it-1", status: "dismissed"}, fakeSend);
  assert.deepEqual(calls[6], {path: "drafts/resolve-item", payload: {status: "dismissed", resolution: {}, draftId: "d-1", itemId: "it-1"}});
});

test("overview-attention surfaces pendingDrafts counts, separate conflicts, and draftReadError warnings", async () => {
  const cleanSync = {version: 1, complete: true, anomalies: 0, conflicts: 0, damaged: 0, orphans: 0, drift: 0, uncertain: 0, incompleteFields: []};
  const base = {
    inboxNew: 0,
    inboxQuestions: 0,
    ganttFeedback: 0,
    upcoming: [],
    lastCheck: {snapshot: "s1", status: "ok", scope: "vault", issuesTotal: 0, sync: cleanSync},
    snapshotReadError: null,
  };

  // Empty pendingDrafts keeps calm === true
  const emptyModel = buildAttentionModel({...base, pendingDrafts: {count: 0, conflicts: 0, draftReadError: null, items: []}});
  assert.equal(emptyModel.calm, true);
  assert.equal(emptyModel.signals.some(s => s.kind === "drafts"), false);

  // Active pendingDrafts with conflicts blocks calm, adds #drafts signal, and renders conflict badge
  const pendingPayload = {
    ...base,
    pendingDrafts: {
      count: 2,
      conflicts: 1,
      draftReadError: null,
      items: [
        {draftId: "d-1", kind: "weekly_review", status: "conflicted", generation: 1, summary: "Недельный обзор W50"},
        {draftId: "d-2", kind: "weekly_review", status: "validated", generation: 1, summary: "Недельный обзор W51"},
      ],
    },
  };
  const pendingModel = buildAttentionModel(pendingPayload);
  assert.equal(pendingModel.calm, false);
  assert.ok(pendingModel.signals.some(s => s.kind === "drafts" && s.count === 2 && s.href === "#drafts"));

  const ui = makeUI({});
  const panelPending = renderOverviewAttention(ui, async url => (url === "overview/attention" ? pendingPayload : {items: []}));
  await flush();
  assert.ok(panelPending.querySelector('a.attention-signal[href="#drafts"]'));
  assert.ok(panelPending.querySelector(".attention-linked-badge.is-warn")?.textContent.includes("Конфликты: 1"));
  assert.ok(panelPending.querySelector('a[href="#drafts?draftId=d-1"]'));
  assert.equal(panelPending.querySelector(".attention-calm"), null);

  // draftReadError blocks calm and renders explicit warning
  const errPayload = {
    ...base,
    incompleteFields: ["pendingDrafts"],
    pendingDrafts: {count: null, conflicts: null, draftReadError: "Ошибка чтения базы черновиков", items: []},
  };
  const errModel = buildAttentionModel(errPayload);
  assert.equal(errModel.calm, false);
  assert.equal(errModel.draftsStatus.state, "read_error");
  const panelErr = renderOverviewAttention(ui, async url => (url === "overview/attention" ? errPayload : {items: []}));
  await flush();
  assert.ok(panelErr.querySelector(".attention-ops-alert.is-warn")?.textContent.includes("Черновики на проверке недоступны"));
  assert.ok(panelErr.querySelector('.attention-ops-alert a[href="#drafts"]'));
  assert.equal(panelErr.querySelector(".attention-calm"), null);
});

test("showDraftsPanel handles errors, 403, listing pagination, diff paging, dynamic Gantt link, resolve-item, validate, commit (200/202/409/403), and discard", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#drafts"});
  try {
    const view = doc.createElement("main");
    doc.body.append(view);
    const navigated = [];
    const pinned = [];

    // 1. 403 on listing prompts owner session
    await showDraftsPanel(view, new URLSearchParams(), {
      go: href => navigated.push(href),
      pin: url => pinned.push(url),
      api: async () => {
        const err = new Error("Owner session required");
        err.status = 403;
        throw err;
      },
    });
    assert.ok(view.textContent.includes("авторизованном сеансе владельца"));

    // 2. Populated listing + entries pagination + diff paging + dynamic Gantt link + actions
    let draftStatus = "open";
    let reviewItemStatus = "open";
    let commitMode = "ok";
    let discardMode = "ok";
    let validateMode = "ok";
    let diffSuppressed = false;
    const calls = [];

    const draftItems = [
      {
        draftId: "d-weekly",
        kind: "weekly_review",
        status: "open",
        generation: 1,
        intent: "Подготовить обзор W51",
        summary: "Недельный обзор W51",
        targetKey: "issue-w51",
        approvalMode: "owner_review",
        private: false,
        updatedAt: "2026-12-20T12:00:00Z",
        scope: {planId: "plan-q4", start: "2026-12-14", end: "2026-12-20"},
      },
      {
        draftId: "d-done",
        kind: "weekly_review",
        status: "committed",
        generation: 1,
        intent: "Прошлый обзор",
        approvalMode: "interactive",
        private: false,
        updatedAt: "2026-12-13T12:00:00Z",
        committedOpId: "op-77",
      },
    ];

    const api = async (path, body) => {
      calls.push({path, body});
      if (path.startsWith("drafts?")) {
        const items = draftItems.map((it, idx) => (idx === 0 ? {...it, status: draftStatus} : it));
        return {items, total: 25, limit: 20, offset: 0, truncated: true};
      }
      if (path.startsWith("drafts/diff?")) {
        const q = new URLSearchParams(path.split("?")[1]);
        const eOff = Number(q.get("offset") || "0");
        const dOff = Number(q.get("diffOffset") || "0");
        return {
          draftId: "d-weekly",
          generation: 1,
          status: draftStatus,
          approvalMode: "owner_review",
          ownerReviewRequired: true,
          private: diffSuppressed,
          redacted: diffSuppressed,
          manifestSha256: "sha-1",
          reviewRevision: "rev-1",
          entries: [
            eOff === 0
              ? {relPath: "Reports/Collections/W51.md", action: "create", recordKind: "weekly_review", redacted: false}
              : {relPath: "Reports/Collections/W51-extra.md", action: "update", recordKind: "weekly_review", redacted: true},
          ],
          total: 25,
          truncated: eOff === 0,
          limit: 20,
          offset: eOff,
          nextOffset: eOff === 0 ? 20 : null,
          diff: diffSuppressed
            ? {suppressed: true, reason: "Содержимое скрыто политикой приватности.", text: "", offset: 0, nextOffset: 0, limit: 16384, total: 0, truncated: false}
            : {
                suppressed: false,
                text: dOff === 0 ? "--- /dev/null\n+++ b/Reports/Collections/W51.md\n" : "@@ chunk 2 @@\n+line\n",
                offset: dOff,
                nextOffset: dOff + 16384,
                limit: 16384,
                total: 32768,
                truncated: dOff === 0,
              },
          conflicts: validateMode === "conflict" ? [{code: "target_exists", relPath: "Reports/Collections/W51.md", message: "Файл уже создан"}] : [],
          externalConflicts: validateMode === "conflict" ? [{code: "target_exists", relPath: "Reports/Collections/W51.md", message: "Файл уже создан"}] : [],
          warnings: [{itemId: "w-1", title: "Уточните дату"}],
          reviewItems: [{itemId: "ri-1", itemKind: "question", status: reviewItemStatus, title: "Подтвердить источник"}],
        };
      }
      if (path === "drafts/resolve-item") {
        reviewItemStatus = body.status;
        return {resolved: true, itemId: body.itemId, status: body.status};
      }
      if (path === "drafts/validate") {
        if (validateMode === "conflict") {
          draftStatus = "conflicted";
          return {ok: false, status: "conflicted", conflicts: [{code: "target_exists", message: "Файл уже создан"}]};
        }
        draftStatus = "validated";
        return {ok: true, status: "validated", conflicts: []};
      }
      if (path === "drafts/commit") {
        if (commitMode === "409") {
          const err = new Error("reviewRevision устарела");
          err.status = 409;
          throw err;
        }
        if (commitMode === "403") {
          const err = new Error("owner_review_required");
          err.status = 403;
          throw err;
        }
        if (commitMode === "202") {
          draftStatus = "committed";
          return {
            committed: true,
            status: "applied_pending_history",
            appliedPendingHistory: true,
            opId: "op-pending-1",
            warning: "Журнал не подтвердил фиксацию",
          };
        }
        draftStatus = "committed";
        return {committed: true, status: "committed", opId: "op-99", searchWarning: ""};
      }
      if (path === "drafts/discard") {
        if (discardMode === "409") {
          const err = new Error("Поколение изменилось");
          err.status = 409;
          throw err;
        }
        draftStatus = "discarded";
        return {discarded: true, status: "discarded"};
      }
      return {};
    };

    await showDraftsPanel(view, new URLSearchParams({draftId: "d-weekly", generation: "1"}), {
      go: href => navigated.push(href),
      pin: url => pinned.push(url),
      api,
    });
    assert.ok(pinned.includes("#drafts?draftId=d-weekly"));
    assert.ok(view.querySelector(".draft-gantt-link a")?.href === "#plan/plan-q4?tab=report&asOf=2026-12-20&start=2026-12-14");
    assert.ok(view.querySelector('a[href="#ops?opId=op-77"]'));
    assert.ok(view.querySelector(".draft-warnings").textContent.includes("Уточните дату"));

    // Diff chunk paging
    const moreDiffBtn = [...view.querySelectorAll("button")].find(b => b.textContent.includes("Показать ещё"));
    assert.ok(moreDiffBtn);
    moreDiffBtn.click();
    await flush();
    assert.ok(view.querySelector(".ops-diff").textContent.includes("chunk 2"));

    // Entries paging
    const nextEntriesBtn = [...view.querySelectorAll("button")].find(b => b.textContent === "Дальше");
    assert.ok(nextEntriesBtn);
    nextEntriesBtn.click();
    await flush();
    assert.ok(view.querySelector(".ops-entries").textContent.includes("W51-extra.md"));

    // Resolve review item
    const resolveBtn = [...view.querySelectorAll("button")].find(b => b.textContent === "Отметить решённым");
    assert.ok(resolveBtn);
    resolveBtn.click();
    await flush();
    assert.ok(calls.some(c => c.path === "drafts/resolve-item" && c.body.status === "resolved"));

    // Validate -> conflict, then ok
    validateMode = "conflict";
    const valBtn1 = [...view.querySelectorAll("button")].find(b => b.textContent === "Проверить черновик");
    valBtn1.click();
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("Проверка выявила конфликты"));
    assert.ok(view.querySelector(".ops-conflicts").textContent.includes("target_exists"));

    validateMode = "ok";
    const valBtn2 = [...view.querySelectorAll("button")].find(b => b.textContent === "Проверить черновик");
    valBtn2.click();
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("Черновик проверен"));

    // Commit -> 409 shows refresh diff button and reloads when clicked
    commitMode = "409";
    const commitBtn409 = [...view.querySelectorAll("button")].find(b => b.textContent === "Одобрить и применить");
    assert.equal(commitBtn409.disabled, false);
    commitBtn409.click();
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("reviewRevision устарела"));
    const refreshDiffBtn = [...view.querySelectorAll(".ops-banner-host button")].find(b => b.textContent === "Обновить сравнение");
    assert.ok(refreshDiffBtn);
    refreshDiffBtn.click();
    await flush();

    // Commit -> 403 shows owner-session prompt
    commitMode = "403";
    const commitBtn403 = [...view.querySelectorAll("button")].find(b => b.textContent === "Одобрить и применить");
    commitBtn403.click();
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("Требуется сеанс владельца"));

    // Commit -> 202 applied_pending_history warning banner
    commitMode = "202";
    const commitBtn202 = [...view.querySelectorAll("button")].find(b => b.textContent === "Одобрить и применить");
    commitBtn202.click();
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("журнал ожидает фиксации"));
    assert.ok(view.querySelector('.ops-banner-host a[href="#ops?opId=op-pending-1"]'));

    // Reset to validated and test 200 commit
    draftStatus = "validated";
    commitMode = "ok";
    await showDraftsPanel(view, new URLSearchParams({draftId: "d-weekly"}), {go: href => navigated.push(href), pin: () => {}, api});
    const commitBtnOk = [...view.querySelectorAll("button")].find(b => b.textContent === "Одобрить и применить");
    commitBtnOk.click();
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("Черновик применён"));
    assert.ok(calls.some(c => c.path === "drafts/commit" && c.body.reviewRevision === "rev-1" && c.body.requestId.startsWith("draft-commit-")));

    // Reset to open and test discard + suppressed diff
    draftStatus = "open";
    diffSuppressed = true;
    await showDraftsPanel(view, new URLSearchParams({draftId: "d-weekly"}), {go: href => navigated.push(href), pin: () => {}, api});
    assert.ok(view.textContent.includes("Содержимое скрыто политикой приватности"));
    const form = view.querySelector(".draft-discard-form");
    form.querySelector('input[name="reason"]').value = "Неактуально";
    form.dispatchEvent({type: "submit"});
    await flush();
    assert.ok(view.querySelector(".ops-banner-host").textContent.includes("Черновик отклонён"));
    assert.ok(calls.some(c => c.path === "drafts/discard" && c.body.reason === "Неактуально" && c.body.reviewRevision === "rev-1"));

    // Close detail navigates to #drafts
    const hideBtn = [...view.querySelectorAll("button")].find(b => b.textContent === "Скрыть детали");
    hideBtn.click();
    assert.equal(navigated.at(-1), "#drafts");

    // 3. Committed draft detail with empty diff & committedOpId link + dismiss review item + entries onPrev
    draftStatus = "committed";
    diffSuppressed = false;
    await showDraftsPanel(view, new URLSearchParams({draftId: "d-done"}), {
      go: href => navigated.push(href),
      pin: () => {},
      api: async path => {
        if (path.startsWith("drafts?")) {
          return {items: draftItems, total: 2, limit: 20, offset: 0, truncated: false};
        }
        if (path.startsWith("drafts/diff?")) {
          return {
            draftId: "d-done",
            generation: 1,
            status: "committed",
            approvalMode: "interactive",
            ownerReviewRequired: false,
            entries: [],
            total: 0,
            truncated: false,
            diff: {suppressed: false, text: "", offset: 0, nextOffset: 0, limit: 16384, total: 0, truncated: false},
            conflicts: [],
            warnings: [],
            reviewItems: [],
          };
        }
        return {};
      },
    });
    assert.ok(view.textContent.includes("Текстовых отличий нет."));
    assert.ok(view.querySelector('.draft-actions a[href="#ops?opId=op-77"]'));

    // 4. Generic network error on listing & diff error + dismiss item on open draft
    await showDraftsPanel(view, new URLSearchParams(), {
      go: () => {},
      pin: () => {},
      api: async () => { throw new Error("Network down"); },
    });
    assert.ok(view.textContent.includes("Network down"));

    await showDraftsPanel(view, new URLSearchParams({draftId: "d-weekly", offset: "20"}), {
      go: () => {},
      pin: () => {},
      api: async (path, body) => {
        if (path.startsWith("drafts?")) return {items: draftItems, total: 25, limit: 20, offset: 20, truncated: false};
        if (path.startsWith("drafts/diff?")) throw new Error("Diff unavailable");
        if (path === "drafts/resolve-item") return {resolved: true, status: body.status};
        return {};
      },
    });
    assert.ok(view.querySelector(".ops-banner-host")?.textContent.includes("Diff unavailable") || view.textContent.includes("Diff unavailable"));
    assert.ok(view.querySelector('.pager a[href="#drafts?draftId=d-weekly"]'));

    // systemPage routes #drafts to Drafts panel (including inbox_batch window/archive badges)
    const sysView = doc.createElement("main");
    await systemPage(sysView, "drafts", new URLSearchParams({draftId: "d-inbox"}), {
      go: () => {},
      pin: () => {},
      api: async path => {
        if (path.startsWith("drafts?")) {
          return {
            items: [{
              draftId: "d-inbox",
              kind: "inbox_batch",
              status: "validated",
              generation: 2,
              intent: "Пакет Inbox: note.md",
              approvalMode: "owner_review",
              private: false,
              updatedAt: "2026-12-21T08:00:00Z",
              scope: {path: "Inbox/note.md", windows: [[1, 10], [11, 20]], archiveCopy: false},
            }],
            total: 1,
            limit: 20,
            offset: 0,
            truncated: false,
          };
        }
        if (path.startsWith("drafts/diff?")) {
          return {
            draftId: "d-inbox",
            kind: "inbox_batch",
            generation: 2,
            status: "validated",
            approvalMode: "owner_review",
            ownerReviewRequired: true,
            reviewRevision: "rev-inbox",
            scope: {path: "Inbox/note.md", windows: [[1, 10], [11, 20]], archiveCopy: false},
            entries: [
              {relPath: "Inbox/note.md", action: "delete", recordKind: "inbox_item"},
              {relPath: "Sources/Arrivals/abc.md", action: "create", recordKind: "inbox_arrival"},
            ],
            total: 2,
            truncated: false,
            limit: 20,
            offset: 0,
            diff: {suppressed: false, text: "--- a/Inbox/note.md\n+++ /dev/null\n", offset: 0, nextOffset: 34, limit: 16384, total: 34, truncated: false},
            conflicts: [],
            warnings: [],
            reviewItems: [],
          };
        }
        return {};
      },
    });
    assert.ok(sysView.textContent.includes("Черновики на проверке"));
    assert.ok(sysView.textContent.includes("Пакет Входящих"));
    assert.ok(sysView.textContent.includes("2 окна"));
    assert.ok(sysView.textContent.includes("Архив: только оригинал"));
  } finally {
    cleanup();
  }
});
