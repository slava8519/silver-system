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

function defineEventProp(event, key, val) {
  Object.defineProperty(event, key, {
    value: val,
    configurable: true,
    writable: true,
    enumerable: true,
  });
}

function splitSelectorList(selector) {
  const parts = [];
  let current = "";
  let bracketDepth = 0;
  let parenDepth = 0;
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
    else if (ch === "(" && bracketDepth === 0) parenDepth += 1;
    else if (ch === ")" && bracketDepth === 0 && parenDepth > 0) parenDepth -= 1;
    else if (ch === "," && bracketDepth === 0 && parenDepth === 0) {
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
  let parenDepth = 0;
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
    if (ch === "(" && bracketDepth === 0) {
      parenDepth += 1;
      current += ch;
      continue;
    }
    if (ch === ")" && bracketDepth === 0 && parenDepth > 0) {
      parenDepth -= 1;
      current += ch;
      continue;
    }
    if (bracketDepth === 0 && parenDepth === 0 && (ch === ">" || /\s/.test(ch))) {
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
  if (rest.startsWith("*")) {
    rest = rest.slice(1);
  } else {
    const tagMatch = rest.match(/^([a-zA-Z0-9_-]+)/);
    if (tagMatch) {
      if (el.tag !== tagMatch[1].toLowerCase()) return false;
      rest = rest.slice(tagMatch[0].length);
    }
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
      if (rest.startsWith("(")) {
        let depth = 0;
        let bDepth = 0;
        let q = null;
        let end = -1;
        for (let i = 0; i < rest.length; i += 1) {
          const c = rest[i];
          if (q) {
            if (c === q && rest[i - 1] !== "\\") q = null;
            continue;
          }
          if (c === '"' || c === "'") { q = c; continue; }
          if (c === "[") bDepth += 1;
          else if (c === "]" && bDepth > 0) bDepth -= 1;
          else if (c === "(" && bDepth === 0) depth += 1;
          else if (c === ")" && bDepth === 0) {
            depth -= 1;
            if (depth === 0) { end = i; break; }
          }
        }
        if (end < 0) return false;
        const inner = rest.slice(1, end);
        rest = rest.slice(end + 1);
        const items = splitSelectorList(inner);
        if (pseudo === "is") {
          if (!items.some(part => matchesSelectorPart(el, part))) return false;
        } else if (pseudo === "not") {
          if (items.some(part => matchesSelectorPart(el, part))) return false;
        } else {
          return false;
        }
      } else if (pseudo === "popover-open") {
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
    this.colSpan = 1;
    this.popoverOpen = false;
    this.scrollTop = 0;
    this.scrollLeft = 0;
    this.offsetWidth = 100;
    this.clientWidth = 800;
    this.scrollWidth = 800;
    this.tabIndex = 0;
    this.selectionStart = 0;
    this.selectionEnd = 0;
    this.files = [];
    this.namespaceURI = options.namespaceURI ?? null;
    if (this.tag === "select") {
      this._value = null;
      Object.defineProperty(this, "options", {get: () => this.all("option")});
      Object.defineProperty(this, "value", {
        configurable: true,
        enumerable: true,
        get: () => {
          const options = this.all("option");
          if (this._value !== null) {
            return options.some(o => String(o.value) === this._value) ? this._value : "";
          }
          const first = options.find(o => !o.disabled) || options[0];
          return first ? String(first.value) : "";
        },
        set: val => {
          this._value = val === undefined || val === null ? "" : String(val);
        },
      });
    } else if (this.tag === "input" || this.tag === "textarea") {
      this._rawValue = "";
      Object.defineProperty(this, "value", {
        configurable: true,
        enumerable: true,
        get: () => this._rawValue,
        set: val => {
          this._rawValue = val === undefined || val === null ? "" : String(val);
        },
      });
    } else {
      this.value = "";
    }
    if (this.tag === "form") {
      const controlTags = new Set(["input", "select", "textarea", "button", "fieldset"]);
      Object.defineProperty(this, "elements", {
        configurable: true,
        enumerable: true,
        get: () => {
          const controls = this.all().filter(el => el !== this && controlTags.has(el.tag));
          for (const ctrl of controls) {
            const name = ctrl.name || ctrl.getAttribute("name");
            if (name && !(name in controls)) {
              controls[name] = ctrl;
            }
          }
          return controls;
        },
      });
    }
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

  get form() {
    return this.closest("form");
  }

  get hash() {
    if (this.href === undefined || this.href === null || this.href === "") return "";
    try {
      return new URL(String(this.href), "http://127.0.0.1").hash;
    } catch {
      return "";
    }
  }

  get selectedIndex() {
    if (this.tag === "select") {
      const options = this.all("option");
      if (this._value !== null) {
        return options.findIndex(o => String(o.value) === this._value);
      }
      const first = options.findIndex(o => !o.disabled);
      return first >= 0 ? first : (options.length ? 0 : -1);
    }
    return 0;
  }

  get textContent() {
    return this.children.map(c => (typeof c === "string" ? c : c.textContent)).join("");
  }

  set textContent(value) {
    this.children = value === undefined || value === null || value === "" ? [] : [String(value)];
  }

  get firstChild() {
    if (this.children.length === 0) return null;
    const first = this.children[0];
    if (typeof first === "string") {
      const self = this;
      return {
        nodeType: 3,
        get textContent() {
          return self.children[0];
        },
        set textContent(v) {
          self.children[0] = String(v);
        },
      };
    }
    return first;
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
    else if (key === "hidden") this.hidden = true;
    else if (key === "disabled") this.disabled = true;
    else if (key === "href") this.href = str;
    else if (key === "name") this.name = str;
    else if (key === "type") this.type = str;
    else if (key === "value" && this.tag === "option") this.value = str;
  }

  removeAttribute(key) {
    delete this.attributes[key];
    if (key === "class") this.classList._reset("", true);
    else if (key === "open") this.open = false;
    else if (key === "hidden") this.hidden = false;
    else if (key === "disabled") this.disabled = false;
    else if (key === "href") delete this.href;
    else if (key === "type") delete this.type;
    else if (key === "id") delete this.id;
    else if (key.startsWith("data-")) delete this.dataset[toDatasetKey(key)];
  }

  getAttribute(key) {
    if (key === "id") return this.id !== undefined ? String(this.id) : null;
    if (key === "open") return this.open ? (this.attributes.open ?? "") : null;
    if (key === "hidden") return this.hidden ? (this.attributes.hidden ?? "") : null;
    if (key === "disabled") return this.disabled ? (this.attributes.disabled ?? "") : null;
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
    if (key === "href" && this.tag === "a" && this.href !== undefined && this.href !== null) {
      return String(this.href);
    }
    if (key === "type" && this.type !== undefined && this.type !== null && this.type !== "") {
      return String(this.type);
    }
    if (
      key === "value"
      && ((this.tag === "input" && (this.type === "checkbox" || this.type === "radio")) || this.tag === "option")
      && this.value !== ""
    ) {
      return String(this.value);
    }
    if (key === "name" && this.name !== undefined && this.name !== null && this.name !== "") {
      return String(this.name);
    }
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
    if (this.tag === "select") this._value = null;
    this.append(...items);
  }

  replaceWith(...items) {
    if (!this.parentElement) return;
    const parent = this.parentElement;
    const added = [];
    for (const item of items) {
      if (item === undefined || item === null || item === "") continue;
      if (item instanceof FakeElement) {
        if (item !== this) item.remove();
        item.parentNode = parent;
        item.parentElement = parent;
        item._setConnected(parent.isConnected);
        if (!item.ownerDocument && parent.ownerDocument) item.ownerDocument = parent.ownerDocument;
      }
      added.push(item);
    }
    const idx = parent.children.indexOf(this);
    if (idx < 0) return;
    if (!added.includes(this)) {
      this.parentNode = null;
      this.parentElement = null;
      this._setConnected(false);
    }
    parent.children.splice(idx, 1, ...added);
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
    if (event.target == null) defineEventProp(event, "target", this);
    if (!("defaultPrevented" in event)) defineEventProp(event, "defaultPrevented", false);
    if (!("cancelBubble" in event)) defineEventProp(event, "cancelBubble", false);
    if (typeof event.preventDefault !== "function") {
      defineEventProp(event, "preventDefault", function () {
        this.defaultPrevented = true;
      });
    }
    let stopped = Boolean(event.cancelBubble);
    let immediateStopped = false;
    const origStop = typeof event.stopPropagation === "function" ? event.stopPropagation : null;
    defineEventProp(event, "stopPropagation", function () {
      try { this.cancelBubble = true; } catch {}
      stopped = true;
      origStop?.call(this);
    });
    const origStopImmediate = typeof event.stopImmediatePropagation === "function"
      ? event.stopImmediatePropagation
      : null;
    defineEventProp(event, "stopImmediatePropagation", function () {
      try { this.cancelBubble = true; } catch {}
      stopped = true;
      immediateStopped = true;
      origStopImmediate?.call(this);
    });
    let cur = this;
    while (cur) {
      defineEventProp(event, "currentTarget", cur);
      const entries = [...(cur.listeners.get(event.type) || [])];
      for (const [fn, once] of entries) {
        if (once) cur.listeners.get(event.type)?.delete(fn);
        fn(event);
        if (immediateStopped) break;
      }
      if (stopped || immediateStopped || event.cancelBubble) break;
      cur = cur.parentElement;
    }
    if (!stopped && !immediateStopped && !event.cancelBubble && this.isConnected && typeof this.ownerDocument?.dispatchEvent === "function") {
      this.ownerDocument.dispatchEvent(event);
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
    if (!stopped && !immediateStopped && !ev.cancelBubble && this.isConnected && typeof this.ownerDocument?.dispatchEvent === "function") {
      this.ownerDocument.dispatchEvent(ev);
    }
    return ev;
  }

  click() {
    return this.dispatch("click", {detail: 1, button: 0});
  }

  focus() {
    this._focused = true;
    this.focused = true;
    if (this.ownerDocument) this.ownerDocument.activeElement = this;
  }

  select() {}

  setSelectionRange(start, end, direction) {
    const len = String(this.value ?? "").length;
    const s = Math.max(0, Math.min(len, Number(start) || 0));
    const e = Math.max(s, Math.min(len, Number(end) || 0));
    this.selectionStart = s;
    this.selectionEnd = e;
    if (direction) this.selectionDirection = direction;
  }

  setRangeText(replacement, start, end, selectMode = "preserve") {
    const text = String(this.value ?? "");
    const s = start === undefined ? (this.selectionStart ?? text.length) : Math.max(0, Math.min(text.length, Number(start) || 0));
    const e = end === undefined ? (this.selectionEnd ?? text.length) : Math.max(s, Math.min(text.length, Number(end) || 0));
    const rep = String(replacement);
    this.value = text.slice(0, s) + rep + text.slice(e);
    if (selectMode === "select") {
      this.selectionStart = s;
      this.selectionEnd = s + rep.length;
    } else if (selectMode === "start") {
      this.selectionStart = s;
      this.selectionEnd = s;
    } else if (selectMode === "end") {
      this.selectionStart = s + rep.length;
      this.selectionEnd = s + rep.length;
    } else {
      const delta = rep.length - (e - s);
      const oldStart = this.selectionStart ?? s;
      const oldEnd = this.selectionEnd ?? e;
      this.selectionStart = oldStart > e ? oldStart + delta : (oldStart > s ? s + rep.length : oldStart);
      this.selectionEnd = oldEnd >= e ? oldEnd + delta : (oldEnd > s ? s + rep.length : oldEnd);
    }
  }

  requestSubmit(submitter = null) {
    if (this.tag !== "form") return;
    const ev = typeof Event === "function"
      ? new Event("submit", {bubbles: true, cancelable: true})
      : {
        type: "submit",
        cancelable: true,
        bubbles: true,
        defaultPrevented: false,
        cancelBubble: false,
        preventDefault() {
          this.defaultPrevented = true;
        },
      };
    defineEventProp(ev, "submitter", submitter ?? null);
    this.dispatchEvent(ev);
  }

  reset() {
    for (const ctrl of this.all()) {
      if (ctrl.tag === "input") {
        const t = String(ctrl.type || "text").toLowerCase();
        if (t === "checkbox" || t === "radio") ctrl.checked = Boolean(ctrl.defaultChecked);
        else ctrl.value = ctrl.defaultValue ?? "";
      } else if (ctrl.tag === "textarea") {
        ctrl.value = ctrl.defaultValue ?? "";
      } else if (ctrl.tag === "select") {
        ctrl._value = null;
      }
    }
  }

  reportValidity() {
    const targets = this.tag === "form"
      ? this.all().filter(el => el !== this && (el.tag === "input" || el.tag === "select" || el.tag === "textarea"))
      : [this];
    for (const ctrl of targets) {
      if (ctrl.disabled || !ctrl.required) continue;
      const invalid = ctrl.tag === "input" && (ctrl.type === "checkbox" || ctrl.type === "radio")
        ? !ctrl.checked
        : !String(ctrl.value ?? "").trim();
      if (invalid) {
        ctrl.dispatch("invalid", {cancelable: true});
        return false;
      }
    }
    return true;
  }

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
    createElementNS(ns, tag) {
      return new FakeElement(tag, "", undefined, {ownerDocument: doc, connected, namespaceURI: ns});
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
      if (event.target == null) defineEventProp(event, "target", doc);
      defineEventProp(event, "currentTarget", doc);
      if (!("defaultPrevented" in event)) defineEventProp(event, "defaultPrevented", false);
      if (!("cancelBubble" in event)) defineEventProp(event, "cancelBubble", false);
      if (typeof event.preventDefault !== "function") {
        defineEventProp(event, "preventDefault", function () {
          this.defaultPrevented = true;
        });
      }
      let immediateStopped = false;
      const origStop = typeof event.stopPropagation === "function" ? event.stopPropagation : null;
      defineEventProp(event, "stopPropagation", function () {
        try { this.cancelBubble = true; } catch {}
        origStop?.call(this);
      });
      const origStopImmediate = typeof event.stopImmediatePropagation === "function"
        ? event.stopImmediatePropagation
        : null;
      defineEventProp(event, "stopImmediatePropagation", function () {
        try { this.cancelBubble = true; } catch {}
        immediateStopped = true;
        origStopImmediate?.call(this);
      });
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
    const label = node("label", "work-field");
    label.append(node("span", "", caption), control);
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
  const section = (title, className = "work-panel") => {
    const box = node("section", className);
    box.append(node("h2", "work-heading", title));
    return box;
  };
  const recordURL = (id, params) =>
    "#record/" + encodeURIComponent(id) + (params ? "?" + new URLSearchParams(params) : "");
  const pageHead = (eyebrow, title, ...rest) => {
    const header = node("header", "work-head");
    header.append(node("p", "work-vault", eyebrow), node("h1", "work-title", title), ...rest);
    return header;
  };
  const ui = {node, button, link, option, section, labelled, notice, counted, pageHead, recordURL, ...overrides};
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
  platform = "MacIntel",
  storage,
  sessionStorage,
  matchMedia = () => ({matches: false}),
  confirm = () => true,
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
    "sessionStorage",
    "HashChangeEvent",
    "FormData",
    "setTimeout",
  ];
  const saved = new Map();
  for (const key of globalKeys) {
    saved.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
  }

  const doc = createDocument({lang, connected});
  let currentURL = new URL(initialHref);
  const replaced = [];
  const pushed = [];
  const entries = [{state: null, href: currentURL.href}];
  let histIndex = 0;
  const windowListeners = new Map();
  const observers = [];
  const timers = new Set();

  const BaseEvent = typeof Event === "function" ? Event : class {
    constructor(type) { this.type = type; }
  };
  class FakeHashChangeEvent extends BaseEvent {
    constructor(type, init = {}) {
      super(type, init);
      this.oldURL = init.oldURL ?? "";
      this.newURL = init.newURL ?? "";
    }
  }

  const NativeFormData = globalThis.FormData;
  class FakeFormData {
    constructor(form) {
      if (form instanceof FakeElement) {
        this._entries = [];
        for (const ctrl of form.all()) {
          if (ctrl === form || ctrl.disabled) continue;
          const name = ctrl.name || ctrl.getAttribute("name");
          if (!name) continue;
          if (ctrl.tag === "input") {
            const t = String(ctrl.type || "text").toLowerCase();
            if (t === "checkbox" || t === "radio") {
              if (!ctrl.checked) continue;
              const val = ctrl.value !== undefined && ctrl.value !== "" ? String(ctrl.value) : "on";
              this._entries.push([name, val]);
              continue;
            }
            if (t === "submit" || t === "button" || t === "reset" || t === "image" || t === "file") continue;
            this._entries.push([name, String(ctrl.value ?? "")]);
          } else if (ctrl.tag === "select" || ctrl.tag === "textarea") {
            this._entries.push([name, String(ctrl.value ?? "")]);
          }
        }
        return;
      }
      return NativeFormData ? new NativeFormData(form) : {_entries: []};
    }
    get(name) {
      const hit = this._entries.find(([k]) => k === name);
      return hit ? hit[1] : null;
    }
    getAll(name) {
      return this._entries.filter(([k]) => k === name).map(([, v]) => v);
    }
    has(name) {
      return this._entries.some(([k]) => k === name);
    }
    entries() {
      return this._entries[Symbol.iterator]();
    }
    [Symbol.iterator]() {
      return this._entries[Symbol.iterator]();
    }
  }

  const win = {
    innerWidth: 1280,
    innerHeight: 800,
    scrollX: 0,
    scrollY: 0,
    scrollTo(x = 0, y) {
      if (typeof x === "object" && x !== null) {
        win.scrollX = Number(x.left) || 0;
        win.scrollY = Number(x.top) || 0;
      } else {
        win.scrollX = Number(x) || 0;
        win.scrollY = Number(y) || 0;
      }
    },
    scrollBy(x = 0, y = 0) {
      win.scrollX += Number(x) || 0;
      win.scrollY += Number(y) || 0;
    },
    confirm,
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
    set hash(v) {
      const prev = currentURL.href;
      currentURL.hash = v;
      if (currentURL.href !== prev) {
        entries.splice(histIndex + 1);
        entries.push({state: null, href: currentURL.href});
        histIndex = entries.length - 1;
      }
    },
    get origin() { return currentURL.origin; },
    get pathname() { return currentURL.pathname; },
    get search() { return currentURL.search; },
    replace(url) {
      const oldURL = currentURL.href;
      currentURL = new URL(url, currentURL);
      if (entries[histIndex]) entries[histIndex].href = currentURL.href;
      if (oldURL !== currentURL.href) {
        win.dispatchEvent(new FakeHashChangeEvent("hashchange", {oldURL, newURL: currentURL.href}));
      }
    },
  };

  const hist = {
    get state() { return entries[histIndex]?.state ?? null; },
    set state(v) { if (entries[histIndex]) entries[histIndex].state = v; },
    replaceState(state, _title, url) {
      if (entries[histIndex]) entries[histIndex].state = state;
      if (url !== undefined) {
        currentURL = new URL(url, currentURL);
        if (entries[histIndex]) entries[histIndex].href = currentURL.href;
        replaced.push(currentURL.hash);
      }
    },
    pushState(state, _title, url) {
      entries.splice(histIndex + 1);
      if (url !== undefined) {
        currentURL = new URL(url, currentURL);
        pushed.push(currentURL.hash);
      }
      entries.push({state: state ?? null, href: currentURL.href});
      histIndex = entries.length - 1;
    },
    back() {
      if (histIndex <= 0) return;
      const oldURL = currentURL.href;
      histIndex -= 1;
      currentURL = new URL(entries[histIndex].href);
      if (oldURL !== currentURL.href) {
        win.dispatchEvent(new FakeHashChangeEvent("hashchange", {oldURL, newURL: currentURL.href}));
      }
    },
  };

  const originalSetTimeout = globalThis.setTimeout;
  if (trackTimers) {
    globalThis.setTimeout = (fn, ms, ...args) => {
      const id = originalSetTimeout(fn, ms, ...args);
      // Awaited timers must keep Node alive. cleanup() cancels leftover timers.
      timers.add(id);
      return id;
    };
  }

  globalThis.document = doc;
  globalThis.window = win;
  globalThis.location = loc;
  globalThis.history = hist;
  globalThis.HashChangeEvent = FakeHashChangeEvent;
  globalThis.FormData = FakeFormData;
  const navValue = clipboard !== undefined ? {platform, clipboard} : {platform};
  Object.defineProperty(globalThis, "navigator", {value: navValue, configurable: true});
  if (storage !== undefined) {
    Object.defineProperty(globalThis, "localStorage", {value: storage, configurable: true});
  }
  if (sessionStorage !== undefined) {
    Object.defineProperty(globalThis, "sessionStorage", {value: sessionStorage, configurable: true});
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
    pushed,
    observers,
    timers,
    getHash: () => currentURL.hash,
    flushMutations: () => {
      for (const o of [...observers]) if (o.target) o.cb();
    },
    cleanup,
  };
}
