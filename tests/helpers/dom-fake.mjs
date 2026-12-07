export class ClassList {
  constructor(initial = "", onChange = null) {
    this.set = new Set();
    this._onChange = onChange;
    this._reset(initial, true);
  }

  _notify() {
    if (typeof this._onChange === "function") this._onChange(this.toString());
  }

  _reset(value = "", silent = false) {
    this.set.clear();
    for (const token of String(value || "").split(/\s+/).filter(Boolean)) {
      this.set.add(token);
    }
    if (!silent) this._notify();
  }

  add(...names) {
    for (const name of names) {
      for (const token of String(name || "").split(/\s+/).filter(Boolean)) {
        this.set.add(token);
      }
    }
    this._notify();
  }

  remove(...names) {
    for (const name of names) {
      for (const token of String(name || "").split(/\s+/).filter(Boolean)) {
        this.set.delete(token);
      }
    }
    this._notify();
  }

  toggle(name, force) {
    const next = force === undefined ? !this.set.has(name) : Boolean(force);
    if (next) this.set.add(name);
    else this.set.delete(name);
    this._notify();
    return next;
  }

  contains(name) {
    return this.set.has(name);
  }

  toString() {
    return [...this.set].join(" ");
  }
}

function toDatasetKey(attrName) {
  return attrName.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
}

function toDataAttr(dsKey) {
  return "data-" + String(dsKey).replace(/[A-Z]/g, ch => "-" + ch.toLowerCase());
}

