import test from "node:test";
import assert from "node:assert/strict";
import {installDOM} from "./helpers/dom-fake.mjs";
import {buildSavePackPayload, openStarterPacks} from "../second_brain/web/personalization/starter-packs.js";
import {mountContextPanel} from "../second_brain/web/personalization/context-panel.js";

const flush = () => new Promise(resolve => setTimeout(resolve, 0));

const SAMPLE_PACKS = [
  {
    id: "dev-workflow",
    title: "Процесс разработки",
    titleRu: "Процесс разработки",
    titleEn: "Development Workflow",
    description: "Базовые методики.",
    descriptionRu: "Базовые методики.",
    descriptionEn: "Core engineering methodologies.",
    skills: [
      {
        id: "dev-planning",
        packId: "dev-workflow",
        title: "Plan-First Engineering Decomposition",
        group: "dev-planning",
        operations: ["create", "prepare"],
        coverage: "subtree",
        purpose: "owner",
        match: "when",
        condition: "When formulating an implementation plan",
        body: "Scope & role: decompose.\n\nVERIFICATION GATE:\n- Plan states goal.",
        bodyBytes: 1010,
        verificationGate: "- Plan states goal.",
      },
      {
        id: "dev-review",
        packId: "dev-workflow",
        title: "Independent Challenger Review",
        group: "dev-review",
        operations: ["analyze"],
        coverage: "subtree",
        purpose: "owner",
        match: "when",
        condition: "When performing an independent review",
        body: "Scope & role: audit.\n\nVERIFICATION GATE:\n- Output ends with verdict.",
        bodyBytes: 1125,
        verificationGate: "- Output ends with verdict.",
      },
    ],
  },
];

test("buildSavePackPayload builds validated save_pack payload", () => {
  const payload = buildSavePackPayload(
    [{
      title: " Plan-First ",
      body: "Body line\r\n\n",
      operations: ["create", "prepare"],
      purpose: "owner",
      match: "when",
      condition: " When planning ",
      group: " dev-planning ",
    }],
    {kind: "direction", id: "dir-it"},
    "self",
  );
  assert.deepEqual(payload, {
    action: "save_pack",
    items: [{
      skill: {title: "Plan-First", body: "Body line"},
      binding: {
        target: {kind: "direction", id: "dir-it"},
        coverage: "self",
        operations: ["create", "prepare"],
        purpose: "owner",
        match: "when",
        condition: "When planning",
        group: "dev-planning",
      },
    }],
  });
});

