import {uiText} from "../shared/i18n.js";
import {button, el, labelled, node, notice, option} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {glossaryApply, glossaryLookup, glossaryPreview} from "../shared/api.js";
import {
  buildGlossaryPayload, buildScopeTitleMap, describeGlossaryError, formatLineList, formatScopeLabel,
  glossaryActions, glossaryConsequenceText, glossaryEditorTitle, glossaryReconcileModes,
  glossaryScopeNames, glossaryStatuses, parseScopeCode, scopeCode,
} from "./glossary-labels.js";
import {
  extractGlossarySnapshot, mountGlossaryMergePicker, renderGlossaryDiff, resolveGlossaryConflict,
} from "./glossary-conflict.js";

export function buildScopeSelect(name, directions = [], projects = [], initialCode = "vault", allLabel = "") {
  const select = el("select", {name});
  if (allLabel) select.append(option("", allLabel));
  select.append(option("vault", glossaryScopeNames.vault));
  for (const [scope, list] of [["direction", directions], ["project", projects]]) {
    if (!Array.isArray(list) || !list.length) continue;
    const group = el("optgroup", {label: glossaryScopeNames[scope]});
    const seen = new Set(), dup = new Set();
    for (const entry of list) {
      const title = entry.title || entry.id;
      if (seen.has(title)) dup.add(title);
      seen.add(title);
    }
    for (const entry of list) {
      const title = entry.title || entry.id;
      group.append(option(`${scope}:${entry.id}`, dup.has(title) ? `${title} · ${entry.id}` : title));
    }
    select.append(group);
  }
  const targetCode = initialCode || (allLabel ? "" : "vault");
  if (targetCode && targetCode !== "vault" && targetCode.includes(":") && ![...select.options].some(o => o.value === targetCode)) {
    const parsed = parseScopeCode(targetCode);
    select.append(option(targetCode, `${glossaryScopeNames[parsed.scope] || parsed.scope} · ${parsed.scopeId}`));
  }
  select.value = targetCode;
  return select;
}

function buildTermFormControls(fieldsBox, ctx, mode, item) {
  const isAddAlias = mode === "accept" && item?.action === "add_alias";
  if (item?.question) {
    fieldsBox.append(el("p", {className: "pref-caution"}, `${uiText("Вопрос уточнения")}: ${item.question}`));
  }
  const aliasesArea = el("textarea", {
    name: "aliases", rows: 3, value: formatLineList(item?.aliases || []),
    placeholder: uiText("По одному варианту в строке…"),
  });
  if (isAddAlias) {
    fieldsBox.append(
      node("p", "muted", `${uiText("Целевой термин")}: ${item?.term || item?.targetTermId || ""}`),
      labelled(uiText("Добавляемые алиасы / варианты ASR (по одному в строке)"), aliasesArea),
    );
    return {
      read: () => ({aliasesText: aliasesArea.value}),
      setValues: next => { if (next?.aliases !== undefined) aliasesArea.value = formatLineList(next.aliases); },
    };
  }
  const termInput = el("input", {name: "term", required: true, maxLength: 96, value: item?.term || ""});
  const scopeSel = buildScopeSelect("scope", ctx.directions, ctx.projects, scopeCode(item?.scope, item?.scopeId));
  const defArea = el("textarea", {
    name: "definition", required: true, rows: 4, maxLength: 1500, value: item?.definition || "",
    placeholder: uiText("Краткое значение термина в хранилище (до 1500 символов)…"),
  });
  const outInput = el("input", {
    name: "outputForm", maxLength: 500, value: item?.outputForm || "",
    placeholder: uiText("Необязательно, если отличается от канонического термина"),
  });
  const srcArea = el("textarea", {
    name: "sources", rows: 2, value: formatLineList(item?.sources || []),
    placeholder: uiText("Пути заметок или источники, по одному в строке (необязательно)"),
  });
  fieldsBox.append(
    labelled(uiText("Канонический термин"), termInput),
    labelled(uiText("Область"), scopeSel),
    labelled(uiText("Алиасы / варианты ASR (по одному в строке)"), aliasesArea),
    labelled(uiText("Значение"), defArea),
    labelled(uiText("Как писать в отчётах (необязательно)"), outInput),
    labelled(uiText("Источники (необязательно)"), srcArea),
  );
  return {
    read: () => ({
      term: termInput.value, scopeCode: scopeSel.value, aliasesText: aliasesArea.value,
      definition: defArea.value, outputForm: outInput.value, sourcesText: srcArea.value,
    }),
    setValues: next => {
      if (!next) return;
      if (next.term !== undefined) termInput.value = next.term;
      if (next.scope !== undefined) {
        const code = scopeCode(next.scope, next.scopeId);
        if (code !== "vault" && code.includes(":") && ![...scopeSel.options].some(o => o.value === code)) {
          scopeSel.append(option(code, next.scopeId || code));
        }
        scopeSel.value = code;
      }
      if (next.aliases !== undefined) aliasesArea.value = formatLineList(next.aliases);
      if (next.definition !== undefined) defArea.value = next.definition;
      if (next.outputForm !== undefined) outInput.value = next.outputForm || "";
      if (next.sources !== undefined) srcArea.value = formatLineList(next.sources);
    },
  };
}

