import test from "node:test";
import assert from "node:assert/strict";
import {installDOM} from "./helpers/dom-fake.mjs";
import {
  CONTEXT_OPERATIONS,
  TARGET_KINDS,
  targetKey,
  sameTarget,
  buildTargetLabel,
  formatOperationsLabel,
  formatContextDateTime,
  toLocalDateTimeInput,
  fromLocalDateTimeInput,
  describeContextError,
  consequenceText,
  formatSnapshotSummary,
} from "../second_brain/web/personalization/context-labels.js";
import {
  buildCandidatesPayload,
  buildResolvePayload,
  renderSimulationOutcome,
  openContextSimulation,
} from "../second_brain/web/personalization/context-simulate.js";
import {
  buildSaveSkillPayload,
  buildSaveBindingPayload,
  buildSavePairPayload,
  buildForkPayload,
  collectExistingGroups,
  renderContextPreview,
  openContextEditor,
} from "../second_brain/web/personalization/context-editor.js";
import {
  buildTargetTitlesMap,
  filterContextItems,
  openContextDetail,
  renderContextProposalCard,
  mountContextPanel,
} from "../second_brain/web/personalization/context-panel.js";
import {proposalInbox} from "../second_brain/web/personalization/panel.js";
import {mcpSourceKeys} from "../second_brain/web/shared/environment.js";
import {
  splitDirectAndInherited,
  sourceScopeLabel,
  whenSummary,
  activeFlagLabel,
  mountTargetContextSkills,
} from "../second_brain/web/personalization/context-card.js";

const flush = () => new Promise(resolve => setTimeout(resolve, 0));

test("context-labels formats targets, operations, datetimes, and error codes", () => {
  assert.equal(CONTEXT_OPERATIONS.length, 7);
  assert.equal(TARGET_KINDS.length, 16);

  const p1 = {kind: "project", id: "p-1"};
  const s1 = {kind: "source", id: "env-1", sourceKey: "metrics"};
  const s2 = {kind: "source", id: "env-1", sourceKey: "logs"};
  const t1 = {kind: "report_template", id: "tpl", version: 2};

  assert.equal(targetKey({kind: "vault"}), "vault");
  assert.equal(targetKey(s1), "source:env-1:metrics");
  assert.equal(targetKey(t1), "report_template:tpl:2");
  assert.ok(sameTarget(p1, {kind: "project", id: "p-1"}));
  assert.equal(sameTarget(s1, s2), false);

  const map = new Map([["project:p-1", "Мобильный"], ["source:env-1:metrics", "Blue"]]);
  assert.equal(buildTargetLabel({kind: "vault"}), "Всё хранилище");
  assert.equal(buildTargetLabel(p1, map), "Проект · Мобильный");
  assert.equal(buildTargetLabel(s1, map), "Источник · Blue (metrics)");
  assert.equal(buildTargetLabel(t1, {"report_template:tpl:2": "Статус"}), "Шаблон отчёта · Статус v2");

  assert.equal(formatOperationsLabel(["*"]), "Все действия");
  assert.match(formatOperationsLabel(["analyze", "report"]), /Оценка и сравнение, Выпуск отчёта/);
  assert.equal(formatOperationsLabel([]), "—");

  const utc = "2026-06-01T12:30:00Z";
  assert.ok(formatContextDateTime(utc).length > 0);
  const localInput = toLocalDateTimeInput(utc);
  assert.match(localInput, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/);
  assert.equal(fromLocalDateTimeInput(localInput), utc);
  assert.equal(fromLocalDateTimeInput(""), null);

  assert.match(describeContextError({payload: {code: "stale_revision"}}), /Состояние изменилось/);
  assert.match(describeContextError({payload: {code: "over_budget"}}), /Превышен предел/);
  assert.match(describeContextError({status: 403}), /авторизованной сессии/);
  assert.match(describeContextError({status: 409}), /Конфликт/);
  assert.match(describeContextError({status: 400}), /Некорректные параметры/);
});

