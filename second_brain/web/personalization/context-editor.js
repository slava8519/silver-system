import {uiText} from "../shared/i18n.js";
import {button, el, labelled, node, notice, option} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {
  buildForkPayload, buildSaveBindingPayload, buildSavePairPayload, buildSaveSkillPayload, buildTargetLabel,
  collectExistingGroups, consequenceText, CONTEXT_OPERATIONS, contextActions, contextCoverages, contextMatches,
  contextOperations, contextPurposes, contextTargetKinds, describeContextError, formatContextDateTime,
  formatSnapshotSummary, fromLocalDateTimeInput, TARGET_KINDS, toLocalDateTimeInput,
} from "./context-labels.js";

export {buildForkPayload, buildSaveBindingPayload, buildSavePairPayload, buildSaveSkillPayload, collectExistingGroups};

function buildSkillFieldsSection(form, initial = {}) {
  const titleInput = el("input", {name: "title", required: true, maxLength: 96, value: initial.title || ""});
  const bodyInput = el("textarea", {name: "body", rows: 6, required: true, value: initial.body || ""});
  bodyInput.placeholder = uiText("Опишите методику в Markdown без команд и личных данных…");
  const wrap = el("div", {className: "pref-grid"},
    labelled(uiText("Название навыка"), titleInput),
    labelled(uiText("Текст методики (Markdown)"), bodyInput),
    node("p", "muted", uiText("До 96 символов в названии и до 8192 байт в тексте.")));
  form.append(wrap);
  return {
    titleInput, bodyInput,
    read: () => ({title: titleInput.value, body: bodyInput.value}),
    setValues: (next, force = false) => {
      if (next.title != null && (force || !titleInput.value)) titleInput.value = next.title;
      if (next.body != null && (force || !bodyInput.value)) bodyInput.value = next.body;
    },
  };
}

function buildTargetSection(form, ctx, initialTarget, locked = false) {
  if (locked && initialTarget) {
    form.append(el("p", {className: "ctx-target-fixed"},
      node("strong", "", uiText("Область · ")),
      node("span", "", buildTargetLabel(initialTarget, ctx.targetTitles))));
    return () => initialTarget;
  }
  const kindSel = el("select", {name: "targetKind"});
  for (const kind of TARGET_KINDS) kindSel.append(option(kind, contextTargetKinds[kind] || kind));
  kindSel.value = initialTarget?.kind || "project";
  const dirSel = el("select", {name: "targetDirection"});
  for (const d of ctx.directions || []) dirSel.append(option(d.id, d.title || d.id));
  const projSel = el("select", {name: "targetProject"});
  for (const p of ctx.projects || []) projSel.append(option(p.id, p.title || p.id));
  const idInput = el("input", {name: "targetId", maxLength: 128, value: initialTarget?.id || ""});
  const sourceKeyInput = el("input", {name: "sourceKey", maxLength: 64, value: initialTarget?.sourceKey || ""});
  const tplVerInput = el("input", {name: "templateVersion", type: "number", min: 1, value: initialTarget?.version || 1});
  const dirWrap = labelled(uiText("Направление"), dirSel);
  const projWrap = labelled(uiText("Проект"), projSel);
  const idWrap = labelled(uiText("ID цели"), idInput);
  const srcWrap = labelled(uiText("Ключ источника (mcp)"), sourceKeyInput);
  const verWrap = labelled(uiText("Версия шаблона"), tplVerInput);
  if (initialTarget?.id && kindSel.value === "direction") dirSel.value = initialTarget.id;
  if (initialTarget?.id && kindSel.value === "project") projSel.value = initialTarget.id;

  function sync() {
    const k = kindSel.value;
    dirWrap.hidden = k !== "direction" || !(ctx.directions || []).length;
    projWrap.hidden = k !== "project" || !(ctx.projects || []).length;
    idWrap.hidden = k === "vault" || (!dirWrap.hidden) || (!projWrap.hidden);
    srcWrap.hidden = k !== "source";
    verWrap.hidden = k !== "report_template";
  }
  kindSel.addEventListener("change", sync);
  sync();
  form.append(el("div", {className: "pref-grid"}, labelled(uiText("Тип цели"), kindSel), dirWrap, projWrap, idWrap, srcWrap, verWrap));
  return () => {
    const k = kindSel.value;
    if (k === "vault") return {kind: "vault"};
    const id = k === "direction" && !dirWrap.hidden ? dirSel.value
      : k === "project" && !projWrap.hidden ? projSel.value
      : idInput.value.trim();
    if (k === "source") return {kind: "source", id, sourceKey: sourceKeyInput.value.trim()};
    if (k === "report_template") return {kind: "report_template", id, version: Number(tplVerInput.value) || 1};
    return {kind: k, id};
  };
}

