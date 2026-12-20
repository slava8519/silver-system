import {english} from "./i18n.js";

/**
 * @typedef {Object} ElementOptions
 * @property {string} [className]
 * @property {string | number} [text]
 * @property {Record<string, string | number | boolean | undefined>} [dataset]
 * @property {Record<string, string | number | boolean | null | undefined>} [attrs]
 */

/**
 * Create a DOM element with attributes/options and children.
 * @param {string} tag
 * @param {ElementOptions & Record<string, any> | null} [options]
 * @param {...(Node | string | number | null | undefined | false)} children
 * @returns {any}
 */
export function el(tag, options = null, ...children) {
  const element = document.createElement(tag);
  if (options) {
    for (const [key, value] of Object.entries(options)) {
      if (value === undefined) continue;
      if (key === "className") {
        if (value) element.className = String(value);
      } else if (key === "text") {
        element.textContent = value;
      } else if (key === "dataset" && value && typeof value === "object") {
        for (const [dataKey, dataVal] of Object.entries(value)) {
          if (dataVal !== undefined) element.dataset[dataKey] = String(dataVal);
        }
      } else if (key === "attrs" && value && typeof value === "object") {
        for (const [attrKey, attrVal] of Object.entries(value)) {
          if (attrVal !== undefined && attrVal !== null) element.setAttribute(attrKey, String(attrVal));
        }
      } else if (key.startsWith("aria-") || key === "role" || key === "for") {
        if (value !== null) element.setAttribute(key, String(value));
      } else if (key.startsWith("on") && typeof value === "function") {
        element.addEventListener(key.slice(2).toLowerCase(), value);
      } else {
        element[key] = value;
      }
    }
  }
  const flat = [];
  for (const child of children.flat(Infinity)) {
    if (child == null || child === false) continue;
    flat.push(typeof child === "number" ? String(child) : child);
  }
  if (flat.length) element.append(...flat);
  return element;
}

/**
 * @param {string} tag
 * @param {string} [className]
 * @param {string | number} [text]
 * @returns {any}
 */
export function node(tag, className = "", text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text != null) element.textContent = String(text);
  return element;
}

/**
 * @param {string} text
 * @param {string} href
 * @param {string} [className]
 * @returns {HTMLAnchorElement}
 */