test("context-simulate builds queries, renders outcomes, and drives interactive dialog", async () => {
  const target = {kind: "project", id: "p-mobile"};
  const rev = "a".repeat(64);
  assert.deepEqual(buildCandidatesPayload({target, operation: "bad", purpose: "deliverable", offset: 8, revision: rev}), {
    target, operation: "analyze", audience: "owner", purpose: "deliverable", offset: 8, revision: rev,
  });
  assert.deepEqual(buildResolvePayload({target, operation: "report", purpose: "owner", revision: rev, votes: {b1: "yes"}}), {
    target, operation: "report", audience: "owner", purpose: "owner", revision: rev, votes: {b1: "yes"},
  });

  const {doc, cleanup} = installDOM();
  let session = null;
  try {
    const out = doc.createElement("div");
    const candMap = new Map([["b1", {title: "Релиз", version: 2}]]);
    renderSimulationOutcome(out, {
      status: "ok",
      selected: [{skillId: "s1", version: 2, title: "Релиз", reason: "condition_met", scope: target, body: "Проверь риски"}],
      omitted: [{bindingId: "b1", reason: "shadowed"}],
    }, candMap);
    assert.match(out.textContent, /выбрано навыков: 1/);
    assert.match(out.textContent, /Проверь риски/);
    assert.match(out.textContent, /Перекрыто более узким правилом/);

    renderSimulationOutcome(out, {status: "uncertain", selected: [], omitted: []});
    assert.match(out.textContent, /Неясно/);
    renderSimulationOutcome(out, {status: "conflict", selected: [], omitted: []});
    assert.match(out.textContent, /конфликт/);
    renderSimulationOutcome(out, {status: "none", selected: [], omitted: []});
    assert.match(out.textContent, /Подходящих навыков нет/);

    const calls = [];
    const ctx = {
      targetTitles: new Map([["project:p-mobile", "Мобильный"]]),
      request: async (endpoint, payload) => {
        calls.push([endpoint, payload]);
        if (endpoint === "candidates") {
          return {
            status: "ok",
            revision: rev,
            chain: [target, {kind: "vault"}],
            candidates: [{
              bindingId: "b1", skillId: "s1", version: 1, title: "Чек-лист", scope: target,
              depth: 0, match: "when", condition: "Когда проверяем выпуск", group: "g1", order: 100,
            }],
            nextOffset: null,
          };
        }
        return {
          status: payload.votes.b1 === "unclear" ? "uncertain" : "ok",
          revision: rev,
          selected: payload.votes.b1 === "yes" ? [{
            skillId: "s1", version: 1, bindingId: "b1", scope: target, title: "Чек-лист", reason: "condition_met", body: "Тело 1",
          }] : [],
          omitted: payload.votes.b1 === "unclear" ? [{bindingId: "b1", reason: "uncertain"}] : [],
        };
      },
    };
    session = openContextSimulation(ctx, target, "analyze");
    assert.ok(session);
    await flush();
    await flush();

    const voteSel = doc.body.querySelector('select[data-vote-binding="b1"]');
    assert.ok(voteSel);
    const runBtn = [...doc.body.querySelectorAll("button")].find(b => b.textContent === "Смоделировать выбор");
    assert.equal(runBtn.disabled, false);

    voteSel.value = "unclear";
    await runBtn.click();
    await flush();
    assert.match(doc.body.querySelector(".ctx-sim-outcome").textContent, /Неясно/);

    voteSel.value = "yes";
    await runBtn.click();
    await flush();
    assert.match(doc.body.querySelector(".ctx-sim-outcome").textContent, /Тело 1/);
    assert.equal(calls.filter(c => c[0] === "resolve").length, 2);
  } finally {
    session?.close();
    cleanup();
  }
});

