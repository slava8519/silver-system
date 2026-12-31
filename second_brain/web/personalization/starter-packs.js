import {uiLocale, uiText} from "../shared/i18n.js";
import {button, el, labelled, node, notice, option} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {
  buildSavePairPayload, contextCoverages, contextTargetKinds, describeContextError,
  formatOperationsLabel, mergeTargetTitles,
} from "./context-labels.js";
import {openContextEditor} from "./context-editor.js";
import {refreshConflictRevision, runContextApply, runContextPreview, showContextActionError} from "./context-conflict.js";

const PACK_TARGET_KINDS = ["direction", "project", "vault"];

export function buildSavePackPayload(skills, target, coverage = "subtree") {
  const items = (skills || []).map(skill => {
    const {skill: cleanSkill, binding} = buildSavePairPayload({
      skill: {title: skill.title, body: skill.body},
      binding: {
        target,
        coverage: coverage === "self" ? "self" : "subtree",
        operations: Array.isArray(skill.operations) && skill.operations.length ? skill.operations : ["analyze"],
        purpose: skill.purpose || "owner",
        match: skill.match || "when",
        condition: skill.condition || "",
        group: skill.group || "",
        ...(skill.order != null ? {order: skill.order} : {}),
      },
    });
    if (skill.order == null) delete binding.order;
    return {skill: cleanSkill, binding};
  });
  return {action: "save_pack", items};
}

function buildTargetControls(ctx, initialTarget, onChange) {
  let dirs = [...(ctx.directions || [])], projs = [...(ctx.projects || [])];
  const kindSel = el("select", {name: "packTargetKind"});
  for (const kind of PACK_TARGET_KINDS) kindSel.append(option(kind, contextTargetKinds[kind] || kind));
  const dirSel = el("select", {name: "packTargetDirection"}), projSel = el("select", {name: "packTargetProject"});
  const covSel = el("select", {name: "packCoverage"});
  covSel.append(option("subtree", contextCoverages.subtree), option("self", contextCoverages.self));
  covSel.value = "subtree";
  const dirWrap = labelled(contextTargetKinds.direction, dirSel), projWrap = labelled(contextTargetKinds.project, projSel);

  function fillScopeOptions() {
    const prevDir = dirSel.value, prevProj = projSel.value;
    dirSel.replaceChildren();
    for (const d of dirs) dirSel.append(option(d.id, d.title || d.id));
    if (prevDir && dirs.some(d => d.id === prevDir)) dirSel.value = prevDir;
    projSel.replaceChildren();
    for (const p of projs) projSel.append(option(p.id, p.title || p.id));
    if (prevProj && projs.some(p => p.id === prevProj)) projSel.value = prevProj;
  }

  function syncVisibility() {
    dirWrap.hidden = kindSel.value !== "direction";
    projWrap.hidden = kindSel.value !== "project";
  }

  function applyInitial(target) {
    if (target?.kind === "project" && projs.some(p => p.id === target.id)) {
      kindSel.value = "project"; projSel.value = target.id;
    } else if (target?.kind === "direction" && dirs.some(d => d.id === target.id)) {
      kindSel.value = "direction"; dirSel.value = target.id;
    } else if (target?.kind === "vault") kindSel.value = "vault";
    else if (dirs.length) kindSel.value = "direction";
    else if (projs.length) kindSel.value = "project";
    else kindSel.value = "vault";
    syncVisibility();
  }

  fillScopeOptions();
  applyInitial(initialTarget);
  for (const sel of [kindSel, dirSel, projSel, covSel]) sel.addEventListener("change", () => { syncVisibility(); onChange(); });

  return {
    row: el("div", {className: "ctx-pack-controls"},
      labelled(uiText("Тип цели"), kindSel), dirWrap, projWrap, labelled(uiText("Охват"), covSel)),
    setTargets: (nextDirs = [], nextProjs = []) => {
      dirs = [...nextDirs]; projs = [...nextProjs]; fillScopeOptions();
      if ((kindSel.value === "direction" && !dirs.length) || (kindSel.value === "project" && !projs.length)) applyInitial(initialTarget);
      else syncVisibility();
    },
    readTarget: () => {
      const k = kindSel.value;
      if (k === "vault") return {kind: "vault"};
      if (k === "direction") return dirSel.value ? {kind: "direction", id: dirSel.value} : null;
      return k === "project" && projSel.value ? {kind: "project", id: projSel.value} : null;
    },
    readCoverage: () => (covSel.value === "self" ? "self" : "subtree"),
  };
}

