import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync, writeFileSync} from "node:fs";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [portFile, url, rawFixture] = process.argv.slice(2);
const {vaultRoot, ids, targets, cli: [python, ...cliArgs]} = JSON.parse(rawFixture);
const {command, diagnostics, close} = await connectPage(portFile);

const cli = (argv, payload) => JSON.parse(execFileSync(python, [...cliArgs, ...argv], {
  encoding: "utf8",
  input: payload === undefined ? undefined : JSON.stringify(payload),
}));

const evaluate = async expr => {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression: expr, returnByValue: true});
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
};

async function until(expr) {
  const end = Date.now() + 9000;
  do {
    if (await evaluate(expr)) return;
    await delay(35);
  } while (Date.now() < end);
  throw Error(expr + " · " + await evaluate("document.body.innerText.slice(-1400)") + diagnostics.join(" "));
}

const sel = s => `document.querySelector(${JSON.stringify(s)})`;

async function clickByText(containerSel, label) {
  await until(`[...document.querySelectorAll(${JSON.stringify(containerSel + " button")})].some(b => b.textContent.trim() === ${JSON.stringify(label)} && !b.disabled)`);
  await evaluate(`[...document.querySelectorAll(${JSON.stringify(containerSel + " button")})].find(b => b.textContent.trim() === ${JSON.stringify(label)} && !b.disabled).click()`);
}

async function clickTrusted(selector) {
  await until(`${sel(selector)} && !${sel(selector)}.disabled && ${sel(selector)}.getClientRects().length`);
  await evaluate(`${sel(selector)}.scrollIntoView({block: "center"})`);
  const pt = await evaluate(`(() => { const r = ${sel(selector)}.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()`);
  for (const type of ["mousePressed", "mouseReleased"]) {
    await command("Input.dispatchMouseEvent", {type, ...pt, button: "left", clickCount: 1});
  }
}

async function setField(name, value, container = "dialog.editor-dialog[open]") {
  const field = `${sel(container)}?.querySelector('[name=' + ${JSON.stringify(name)} + ']')`;
  await until(`${field}?.getClientRects().length`);
  await evaluate(`(() => {
    const f = ${field};
    if (f.type === "checkbox") f.checked = Boolean(${JSON.stringify(value)});
    else f.value = ${JSON.stringify(value)};
    f.dispatchEvent(new Event("input", {bubbles: true}));
    f.dispatchEvent(new Event("change", {bubbles: true}));
  })()`);
}

async function goHash(hash) {
  await evaluate(`location.hash = ${JSON.stringify(hash)}`);
  await until(`location.hash === ${JSON.stringify(hash)} && !document.querySelector('#content[aria-busy="true"]')`);
}

async function confirmDialog(mode) {
  await until(`${sel(`[data-context-apply="${mode}"]:not([disabled])`)}`);
  await clickTrusted(`[data-context-apply="${mode}"]`);
  await until(`!${sel("dialog.editor-dialog[open]")}`);
}

async function clickPreview(mode) {
  const s = `dialog.editor-dialog[open] [data-context-preview="${mode}"]:not([disabled])`;
  await until(`${sel(s)}`);
  await evaluate(`${sel(s)}.click()`);
}

function proposeViaCli(change) {
  const prev = cli(["personalization", "context", "preview", "--stdin"], {audience: "owner", change});
  assert.equal(prev.status, "preview");
  return cli(["personalization", "context", "propose", "--stdin"], {
    audience: "owner",
    change,
    revision: prev.revision,
    requestId: crypto.randomUUID(),
  });
}

function reparentProjectP(directionId) {
  const py = [
    "import sys; from second_brain.core import storage",
    "r, pid, did = sys.argv[1:4]",
    "rec = storage.read_record(storage.find_record(r, pid))",
    "storage.edit(r, pid, rec['revision'], {'direction': did})",
  ].join("; ");
  execFileSync(python, ["-c", py, vaultRoot, ids.P, directionId], {encoding: "utf8"});
}