test("context-editor builds payloads, previews, and preserves unsaved text on stale_revision", async () => {
  const target = {kind: "project", id: "p-1"};
  const skillUuid = "11111111-1111-4111-8111-111111111111";
  const bindUuid = "22222222-2222-4222-8222-222222222222";

  assert.deepEqual(buildSaveSkillPayload({id: skillUuid, revision: "r1", title: " Навык ", body: "Текст\r\n\n"}), {
    action: "save_skill", skill: {id: skillUuid, revision: "r1", title: "Навык", body: "Текст"},
  });
  assert.deepEqual(buildSaveBindingPayload({
    id: bindUuid, skillId: skillUuid, target, coverage: "subtree",
    operations: ["report", "analyze", "report"], match: "when", condition: " Условие ", group: " grp ", order: 50,
  }), {
    action: "save_binding",
    binding: {
      id: bindUuid, skillId: skillUuid, target, coverage: "subtree",
      operations: ["analyze", "report"], purpose: "owner", match: "when", condition: "Условие", group: "grp", order: 50,
    },
  });
  const pair = buildSavePairPayload({
    skill: {title: "Пара", body: "Тело"},
    binding: {target, operations: ["*"], match: "always"},
  });
  assert.equal(pair.action, "save_pair");
  assert.equal(pair.binding.skillId, undefined);
  assert.deepEqual(buildForkPayload({bindingId: bindUuid, title: "Копия", body: "Свой текст"}), {
    action: "fork", id: bindUuid, skill: {title: "Копия", body: "Свой текст"},
  });
  assert.deepEqual(collectExistingGroups([{group: "b"}, {group: "a"}, {group: " b "}]), ["a", "b"]);

  const {doc, cleanup} = installDOM();
  let session = null;
  try {
    const pBox = doc.createElement("div");
    renderContextPreview(pBox, "save_pair", {
      firstApproval: true,
      warnings: ["Тестовое предупреждение"],
      before: {enabled: true},
      after: {skill: {title: "Новый", body: "Инструкция"}, binding: {target, match: "always", coverage: "self"}},
      affected: [{id: skillUuid, title: "Новый", version: 1, target}],
    });
    assert.match(pBox.textContent, /Первое одобрение/);
    assert.match(pBox.textContent, /Тестовое предупреждение/);

    let failApply = true;
    let refreshed = 0;
    const ctx = {
      revision: "rev-1",
      directions: [{id: "d-1", title: "ИТ"}],
      projects: [{id: "p-1", title: "Маяк"}],
      items: [{group: "release"}],
      targetTitles: new Map([["project:p-1", "Маяк"]]),
      refresh: async () => { refreshed += 1; },
      request: async (endpoint, data) => {
        if (endpoint === "view") return {revision: "rev-2", items: []};
        if (endpoint === "preview") {
          return {
            status: "preview",
            revision: data.revision,
            token: "tok-" + data.revision,
            firstApproval: true,
            warnings: ["Первое одобрение"],
            affected: [{title: data.payload.skill.title, version: 1}],
          };
        }
        if (endpoint === "apply") {
          if (failApply) {
            failApply = false;
            const err = new Error("stale");
            err.status = 409;
            err.payload = {code: "stale_revision"};
            throw err;
          }
          return {status: "active", changed: true};
        }
        return {};
      },
    };

    session = openContextEditor(ctx, "save_pair", {target});
    assert.ok(session);
    const titleEl = doc.body.querySelector('input[name="title"]');
    const bodyEl = doc.body.querySelector('textarea[name="body"]');
    const condEl = doc.body.querySelector('input[name="condition"]');
    titleEl.value = "Мой навык";
    bodyEl.value = "Несохранённый текст методики";
    condEl.value = "Когда проверяем релиз";
    titleEl.dispatch("input");

    const previewBtn = doc.body.querySelector('[data-context-preview="save_pair"]');
    const applyBtn = doc.body.querySelector('[data-context-apply="save_pair"]');
    await previewBtn.click();
    await flush();
    assert.equal(applyBtn.disabled, false);

    await applyBtn.click();
    await flush();
    // Stale revision preserves unsaved draft values and keeps dialog open
    assert.equal(titleEl.value, "Мой навык");
    assert.equal(bodyEl.value, "Несохранённый текст методики");
    assert.equal(condEl.value, "Когда проверяем релиз");
    assert.match(doc.body.querySelector(".pref-preview").textContent, /Состояние изменилось/);

    const refreshBtn = doc.body.querySelector(".pref-preview button");
    assert.ok(refreshBtn);
    await refreshBtn.click();
    await flush();
    await previewBtn.click();
    await flush();
    await applyBtn.click();
    await flush();
    assert.equal(refreshed, 1);
  } finally {
    session?.close();
    cleanup();
  }
});

