import {uiText} from "./i18n.js";

let stack = null;

function ensureStack(doc = globalThis.document) {
  if (!doc?.body || !doc?.createElement) return null;
  if (stack?.isConnected && stack.ownerDocument === doc) return stack;
  stack = doc.createElement("div");
  stack.className = "toast-stack";
  stack.setAttribute("aria-live", "polite");
  stack.setAttribute("aria-atomic", "false");
  doc.body.append(stack);
  return stack;
}

export function showToast(message, {kind = "info", duration = 3400, doc = globalThis.document} = {}) {
  const text = String(message || "").trim();
  if (!text) return null;
  const host = ensureStack(doc);
  if (!host) return null;
  const toast = doc.createElement("div");
  toast.className = "toast-item is-" + kind;
  toast.setAttribute("role", kind === "error" ? "alert" : "status");
  const body = doc.createElement("span");
  body.className = "toast-text";
  body.textContent = text;
  const close = doc.createElement("button");
  close.type = "button";
  close.className = "toast-close";
  close.textContent = "×";
  close.setAttribute("aria-label", uiText("Скрыть уведомление"));
  let timer = null;
  function dismiss() {
    if (timer !== null) { clearTimeout(timer); timer = null; }
    toast.classList?.add?.("is-leaving");
    toast.remove?.();
  }
  close.addEventListener("click", dismiss);
  toast.append(body, close);
  while (host.childElementCount >= 3) host.firstElementChild?.remove?.();
  host.append(toast);
  if (duration > 0 && typeof setTimeout === "function") {
    timer = setTimeout(dismiss, duration);
  }
  return {element: toast, dismiss};
}
