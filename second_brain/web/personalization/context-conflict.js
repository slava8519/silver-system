import {uiText} from "../shared/i18n.js";
import {button, el, node, notice} from "../shared/dom.js";
import {
  buildTargetLabel, contextCoverages, contextMatches, contextPurposes, describeContextError,
  formatContextDateTime, formatOperationsLabel, formatSnapshotSummary, mergeTargetTitles, targetKey,
} from "./context-labels.js";
import {renderContextDiff, renderContextPreview} from "./context-preview.js";

export const CONFLICT_CODES = new Set(["stale_revision", "review_required", "conflict"]);

const SKILL_FIELDS = ["title", "body"];
const BINDING_FIELDS = ["skillId", "target", "coverage", "operations", "purpose", "match", "condition", "group", "order", "validUntil"];

function fieldLabel(field) {
  const map = {
    title: uiText("Название"),
    body: uiText("Текст"),
    skillId: uiText("Навык"),
    target: uiText("Область"),
    coverage: uiText("Охват"),
    operations: uiText("Применимые действия"),
    purpose: uiText("Назначение результата"),
    match: uiText("Когда применять"),
    condition: uiText("Условие"),
    group: uiText("Группа правил"),
    order: uiText("Порядок"),
    validUntil: uiText("Срок действия"),
  };
  return map[field] || field;
}

function normalizeValidUntil(val) {
  if (!val || !String(val).trim()) return null;
  const ms = Date.parse(String(val));
  return Number.isFinite(ms) ? new Date(ms).toISOString().slice(0, 19) + "Z" : String(val).trim();
}

function normalizeField(field, snap) {
  const val = snap?.[field];
  if (field === "title") return String(val ?? "").trim();
  if (field === "body") return String(val ?? "").replace(/\r\n?/g, "\n").replace(/\n+$/, "");
  if (field === "skillId") return String(val ?? "");
  if (field === "target") return targetKey(val);
  if (field === "coverage") return String(val || "self");
  if (field === "operations") {
    const ops = Array.isArray(val) && val.length ? val : ["*"];
    return JSON.stringify(ops.includes("*") ? ["*"] : [...new Set(ops)].sort());
  }
  if (field === "purpose") return String(val || "owner");
  if (field === "match") return String(val || "when");
  if (field === "condition") return snap?.match === "always" ? "" : String(val ?? "").trim();
  if (field === "group") return String(val ?? "").trim();
  if (field === "order") return Number.isFinite(Number(val)) ? Math.trunc(Number(val)) : 100;
  if (field === "validUntil") return normalizeValidUntil(val);
  return val ?? null;
}

function cloneValue(val) {
  if (Array.isArray(val)) return [...val];
  if (val && typeof val === "object") return {...val};
  return val;
}

export function mergeThreeWayFields(baseSnapshot, serverSnapshot, localDraft, mode) {
  const fields = mode === "save_skill" ? SKILL_FIELDS : BINDING_FIELDS;
  const hasBase = Boolean(baseSnapshot && typeof baseSnapshot === "object");
  const merged = {};
  const autoMerged = [];
  const keptLocal = [];
  const conflicts = [];

  for (const field of fields) {
    const baseRaw = hasBase ? baseSnapshot[field] : undefined;
    const serverRaw = serverSnapshot?.[field];
    const localRaw = localDraft?.[field];
    const baseNorm = hasBase ? normalizeField(field, baseSnapshot) : null;
    const serverNorm = normalizeField(field, serverSnapshot);
    const localNorm = normalizeField(field, localDraft);

    if (localNorm === serverNorm) {
      merged[field] = cloneValue(localRaw !== undefined ? localRaw : serverRaw);
    } else if (hasBase && localNorm === baseNorm) {
      merged[field] = cloneValue(serverRaw);
      autoMerged.push({field, from: cloneValue(baseRaw), to: cloneValue(serverRaw)});
    } else if (hasBase && serverNorm === baseNorm) {
      merged[field] = cloneValue(localRaw);
      keptLocal.push({field, value: cloneValue(localRaw)});
    } else {
      merged[field] = cloneValue(localRaw);
      conflicts.push({field, base: cloneValue(baseRaw), server: cloneValue(serverRaw), local: cloneValue(localRaw)});
    }
  }
  return {mode, merged, autoMerged, keptLocal, conflicts, hasConflicts: conflicts.length > 0};
}

export function checkDetailConflictStatus(detail) {
  if (!detail || detail.status === "missing") {
    return {ok: false, status: "missing", message: uiText("Запись не найдена в хранилище. Обновите список.")};
  }
  if (detail.status === "revoked") {
    return {ok: false, status: "revoked", message: uiText("Запись отозвана в хранилище. Обновите список или восстановите нужную версию.")};
  }
  if (detail.status === "needs_review") {
    return {ok: false, status: "needs_review", message: uiText("Запись требует сверки после внешней правки. Откройте карточку и выполните сверку.")};
  }
  return {ok: true};
}

