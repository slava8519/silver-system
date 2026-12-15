import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {mountInboxActivity} from "../second_brain/web/overview/inbox-activity.js";
import {mountDirectionStates} from "../second_brain/web/overview/direction-states.js";
import {
  projectArchiveControl,
  projectEvents,
  projectUpdatesPanel,
} from "../second_brain/web/overview/project-updates.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("mountInboxActivity loads day groups, lazy-expands day items, guards stale filter generation, and retries errors", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let failFirst = false;
    let resolveSlowReport = null;
    let rejectSlowThread = null;
    const api = async endpoint => {
      if (failFirst) {
        failFirst = false;
        throw new Error("Сбой загрузки");
      }
      if (endpoint.includes("day=undated")) {
        return {
          items: [{kind: "attachment", title: "file.pdf", href: "/attachment/abc", path: "Inbox/file.pdf"}],
          truncated: false,
        };
      }
      if (endpoint.includes("kind=report")) {
        return new Promise(resolve => { resolveSlowReport = resolve; });
      }
      if (endpoint.includes("kind=thread")) {
        return new Promise((_, reject) => { rejectSlowThread = reject; });
      }
      if (endpoint.includes("kind=meeting")) {
        return {items: [], total: 0, truncated: false};
      }
      return {
        latestMeeting: {meetingDate: "2026-12-01", title: "Синк", href: "#inbox?path=Inbox/sync.md"},
        items: [{day: null, kinds: {attachment: 1}, example: "file.pdf"}],
        total: 1,
        truncated: false,
      };
    };
    const ui = makeUI(doc, {api});
    const panel = doc.createElement("section");
    panel.append(ui.node("h2", "work-heading", "Последние входящие"));
    doc.body.append(panel);

    await mountInboxActivity(panel, ui);
    assert.ok(panel.querySelector(".arrival-latest").textAll().includes("Синк"));
    const dayRow = panel.querySelector("details.arrival-day");
    assert.ok(dayRow.textAll().includes("Дата поступления неизвестна"));

    dayRow.open = true;
    await dayRow.trigger("toggle");
    await new Promise(r => setTimeout(r, 10));
    const dlLink = dayRow.querySelector("a");
    assert.equal(dlLink.download, "");

    // Overlapping filter changes: slow "report" and slow "thread" error settle AFTER newer "meeting" response
    const select = panel.querySelector("select.arrival-filter");
    select.value = "report";
    select.dispatch("change");
    select.value = "thread";
    select.dispatch("change");
    select.value = "meeting";
    select.dispatch("change");
    await new Promise(r => setTimeout(r, 10));
    assert.ok(panel.querySelector('[role="status"]').textAll().includes("Входящих этого вида пока нет."));

    resolveSlowReport({
      latestMeeting: {meetingDate: "2026-12-02", title: "Устаревший отчёт", href: "#inbox?path=Inbox/stale.md"},
      items: [{day: "2026-11-30", kinds: {report: 1}, example: "stale-report.md"}],
      total: 1,
      truncated: true,
    });
    rejectSlowThread(new Error("Устаревшая ошибка"));
    await new Promise(r => setTimeout(r, 10));
    assert.equal(panel.querySelectorAll("details.arrival-day").length, 0);
    assert.equal(panel.querySelector(".arrival-latest").textAll(), "");
    assert.equal(panel.querySelector("button.arrival-more").hidden, true);
    const statusText = panel.querySelector('[role="status"]').textAll();
    assert.ok(statusText.includes("Входящих этого вида пока нет."));
    assert.equal(statusText.includes("Устаревшая ошибка"), false);

    // Error state shows retry button
    failFirst = true;
    select.value = "";
    select.dispatch("change");
    await new Promise(r => setTimeout(r, 10));
    const retry = panel.querySelector("button.arrival-more");
    assert.equal(retry.hidden, false);
    await retry.trigger("click");
    assert.equal(panel.querySelectorAll("details.arrival-day").length, 1);
  } finally {
    cleanup();
  }
});