async function loadAllEligibleSkills(request) {
  const collected = [];
  const seen = new Set();
  let offset = 0;
  for (let page = 0; page < 20; page++) {
    const data = await request("view", {offset, limit: 50});
    for (const row of data?.items || []) {
      if (row.kind === "context_skill" && (row.status === "active" || row.status === "paused") && !seen.has(row.id)) {
        seen.add(row.id);
        collected.push(row);
      }
    }
    if (data?.nextOffset == null || data.nextOffset <= offset) break;
    offset = data.nextOffset;
  }
  return collected;
}

function buildSkillPickerSection(form, ctx, initialSkillId = "") {
  const search = el("input", {type: "search", name: "skillSearch", placeholder: uiText("Поиск навыка по названию…")});
  const picker = el("select", {name: "skillId", required: true});
  const previewBox = el("div", {className: "ctx-skill-preview muted"});
  let allSkills = (ctx.skills || []).filter(s => s.status === "active" || s.status === "paused");
  function fillOptions() {
    const q = search.value.trim().toLowerCase(), prev = picker.value || initialSkillId;
    picker.replaceChildren();
    const filtered = allSkills.filter(s => !q || (s.title || "").toLowerCase().includes(q) || s.id.includes(q));
    if (!filtered.length) picker.append(option("", uiText("Подходящих навыков не найдено")));
    for (const s of filtered) picker.append(option(s.id, `${s.title} · v${s.version}`));
    if (prev && filtered.some(s => s.id === prev)) picker.value = prev;
  }
  async function loadSelectedPreview() {
    if (!picker.value) { previewBox.textContent = ""; return; }
    previewBox.textContent = uiText("Загружаем текст навыка…");
    try {
      const d = await ctx.request("detail", {id: picker.value});
      if (previewBox.isConnected) previewBox.textContent = d.body || "";
    } catch { if (previewBox.isConnected) previewBox.textContent = ""; }
  }
  fillOptions();
  if (typeof ctx.request === "function") {
    loadAllEligibleSkills(ctx.request).then(fullSkills => {
      if (!picker.isConnected) return;
      if (fullSkills.length) allSkills = fullSkills;
      fillOptions();
      loadSelectedPreview();
    }).catch(() => {});
  } else if (picker.value) loadSelectedPreview();
  search.addEventListener("input", () => { fillOptions(); loadSelectedPreview(); });
  picker.addEventListener("change", loadSelectedPreview);
  form.append(el("div", {className: "pref-grid"}, labelled(uiText("Поиск навыка"), search), labelled(uiText("Выбранный навык"), picker), previewBox));
  return () => picker.value;
}

