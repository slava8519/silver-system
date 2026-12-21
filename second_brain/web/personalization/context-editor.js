import {uiText} from "../shared/i18n.js";
import {button, el, labelled, node, notice, option} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {
  buildTargetLabel, CONTEXT_OPERATIONS, contextActions, contextCoverages, contextMatches,
  contextOperations, contextPurposes, contextTargetKinds, describeContextError,
  fromLocalDateTimeInput, TARGET_KINDS, toLocalDateTimeInput,
} from "./context-labels.js";

export function buildSaveSkillPayload({id = null, revision = null, title, body}) {
  const skill = {title: String(title || "").trim(), body: String(body || "").replace(/\r\n?/g, "\n").replace(/\n+$/, "")};
  if (id) skill.id = id;
  if (id && revision) skill.revision = revision;
  return {action: "save_skill", skill};
}

export function buildSaveBindingPayload({
  id = null, revision = null, skillId, target, coverage = "self", operations = ["*"],
  purpose = "owner", match = "always", condition = "", group = "", order = 100, validUntil = null,
}) {
  const cleanOps = operations.includes("*") ? ["*"] : [...new Set(operations)].sort();
  const binding = {
    skillId,
    target,
    coverage,
    operations: cleanOps,
    purpose,
    match,
    order: Number.isFinite(Number(order)) ? Math.trunc(Number(order)) : 100,
  };
  if (id) binding.id = id;
  if (id && revision) binding.revision = revision;
  if (match === "when") binding.condition = String(condition || "").trim();
  const cleanGroup = String(group || "").trim();
  if (cleanGroup) binding.group = cleanGroup;
  if (validUntil) binding.validUntil = validUntil;
  return {action: "save_binding", binding};
}

export function buildSavePairPayload({skill, binding}) {
  const {skillId: _sid, id: _bid, revision: _brev, ...bindingRest} = buildSaveBindingPayload({
    ...binding, skillId: "00000000-0000-4000-8000-000000000000",
  }).binding;
  const cleanSkill = buildSaveSkillPayload(skill).skill;
  delete cleanSkill.id;
  delete cleanSkill.revision;
  return {action: "save_pair", skill: cleanSkill, binding: bindingRest};
}

export function buildForkPayload({bindingId, title, body}) {
  const cleanSkill = buildSaveSkillPayload({title, body}).skill;
  return {action: "fork", id: bindingId, skill: cleanSkill};
}

export function collectExistingGroups(items = []) {
  const seen = new Set();
  for (const item of items) {
    if (item?.group && typeof item.group === "string" && item.group.trim()) seen.add(item.group.trim());
  }
  return [...seen].sort((a, b) => a.localeCompare(b));
}

