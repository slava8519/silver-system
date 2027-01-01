import {uiText} from "../shared/i18n.js";
import {button, el, labelled, node, notice, option} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {
  buildEditorPayload, buildForkPayload, buildSaveBindingPayload, buildSavePairPayload, buildSaveSkillPayload,
  buildTargetLabel, collectExistingGroups, consequenceText, CONTEXT_OPERATIONS, contextActions,
  contextCoverages, contextEditorTitles, contextMatches, contextOperations, contextPurposes, contextTargetKinds,
  describeContextError, formatContextDateTime, fromLocalDateTimeInput, initEditorBaseSnapshot,
  mergeTargetTitles, TARGET_KINDS, toLocalDateTimeInput,
} from "./context-labels.js";
import {renderContextPreview} from "./context-preview.js";
import {mountSkillPicker} from "./context-picker.js";
import {refreshConflictRevision} from "./context-conflict.js";
import {buildDirectionProjectSelects, buildToggleSwitch, createPreviewTransaction} from "./preview-transaction.js";

export {
  buildDirectionProjectSelects, buildForkPayload, buildSaveBindingPayload, buildSavePairPayload,
  buildSaveSkillPayload, buildToggleSwitch, collectExistingGroups, renderContextPreview,
};

function buildSkillFieldsSection(form, initial = {}, {isNew = false} = {}) {
  const titleInput = el("input", {name: "title", required: true, maxLength: 96, value: initial.title || ""});
  const specSel = el("select", {name: "specVersion"});
  specSel.append(
    option("skill-spec/v2", uiText("Формат skill-spec/v2 (рекомендуется)")),
    option("skill-spec/v1", uiText("Прежний формат skill-spec/v1")),
  );
  specSel.value = initial.specVersion || (isNew ? "skill-spec/v2" : "skill-spec/v1");
  const bodyInput = el("textarea", {name: "body", rows: 6, required: true, value: initial.body || ""});
  bodyInput.placeholder = uiText("Опишите методику в Markdown без команд и личных данных…");
  const hintEl = node("p", "muted", "");
  const syncHint = () => {
    hintEl.textContent = specSel.value === "skill-spec/v2"
      ? uiText("skill-spec/v2: секция ### Правила (1–7 пунктов с ОБЯЗАТЕЛЬНО/ЗАПРЕЩЕНО/РЕКОМЕНДУЕТСЯ), до 500 токенов (~2200 знаков).")
      : uiText("До 96 символов в названии и до 8192 байт в тексте.");
  };
  specSel.addEventListener("change", syncHint);
  syncHint();
  form.append(el("div", {className: "pref-grid"},
    labelled(uiText("Название навыка"), titleInput),
    labelled(uiText("Формат спецификации"), specSel),
    labelled(uiText("Текст методики (Markdown)"), bodyInput),
    hintEl));
  return {
    titleInput, bodyInput, specSel,
    read: () => ({title: titleInput.value, body: bodyInput.value, specVersion: specSel.value}),
    setValues: (next, force = false) => {
      if (next.title != null && (force || !titleInput.value)) titleInput.value = next.title;
      if (next.body != null && (force || !bodyInput.value)) bodyInput.value = next.body;
      if (next.specVersion && (force || !initial.specVersion)) {
        specSel.value = next.specVersion;
        syncHint();
      }
    },
  };
}