test("context-panel filters, opens detail, and renders untrusted text safely without XSS", async () => {
  const titles = buildTargetTitlesMap([{id: "d1", title: "ИТ"}], [{id: "p1", title: "Витрина"}]);
  assert.equal(titles.get("direction:d1"), "ИТ");
  assert.equal(titles.get("project:p1"), "Витрина");

  const xss = '<img src=x onerror="window.__xss=1">';
  const skillId = "33333333-3333-4333-8333-333333333333";
  const bindId = "44444444-4444-4444-8444-444444444444";
  const items = [
    {id: skillId, kind: "context_skill", status: "active", version: 2, origin: "owner_entry", title: xss, bindingCount: 1},
    {
      id: bindId, kind: "context_binding", status: "active", version: 1, origin: "owner_entry",
      skillId, skillTitle: xss, target: {kind: "project", id: "p1"}, coverage: "self",
      operations: ["analyze"], purpose: "owner", match: "when", condition: xss,
    },
  ];
  assert.equal(filterContextItems(items, "context_skill").length, 1);
  assert.equal(filterContextItems(items, "").length, 2);

  const {doc, win, cleanup} = installDOM();
  let detailSession = null;
  try {
    const host = doc.createElement("div");
    doc.body.append(host);
    const request = async (endpoint, payload) => {
      if (endpoint === "view") {
        return {enabled: true, proposals: true, revision: "rev-1", issues: [], total: 2, items, nextOffset: null};
      }
      if (endpoint === "detail") {
        const v = payload.version || 2;
        return {
          id: skillId, kind: "context_skill", status: "active", version: v, origin: "owner_entry",
          revision: "rec-rev", cardPath: `Settings/Workflows/Context/Skills/${skillId}.md`,
          body: v === 1 ? "Версия 1" : xss,
          versions: [{version: 1}, {version: 2}],
          events: [{action: "save_skill", at: "2026-05-10T12:00:00Z", version: v}],
        };
      }
      return {};
    };
    await mountContextPanel(host, {
      request, vault: "Test", root: "/tmp/Test",
      directions: [{id: "d1", title: "ИТ"}], projects: [{id: "p1", title: "Витрина"}],
    });
    assert.equal(host.querySelectorAll(".ctx-card").length, 2);
    assert.equal(host.querySelectorAll("img").length, 0);
    assert.equal(win.__xss, undefined);
    assert.ok(host.textContent.includes(xss));

    detailSession = openContextDetail({request, root: "/tmp/Test", targetTitles: titles}, items[0]);
    await flush();
    await flush();
    assert.equal(doc.body.querySelectorAll("dialog img").length, 0);
    assert.ok(doc.body.querySelector("dialog pre.ctx-sim-body").textContent.includes(xss));
  } finally {
    detailSession?.close();
    cleanup();
  }
});

test("context-card splits direct vs inherited bindings and mounts target section", async () => {
  const proj = {kind: "project", id: "p-1"};
  const dir = {kind: "direction", id: "d-1"};
  const directItem = {
    id: "b-direct", kind: "context_binding", status: "active", version: 2,
    skillId: "s-1", skillTitle: "Релиз", target: proj, coverage: "self",
    operations: ["analyze"], purpose: "owner", match: "when", condition: "Когда релиз",
  };
  const inheritedItem = {
    id: "b-inh", kind: "context_binding", status: "needs_review", version: 1,
    skillId: "s-2", skillTitle: "Зависимости", target: dir, coverage: "subtree",
    operations: ["*"], purpose: "owner", match: "always",
  };
  const split = splitDirectAndInherited([directItem, inheritedItem, {id: "s-1", kind: "context_skill"}], proj);
  assert.deepEqual(split.direct.map(i => i.id), ["b-direct"]);
  assert.deepEqual(split.inherited.map(i => i.id), ["b-inh"]);

  const titles = new Map([["project:p-1", "Маяк"], ["direction:d-1", "ИТ"]]);
  assert.equal(sourceScopeLabel(directItem, proj, titles), "Этот проект");
  assert.equal(sourceScopeLabel(inheritedItem, proj, titles), "Направление · ИТ");
  assert.match(whenSummary(directItem), /Когда релиз/);
  assert.equal(activeFlagLabel(directItem, true), "Да");
  assert.equal(activeFlagLabel(directItem, false), "На паузе");
  assert.equal(activeFlagLabel(inheritedItem, true), "Требует сверки");

  const {doc, cleanup} = installDOM();
  try {
    const host = doc.createElement("main");
    doc.body.append(host);
    await mountTargetContextSkills(host, {
      api: async () => ({enabled: true, revision: "rev-1", items: [directItem, inheritedItem]}),
      target: proj, targetTitle: "Маяк", directionId: "d-1", directionTitle: "ИТ",
    });
    assert.match(host.textContent, /Прямых: 1 · Унаследованных: 1/);
    assert.equal(host.querySelectorAll("tbody tr").length, 2);

    const emptyHost = doc.createElement("main");
    doc.body.append(emptyHost);
    await mountTargetContextSkills(emptyHost, {
      api: async () => ({enabled: false, revision: "rev-0", items: []}),
      target: proj, targetTitle: "Маяк",
    });
    assert.match(emptyHost.textContent, /Связанных навыков пока нет/);
    assert.match(emptyHost.textContent, /на паузе/);

    const vaultHost = doc.createElement("div");
    doc.body.append(vaultHost);
    await mountTargetContextSkills(vaultHost, {
      api: async () => ({enabled: true, revision: "rev-v", items: []}),
      target: {kind: "vault"}, targetTitle: "Хранилище", compact: true,
    });
    assert.ok(vaultHost.querySelector("details.ctx-compact-fold"));
    assert.match(vaultHost.querySelector(".ctx-compact-summary").textContent, /Прямых: 0 · Унаследованных: 0/);
  } finally {
    cleanup();
  }
});

