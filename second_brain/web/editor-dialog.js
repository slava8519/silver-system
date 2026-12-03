import {uiText} from "./workspace-language.js";
let active = null;

export function editorDialogOpen() {
  return active !== null;
}

// The router calls this on Back/Forward as well as on a hash link.
export function leaveEditor(continueNavigation) {
  if (active) active.requestClose(continueNavigation);
  else continueNavigation();
}

function element(tag, className, text) {
  const el = document.createElement(tag);
  el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

function action(text, primary, run) {
  const button = element("button", "button button-" + (primary ? "primary" : "secondary"), text);
  button.type = "button";
  button.addEventListener("click", run);
  return button;
}

export function openEditorDialog({title, context, content, trigger = document.activeElement,
  initialFocus, isDirty, isBusy = () => false, onClose}) {
  if (active) throw Error(uiText("Редактор уже открыт."));
  const dialog = element("dialog", "editor-dialog");
  dialog.setAttribute("aria-labelledby", "editor-dialog-title");
  const head = element("header", "editor-dialog-head");
  const name = element("h2", "", title);
  name.id = "editor-dialog-title";
  name.tabIndex = -1;
  head.append(name);
  if (context) head.append(element("p", "", context));
  const scroll = element("div", "editor-dialog-scroll");
  scroll.append(content);
  dialog.append(head, scroll);
  document.body.append(dialog);
  const session = guardEditor({content, container:dialog, isDirty, isBusy, onClose() {
    dialog.close();
    dialog.remove();
    if (trigger?.isConnected) trigger.focus({preventScroll:true});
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
  (focus || name).focus({preventScroll:true});
  return session;
}

// Page editors and modal editors share the same navigation and unload protection.
export function guardEditor({content, container = content, isDirty, isBusy, onClose}) {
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
    const previousFocus = document.activeElement;
    confirmation = element("dialog", "editor-discard");
    confirmation.setAttribute("aria-labelledby", "editor-discard-title");
    const question = element("h3", "", uiText("Закрыть без сохранения?"));
    question.id = "editor-discard-title";
    const resume = () => {
      confirmation.close();
      confirmation.remove();
      confirmation = null;
      if (previousFocus?.isConnected) previousFocus.focus({preventScroll:true});
    };
    const keep = action(uiText("Вернуться к правке"), true, resume);
    const actions = element("div", "work-tools");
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
