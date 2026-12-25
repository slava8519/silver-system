import {uiText} from "../shared/i18n.js";
import {button, el, labelled, node, notice, option} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {glossaryApply, glossaryLookup, glossaryPreview, glossaryView} from "../shared/api.js";
import {
  buildGlossaryPayload, buildScopeTitleMap, describeGlossaryError, formatLineList, formatScopeLabel,
  glossaryActions, glossaryConsequenceText, glossaryEditorTitle, glossaryReconcileModes,
  glossaryScopeNames, glossaryStatuses, scopeCode,
} from "./glossary-labels.js";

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
  select.value = initialCode || (allLabel ? "" : "vault");
  return select;
}

function buildTermFormControls(fieldsBox, ctx, mode, item) {
  const isAddAlias = mode === "accept" && item?.action === "add_alias";
  if (item?.question) {
    fieldsBox.append(el("p", {className: "pref-caution"}, `${uiText("Вопрос уточнения")}: ${item.question}`));
  }
  const initialAliases = mode === "accept" && isAddAlias ? (item?.aliases || []) : (item?.aliases || []);
  const aliasesArea = el("textarea", {
    name: "aliases", rows: 3, value: formatLineList(initialAliases),
    placeholder: uiText("По одному варианту в строке…"),
  });
  if (isAddAlias) {
    fieldsBox.append(
      node("p", "muted", `${uiText("Целевой термин")}: ${item?.term || item?.targetTermId || ""}`),
      labelled(uiText("Добавляемые алиасы / варианты ASR (по одному в строке)"), aliasesArea),
    );
    return () => ({aliasesText: aliasesArea.value});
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
  return () => ({
    term: termInput.value, scopeCode: scopeSel.value, aliasesText: aliasesArea.value,
    definition: defArea.value, outputForm: outInput.value, sourcesText: srcArea.value,
  });
}

function buildMergeAliasControls(fieldsBox, ctx, item, onReady) {
  const defaultAliases = [];
  if (item?.term) defaultAliases.push(item.term);
  for (const a of item?.aliases || []) {
    if (a && !defaultAliases.includes(a)) defaultAliases.push(a);
  }
  const targetSel = el("select", {name: "targetTermId", required: true});
  const aliasesArea = el("textarea", {name: "aliases", required: true, rows: 3, value: formatLineList(defaultAliases)});
  const statusNote = node("p", "muted", uiText("Загружаем подтверждённые термины…"));
  const titleMap = buildScopeTitleMap(ctx.directions, ctx.projects);
  const populate = terms => {
    targetSel.replaceChildren();
    const active = (terms || []).filter(t => t.status === "active" && t.id !== (item?.id || item?.proposalId));
    if (!active.length) {
      targetSel.append(option("", uiText("Нет подтверждённых терминов")));
      statusNote.textContent = uiText("Сначала подтвердите или создайте хотя бы один термин.");
      onReady(false);
      return;
    }
    for (const t of active) {
      targetSel.append(option(t.id, `${t.term} (${formatScopeLabel(t, titleMap)})`));
    }
    if (item?.targetTermId && active.some(t => t.id === item.targetTermId)) targetSel.value = item.targetTermId;
    statusNote.textContent = "";
    onReady(true);
  };
  const preloaded = (ctx.items || []).filter(t => t.status === "active");
  if (preloaded.length) populate(preloaded);
  else {
    onReady(false);
    glossaryView({status: "active", limit: 100}, ctx.api, ctx.binding).then(res => {
      if (targetSel.isConnected) populate(res?.items || []);
    }).catch(err => {
      if (targetSel.isConnected) statusNote.textContent = describeGlossaryError(err);
    });
  }
  fieldsBox.append(
    statusNote,
    labelled(uiText("Целевой подтверждённый термин"), targetSel),
    labelled(uiText("Добавляемые алиасы (по одному в строке)"), aliasesArea),
  );
  return () => ({targetTermId: targetSel.value, aliasesText: aliasesArea.value});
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
  const box = el("div", {className: "pref-example"});
  box.append(node("strong", "", uiText("Предпросмотр изменения")));
  const targetItem = res?.item || payload;
  if (targetItem?.term) {
    const scopeTxt = formatScopeLabel({scope: targetItem.scope || "vault", scopeId: targetItem.scopeId}, titleMap);
    box.append(node("p", "", `${targetItem.term} · ${scopeTxt}`));
  }
  if (Array.isArray(targetItem?.aliases) && targetItem.aliases.length) {
    box.append(node("p", "muted", `${uiText("Алиасы")}: ${targetItem.aliases.join(", ")}`));
  }
  if (targetItem?.definition) box.append(node("p", "", targetItem.definition));
  if (mode === "configure") {
    box.append(node("p", "", `${uiText("Словарь")}: ${payload.enabled ? uiText("Вкл") : uiText("Выкл")} · ${uiText("Предложения из чата")}: ${payload.proposals ? uiText("Вкл") : uiText("Выкл")}`));
  }
  wrap.append(box);
  previewBox.append(wrap);
}

export function openGlossaryEditor(ctx, mode, item = null) {
  if (editorDialogOpen()) return null;
  const form = node("form", "pref-form");
  const info = glossaryConsequenceText(mode, item || {});
  if (info) form.append(node("p", ["forget", "archive", "reconcile"].includes(mode) ? "pref-caution" : "muted", info));
  const fieldsBox = el("div", {className: "pref-grid"});
  form.append(fieldsBox);

  const st = {
    dirty: false, previewing: false, applying: false, ready: true,
    editSeq: 0, previewSeq: 0, reviewed: null, revision: ctx.revision || "",
  };
  let readState = () => item || {};
  if (["create", "edit", "accept"].includes(mode)) readState = buildTermFormControls(fieldsBox, ctx, mode, item);
  else if (mode === "merge_alias") readState = buildMergeAliasControls(fieldsBox, ctx, item, flag => { st.ready = flag; });
  else if (mode === "reconcile") readState = buildReconcileControls(fieldsBox, ctx, item);

  const previewBox = el("div", {className: "pref-preview", role: "status"});
  const previewBtn = button(uiText("Проверить изменение"), "button button-secondary");
  const applyLabel = glossaryActions[mode === "create" || mode === "edit" ? "save" : mode] || uiText("Применить");
  const applyBtn = button(applyLabel, mode === "forget" ? "button pref-danger" : "button button-primary");
  const cancelBtn = button(uiText("Отменить"), "button button-secondary", () => session.requestClose());
  previewBtn.dataset.glPreview = mode;
  applyBtn.dataset.glApply = mode;
  form.append(previewBox, el("div", {className: "work-tools"}, cancelBtn, previewBtn, applyBtn));
  form.addEventListener("submit", ev => ev.preventDefault());

  const syncButtons = () => {
    const busy = st.previewing || st.applying;
    previewBtn.disabled = busy || !st.ready;
    applyBtn.disabled = busy || !st.ready || !st.reviewed || st.reviewed.editSeq !== st.editSeq;
    cancelBtn.disabled = st.applying;
  };
  const invalidate = (bump = true) => {
    if (bump) st.editSeq += 1;
    st.reviewed = null;
    syncButtons();
  };
  const showError = error => {
    invalidate(false);
    previewBox.replaceChildren(notice(describeGlossaryError(error)));
    const code = error?.payload?.code || error?.payload?.error || error?.message || "";
    if (code === "stale_revision") {
      const refreshBtn = button(uiText("Обновить ревизию"), "pager-action", async () => {
        refreshBtn.disabled = true;
        try {
          const fresh = await glossaryView({limit: 1}, ctx.api, ctx.binding);
          if (fresh?.revision) st.revision = ctx.revision = fresh.revision;
          invalidate(true);
          previewBox.replaceChildren(node("p", "muted", uiText("Ревизия обновлена. Нажмите «Проверить изменение».")));
        } catch (err) {
          if (previewBox.isConnected) previewBox.replaceChildren(notice(describeGlossaryError(err)));
        }
      });
      previewBox.append(refreshBtn);
    }
  };
  const runPreview = async () => {
    if (st.previewing || st.applying || !st.ready || !form.reportValidity()) return;
    const seqAtStart = st.editSeq, mySeq = ++st.previewSeq;
    const payload = buildGlossaryPayload(mode, readState(), item);
    const payloadKey = JSON.stringify(payload);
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
      if (form.isConnected && mySeq === st.previewSeq) showError(error);
    } finally {
      if (mySeq === st.previewSeq) { st.previewing = false; if (form.isConnected) syncButtons(); }
    }
  };
  const runApply = async ev => {
    if (st.previewing || st.applying || !st.reviewed || (ev && ev.isTrusted === false)) return;
    if (st.reviewed.editSeq !== st.editSeq || JSON.stringify(buildGlossaryPayload(mode, readState(), item)) !== st.reviewed.payloadKey) {
      invalidate(false);
      return;
    }
    st.applying = true;
    syncButtons();
    try {
      const result = await glossaryApply({
        payload: st.reviewed.payload, revision: st.reviewed.revision, token: st.reviewed.token,
      }, ctx.api, ctx.binding);
      if (result?.revision) ctx.revision = result.revision;
      st.dirty = false;
      await ctx.refresh?.(mode, result);
      session.close();
    } catch (error) {
      if (form.isConnected) showError(error);
    } finally {
      st.applying = false;
      if (form.isConnected) syncButtons();
    }
  };

  const session = openEditorDialog({
    title: glossaryEditorTitle(mode, item),
    context: ctx.vault || "",
    content: form,
    size: ["create", "edit", "accept", "merge_alias"].includes(mode) ? "full" : "compact",
    trigger: ctx.trigger,
    isDirty: () => st.dirty,
    isBusy: () => st.previewing || st.applying,
  });
  syncButtons();
  form.addEventListener("input", () => { st.dirty = true; invalidate(true); });
  form.addEventListener("change", ev => {
    st.dirty = true;
    invalidate(true);
    if (mode === "reconcile" && ev.target?.name === "reconcileMode") runPreview();
  });
  previewBtn.addEventListener("click", runPreview);
  applyBtn.addEventListener("click", runApply);
  if (["archive", "restore", "reconcile", "forget", "configure"].includes(mode)) runPreview();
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
      if (res.status === "none") {
        resultsBox.append(node("p", "muted", uiText("Словарь пуст — совпадений нет.")));
        return;
      }
      const matches = Array.isArray(res.matches) ? res.matches : [];
      if (!matches.length) {
        resultsBox.append(node("p", "muted", uiText("Совпадений в выбранной области не найдено.")));
        return;
      }
      for (const m of matches) {
        const card = el("div", {className: "gl-lookup-item", dataset: {status: m.status}});
        const head = el("div", {className: "ctx-badges"},
          node("strong", "", m.term),
          node("span", "gl-badge", glossaryStatuses[m.status] || m.status),
          node("span", "muted", m.matchedBy === "alias" ? uiText("совпало по алиасу") : uiText("совпало по термину")),
          node("span", "muted", formatScopeLabel(m, titleMap)));
        card.append(head);
        if (m.status === "proposed") {
          card.append(node("p", "pref-caution", uiText("Кандидат на уточнении — ИИ не должен угадывать и нормализовать его автоматически.")));
        }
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