function buildReconcileControls(fieldsBox, ctx, item) {
  const modes = item?.brokenScope
    ? ["rebind_scope", "archive", "accept_card", "restore_state"]
    : ["accept_card", "restore_state", "rebind_scope", "archive"];
  const modeSel = el("select", {name: "reconcileMode"});
  for (const m of modes) modeSel.append(option(m, glossaryReconcileModes[m] || m));
  const scopeSel = buildScopeSelect("scope", ctx.directions, ctx.projects, "vault");
  const scopeWrap = labelled(uiText("Новая область"), scopeSel);
  const sync = () => { scopeWrap.hidden = modeSel.value !== "rebind_scope"; };
  modeSel.addEventListener("change", sync);
  sync();
  fieldsBox.append(labelled(uiText("Способ сверки"), modeSel), scopeWrap);
  return () => ({reconcileMode: modeSel.value, scopeCode: scopeSel.value});
}

function renderPreviewSummary(previewBox, mode, payload, res, ctx) {
  previewBox.replaceChildren();
  const wrap = el("div", {className: "pref-grid"});
  const titleMap = buildScopeTitleMap(ctx.directions, ctx.projects);
  if (Array.isArray(res?.conflicts) && res.conflicts.length) {
    for (const c of res.conflicts) {
      const msg = typeof c === "string" ? c : c?.message || `${c?.term || ""}: ${c?.matchedKey || ""}`;
      wrap.append(node("p", "pref-caution", msg));
    }
  }
  if (mode === "forget" && res?.forgetPlan) {
    const fp = res.forgetPlan;
    const depCount = Array.isArray(fp.dependentProposals) ? fp.dependentProposals.length : (fp.deletedCount ?? 0);
    const planBox = el("div", {className: "pref-example"});
    planBox.append(
      node("strong", "", uiText("Будет удалено безвозвратно")),
      node("p", "", `${uiText("Термин")}: ${fp.term || res?.item?.term || payload?.id || ""}`),
      node("p", "muted", `${uiText("Зависимых предложений: ")}${depCount}`),
    );
    wrap.append(planBox);
  }
  const targetItem = res?.item || payload;
  if (res?.before && mode !== "configure") {
    wrap.append(
      node("strong", "", uiText("Предпросмотр изменения")),
      renderGlossaryDiff(uiText("Сейчас"), res.before, uiText("После"), targetItem, titleMap),
    );
  } else {
    const box = el("div", {className: "pref-example"});
    box.append(node("strong", "", uiText("Предпросмотр изменения")));
    if (targetItem?.term) {
      const scopeTxt = formatScopeLabel({scope: targetItem.scope || "vault", scopeId: targetItem.scopeId}, titleMap);
      box.append(node("p", "", `${targetItem.term} · ${scopeTxt}`));
    }
    if (Array.isArray(targetItem?.aliases) && targetItem.aliases.length) {
      box.append(node("p", "muted", `${uiText("Алиасы")}: ${targetItem.aliases.join(", ")}`));
    }
    if (targetItem?.definition) box.append(node("p", "", targetItem.definition));
    if (targetItem?.outputForm) box.append(node("p", "muted", `${uiText("В отчётах")}: ${targetItem.outputForm}`));
    if (targetItem?.question) box.append(node("p", "muted", `${uiText("Вопрос уточнения")}: ${targetItem.question}`));
    if (Array.isArray(targetItem?.sources) && targetItem.sources.length) {
      box.append(node("p", "muted", `${uiText("Источники")}: ${targetItem.sources.join(", ")}`));
    }
    if (mode === "configure") {
      box.append(node("p", "", `${uiText("Словарь")}: ${payload.enabled ? uiText("Вкл") : uiText("Выкл")} · ${uiText("Предложения из чата")}: ${payload.proposals ? uiText("Вкл") : uiText("Выкл")}`));
    }
    wrap.append(box);
  }
  previewBox.append(wrap);
}