test("mountDirectionStates renders direction cards, cross-record briefs, pagination, and empty/error states", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let offsetCalls = [];
    const api = async endpoint => {
      const q = new URLSearchParams(endpoint.split("?")[1]);
      const off = Number(q.get("offset"));
      offsetCalls.push(off);
      if (off === 0) {
        return {
          total: 2,
          truncated: true,
          items: [
            {
              id: "d1", title: "ИТ", projectCount: 2, taskCount: 3, deskCount: 1,
              briefTotal: 2,
              briefs: [{record: {id: "p1", title: "Маяк"}, text: "В работе", source: null}],
              latest: {date: "2026-12-01", text: "Релиз", record: {id: "d1", title: "ИТ"}, source: {href: "#record/d1", path: "D.md", line: 10}},
              sameDay: [],
              sameDayTotal: 3,
              hasUndated: false,
            },
          ],
        };
      }
      return {
        total: 2,
        truncated: false,
        items: [{id: "d2", title: "Пустое", briefs: [], latest: null, hasUndated: false, deskCount: 0}],
      };
    };
    const ui = makeUI(doc, {api});
    const panel = doc.createElement("details");
    panel.open = true;
    doc.body.append(panel);

    await mountDirectionStates(panel, ui);
    assert.ok(panel.textAll().includes("Источник недоступен"));
    assert.ok(panel.textAll().includes("Показано 1 из 4 событий за дату."));
    const more = panel.querySelector("button.button-secondary");
    assert.equal(more.hidden, false);
    await more.trigger("click");
    assert.deepEqual(offsetCalls, [0, 1]);
    assert.ok(panel.textAll().includes("Сводка и события пока не записаны."));
  } finally {
    cleanup();
  }
});

test("desk input survives closing the last item and remounts during an outstanding save in this workspace only", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let release, saves = 0;
    const api = async (_path, payload) => {
      if (payload.action === "add") await new Promise(resolve => { release = resolve; });
    };
    const project = {id: "p", type: "project", revision: "r1", projectUpdates: {
      desk: [{entryId: "e", text: "Сделано"}], events: [], total: 0,
    }};
    const mount = (card = project, request = api) => {
      const panel = projectUpdatesPanel(makeUI(doc, {api: request}), card, () => { saves++; });
      doc.body.replaceChildren(panel);
      return panel;
    };
    const initial = mount();
    const text = initial.querySelector(".stream-desk-form input");
    text.value = "Сверить дату и приложить протокол";
    text.dispatch("input");
    await initial.querySelector(".stream-desk-actions button").trigger("click");
    assert.equal(saves, 1);
    assert.equal(mount({...project, id: "another"}).querySelector(".stream-desk-form input").value, "");
    assert.equal(mount(project, async () => {}).querySelector(".stream-desk-form input").value, "");
    project.projectUpdates.desk = [];
    const form = mount().querySelector(".stream-desk-form");
    assert.equal(form?.querySelector("input").value, text.value);
    const pending = form.trigger("submit");
    assert.equal(form.querySelector("input").readOnly, true);
    const next = mount().querySelector(".stream-desk-form");
    assert.equal(next.querySelector("input").readOnly, true);
    release();
    await pending;
    assert.equal(saves, 2);
    assert.equal(next.querySelector("input").value, "");
    assert.equal(next.querySelector("input").readOnly, false);
    assert.equal(mount().querySelector(".stream-desk-form"), null);
  } finally { cleanup(); }
});