function renderSkillRow(skill, {checked, onToggle, onEdit}) {
  const box = el("input", {type: "checkbox", name: "packSkill", value: skill.id, checked});
  box.dataset.packSkill = skill.id;
  box.addEventListener("change", () => onToggle(skill.id, box.checked));
  const bytes = skill.bodyBytes ?? String(skill.body || "").length;
  const head = el("div", {className: "ctx-pack-skill-row"},
    el("label", {className: "ctx-pack-check"}, box, node("strong", "", skill.title)),
    el("div", {className: "ctx-badges"},
      node("span", "ctx-badge", `${bytes} B`), node("span", "ctx-badge", skill.group || skill.id),
      node("span", "muted", formatOperationsLabel(skill.operations))));
  const details = el("details", {className: "ctx-pack-details"}, node("summary", "", uiText("Подробнее и проверка")));
  if (skill.verificationGate) details.append(node("p", "muted ctx-meta", `${uiText("Критерий проверки")}: ${skill.verificationGate}`));
  details.append(
    node("pre", "ctx-sim-body", skill.body || ""),
    el("div", {className: "work-tools"}, button(uiText("Настроить и установить"), "button button-secondary", () => onEdit(skill))));
  return el("div", {className: "ctx-pack-skill", dataset: {skillId: skill.id}},
    head, node("p", "ctx-condition", skill.condition || ""), details);
}

function renderPacksList(host, packs, selectedIds, handlers) {
  host.replaceChildren();
  for (const pack of packs) {
    const skills = Array.isArray(pack.skills) ? pack.skills : [];
    const allSelected = skills.length > 0 && skills.every(s => selectedIds.has(s.id));
    const toggleBtn = button(allSelected ? uiText("Снять выбор") : uiText("Выбрать пакет"),
      "button button-secondary", () => handlers.onTogglePack(pack, !allSelected));
    toggleBtn.dataset.packToggle = pack.id;
    const head = el("div", {className: "ctx-pack-head"},
      el("div", {}, node("h3", "ctx-card-title", pack.title || pack.id),
        node("p", "muted ctx-meta", pack.description || "")),
      toggleBtn);
    const list = el("div", {className: "ctx-pack-skills"});
    for (const skill of skills) {
      list.append(renderSkillRow(skill, {
        checked: selectedIds.has(skill.id), onToggle: handlers.onToggleSkill, onEdit: handlers.onEditSkill,
      }));
    }
    host.append(el("article", {className: "ctx-pack-card", dataset: {packId: pack.id}}, head, list));
  }
}

function selectedSkillsFrom(st) {
  return st.packs.flatMap(p => (p.skills || []).filter(s => st.selectedIds.has(s.id)));
}

