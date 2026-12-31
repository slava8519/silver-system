import {uiText} from "./i18n.js";
import {button, node, rememberFocus, restoreFocus} from "./dom.js";
import {renderConflictAction} from "./conflict.js";
export {rememberFocus, restoreFocus, renderConflictAction};
let active = null;

export function editorDialogOpen() {
  return active !== null;
}

// The router calls this on Back/Forward as well as on a hash link.
export function leaveEditor(continueNavigation) {
  if (active) active.requestClose(continueNavigation);
  else continueNavigation();
}

function action(text, primary, run) {
  return button(text, "button button-" + (primary ? "primary" : "secondary"), run);
}

/**
 * @param {{title: string, context?: string, content: HTMLElement, trigger?: Element | null,
 *   initialFocus?: HTMLElement | (() => HTMLElement | null), isDirty?: () => boolean,
 *   isBusy?: () => boolean, onClose?: () => void, size?: "full" | "compact"}} options
 */
export function openEditorDialog({title, context, content, trigger = rememberFocus(),
  initialFocus, isDirty, isBusy = () => false, onClose, size = "full"}) {
  if (active) throw Error(uiText("Редактор уже открыт."));
  const dialog = node("dialog", size === "compact" ? "editor-dialog editor-dialog--compact" : "editor-dialog");
  dialog.setAttribute("aria-labelledby", "editor-dialog-title");
  const head = node("header", "editor-dialog-head");
  const name = node("h2", "", title);
  name.id = "editor-dialog-title";
  name.tabIndex = -1;
  head.append(name);
  if (context) head.append(node("p", "", context));
  const scroll = node("div", "editor-dialog-scroll");
  scroll.append(content);
  dialog.append(head, scroll);
  document.body.append(dialog);
  const session = guardEditor({content, container:dialog, isDirty, isBusy, onClose() {
    dialog.close();
    dialog.remove();
    restoreFocus(trigger);
    onClose?.();
  }});
  dialog.addEventListener("keydown", event => {
    if (event.key === "Escape" && !event.defaultPrevented) {
      event.preventDefault();
      if (!event.repeat) session.requestClose();
    }
  });
  dialog.addEventListener("cancel", event => {
    if (event.target !== dialog) return;
    event.preventDefault();
    session.requestClose();
  });
  dialog.showModal();
  const focus = typeof initialFocus === "function" ? initialFocus() : initialFocus;
  const editor = focus?.closest?.(".markdown-editor")?.querySelector(".markdown-live");
  (editor || focus || name).focus({preventScroll:true});
  return session;
}

