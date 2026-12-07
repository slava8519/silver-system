import {uiText} from "../workspace-language.js";

/** @typedef {Error & {status?: number}} ApiError */

/**
 * Call a backend `/api/...` endpoint with JSON or binary Blob payload.
 * @param {string} path
 * @param {unknown} [payload]
 * @param {string} [vaultBinding]
 * @returns {Promise<any>}
 */
export async function api(path, payload, vaultBinding) {
  let response;
  try {
    const file = payload instanceof Blob;
    /** @type {Record<string, string>} */
    const headers = {"X-Brain-Language": globalThis.document?.documentElement?.lang || "ru"};
    if (vaultBinding) headers["X-Brain-Vault"] = vaultBinding;
    response = await fetch("/api/" + path, payload === undefined ? {cache: "no-store", headers} : {
      method: "POST",
      headers: {...headers, "Content-Type": file ? "application/octet-stream" : "application/json"},
      body: file ? payload : JSON.stringify(payload)
    });
  } catch {
    throw new Error(uiText("Не удалось связаться с локальным сервером."));
  }
  const result = await response.json();
  if (!response.ok) {
    /** @type {ApiError} */
    const error = new Error(result.error || uiText("Не удалось выполнить запрос."));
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