function buildBindingFieldsSection(form, ctx, initial = {}, {needSkillPicker = false, lockTarget = false} = {}) {
  const readSkillId = needSkillPicker ? buildSkillPickerSection(form, ctx, initial.skillId || "") : () => initial.skillId || "";
  const readTarget = buildTargetSection(form, ctx, initial.target, lockTarget);
  const matchSel = el("select", {name: "match"});
  for (const [k, label] of Object.entries(contextMatches)) matchSel.append(option(k, label));
  matchSel.value = initial.match || "when";
  const condInput = el("input", {name: "condition", maxLength: 240, value: initial.condition || ""});
  condInput.placeholder = uiText("Например: когда оцениваем готовность или риски срока");
  const condWrap = labelled(uiText("Условие срабатывания"), condInput);

  const opsFieldset = el("fieldset", {className: "pref-steps"}, node("legend", "", uiText("Применимые действия")));
  const initialOps = Array.isArray(initial.operations) && initial.operations.length ? initial.operations : ["*"];
  const allOpsBox = el("input", {type: "checkbox", name: "opAll", checked: initialOps.includes("*")});
  opsFieldset.append(el("label", {}, allOpsBox, contextOperations["*"]));
  const opBoxes = {};
  for (const op of CONTEXT_OPERATIONS) {
    const box = el("input", {type: "checkbox", name: "op_" + op, checked: !initialOps.includes("*") && initialOps.includes(op)});
    opBoxes[op] = box;
    opsFieldset.append(el("label", {}, box, contextOperations[op]));
  }

  const coverageSel = el("select", {name: "coverage"});
  for (const [k, label] of Object.entries(contextCoverages)) coverageSel.append(option(k, label));
  coverageSel.value = initial.coverage || "self";
  const coverageNote = node("p", "muted", "");

  const purposeSel = el("select", {name: "purpose"});
  for (const [k, label] of Object.entries(contextPurposes)) purposeSel.append(option(k, label));
  purposeSel.value = initial.purpose || "owner";

  const extraDetails = el("details", {className: "pref-details"}, node("summary", "", uiText("Дополнительные настройки (группа, порядок, срок)")));
  const groupInput = el("input", {name: "group", maxLength: 64, value: initial.group || ""});
  groupInput.setAttribute("list", "ctx-group-suggestions");
  const groupList = el("datalist", {id: "ctx-group-suggestions"});
  for (const grp of collectExistingGroups(ctx.items || [])) groupList.append(option(grp, grp));
  const orderInput = el("input", {name: "order", type: "number", min: 0, max: 999, value: initial.order ?? 100});
  const validInput = el("input", {name: "validUntil", type: "datetime-local", step: 1, value: toLocalDateTimeInput(initial.validUntil)});
  extraDetails.append(el("div", {className: "pref-grid"},
    labelled(uiText("Группа взаимозаменяемых правил (необязательно)"), groupInput),
    groupList,
    labelled(uiText("Порядок вывода (0–999)"), orderInput),
    labelled(uiText("Действует до · местное время, необязательно"), validInput)));
  if (initial.group || initial.validUntil || (initial.order != null && initial.order !== 100)) extraDetails.open = true;
  function syncUi() {
    condWrap.hidden = matchSel.value !== "when";
    condInput.required = matchSel.value === "when";
    for (const box of Object.values(opBoxes)) box.disabled = allOpsBox.checked;
    coverageNote.textContent = coverageSel.value === "subtree"
      ? uiText("Правило также будет действовать на дочерние объекты этой области.")
      : uiText("Правило действует только на выбранный объект и не наследуется.");
  }
  matchSel.addEventListener("change", syncUi);
  allOpsBox.addEventListener("change", syncUi);
  coverageSel.addEventListener("change", syncUi);
  syncUi();

  form.append(el("div", {className: "pref-grid"},
    labelled(uiText("Когда применять"), matchSel), condWrap, opsFieldset,
    labelled(uiText("Охват"), coverageSel), coverageNote,
    labelled(uiText("Назначение результата"), purposeSel), extraDetails));

  return () => ({
    skillId: readSkillId(), target: readTarget(), coverage: coverageSel.value,
    operations: allOpsBox.checked ? ["*"] : CONTEXT_OPERATIONS.filter(op => opBoxes[op].checked),
    purpose: purposeSel.value, match: matchSel.value, condition: condInput.value,
    group: groupInput.value, order: Number(orderInput.value), validUntil: fromLocalDateTimeInput(validInput.value),
  });
}