export function link(text, href, className = "") {
  const a = node("a", className, text);
  if (typeof href === "string" && !/[\\\u0000-\u001f\u007f]/.test(href) &&
      /^(?:$|[#?]|\/(?!\/)|https?:\/\/|obsidian:\/\/open\?)/i.test(href)) a.href = href;
  return a;
}

/**
 * @param {string} text
 * @param {string} [className]
 * @param {(event: Event) => any} [action]
 * @returns {HTMLButtonElement}
 */
export function button(text, className = "", action) {
  const control = node("button", className, text);
  control.type = "button";
  if (action) control.addEventListener("click", action);
  return control;
}

/**
 * @param {string} value
 * @param {string} text
 * @returns {HTMLOptionElement}
 */
export function option(value, text) {
  const o = node("option", "", text);
  o.value = value;
  return o;
}

/**
 * @param {string} title
 * @param {string} [className]
 * @returns {HTMLElement}
 */
export function section(title, className = "work-panel") {
  const box = node("section", className);
  box.append(node("h2", "work-heading", title));
  return box;
}

/**
 * @param {string} caption
 * @param {Node} input
 * @param {string} [className]
 * @returns {HTMLLabelElement}
 */
export function labelled(caption, input, className = "work-field") {
  const label = node("label", className);
  label.append(node("span", "", caption), input);
  return label;
}

/**
 * @param {string} text
 * @returns {HTMLParagraphElement}
 */
export function notice(text) {
  const p = node("p", "field-error", text);
  p.setAttribute("role", "alert");
  return p;
}

/**
 * @param {string} caption
 * @param {string} title
 * @param {...Node} actions
 * @returns {HTMLElement}
 */
export function pageHead(caption, title, ...actions) {
  const header = node("header", "work-head");
  const copy = node("div");
  copy.append(node("p", "work-vault", caption), node("h1", "work-title", title));
  const toolbar = node("div", "work-tools");
  toolbar.append(...actions);
  header.append(copy, toolbar);
  return header;
}

/**
 * @param {number} number
 * @param {[string, string, string]} forms
 * @returns {string}
 */
export function counted(number, forms) {
  if (english) return number + " " + forms[number === 1 ? 0 : 2];
  const n = number % 100;
  const form = n >= 11 && n <= 19 ? 2 : n % 10 === 1 ? 0 : n % 10 >= 2 && n % 10 <= 4 ? 1 : 2;
  return number + " " + forms[form];
}

/**
 * @param {string} id
 * @param {Record<string, string> | URLSearchParams} [params]
 * @returns {string}
 */
export function recordURL(id, params) {
  return "#record/" + encodeURIComponent(id) + (params ? "?" + new URLSearchParams(params) : "");
}

/**
 * @param {string[]} paths
 * @param {number} [size]
 * @param {string} [className]
 * @returns {SVGSVGElement}
 */
export function svgIcon(paths, size = 15, className = "gantt-icon") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", className);
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.5");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  for (const d of paths) {
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

/**
 * Capture the currently focused element before disabling controls or making a container inert.
 * @param {Element | null} [container]
 * @returns {Element | null}
 */
export function rememberFocus(container = null) {
  const doc = container?.ownerDocument || globalThis.document;
  const active = doc?.activeElement || null;
  if (!active || active === doc?.body || active === doc?.documentElement) return null;
  if (container && typeof container.contains === "function" && !container.contains(active)) return null;
  return active;
}

function canFocus(element) {
  if (!element?.isConnected || typeof element.focus !== "function" || element.disabled) return false;
  let cur = element;
  while (cur) {
    if (cur.inert || cur.hidden || cur.hasAttribute?.("inert") || cur.hasAttribute?.("hidden")) return false;
    cur = cur.parentElement;
  }
  return true;
}

function firstFocusable(container) {
  if (!container?.isConnected || typeof container.querySelectorAll !== "function") return null;
  for (const candidate of container.querySelectorAll("a[href],button,input,select,textarea,summary,[tabindex]")) {
    if (candidate.tagName === "INPUT" && candidate.type === "hidden") continue;
    if (candidate.tabIndex < 0 || candidate.getAttribute?.("tabindex") === "-1") continue;
    if (canFocus(candidate)) return candidate;
  }
  if (canFocus(container) && (container.tabIndex >= 0 || container.getAttribute?.("tabindex") != null)) {
    return container;
  }
  return null;
}

/**
 * @typedef {{
 *   fallback?: Element | (() => Element | null | undefined) | null,
 *   container?: Element | null,
 *   preventScroll?: boolean,
 *   afterFrame?: boolean
 * }} RestoreFocusOptions
 */

/**
 * Restore focus to `target` if connected and focusable, else `fallback` or first focusable in `container`.
 * @param {Element | null | undefined} target
 * @param {RestoreFocusOptions | Element | null} [options]
 * @returns {Element | null}
 */
export function restoreFocus(target, options = {}) {
  /** @type {RestoreFocusOptions} */
  const opts = options && typeof options === "object" && !("tagName" in options)
    ? options
    : {fallback: /** @type {Element | null | undefined} */ (options)};
  const {fallback = null, container = null, preventScroll = true, afterFrame = false} = opts;
  const apply = () => {
    const fb = typeof fallback === "function" ? fallback() : fallback;
    const resolved = canFocus(target) ? target
      : canFocus(fb) ? fb
      : firstFocusable(container);
    if (!resolved) return null;
    resolved.focus({preventScroll});
    return resolved;
  };
  if (afterFrame && typeof globalThis.requestAnimationFrame === "function") {
    globalThis.requestAnimationFrame(apply);
    return null;
  }
  return apply();
}

/**
 * Safely check whether a popover element currently matches `:popover-open`.
 * @param {Element | null | undefined} element
 * @returns {boolean}
 */
export function isPopoverOpen(element) {
  try {
    return Boolean(element?.matches?.(":popover-open"));
  } catch {
    return false;
  }
}
