import {uiText} from "../shared/i18n.js";
import {button, el, labelled, node, notice, option} from "../shared/dom.js";
import {glossaryProposals, glossaryView} from "../shared/api.js";
import {
  buildScopeTitleMap, describeGlossaryError, formatLineList, formatScopeLabel, glossaryFieldLabels,
  parseLineList, parseScopeCode, scopeCode,
} from "./glossary-labels.js";
import {mergeThreeWayRecords, renderFieldConflictResolution} from "./context-conflict.js";
import {mountPaginatedPicker} from "./context-picker.js";

const TERM_FIELDS = ["term", "scope", "aliases", "definition", "outputForm", "sources"];
const normList = raw => Array.isArray(raw) ? raw.map(s => String(s || "").trim()).filter(Boolean) : parseLineList(raw);

export function extractGlossarySnapshot(item, mode = "edit") {
  if (!item || typeof item !== "object") return null;
  if (mode === "add_alias" || (mode === "accept" && item.action === "add_alias")) {
    return {aliases: normList(item.aliases ?? item.aliasesText)};
  }
  const p = item.scopeCode ? parseScopeCode(item.scopeCode) : {scope: item.scope || "vault", scopeId: item.scopeId ?? null};
  return {
    term: String(item.term || "").trim(),
    scope: p.scope,
    scopeId: p.scope === "vault" ? null : (p.scopeId || null),
    aliases: normList(item.aliases ?? item.aliasesText),
    definition: String(item.definition || "").replace(/\r\n?/g, "\n").trim(),
    outputForm: String(item.outputForm || "").trim(),
    sources: normList(item.sources ?? item.sourcesText),
  };
}

function normField(field, snap) {
  if (field === "scope") return scopeCode(snap?.scope, snap?.scopeId);
  if (field === "aliases" || field === "sources") return JSON.stringify(normList(snap?.[field]));
  return String(snap?.[field] || "").trim();
}

function cloneField(field, snap) {
  if (field === "aliases" || field === "sources") return [...normList(snap?.[field])];
  if (field === "scope") return {scope: snap?.scope || "vault", scopeId: snap?.scope === "vault" ? null : (snap?.scopeId || null)};
  return String(snap?.[field] || "").trim();
}

export function mergeGlossaryFields(base, server, draft, mode = "edit") {
  const aliasOnly = mode === "add_alias" || (mode === "accept" && draft?.term === undefined && server?.term === undefined);
  const sub = aliasOnly ? "add_alias" : "edit";
  return mergeThreeWayRecords({
    mode,
    fields: aliasOnly ? ["aliases"] : TERM_FIELDS,
    base: extractGlossarySnapshot(base, sub),
    server: extractGlossarySnapshot(server, sub),
    draft: extractGlossarySnapshot(draft, sub),
    normalize: normField,
    readValue: cloneField,
    writeValue(target, field, val) {
      if (field === "scope") {
        target.scope = val.scope;
        target.scopeId = val.scopeId;
      } else {
        target[field] = val;
      }
    },
  });
}

export function checkGlossaryConflictStatus(item, mode = "edit") {
  if (!item) return {ok: false, status: "missing", message: uiText("Запись словаря не найдена в хранилище. Обновите список.")};
  if (item.status === "needs_review" || item.brokenScope || item.missingState) {
    return {ok: false, status: "needs_review", message: uiText("Запись словаря требует сверки после внешней правки. Откройте карточку и выполните сверку.")};
  }
  if (mode === "edit" && item.status === "archived") {
    return {ok: false, status: "archived", message: uiText("Запись словаря в архиве. Обновите список или восстановите её из архива.")};
  }
  if (mode === "accept" && item.status && item.status !== "proposed") {
    return {ok: false, status: item.status, message: uiText("Предложение уже разобрано в хранилище. Обновите список.")};
  }
  if (mode === "accept" && item.targetStatus === "needs_review") {
    return {ok: false, status: "needs_review", message: uiText("Целевой термин требует сверки. Сначала сверьте его в таблице словаря, затем принимайте алиас или правку.")};
  }
  return {ok: true};
}