function buildTargetSection(form, ctx, initialTarget, locked = false) {
  if (locked && initialTarget) {
    let current = initialTarget;
    const span = node("span", "", buildTargetLabel(current, ctx.targetTitles));
    form.append(el("p", {className: "ctx-target-fixed"}, node("strong", "", uiText("Область · ")), span));
    return {read: () => current, setValue: n => { if (n) { current = n; span.textContent = buildTargetLabel(n, ctx.targetTitles); } }};
  }
  const kindSel = el("select", {name: "targetKind"});
  for (const kind of TARGET_KINDS) kindSel.append(option(kind, contextTargetKinds[kind] || kind));
  const {dirSel, projSel} = buildDirectionProjectSelects({
    directions: ctx.directions, projects: ctx.projects, dirName: "targetDirection", projName: "targetProject",
  });
  const idInput = el("input", {name: "targetId", maxLength: 128, value: initialTarget?.id || ""});
  const srcInput = el("input", {name: "sourceKey", maxLength: 64, value: initialTarget?.sourceKey || ""});
  const verInput = el("input", {name: "templateVersion", type: "number", min: 1, value: initialTarget?.version || 1});
  const dirWrap = labelled(uiText("Направление"), dirSel), projWrap = labelled(uiText("Проект"), projSel);
  const idWrap = labelled(uiText("ID цели"), idInput), srcWrap = labelled(uiText("Ключ источника (mcp)"), srcInput), verWrap = labelled(uiText("Версия шаблона"), verInput);
  const sync = () => {
    const k = kindSel.value;
    dirWrap.hidden = k !== "direction" || !(ctx.directions || []).length;
    projWrap.hidden = k !== "project" || !(ctx.projects || []).length;
    idWrap.hidden = k === "vault" || !dirWrap.hidden || !projWrap.hidden;
    srcWrap.hidden = k !== "source";
    verWrap.hidden = k !== "report_template";
  };
  const setValue = t => {
    kindSel.value = t?.kind || "project";
    if (t?.id && t.kind === "direction") dirSel.value = t.id;
    else if (t?.id && t.kind === "project") projSel.value = t.id;
    idInput.value = t?.id || ""; srcInput.value = t?.sourceKey || ""; verInput.value = String(t?.version || 1); sync();
  };
  setValue(initialTarget);
  kindSel.addEventListener("change", sync);
  form.append(el("div", {className: "pref-grid"}, labelled(uiText("Тип цели"), kindSel), dirWrap, projWrap, idWrap, srcWrap, verWrap));
  return {
    setValue,
    read: () => {
      const k = kindSel.value;
      if (k === "vault") return {kind: "vault"};
      const id = k === "direction" && !dirWrap.hidden ? dirSel.value : k === "project" && !projWrap.hidden ? projSel.value : idInput.value.trim();
      if (k === "source") return {kind: "source", id, sourceKey: srcInput.value.trim()};
      if (k === "report_template") return {kind: "report_template", id, version: Number(verInput.value) || 1};
      return {kind: k, id};
    },
  };
}