// Page editors and modal editors share the same navigation and unload protection.
export function guardEditor({content, container = content, isDirty = null, isBusy = () => false, onClose = null}) {
  if (active) throw Error(uiText("Редактор уже открыт."));
  let confirmation = null;
  const tracked = new Map();
  const fieldValue = field => ["checkbox", "radio"].includes(field.type) ? field.checked : field.value;
  const remember = field => { if (!tracked.has(field)) tracked.set(field, fieldValue(field)); };
  for (const field of content.querySelectorAll("input,select,textarea")) remember(field);
  // Some pickers load their options after the dialog opens.
  function onFocus(event) {
    if (event.target.matches("input,select,textarea")) remember(event.target);
  }
  content.addEventListener("focusin", onFocus);
  const dirty = isDirty || (() => [...tracked].some(([field, value]) => content.contains(field) && fieldValue(field) !== value));
  function beforeUnload(event) {
    if (isBusy() || dirty()) {
      event.preventDefault();
      event.returnValue = "";
    }
  }
  window.addEventListener("beforeunload", beforeUnload);

  function close() {
    if (active !== session) return;
    window.removeEventListener("beforeunload", beforeUnload);
    content.removeEventListener("focusin", onFocus);
    container.removeEventListener("keydown", saveShortcut);
    confirmation?.close();
    confirmation?.remove();
    active = null;
    onClose?.();
  }
  function requestClose(after) {
    if (isBusy() || confirmation || active !== session) return;
    if (!dirty()) { close(); after?.(); return; }
    const previousFocus = rememberFocus(container);
    confirmation = node("dialog", "editor-discard");
    confirmation.setAttribute("aria-labelledby", "editor-discard-title");
    const question = node("h3", "", uiText("Закрыть без сохранения?"));
    question.id = "editor-discard-title";
    const resume = () => {
      confirmation.close();
      confirmation.remove();
      confirmation = null;
      restoreFocus(previousFocus, {container});
    };
    const keep = action(uiText("Вернуться к правке"), true, resume);
    const actions = node("div", "work-tools");
    actions.append(keep, action(uiText("Закрыть без сохранения"), false, () => { close(); after?.(); }));
    confirmation.append(question, actions);
    container.append(confirmation);
    confirmation.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (!event.repeat) resume();
      }
    });
    confirmation.addEventListener("cancel", event => { event.preventDefault(); resume(); });
    confirmation.showModal();
    keep.focus();
  }
  function saveShortcut(event) {
    const saveKey = /^[a-z]$/i.test(event.key) ? event.key.toLowerCase() === "s" : event.code === "KeyS";
    if (!saveKey || !(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
    event.preventDefault();
    if (confirmation || isBusy() || event.repeat || event.isComposing) return;
    const submit = content.querySelector('button[type="submit"]');
    if (submit && !submit.disabled) submit.form.requestSubmit(submit);
  }
  container.addEventListener("keydown", saveShortcut);
  const session = {close, requestClose};
  active = session;
  return session;
}

/**
 * Open a form dialog with unified busy/inert guarding, focus restoration,
 * error banner with 409 Conflict reload action, and a standard "Отмена" button.
 * @param {{node?: typeof node, button?: typeof button, notice?: (msg: string) => HTMLElement, go?: (hash: string) => void}} ui
 * @param {{
 *   title: string,
 *   context?: string,
 *   trigger?: Element | null,
 *   size?: "full" | "compact",
 *   formClass?: string,
 *   submitLabel?: string | null,
 *   submitClass?: string,
 *   submitDisabled?: boolean,
 *   cancelLabel?: string,
 *   reloadLabel?: string,
 *   checkValidity?: boolean,
 *   onReload?: () => void,
 *   onError?: (errors: HTMLElement, error: any, ctx: {dialog: any, reloadLabel: string}) => void,
 *   build: (form: HTMLFormElement, ctx: {
 *     submit: HTMLButtonElement | null,
 *     cancel: HTMLButtonElement,
 *     actions: HTMLElement,
 *     errors: HTMLElement,
 *     runBusy: (fn: (state: any) => Promise<any>, opts?: {extraButtons?: HTMLButtonElement[], keepSubmitDisabled?: () => boolean, fallbackFocus?: () => HTMLElement | null}) => Promise<any>,
 *     getDialog: () => any
 *   }) => any
 * }} options
 */
export function openFormActionDialog(ui, {
  title,
  context = "",
  trigger = null,
  size = "compact",
  formClass = "gantt-form dialog-form",
  submitLabel = null,
  submitClass = "button button-primary",
  submitDisabled = false,
  cancelLabel = uiText("Отмена"),
  reloadLabel = uiText("Перечитать данные"),
  checkValidity = false,
  onReload = null,
  onError = null,
  build,
}) {
  if (editorDialogOpen()) return null;
  const makeNode = ui?.node || node;
  const makeButton = ui?.button || button;
  const form = makeNode("form", formClass);
  const errors = makeNode("div");
  errors.setAttribute("role", "alert");
  const actions = makeNode("div", "work-tools");
  let dialog = null;
  let busy = false;
  const cancel = makeButton(cancelLabel, "button button-secondary", () => dialog?.requestClose());
  let submit = null;
  if (submitLabel) {
    submit = makeNode("button", submitClass, submitLabel);
    submit.type = "submit";
    submit.disabled = Boolean(submitDisabled);
  }

  function renderError(error) {
    if (typeof onError === "function") {
      onError(errors, error, {dialog, reloadLabel});
      return;
    }
    renderConflictAction(errors, error, {
      reloadLabel,
      buttonClass: "text-link",
      onReload: onReload ? () => onReload(dialog) : () => dialog?.requestClose(() => ui?.go?.(location.hash)),
      noticeFn: ui?.notice,
      buttonFn: makeButton,
    });
  }

  async function runBusy(fn, {extraButtons = [], keepSubmitDisabled = () => false, fallbackFocus = null} = {}) {
    if (busy || form.inert) return;
    const previousFocus = rememberFocus(form);
    errors.replaceChildren();
    busy = form.inert = true;
    cancel.disabled = true;
    if (submit) submit.disabled = true;
    for (const btn of extraButtons) btn.disabled = true;
    try {
      return await fn({dialog, submit, cancel, errors});
    } catch (error) {
      renderError(error);
      errors.scrollIntoView?.({block: "nearest"});
    } finally {
      busy = form.inert = false;
      cancel.disabled = false;
      if (submit) submit.disabled = Boolean(keepSubmitDisabled());
      for (const btn of extraButtons) btn.disabled = false;
      if (form.isConnected) {
        restoreFocus(previousFocus, {
          container: form,
          fallback: fallbackFocus || (() => errors.querySelector("button") || submit || cancel),
        });
      }
    }
  }

  const built = build(form, {submit, cancel, actions, errors, runBusy, getDialog: () => dialog}) || {};
  if (built.mountActions !== false) {
    if (submit) actions.append(submit);
    if (Array.isArray(built.extraActions)) actions.append(...built.extraActions);
    actions.append(cancel);
  }
  if (built.mountFooter !== false) {
    form.append(errors, actions);
  }

  dialog = openEditorDialog({
    title,
    context,
    trigger,
    content: form,
    size,
    initialFocus: built.focus ?? submit ?? cancel,
    isDirty: built.isDirty,
    isBusy: built.isBusy || (() => busy),
  });

  if (typeof built.onSubmit === "function") {
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (busy || form.inert || submit?.disabled) return;
      if (checkValidity && !form.reportValidity()) return;
      await runBusy(async state => {
        const keepOpen = await built.onSubmit(state);
        if (keepOpen !== true) dialog.close();
      }, {keepSubmitDisabled: built.keepSubmitDisabled, fallbackFocus: built.fallbackFocus});
    });
  }
  return dialog;
}