try {
  await command("Emulation.setDeviceMetricsOverride", {width: 1280, height: 860, deviceScaleFactor: 1, mobile: false});
  await command("Page.navigate", {url});
  await until(`document.querySelector('meta[name="brain-vault"]')?.dataset.owner === '1'`);

  // 1. Submit tri-domain proposals via CLI (Perfumery, Personal, IT)
  const propPerf = proposeViaCli({
    action: "save_pair",
    skill: {title: "Проверка стойкости", body: "Разделить замеры на 2 и 24 часа."},
    binding: {
      target: targets.Perf, coverage: "subtree", operations: ["analyze"], purpose: "owner",
      match: "when", condition: "Когда сравниваешь стойкость", order: 100,
    },
  });
  const propHome = proposeViaCli({
    action: "save_pair",
    skill: {title: "Маршрут поездки", body: "Не более 1 пересадки."},
    binding: {target: targets.Trip, coverage: "self", operations: ["prepare"], purpose: "owner", match: "always"},
  });
  const propIT = proposeViaCli({
    action: "save_pair",
    skill: {title: "Готовность релиза", body: "Проверь блокеры и регресс."},
    binding: {
      target: targets.P, coverage: "subtree", operations: ["analyze"], purpose: "owner",
      match: "when", condition: "Когда оцениваем выпуск", order: 100,
    },
  });

  // 2. #inbox?view=questions shows Glossary ("Словарь · новый термин") and situational skills ("ситуативный навык") side-by-side
  await goHash("#inbox?view=questions");
  await until(`${sel('.gl-proposal-card')} && document.querySelectorAll('.ctx-card[data-kind="context_proposal"]').length === 3`);
  const inboxText = await evaluate(`${sel(".pref-library")}.textContent`);
  assert.match(inboxText, /Словарь · новый термин/);
  assert.match(inboxText, /ситуативный навык/);

  // Accept Perfumery proposal as-is
  await clickByText(`.ctx-card[data-id="${propPerf.proposalId}"]`, "Принять");
  await confirmDialog("accept");
  await until(`!${sel(`.ctx-card[data-id="${propPerf.proposalId}"]`)}`);

  // Accept Personal proposal with edit (accept_edit)
  await clickByText(`.ctx-card[data-id="${propHome.proposalId}"]`, "Уточнить и принять");
  await until(`${sel('dialog.editor-dialog[open] textarea[name="body"]')}`);
  await setField("body", "Предпочитать не более 1 пересадки и запас 30 минут.");
  await clickPreview("accept_edit");
  await confirmDialog("accept_edit");
  await until(`!${sel(`.ctx-card[data-id="${propHome.proposalId}"]`)}`);

  // Accept IT proposal as-is; Glossary card stays in Inbox untouched
  await clickByText(`.ctx-card[data-id="${propIT.proposalId}"]`, "Принять");
  await confirmDialog("accept");
  await until(`document.querySelectorAll('.ctx-card[data-kind="context_proposal"]').length === 0 && ${sel('.gl-proposal-card')}`);

  // 3. CLI verification across all 3 domains
  const cPerf = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Sample, operation: "analyze", audience: "owner", purpose: "owner",
  });
  const perfSkillId = cPerf.candidates[0].skillId;
  assert.equal(cPerf.candidates[0].title, "Проверка стойкости");
  const rPerf = cli(["personalization", "context", "resolve", "--stdin"], {
    target: targets.Sample, operation: "analyze", audience: "owner", purpose: "owner",
    revision: cPerf.revision, votes: {[cPerf.candidates[0].bindingId]: "yes"},
  });
  assert.match(rPerf.selected[0].body, /2 и 24 часа/);

  const cTrip = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Trip, operation: "prepare", audience: "owner", purpose: "owner",
  });
  const homeSkillId = cTrip.candidates[0].skillId;
  const rTrip = cli(["personalization", "context", "resolve", "--stdin"], {
    target: targets.Trip, operation: "prepare", audience: "owner", purpose: "owner",
    revision: cTrip.revision, votes: {},
  });
  assert.equal(rTrip.selected[0].body, "Предпочитать не более 1 пересадки и запас 30 минут.");

  const cP = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.P, operation: "analyze", audience: "owner", purpose: "owner",
  });
  const itSkillId = cP.candidates[0].skillId;
  const itBindP = cP.candidates[0].bindingId;

  // 4. Bind existing IT skill onto Q, then fork P's binding to an independent copy
  await goHash(`#record/${ids.Q}`);
  await until(`${sel(".ctx-card-section")}`);
  await clickByText(".ctx-card-section", "Привязать существующий");
  await until(`${sel(`dialog.editor-dialog[open] select[name="skillId"] option[value="${itSkillId}"]`)}`);
  await setField("skillId", itSkillId);
  await setField("match", "always");
  await setField("opAll", false);
  await setField("op_analyze", true);
  await clickPreview("save_binding");
  await confirmDialog("save_binding");
  await until(`${sel('.ctx-card-section tbody tr[data-status="active"]')}`);

  await goHash(`#record/${ids.P}`);
  await until(`${sel('.ctx-card-section tbody tr[data-status="active"]')}`);
  await clickByText(".ctx-card-section tbody", "Создать копию");
  await until(`${sel('dialog.editor-dialog[open] input[name="title"]')}`);
  await until(`${sel('dialog.editor-dialog[open] [data-context-preview="fork"]:not([disabled])')}`);
  await setField("title", "Независимый релиз P");
  await setField("body", "Особая методика только для P.");
  await clickPreview("fork");
  await confirmDialog("fork");
  await until(`${sel(".ctx-card-section tbody tr")}?.textContent.includes("Независимый релиз P")`);

  const cPFork = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.P, operation: "analyze", audience: "owner", purpose: "owner",
  });
  assert.equal(cPFork.candidates[0].title, "Независимый релиз P");
  assert.notEqual(cPFork.candidates[0].skillId, itSkillId);
  const cQAfterFork = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Q, operation: "analyze", audience: "owner", purpose: "owner",
  });
  assert.equal(cQAfterFork.candidates[0].skillId, itSkillId);

  // 5. Pause binding vs pause skill vs global pause + revoke/restore
  await goHash("#personalization?section=context");
  await until(`${sel(`.ctx-panel .ctx-card[data-id="${itBindP}"]`)}`);

  // Pause binding on P -> P none, Q still active -> Resume
  await clickByText(`.ctx-card[data-id="${itBindP}"]`, "Приостановить");
  await confirmDialog("pause");
  assert.equal(cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.P, operation: "analyze", audience: "owner", purpose: "owner",
  }).status, "none");
  assert.equal(cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Q, operation: "analyze", audience: "owner", purpose: "owner",
  }).status, "ok");
  await until(`${sel(`.ctx-card[data-id="${itBindP}"][data-status="paused"]`)}`);
  await clickByText(`.ctx-card[data-id="${itBindP}"]`, "Возобновить");
  await confirmDialog("resume");

  // Pause Perfumery skill -> Sample none -> Resume
  await until(`${sel(`.ctx-card[data-id="${perfSkillId}"][data-status="active"]`)}`);
  await clickByText(`.ctx-card[data-id="${perfSkillId}"]`, "Приостановить");
  await confirmDialog("pause");
  assert.equal(cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Sample, operation: "analyze", audience: "owner", purpose: "owner",
  }).status, "none");
  await until(`${sel(`.ctx-card[data-id="${perfSkillId}"][data-status="paused"]`)}`);
  await clickByText(`.ctx-card[data-id="${perfSkillId}"]`, "Возобновить");
  await confirmDialog("resume");

  // Global pause -> all disabled -> re-enable
  await until(`${sel('[data-ctx-mode="enabled"][aria-checked="true"]')}`);
  await evaluate(`${sel('[data-ctx-mode="enabled"]')}.click()`);
  await confirmDialog("configure");
  assert.equal(cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.P, operation: "analyze", audience: "owner", purpose: "owner",
  }).status, "disabled");
  await until(`${sel('[data-ctx-mode="enabled"][aria-checked="false"]')}`);
  await evaluate(`${sel('[data-ctx-mode="enabled"]')}.click()`);
  await confirmDialog("configure");
  await until(`${sel('[data-ctx-mode="enabled"][aria-checked="true"]')}`);

  // Revoke & restore Personal skill
  await clickByText(`.ctx-card[data-id="${homeSkillId}"]`, "Отозвать");
  await confirmDialog("revoke");
  assert.equal(cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Trip, operation: "prepare", audience: "owner", purpose: "owner",
  }).status, "none");
  await until(`${sel(`.ctx-card[data-id="${homeSkillId}"][data-status="revoked"]`)}`);
  await clickByText(`.ctx-card[data-id="${homeSkillId}"]`, "Восстановить");
  await clickPreview("restore");
  await confirmDialog("restore");
  assert.equal(cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Trip, operation: "prepare", audience: "owner", purpose: "owner",
  }).status, "ok");

  // 6. External Obsidian edit without changing H1 + reconcile (accept_edit, return_approved, confirm_scope)
  const perfPath = join(vaultRoot, "Settings/Workflows/Context/Skills", `${perfSkillId}.md`);
  writeFileSync(perfPath, readFileSync(perfPath, "utf8").replace("24 часа", "48 часов"), "utf8");
  await goHash("#inbox");
  await goHash("#personalization?section=context");
  await until(`${sel(`.ctx-card[data-id="${perfSkillId}"][data-status="needs_review"]`)}`);
  await clickByText(`.ctx-card[data-id="${perfSkillId}"]`, "Сверить");
  await until(`${sel("dialog.editor-dialog[open] .ctx-diff")}`);
  const diffTxt = await evaluate(`${sel("dialog.editor-dialog[open] .ctx-diff")}.textContent`);
  assert.ok(diffTxt.includes("24 часа") && diffTxt.includes("48 часов"), diffTxt);
  await confirmDialog("reconcile");
  await until(`${sel(`.ctx-card[data-id="${perfSkillId}"][data-status="active"]`)}?.textContent.includes("v2")`);

  writeFileSync(perfPath, readFileSync(perfPath, "utf8").replace("48 часов", "72 часа"), "utf8");
  await goHash("#inbox");
  await goHash("#personalization?section=context");
  await until(`${sel(`.ctx-card[data-id="${perfSkillId}"][data-status="needs_review"]`)}`);
  await clickByText(`.ctx-card[data-id="${perfSkillId}"]`, "Сверить");
  await until(`${sel("dialog.editor-dialog[open] .ctx-diff")} && ${sel('[data-context-preview="reconcile"]:not([disabled])')}`);
  await setField("reconcileMode", "return_approved");
  await until(`${sel('[data-context-apply="reconcile"]:not([disabled])')}`);
  await confirmDialog("reconcile");
  assert.match(readFileSync(perfPath, "utf8"), /48 часов/);

  // Re-parent P -> reconcile on forked binding (and seed follow-up proposal on Perfumery skill)
  reparentProjectP(ids.Home);
  const perfFollowUp = proposeViaCli({
    action: "save_binding",
    binding: {skillId: perfSkillId, target: targets.Sample, coverage: "self", operations: ["answer"], purpose: "owner", match: "always"},
  });
  await goHash("#inbox");
  await goHash("#personalization?section=context");
  await until(`${sel(`.ctx-card[data-id="${itBindP}"][data-status="needs_review"]`)}`);
  await clickByText(`.ctx-card[data-id="${itBindP}"]`, "Сверить");
  await until(`${sel('dialog.editor-dialog[open] select[name="reconcileMode"] option[value="confirm_scope"]')} && ${sel('[data-context-preview="reconcile"]:not([disabled])')}`);
  if (await evaluate(`${sel('dialog.editor-dialog[open] select[name="reconcileMode"]')}.value`) !== "confirm_scope") {
    await setField("reconcileMode", "confirm_scope");
  }
  await until(`${sel('[data-context-apply="reconcile"]:not([disabled])')}`);
  await confirmDialog("reconcile");
  await until(`${sel(`.ctx-card[data-id="${itBindP}"][data-status="active"]`)}`);

  // 7. Forget Perfumery skill -> consequence list -> CLI receipt returns "gone"
  await clickByText(`.ctx-card[data-id="${perfSkillId}"]`, "Забыть");
  await until(`${sel("dialog.editor-dialog[open] .pref-preview .pref-example")}`);
  const forgetSummary = await evaluate(`${sel("dialog.editor-dialog[open] .pref-preview .pref-example")}.textContent`);
  assert.match(forgetSummary, /Будет удалено безвозвратно/);
  assert.match(forgetSummary, /Записей: 4/);
  assert.match(forgetSummary, /Снимков версий: 3/);
  assert.match(forgetSummary, /Привязок: 1/);
  assert.match(forgetSummary, /Предложений: 2/);
  await confirmDialog("forget");
  await until(`!${sel(`.ctx-card[data-id="${perfSkillId}"]`)}`);
  assert.equal(cli(["personalization", "context", "receipt", "--stdin"], {
    audience: "owner", requestId: perfFollowUp.requestId,
  }).status, "gone");

  // 7b. CS-04 historical detail v1 on v2 skill (v2 current + diff + restore -> v3) & CS-05 two-tab stale_revision recovery
  await clickByText(`.ctx-card[data-id="${itSkillId}"]`, "Изменить");
  await until(`${sel('dialog.editor-dialog[open] textarea[name="body"]')}`);
  await until(`${sel('dialog.editor-dialog[open] [data-context-preview="save_skill"]:not([disabled])')}`);
  await setField("body", "Обновлённая версия IT навыка v2.");
  await clickPreview("save_skill");
  await confirmDialog("save_skill");
  await until(`${sel(`.ctx-card[data-id="${itSkillId}"]`)}?.textContent.includes("v2")`);

  await clickByText(`.ctx-card[data-id="${itSkillId}"]`, "Подробнее");
  await until(`${sel('dialog.editor-dialog[open] select[name="detailVersion"]')}`);
  assert.match(await evaluate(`${sel('dialog.editor-dialog[open] select[name="detailVersion"]')}.textContent`), /v2 \(текущая\)/);
  await setField("detailVersion", "1");
  await until(`${sel("dialog.editor-dialog[open] .ctx-diff")}`);
  await clickByText("dialog.editor-dialog[open]", "Восстановить эту версию");
  await clickPreview("restore");
  await confirmDialog("restore");
  await until(`${sel(`.ctx-card[data-id="${itSkillId}"]`)}?.textContent.includes("v3")`);

  // CS-05: two-tab stale_revision during save_skill -> Обновить ревизию -> diff + draft preserved -> apply succeeds
  const draftBody = "Черновик тела после конфликта CS-05.";
  await clickByText(`.ctx-card[data-id="${itSkillId}"]`, "Изменить");
  await until(`${sel('dialog.editor-dialog[open] textarea[name="body"]')}`);
  await until(`${sel('dialog.editor-dialog[open] [data-context-preview="save_skill"]:not([disabled])')}`);
  await setField("body", draftBody);
  await clickPreview("save_skill");
  await until(`${sel('[data-context-apply="save_skill"]:not([disabled])')}`);
  execFileSync(python, [
    "-c",
    [
      "import sys; from second_brain.vault import api as v",
      "r, sid = sys.argv[1], sys.argv[2]",
      "rev = v.context_owner_view(r)['revision']",
      "p = {'action': 'save_skill', 'skill': {'id': sid, 'title': 'Готовность релиза', 'body': 'Внешняя правка CS-05.'}}",
      "pr = v.context_owner_preview(r, p, rev)",
      "v.context_apply_owner_action(r, p, expected_revision=pr['revision'], reserved_ids=pr.get('reservedIds'), expected_target_fp=pr.get('expectedTargetFingerprint'))",
    ].join("; "),
    vaultRoot,
    itSkillId,
  ], {encoding: "utf8"});
  await clickTrusted('[data-context-apply="save_skill"]');
  await until(`${sel("dialog.editor-dialog[open] .pref-preview .field-error")}`);
  await clickByText("dialog.editor-dialog[open] .pref-preview", "Обновить ревизию");
  await until(`${sel("dialog.editor-dialog[open] .ctx-diff")}`);
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] textarea[name="body"]')}.value`), draftBody);
  await clickPreview("save_skill");
  await until(`${sel('[data-context-apply="save_skill"]:not([disabled])')}`);
  await clickTrusted('[data-context-apply="save_skill"]');
  await until(`!${sel("dialog.editor-dialog[open]")} && ${sel(`.ctx-card[data-id="${itSkillId}"]`)}?.textContent.includes("v5")`);

  // CS-25: human titles (not raw UUIDs) in .ctx-affected after preview
  await clickByText(`.ctx-card[data-id="${itBindP}"]`, "Изменить связь");
  await clickPreview("save_binding");
  await until(`${sel("dialog.editor-dialog[open] .ctx-affected")}`);
  const affectedTxt = await evaluate(`${sel("dialog.editor-dialog[open] .ctx-affected")}.textContent`);
  assert.ok(!affectedTxt.includes(ids.Home) && !affectedTxt.includes(ids.P), `Raw UUID in .ctx-affected: ${affectedTxt}`);
  await clickByText("dialog.editor-dialog[open]", "Отменить");
  await until(`!${sel("dialog.editor-dialog[open]")}`);

  // CS-23: #personalization URL params initialize filters
  await goHash(`#personalization?section=context&status=paused&targetKind=project&targetId=${encodeURIComponent(ids.Q)}`);
  await until(`${sel('.ctx-panel select[name="ctxStatus"]')}?.value === "paused"`);
  assert.equal(await evaluate(`${sel('.ctx-panel select[name="ctxTargetKind"]')}.value`), "project");
  assert.equal(await evaluate(`${sel('.ctx-panel select[name="ctxTargetProj"]')}.value`), ids.Q);
  await goHash("#personalization?section=context");
  await until(`${sel('.ctx-panel select[name="ctxStatus"]')}?.value === ""`);

  // 8. Target-type selector in #personalization?section=context
  await setField("ctxTargetKind", "source", ".ctx-panel");
  await until(`${sel('.ctx-panel input[name="ctxSourceKey"]')}?.getClientRects().length > 0`);
  await setField("ctxTargetKind", "report_template", ".ctx-panel");
  await until(`${sel('.ctx-panel input[name="ctxTemplateVersion"]')}?.getClientRects().length > 0`);
  await setField("ctxTargetKind", "project", ".ctx-panel");
  await setField("ctxTargetProj", ids.Q, ".ctx-panel");
  await until(`${sel(`.ctx-panel .ctx-card[data-kind="context_binding"]`)}?.textContent.includes("Витрина заказов")`);

  // 9. Verify "Связанные навыки" mounts cleanly (no error notice) across all remaining target views
  const mountedOk = (scope = "") => `${sel(scope ? scope + " .ctx-card-section .empty-state, " + scope + " .ctx-card-section .ctx-table" : ".ctx-card-section .empty-state, .ctx-card-section .ctx-table")}`;
  await goHash("#overview");
  await until(`${sel(".overview-context-skills .ctx-card-section details.ctx-compact-fold")} && ${mountedOk(".overview-context-skills")}`);

  // Environment note + declared `- mcp: metrics` with empty sourceContexts (no `-lab` block!)
  await goHash(`#record/${ids.Blue}`);
  await until(`${mountedOk('.env-source-skill-group[data-source-key="metrics"]')}`);
  assert.equal(await evaluate(`${sel('.env-source-skill-group[data-source-key="logs-lab"]')}`), null);
  await until(`document.querySelectorAll('.ctx-card-section .empty-state, .ctx-card-section .ctx-table').length >= 2`);

  // Plan, task, objective, saved gantt_group, unsaved virtual gantt_group hint
  await goHash(`#plan/${ids.plan_a}`);
  await until(`${mountedOk(".gantt-plan-skills")}`);
  await goHash(`#plan/${ids.plan_a}?task=${ids.T}`);
  await until(`${mountedOk(".gantt-inspector")}`);
  const inheritedTxt = await evaluate(`${sel(".gantt-inspector .ctx-card-section")}.textContent`);
  assert.ok(!inheritedTxt.includes(ids.Home) && !inheritedTxt.includes(ids.P), `Raw UUID in Откуда: ${inheritedTxt}`);
  await goHash(`#offplan-gantt?standalone=1&selected=${encodeURIComponent("task/" + ids.T_direct)}`);
  await until(`${mountedOk(".gantt-inspector")}`);
  await goHash(`#plan/${ids.plan_a}?row=${encodeURIComponent("objective/" + ids.objective_a)}`);
  await until(`${mountedOk(".gantt-inspector")}`);
  await goHash(`#plan/${ids.plan_a}?row=${encodeURIComponent("group/project/" + ids.P)}`);
  await until(`${mountedOk(".gantt-inspector")}`);
  await goHash(`#plan/${ids.plan_a}?row=${encodeURIComponent("group/project/" + ids.Q)}`);
  await until(`${sel(".gantt-inspector .ctx-virtual-hint")}?.textContent.includes("Связанные навыки")`);

  // OKR key_result
  await goHash(`#okr/${ids.kr_linked}`);
  await until(`${mountedOk()}`);

  // Reports: report_issue, weekly_review, report_series, report_template
  for (const hash of [
    `#reports/issue?id=${ids.report_issue_a}`,
    `#reports/issue?id=${ids.weekly_review_a}`,
    `#reports/series-detail?id=${ids.report_series_a}`,
    `#reports/template?id=${ids.report_template_custom}&version=2`,
  ]) {
    await goHash(hash);
    await until(`${mountedOk()}`);
  }

  // People: person, team
  await goHash(`#person/${ids.person_a}`);
  await until(`${mountedOk()}`);
  await goHash(`#people?team=${ids.team_a}`);
  await until(`${mountedOk()}`);

  const unexpected = diagnostics.filter(d => !d.includes("/api/personalization/context/apply") || !d.includes("409"));
  assert.deepEqual(unexpected, [], diagnostics);
  assert.equal(diagnostics.length, 1, diagnostics);
} finally {
  await close();
}