export function extractSnapshotFromDetail(mode, detail, fallbackBase = null) {
  if (mode === "save_skill") {
    return {
      title: detail?.fields?.title ?? fallbackBase?.title ?? "",
      body: detail?.body ?? detail?.fields?.body ?? "",
    };
  }
  const src = detail?.fields || detail || {};
  return {
    skillId: src.skillId ?? fallbackBase?.skillId ?? "",
    target: src.target ?? fallbackBase?.target ?? null,
    coverage: src.coverage || "self",
    operations: Array.isArray(src.operations) && src.operations.length ? [...src.operations] : ["*"],
    purpose: src.purpose || "owner",
    match: src.match || "when",
    condition: src.condition || "",
    group: src.group || "",
    order: src.order ?? 100,
    validUntil: src.validUntil ?? null,
  };
}

function formatConflictValue(field, val, targetTitles) {
  if (val == null || val === "") return "—";
  if (field === "target") return buildTargetLabel(val, targetTitles);
  if (field === "operations") return formatOperationsLabel(val);
  if (field === "coverage") return contextCoverages[val] || String(val);
  if (field === "purpose") return contextPurposes[val] || String(val);
  if (field === "match") return contextMatches[val] || String(val);
  if (field === "validUntil") return formatContextDateTime(val);
  return String(val);
}

function buildDiffText(mode, snap, targetTitles) {
  if (mode === "save_skill") {
    return [snap?.title || "", snap?.body ?? ""].filter(Boolean).join("\n\n");
  }
  return formatSnapshotSummary(snap, targetTitles);
}

export function renderConflictResolution(previewBox, {
  mode, mergeResult, serverSnapshot, draftSnapshot, targetTitles, onChoose,
}) {
  previewBox.replaceChildren();
  if (mergeResult.hasConflicts) {
    previewBox.append(notice(uiText("Обнаружены расхождения по полям. Выберите вариант для каждого конфликта и нажмите «Проверить изменения».")));
  } else if (mergeResult.autoMerged.length) {
    previewBox.append(node("p", "muted", uiText("Изменения других полей подтянуты из хранилища. Проверьте форму и нажмите «Проверить изменения».")));
  } else {
    previewBox.append(node("p", "muted", uiText("Ревизия обновлена. Нажмите «Проверить изменения».")));
  }

  if (mergeResult.autoMerged.length) {
    const names = mergeResult.autoMerged.map(m => fieldLabel(m.field)).join(", ");
    previewBox.append(node("p", "muted", `${uiText("Подтянуты изменения из хранилища: ")}${names}`));
  }

  let currentDraft = {...draftSnapshot};
  const diffHost = el("div", {className: "ctx-conflict-diff"});
  const updateDiff = () => {
    diffHost.replaceChildren(renderContextDiff(
      uiText("В хранилище сейчас"), buildDiffText(mode, serverSnapshot, targetTitles),
      uiText("Ваш черновик"), buildDiffText(mode, currentDraft, targetTitles),
    ));
  };

  if (mergeResult.conflicts.length) {
    const box = el("div", {className: "ctx-conflict-box"});
    for (const conflict of mergeResult.conflicts) {
      let chosen = "local";
      const localBtn = button(uiText("Мой вариант"), "button button-secondary", null);
      const serverBtn = button(uiText("Из хранилища"), "button button-secondary", null);
      const syncBtns = () => {
        localBtn.setAttribute("aria-pressed", String(chosen === "local"));
        serverBtn.setAttribute("aria-pressed", String(chosen === "server"));
      };
      localBtn.addEventListener("click", () => {
        chosen = "local";
        currentDraft = {...currentDraft, [conflict.field]: conflict.local};
        syncBtns();
        updateDiff();
        onChoose?.(conflict.field, "local", conflict.local);
      });
      serverBtn.addEventListener("click", () => {
        chosen = "server";
        currentDraft = {...currentDraft, [conflict.field]: conflict.server};
        syncBtns();
        updateDiff();
        onChoose?.(conflict.field, "server", conflict.server);
      });
      syncBtns();
      box.append(el("div", {className: "ctx-conflict-item", dataset: {conflictField: conflict.field}},
        node("strong", "", fieldLabel(conflict.field)),
        node("p", "muted", `${uiText("В хранилище сейчас")}: ${formatConflictValue(conflict.field, conflict.server, targetTitles)}`),
        node("p", "muted", `${uiText("Ваш черновик")}: ${formatConflictValue(conflict.field, conflict.local, targetTitles)}`),
        el("div", {className: "ctx-conflict-choices"}, localBtn, serverBtn)));
    }
    previewBox.append(box);
  }
  updateDiff();
  previewBox.append(diffHost);
}