function buildBindingFieldsSection(form, ctx, initial = {}, {needSkillPicker = false, lockTarget = false, onPickerChange = null} = {}) {
  const skillPicker = needSkillPicker ? mountSkillPicker(form, ctx, initial.skillId || "", {onSelectionChange: onPickerChange}) : null;
  let fixedSkillId = initial.skillId || "";
  const targetCtl = buildTargetSection(form, ctx, initial.target, lockTarget);
  const matchSel = el("select", {name: "match"}), coverageSel = el("select", {name: "coverage"}), purposeSel = el("select", {name: "purpose"});
  for (const [k, label] of Object.entries(contextMatches)) matchSel.append(option(k, label));
  for (const [k, label] of Object.entries(contextCoverages)) coverageSel.append(option(k, label));
  for (const [k, label] of Object.entries(contextPurposes)) purposeSel.append(option(k, label));
  matchSel.value = initial.match || "when"; coverageSel.value = initial.coverage || "self"; purposeSel.value = initial.purpose || "owner";
  const condInput = el("input", {name: "condition", maxLength: 240, value: initial.condition || ""});
  condInput.placeholder = uiText("Например: когда оцениваем готовность или риски срока");
  const condWrap = labelled(uiText("Условие срабатывания"), condInput);
  const whenNotInput = el("input", {name: "whenNot", maxLength: 180, value: initial.whenNot || ""});
  whenNotInput.placeholder = uiText("Например: когда спрашивают только дату срока без оценки риска");
  const whenNotWrap = labelled(uiText("Когда НЕ применять (when_not)"), whenNotInput);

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
  const coverageNote = node("p", "muted", "");
  const extraDetails = el("details", {className: "pref-details"}, node("summary", "", uiText("Дополнительные настройки (группа, порядок, срок)")));
  const groupInput = el("input", {name: "group", maxLength: 64, value: initial.group || ""});
  groupInput.setAttribute("list", "ctx-group-suggestions");
  const groupList = el("datalist", {id: "ctx-group-suggestions"});
  for (const grp of collectExistingGroups(ctx.items || [])) groupList.append(option(grp, grp));
  const orderInput = el("input", {name: "order", type: "number", min: 0, max: 999, value: initial.order ?? 100});
  const validInput = el("input", {name: "validUntil", type: "datetime-local", step: 1, value: toLocalDateTimeInput(initial.validUntil)});
  extraDetails.append(el("div", {className: "pref-grid"},
    labelled(uiText("Группа взаимозаменяемых правил (необязательно)"), groupInput), groupList,
    labelled(uiText("Порядок вывода (0–999)"), orderInput), labelled(uiText("Действует до · местное время, необязательно"), validInput)));
  if (initial.group || initial.validUntil || (initial.order != null && initial.order !== 100)) extraDetails.open = true;

  const syncUi = () => {
    condWrap.hidden = matchSel.value !== "when";
    condInput.required = matchSel.value === "when";
    whenNotWrap.hidden = matchSel.value !== "when";
    for (const box of Object.values(opBoxes)) box.disabled = allOpsBox.checked;
    coverageNote.textContent = coverageSel.value === "subtree"
      ? uiText("Правило также будет действовать на дочерние объекты этой области.")
      : uiText("Правило действует только на выбранный объект и не наследуется.");
  };
  matchSel.addEventListener("change", syncUi); allOpsBox.addEventListener("change", syncUi); coverageSel.addEventListener("change", syncUi);
  syncUi();
  form.append(el("div", {className: "pref-grid"},
    labelled(uiText("Когда применять"), matchSel), condWrap, whenNotWrap, opsFieldset,
    labelled(uiText("Охват"), coverageSel), coverageNote, labelled(uiText("Назначение результата"), purposeSel), extraDetails));
  return {
    isPickerReady: () => (skillPicker ? skillPicker.isReady() : true),
    read: () => ({
      skillId: skillPicker ? skillPicker.read() : fixedSkillId, target: targetCtl.read(), coverage: coverageSel.value,
      operations: allOpsBox.checked ? ["*"] : CONTEXT_OPERATIONS.filter(op => opBoxes[op].checked),
      purpose: purposeSel.value, match: matchSel.value, condition: condInput.value, whenNot: whenNotInput.value,
      group: groupInput.value, order: Number(orderInput.value), validUntil: fromLocalDateTimeInput(validInput.value),
    }),
    setValues: next => {
      if (next.skillId != null) { fixedSkillId = next.skillId; skillPicker?.setValue(next.skillId); }
      if (next.target != null) targetCtl.setValue(next.target);
      if (next.coverage != null) coverageSel.value = next.coverage;
      if (next.purpose != null) purposeSel.value = next.purpose;
      if (next.match != null) matchSel.value = next.match;
      if (next.condition !== undefined) condInput.value = next.condition || "";
      if (next.whenNot !== undefined) whenNotInput.value = next.whenNot || "";
      if (Array.isArray(next.operations)) {
        const hasAll = next.operations.includes("*");
        allOpsBox.checked = hasAll;
        for (const op of CONTEXT_OPERATIONS) opBoxes[op].checked = !hasAll && next.operations.includes(op);
      }
      if (next.group !== undefined) groupInput.value = next.group || "";
      if (next.order != null) orderInput.value = String(next.order);
      if (next.validUntil !== undefined) validInput.value = toLocalDateTimeInput(next.validUntil);
      if (next.group || next.validUntil || (next.order != null && next.order !== 100)) extraDetails.open = true;
      syncUi();
    },
  };
}