function consequenceText(mode, opts) {
  const map = {
    configure: !opts.enabled
      ? uiText("Все ситуативные навыки и приём предложений из чата остановятся. Сохранённые карточки останутся.")
      : uiText("Ситуативные навыки снова начнут участвовать в подборе по вашим привязкам."),
    pause: opts.kind === "context_skill"
      ? uiText("Навык и все его привязки перестанут применяться, пока вы его не возобновите. Более общее правило может вступить в силу.")
      : uiText("Эта привязка перестанет применяться для выбранной области. Более общее правило может вступить в силу."),
    resume: uiText("Запись снова начнёт действовать с сохранением текущей версии."),
    revoke: uiText("Запись будет отключена с сохранением истории и версий. Вернуть её можно только через восстановление версии."),
    forget: opts.kind === "context_skill"
      ? uiText("Навык, все его версии, связанные предложения и все привязки к нему будут удалены без возможности отмены.")
      : uiText("Привязка, её версии и связанные предложения будут удалены. Сам текст навыка сохранится в библиотеке."),
    fork: uiText("Будет создана независимая копия навыка для этой карточки. Соседние привязки не изменятся."),
    reconcile: uiText("Сверка зафиксирует выбранное состояние между файлом в Obsidian и одобренной версией."),
  };
  return map[mode] || "";
}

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
    titleInput,
    bodyInput,
    read: () => ({title: titleInput.value, body: bodyInput.value}),
    setValues: (next) => {
      if (next.title != null && !titleInput.value) titleInput.value = next.title;
      if (next.body != null && !bodyInput.value) bodyInput.value = next.body;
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

function buildSkillPickerSection(form, ctx, initialSkillId = "") {
  const search = el("input", {type: "search", name: "skillSearch", placeholder: uiText("Поиск навыка по названию…")});
  const picker = el("select", {name: "skillId", required: true});
  const previewBox = el("div", {className: "ctx-skill-preview muted"});
  let allSkills = (ctx.skills || []).filter(s => s.status !== "revoked" && s.status !== "needs_review");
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
  if (!allSkills.length && typeof ctx.request === "function") {
    ctx.request("view", {limit: 50}).then(data => {
      if (!picker.isConnected) return;
      allSkills = (data.items || []).filter(i => i.kind === "context_skill" && i.status !== "revoked" && i.status !== "needs_review");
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

export function renderContextPreview(box, mode, previewRes, targetTitles = null) {
  box.replaceChildren();
  const wrap = el("div", {className: "pref-grid"});
  if (previewRes.firstApproval) {
    wrap.append(el("p", {className: "pref-caution"},
      uiText("Первое одобрение: ИИ-клиент получит текст навыка, область, ID и версию при подходящем запросе. Эти данные могут остаться в истории чата.")));
  }
  for (const w of previewRes.warnings || []) wrap.append(node("p", "pref-caution", w));
  if (previewRes.before || previewRes.after) {
    const pair = el("div", {className: "pref-pair"},
      el("div", {}, node("span", "muted", uiText("Сейчас")), node("p", "", formatSnapshotSummary(previewRes.before, targetTitles))),
      el("div", {}, node("span", "muted", uiText("После")), node("p", "", formatSnapshotSummary(previewRes.after, targetTitles))));
    wrap.append(pair);
  }
  const affected = Array.isArray(previewRes.affected) ? previewRes.affected : [];
  const count = previewRes.affectedCount ?? affected.length;
  if (count > 0) {
    const details = el("details", {className: "ctx-affected", open: mode === "save_skill" || mode === "forget"},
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

function formatSnapshotSummary(snap, targetTitles) {
  if (!snap) return "—";
  if (typeof snap === "string") return snap;
  if (snap.skill || snap.binding) {
    return [snap.skill && formatSnapshotSummary(snap.skill, targetTitles),
      snap.binding && formatSnapshotSummary(snap.binding, targetTitles)].filter(Boolean).join(" · ");
  }
  const parts = [];
  if (snap.title) parts.push(snap.title);
  if (snap.status) parts.push(snap.status);
  if (snap.target) parts.push(buildTargetLabel(snap.target, targetTitles));
  if (snap.match) parts.push(snap.match === "always" ? contextMatches.always : snap.condition || contextMatches.when);
  if (snap.coverage) parts.push(contextCoverages[snap.coverage] || snap.coverage);
  if (snap.enabled !== undefined) parts.push(snap.enabled ? uiText("Вкл") : uiText("Выкл"));
  if (snap.body) parts.push(snap.body.slice(0, 140) + (snap.body.length > 140 ? "…" : ""));
  return parts.join(" · ") || JSON.stringify(snap);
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
};

function buildEditorPayload(mode, opts, {skillSection, readBinding, validRestoreInput}) {
  if (mode === "save_pair") return buildSavePairPayload({skill: skillSection.read(), binding: readBinding()});
  if (mode === "save_skill") return buildSaveSkillPayload({id: opts.skill?.id, revision: opts.skill?.revision, ...skillSection.read()});
  if (mode === "save_binding") return buildSaveBindingPayload({id: opts.binding?.id, revision: opts.binding?.revision, ...readBinding()});
  if (mode === "fork") return buildForkPayload({bindingId: opts.binding.id, ...skillSection.read()});
  if (mode === "configure") return {action: "configure", enabled: Boolean(opts.enabled), proposals: Boolean(opts.proposals)};
  if (mode === "restore") {
    const p = {action: "restore", id: opts.id, version: opts.version};
    const vu = validRestoreInput ? fromLocalDateTimeInput(validRestoreInput.value) : undefined;
    if (vu) p.validUntil = vu;
    return p;
  }
  if (mode === "reconcile") return {action: "reconcile", id: opts.id, mode: opts.reconcileMode};
  return {action: mode, id: opts.id};
}

export function openContextEditor(ctx, mode, opts = {}) {
  if (editorDialogOpen()) return null;
  const form = node("form", "pref-form ctx-editor-form");
  const infoText = consequenceText(mode, opts);
  if (infoText) form.append(node("p", ["forget", "revoke", "pause"].includes(mode) ? "pref-caution" : "muted", infoText));

  let skillSection = null, readBinding = null, validRestoreInput = null;
  if (mode === "save_pair") {
    skillSection = buildSkillFieldsSection(form, opts.skill);
    readBinding = buildBindingFieldsSection(form, ctx, {target: opts.target}, {lockTarget: Boolean(opts.target)});
  } else if (mode === "save_skill") {
    skillSection = buildSkillFieldsSection(form, opts.skill);
  } else if (mode === "fork") {
    skillSection = buildSkillFieldsSection(form, {title: opts.skillTitle || "", body: opts.body || ""});
  } else if (mode === "save_binding") {
    readBinding = buildBindingFieldsSection(form, ctx, opts.binding || {skillId: opts.skill?.id, target: opts.target}, {
      needSkillPicker: !opts.binding, lockTarget: Boolean(opts.target || opts.binding),
    });
  } else if (mode === "restore" && opts.kind === "context_binding") {
    validRestoreInput = el("input", {name: "validUntil", type: "datetime-local", step: 1, value: toLocalDateTimeInput(opts.validUntil)});
    form.append(labelled(uiText("Новый срок действия · необязательно"), validRestoreInput));
  }

  const previewBox = el("div", {className: "pref-preview", role: "status"});
  const previewBtn = button(uiText("Проверить изменения"), "button button-secondary");
  const applyBtn = button(contextActions[mode] || uiText("Применить"), ["forget", "revoke"].includes(mode) ? "button pref-danger" : "button button-primary");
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
    size: ["save_pair", "save_skill", "save_binding", "fork"].includes(mode) ? "full" : "compact",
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
    if (busy || !form.reportValidity()) return;
    busy = true;
    invalidate();
    previewBtn.disabled = true;
    previewBox.replaceChildren(node("span", "muted", uiText("Сверяем…")));
    try {
      const payload = buildEditorPayload(mode, opts, {skillSection, readBinding, validRestoreInput});
      const res = await ctx.request("preview", {payload, revision: activeRevision});
      if (!form.isConnected) return;
      activeRevision = res.revision || activeRevision;
      reviewed = {payload, revision: activeRevision, token: res.token};
      renderContextPreview(previewBox, mode, res, ctx.targetTitles);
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
  previewBtn.addEventListener("click", runPreview);
  applyBtn.addEventListener("click", runApply);
  if (["configure", "pause", "resume", "revoke", "forget", "reconcile"].includes(mode)) runPreview();
  return session;
}
