import {uiText} from "./i18n.js";
import {button as domButton, labelled as domLabelled, node as domNode} from "./dom.js";
import {showToast} from "./toast.js";

/**
 * Copy text via Clipboard API with hidden-textarea execCommand fallback.
 * @param {string} text
 * @param {{clipboard?: {writeText?: (text: string) => Promise<void>}, doc?: any, focusTarget?: any}} [options]
 * @returns {Promise<{ok: boolean, method: "clipboard" | "execCommand" | "manual"}>}
 */
export async function copyText(
  text,
  {clipboard = globalThis.navigator?.clipboard, doc = globalThis.document, focusTarget = null} = {}
) {
  if (clipboard?.writeText) {
    try {
      await clipboard.writeText(text);
      return {ok: true, method: "clipboard"};
    } catch { /* Embedded views and browser permissions can restrict clipboard access. */ }
  }
  if (doc?.createElement && doc?.body) {
    const field = doc.createElement("textarea");
    field.value = text;
    field.setAttribute?.("readonly", "");
    if (field.style) {
      field.style.position = "fixed";
      field.style.opacity = "0";
      field.style.pointerEvents = "none";
    }
    doc.body.append(field);
    field.focus?.({preventScroll: true});
    field.select?.();
    field.setSelectionRange?.(0, text.length);
    let copied = false;
    try {
      copied = doc.execCommand?.("copy") === true;
    } catch {
      copied = false;
    }
    field.remove?.();
    focusTarget?.focus?.({preventScroll: true});
    if (copied) return {ok: true, method: "execCommand"};
  }
  return {ok: false, method: "manual"};
}

/**
 * Copy text using a visible manual textarea inside `manualHost` if Clipboard API fails.
 * @param {string} text
 * @param {{
 *   host: any,
 *   manualHost: any,
 *   control?: any,
 *   fieldClass?: string,
 *   ariaLabel?: string,
 *   wrapField?: (field: any) => any,
 *   nodeFn?: (tag: string, className?: string, text?: any) => any
 * }} options
 * @returns {Promise<{ok: boolean, method: "clipboard" | "execCommand" | "manual" | "aborted"}>}
 */
export async function copyWithManualFallback(
  text,
  {host, manualHost, control = null, fieldClass = "", ariaLabel = "", wrapField = null, nodeFn = domNode}
) {
  const doc = host?.ownerDocument || globalThis.document;
  try {
    const clipboard = doc?.defaultView?.navigator?.clipboard || globalThis.navigator?.clipboard;
    if (clipboard?.writeText) {
      await clipboard.writeText(text);
      return {ok: true, method: "clipboard"};
    }
  } catch {
    // Embedded views and browser permissions can restrict clipboard access.
  }
  if (host?.isConnected === false) return {ok: false, method: "aborted"};
  const field = nodeFn("textarea", fieldClass);
  field.readOnly = true;
  field.rows = 4;
  field.value = text;
  if (ariaLabel) field.setAttribute("aria-label", ariaLabel);
  manualHost.append(wrapField ? wrapField(field) : field);
  if ("hidden" in manualHost) manualHost.hidden = false;
  field.focus?.();
  field.select?.();
  let copied = false;
  try {
    copied = doc?.execCommand?.("copy") === true;
  } catch {
    // The selected text remains available through the system copy action.
  }
  if (!copied) return {ok: false, method: "manual"};
  if ("hidden" in manualHost) manualHost.hidden = true;
  manualHost.replaceChildren();
  control?.focus?.();
  return {ok: true, method: "execCommand"};
}

/**
 * @typedef {Object} CopyOption
 * @property {string} label
 * @property {string} [ariaLabel]
 * @property {() => string} text
 * @property {boolean} [primary]
 * @property {string} success
 */

/**
 * Render one or more copy buttons with shared status & manual fallback region.
 * @param {{node?: any, button?: any, labelled?: any}} [ui]
 * @param {CopyOption[]} [options]
 * @param {Node[]} [additionalActions]
 * @returns {HTMLElement}
 */
export function copyControls(ui = {}, options = [], additionalActions = []) {
  const {node = domNode, button = domButton, labelled = domLabelled} = ui || {};
  const group = node("div", "copy-box");
  const actions = node("div", "work-tools");
  const feedback = node("div", "copy-box-status");
  feedback.setAttribute("role", "status");
  const manual = node("div", "copy-box-manual");
  for (const {label, ariaLabel, text, primary, success} of options) {
    const control = button(label, "button button-" + (primary ? "primary" : "secondary"), async () => {
      const value = text();
      feedback.textContent = "";
      manual.replaceChildren();
      const result = await copyWithManualFallback(value, {
        host: group,
        manualHost: manual,
        control,
        nodeFn: node,
        wrapField: field => labelled(uiText("Текст для ручного копирования"), field)
      });
      if (result.method === "aborted") return;
      if (!result.ok) {
        feedback.textContent = uiText("Скопируйте выделенный текст.");
        return;
      }
      feedback.textContent = success;
      showToast(success, {kind: "ok", doc: group?.ownerDocument || globalThis.document});
    });
    if (ariaLabel) control.setAttribute("aria-label", ariaLabel);
    actions.append(control);
  }
  actions.append(...additionalActions);
  group.append(actions, feedback, manual);
  return group;
}