test("starter-packs loads catalog, supports pack toggle, preview -> apply, stale_revision recovery, and customize editor", async () => {
  const {doc, cleanup} = installDOM();
  let session = null;
  try {
    const host = doc.createElement("div");
    doc.body.append(host);
    let failApply = true;
    let refreshed = 0;
    const requests = [];
    const ctx = {
      vault: "Test",
      root: "/tmp/test",
      revision: "rev-1",
      directions: [{id: "dir-it", title: "IT"}],
      projects: [{id: "proj-p", title: "Mobile"}],
      targetTitles: new Map([["direction:dir-it", "IT"], ["project:proj-p", "Mobile"]]),
      refresh: async () => { refreshed += 1; },
      request: async (endpoint, data) => {
        requests.push([endpoint, data]);
        if (endpoint === "view") {
          return {enabled: true, proposals: true, revision: "rev-2", issues: [], total: 0, items: [], nextOffset: null};
        }
        if (endpoint === "packs") {
          return {
            status: "ok",
            enabled: true,
            proposals: true,
            revision: "rev-1",
            directions: ctx.directions,
            projects: ctx.projects,
            packs: SAMPLE_PACKS,
          };
        }
        if (endpoint === "preview") {
          return {
            status: "preview",
            revision: data.revision,
            token: "tok-" + data.revision,
            firstApproval: true,
            warnings: ["Первое одобрение"],
            affected: data.payload.items.map(i => ({title: i.skill.title, version: 1})),
            affectedCount: data.payload.items.length * 2,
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
          return {status: "active", changed: true, revision: "rev-3", affected: []};
        }
        return {};
      },
    };

    await mountContextPanel(host, {
      request: ctx.request,
      vault: ctx.vault,
      root: ctx.root,
      directions: ctx.directions,
      projects: ctx.projects,
      onChanged: () => { refreshed += 1; },
    });
    const openBtn = [...host.querySelectorAll("button")].find(b => b.textContent.trim() === "Стартовые пакеты");
    assert.ok(openBtn, "Toolbar must include Стартовые пакеты button");

    await openBtn.click();
    await flush();
    await flush();

    const dialog = doc.body.querySelector("dialog.editor-dialog[open]");
    assert.ok(dialog);
    assert.match(dialog.textContent, /1010 B/);
    assert.match(dialog.textContent, /Plan-First Engineering Decomposition/);
    assert.match(dialog.textContent, /VERIFICATION GATE/);

    const previewBtn = dialog.querySelector('[data-packs-preview="save_pack"]');
    const applyBtn = dialog.querySelector('[data-packs-apply="save_pack"]');
    assert.equal(previewBtn.disabled, true);
    assert.equal(applyBtn.disabled, true);

    // Select whole pack via toggle button
    const packToggle = dialog.querySelector('[data-pack-toggle="dev-workflow"]');
    await packToggle.click();
    assert.match(dialog.textContent, /Выбрано навыков: 2/);
    assert.equal(previewBtn.disabled, false);

    // Change target to project Mobile
    const kindSel = dialog.querySelector('select[name="packTargetKind"]');
    kindSel.value = "project";
    kindSel.dispatch("change");
    const covSel = dialog.querySelector('select[name="packCoverage"]');
    covSel.value = "self";
    covSel.dispatch("change");

    await previewBtn.click();
    await flush();
    assert.equal(applyBtn.disabled, false);
    assert.match(dialog.querySelector(".pref-preview").textContent, /Первое одобрение/);

    // Trigger stale_revision on apply -> selection preserved -> refresh revision -> re-preview & apply
    await applyBtn.click();
    await flush();
    assert.match(dialog.querySelector(".pref-preview").textContent, /Состояние изменилось/);
    assert.equal([...dialog.querySelectorAll('input[name="packSkill"]')].filter(i => i.checked).length, 2);

    const refreshBtn = dialog.querySelector(".pref-preview button");
    await refreshBtn.click();
    await flush();
    await previewBtn.click();
    await flush();
    await applyBtn.click();
    await flush();
    assert.equal(refreshed, 1);
    assert.equal(doc.body.querySelector("dialog.editor-dialog[open]"), null);

    // Reopen and test customize & install single skill via openContextEditor(ctx, "save_pair", ...)
    session = openStarterPacks(ctx, {target: {kind: "project", id: "proj-p"}});
    await flush();
    await flush();
    const d2 = doc.body.querySelector("dialog.editor-dialog[open]");
    const editBtn = [...d2.querySelectorAll("button")].find(b => b.textContent.trim() === "Настроить и установить");
    await editBtn.click();
    const pairDialog = doc.body.querySelector("dialog.editor-dialog[open]");
    assert.ok(pairDialog);
    assert.equal(pairDialog.querySelector('input[name="title"]').value, "Plan-First Engineering Decomposition");
    assert.equal(pairDialog.querySelector('input[name="condition"]').value, "When formulating an implementation plan");
    assert.equal(pairDialog.querySelector('input[name="group"]').value, "dev-planning");
    assert.equal(pairDialog.querySelector('input[name="op_create"]').checked, true);
    assert.equal(pairDialog.querySelector('input[name="op_prepare"]').checked, true);
    assert.equal(pairDialog.querySelector('input[name="op_analyze"]').checked, false);
  } finally {
    session?.close();
    doc.body.querySelector("dialog.editor-dialog")?.close?.();
    cleanup();
  }
});
