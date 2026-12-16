import {uiText} from "./i18n.js";

/** @typedef {Error & {status?: number}} ApiError */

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
    const binding = vaultBinding || globalThis.document?.querySelector?.('meta[name="brain-vault"]')?.getAttribute?.("content");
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