function splitSelectorList(selector) {
  const parts = [];
  let current = "";
  let bracketDepth = 0;
  let quote = null;
  for (let i = 0; i < selector.length; i += 1) {
    const ch = selector[i];
    if (quote) {
      current += ch;
      if (ch === quote && selector[i - 1] !== "\\") quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      current += ch;
      continue;
    }
    if (ch === "[") bracketDepth += 1;
    else if (ch === "]" && bracketDepth > 0) bracketDepth -= 1;
    else if (ch === "," && bracketDepth === 0) {
      if (current.trim()) parts.push(current.trim());
      current = "";
      continue;
    }
    current += ch;
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

function parseCombinators(selector) {
  const tokens = [];
  let current = "";
  let bracketDepth = 0;
  let quote = null;
  for (let i = 0; i < selector.length; i += 1) {
    const ch = selector[i];
    if (quote) {
      current += ch;
      if (ch === quote && selector[i - 1] !== "\\") quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      current += ch;
      continue;
    }
    if (ch === "[") {
      bracketDepth += 1;
      current += ch;
      continue;
    }
    if (ch === "]" && bracketDepth > 0) {
      bracketDepth -= 1;
      current += ch;
      continue;
    }
    if (bracketDepth === 0 && (ch === ">" || /\s/.test(ch))) {
      if (current) {
        tokens.push(current);
        current = "";
      }
      if (ch === ">") {
        while (tokens[tokens.length - 1] === " ") tokens.pop();
        tokens.push(">");
      } else if (tokens.length && tokens[tokens.length - 1] !== " " && tokens[tokens.length - 1] !== ">") {
        tokens.push(" ");
      }
      continue;
    }
    current += ch;
  }
  if (current) tokens.push(current);
  while (tokens[0] === " ") tokens.shift();
  while (tokens[tokens.length - 1] === " ") tokens.pop();
  return tokens;
}

function matchesCompound(el, compound) {
  if (!(el instanceof FakeElement) || typeof compound !== "string") return false;
  let rest = compound.trim();
  if (!rest) return false;
  const tagMatch = rest.match(/^([a-zA-Z0-9_-]+)/);
  if (tagMatch) {
    if (el.tag !== tagMatch[1].toLowerCase()) return false;
    rest = rest.slice(tagMatch[0].length);
  }
  while (rest.length > 0) {
    if (rest.startsWith(".")) {
      const m = rest.match(/^\.([a-zA-Z0-9_-]+)/);
      if (!m || !el.classList.contains(m[1])) return false;
      rest = rest.slice(m[0].length);
    } else if (rest.startsWith("#")) {
      const m = rest.match(/^#([a-zA-Z0-9_-]+)/);
      if (!m || el.id !== m[1]) return false;
      rest = rest.slice(m[0].length);
    } else if (rest.startsWith("[")) {
      const end = rest.indexOf("]");
      if (end < 0) return false;
      const expr = rest.slice(1, end).trim();
      rest = rest.slice(end + 1);
      const eqIdx = expr.indexOf("=");
      if (eqIdx < 0) {
        if (!el.hasAttribute(expr)) return false;
      } else {
        let op = "=";
        let attr = expr.slice(0, eqIdx).trim();
        if (attr.endsWith("^")) {
          op = "^=";
          attr = attr.slice(0, -1).trim();
        }
        let val = expr.slice(eqIdx + 1).trim();
        if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
          val = val.slice(1, -1);
        }
        const actual = el.getAttribute(attr);
        if (actual === null) return false;
        if (op === "=" && actual !== val) return false;
        if (op === "^=" && !actual.startsWith(val)) return false;
      }
    } else if (rest.startsWith(":")) {
      const m = rest.match(/^:([a-zA-Z0-9_-]+)/);
      if (!m) return false;
      const pseudo = m[1];
      rest = rest.slice(m[0].length);
      if (pseudo === "popover-open") {
        if (!el.popoverOpen) return false;
      } else if (pseudo === "open" || pseudo === "modal") {
        if (!el.open) return false;
      } else {
        return false;
      }
    } else {
      return false;
    }
  }
  return true;
}

function matchesSelectorPart(el, selectorPart) {
  const tokens = parseCombinators(selectorPart);
  if (!tokens.length) return false;
  if (!matchesCompound(el, tokens[tokens.length - 1])) return false;
  let cur = el;
  let i = tokens.length - 2;
  while (i >= 0) {
    const combinator = tokens[i];
    if (i - 1 < 0) return false;
    if (combinator === ">") {
      const parentSel = tokens[i - 1];
      cur = cur.parentElement;
      if (!cur || !matchesCompound(cur, parentSel)) return false;
      i -= 2;
    } else if (combinator === " ") {
      const ancSel = tokens[i - 1];
      let anc = cur.parentElement;
      while (anc && !matchesCompound(anc, ancSel)) anc = anc.parentElement;
      if (!anc) return false;
      cur = anc;
      i -= 2;
    } else {
      return false;
    }
  }
  return true;
}

export class FakeElement {
  constructor(tag, className = "", textContent, options = {}) {
    this.tag = String(tag).toLowerCase();
    this.children = [];
    this.attributes = {};
    this.classList = new ClassList(className, value => {
      this.attributes.class = value;
    });
    if (this.classList.set.size > 0) {
      this.attributes.class = this.classList.toString();
    }
    this.dataset = new Proxy({}, {
      set: (target, prop, value) => {
        const str = String(value);
        target[prop] = str;
        if (typeof prop === "string") {
          this.attributes[toDataAttr(prop)] = str;
        }
        return true;
      },
      deleteProperty: (target, prop) => {
        delete target[prop];
        if (typeof prop === "string") {
          delete this.attributes[toDataAttr(prop)];
        }
        return true;
      },
    });
    this.style = Object.defineProperty({}, "setProperty", {
      value(k, v) {
        this[k] = String(v);
      },
      enumerable: false,
      configurable: true,
      writable: true,
    });
    this.listeners = new Map();
    this.parentNode = null;
    this.parentElement = null;
    this.ownerDocument = options.ownerDocument ?? null;
    this.isConnected = options.connected ?? true;
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.open = false;
    this.value = "";
    this.colSpan = 1;
    this.popoverOpen = false;
    this.scrollTop = 0;
    this.scrollLeft = 0;
    this.offsetWidth = 100;
    this.clientWidth = 800;
    this.scrollWidth = 800;
    this.tabIndex = 0;
    if (textContent !== undefined && textContent !== null && textContent !== "") {
      this.textContent = String(textContent);
    }
  }

  get tagName() {
    return this.tag.toUpperCase();
  }

  get className() {
    return this.classList.toString();
  }

  set className(value) {
    this.classList._reset(value);
  }

  get attrs() {
    return this.attributes;
  }

  get selectedIndex() {
    return 0;
  }

  get textContent() {
    return this.children.map(c => (typeof c === "string" ? c : c.textContent)).join("");
  }

  set textContent(value) {
    this.children = value === undefined || value === null || value === "" ? [] : [String(value)];
  }

  get childNodes() {
    return this.children.map(c => (typeof c === "string" ? {nodeType: 3, textContent: c} : c));
  }

  get childElementCount() {
    return this.children.filter(c => c instanceof FakeElement).length;
  }

  get firstElementChild() {
    return this.children.find(c => c instanceof FakeElement) || null;
  }

  get lastElementChild() {
    return this.children.filter(c => c instanceof FakeElement).at(-1) || null;
  }

  get nextElementSibling() {
    if (!this.parentElement) return null;
    const elems = this.parentElement.children.filter(c => c instanceof FakeElement);
    return elems[elems.indexOf(this) + 1] || null;
  }

  setAttribute(key, value) {
    const str = String(value);
    if (key.startsWith("data-")) {
      this.dataset[toDatasetKey(key)] = str;
      this.attributes[key] = str;
      return;
    }
    this.attributes[key] = str;
    if (key === "class") this.classList._reset(str, true);
    else if (key === "id") this.id = str;
    else if (key === "open") this.open = true;
  }

  removeAttribute(key) {
    delete this.attributes[key];
    if (key === "class") this.classList._reset("", true);
    else if (key === "open") this.open = false;
    else if (key === "id") delete this.id;
    else if (key.startsWith("data-")) delete this.dataset[toDatasetKey(key)];
  }

  getAttribute(key) {
    if (key === "id") return this.id !== undefined ? String(this.id) : null;
    if (key === "open") return this.open ? (this.attributes.open ?? "") : null;
    if (key === "class") {
      if ("class" in this.attributes) return this.attributes.class;
      const cls = this.className;
      return cls ? cls : null;
    }
    if (key.startsWith("data-")) {
      const dsKey = toDatasetKey(key);
      if (dsKey in this.dataset) return String(this.dataset[dsKey]);
    }
    if (key in this.attributes) return this.attributes[key];
    return null;
  }

  hasAttribute(key) {
    return this.getAttribute(key) !== null;
  }

  append(...items) {
    for (const item of items) {
      if (item === undefined || item === null || item === "") continue;
      if (item instanceof FakeElement) {
        item.remove();
        item.parentNode = this;
        item.parentElement = this;
        item._setConnected(this.isConnected);
        if (!item.ownerDocument && this.ownerDocument) item.ownerDocument = this.ownerDocument;
      }
      this.children.push(item);
    }
  }

  prepend(...items) {
    for (const item of [...items].reverse()) {
      if (item === undefined || item === null || item === "") continue;
      if (item instanceof FakeElement) {
        item.remove();
        item.parentNode = this;
        item.parentElement = this;
        item._setConnected(this.isConnected);
        if (!item.ownerDocument && this.ownerDocument) item.ownerDocument = this.ownerDocument;
      }
      this.children.unshift(item);
    }
  }

  after(...items) {
    if (!this.parentElement) return;
    const idx = this.parentElement.children.indexOf(this);
    const added = [];
    for (const item of items) {
      if (item === undefined || item === null || item === "") continue;
      if (item instanceof FakeElement) {
        item.remove();
        item.parentNode = this.parentElement;
        item.parentElement = this.parentElement;
        item._setConnected(this.parentElement.isConnected);
        if (!item.ownerDocument && this.parentElement.ownerDocument) {
          item.ownerDocument = this.parentElement.ownerDocument;
        }
      }
      added.push(item);
    }
    this.parentElement.children.splice(idx + 1, 0, ...added);
  }

  remove() {
    if (this.parentElement) {
      const idx = this.parentElement.children.indexOf(this);
      if (idx >= 0) this.parentElement.children.splice(idx, 1);
    }
    this.parentNode = null;
    this.parentElement = null;
    this._setConnected(false);
  }

  replaceChildren(...items) {
    for (const child of [...this.children]) {
      if (child instanceof FakeElement) {
        child.parentNode = null;
        child.parentElement = null;
        child._setConnected(false);
      }
    }
    this.children = [];
    this.append(...items);
  }

  _setConnected(connected) {
    this.isConnected = Boolean(connected);
    for (const child of this.children) {
      if (child instanceof FakeElement) child._setConnected(this.isConnected);
    }
  }

  addEventListener(type, fn, options) {
    if (options?.signal?.aborted || typeof fn !== "function") return;
    if (!this.listeners.has(type)) this.listeners.set(type, new Map());
    this.listeners.get(type).set(fn, Boolean(options?.once));
    options?.signal?.addEventListener("abort", () => this.listeners.get(type)?.delete(fn), {once: true});
  }

  removeEventListener(type, fn) {
    this.listeners.get(type)?.delete(fn);
  }

  hasEventListener(type) {
    return (this.listeners.get(type)?.size || 0) > 0;
  }

  dispatchEvent(event) {
    event.target ??= this;
    event.defaultPrevented ??= false;
    event.cancelBubble ??= false;
    if (typeof event.preventDefault !== "function") {
      event.preventDefault = function () {
        this.defaultPrevented = true;
      };
    }
    let stopped = Boolean(event.cancelBubble);
    let immediateStopped = false;
    const origStop = typeof event.stopPropagation === "function" ? event.stopPropagation : null;
    event.stopPropagation = function () {
      this.cancelBubble = true;
      stopped = true;
      origStop?.call(this);
    };
    const origStopImmediate = typeof event.stopImmediatePropagation === "function"
      ? event.stopImmediatePropagation
      : null;
    event.stopImmediatePropagation = function () {
      this.cancelBubble = true;
      stopped = true;
      immediateStopped = true;
      origStopImmediate?.call(this);
    };
    let cur = this;
    while (cur) {
      event.currentTarget = cur;
      const entries = [...(cur.listeners.get(event.type) || [])];
      for (const [fn, once] of entries) {
        if (once) cur.listeners.get(event.type)?.delete(fn);
        fn(event);
        if (immediateStopped) break;
      }
      if (stopped || immediateStopped || event.cancelBubble) break;
      cur = cur.parentElement;
    }
    return !event.defaultPrevented;
  }

  dispatch(type, event = {}) {
    const ev = {
      type,
      defaultPrevented: false,
      cancelBubble: false,
      preventDefault() {
        this.defaultPrevented = true;
      },
      target: this,
      currentTarget: this,
      ...event,
    };
    this.dispatchEvent(ev);
    return ev;
  }

  async trigger(type, event = {}) {
    let stopped = Boolean(event.cancelBubble);
    let immediateStopped = false;
    const origStop = typeof event.stopPropagation === "function" ? event.stopPropagation : null;
    const origStopImmediate = typeof event.stopImmediatePropagation === "function"
      ? event.stopImmediatePropagation
      : null;
    const ev = {
      type,
      defaultPrevented: false,
      cancelBubble: stopped,
      preventDefault() {
        this.defaultPrevented = true;
      },
      target: this,
      currentTarget: this,
      ...event,
      stopPropagation() {
        this.cancelBubble = true;
        stopped = true;
        origStop?.call(this);
      },
      stopImmediatePropagation() {
        this.cancelBubble = true;
        stopped = true;
        immediateStopped = true;
        origStopImmediate?.call(this);
      },
    };
    let cur = this;
    while (cur) {
      ev.currentTarget = cur;
      const entries = [...(cur.listeners.get(type) || [])];
      for (const [fn, once] of entries) {
        if (once) cur.listeners.get(type)?.delete(fn);
        await fn(ev);
        if (immediateStopped) break;
      }
      if (stopped || immediateStopped || ev.cancelBubble) break;
      cur = cur.parentElement;
    }
    return ev;
  }

  click() {
    return this.dispatch("click", {detail: 1});
  }

  focus() {
    this._focused = true;
    this.focused = true;
    if (this.ownerDocument) this.ownerDocument.activeElement = this;
  }

  select() {}

  setSelectionRange() {}

  scrollIntoView() {}

  scrollTo() {}

  getBoundingClientRect() {
    return {left: 0, top: 0, right: 100, bottom: 30, width: 100, height: 30};
  }

  showModal() {
    this.open = true;
    this.setAttribute("open", "");
  }

  close() {
    this.open = false;
    this.removeAttribute("open");
  }

  showPopover() {
    this.popoverOpen = true;
  }

  hidePopover() {
    this.popoverOpen = false;
  }

  matches(sel) {
    return splitSelectorList(sel).some(part => matchesSelectorPart(this, part));
  }

  closest(sel) {
    let cur = this;
    while (cur) {
      if (cur.matches(sel)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }

  contains(other) {
    for (const el of this.walk()) {
      if (el === other) return true;
    }
    return false;
  }

  *walk() {
    yield this;
    for (const child of this.children) {
      if (child instanceof FakeElement) yield* child.walk();
    }
  }

  all(tag) {
    if (tag === undefined) return [...this.walk()];
    const upper = String(tag).toUpperCase();
    return [...this.walk()].filter(el => el !== this && el.tagName === upper);
  }

  elements(tag) {
    const upper = String(tag).toUpperCase();
    return this.children.filter(child => child instanceof FakeElement && child.tagName === upper);
  }

  findAll(pred) {
    return [...this.walk()].filter(pred);
  }

  textAll() {
    return this.children
      .map(c => (typeof c === "string" ? c : c.textAll()))
      .filter(Boolean)
      .join(" ")
      .trim();
  }

  querySelectorAll(sel) {
    const out = [];
    for (const el of this.walk()) {
      if (el !== this && el.matches(sel)) out.push(el);
    }
    return out;
  }

  querySelector(sel) {
    for (const el of this.walk()) {
      if (el !== this && el.matches(sel)) return el;
    }
    return null;
  }

  createTHead() {
    const thead = new FakeElement("thead", "", undefined, {ownerDocument: this.ownerDocument, connected: this.isConnected});
    this.append(thead);
    return thead;
  }

  createTBody() {
    const tbody = new FakeElement("tbody", "", undefined, {ownerDocument: this.ownerDocument, connected: this.isConnected});
    this.append(tbody);
    return tbody;
  }

  insertRow() {
    const tr = new FakeElement("tr", "", undefined, {ownerDocument: this.ownerDocument, connected: this.isConnected});
    this.append(tr);
    return tr;
  }

  insertCell() {
    const td = new FakeElement("td", "", undefined, {ownerDocument: this.ownerDocument, connected: this.isConnected});
    this.append(td);
    return td;
  }
}

export function makeElement(tag, className = "", textContent, options = {}) {
  return new FakeElement(tag, className, textContent, options);
}

export function createDocument({lang = "ru", connected = true, execCommand = () => false, querySelector} = {}) {
  const docListeners = new Map();
  const doc = {
    documentElement: null,
    head: null,
    body: null,
    activeElement: null,
    hidden: false,
    _defaultConnected: connected,
    createElement(tag) {
      return new FakeElement(tag, "", undefined, {ownerDocument: doc, connected});
    },
    createElementNS(_ns, tag) {
      return new FakeElement(tag, "", undefined, {ownerDocument: doc, connected});
    },
    querySelector(sel) {
      if (querySelector) return querySelector(sel);
      return doc.head.querySelector(sel) || doc.body.querySelector(sel);
    },
    querySelectorAll(sel) {
      return [...doc.head.querySelectorAll(sel), ...doc.body.querySelectorAll(sel)];
    },
    getElementById(id) {
      return doc.querySelector(`[id="${id}"]`);
    },
    execCommand,
    addEventListener(type, fn, options) {
      if (options?.signal?.aborted || typeof fn !== "function") return;
      if (!docListeners.has(type)) docListeners.set(type, new Map());
      docListeners.get(type).set(fn, Boolean(options?.once));
      options?.signal?.addEventListener("abort", () => docListeners.get(type)?.delete(fn), {once: true});
    },
    removeEventListener(type, fn) {
      docListeners.get(type)?.delete(fn);
    },
    dispatchEvent(event) {
      event.target ??= doc;
      event.currentTarget = doc;
      event.defaultPrevented ??= false;
      event.cancelBubble ??= false;
      if (typeof event.preventDefault !== "function") {
        event.preventDefault = function () {
          this.defaultPrevented = true;
        };
      }
      let immediateStopped = false;
      const origStop = typeof event.stopPropagation === "function" ? event.stopPropagation : null;
      event.stopPropagation = function () {
        this.cancelBubble = true;
        origStop?.call(this);
      };
      const origStopImmediate = typeof event.stopImmediatePropagation === "function"
        ? event.stopImmediatePropagation
        : null;
      event.stopImmediatePropagation = function () {
        this.cancelBubble = true;
        immediateStopped = true;
        origStopImmediate?.call(this);
      };
      for (const [fn, once] of [...(docListeners.get(event.type) || [])]) {
        if (once) docListeners.get(event.type)?.delete(fn);
        fn(event);
        if (immediateStopped) break;
      }
      return !event.defaultPrevented;
    },
    dispatch(type, event = {}) {
      const ev = {
        type,
        defaultPrevented: false,
        cancelBubble: false,
        preventDefault() {
          this.defaultPrevented = true;
        },
        ...event,
      };
      doc.dispatchEvent(ev);
      return ev;
    },
  };
  const root = new FakeElement("html", "", undefined, {ownerDocument: doc, connected: true});
  root.lang = lang;
  root.clientWidth = 1280;
  doc.documentElement = root;
  doc.head = new FakeElement("head", "", undefined, {ownerDocument: doc, connected: true});
  doc.body = new FakeElement("body", "", undefined, {ownerDocument: doc, connected: true});
  root.append(doc.head, doc.body);
  return doc;
}

export function makeUI(doc = null, overrides = {}) {
  const connected = overrides.connected ?? doc?._defaultConnected ?? true;
  const node = (tag, cls = "", text) => makeElement(tag, cls, text, {ownerDocument: doc, connected});
  const button = (text, cls = "", action) => {
    const b = node("button", cls, text);
    b.type = "button";
    if (action) b.addEventListener("click", action);
    return b;
  };
  const link = (text, href, cls = "") => {
    const a = node("a", cls, text);
    a.href = href;
    return a;
  };
  const option = (value, text) => {
    const o = node("option", "", text);
    o.value = value;
    return o;
  };
  const labelled = (caption, control) => {
    const label = node("label", "", caption);
    label.append(control);
    return label;
  };
  const notice = text => node("p", "field-error", text);
  const counted = (n, forms) => {
    const mod100 = n % 100;
    const mod10 = n % 10;
    const form = mod10 === 1 && mod100 !== 11
      ? forms[0]
      : (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14) ? forms[1] : forms[2]);
    return `${n} ${form}`;
  };
  const pageHead = (eyebrow, title, ...rest) => {
    const header = node("header", "work-head");
    header.append(node("p", "work-vault", eyebrow), node("h1", "work-title", title), ...rest);
    return header;
  };
  const ui = {node, button, link, option, labelled, notice, counted, pageHead, ...overrides};
  delete ui.connected;
  return ui;
}

export function createMemoryStorage() {
  const map = new Map();
  return {
    map,
    getItem: key => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => map.set(key, String(value)),
    removeItem: key => map.delete(key),
    clear: () => map.clear(),
  };
}

export function installDOM({
  initialHref = "http://127.0.0.1:8765/",
  lang = "ru",
  connected = true,
  clipboard,
  storage,
  matchMedia = () => ({matches: false}),
  trackTimers = false,
} = {}) {
  const globalKeys = [
    "document",
    "window",
    "location",
    "history",
    "navigator",
    "ResizeObserver",
    "MutationObserver",
    "localStorage",
    "setTimeout",
  ];
  const saved = new Map();
  for (const key of globalKeys) {
    saved.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
  }

  const doc = createDocument({lang, connected});
  let currentURL = new URL(initialHref);
  const replaced = [];
  const windowListeners = new Map();
  const observers = [];
  const timers = new Set();

  const win = {
    innerWidth: 1280,
    innerHeight: 800,
    matchMedia,
    addEventListener(type, fn, options) {
      if (options?.signal?.aborted || typeof fn !== "function") return;
      if (!windowListeners.has(type)) windowListeners.set(type, new Map());
      windowListeners.get(type).set(fn, Boolean(options?.once));
      options?.signal?.addEventListener("abort", () => windowListeners.get(type)?.delete(fn), {once: true});
    },
    removeEventListener(type, fn) {
      windowListeners.get(type)?.delete(fn);
    },
    dispatchEvent(event) {
      for (const [fn, once] of [...(windowListeners.get(event.type) || [])]) {
        if (once) windowListeners.get(event.type)?.delete(fn);
        fn(event);
      }
    },
  };

  const loc = {
    get href() { return currentURL.href; },
    get hash() { return currentURL.hash; },
    set hash(v) { currentURL.hash = v; },
    get origin() { return currentURL.origin; },
    get pathname() { return currentURL.pathname; },
    get search() { return currentURL.search; },
  };

  const hist = {
    state: null,
    replaceState(state, _title, url) {
      this.state = state;
      if (url !== undefined) {
        currentURL = new URL(url, currentURL);
        replaced.push(currentURL.hash);
      }
    },
  };

  const originalSetTimeout = globalThis.setTimeout;
  if (trackTimers) {
    globalThis.setTimeout = (fn, ms, ...args) => {
      const id = originalSetTimeout(fn, ms, ...args);
      timers.add(id);
      id.unref?.();
      return id;
    };
  }

  globalThis.document = doc;
  globalThis.window = win;
  globalThis.location = loc;
  globalThis.history = hist;
  if (clipboard !== undefined) {
    Object.defineProperty(globalThis, "navigator", {value: {clipboard}, configurable: true});
  }
  if (storage !== undefined) {
    Object.defineProperty(globalThis, "localStorage", {value: storage, configurable: true});
  }
  globalThis.ResizeObserver = class {
    observe() {}
    disconnect() {}
  };
  globalThis.MutationObserver = class {
    constructor(cb) {
      this.cb = cb;
      this.target = null;
      observers.push(this);
    }
    observe(target) {
      this.target = target;
    }
    disconnect() {
      this.target = null;
    }
  };

  const cleanup = () => {
    for (const id of timers) clearTimeout(id);
    timers.clear();
    for (const [key, desc] of saved.entries()) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  };

  return {
    doc,
    win,
    loc,
    hist,
    replaced,
    observers,
    timers,
    getHash: () => currentURL.hash,
    flushMutations: () => {
      for (const o of [...observers]) if (o.target) o.cb();
    },
    cleanup,
  };
}