test("projectUpdatesPanel, projectEvents, projectArchiveControl, and briefEditor handle desk actions, pagination, archive apply, and 409 brief conflict", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const apiCalls = [];
    let briefConflict = true;
    const api = async (endpoint, payload) => {
      apiCalls.push({endpoint, payload});
      if (endpoint === "stream/desk") return {ok: true};
      if (endpoint.startsWith("project-updates?")) {
        return {
          revision: "rev-2",
          brief: {text: "Серверная сводка"},
          events: [{date: "2026-11-01", text: "Событие 2", sources: []}],
          total: 2,
        };
      }
      if (endpoint.startsWith("project-history/archive?")) {
        return {moved: 2, skippedLinks: 1, revision: "rev-1", asOf: "2026-12-01", archives: [{quarter: "2026-Q3", entries: 2}]};
      }
      if (endpoint === "project-history/archive") {
        return {applied: true};
      }
      if (endpoint === "project-brief") {
        if (briefConflict) {
          briefConflict = false;
          const err = new Error("Conflict");
          err.status = 409;
          throw err;
        }
        return {ok: true};
      }
      return {};
    };
    const ui = makeUI(doc, {api});
    const project = {
      id: "d1",
      type: "direction",
      title: "ИТ",
      path: "Directions/IT.md",
      vaultName: "V",
      revision: "rev-1",
      projectUpdates: {
        warnings: [],
        brief: {text: "Кратко", author: "manual", sources: [{path: "Sources/Originals/" + "a".repeat(64) + ".md", line: 4, href: "/original/" + "a".repeat(64)}]},
        desk: [{entryId: "e1", date: "2026-12-02", text: "Проверить логи"}],
        events: [{date: "2026-12-01", text: "Событие 1", sources: [{path: "Notes/N.md", line: 2, available: false, reviewRecordId: "n1"}]}],
        total: 2,
        archives: [{period: "2026-11", path: "Archive/DirectionHistory/2026-11.md"}],
      },
    };
    let afterSaves = 0;
    const panel = projectUpdatesPanel(ui, project, async () => { afterSaves += 1; });
    const arch = projectArchiveControl(ui, project, async () => { afterSaves += 1; });
    doc.body.append(panel, arch);

    // Desk add & close
    const deskForm = panel.querySelector("form.stream-desk-form");
    deskForm.querySelector("input").value = "Новая задача стола";
    await deskForm.trigger("submit");
    assert.ok(apiCalls.some(c => c.endpoint === "stream/desk" && c.payload.action === "add"));
    assert.equal(afterSaves, 1);

    await panel.querySelector(".stream-desk-actions button").trigger("click");
    assert.ok(apiCalls.some(c => c.endpoint === "stream/desk" && c.payload.action === "close" && c.payload.entryId === "e1"));

    // Events pagination notices revision mismatch when fresh revision !== project.revision
    const moreEvents = panel.querySelector(".project-history button.text-link");
    await moreEvents.trigger("click");
    assert.ok(panel.querySelector(".project-history .field-error").textContent.includes("Карточка изменилась"));

    // Archive preview + apply
    await arch.querySelector("button.button-secondary").trigger("click");
    assert.ok(arch.textAll().includes("2026-Q3"));
    await arch.querySelector("button.button-primary").trigger("click");
    assert.ok(apiCalls.some(c => c.endpoint === "project-history/archive" && c.payload?.id === "d1"));

    // Brief editor 409 conflict & retry
    panel.querySelector(".project-updates-heading button").click();
    assert.equal(editorDialogOpen(), true);
    const briefForm = doc.body.querySelector("form.project-brief-editor");
    await briefForm.trigger("submit");
    assert.ok(briefForm.textAll().includes("Серверная сводка"));
    await briefForm.trigger("submit");
    assert.equal(editorDialogOpen(), false);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("project bylines separate corrected AI wording, protected briefs, copies and service events", () => {
  const {doc, cleanup} = installDOM();
  try {
    const project = {id:"p", type:"project", path:"Projects/P.md", vaultName:"V", projectUpdates:{
      brief:{text:"Проверка.", author:"ai", protected:true, provenance:{corrected:true}},
      desk:[{text:"Заказать.", author:"ai", provenance:{copiedFrom:{recordId:"d"}}}],
      events:[{text:"Выделен проект.", author:"system"}], total:1
    }};
    const view = projectUpdatesPanel(makeUI(doc), project);
    assert.ok(view.textAll().includes("Сводка ИИ · Авторство исправлено · Защищено от автоматической замены"));
    assert.ok(view.textAll().includes("Запись ИИ · Копия из направления"));
    assert.ok(view.textAll().includes("Служебное событие"));
    assert.ok(!view.textAll().includes("Формулировка владельца"));
  } finally { cleanup(); }
});

test("projectEvents appends non-archived events cleanly when revision matches", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc, {
      api: async () => ({revision: "r1", events: [{date: "2026-10-01", text: "Второе"}], total: 2}),
    });
    const evEl = projectEvents(ui, {
      id: "p1", type: "project", vaultName: "V", path: "Projects/P.md", revision: "r1",
      projectUpdates: {events: [{date: "2026-10-02", text: "Первое"}], total: 2},
    });
    doc.body.append(evEl);
    await evEl.querySelector("button.text-link").trigger("click");
    assert.equal(evEl.querySelectorAll(".project-event-list > li").length, 2);
  } finally {
    cleanup();
  }
});