function renderFirstApprovalExample(wrap, ex, targetTitles) {
  if (!ex || typeof ex !== "object") return;
  const box = el("div", {className: "pref-example"});
  box.append(node("strong", "", uiText("Пример передачи клиенту")));
  const head = [ex.title, ex.version ? `v${ex.version}` : "", ex.skillId].filter(Boolean).join(" · ");
  if (head) box.append(node("p", "", head));
  const meta = [ex.scope ? buildTargetLabel(ex.scope, targetTitles) : "",
    ex.match === "always" ? contextMatches.always : (ex.condition || "")].filter(Boolean).join(" · ");
  if (meta) box.append(node("p", "muted", meta));
  if (ex.body) box.append(node("pre", "ctx-sim-body", ex.body.length > 280 ? ex.body.slice(0, 279) + "…" : ex.body));
  wrap.append(box);
}

function renderForgetPlan(wrap, fp, opts) {
  if (!fp || typeof fp !== "object") return;
  const summary = el("div", {className: "pref-example"});
  summary.append(node("strong", "", uiText("Будет удалено безвозвратно")),
    node("p", "", [`${uiText("Записей")}: ${(fp.ids || []).length}`, `${uiText("Снимков версий")}: ${fp.versionsCount ?? 0}`,
      `${uiText("Привязок")}: ${fp.bindingsCount ?? 0}`, `${uiText("Предложений")}: ${fp.proposalsCount ?? 0}`].join(" · ")));
  if (opts?.kind === "context_binding") summary.append(node("p", "muted", uiText("Связанный ситуативный навык останется в библиотеке.")));
  wrap.append(summary);
}

export function renderContextPreview(box, mode, previewRes, targetTitles = null, opts = {}) {
  box.replaceChildren();
  const wrap = el("div", {className: "pref-grid"});
  if (previewRes.firstApproval) {
    wrap.append(el("p", {className: "pref-caution"},
      uiText("Первое одобрение: ИИ-клиент получит текст навыка, область, ID и версию при подходящем запросе. Эти данные могут остаться в истории чата.")));
    renderFirstApprovalExample(wrap, previewRes.firstApprovalExample, targetTitles);
  }
  for (const w of previewRes.warnings || []) wrap.append(node("p", "pref-caution", w));
  if (previewRes.before?.diff?.approvedText != null || previewRes.before?.diff?.currentText != null) {
    wrap.append(el("div", {className: "pref-pair ctx-diff"},
      el("div", {}, node("span", "muted", uiText("Одобрено")), node("pre", "ctx-sim-body", previewRes.before.diff.approvedText || "—")),
      el("div", {}, node("span", "muted", uiText("В файле")), node("pre", "ctx-sim-body", previewRes.before.diff.currentText || "—"))));
  }
  if (previewRes.before?.forgetPlan) renderForgetPlan(wrap, previewRes.before.forgetPlan, opts);
  if (previewRes.before || previewRes.after) {
    const pair = el("div", {className: "pref-pair"},
      el("div", {}, node("span", "muted", uiText("Сейчас")), node("p", "", formatSnapshotSummary(previewRes.before, targetTitles))),
      el("div", {}, node("span", "muted", uiText("После")), node("p", "", formatSnapshotSummary(previewRes.after, targetTitles))));
    wrap.append(pair);
  }
  const affected = Array.isArray(previewRes.affected) ? previewRes.affected : [];
  const count = previewRes.affectedCount ?? affected.length;
  if (count > 0) {
    const open = ["save_skill", "forget", "reconcile", "pause", "revoke"].includes(mode);
    const details = el("details", {className: "ctx-affected", open},
      node("summary", "", uiText("Затронутые привязки и записи · ") + count));
    for (const entry of affected) {
      const label = typeof entry === "string"
        ? entry
        : [entry.title || entry.id, entry.target ? buildTargetLabel(entry.target, targetTitles) : "", entry.version ? `v${entry.version}` : ""].filter(Boolean).join(" · ");
      details.append(node("p", "muted", label));
    }
    wrap.append(details);
  }
  box.append(wrap);
}