export function openStarterPacks(ctx, opts = {}) {
  if (editorDialogOpen()) return null;
  const wrap = node("div", "pref-form ctx-editor-form");
  wrap.append(node("p", "muted", uiText("Готовые наборы английских методик. Выберите цель и нужные навыки перед установкой.")));

  const st = {
    packs: [], selectedIds: new Set(), activeRevision: ctx.revision || "",
    loading: true, previewing: false, applying: false, editSeq: 0, previewSeq: 0, reviewed: null,
  };
  const countNote = node("p", "muted ctx-meta", `${uiText("Выбрано навыков: ")}0`);
  const packsHost = el("div", {className: "ctx-packs-list"}, node("p", "muted", uiText("Загружаем стартовые пакеты…")));
  const previewBox = el("div", {className: "pref-preview", role: "status"});
  const previewBtn = button(uiText("Проверить изменения"), "button button-secondary");
  const applyBtn = button(uiText("Установить выбранные"), "button button-primary");
  const cancelBtn = button(uiText("Отменить"), "button button-secondary", () => session.requestClose());
  previewBtn.dataset.packsPreview = "save_pack"; applyBtn.dataset.packsApply = "save_pack";

  const targetCtl = buildTargetControls(ctx, opts.target || null, () => invalidate(true));
  const syncButtons = () => {
    const count = st.selectedIds.size, busy = st.loading || st.previewing || st.applying;
    countNote.textContent = `${uiText("Выбрано навыков: ")}${count}`;
    previewBtn.disabled = busy || count === 0 || !targetCtl.readTarget();
    applyBtn.disabled = busy || !st.reviewed || st.reviewed.editSeq !== st.editSeq;
    cancelBtn.disabled = st.applying;
  };
  const invalidate = (bump = true) => { if (bump) st.editSeq += 1; st.reviewed = null; syncButtons(); };

  const buildPayload = (notifyMissing = false) => {
    const target = targetCtl.readTarget(), skills = selectedSkillsFrom(st);
    if (!target || !skills.length) {
      if (notifyMissing) previewBox.replaceChildren(notice(uiText("Выберите хотя бы один навык и доступную цель.")));
      return null;
    }
    return buildSavePackPayload(skills, target, targetCtl.readCoverage());
  };

  const handleError = error => showContextActionError({
    previewBox, invalidate, error,
    onRefreshConflict: () => refreshConflictRevision({
      ctx, mode: "save_pack", opts: {}, previewBox,
      onRevisions: ({activeRevision}) => { if (activeRevision) { st.activeRevision = activeRevision; ctx.revision = activeRevision; } },
    }),
  });

  function redrawPacks() {
    renderPacksList(packsHost, st.packs, st.selectedIds, {
      onToggleSkill: (skillId, checked) => {
        if (checked) st.selectedIds.add(skillId); else st.selectedIds.delete(skillId);
        redrawPacks(); invalidate(true);
      },
      onTogglePack: (pack, selectAll) => {
        for (const s of pack.skills || []) { if (selectAll) st.selectedIds.add(s.id); else st.selectedIds.delete(s.id); }
        redrawPacks(); invalidate(true);
      },
      onEditSkill: skill => {
        const target = targetCtl.readTarget() || {kind: "vault"}, coverage = targetCtl.readCoverage();
        session.close();
        openContextEditor(ctx, "save_pair", {
          target,
          skill: {title: skill.title, body: skill.body},
          binding: {
            coverage,
            operations: Array.isArray(skill.operations) && skill.operations.length ? [...skill.operations] : ["analyze"],
            purpose: skill.purpose || "owner",
            match: skill.match || "when",
            condition: skill.condition || "",
            group: skill.group || "",
          },
          trigger: opts.trigger || ctx.trigger,
        });
      },
    });
  }

  wrap.append(targetCtl.row, countNote, packsHost, previewBox, el("div", {className: "work-tools"}, cancelBtn, previewBtn, applyBtn));
  const session = openEditorDialog({
    title: uiText("Стартовые пакеты"), context: ctx.vault || "", content: wrap, size: "full",
    trigger: opts.trigger || ctx.trigger, isDirty: () => st.selectedIds.size > 0, isBusy: () => st.previewing || st.applying,
  });
  previewBtn.addEventListener("click", () => runContextPreview({
    st, ctx, mode: "save_pack", host: wrap, previewBox, syncButtons, invalidate,
    isBlocked: () => st.loading, buildPayload: () => buildPayload(true), onError: handleError,
  }));
  applyBtn.addEventListener("click", event => runContextApply({
    st, ctx, mode: "save_pack", host: wrap, session, syncButtons, invalidate, event,
    isBlocked: () => st.loading, buildPayload: () => buildPayload(false),
    onApplied: () => { st.selectedIds.clear(); }, onError: handleError,
  }));

  async function loadPacks() {
    st.loading = true; syncButtons();
    try {
      const data = await ctx.request("packs", {lang: uiLocale.startsWith("en") ? "en" : "ru"});
      if (!wrap.isConnected) return;
      if (data?.targetTitles) mergeTargetTitles(ctx.targetTitles, data.targetTitles);
      if (Array.isArray(data?.directions)) ctx.directions = data.directions;
      if (Array.isArray(data?.projects)) ctx.projects = data.projects;
      if (data?.revision) st.activeRevision = data.revision;
      targetCtl.setTargets(ctx.directions || [], ctx.projects || []);
      st.packs = Array.isArray(data?.packs) ? data.packs : [];
      st.loading = false; redrawPacks(); syncButtons();
    } catch (error) {
      if (!wrap.isConnected) return;
      st.loading = false;
      packsHost.replaceChildren(notice(describeContextError(error)), button(uiText("Повторить"), "button button-secondary", loadPacks));
      syncButtons();
    }
  }
  syncButtons(); loadPacks();
  return session;
}