function formatDiffSide(item, peer, titleMap) {
  if (!item) return "—";
  const lines = [];
  if (item.term || peer?.term) lines.push(`${glossaryFieldLabels.term}: ${item.term || "—"}`);
  if (item.scope || peer?.scope) lines.push(`${glossaryFieldLabels.scope}: ${formatScopeLabel({scope: item.scope || "vault", scopeId: item.scopeId}, titleMap)}`);
  if (item.aliases?.length || peer?.aliases?.length) lines.push(`${glossaryFieldLabels.aliases}: ${(item.aliases || []).join(", ") || "—"}`);
  if (item.definition || peer?.definition) lines.push(`${glossaryFieldLabels.definition}: ${item.definition || "—"}`);
  if (item.outputForm || peer?.outputForm) lines.push(`${glossaryFieldLabels.outputForm}: ${item.outputForm || "—"}`);
  if (item.question || peer?.question) lines.push(`${uiText("Вопрос уточнения")}: ${item.question || "—"}`);
  if (item.sources?.length || peer?.sources?.length) lines.push(`${glossaryFieldLabels.sources}: ${(item.sources || []).join(", ") || "—"}`);
  return lines.join("\n") || "—";
}

export function renderGlossaryDiff(leftLabel, leftItem, rightLabel, rightItem, titleMap) {
  return el("div", {className: "pref-pair gl-diff"},
    el("div", {}, node("span", "muted", leftLabel), node("pre", "ctx-sim-body", formatDiffSide(leftItem, rightItem, titleMap))),
    el("div", {}, node("span", "muted", rightLabel), node("pre", "ctx-sim-body", formatDiffSide(rightItem, leftItem, titleMap))));
}

function formatConflictVal(field, val, titleMap) {
  if (field === "scope") return formatScopeLabel(val, titleMap);
  if (Array.isArray(val)) return val.length ? val.join(", ") : "—";
  return val ? String(val) : "—";
}

export function renderGlossaryConflictResolution(previewBox, {mergeResult, serverSnapshot, draftSnapshot, titleMap, onChoose}) {
  renderFieldConflictResolution(previewBox, {
    mergeResult,
    serverSnapshot,
    draftSnapshot,
    getFieldLabel: field => glossaryFieldLabels[field] || field,
    formatValue: (field, val) => formatConflictVal(field, val, titleMap),
    renderDiff: (leftLabel, leftSnap, rightLabel, rightSnap) => renderGlossaryDiff(leftLabel, leftSnap, rightLabel, rightSnap, titleMap),
    applyField: (draft, field, val) => (field === "scope" ? {...draft, scope: val.scope, scopeId: val.scopeId} : {...draft, [field]: val}),
    datasetKey: "glConflictField",
    messages: {
      hasConflicts: uiText("Обнаружены расхождения по полям. Выберите вариант для каждого конфликта и нажмите «Проверить изменение»."),
      autoMerged: uiText("Изменения других полей подтянуты из хранилища. Проверьте форму и нажмите «Проверить изменение»."),
      refreshed: uiText("Ревизия обновлена. Нажмите «Проверить изменение»."),
    },
    onChoose,
  });
}