const EDITOR_TITLES = {
  save_pair: () => uiText("Создать навык для карточки"),
  save_skill: opts => opts.skill ? uiText("Изменить навык во всех местах") : uiText("Новый ситуативный навык"),
  save_binding: opts => opts.binding ? uiText("Изменить связь") : uiText("Привязать существующий навык"),
  fork: () => uiText("Создать копию навыка для карточки"),
  pause: () => uiText("Приостановить запись"),
  resume: () => uiText("Возобновить запись"),
  revoke: () => uiText("Отозвать запись"),
  forget: () => uiText("Забыть запись"),
  configure: () => uiText("Изменить режим ситуативных навыков"),
  restore: () => uiText("Восстановить версию"),
  reconcile: () => uiText("Сверка внешней правки"),
  accept: () => uiText("Принять предложение"),
  accept_edit: () => uiText("Уточнить и принять предложение"),
  reject: () => uiText("Отклонить предложение"),
};

function setupRestoreField(form, opts) {
  const expired = Boolean(opts.validUntil && new Date(opts.validUntil).valueOf() <= Date.now());
  if (expired) {
    form.append(node("p", "pref-caution",
      `${uiText("Срок действия снимка истёк")} (${formatContextDateTime(opts.validUntil)}). ${uiText("Укажите новый будущий срок или отметьте снятие ограничения.")}`));
  }
  const clearBox = el("input", {type: "checkbox", name: "clearValidUntil", checked: expired});
  const input = el("input", {name: "validUntil", type: "datetime-local", step: 1, value: expired ? "" : toLocalDateTimeInput(opts.validUntil)});
  const wrap = labelled(uiText("Новый срок действия · необязательно"), input);
  const sync = () => { input.disabled = clearBox.checked; wrap.hidden = clearBox.checked; };
  clearBox.addEventListener("change", sync);
  sync();
  form.append(el("label", {className: "pref-steps"}, clearBox, uiText("Восстановить без срока действия")), wrap);
  return {
    read: () => {
      if (clearBox.checked) return {clear: true};
      const vu = fromLocalDateTimeInput(input.value);
      return vu ? {validUntil: vu} : (opts.validUntil ? {clear: true} : {});
    },
  };
}

function setupReconcileField(form, opts) {
  const modes = opts.kind === "context_binding" && opts.brokenScope
    ? ["confirm_scope", "accept_edit", "return_approved"]
    : ["accept_edit", "return_approved"];
  const sel = el("select", {name: "reconcileMode"});
  for (const m of modes) sel.append(option(m, contextActions[m] || m));
  sel.value = modes.includes(opts.reconcileMode) ? opts.reconcileMode : modes[0];
  form.append(labelled(uiText("Способ сверки"), sel));
  return () => sel.value;
}

function buildEditorPayload(mode, opts, {skillSection, readBinding, restoreState, readReconcileMode, acceptMeta}) {
  if (mode === "save_pair") return buildSavePairPayload({skill: skillSection.read(), binding: readBinding()});
  if (mode === "save_skill") return buildSaveSkillPayload({id: opts.skill?.id, revision: opts.skill?.revision, ...skillSection.read()});
  if (mode === "save_binding") return buildSaveBindingPayload({id: opts.binding?.id, revision: opts.binding?.revision, ...readBinding()});
  if (mode === "fork") return buildForkPayload({bindingId: opts.binding.id, ...skillSection.read()});
  if (mode === "configure") return {action: "configure", enabled: Boolean(opts.enabled), proposals: Boolean(opts.proposals)};
  if (mode === "restore") {
    const p = {action: "restore", id: opts.id, version: opts.version};
    if (restoreState) {
      const r = restoreState.read();
      if (r.clear) p.validUntil = null;
      else if (r.validUntil) p.validUntil = r.validUntil;
    }
    return p;
  }
  if (mode === "reconcile") return {action: "reconcile", id: opts.id, mode: readReconcileMode ? readReconcileMode() : opts.reconcileMode};
  if (mode === "accept_edit") {
    const sub = acceptMeta?.subAction;
    let change;
    if (sub === "save_pair") change = buildSavePairPayload({skill: skillSection.read(), binding: readBinding()});
    else if (sub === "save_skill") change = buildSaveSkillPayload({id: acceptMeta.skillId, revision: acceptMeta.skillRev, ...skillSection.read()});
    else change = buildSaveBindingPayload({id: acceptMeta.bindingId, revision: acceptMeta.bindingRev, ...readBinding()});
    return {action: "accept", id: opts.id, change};
  }
  return {action: mode, id: opts.id};
}

