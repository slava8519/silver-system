import {uiText} from "./i18n.js";

/** @typedef {Error & {status?: number, payload?: any}} ApiError */

function vaultMeta() {
  return globalThis.document?.querySelector?.('meta[name="brain-vault"]') || null;
}

/**
 * Whether the page was opened in an owner session. Only an explicit
 * `data-owner="0"` on the vault meta tag marks a non-owner session.
 * @returns {boolean}
 */
export function isOwnerSession() {
  return vaultMeta()?.getAttribute?.("data-owner") !== "0";
}

/**
 * Call a backend `/api/...` endpoint with JSON or binary Blob payload.
 * @param {string} path
 * @param {unknown} [payload]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 * @returns {Promise<any>}
 */
export async function api(path, payload, vaultBinding, signal) {
  let response;
  try {
    const file = payload instanceof Blob;
    /** @type {Record<string, string>} */
    const headers = {"X-Brain-Language": globalThis.document?.documentElement?.lang || "ru"};
    const binding = vaultBinding || vaultMeta()?.getAttribute?.("content");
    if (binding) headers["X-Brain-Vault"] = binding;
    response = await fetch("/api/" + path, payload === undefined ? {cache: "no-store", headers, signal} : {
      method: "POST",
      signal,
      headers: {...headers, "Content-Type": file ? "application/octet-stream" : "application/json"},
      body: file ? payload : JSON.stringify(payload)
    });
  } catch (reason) {
    if (signal?.aborted) throw reason;
    throw new Error(uiText("Не удалось связаться с локальным сервером."));
  }
  let result;
  try {
    result = await response.json();
  } catch (reason) {
    if (signal?.aborted) throw reason;
    throw new Error(uiText("Локальный сервер вернул неожиданный ответ. Проверьте результат перед повтором."));
  }
  if (!response.ok) {
    /** @type {ApiError} */
    const error = new Error(result?.error || uiText("Не удалось выполнить запрос."));
    error.status = response.status;
    if (result && typeof result === "object") error.payload = result;
    throw error;
  }
  return result;
}

/**
 * Generate an idempotency request ID with optional prefix.
 * @param {string} [prefix]
 * @returns {string}
 */
export function randomRequestId(prefix = "") {
  let token = "";
  try {
    token = globalThis.crypto?.randomUUID?.() || "";
  } catch {}
  if (!token) token = Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
  return prefix ? `${prefix}-${token}` : token;
}

/**
 * Keep an idempotency key across retries. A lost response might hide a successful
 * write, so only change the key after a known validation failure and an edit.
 * @param {(path: string, payload: any) => Promise<any>} send
 * @param {string} [prefix]
 */
export function createRequest(send, prefix = "") {
  let requestId = randomRequestId(prefix);
  let signature, mayHaveWritten = false;
  return async (path, payload) => {
    const next = JSON.stringify([path, payload]);
    if (signature && next !== signature) {
      if (mayHaveWritten) throw new Error(uiText("Проверьте, сохранилась ли запись. Для новых данных откройте форму заново."));
      requestId = randomRequestId(prefix);
    }
    signature = next;
    const uncertainRetry = mayHaveWritten;
    mayHaveWritten = true;
    try {
      return await send(path, {...payload, requestId});
    } catch (error) {
      // Rejection of a retry cannot disprove a previous write whose response was lost.
      if (!uncertainRetry && [400, 422].includes(error?.status)) mayHaveWritten = false;
      throw error;
    }
  };
}