test("CS6.B helpers: consequences, snapshot summaries, mcpSourceKeys, and side-by-side proposalInbox", async () => {
  assert.match(consequenceText("configure", {enabled: false, proposals: false}), /остановятся/);
  assert.match(consequenceText("configure", {enabled: true, proposals: false}), /не будут/);
  assert.match(consequenceText("forget", {kind: "context_skill"}), /все привязки/);
  assert.match(consequenceText("forget", {kind: "context_binding"}), /сохранится в библиотеке/);
  assert.match(consequenceText("fork"), /независимая копия/);
  assert.equal(formatSnapshotSummary(null), "—");
  assert.match(formatSnapshotSummary({enabled: true, proposals: false}), /Навыки: Вкл · Предложения: Выкл/);
  assert.match(
    formatSnapshotSummary({skill: {title: "Стойкость", version: 2, status: "active"}, binding: {match: "always", coverage: "self"}}),
    /Стойкость · Действует · v2 · Всегда · Только выбранный объект/,
  );
  assert.deepEqual(
    filterContextItems([{kind: "context_binding", target: {kind: "plan", id: "pl-1"}}, {kind: "context_skill"}], "", "plan").length,
    1,
  );

  // mcpSourceKeys keeps only `- mcp: <key>` declarations and excludes `-lab` resources even with empty sourceContexts.
  assert.deepEqual(mcpSourceKeys({
    sourceKeys: ["metrics", "logs-lab"],
    sourceContexts: [],
    sections: {sources: "- mcp: metrics — Метрики\n* logs-lab — Логи лаборатории\n- metrics-lab — Тоже не MCP"},
  }), ["metrics"]);

  const {doc, cleanup} = installDOM();
  try {
    const pCard = renderContextProposalCard({targetTitles: new Map()}, {
      id: "prop-1", kind: "context_proposal", status: "needs_review", action: "save_pair",
      origin: "agent_proposal", title: "Стойкость", snippet: "Замер 2ч и 24ч", createdAt: "2026-05-10T12:00:00Z",
    });
    assert.match(pCard.textContent, /ситуативный навык/);
    assert.match(pCard.textContent, /Простое принятие заблокировано/);
    assert.equal(pCard.querySelectorAll("button").length, 2);

    const inboxHost = doc.createElement("main");
    doc.body.append(inboxHost);
    const api = async endpoint => {
      if (endpoint === "glossary/proposals") {
        return {
          enabled: true, proposals: true, revision: "gl-rev",
          directions: [{id: "d1", title: "ИТ"}], projects: [],
          items: [{
            id: "gl-1", proposalId: "gl-1", action: "save_term", status: "proposed",
            scope: "direction", scopeId: "d1", term: "Release Gate", aliases: ["РГ"],
            definition: "Контрольная точка", question: "Уточнить критерии", origin: "agent_proposal",
          }],
        };
      }
      if (endpoint === "personalization/context/proposals") {
        return {
          enabled: true, proposals: true, revision: "ctx-rev",
          items: [{id: "ctx-1", kind: "context_proposal", status: "proposed", action: "save_pair",
            origin: "agent_proposal", title: "Проба стойкости", target: {kind: "direction", id: "d1"},
            snippet: "Разделить замеры 2ч и 24ч", createdAt: "2026-05-10T12:00:00Z"}],
        };
      }
      return {};
    };
    await proposalInbox(inboxHost, api, "vault");
    assert.equal(inboxHost.querySelectorAll(".gl-proposal-card").length, 1);
    assert.equal(inboxHost.querySelectorAll(".ctx-card[data-kind='context_proposal']").length, 1);
    assert.match(inboxHost.textContent, /Словарь · новый термин/);
    assert.match(inboxHost.textContent, /ситуативный навык/);
  } finally {
    cleanup();
  }
});