function setupRestoreField(form, opts) {
  const expired = Boolean(opts.validUntil && new Date(opts.validUntil).valueOf() <= Date.now());
  if (expired) form.append(node("p", "pref-caution", `${uiText("Срок действия снимка истёк")} (${formatContextDateTime(opts.validUntil)}). ${uiText("Укажите новый будущий срок или отметьте снятие ограничения.")}`));
  const clearBox = el("input", {type: "checkbox", name: "clearValidUntil", checked: expired});
  const input = el("input", {name: "validUntil", type: "datetime-local", step: 1, value: expired ? "" : toLocalDateTimeInput(opts.validUntil)});
  const wrap = labelled(uiText("Новый срок действия · необязательно"), input);
  const sync = () => { input.disabled = clearBox.checked; input.required = !clearBox.checked && expired; wrap.hidden = clearBox.checked; };
  clearBox.addEventListener("change", sync); sync();
  form.append(el("label", {className: "pref-steps"}, clearBox, uiText("Восстановить без срока действия")), wrap);
  return {read: () => (clearBox.checked ? {clear: true} : (fromLocalDateTimeInput(input.value) ? {validUntil: fromLocalDateTimeInput(input.value)} : {}))};
}

function setupReconcileField(form, opts) {
  const modes = opts.kind === "context_binding" && (opts.brokenScope || opts.scopeMismatch) ? ["confirm_scope", "accept_edit", "return_approved"] : ["accept_edit", "return_approved"];
  const sel = el("select", {name: "reconcileMode"});
  for (const m of modes) sel.append(option(m, contextActions[m] || m));
  sel.value = modes.includes(opts.reconcileMode) ? opts.reconcileMode : modes[0];
  form.append(labelled(uiText("Способ сверки"), sel));
  return () => sel.value;
}

function hydrateEditorFields({ctx, mode, opts, form, fieldsBox, skillSection, onHydrating, onSkillLoaded, onAcceptLoaded}) {
  if (skillSection && ((mode === "save_skill" && opts.skill?.id && opts.skill.body == null) || (mode === "fork" && opts.binding?.skillId))) {
    onHydrating(true);
    ctx.request("detail", {id: mode === "save_skill" ? opts.skill.id : opts.binding.skillId}).then(detail => {
      if (!form.isConnected) return;
      if (detail?.targetTitles) mergeTargetTitles(ctx.targetTitles, detail.targetTitles);
      skillSection.setValues({title: detail.fields?.title, body: detail.body, specVersion: detail.fields?.specVersion || detail.specVersion});
      onSkillLoaded(detail);
    }).catch(() => {}).finally(() => onHydrating(false));
  }
  if (mode !== "accept_edit") return;
  onHydrating(true);
  ctx.request("detail", {id: opts.id}).then(detail => {
    if (!form.isConnected) return;
    if (detail?.targetTitles) mergeTargetTitles(ctx.targetTitles, detail.targetTitles);
    fieldsBox.replaceChildren();
    const ch = detail.fields?.change || {};
    const acceptMeta = {subAction: ch.action || "save_pair", skillId: ch.skill?.id, skillRev: ch.skill?.revision, bindingId: ch.binding?.id, bindingRev: ch.binding?.revision};
    const nextSkill = ch.action === "save_pair" || ch.action === "save_skill"
      ? buildSkillFieldsSection(fieldsBox, {
        title: ch.skill?.title || "", body: detail.body || ch.skill?.body || "",
        specVersion: ch.skill?.specVersion || detail.specVersion || "",
      }, {isNew: !ch.skill?.id})
      : null;
    const nextBinding = ch.action === "save_pair" || ch.action === "save_binding" ? buildBindingFieldsSection(fieldsBox, ctx, ch.binding || {}, {needSkillPicker: false, lockTarget: false}) : null;
    onAcceptLoaded({acceptMeta, skillSection: nextSkill, bindingCtl: nextBinding});
  }).catch(err => { if (form.isConnected) fieldsBox.replaceChildren(notice(describeContextError(err))); }).finally(() => onHydrating(false));
}