export function openContextEditor(ctx, mode, opts = {}) {
  if (editorDialogOpen()) return null;
  const form = node("form", "pref-form ctx-editor-form");
  const infoText = consequenceText(mode, opts);
  if (infoText) form.append(node("p", ["forget", "revoke", "pause"].includes(mode) ? "pref-caution" : "muted", infoText));

  const fieldsBox = el("div", {className: "pref-grid"});
  form.append(fieldsBox);
  let skillSection = null, readBinding = null, restoreState = null, readReconcileMode = null, acceptMeta = null;
  if (mode === "save_pair") {
    skillSection = buildSkillFieldsSection(fieldsBox, opts.skill);
    readBinding = buildBindingFieldsSection(fieldsBox, ctx, {target: opts.target}, {lockTarget: Boolean(opts.target)});
  } else if (mode === "save_skill") {
    skillSection = buildSkillFieldsSection(fieldsBox, opts.skill);
  } else if (mode === "fork") {
    skillSection = buildSkillFieldsSection(fieldsBox, {title: opts.skillTitle || "", body: opts.body || ""});
  } else if (mode === "save_binding") {
    readBinding = buildBindingFieldsSection(fieldsBox, ctx, opts.binding || {skillId: opts.skill?.id, target: opts.target}, {
      needSkillPicker: !opts.binding, lockTarget: Boolean(opts.target || opts.binding),
    });
  } else if (mode === "restore" && opts.kind === "context_binding") {
    restoreState = setupRestoreField(fieldsBox, opts);
  } else if (mode === "reconcile") {
    readReconcileMode = setupReconcileField(fieldsBox, opts);
  } else if (mode === "accept_edit") {
    fieldsBox.append(node("p", "muted", uiText("Загружаем предложение…")));
  }

  const previewBox = el("div", {className: "pref-preview", role: "status"});
  const previewBtn = button(uiText("Проверить изменения"), "button button-secondary");
  const applyLabel = mode === "accept_edit" ? contextActions.accept_edited : (contextActions[mode] || uiText("Применить"));
  const applyBtn = button(applyLabel, ["forget", "revoke"].includes(mode) ? "button pref-danger" : "button button-primary");
  const cancelBtn = button(uiText("Отменить"), "button button-secondary", () => session.requestClose());
  applyBtn.disabled = true;
  applyBtn.dataset.contextApply = mode;
  previewBtn.dataset.contextPreview = mode;
  form.append(previewBox, el("div", {className: "work-tools"}, cancelBtn, previewBtn, applyBtn));
  form.addEventListener("submit", event => event.preventDefault());

  let dirty = false, busy = false, reviewed = null, activeRevision = ctx.revision || "";
  const session = openEditorDialog({
    title: EDITOR_TITLES[mode]?.(opts) || uiText("Редактирование"),
    context: opts.target ? buildTargetLabel(opts.target, ctx.targetTitles) : (ctx.vault || ""),
    content: form,
    size: ["save_pair", "save_skill", "save_binding", "fork", "accept_edit", "reconcile"].includes(mode) ? "full" : "compact",
    trigger: opts.trigger || ctx.trigger,
    isDirty: () => dirty,
    isBusy: () => busy,
  });

  if (skillSection && ((mode === "save_skill" && opts.skill?.id && opts.skill.body == null) || (mode === "fork" && opts.binding?.skillId))) {
    const sid = mode === "save_skill" ? opts.skill.id : opts.binding.skillId;
    ctx.request("detail", {id: sid}).then(detail => {
      if (form.isConnected) skillSection.setValues({title: detail.fields?.title, body: detail.body});
    }).catch(() => {});
  }
  if (mode === "accept_edit") {
    ctx.request("detail", {id: opts.id}).then(detail => {
      if (!form.isConnected) return;
      fieldsBox.replaceChildren();
      const ch = detail.fields?.change || {};
      acceptMeta = {subAction: ch.action || "save_pair", skillId: ch.skill?.id, skillRev: ch.skill?.revision, bindingId: ch.binding?.id, bindingRev: ch.binding?.revision};
      if (ch.action === "save_pair" || ch.action === "save_skill") {
        skillSection = buildSkillFieldsSection(fieldsBox, {title: ch.skill?.title || "", body: detail.body || ch.skill?.body || ""});
      }
      if (ch.action === "save_pair" || ch.action === "save_binding") {
        readBinding = buildBindingFieldsSection(fieldsBox, ctx, ch.binding || {}, {needSkillPicker: false, lockTarget: false});
      }
    }).catch(err => {
      if (form.isConnected) fieldsBox.replaceChildren(notice(describeContextError(err)));
    });
  }

  const invalidate = () => { reviewed = null; applyBtn.disabled = true; };
  function showError(error) {
    invalidate();
    previewBox.replaceChildren(notice(describeContextError(error)));
    const refreshBtn = button(uiText("Обновить ревизию"), "pager-action", async () => {
      refreshBtn.disabled = true;
      try {
        const fresh = await ctx.request("view", {limit: 1});
        if (fresh?.revision) activeRevision = fresh.revision;
        if (previewBox.isConnected) previewBox.replaceChildren(node("p", "muted", uiText("Ревизия обновлена. Нажмите «Проверить изменения».")));
      } catch (e) {
        if (previewBox.isConnected) previewBox.replaceChildren(notice(describeContextError(e)));
      }
    });
    previewBox.append(refreshBtn);
  }

  async function runPreview() {
    if (busy || (mode === "accept_edit" && !acceptMeta) || !form.reportValidity()) return;
    busy = true;
    invalidate();
    previewBtn.disabled = true;
    previewBox.replaceChildren(node("span", "muted", uiText("Сверяем…")));
    try {
      const payload = buildEditorPayload(mode, opts, {skillSection, readBinding, restoreState, readReconcileMode, acceptMeta});
      const res = await ctx.request("preview", {payload, revision: activeRevision});
      if (!form.isConnected) return;
      activeRevision = res.revision || activeRevision;
      reviewed = {payload, revision: activeRevision, token: res.token};
      renderContextPreview(previewBox, mode, res, ctx.targetTitles, opts);
      applyBtn.disabled = false;
    } catch (error) {
      if (form.isConnected) showError(error);
    } finally {
      busy = false;
      if (form.isConnected) previewBtn.disabled = false;
    }
  }

  async function runApply(event) {
    if (busy || !reviewed || (event && event.isTrusted === false)) return;
    busy = true;
    previewBtn.disabled = applyBtn.disabled = cancelBtn.disabled = true;
    try {
      const result = await ctx.request("apply", reviewed);
      dirty = false;
      session.close();
      await ctx.refresh?.(mode, result);
    } catch (error) {
      if (form.isConnected) showError(error);
    } finally {
      busy = false;
      if (form.isConnected) {
        previewBtn.disabled = cancelBtn.disabled = false;
        applyBtn.disabled = !reviewed;
      }
    }
  }

  form.addEventListener("input", () => { dirty = true; invalidate(); });
  form.addEventListener("change", () => { if (mode === "reconcile") runPreview(); });
  previewBtn.addEventListener("click", runPreview);
  applyBtn.addEventListener("click", runApply);
  if (["configure", "pause", "resume", "revoke", "forget", "reconcile", "accept", "reject"].includes(mode)) runPreview();
  return session;
}