export async function refreshConflictRevision({
  ctx, mode, opts, readDraft, applyDraft, getBaseSnapshot, onMerged, previewBox, onRevisions,
}) {
  const fresh = await ctx.request("view", {limit: 1});
  if (fresh?.targetTitles) mergeTargetTitles(ctx.targetTitles, fresh.targetTitles);
  const activeRev = fresh?.revision || null;
  const recId = mode === "save_skill" ? opts.skill?.id : mode === "save_binding" ? opts.binding?.id : null;
  if (!recId) {
    onRevisions({activeRevision: activeRev, recordRevision: null});
    if (previewBox.isConnected) previewBox.replaceChildren(node("p", "muted", uiText("Ревизия обновлена. Нажмите «Проверить изменения».")));
    return {ok: true};
  }
  let detail;
  try {
    detail = await ctx.request("detail", {id: recId});
  } catch (err) {
    onRevisions({activeRevision: activeRev, recordRevision: null});
    if (previewBox.isConnected) previewBox.replaceChildren(notice(describeContextError(err)));
    return {ok: false, status: err?.payload?.code || "missing"};
  }
  if (detail?.targetTitles) mergeTargetTitles(ctx.targetTitles, detail.targetTitles);
  const statusCheck = checkDetailConflictStatus(detail);
  if (!statusCheck.ok) {
    onRevisions({activeRevision: activeRev, recordRevision: null});
    if (previewBox.isConnected) previewBox.replaceChildren(notice(statusCheck.message));
    return statusCheck;
  }
  const serverSnapshot = extractSnapshotFromDetail(mode, detail, getBaseSnapshot?.());
  const localDraft = readDraft();
  const mergeResult = mergeThreeWayFields(getBaseSnapshot?.(), serverSnapshot, localDraft, mode);
  applyDraft(mergeResult.merged);
  onRevisions({activeRevision: activeRev, recordRevision: detail?.revision || null});
  onMerged?.(serverSnapshot, mergeResult);
  if (!previewBox.isConnected) return {ok: true, mergeResult};
  renderConflictResolution(previewBox, {
    mode, mergeResult, serverSnapshot, draftSnapshot: mergeResult.merged, targetTitles: ctx.targetTitles,
    onChoose: (field, _choice, val) => {
      applyDraft({[field]: val});
      onMerged?.(serverSnapshot, mergeResult, field);
    },
  });
  return {ok: true, mergeResult};
}

export function showContextActionError({previewBox, invalidate, error, onRefreshConflict}) {
  invalidate(false);
  previewBox.replaceChildren(notice(describeContextError(error)));
  const code = error?.payload?.code || error?.payload?.error || error?.code || (error?.status === 409 ? "conflict" : "");
  if (!CONFLICT_CODES.has(code)) return;
  const refreshBtn = button(uiText("Обновить ревизию"), "pager-action", async () => {
    refreshBtn.disabled = true;
    try {
      await onRefreshConflict();
    } catch (err) {
      if (previewBox.isConnected) previewBox.replaceChildren(notice(describeContextError(err)));
    }
  });
  previewBox.append(refreshBtn);
}

export async function runContextPreview({
  st, ctx, mode, opts = {}, host, previewBox, buildPayload, syncButtons, invalidate, onError, isBlocked = () => false,
}) {
  if (isBlocked() || st.previewing || st.applying) return;
  const payload = buildPayload();
  if (!payload) return;
  const seqAtStart = st.editSeq, myPreview = ++st.previewSeq;
  const payloadKey = JSON.stringify(payload);
  st.previewing = true;
  invalidate(false);
  previewBox.replaceChildren(node("span", "muted", uiText("Сверяем…")));
  try {
    const res = await ctx.request("preview", {payload, revision: st.activeRevision});
    if (!host.isConnected || myPreview !== st.previewSeq) return;
    if (seqAtStart !== st.editSeq || JSON.stringify(buildPayload()) !== payloadKey) {
      st.reviewed = null;
      previewBox.replaceChildren(node("p", "muted", uiText("Форма изменилась во время проверки. Нажмите «Проверить изменения» снова.")));
      return;
    }
    if (res?.targetTitles) mergeTargetTitles(ctx.targetTitles, res.targetTitles);
    st.activeRevision = res.revision || st.activeRevision;
    st.reviewed = {payload, payloadKey, editSeq: seqAtStart, revision: st.activeRevision, token: res.token};
    renderContextPreview(previewBox, mode, res, ctx.targetTitles, opts);
  } catch (error) {
    if (host.isConnected && myPreview === st.previewSeq && seqAtStart === st.editSeq) onError(error);
  } finally {
    if (myPreview === st.previewSeq) { st.previewing = false; if (host.isConnected) syncButtons(); }
  }
}

export async function runContextApply({
  st, ctx, mode, host, session, buildPayload, syncButtons, invalidate, onError, onApplied = null, isBlocked = () => false, event = null,
}) {
  if (isBlocked() || st.previewing || st.applying || !st.reviewed || (event && event.isTrusted === false)) return;
  if (st.reviewed.editSeq !== st.editSeq || JSON.stringify(buildPayload()) !== st.reviewed.payloadKey) {
    invalidate(false);
    return;
  }
  st.applying = true;
  syncButtons();
  try {
    const result = await ctx.request("apply", {
      payload: st.reviewed.payload, revision: st.reviewed.revision, token: st.reviewed.token,
    });
    if (result?.revision) ctx.revision = result.revision;
    onApplied?.(result);
    await ctx.refresh?.(mode, result);
    session.close();
  } catch (error) {
    if (host.isConnected) onError(error);
  } finally {
    st.applying = false;
    if (host.isConnected) syncButtons();
  }
}
