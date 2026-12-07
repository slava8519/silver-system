/**
 * Safely read a string value from Web Storage.
 * @param {string} key
 * @param {Pick<Storage, "getItem"> | null} [storage]
 * @returns {string | null}
 */
export function readStorage(key, storage) {
  try {
    const target = storage === undefined ? globalThis.localStorage : storage;
    return target?.getItem?.(key) ?? null;
  } catch {
    return null;
  }
}

/**
 * Safely write or remove a string value in Web Storage.
 * @param {string} key
 * @param {string | number | boolean | null | undefined} value
 * @param {Pick<Storage, "setItem" | "removeItem"> | null} [storage]
 * @returns {boolean}
 */
export function writeStorage(key, value, storage) {
  try {
    const target = storage === undefined ? globalThis.localStorage : storage;
    if (!target) return false;
    if (value == null) target.removeItem?.(key);
    else target.setItem?.(key, String(value));
    return true;
  } catch {
    return false;
  }
}

/**
 * Safely read and JSON-parse a value from Web Storage.
 * @template T
 * @param {string} key
 * @param {T} [fallback]
 * @param {Pick<Storage, "getItem"> | null} [storage]
 * @returns {T}
 */
export function readJsonStorage(key, fallback = null, storage) {
  try {
    const target = storage === undefined ? globalThis.localStorage : storage;
    const raw = target?.getItem?.(key);
    if (!raw) return fallback;
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

/**
 * Safely JSON-stringify and store (or remove if nullish) a value in Web Storage.
 * @param {string} key
 * @param {unknown} value
 * @param {Pick<Storage, "setItem" | "removeItem"> | null} [storage]
 * @returns {boolean}
 */
export function writeJsonStorage(key, value, storage) {
  try {
    const target = storage === undefined ? globalThis.localStorage : storage;
    if (!target) return false;
    if (value == null) target.removeItem?.(key);
    else target.setItem?.(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

/**
 * Read JSON from `sessionStorage` with safe fallback.
 * @template T
 * @param {string} key
 * @param {T} [fallback]
 * @returns {T}
 */
export function readSessionJson(key, fallback = null) {
  try {
    return readJsonStorage(key, fallback, globalThis.sessionStorage);
  } catch {
    return fallback;
  }
}

/**
 * Write JSON (or clear when nullish) in `sessionStorage`.
 * @param {string} key
 * @param {unknown} value
 * @returns {boolean}
 */
export function writeSessionJson(key, value) {
  try {
    return writeJsonStorage(key, value, globalThis.sessionStorage);
  } catch {
    return false;
  }
}
