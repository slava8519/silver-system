import {uiText} from "../shared/i18n.js";
import {button, el, node, notice} from "../shared/dom.js";
import {
  buildTargetLabel, contextCoverages, contextMatches, contextPurposes, describeContextError,
  formatContextDateTime, formatOperationsLabel, formatSnapshotSummary, mergeTargetTitles, targetKey,
} from "./context-labels.js";
import {renderContextDiff} from "./context-preview.js";

const SKILL_FIELDS = ["title", "body"];
const BINDING_FIELDS = ["skillId", "target", "coverage", "operations", "purpose", "match", "condition", "whenNot", "group", "order", "validUntil"];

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
    whenNot: uiText("Когда НЕ применять (when_not)"),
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
  if (field === "whenNot") return snap?.match === "always" ? "" : String(val ?? "").trim();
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

/**
 * Parameterized 3-way field merge shared by Context Skills and Glossary conflict resolvers.
 */
export function mergeThreeWayRecords({
  mode,
  fields,
  base,
  server,
  draft,
  normalize,
  readValue = (field, snap) => cloneValue(snap?.[field]),
  writeValue = (target, field, value) => { target[field] = value; },
}) {
  const hasBase = Boolean(base && typeof base === "object");
  const merged = {};
  const autoMerged = [];
  const keptLocal = [];
  const conflicts = [];

  for (const field of fields) {
    const baseVal = hasBase ? readValue(field, base) : undefined;
    const serverVal = readValue(field, server);
    const localVal = readValue(field, draft);
    const baseNorm = hasBase ? normalize(field, base) : null;
    const serverNorm = normalize(field, server);
    const localNorm = normalize(field, draft);

    if (localNorm === serverNorm) {
      writeValue(merged, field, localVal !== undefined ? localVal : serverVal);
    } else if (hasBase && localNorm === baseNorm) {
      writeValue(merged, field, serverVal);
      autoMerged.push({field, from: baseVal, to: serverVal});
    } else if (hasBase && serverNorm === baseNorm) {
      writeValue(merged, field, localVal);
      keptLocal.push({field, value: localVal});
    } else {
      writeValue(merged, field, localVal);
      conflicts.push({field, base: baseVal, server: serverVal, local: localVal});
    }
  }
  return {mode, merged, autoMerged, keptLocal, conflicts, hasConflicts: conflicts.length > 0};
}

export function mergeThreeWayFields(baseSnapshot, serverSnapshot, localDraft, mode) {
  return mergeThreeWayRecords({
    mode,
    fields: mode === "save_skill" ? SKILL_FIELDS : BINDING_FIELDS,
    base: baseSnapshot,
    server: serverSnapshot,
    draft: localDraft,
    normalize: normalizeField,
  });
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
    whenNot: src.whenNot || "",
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

/**
 * Parameterized field-level conflict resolution UI shared by Context Skills and Glossary.
 */
export function renderFieldConflictResolution(previewBox, {
  mergeResult,
  serverSnapshot,
  draftSnapshot,
  getFieldLabel,
  formatValue,
  renderDiff,
  applyField = (draft, field, val) => ({...draft, [field]: val}),
  datasetKey = "conflictField",
  messages,
  onChoose,
}) {
  previewBox.replaceChildren();
  previewBox.append(mergeResult.hasConflicts
    ? notice(messages.hasConflicts)
    : node("p", "muted", mergeResult.autoMerged.length ? messages.autoMerged : messages.refreshed));

  if (mergeResult.autoMerged.length) {
    const names = mergeResult.autoMerged.map(m => getFieldLabel(m.field)).join(", ");
    previewBox.append(node("p", "muted", `${uiText("Подтянуты изменения из хранилища: ")}${names}`));
  }

  let currentDraft = {...draftSnapshot};
  const diffHost = el("div", {className: "ctx-conflict-diff"});
  const updateDiff = () => {
    diffHost.replaceChildren(renderDiff(uiText("В хранилище сейчас"), serverSnapshot, uiText("Ваш черновик"), currentDraft));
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
      const pick = (which, val) => {
        chosen = which;
        currentDraft = applyField(currentDraft, conflict.field, val);
        syncBtns();
        updateDiff();
        onChoose?.(conflict.field, which, val);
      };
      localBtn.addEventListener("click", () => pick("local", conflict.local));
      serverBtn.addEventListener("click", () => pick("server", conflict.server));
      syncBtns();
      box.append(el("div", {className: "ctx-conflict-item", dataset: {[datasetKey]: conflict.field}},
        node("strong", "", getFieldLabel(conflict.field)),
        node("p", "muted", `${uiText("В хранилище сейчас")}: ${formatValue(conflict.field, conflict.server)}`),
        node("p", "muted", `${uiText("Ваш черновик")}: ${formatValue(conflict.field, conflict.local)}`),
        el("div", {className: "ctx-conflict-choices"}, localBtn, serverBtn)));
    }
    previewBox.append(box);
  }
  updateDiff();
  previewBox.append(diffHost);
}

export function renderConflictResolution(previewBox, {
  mode, mergeResult, serverSnapshot, draftSnapshot, targetTitles, onChoose,
}) {
  renderFieldConflictResolution(previewBox, {
    mergeResult,
    serverSnapshot,
    draftSnapshot,
    getFieldLabel: fieldLabel,
    formatValue: (field, val) => formatConflictValue(field, val, targetTitles),
    renderDiff: (leftLabel, leftSnap, rightLabel, rightSnap) => renderContextDiff(
      leftLabel, buildDiffText(mode, leftSnap, targetTitles),
      rightLabel, buildDiffText(mode, rightSnap, targetTitles),
    ),
    datasetKey: "conflictField",
    messages: {
      hasConflicts: uiText("Обнаружены расхождения по полям. Выберите вариант для каждого конфликта и нажмите «Проверить изменения»."),
      autoMerged: uiText("Изменения других полей подтянуты из хранилища. Проверьте форму и нажмите «Проверить изменения»."),
      refreshed: uiText("Ревизия обновлена. Нажмите «Проверить изменения»."),
    },
    onChoose,
  });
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