function showEditorError(st, ctx, mode, item, previewBox, readState, termCtl, syncButtons, invalidate, error) {
  invalidate(false);
  previewBox.replaceChildren(notice(describeGlossaryError(error)));
  const code = error?.payload?.code || error?.payload?.error || error?.message || "";
  if (code !== "stale_revision" && code !== "conflict") return;
  st.hadConflict = true;
  const refreshBtn = button(uiText("Обновить ревизию"), "pager-action", async () => {
    refreshBtn.disabled = true;
    try {
      const outcome = await resolveGlossaryConflict({
        ctx, mode, item, previewBox, readDraft: readState,
        applyDraft: next => termCtl?.setValues(next), getBase: () => st.baseSnapshot,
        onRevision: rev => { st.revision = rev; },
        onMerged: serverSnap => { st.baseSnapshot = serverSnap; invalidate(true); },
      });
      if (!previewBox.isConnected) return;
      st.blocked = outcome?.ok === false;
      if (!st.blocked) invalidate(true);
      else syncButtons();
    } catch (err) {
      if (previewBox.isConnected) previewBox.replaceChildren(notice(describeGlossaryError(err)));
    }
  });
  previewBox.append(refreshBtn);
}

async function runEditorPreview(st, ctx, mode, item, form, previewBox, readState, termCtl, syncButtons, invalidate) {
  if (st.previewing || st.applying || !st.ready || st.blocked || !form.reportValidity()) return;
  const seqAtStart = st.editSeq, mySeq = ++st.previewSeq;
  const payload = buildGlossaryPayload(mode, readState(), item), payloadKey = JSON.stringify(payload);
  st.previewing = true;
  invalidate(false);
  previewBox.replaceChildren(node("span", "muted", uiText("Сверяем…")));
  try {
    const res = await glossaryPreview({payload, revision: st.revision}, ctx.api, ctx.binding);
    if (!form.isConnected || mySeq !== st.previewSeq) return;
    if (seqAtStart !== st.editSeq || JSON.stringify(buildGlossaryPayload(mode, readState(), item)) !== payloadKey) {
      previewBox.replaceChildren(node("p", "muted", uiText("Форма изменилась во время проверки. Нажмите «Проверить изменение» снова.")));
      return;
    }
    st.revision = res.revision || st.revision;
    st.reviewed = {payload, payloadKey, editSeq: seqAtStart, revision: st.revision, token: res.token};
    renderPreviewSummary(previewBox, mode, payload, res, ctx);
  } catch (error) {
    if (form.isConnected && mySeq === st.previewSeq) showEditorError(st, ctx, mode, item, previewBox, readState, termCtl, syncButtons, invalidate, error);
  } finally {
    if (mySeq === st.previewSeq) { st.previewing = false; if (form.isConnected) syncButtons(); }
  }
}

async function runEditorApply(st, ctx, mode, item, form, previewBox, readState, termCtl, session, syncButtons, invalidate, ev) {
  if (st.previewing || st.applying || st.blocked || !st.reviewed || (ev && ev.isTrusted === false)) return;
  if (st.reviewed.editSeq !== st.editSeq || JSON.stringify(buildGlossaryPayload(mode, readState(), item)) !== st.reviewed.payloadKey) {
    invalidate(false);
    return;
  }
  st.applying = true;
  syncButtons();
  try {
    const result = await glossaryApply({payload: st.reviewed.payload, revision: st.reviewed.revision, token: st.reviewed.token}, ctx.api, ctx.binding);
    if (result?.revision) ctx.revision = result.revision;
    st.dirty = false; st.saved = true;
    await ctx.refresh?.(mode, result);
    session.close();
  } catch (error) {
    if (form.isConnected) showEditorError(st, ctx, mode, item, previewBox, readState, termCtl, syncButtons, invalidate, error);
  } finally {
    st.applying = false;
    if (form.isConnected) syncButtons();
  }
}