/**
 * Fetch operation journal list and recovery status.
 * @param {{limit?: number, offset?: number, status?: string, personal?: boolean}} [opts]
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function fetchOps({limit = 20, offset = 0, status = "", personal = true} = {}, send = api, vaultBinding = undefined, signal = undefined) {
  const query = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
    personal: personal ? "1" : "0"
  });
  if (status) query.set("status", status);
  return send("ops?" + query, undefined, vaultBinding, signal);
}

/**
 * Fetch operation detail and optional UTF-8 paged diff.
 * @param {{opId: string, diff?: boolean, limit?: number, offset?: number, personal?: boolean}} opts
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function fetchOpDetail({opId, diff = true, limit = 16384, offset = 0, personal = true}, send = api, vaultBinding = undefined, signal = undefined) {
  const query = new URLSearchParams({
    opId: String(opId || ""),
    diff: diff ? "1" : "0",
    limit: String(limit),
    offset: String(offset),
    personal: personal ? "1" : "0"
  });
  return send("ops/show?" + query, undefined, vaultBinding, signal);
}

/**
 * Preview or apply an operation undo.
 * @param {{opId: string, applyRevision?: string, requestId?: string}} payload
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function undoOperation(payload, send = api, vaultBinding = undefined, signal = undefined) {
  return send("ops/undo", payload, vaultBinding, signal);
}

/**
 * Inspect or apply operation journal recovery / keep_current resolution.
 * @param {{apply?: boolean, resolution?: string, incidentId?: string, previewRevision?: string, opId?: string}} [payload]
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function recoverOps(payload = {}, send = api, vaultBinding = undefined, signal = undefined) {
  return send("ops/recover", payload, vaultBinding, signal);
}

/**
 * Preview or apply detaching a mismatched local operation log.
 * @param {{apply?: boolean}} [payload]
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function detachOps(payload = {}, send = api, vaultBinding = undefined, signal = undefined) {
  return send("ops/detach", payload, vaultBinding, signal);
}

/**
 * Preview or apply operation journal garbage collection.
 * @param {{applyRevision?: string, keepDays?: number, keepCount?: number}} [payload]
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function gcOps(payload = {}, send = api, vaultBinding = undefined, signal = undefined) {
  return send("ops/gc", payload, vaultBinding, signal);
}

/**
 * Fetch transactional drafts list.
 * @param {{limit?: number, offset?: number, status?: string, kind?: string}} [opts]
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function fetchDrafts({limit = 20, offset = 0, status = "", kind = ""} = {}, send = api, vaultBinding = undefined, signal = undefined) {
  const query = new URLSearchParams({
    limit: String(limit),
    offset: String(offset)
  });
  if (status) query.set("status", status);
  if (kind) query.set("kind", kind);
  return send("drafts?" + query, undefined, vaultBinding, signal);
}

/**
 * Fetch draft detail, entries, conflicts, warnings, review items, and UTF-8 paged diff.
 * @param {{draftId: string, generation?: number | null, limit?: number, offset?: number, diffLimit?: number, diffOffset?: number}} opts
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function fetchDraftDiff({draftId, generation = null, limit = 20, offset = 0, diffLimit = 16384, diffOffset = 0}, send = api, vaultBinding = undefined, signal = undefined) {
  const query = new URLSearchParams({
    draftId: String(draftId || ""),
    limit: String(limit),
    offset: String(offset),
    diffLimit: String(diffLimit),
    diffOffset: String(diffOffset)
  });
  if (generation !== undefined && generation !== null && String(generation) !== "") {
    query.set("generation", String(generation));
  }
  return send("drafts/diff?" + query, undefined, vaultBinding, signal);
}

/**
 * Validate a draft generation (and persist validation result by default).
 * @param {{draftId: string, generation?: number | null, persist?: boolean}} payload
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function validateDraft(payload, send = api, vaultBinding = undefined, signal = undefined) {
  return send("drafts/validate", {persist: true, ...payload}, vaultBinding, signal);
}

/**
 * Approve and commit a validated draft using reviewRevision and an idempotency requestId.
 * Supports optional selective commit (`selectedIds`) for `glossary_triage` and `skill_migration`, plus inline `overrides` for `glossary_triage`.
 * @param {{draftId: string, reviewRevision: string, requestId?: string, selectedIds?: string[], overrides?: Record<string, {term?: string, aliases?: string[], definition?: string, outputForm?: string | null, scope?: string, scopeId?: string | null}>}} payload
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function commitDraft(payload, send = api, vaultBinding = undefined, signal = undefined) {
  const requestId = payload?.requestId || randomRequestId("draft-commit");
  return send("drafts/commit", {...payload, requestId}, vaultBinding, signal);
}

/**
 * Reject and discard a draft using reviewRevision and optional reason.
 * @param {{draftId: string, reviewRevision: string, reason?: string}} payload
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function discardDraft(payload, send = api, vaultBinding = undefined, signal = undefined) {
  return send("drafts/discard", {reason: "", ...payload}, vaultBinding, signal);
}

/**
 * Resolve or dismiss a draft review item.
 * @param {{draftId: string, itemId: string, status?: string, resolution?: Record<string, any>}} payload
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function resolveDraftItem(payload, send = api, vaultBinding = undefined, signal = undefined) {
  return send("drafts/resolve-item", {status: "resolved", resolution: {}, ...payload}, vaultBinding, signal);
}

/**
 * Fetch paginated owner Glossary table view, counts, scopes, settings, and diagnostics.
 * @param {{query?: string, scope?: string, scopeId?: string, status?: string, visibility?: "inbox" | "backlog" | "all", minSources?: number, maxSources?: number, olderThanDays?: number, staleOnly?: boolean, hasActiveCollision?: boolean, origin?: string, offset?: number, limit?: number}} [payload]
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function glossaryView(payload = {}, send = api, vaultBinding = undefined, signal = undefined) {
  return send("glossary/view", payload, vaultBinding, signal);
}

/**
 * Fetch paginated pending Glossary proposals for Inbox & owner review.
 * @param {{visibility?: "inbox" | "backlog" | "all", minSources?: number, maxSources?: number, olderThanDays?: number, staleOnly?: boolean, hasActiveCollision?: boolean, origin?: string, query?: string, scope?: string, scopeId?: string, offset?: number, limit?: number}} [payload]
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function glossaryProposals(payload = {}, send = api, vaultBinding = undefined, signal = undefined) {
  return send("glossary/proposals", payload, vaultBinding, signal);
}

/**
 * Run batch or single-term Glossary lookup (read-only, dataOnly).
 * @param {{terms?: string[], term?: string, directionId?: string, projectId?: string, includeProposed?: boolean}} payload
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function glossaryLookup(payload, send = api, vaultBinding = undefined, signal = undefined) {
  return send("glossary/lookup", payload, vaultBinding, signal);
}

/**
 * Preview an owner Glossary mutation and obtain a 300s one-time confirmation token.
 * @param {{payload: Record<string, any>, revision: string}} payload
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function glossaryPreview(payload, send = api, vaultBinding = undefined, signal = undefined) {
  return send("glossary/preview", payload, vaultBinding, signal);
}

/**
 * Apply a previewed owner Glossary mutation atomically with revision and token.
 * @param {{payload: Record<string, any>, revision: string, token: string}} payload
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function glossaryApply(payload, send = api, vaultBinding = undefined, signal = undefined) {
  return send("glossary/apply", payload, vaultBinding, signal);
}

/**
 * Fetch paginated Context Skills catalog view (`personalization/context/view`).
 * @param {Record<string, any>} [payload]
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function fetchContextCatalog(payload = {}, send = api, vaultBinding = undefined, signal = undefined) {
  return send("personalization/context/view", payload, vaultBinding, signal);
}

/**
 * Invoke a Context Skills endpoint (`personalization/context/<endpoint>`).
 * @param {string} endpoint
 * @param {Record<string, any>} [payload]
 * @param {typeof api} [send]
 * @param {string} [vaultBinding]
 * @param {AbortSignal} [signal]
 */
export function postContextAction(endpoint, payload = {}, send = api, vaultBinding = undefined, signal = undefined) {
  return send("personalization/context/" + endpoint, payload, vaultBinding, signal);
}