function initEditorModeFields(st, ctx, mode, opts, fieldsBox, syncButtons) {
  if (mode === "save_pair") {
    st.skillSection = buildSkillFieldsSection(fieldsBox, opts.skill, {isNew: true});
    st.bindingCtl = buildBindingFieldsSection(fieldsBox, ctx, {...(opts.binding || {}), target: opts.target}, {lockTarget: Boolean(opts.target)});
  } else if (mode === "save_skill") st.skillSection = buildSkillFieldsSection(fieldsBox, opts.skill, {isNew: !opts.skill?.id});
  else if (mode === "fork") st.skillSection = buildSkillFieldsSection(fieldsBox, {title: opts.skillTitle || "", body: opts.body || "", specVersion: opts.specVersion}, {isNew: true});
  else if (mode === "save_binding") st.bindingCtl = buildBindingFieldsSection(fieldsBox, ctx, opts.binding || {skillId: opts.skill?.id, target: opts.target}, {needSkillPicker: !opts.binding, lockTarget: Boolean(opts.target || opts.binding), onPickerChange: syncButtons});
  else if (mode === "restore" && opts.kind === "context_binding") st.restoreState = setupRestoreField(fieldsBox, opts);
  else if (mode === "reconcile") st.readReconcileMode = setupReconcileField(fieldsBox, opts);
  else if (mode === "accept_edit") fieldsBox.append(node("p", "muted", uiText("Загружаем предложение…")));
}