export async function resolveGlossaryConflict({ctx, mode, item, previewBox, readDraft, applyDraft, getBase, onRevision, onMerged}) {
  const recId = item?.id || item?.proposalId || "";
  if (mode === "create" || mode === "configure" || !recId) {
    const fresh = await glossaryView({limit: 1}, ctx.api, ctx.binding);
    if (fresh?.revision) { ctx.revision = fresh.revision; onRevision?.(fresh.revision); }
    await ctx.refresh?.();
    if (previewBox.isConnected) previewBox.replaceChildren(node("p", "muted", uiText("Ревизия обновлена. Нажмите «Проверить изменение».")));
    return {ok: true};
  }
  let fresh = await glossaryView(/** @type {any} */ ({id: recId, status: "all"}), ctx.api, ctx.binding);
  let found = (fresh?.items || []).find(r => r.id === recId || r.proposalId === recId) || null;
  if (!found && mode === "accept") {
    const propRes = await glossaryProposals({limit: 100}, ctx.api, ctx.binding).catch(() => null);
    if (propRes?.revision) fresh = {...fresh, revision: propRes.revision};
    found = (propRes?.items || []).find(r => r.id === recId || r.proposalId === recId) || null;
  }
  if (fresh?.revision) { ctx.revision = fresh.revision; onRevision?.(fresh.revision); }
  await ctx.refresh?.();
  if (!previewBox.isConnected) return {ok: true};
  const statusCheck = checkGlossaryConflictStatus(found, mode);
  if (!statusCheck.ok) { previewBox.replaceChildren(notice(statusCheck.message)); return statusCheck; }
  if (mode !== "edit" && mode !== "accept") {
    previewBox.replaceChildren(node("p", "muted", uiText("Ревизия обновлена. Нажмите «Проверить изменение».")));
    return {ok: true, item: found};
  }
  const mergeMode = item?.action === "add_alias" ? "add_alias" : "edit";
  const serverSnap = extractGlossarySnapshot(found, mergeMode);
  const mergeResult = mergeGlossaryFields(getBase?.(), serverSnap, readDraft(), mergeMode);
  applyDraft(mergeResult.merged);
  onMerged?.(serverSnap, mergeResult);
  renderGlossaryConflictResolution(previewBox, {
    mergeResult, serverSnapshot: serverSnap, draftSnapshot: mergeResult.merged,
    titleMap: buildScopeTitleMap(ctx.directions, ctx.projects),
    onChoose: (field, _choice, val) => {
      applyDraft(field === "scope" ? {scope: val.scope, scopeId: val.scopeId} : {[field]: val});
      onMerged?.(serverSnap, mergeResult, field);
    },
  });
  return {ok: true, mergeResult};
}

export function mountGlossaryMergePicker(fieldsBox, ctx, item, onReady) {
  const defaultAliases = [item?.term, ...(item?.aliases || [])].filter((v, i, a) => v && a.indexOf(v) === i);
  const searchInput = el("input", {type: "search", name: "targetTermSearch", placeholder: uiText("Поиск подтверждённого термина…")});
  const targetSel = el("select", {name: "targetTermId", required: true});
  const aliasesArea = el("textarea", {name: "aliases", required: true, rows: 3, value: formatLineList(defaultAliases)});
  const statusNote = node("p", "muted", uiText("Загружаем подтверждённые термины…"));
  const moreBtn = button(uiText("Показать ещё"), "pager-action");
  const titleMap = buildScopeTitleMap(ctx.directions, ctx.projects);
  const selfId = item?.id || item?.proposalId || "";
  const isCandidate = t => t.status === "active" && t.id !== selfId;

  const renderOptions = loaded => {
    const prev = targetSel.value;
    targetSel.replaceChildren();
    if (!loaded.length) {
      targetSel.append(option("", uiText("Нет подтверждённых терминов")));
      statusNote.textContent = searchInput.value.trim()
        ? uiText("Нет подходящих подтверждённых терминов.")
        : uiText("Сначала подтвердите или создайте хотя бы один термин.");
      onReady(false);
      return;
    }
    for (const t of loaded) targetSel.append(option(t.id, `${t.term} (${formatScopeLabel(t, titleMap)})`));
    const preferred = [prev, item?.targetTermId].find(id => id && loaded.some(t => t.id === id));
    if (preferred) targetSel.value = preferred;
    statusNote.textContent = "";
    onReady(Boolean(targetSel.value));
  };

  const pager = mountPaginatedPicker({
    search: searchInput,
    select: targetSel,
    moreBtn,
    initialItems: (ctx.items || []).filter(isCandidate),
    filterRow: isCandidate,
    fetchPage: typeof ctx.api === "function"
      ? ({query, offset, limit}) => glossaryView({status: "active", ...(query ? {query} : {}), limit, offset}, ctx.api, ctx.binding)
      : null,
    renderOptions,
    onError: err => { statusNote.textContent = describeGlossaryError(err); onReady(false); },
  });

  targetSel.addEventListener("change", () => onReady(Boolean(targetSel.value)));
  if (pager.getLoaded().length) renderOptions(pager.getLoaded());
  else onReady(false);

  fieldsBox.append(statusNote, labelled(uiText("Поиск целевого термина"), searchInput),
    labelled(uiText("Целевой подтверждённый термин"), targetSel), el("div", {className: "gl-picker-tools"}, moreBtn),
    labelled(uiText("Добавляемые алиасы (по одному в строке)"), aliasesArea));

  if (typeof ctx.api === "function") pager.loadPage(0, false);
  return () => ({targetTermId: targetSel.value, aliasesText: aliasesArea.value});
}
