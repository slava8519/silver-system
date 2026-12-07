import {uiText} from "../workspace-language.js";
import {button as domButton, notice as domNotice} from "./dom.js";

/**
 * Return true if the error represents an HTTP 409 revision conflict.
 * @param {unknown} error
 * @returns {boolean}
 */
export function isConflictError(error) {
  return Boolean(error && typeof error === "object" && /** @type {{status?: number}} */ (error).status === 409);
}

/**
 * Render an error notice and, when `error.status === 409`, append a reload action.
 * @param {any} container
 * @param {Error & {status?: number}} error
 * @param {{
 *   reloadLabel?: string,
 *   buttonClass?: string,
 *   onReload?: () => any,
 *   onNonConflict?: (error: Error) => void,
 *   replace?: boolean,
 *   noticeFn?: (text: string) => any,
 *   buttonFn?: (text: string, className: string, action: () => any) => any
 * }} [options]
 * @returns {boolean}
 */
export function renderConflictAction(
  container,
  error,
  {
    reloadLabel = uiText("Перечитать данные"),
    buttonClass = "button button-secondary",
    onReload,
    onNonConflict,
    replace = true,
    noticeFn = domNotice,
    buttonFn = domButton
  } = {}
) {
  const errNode = noticeFn(error.message);
  if (replace) container.replaceChildren(errNode);
  else container.append(errNode);
  const conflict = isConflictError(error);
  if (conflict && onReload) {
    container.append(buttonFn(reloadLabel, buttonClass, onReload));
  } else if (!conflict && onNonConflict) {
    onNonConflict(error);
  }
  return conflict;
}
