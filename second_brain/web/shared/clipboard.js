import {uiText} from "./i18n.js";
import {button as domButton, labelled as domLabelled, node as domNode} from "./dom.js";
import {showToast} from "./toast.js";
import {editorDialogOpen, openEditorDialog} from "./editor-dialog.js";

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

/**
 * @typedef {Object} PromptCopyDialog
 * @property {HTMLTextAreaElement} preview
 * @property {HTMLElement} status
 * @property {HTMLButtonElement} copy
 * @property {HTMLButtonElement} close
 * @property {{close: () => void, requestClose: (after?: () => void) => void}} session
 * @property {boolean} busy
 * @property {string} copied
 * @property {(value: string) => void} setText
 */

/**
 * Open a compact dialog with a read-only prompt preview, a copy button and a
 * close button. A failed clipboard write selects the preview for manual copying.
 * `onInput` runs once before the dialog opens and again on every input event.
 * @param {{
 *   title: string, context?: string, trigger?: Element | null, content?: HTMLElement,
 *   label?: string, text?: string, rows?: number, previewClass?: string, statusClass?: string,
 *   copyLabel?: string, success?: string, manual?: string, toast?: boolean,
 *   initialFocus?: (dialog: PromptCopyDialog) => HTMLElement | null,
 *   isDirty?: (dialog: PromptCopyDialog) => boolean,
 *   onInput?: (dialog: PromptCopyDialog) => void
 * }} options
 * @returns {PromptCopyDialog | null}
 */
export function openPromptCopyDialog({
  title, context, trigger, content = domNode("div", "dialog-form"), label = uiText("Текст для ИИ-клиента"),
  text = "", rows = 7, previewClass = "", statusClass = "muted", copyLabel = uiText("Скопировать для чата"),
  success = uiText("Скопировано. Вставьте запрос в ИИ-клиент."), manual = uiText("Скопируйте выделенный текст."),
  toast = false, initialFocus = null, isDirty = null, onInput = null,
}) {
  if (editorDialogOpen()) return null;
  const preview = domNode("textarea", previewClass);
  preview.readOnly = true;
  preview.rows = rows;
  preview.value = text;
  const status = domNode("p", statusClass);
  status.setAttribute("role", "status");
  const state = {busy: false, copied: ""};
  const copy = domButton(copyLabel, "button button-primary", async () => {
    if (state.busy || copy.disabled) return;
    const value = preview.value;
    state.busy = copy.disabled = true;
    try {
      const {ok} = await copyText(value, {focusTarget: copy});
      if (preview.value !== value) return;
      if (ok) {
        state.copied = value;
        status.textContent = success;
        if (toast) showToast(success, {kind: "ok", doc: content.ownerDocument || globalThis.document});
      } else {
        preview.focus();
        preview.select();
        status.textContent = manual;
      }
    } finally {
      state.busy = false;
      copy.disabled = !preview.value;
    }
  });
  const close = domButton(uiText("Закрыть"), "button button-secondary", () => dialog.session.requestClose());
  const actions = domNode("div", "work-tools");
  actions.append(copy, close);
  content.append(domLabelled(label, preview), actions, status);
  /** @type {PromptCopyDialog} */
  const dialog = {
    preview, status, copy, close, session: null,
    get busy() { return state.busy; },
    get copied() { return state.copied; },
    setText(value) {
      preview.value = value;
      copy.disabled = state.busy || !value;
    },
  };
  dialog.setText(preview.value);
  if (onInput) {
    const run = () => onInput(dialog);
    content.addEventListener("input", run);
    run();
  }
  const initial = preview.value;
  dialog.session = openEditorDialog({
    title, context, content, trigger, size: "compact",
    initialFocus: (initialFocus && initialFocus(dialog)) || preview,
    isBusy: () => state.busy,
    isDirty: isDirty ? () => isDirty(dialog)
      : () => Boolean(preview.value && preview.value !== initial && preview.value !== state.copied),
  });
  return dialog;
}