export function openGlossaryEditor(ctx, mode, item = null) {
  if (editorDialogOpen()) return null;
  const form = node("form", "pref-form");
  const info = glossaryConsequenceText(mode, item || {});
  if (info) form.append(node("p", ["forget", "archive", "reconcile"].includes(mode) ? "pref-caution" : "muted", info));
  const fieldsBox = el("div", {className: "pref-grid"});
  form.append(fieldsBox);

  const st = {
    dirty: false, previewing: false, applying: false, ready: true, blocked: false,
    hadConflict: false, saved: false, editSeq: 0, previewSeq: 0, reviewed: null,
    revision: ctx.revision || "",
    baseSnapshot: ["edit", "accept"].includes(mode)
      ? extractGlossarySnapshot(item, item?.action === "add_alias" ? "add_alias" : "edit") : null,
  };
  const previewBox = el("div", {className: "pref-preview", role: "status"});
  const previewBtn = button(uiText("Проверить изменение"), "button button-secondary");
  const applyLabel = glossaryActions[mode === "create" || mode === "edit" ? "save" : mode] || uiText("Применить");
  const applyBtn = button(applyLabel, mode === "forget" ? "button pref-danger" : "button button-primary");
  const cancelBtn = button(uiText("Отменить"), "button button-secondary", () => session.requestClose());
  previewBtn.dataset.glPreview = mode;
  applyBtn.dataset.glApply = mode;

  const syncButtons = () => {
    const busy = st.previewing || st.applying;
    previewBtn.disabled = busy || !st.ready || st.blocked;
    applyBtn.disabled = busy || !st.ready || st.blocked || !st.reviewed || st.reviewed.editSeq !== st.editSeq;
    cancelBtn.disabled = st.applying;
  };
  const invalidate = (bump = true) => { if (bump) st.editSeq += 1; st.reviewed = null; syncButtons(); };

  let termCtl = null, readState = () => item || {};
  if (["create", "edit", "accept"].includes(mode)) {
    termCtl = buildTermFormControls(fieldsBox, ctx, mode, item);
    readState = termCtl.read;
  } else if (mode === "merge_alias") {
    readState = mountGlossaryMergePicker(fieldsBox, ctx, item, flag => { st.ready = flag; syncButtons(); });
  } else if (mode === "reconcile") {
    readState = buildReconcileControls(fieldsBox, ctx, item);
  }

  form.append(previewBox, el("div", {className: "work-tools"}, cancelBtn, previewBtn, applyBtn));
  form.addEventListener("submit", ev => ev.preventDefault());
  const session = openEditorDialog({
    title: glossaryEditorTitle(mode, item),
    context: ctx.vault || "",
    content: form,
    size: ["create", "edit", "accept", "merge_alias"].includes(mode) ? "full" : "compact",
    trigger: ctx.trigger,
    isDirty: () => st.dirty,
    isBusy: () => st.previewing || st.applying,
    onClose: () => { if (st.hadConflict && !st.saved) ctx.refresh?.(); },
  });
  syncButtons();
  const triggerPreview = () => runEditorPreview(st, ctx, mode, item, form, previewBox, readState, termCtl, syncButtons, invalidate);
  form.addEventListener("input", ev => { if (ev.target?.name !== "targetTermSearch") { st.dirty = true; invalidate(true); } });
  form.addEventListener("change", ev => {
    if (ev.target?.name === "targetTermSearch") return;
    st.dirty = true; invalidate(true);
    if (mode === "reconcile" && ev.target?.name === "reconcileMode") triggerPreview();
  });
  previewBtn.addEventListener("click", triggerPreview);
  applyBtn.addEventListener("click", ev => runEditorApply(st, ctx, mode, item, form, previewBox, readState, termCtl, session, syncButtons, invalidate, ev));
  if (["archive", "restore", "reconcile", "forget", "configure"].includes(mode)) triggerPreview();
  return session;
}