export function openContextEditor(ctx, mode, opts = {}) {
  if (editorDialogOpen()) return null;
  const form = node("form", "pref-form ctx-editor-form");
  const infoText = consequenceText(mode, opts);
  if (infoText) form.append(node("p", ["forget", "revoke", "pause", "bulk_forget_proposals"].includes(mode) ? "pref-caution" : "muted", infoText));
  const fieldsBox = el("div", {className: "pref-grid"});
  form.append(fieldsBox);

  const st = {
    skillSection: null, bindingCtl: null, restoreState: null, readReconcileMode: null, acceptMeta: null,
    dirty: false, hydrating: false,
    activeRevision: ctx.revision || "",
    recordRevision: mode === "save_skill" ? (opts.skill?.revision || "") : mode === "save_binding" ? (opts.binding?.revision || "") : "",
    baseSnapshot: initEditorBaseSnapshot(mode, opts),
  };
  const previewBox = el("div", {className: "pref-preview", role: "status"});
  const previewBtn = button(uiText("Проверить изменения"), "button button-secondary");
  const applyLabel = mode === "accept_edit" ? contextActions.accept_edited : (contextActions[mode] || uiText("Применить"));
  const applyBtn = button(applyLabel, ["forget", "revoke", "bulk_forget_proposals"].includes(mode) ? "button pref-danger" : "button button-primary");
  const cancelBtn = button(uiText("Отменить"), "button button-secondary", () => session.requestClose());
  applyBtn.dataset.contextApply = mode; previewBtn.dataset.contextPreview = mode;

  let tx = null;
  const syncButtons = () => {
    const busy = Boolean(tx?.isBusy());
    const pickerOk = !st.bindingCtl || st.bindingCtl.isPickerReady();
    previewBtn.disabled = busy || st.hydrating || !pickerOk || (mode === "accept_edit" && !st.acceptMeta);
    applyBtn.disabled = busy || st.hydrating || !tx?.canApply();
    cancelBtn.disabled = Boolean(tx?.state.applying);
  };

  initEditorModeFields(st, ctx, mode, opts, fieldsBox, syncButtons);
  form.append(previewBox, el("div", {className: "work-tools"}, cancelBtn, previewBtn, applyBtn));
  form.addEventListener("submit", event => event.preventDefault());
  const session = openEditorDialog({
    title: contextEditorTitles[mode]?.(opts) || uiText("Редактирование"),
    context: opts.target ? buildTargetLabel(opts.target, ctx.targetTitles) : (ctx.vault || ""),
    content: form,
    size: ["save_pair", "save_skill", "save_binding", "fork", "accept_edit", "reconcile"].includes(mode) ? "full" : "compact",
    trigger: opts.trigger || ctx.trigger, isDirty: () => st.dirty, isBusy: () => Boolean(tx?.isBusy()),
  });

  tx = createPreviewTransaction({
    host: form,
    previewBox,
    getRevision: () => st.activeRevision,
    setRevision: rev => { st.activeRevision = rev; },
    isPreviewBlocked: () => st.hydrating || (mode === "accept_edit" && !st.acceptMeta) || (st.bindingCtl && !st.bindingCtl.isPickerReady()) || !form.reportValidity(),
    isApplyBlocked: () => st.hydrating,
    requireUnchangedOnError: true,
    buildPayload: () => buildEditorPayload(mode, opts, st),
    requestPreview: ({payload, revision}) => ctx.request("preview", {payload, revision}),
    requestApply: ({payload, revision, token}) => ctx.request("apply", {payload, revision, token}),
    renderPreview(res) {
      if (res?.targetTitles) mergeTargetTitles(ctx.targetTitles, res.targetTitles);
      renderContextPreview(previewBox, mode, res, ctx.targetTitles, opts);
    },
    describeError: describeContextError,
    onStateChange: syncButtons,
    onApplied: async result => {
      if (result?.revision) ctx.revision = result.revision;
      st.dirty = false;
      await ctx.refresh?.(mode, result);
      session.close();
    },
    onRefreshConflict: () => refreshConflictRevision({
      ctx, mode, opts, previewBox,
      readDraft: () => (mode === "save_skill" ? st.skillSection.read() : st.bindingCtl?.read()),
      applyDraft: next => (mode === "save_skill" ? st.skillSection.setValues(next, true) : st.bindingCtl?.setValues(next)),
      getBaseSnapshot: () => st.baseSnapshot,
      onRevisions: ({activeRevision: aRev, recordRevision: rRev}) => { if (aRev) st.activeRevision = aRev; if (rRev) st.recordRevision = rRev; },
      onMerged: serverSnap => { st.baseSnapshot = serverSnap; tx.invalidate(true); },
    }),
  });

  hydrateEditorFields({
    ctx, mode, opts, form, fieldsBox, skillSection: st.skillSection,
    onHydrating: flag => { st.hydrating = flag; if (form.isConnected) syncButtons(); },
    onSkillLoaded: d => {
      if (mode === "save_skill") {
        if (!st.recordRevision && d.revision) st.recordRevision = d.revision;
        st.baseSnapshot = {title: d.fields?.title ?? opts.skill?.title ?? "", body: d.body ?? ""};
      }
    },
    onAcceptLoaded: next => { st.acceptMeta = next.acceptMeta; st.skillSection = next.skillSection || st.skillSection; st.bindingCtl = next.bindingCtl || st.bindingCtl; syncButtons(); },
  });

  syncButtons();
  form.addEventListener("input", () => { st.dirty = true; tx.invalidate(true); });
  form.addEventListener("change", ev => { st.dirty = true; tx.invalidate(true); if (mode === "reconcile" && ev.target?.name === "reconcileMode") tx.runPreview(); });
  previewBtn.addEventListener("click", () => tx.runPreview());
  applyBtn.addEventListener("click", ev => tx.runApply(ev));
  if (["configure", "pause", "resume", "revoke", "forget", "bulk_forget_proposals", "reconcile", "accept", "reject"].includes(mode)) tx.runPreview();
  return session;
}