export function openGlossaryLookupModal(ctx) {
  if (editorDialogOpen()) return null;
  const form = node("form", "pref-form");
  const termInput = el("input", {
    name: "lookupTerm", required: true, maxLength: 96,
    placeholder: uiText("Введите термин или алиас для проверки…"),
  });
  const dirSel = el("select", {name: "directionId"}, option("", uiText("Все направления")));
  for (const d of ctx.directions || []) dirSel.append(option(d.id, d.title || d.id));
  const projSel = el("select", {name: "projectId"}, option("", uiText("Все проекты")));
  for (const p of ctx.projects || []) projSel.append(option(p.id, p.title || p.id));
  const propCheck = el("input", {type: "checkbox", name: "includeProposed", checked: true});
  const resultsBox = el("div", {className: "gl-lookup-results", role: "status"});
  const submitBtn = button(uiText("Проверить"), "button button-primary");
  submitBtn.type = "submit";
  submitBtn.dataset.glLookupSubmit = "1";
  const closeBtn = button(uiText("Закрыть"), "button button-secondary", () => session.requestClose());
  form.append(
    node("p", "muted", uiText("Проверяет, как ИИ найдёт слово по цепочке проект → направление → всё хранилище, без записи в файлы.")),
    labelled(uiText("Слово или алиас"), termInput),
    el("div", {className: "pref-pair"}, labelled(uiText("Направление"), dirSel), labelled(uiText("Проект"), projSel)),
    el("label", {className: "pref-steps"}, propCheck, uiText("Учитывать кандидатов «На уточнении»")),
    resultsBox,
    el("div", {className: "work-tools"}, closeBtn, submitBtn),
  );

  const titleMap = buildScopeTitleMap(ctx.directions, ctx.projects);
  let seq = 0;
  form.addEventListener("submit", async ev => {
    ev.preventDefault();
    if (!form.reportValidity()) return;
    const mySeq = ++seq;
    submitBtn.disabled = true;
    resultsBox.replaceChildren(node("span", "muted", uiText("Проверяем…")));
    const query = {term: termInput.value.trim(), includeProposed: propCheck.checked};
    if (dirSel.value) query.directionId = dirSel.value;
    if (projSel.value) query.projectId = projSel.value;
    try {
      const res = await glossaryLookup(query, ctx.api, ctx.binding);
      if (mySeq !== seq || !form.isConnected) return;
      resultsBox.replaceChildren();
      if (res.status === "none") { resultsBox.append(node("p", "muted", uiText("Словарь пуст — совпадений нет."))); return; }
      const matches = Array.isArray(res.matches) ? res.matches : [];
      if (!matches.length) { resultsBox.append(node("p", "muted", uiText("Совпадений в выбранной области не найдено."))); return; }
      for (const m of matches) {
        const card = el("div", {className: "gl-lookup-item", dataset: {status: m.status}});
        card.append(el("div", {className: "ctx-badges"},
          node("strong", "", m.term), node("span", "gl-badge", glossaryStatuses[m.status] || m.status),
          node("span", "muted", m.matchedBy === "alias" ? uiText("совпало по алиасу") : uiText("совпало по термину")),
          node("span", "muted", formatScopeLabel(m, titleMap))));
        if (m.status === "proposed") card.append(node("p", "pref-caution", uiText("Кандидат на уточнении — ИИ не должен угадывать и нормализовать его автоматически.")));
        if (m.definition) card.append(node("p", "", m.definition));
        if (m.outputForm) card.append(node("p", "muted", `${uiText("В отчётах")}: ${m.outputForm}`));
        if (m.question) card.append(node("p", "muted", `${uiText("Вопрос")}: ${m.question}`));
        resultsBox.append(card);
      }
      resultsBox.append(node("p", "muted", uiText("Справочные данные (dataOnly: true)")));
    } catch (error) {
      if (mySeq === seq && form.isConnected) resultsBox.replaceChildren(notice(describeGlossaryError(error)));
    } finally {
      if (mySeq === seq && form.isConnected) submitBtn.disabled = false;
    }
  });

  const session = openEditorDialog({
    title: uiText("Проверить поиск в словаре"),
    context: ctx.vault || "",
    content: form,
    size: "compact",
    trigger: ctx.trigger,
    initialFocus: () => termInput,
    isDirty: () => false,
  });
  return session;
}
