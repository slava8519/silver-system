import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, mkdir, readFile, readdir, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, "..");
export const WEB_DIR = path.join(REPO_ROOT, "second_brain", "web");
export const INTERFACES_WEB_DIR = path.join(REPO_ROOT, "second_brain", "interfaces", "web");
export const TESTS_DIR = __dirname;
export const BASELINE_PATH = path.join(__dirname, "frontend_architecture_baseline.json");

export const DEFAULT_MAX_JS_FILE_LINES = 500;
export const HARD_MAX_JS_FILE_LINES = 650;
export const DEFAULT_MAX_JS_FUNCTION_LINES = 150;
export const DEFAULT_MAX_CSS_FILE_LINES = 450;
export const DEFAULT_MAX_ENTRYPOINT_FANOUT = 12;
export const DEFAULT_MAX_DOMAIN_FANOUT = 8;

const CONTROL_KEYWORDS = new Set([
  "if", "for", "while", "switch", "catch", "with", "function",
  "return", "throw", "else", "do", "try", "finally",
]);

const REGEX_PRECEDING_KEYWORDS = new Set([
  "return", "case", "throw", "typeof", "void", "delete", "await",
  "yield", "in", "of", "instanceof", "else", "do", "new", "export", "default",
]);

const ASSIGNMENT_OPS = new Set([
  "=", "+=", "-=", "*=", "/=", "%=", "**=", "<<=", ">>=", ">>>=",
  "&=", "^=", "|=", "&&=", "||=", "??=",
]);

const MULTI_CHAR_PUNCTS = [
  ">>>=", ">>=", "<<=", "===", "!==", "&&=", "||=", "??=", "**=", "...",
  "=>", "++", "--", "**", "==", "!=", "<=", ">=", "&&", "||", "??", "?.",
  "+=", "-=", "*=", "/=", "%=", "&=", "^=", "|=", "<<", ">>", ">>>",
];

export function countLines(source) {
  if (!source) return 0;
  const normalized = source.replace(/\r\n/g, "\n");
  const trimmed = normalized.endsWith("\n") ? normalized.slice(0, -1) : normalized;
  return trimmed.length === 0 && normalized === "\n" ? 1 : trimmed.split("\n").length;
}

export async function walkFiles(dir, predicate = () => true) {
  const results = [];
  async function visit(current) {
    let entries;
    try {
      entries = await readdir(current, { withFileTypes: true });
    } catch {
      return;
    }
    entries.sort((a, b) => a.name.localeCompare(b.name));
    for (const entry of entries) {
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) {
        await visit(full);
      } else if (entry.isFile()) {
        const rel = path.relative(dir, full).split(path.sep).join("/");
        if (predicate(rel, full)) results.push(rel);
      }
    }
  }
  await visit(dir);
  return results;
}

function isIdentStart(ch) {
  return (ch >= "a" && ch <= "z") || (ch >= "A" && ch <= "Z") || ch === "_" || ch === "$" || ch.charCodeAt(0) >= 128;
}

function isIdentPart(ch) {
  return isIdentStart(ch) || (ch >= "0" && ch <= "9");
}

function lastSignificantToken(tokens) {
  for (let i = tokens.length - 1; i >= 0; i--) {
    if (tokens[i].type !== "comment") return tokens[i];
  }
  return null;
}

function expectsRegexAfter(tokens) {
  const prev = lastSignificantToken(tokens);
  if (!prev) return true;
  if (prev.type === "punct") {
    return prev.value !== ")" && prev.value !== "]" && prev.value !== "++" && prev.value !== "--";
  }
  if (prev.type === "ident") {
    return REGEX_PRECEDING_KEYWORDS.has(prev.value);
  }
  if (prev.type === "templateEnd") return false;
  return false;
}

export function tokenizeJs(source) {
  const tokens = [];
  const templateStack = [];
  let braceDepth = 0;
  let line = 1;
  let i = 0;
  const len = source.length;

  function readTemplateChunk(startLine) {
    let raw = "";
    let litLine = startLine;
    while (i < len) {
      const ch = source[i];
      if (ch === "`") {
        i++;
        tokens.push({ type: "templatePart", value: raw, line: startLine, closed: true });
        return { kind: "end", endLine: litLine };
      }
      if (ch === "$" && source[i + 1] === "{") {
        i += 2;
        tokens.push({ type: "templatePart", value: raw, line: startLine, closed: false });
        templateStack.push(braceDepth);
        braceDepth++;
        tokens.push({ type: "punct", value: "${", line: litLine });
        return { kind: "expr", endLine: litLine };
      }
      if (ch === "\\") {
        raw += ch;
        i++;
        if (i < len) {
          if (source[i] === "\n") litLine++;
          raw += source[i];
          i++;
        }
        continue;
      }
      if (ch === "\n") litLine++;
      raw += ch;
      i++;
    }
    tokens.push({ type: "templatePart", value: raw, line: startLine, closed: true });
    return { kind: "end", endLine: litLine };
  }

  while (i < len) {
    const ch = source[i];
    if (ch === " " || ch === "\t" || ch === "\r" || ch === "\f" || ch === "\v") {
      i++;
      continue;
    }
    if (ch === "\n") {
      line++;
      i++;
      continue;
    }

    // Line comment
    if (ch === "/" && source[i + 1] === "/") {
      i += 2;
      while (i < len && source[i] !== "\n") i++;
      continue;
    }
    // Block comment
    if (ch === "/" && source[i + 1] === "*") {
      i += 2;
      while (i < len && !(source[i] === "*" && source[i + 1] === "/")) {
        if (source[i] === "\n") line++;
        i++;
      }
      if (i < len) i += 2;
      continue;
    }

    // Strings
    if (ch === '"' || ch === "'") {
      const quote = ch;
      const startLine = line;
      let val = quote;
      i++;
      while (i < len) {
        const c = source[i];
        val += c;
        if (c === "\\") {
          i++;
          if (i < len) {
            if (source[i] === "\n") line++;
            val += source[i];
            i++;
          }
          continue;
        }
        if (c === "\n") line++;
        i++;
        if (c === quote) break;
      }
      tokens.push({ type: "string", value: val, line: startLine });
      continue;
    }

    // Template literal start
    if (ch === "`") {
      const startLine = line;
      i++;
      const result = readTemplateChunk(startLine);
      line = result.endLine;
      if (result.kind === "end") {
        tokens.push({ type: "templateEnd", value: "`", line });
      }
      continue;
    }

    // Regex literal
    if (ch === "/" && expectsRegexAfter(tokens)) {
      const startLine = line;
      let val = "/";
      let inClass = false;
      i++;
      while (i < len) {
        const c = source[i];
        if (c === "\n") break;
        val += c;
        if (c === "\\") {
          i++;
          if (i < len && source[i] !== "\n") {
            val += source[i];
            i++;
          }
          continue;
        }
        if (c === "[") inClass = true;
        else if (c === "]" && inClass) inClass = false;
        else if (c === "/" && !inClass) {
          i++;
          while (i < len && /[a-zA-Z]/.test(source[i])) {
            val += source[i];
            i++;
          }
          break;
        }
        i++;
      }
      tokens.push({ type: "regex", value: val, line: startLine });
      continue;
    }

    // Closing brace that may resume a template literal
    if (ch === "}") {
      braceDepth--;
      if (templateStack.length > 0 && braceDepth === templateStack[templateStack.length - 1]) {
        templateStack.pop();
        tokens.push({ type: "punct", value: "}", line });
        i++;
        const result = readTemplateChunk(line);
        line = result.endLine;
        if (result.kind === "end") {
          tokens.push({ type: "templateEnd", value: "`", line });
        }
        continue;
      }
      tokens.push({ type: "punct", value: "}", line });
      i++;
      continue;
    }
    if (ch === "{") {
      braceDepth++;
      tokens.push({ type: "punct", value: "{", line });
      i++;
      continue;
    }

    // Numbers
    if ((ch >= "0" && ch <= "9") || (ch === "." && source[i + 1] >= "0" && source[i + 1] <= "9")) {
      const startLine = line;
      let val = "";
      while (i < len && /[0-9a-fA-FxXoObBn._eE+-]/.test(source[i])) {
        if ((source[i] === "+" || source[i] === "-") && !/[eE]$/.test(val)) break;
        val += source[i];
        i++;
      }
      tokens.push({ type: "number", value: val, line: startLine });
      continue;
    }

    // Identifiers
    if (isIdentStart(ch)) {
      const startLine = line;
      let val = "";
      while (i < len && isIdentPart(source[i])) {
        val += source[i];
        i++;
      }
      tokens.push({ type: "ident", value: val, line: startLine });
      continue;
    }

    // Multi-char punctuators
    let matchedPunct = null;
    for (const op of MULTI_CHAR_PUNCTS) {
      if (source.startsWith(op, i)) {
        matchedPunct = op;
        break;
      }
    }
    if (matchedPunct) {
      tokens.push({ type: "punct", value: matchedPunct, line });
      i += matchedPunct.length;
      continue;
    }

    tokens.push({ type: "punct", value: ch, line });
    i++;
  }
  return tokens;
}

function decodeJsStringToken(token) {
  if (token.type !== "string") return null;
  const raw = token.value;
  if (raw.startsWith('"')) {
    try {
      return JSON.parse(raw);
    } catch {
      return raw.slice(1, -1);
    }
  }
  // Single-quoted string
  const inner = raw.slice(1, -1);
  return inner.replace(/\\(.)/g, (_, esc) => {
    if (esc === "n") return "\n";
    if (esc === "r") return "\r";
    if (esc === "t") return "\t";
    return esc;
  });
}

function findMatchingParen(tokens, openIdx) {
  let depth = 0;
  for (let i = openIdx; i < tokens.length; i++) {
    if (tokens[i].type === "punct" && tokens[i].value === "(") depth++;
    else if (tokens[i].type === "punct" && tokens[i].value === ")") {
      depth--;
      if (depth === 0) return i;
    }
  }
  return -1;
}

function findMatchingBrace(tokens, openIdx) {
  let depth = 0;
  for (let i = openIdx; i < tokens.length; i++) {
    const v = tokens[i].value;
    if (tokens[i].type === "punct" && (v === "{" || v === "${")) depth++;
    else if (tokens[i].type === "punct" && v === "}") {
      depth--;
      if (depth === 0) return i;
    }
  }
  return -1;
}

function extractParamNames(tokens, openIdx, closeIdx) {
  const names = new Set();
  for (let i = openIdx + 1; i < closeIdx; i++) {
    const t = tokens[i];
    if (t.type !== "ident") continue;
    const prev = tokens[i - 1];
    const next = tokens[i + 1];
    if (prev?.type === "punct" && prev.value === ".") continue;
    if (next?.type === "punct" && next.value === ":") continue;
    names.add(t.value);
  }
  return names;
}

function isObjectOrClassMethodStart(tokens, openBraceIdx) {
  // Check pattern: [async|get|set|static|*] ident ( ... ) {
  if (openBraceIdx < 3) return null;
  const closeParen = tokens[openBraceIdx - 1];
  if (closeParen.type !== "punct" || closeParen.value !== ")") return null;
  // Find matching '('
  let depth = 0;
  let openParenIdx = -1;
  for (let i = openBraceIdx - 1; i >= 0; i--) {
    if (tokens[i].type === "punct" && tokens[i].value === ")") depth++;
    else if (tokens[i].type === "punct" && tokens[i].value === "(") {
      depth--;
      if (depth === 0) { openParenIdx = i; break; }
    }
  }
  if (openParenIdx < 1) return null;
  const nameTok = tokens[openParenIdx - 1];
  if (nameTok.type !== "ident" || CONTROL_KEYWORDS.has(nameTok.value)) return null;
  // Guard `for await (...) {`
  if (nameTok.value === "await" && tokens[openParenIdx - 2]?.type === "ident" && tokens[openParenIdx - 2].value === "for") {
    return null;
  }
  let startTokIdx = openParenIdx - 1;
  const modTok = tokens[openParenIdx - 2];
  if (modTok?.type === "ident" && (modTok.value === "async" || modTok.value === "get" || modTok.value === "set" || modTok.value === "static")) {
    startTokIdx = openParenIdx - 2;
  } else if (modTok?.type === "punct" && modTok.value === "*") {
    startTokIdx = openParenIdx - 2;
  }
  const before = tokens[startTokIdx - 1];
  if (before && before.type === "punct" && !["{", ",", ";", "}"].includes(before.value)) {
    return null;
  }
  if (before && before.type === "ident" && !["static", "async", "export", "default"].includes(before.value)) {
    // Class methods separated by newlines have an identifier or `)` before them, so check newline separation
    if (before.line === tokens[startTokIdx].line) return null;
  }
  return { name: nameTok.value, startLine: tokens[startTokIdx].line, openParenIdx, closeParenIdx: openBraceIdx - 1 };
}

export function analyzeJsModule(source) {
  const tokens = tokenizeJs(source);
  const imports = [];
  const exports = { named: new Set(), hasDefault: false, starReexports: [] };
  const dynamicImports = [];
  const functions = [];
  const globalWrites = [];
  const cssVarDefs = new Set();
  const cssVarUses = new Set();
  let hasInnerHtml = false;
  let hasDirectFetch = false;
  const unsafeCalls = [];
  const mediaQueries = [];

  // Parse top-level / static imports & exports from tokens
  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];
    if (t.type === "ident" && t.value === "import") {
      const next = tokens[i + 1];
      if (next?.type === "punct" && next.value === "(") {
        dynamicImports.push({ line: t.line });
        continue;
      }
      if (next?.type === "punct" && next.value === ".") continue; // import.meta
      // Static import statement
      let j = i + 1;
      const names = [];
      let hasDefaultImport = false;
      let hasNamespaceImport = false;
      if (tokens[j]?.type === "string") {
        const spec = decodeJsStringToken(tokens[j]);
        imports.push({ specifier: spec, names, hasDefault: false, hasNamespace: false, line: t.line });
        i = j;
        continue;
      }
      while (j < tokens.length && !(tokens[j].type === "ident" && tokens[j].value === "from") && !(tokens[j].type === "punct" && tokens[j].value === ";")) {
        if (tokens[j].type === "punct" && tokens[j].value === "{") {
          j++;
          while (j < tokens.length && !(tokens[j].type === "punct" && tokens[j].value === "}")) {
            if (tokens[j].type === "ident" && tokens[j].value !== "type") {
              const exportedName = tokens[j].value;
              if (tokens[j + 1]?.type === "ident" && tokens[j + 1].value === "as") {
                names.push(exportedName);
                j += 3;
              } else {
                names.push(exportedName);
                j++;
              }
            } else {
              j++;
            }
          }
        } else if (tokens[j].type === "punct" && tokens[j].value === "*") {
          hasNamespaceImport = true;
          j++;
        } else if (tokens[j].type === "ident" && tokens[j].value !== "as" && tokens[j - 1]?.value !== "as") {
          hasDefaultImport = true;
          j++;
        } else {
          j++;
        }
      }
      if (tokens[j]?.type === "ident" && tokens[j].value === "from" && tokens[j + 1]?.type === "string") {
        const spec = decodeJsStringToken(tokens[j + 1]);
        imports.push({ specifier: spec, names, hasDefault: hasDefaultImport, hasNamespace: hasNamespaceImport, line: t.line });
        i = j + 1;
      }
      continue;
    }

    if (t.type === "ident" && t.value === "export") {
      const next = tokens[i + 1];
      if (!next) continue;
      if (next.type === "ident" && next.value === "default") {
        exports.hasDefault = true;
        continue;
      }
      if (next.type === "punct" && next.value === "*") {
        let j = i + 2;
        if (tokens[j]?.type === "ident" && tokens[j].value === "as" && tokens[j + 1]?.type === "ident") {
          exports.named.add(tokens[j + 1].value);
          j += 2;
        }
        if (tokens[j]?.type === "ident" && tokens[j].value === "from" && tokens[j + 1]?.type === "string") {
          const spec = decodeJsStringToken(tokens[j + 1]);
          imports.push({ specifier: spec, names: [], hasDefault: false, hasNamespace: true, line: t.line });
          exports.starReexports.push(spec);
        }
        continue;
      }
      if (next.type === "punct" && next.value === "{") {
        let j = i + 2;
        const reNames = [];
        while (j < tokens.length && !(tokens[j].type === "punct" && tokens[j].value === "}")) {
          if (tokens[j].type === "ident") {
            const localName = tokens[j].value;
            if (tokens[j + 1]?.type === "ident" && tokens[j + 1].value === "as" && tokens[j + 2]?.type === "ident") {
              const expName = tokens[j + 2].value;
              if (expName === "default") exports.hasDefault = true;
              else exports.named.add(expName);
              reNames.push(localName);
              j += 3;
            } else {
              exports.named.add(localName);
              reNames.push(localName);
              j++;
            }
          } else {
            j++;
          }
        }
        if (tokens[j + 1]?.type === "ident" && tokens[j + 1].value === "from" && tokens[j + 2]?.type === "string") {
          const spec = decodeJsStringToken(tokens[j + 2]);
          imports.push({ specifier: spec, names: reNames, hasDefault: false, hasNamespace: false, line: t.line });
        }
        continue;
      }
      // export [async] function [*] name / export class name / export const|let|var ...
      let j = i + 1;
      if (tokens[j]?.type === "ident" && tokens[j].value === "async") j++;
      if (tokens[j]?.type === "ident" && (tokens[j].value === "function" || tokens[j].value === "class")) {
        j++;
        if (tokens[j]?.type === "punct" && tokens[j].value === "*") j++;
        if (tokens[j]?.type === "ident") exports.named.add(tokens[j].value);
        continue;
      }
      if (tokens[j]?.type === "ident" && (tokens[j].value === "const" || tokens[j].value === "let" || tokens[j].value === "var")) {
        j++;
        let depth = 0;
        let bindingPattern = false;
        while (j < tokens.length) {
          const tok = tokens[j];
          if (depth === 0 && tok.type === "punct" && tok.value === ";") break;
          if (depth === 0) {
            bindingPattern = ["{", "["].includes(tok.value) && ["const", "let", "var", ","].includes(tokens[j - 1]?.value);
          }
          if (tok.type === "punct" && (tok.value === "{" || tok.value === "[" || tok.value === "(")) depth++;
          else if (tok.type === "punct" && (tok.value === "}" || tok.value === "]" || tok.value === ")")) depth--;
          if (depth === 0 && tok.type === "ident" && (tokens[j + 1]?.value === "=" || tokens[j + 1]?.value === "," || tokens[j + 1]?.value === ";")) {
            const prev = tokens[j - 1];
            if (prev?.value === "const" || prev?.value === "let" || prev?.value === "var" || prev?.value === ",") {
              exports.named.add(tok.value);
            }
          }
          if (bindingPattern && depth === 1 && tok.type === "ident" && ["{", "[", ",", "..."].includes(tokens[j - 1]?.value)) {
            if (tokens[j + 1]?.value === ":") {
              if (tokens[j + 2]?.type === "ident") exports.named.add(tokens[j + 2].value);
            } else {
              exports.named.add(tok.value);
            }
          }
          j++;
        }
      }
    }
  }

  // Extract functions + track scope + safety checks (globals, innerHTML, fetch, CSS vars)
  const scopeStack = []; // [{ name, closeBraceIdx, shadowed: Set }]

  function isShadowed(ident) {
    for (let s = scopeStack.length - 1; s >= 0; s--) {
      if (scopeStack[s].shadowed.has(ident)) return true;
    }
    return false;
  }

  function addLocalBinding(ident) {
    if (scopeStack.length > 0) {
      scopeStack[scopeStack.length - 1].shadowed.add(ident);
    }
  }

  for (let i = 0; i < tokens.length; i++) {
    while (scopeStack.length > 0 && i > scopeStack[scopeStack.length - 1].closeBraceIdx) {
      scopeStack.pop();
    }
    const t = tokens[i];

    // CSS custom property calls in JS strings/templates: setProperty("--x"), getPropertyValue("--x"), var(--x)
    if (t.type === "ident" && (t.value === "setProperty" || t.value === "getPropertyValue")) {
      if (tokens[i + 1]?.type === "punct" && tokens[i + 1].value === "(" && tokens[i + 2]?.type === "string") {
        const arg = decodeJsStringToken(tokens[i + 2]);
        if (arg && arg.startsWith("--")) {
          if (t.value === "setProperty") cssVarDefs.add(arg);
          else cssVarUses.add(arg);
        }
      }
    }
    if (t.type === "string" || t.type === "templatePart") {
      const text = t.type === "string" ? decodeJsStringToken(t) : t.value;
      if (text) {
        for (const m of text.matchAll(/var\(\s*(--[a-zA-Z0-9_-]+)/g)) {
          cssVarUses.add(m[1]);
        }
      }
    }

    // innerHTML / outerHTML / insertAdjacentHTML check
    if (t.type === "ident" && (t.value === "innerHTML" || t.value === "outerHTML" || t.value === "insertAdjacentHTML")) {
      if (tokens[i - 1]?.type === "punct" && tokens[i - 1].value === ".") {
        hasInnerHtml = true;
      }
    }
    if (t.type === "string" && tokens[i - 1]?.value === "[" && tokens[i + 1]?.value === "]") {
      const prop = decodeJsStringToken(t);
      if (prop === "innerHTML" || prop === "outerHTML") hasInnerHtml = true;
    }

    // Code and markup should be rendered using the typed DOM helpers.
    if (t.type === "ident") {
      const open = tokens[i + 1]?.value === "?." ? i + 2 : i + 1;
      if (tokens[open]?.value === "(") {
        if (t.value === "eval" || t.value === "DOMParser" ||
            (["write", "writeln"].includes(t.value) && tokens[i - 2]?.value === "document")) {
          unsafeCalls.push({line:t.line, name:t.value});
        }
        if (t.value === "matchMedia" && tokens[open + 1]?.type === "string") {
          mediaQueries.push({line:t.line, query:decodeJsStringToken(tokens[open + 1])});
        }
      }
    }

    // Direct fetch() check
    if (t.type === "ident" && t.value === "fetch" && tokens[i + 1]?.type === "punct" && tokens[i + 1].value === "(") {
      const prev = tokens[i - 1];
      if (!prev || prev.type !== "punct" || prev.value !== ".") {
        hasDirectFetch = true;
      } else if (prev.value === "." && tokens[i - 2]?.type === "ident" && (tokens[i - 2].value === "window" || tokens[i - 2].value === "globalThis")) {
        hasDirectFetch = true;
      }
    }

    // Local variable declarations for shadowing detection (`const`/`let`/`var`)
    if (t.type === "ident" && (t.value === "const" || t.value === "let" || t.value === "var") && scopeStack.length > 0) {
      const next = tokens[i + 1];
      if (next?.type === "ident") addLocalBinding(next.value);
    }

    // window.* / globalThis.* write checks (only when NOT shadowed in current scope)
    if (t.type === "ident" && (t.value === "window" || t.value === "globalThis") && !isShadowed(t.value)) {
      const prev = tokens[i - 1];
      if (!(prev?.type === "punct" && prev.value === ".")) {
        // 1. Prefix ++ / -- / delete window.prop
        if (prev?.type === "punct" && (prev.value === "++" || prev.value === "--")) {
          if (tokens[i + 1]?.value === "." || tokens[i + 1]?.value === "[") {
            globalWrites.push({ line: t.line, target: t.value });
          }
        } else if (prev?.type === "ident" && prev.value === "delete") {
          if (tokens[i + 1]?.value === "." || tokens[i + 1]?.value === "[") {
            globalWrites.push({ line: t.line, target: t.value });
          }
        }
        // 2. Member chain: window.foo = ... / window["foo"] = ... / window.foo++
        let k = i + 1;
        let hasMember = false;
        while (k < tokens.length) {
          if (tokens[k]?.type === "punct" && tokens[k].value === "." && tokens[k + 1]?.type === "ident") {
            hasMember = true;
            k += 2;
          } else if (tokens[k]?.type === "punct" && tokens[k].value === "[") {
            let bDepth = 1;
            k++;
            while (k < tokens.length && bDepth > 0) {
              if (tokens[k].value === "[") bDepth++;
              else if (tokens[k].value === "]") bDepth--;
              k++;
            }
            hasMember = true;
          } else {
            break;
          }
        }
        if (hasMember && tokens[k]?.type === "punct" && (ASSIGNMENT_OPS.has(tokens[k].value) || tokens[k].value === "++" || tokens[k].value === "--")) {
          globalWrites.push({ line: t.line, target: t.value });
        }
      }
    }

    // Object.assign(window, ...) / Object.defineProperty(window, ...) / Reflect.set(window, ...)
    if (
      t.type === "ident" &&
      ((t.value === "Object" && tokens[i + 1]?.value === "." && ["assign", "defineProperty", "defineProperties"].includes(tokens[i + 2]?.value)) ||
        (t.value === "Reflect" && tokens[i + 1]?.value === "." && ["set", "defineProperty"].includes(tokens[i + 2]?.value)))
    ) {
      if (tokens[i + 3]?.value === "(" && tokens[i + 4]?.type === "ident" && (tokens[i + 4].value === "window" || tokens[i + 4].value === "globalThis") && !isShadowed(tokens[i + 4].value)) {
        globalWrites.push({ line: t.line, target: tokens[i + 4].value });
      }
    }

    // Function detection: 1) `function` declarations/expressions
    if (t.type === "ident" && t.value === "function") {
      let startLine = t.line;
      let j = i + 1;
      if (tokens[i - 1]?.type === "ident" && tokens[i - 1].value === "async") {
        startLine = tokens[i - 1].line;
      }
      if (tokens[j]?.type === "punct" && tokens[j].value === "*") j++;
      let name = null;
      if (tokens[j]?.type === "ident") {
        name = tokens[j].value;
        j++;
      }
      if (tokens[j]?.type === "punct" && tokens[j].value === "(") {
        const closeParenIdx = findMatchingParen(tokens, j);
        if (closeParenIdx !== -1 && tokens[closeParenIdx + 1]?.type === "punct" && tokens[closeParenIdx + 1].value === "{") {
          const openBraceIdx = closeParenIdx + 1;
          const closeBraceIdx = findMatchingBrace(tokens, openBraceIdx);
          if (closeBraceIdx !== -1) {
            if (!name) {
              // Check `name = function` or `name: function` or top-level IIFE
              const beforeFn = tokens[i - 1]?.value === "async" ? i - 2 : i - 1;
              if (tokens[beforeFn]?.type === "punct" && (tokens[beforeFn].value === "=" || tokens[beforeFn].value === ":") && tokens[beforeFn - 1]?.type === "ident") {
                name = tokens[beforeFn - 1].value;
                startLine = tokens[beforeFn - 1].line;
              } else if (scopeStack.length === 0 && tokens[beforeFn]?.type === "punct" && tokens[beforeFn].value === "(") {
                name = "<iife>";
                startLine = tokens[beforeFn].line;
              } else {
                name = "<anon>";
              }
            }
            const endLine = tokens[closeBraceIdx].line;
            const qualname = scopeStack.length > 0 ? `${scopeStack.map(s => s.name).join(".")}.${name}` : name;
            functions.push({ qualname, startLine, endLine, lines: endLine - startLine + 1 });
            scopeStack.push({ name, closeBraceIdx, shadowed: extractParamNames(tokens, j, closeParenIdx) });
          }
        }
      }
      continue;
    }

    // Function detection: 2) Arrow functions `=> { ... }`
    if (t.type === "punct" && t.value === "=>" && tokens[i + 1]?.type === "punct" && tokens[i + 1].value === "{") {
      const openBraceIdx = i + 1;
      const closeBraceIdx = findMatchingBrace(tokens, openBraceIdx);
      if (closeBraceIdx !== -1) {
        let paramStartIdx = i - 1;
        let shadowed = new Set();
        if (tokens[i - 1]?.type === "punct" && tokens[i - 1].value === ")") {
          let depth = 0;
          for (let p = i - 1; p >= 0; p--) {
            if (tokens[p].type === "punct" && tokens[p].value === ")") depth++;
            else if (tokens[p].type === "punct" && tokens[p].value === "(") {
              depth--;
              if (depth === 0) { paramStartIdx = p; break; }
            }
          }
          shadowed = extractParamNames(tokens, paramStartIdx, i - 1);
        } else if (tokens[i - 1]?.type === "ident") {
          shadowed.add(tokens[i - 1].value);
        }
        let fnStartIdx = paramStartIdx;
        if (tokens[fnStartIdx - 1]?.type === "ident" && tokens[fnStartIdx - 1].value === "async") {
          fnStartIdx--;
        }
        let name = "<arrow>";
        let startLine = tokens[fnStartIdx].line;
        const prev = tokens[fnStartIdx - 1];
        if (prev?.type === "punct" && (prev.value === "=" || prev.value === ":") && tokens[fnStartIdx - 2]?.type === "ident") {
          name = tokens[fnStartIdx - 2].value;
          startLine = tokens[fnStartIdx - 2].line;
        } else if (scopeStack.length === 0 && prev?.type === "punct" && prev.value === "(") {
          // Check if it is an IIFE: `(() => { ... })()`
          if (tokens[closeBraceIdx + 1]?.value === ")" && tokens[closeBraceIdx + 2]?.value === "(") {
            name = "<iife>";
            startLine = prev.line;
          }
        }
        const endLine = tokens[closeBraceIdx].line;
        const qualname = scopeStack.length > 0 ? `${scopeStack.map(s => s.name).join(".")}.${name}` : name;
        functions.push({ qualname, startLine, endLine, lines: endLine - startLine + 1 });
        scopeStack.push({ name, closeBraceIdx, shadowed });
      }
      continue;
    }

    // Function detection: 3) Object / class method shorthand `name(...) { ... }`
    if (t.type === "punct" && t.value === "{") {
      const method = isObjectOrClassMethodStart(tokens, i);
      if (method) {
        const closeBraceIdx = findMatchingBrace(tokens, i);
        if (closeBraceIdx !== -1) {
          const endLine = tokens[closeBraceIdx].line;
          const qualname = scopeStack.length > 0 ? `${scopeStack.map(s => s.name).join(".")}.${method.name}` : method.name;
          functions.push({ qualname, startLine: method.startLine, endLine, lines: endLine - method.startLine + 1 });
          scopeStack.push({
            name: method.name,
            closeBraceIdx,
            shadowed: extractParamNames(tokens, method.openParenIdx, method.closeParenIdx),
          });
        }
      }
    }
  }

  return {
    imports,
    exports,
    dynamicImports,
    functions,
    globalWrites,
    unsafeCalls,
    mediaQueries,
    hasInnerHtml,
    hasDirectFetch,
    cssVarDefs,
    cssVarUses,
  };
}

function resolveRelativeJs(fromRelPath, specifier, allJsSet) {
  if (!specifier.startsWith("./") && !specifier.startsWith("../")) return null;
  const fromDir = path.posix.dirname(fromRelPath);
  const resolved = path.posix.normalize(path.posix.join(fromDir, specifier));
  if (allJsSet.has(resolved)) return resolved;
  return resolved;
}

export async function loadJsModules(webDir) {
  const jsFiles = await walkFiles(webDir, rel => rel.endsWith(".js"));
  const jsSet = new Set(jsFiles);
  const modules = new Map();
  for (const rel of jsFiles) {
    const source = await readFile(path.join(webDir, rel), "utf8");
    const parsed = analyzeJsModule(source);
    const resolvedEdges = new Set();
    const importDetails = [];
    for (const imp of parsed.imports) {
      const target = resolveRelativeJs(rel, imp.specifier, jsSet);
      if (target) {
        resolvedEdges.add(target);
        importDetails.push({ ...imp, target });
      }
    }
    modules.set(rel, {
      rel,
      source,
      lines: countLines(source),
      ...parsed,
      edges: resolvedEdges,
      importDetails,
    });
  }
  return modules;
}

export async function findJsCircularImports(webDir) {
  const modules = await loadJsModules(webDir);
  let index = 0;
  const indices = new Map();
  const lowlink = new Map();
  const onStack = new Set();
  const stack = [];
  const sccs = [];

  function strongConnect(v) {
    indices.set(v, index);
    lowlink.set(v, index);
    index++;
    stack.push(v);
    onStack.add(v);

    const mod = modules.get(v);
    for (const w of mod ? mod.edges : []) {
      if (!modules.has(w)) continue;
      if (!indices.has(w)) {
        strongConnect(w);
        lowlink.set(v, Math.min(lowlink.get(v), lowlink.get(w)));
      } else if (onStack.has(w)) {
        lowlink.set(v, Math.min(lowlink.get(v), indices.get(w)));
      }
    }

    if (lowlink.get(v) === indices.get(v)) {
      const component = [];
      while (true) {
        const w = stack.pop();
        onStack.delete(w);
        component.push(w);
        if (w === v) break;
      }
      if (component.length > 1 || (component.length === 1 && mod?.edges.has(component[0]))) {
        sccs.push(component.sort());
      }
    }
  }

  for (const node of [...modules.keys()].sort()) {
    if (!indices.has(node)) strongConnect(node);
  }
  return sccs;
}

export async function findDynamicImports(webDir) {
  const modules = await loadJsModules(webDir);
  const violations = [];
  for (const [rel, mod] of modules) {
    for (const d of mod.dynamicImports) violations.push({ file: rel, line: d.line });
  }
  return violations;
}

export async function findGlobalWrites(webDir) {
  const modules = await loadJsModules(webDir);
  const violations = [];
  for (const [rel, mod] of modules) {
    for (const w of mod.globalWrites) violations.push({ file: rel, line: w.line, target: w.target });
  }
  return violations;
}

export async function findInnerHtmlViolations(webDir, baseline) {
  const modules = await loadJsModules(webDir);
  const allowed = new Set(baseline.allowed_innerhtml_files || []);
  const maxFiles = Number(baseline.max_innerhtml_files ?? 2);
  const matched = [];
  const disallowed = [];
  for (const [rel, mod] of modules) {
    if (mod.hasInnerHtml) {
      matched.push(rel);
      if (!allowed.has(rel) && !allowed.has(path.posix.basename(rel))) {
        disallowed.push(rel);
      }
    }
  }
  return { matched, disallowed, exceedsCount: matched.length > maxFiles, maxFiles };
}

export async function findDirectFetchViolations(webDir, baseline) {
  const modules = await loadJsModules(webDir);
  const allowed = new Set(baseline.allowed_fetch_files || []);
  const maxFiles = Number(baseline.max_direct_fetch_files ?? 1);
  const matched = [];
  const disallowed = [];
  for (const [rel, mod] of modules) {
    if (mod.hasDirectFetch) {
      matched.push(rel);
      if (!allowed.has(rel) && !allowed.has(path.posix.basename(rel))) {
        disallowed.push(rel);
      }
    }
  }
  return { matched, disallowed, exceedsCount: matched.length > maxFiles, maxFiles };
}

export async function findForbiddenEnAssets(webDir) {
  return walkFiles(webDir, rel => rel.startsWith("en/"));
}

export async function findJsSizeViolations(webDir, baseline) {
  const modules = await loadJsModules(webDir);
  const maxFile = Number(baseline.max_js_file_lines ?? DEFAULT_MAX_JS_FILE_LINES);
  const hardCeiling = Number(baseline.hard_max_js_file_lines ?? HARD_MAX_JS_FILE_LINES);
  const maxFunc = Number(baseline.max_js_function_lines ?? DEFAULT_MAX_JS_FUNCTION_LINES);
  const dataTables = baseline.data_table_js_files || {};
  const oversizedFiles = baseline.oversized_js_files || {};
  const oversizedFuncs = baseline.oversized_js_functions || {};

  const fileViolations = [];
  const funcViolations = [];

  for (const [rel, mod] of modules) {
    if (Object.hasOwn(dataTables, rel)) {
      const limit = Number(dataTables[rel]);
      if (mod.lines > limit) fileViolations.push({ file: rel, lines: mod.lines, limit, kind: "data_table" });
    } else if (Object.hasOwn(oversizedFiles, rel)) {
      const limit = Number(oversizedFiles[rel]);
      if (mod.lines > limit) fileViolations.push({ file: rel, lines: mod.lines, limit, kind: "monolith" });
    } else {
      const limit = Math.min(maxFile, hardCeiling);
      if (mod.lines > limit) fileViolations.push({ file: rel, lines: mod.lines, limit, kind: "module" });
    }

    for (const fn of mod.functions) {
      const key = `${rel}:${fn.qualname}`;
      const limit = Object.hasOwn(oversizedFuncs, key) ? Number(oversizedFuncs[key]) : maxFunc;
      if (fn.lines > limit) {
        funcViolations.push({ key, startLine: fn.startLine, lines: fn.lines, limit });
      }
    }
  }
  return { fileViolations, funcViolations };
}

export async function findLayeringAndFanoutViolations(webDir, baseline) {
  const modules = await loadJsModules(webDir);
  const leafSet = new Set(baseline.leaf_primitive_files || []);
  const entrypoints = new Set(baseline.entrypoint_files || ["workspace.js", "app/workspace.js", "gantt/gantt.js", "gantt/gantt-view.js"]);
  const maxEntryFanout = Number(baseline.max_entrypoint_fanout ?? DEFAULT_MAX_ENTRYPOINT_FANOUT);
  const maxDomainFanout = Number(baseline.max_domain_fanout ?? DEFAULT_MAX_DOMAIN_FANOUT);
  const fanoutExceptions = baseline.fanout_exceptions || {};

  const isLeafOrShared = rel => rel.startsWith("shared/") || rel.startsWith("messages/") || rel.endsWith(".en.js") || leafSet.has(rel);

  const reverseWorkspaceImports = [];
  const leafLayerViolations = [];
  const fanoutViolations = [];

  for (const [rel, mod] of modules) {
    for (const target of mod.edges) {
      if ((target === "workspace.js" || target === "app/workspace.js") && !(rel === "workspace.js" && target === "app/workspace.js")) {
        reverseWorkspaceImports.push({ caller: rel, target });
      }
      if (isLeafOrShared(rel) && !isLeafOrShared(target)) {
        leafLayerViolations.push({ caller: rel, target });
      }
    }
    const fanout = mod.edges.size;
    const defaultLimit = entrypoints.has(rel) ? maxEntryFanout : maxDomainFanout;
    const limit = Object.hasOwn(fanoutExceptions, rel) ? Number(fanoutExceptions[rel]) : defaultLimit;
    if (fanout > limit) {
      fanoutViolations.push({ file: rel, fanout, limit });
    }
  }
  return { reverseWorkspaceImports, leafLayerViolations, fanoutViolations };
}

// --- CSS Parsing & Analysis ---

export function stripCssComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, m => m.replace(/[^\n]/g, " "));
}

export function splitSelectorList(header) {
  const out = [];
  let cur = "";
  let paren = 0;
  let bracket = 0;
  for (let i = 0; i < header.length; i++) {
    const ch = header[i];
    if (ch === "(") paren++;
    else if (ch === ")" && paren > 0) paren--;
    else if (ch === "[") bracket++;
    else if (ch === "]" && bracket > 0) bracket--;
    else if (ch === "," && paren === 0 && bracket === 0) {
      const normalized = cur.trim().replace(/\s+/g, " ");
      if (normalized) out.push(normalized);
      cur = "";
      continue;
    }
    cur += ch;
  }
  const tail = cur.trim().replace(/\s+/g, " ");
  if (tail) out.push(tail);
  return out;
}

export function extractClassesFromSelector(selector) {
  const noAttr = selector.replace(/\[[^\]]*\]/g, "");
  return [...noAttr.matchAll(/\.([a-zA-Z_-][a-zA-Z0-9_-]*)/g)].map(m => m[1]);
}

export function parseCss(source) {
  const clean = stripCssComments(source);
  const rules = [];
  const stack = [];
  let i = 0;
  let line = 1;
  let buf = "";
  let bufStartLine = 1;

  while (i < clean.length) {
    const ch = clean[i];
    if (ch === "\n") line++;
    if (ch === '"' || ch === "'") {
      const quote = ch;
      if (!buf.trim()) bufStartLine = line;
      buf += ch;
      i++;
      while (i < clean.length) {
        if (clean[i] === "\n") line++;
        buf += clean[i];
        if (clean[i] === "\\" && i + 1 < clean.length) {
          if (clean[i + 1] === "\n") line++;
          buf += clean[i + 1];
          i += 2;
          continue;
        }
        if (clean[i] === quote) { i++; break; }
        i++;
      }
      continue;
    }
    if (ch === "{") {
      const header = buf.trim().replace(/\s+/g, " ");
      const headerLine = bufStartLine;
      buf = "";
      if (header.startsWith("@")) {
        stack.push(header);
        i++;
        bufStartLine = line;
        continue;
      }
      let depth = 1;
      let body = "";
      const bodyStartLine = line;
      i++;
      while (i < clean.length && depth > 0) {
        const c = clean[i];
        if (c === "\n") line++;
        if (c === '"' || c === "'") {
          const quote = c;
          body += c;
          i++;
          while (i < clean.length) {
            if (clean[i] === "\n") line++;
            body += clean[i];
            if (clean[i] === "\\" && i + 1 < clean.length) {
              if (clean[i + 1] === "\n") line++;
              body += clean[i + 1];
              i += 2;
              continue;
            }
            if (clean[i] === quote) { i++; break; }
            i++;
          }
          continue;
        }
        if (c === "{") depth++;
        else if (c === "}") {
          depth--;
          if (depth === 0) { i++; break; }
        }
        body += c;
        i++;
      }
      rules.push({
        header,
        selectors: splitSelectorList(header),
        body,
        atRules: [...stack],
        startLine: headerLine,
        bodyStartLine,
      });
      bufStartLine = line;
      continue;
    }
    if (ch === "}") {
      buf = "";
      if (stack.length > 0) stack.pop();
      i++;
      bufStartLine = line;
      continue;
    }
    if (ch === ";") {
      buf = "";
      i++;
      bufStartLine = line;
      continue;
    }
    if (!buf.trim() && ch.trim()) bufStartLine = line;
    buf += ch;
    i++;
  }
  return rules;
}

export async function loadCssFiles(webDir) {
  const cssFiles = await walkFiles(webDir, rel => rel.endsWith(".css"));
  const map = new Map();
  for (const rel of cssFiles) {
    const source = await readFile(path.join(webDir, rel), "utf8");
    map.set(rel, {
      rel,
      source,
      lines: countLines(source),
      rules: parseCss(source),
    });
  }
  return map;
}

export async function findCssSizeViolations(webDir, baseline) {
  const cssFiles = await loadCssFiles(webDir);
  const maxCss = Number(baseline.max_css_file_lines ?? DEFAULT_MAX_CSS_FILE_LINES);
  const oversized = baseline.oversized_css_files || {};
  const violations = [];
  for (const [rel, entry] of cssFiles) {
    const limit = Object.hasOwn(oversized, rel) ? Number(oversized[rel]) : maxCss;
    if (entry.lines > limit) {
      violations.push({ file: rel, lines: entry.lines, limit });
    }
  }
  return violations;
}

export async function findCustomPropertyViolations(webDir) {
  const cssFiles = await loadCssFiles(webDir);
  const jsModules = await loadJsModules(webDir);
  const defined = new Set();
  const used = new Set();

  for (const [, entry] of cssFiles) {
    const clean = stripCssComments(entry.source);
    for (const m of clean.matchAll(/(--[a-zA-Z0-9_-]+)\s*:/g)) {
      defined.add(m[1]);
    }
    for (const m of clean.matchAll(/var\(\s*(--[a-zA-Z0-9_-]+)/g)) {
      used.add(m[1]);
    }
  }
  for (const [, mod] of jsModules) {
    for (const d of mod.cssVarDefs) defined.add(d);
    for (const u of mod.cssVarUses) used.add(u);
  }

  const undefinedVars = [...used].filter(v => !defined.has(v)).sort();
  const unusedVars = [...defined].filter(v => !used.has(v)).sort();
  return { definedCount: defined.size, usedCount: used.size, undefinedVars, unusedVars };
}

function getSubjectCompoundSelector(selector) {
  let paren = 0;
  let bracket = 0;
  let quote = null;
  let lastSplit = 0;
  for (let i = 0; i < selector.length; i++) {
    const ch = selector[i];
    if (quote) {
      if (ch === "\\") { i++; continue; }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; continue; }
    if (ch === "(") paren++;
    else if (ch === ")" && paren > 0) paren--;
    else if (ch === "[") bracket++;
    else if (ch === "]" && bracket > 0) bracket--;
    else if (paren === 0 && bracket === 0 && (ch === " " || ch === ">" || ch === "+" || ch === "~")) {
      lastSplit = i + 1;
    }
  }
  return selector.slice(lastSplit).trim();
}

function isHiddenSubjectSelector(selector) {
  const subject = getSubjectCompoundSelector(selector);
  // Strip top-level (...) functional pseudo-classes like :not([hidden]) so only the subject's own attributes match
  let out = "";
  let paren = 0;
  let bracket = 0;
  let quote = null;
  for (let i = 0; i < subject.length; i++) {
    const ch = subject[i];
    if (quote) {
      if (paren === 0) out += ch;
      if (ch === "\\") {
        if (paren === 0 && i + 1 < subject.length) out += subject[i + 1];
        i++;
        continue;
      }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      if (paren === 0) out += ch;
      continue;
    }
    if (ch === "[" && paren === 0) bracket++;
    else if (ch === "]" && paren === 0 && bracket > 0) bracket--;
    else if (ch === "(" && bracket === 0) { paren++; continue; }
    else if (ch === ")" && bracket === 0 && paren > 0) { paren--; continue; }
    if (paren === 0) out += ch;
  }
  return /\[hidden\s*(?:=[^\]]*)?\]/i.test(out);
}

export async function findImportantViolations(webDir, baseline) {
  const cssFiles = await loadCssFiles(webDir);
  const maxOutside = Number(baseline.max_non_print_important_outside_hidden_reduced_motion ?? 0);
  const maxPrint = Number(baseline.max_print_important_decls ?? 19);
  const maxNonPrint = Number(baseline.max_non_print_important_decls ?? 5);

  let printImportantDecls = 0;
  let nonPrintImportantDecls = 0;
  const disallowed = [];

  for (const [rel, entry] of cssFiles) {
    for (const rule of entry.rules) {
      const matches = rule.body.match(/!\s*important\b/gi);
      if (!matches || matches.length === 0) continue;
      const isPrint = rule.atRules.some(at => /@media\b[^]*\bprint\b/i.test(at));
      const isReducedMotion = rule.atRules.some(at => /prefers-reduced-motion\s*:\s*reduce/i.test(at));
      const hasHiddenSelector = rule.selectors.length > 0 && rule.selectors.every(isHiddenSubjectSelector);
      if (isPrint) {
        printImportantDecls += matches.length;
      } else {
        nonPrintImportantDecls += matches.length;
        if (!isReducedMotion && !hasHiddenSelector) {
          disallowed.push({ file: rel, line: rule.startLine, header: rule.header, count: matches.length });
        }
      }
    }
  }
  return {
    printImportantDecls,
    nonPrintImportantDecls,
    disallowed,
    exceedsOutside: disallowed.length > maxOutside,
    exceedsPrint: printImportantDecls > maxPrint,
    exceedsNonPrint: nonPrintImportantDecls > maxNonPrint,
  };
}

const RAW_COLOR = /#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})\b|\b(?:rgba?|hsla?)\(/gi;

export async function findRawHexViolations(webDir, baseline) {
  const cssFiles = await loadCssFiles(webDir);
  const limits = baseline.raw_hex_counts || {};
  const counts = {};
  const violations = [];

  for (const [rel, entry] of cssFiles) {
    if (rel === "tokens.css") continue;
    let total = 0;
    for (const rule of entry.rules) {
      const noUrls = rule.body.replace(/url\([^)]*\)/g, "");
      const m = noUrls.match(RAW_COLOR);
      if (m) total += m.length;
    }
    counts[rel] = total;
    const limit = Object.hasOwn(limits, rel) ? Number(limits[rel]) : 0;
    if (total > limit) {
      violations.push({ file: rel, count: total, limit });
    }
  }
  return { counts, violations };
}

function expandDynamicCssClasses(jsSourcesMap, extraSources = "") {
  const dynamic = new Set();
  const allJs = [...jsSourcesMap.values()].join("\n");
  const allSearchable = allJs + "\n" + extraSources;

  // 1. "gantt-mark gantt-" + mark.kind (gantt-axis.js scheduleMarks / plot)
  if (/"gantt-mark gantt-"\s*\+/.test(allJs)) {
    const axisSource = jsSourcesMap.get("gantt-axis.js") || jsSourcesMap.get("gantt/gantt-axis.js") || allJs;
    for (const kind of ["baseline", "completed", "due", "earlier", "forecast", "invalid", "later", "outside", "start", "range"]) {
      if (axisSource.includes(`"${kind}"`)) dynamic.add(`gantt-${kind}`);
    }
  }

  // 2. "gantt-grip grip-" + mark.kind
  if (/"gantt-grip grip-"\s*\+/.test(allJs)) {
    for (const kind of ["due", "forecast"]) {
      if (allJs.includes(`"${kind}"`)) dynamic.add(`grip-${kind}`);
    }
  }

  // 3. "legend-" + key
  if (/"legend-"\s*\+/.test(allJs)) {
    for (const key of [
      "baseline", "completed", "delay", "due", "finished", "forecast",
      "now", "overdue", "project-deadline", "range", "start", "terminal", "unknown",
    ]) {
      if (allJs.includes(`"${key}"`) || allJs.includes(`${key}:`)) dynamic.add(`legend-${key}`);
    }
  }

  // 4. "gantt-kpi-pill is-" + kind
  if (/"gantt-kpi-pill is-"\s*\+/.test(allJs)) {
    for (const kind of ["delay", "done", "milestones", "overdue", "progress"]) {
      if (allJs.includes(`kpiPill("${kind}"`)) dynamic.add(`is-${kind}`);
    }
  }

  // 5. "gantt-impact-state is-" + row.status
  if (/"gantt-impact-state is-"\s*\+/.test(allJs)) {
    for (const status of ["blocked", "changed", "completed", "unchanged"]) {
      if (allJs.includes(`${status}:`)) dynamic.add(`is-${status}`);
    }
  }

  // 6. "attention-signal is-" + sig.tone / "attention-badge is-" + task.state
  if (/"attention-signal is-"\s*\+/.test(allJs) || /"attention-badge is-"\s*\+/.test(allJs)) {
    for (const tone of ["info", "warn", "ok", "soon", "overdue", "delay"]) {
      if (allSearchable.includes(`"${tone}"`)) dynamic.add(`is-${tone}`);
    }
  }

  // 7. "toast-item is-" + kind
  if (/"toast-item is-"\s*\+/.test(allJs)) {
    for (const kind of ["info", "ok", "error"]) {
      if (allJs.includes(`"${kind}"`)) dynamic.add(`is-${kind}`);
    }
  }

  // 8. "markdown-heading-" + level
  if (/"markdown-heading-"\s*\+/.test(allJs)) {
    for (const lvl of [1, 2, 3, 4, 5, 6]) dynamic.add(`markdown-heading-${lvl}`);
  }

  // 9. "markdown-" + id + "-icon"
  if (/"markdown-"\s*\+\s*id\s*\+\s*"-icon"/.test(allJs)) {
    for (const id of ["bold", "italic", "highlight", "link", "task"]) {
      if (allJs.includes(`${id}:`)) dynamic.add(`markdown-${id}-icon`);
    }
  }

  // 10. "type-icon type-" + record.type
  if (/"type-icon type-"\s*\+/.test(allJs)) {
    for (const t of ["direction", "project", "note", "task", "person", "group", "inbox", "plan", "report", "okr", "objective", "attachment"]) {
      if (allJs.includes(`${t}:`) || allJs.includes(`"${t}"`)) dynamic.add(`type-${t}`);
    }
  }

  return dynamic;
}

export async function findDeadCssClasses(webDir, interfacesWebDir = null) {
  const cssFiles = await loadCssFiles(webDir);
  const definedClasses = new Map(); // className -> Set<relFile>
  for (const [rel, entry] of cssFiles) {
    for (const rule of entry.rules) {
      for (const sel of rule.selectors) {
        for (const cls of extractClassesFromSelector(sel)) {
          if (!definedClasses.has(cls)) definedClasses.set(cls, new Set());
          definedClasses.get(cls).add(rel);
        }
      }
    }
  }

  const corpusParts = [];
  const jsSourcesMap = new Map();
  for (const rel of await walkFiles(webDir, r => r.endsWith(".html") || r.endsWith(".js"))) {
    const content = await readFile(path.join(webDir, rel), "utf8");
    corpusParts.push(content);
    if (rel.endsWith(".js")) jsSourcesMap.set(rel, content);
  }
  let extraSources = "";
  if (interfacesWebDir) {
    for (const rel of await walkFiles(interfacesWebDir, r => r.endsWith(".py"))) {
      corpusParts.push(await readFile(path.join(interfacesWebDir, rel), "utf8"));
    }
    try {
      extraSources = await readFile(path.resolve(webDir, "../vault/attention.py"), "utf8");
    } catch {
      // Optional in synthetic temp-dir fixtures
    }
  }
  const corpus = corpusParts.join("\n");
  const dynamicClasses = expandDynamicCssClasses(jsSourcesMap, extraSources);

  const dead = [];
  for (const [cls, files] of [...definedClasses.entries()].sort((a, b) => a[0].localeCompare(b[0]))) {
    if (dynamicClasses.has(cls)) continue;
    const escaped = cls.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const exactRe = new RegExp(`(?<![a-zA-Z0-9_-])${escaped}(?![a-zA-Z0-9_-])`);
    if (!exactRe.test(corpus)) {
      dead.push({ className: cls, files: [...files].sort() });
    }
  }
  return { totalClasses: definedClasses.size, dead };
}

export function extractUiPolishCrossFileSelectors(cssFiles) {
  const uiPolish = cssFiles.get("ui-polish.css");
  if (!uiPolish) return [];
  const otherClasses = new Set();
  for (const [rel, entry] of cssFiles) {
    if (rel === "ui-polish.css") continue;
    for (const rule of entry.rules) {
      for (const sel of rule.selectors) {
        for (const cls of extractClassesFromSelector(sel)) otherClasses.add(cls);
      }
    }
  }
  const foreign = new Set();
  for (const rule of uiPolish.rules) {
    for (const sel of rule.selectors) {
      const classes = extractClassesFromSelector(sel);
      if (classes.length === 0 || classes.some(c => otherClasses.has(c))) {
        foreign.add(sel);
      }
    }
  }
  return [...foreign].sort();
}

export async function findUiPolishViolations(webDir, baseline) {
  const cssFiles = await loadCssFiles(webDir);
  const uiPolish = cssFiles.get("ui-polish.css");
  if (!uiPolish) return { exists: false, lineViolation: null, ruleViolation: null, newCrossFileSelectors: [] };

  const maxLines = Number(baseline.ui_polish_max_lines ?? 738);
  const maxRules = Number(baseline.ui_polish_max_rules ?? 354);
  const allowedCross = new Set(baseline.ui_polish_cross_file_selectors || []);

  const currentCross = extractUiPolishCrossFileSelectors(cssFiles);
  const newCrossFileSelectors = currentCross.filter(s => !allowedCross.has(s));

  return {
    exists: true,
    lines: uiPolish.lines,
    rules: uiPolish.rules.length,
    lineViolation: uiPolish.lines > maxLines ? { lines: uiPolish.lines, limit: maxLines } : null,
    ruleViolation: uiPolish.rules.length > maxRules ? { rules: uiPolish.rules.length, limit: maxRules } : null,
    newCrossFileSelectors,
  };
}

export const CANONICAL_CSS_FILES = [
  "app/chrome.css",
  "app/records.css",
  "base.css",
  "docs/about.css",
  "environments/environments.css",
  "gantt/gantt-panels.css",
  "gantt/gantt-initiatives.css",
  "gantt/gantt-metrics.css",
  "gantt/gantt-okr-layout.css",
  "gantt/gantt-report.css",
  "gantt/gantt.css",
  "gantt/okr.css",
  "gateway/gateway.css",
  "intake/intake-people.css",
  "map/relation-map.css",
  "overview/overview.css",
  "personalization/panel.css",
  "reports/reports.css",
  "shared/editor.css",
  "tokens.css",
];

export const CANONICAL_MAX_WIDTH_BREAKPOINTS = new Set(["480px", "680px", "900px", "1200px"]);
export const CANONICAL_MIN_WIDTH_BREAKPOINTS = new Set(["481px", "681px", "901px", "1201px"]);

export async function findCssConsolidationViolations(webDir) {
  const cssFiles = await loadCssFiles(webDir);
  const actual = [...cssFiles.keys()].sort();
  const canonicalSet = new Set(CANONICAL_CSS_FILES);
  const extraCssFiles = actual.filter(f => !canonicalSet.has(f));
  const missingCssFiles = CANONICAL_CSS_FILES.filter(f => !cssFiles.has(f));
  const nonCanonicalBreakpoints = [];

  function checkMedia(rel, line, prelude) {
    for (const widthMatch of prelude.matchAll(/\b(min|max)-(?:device-)?width\s*:\s*([^)\s,;]+)/gi)) {
      const kind = widthMatch[1].toLowerCase();
      const value = widthMatch[2].trim().toLowerCase();
      const allowed = kind === "max" ? CANONICAL_MAX_WIDTH_BREAKPOINTS : CANONICAL_MIN_WIDTH_BREAKPOINTS;
      if (!allowed.has(value)) {
        nonCanonicalBreakpoints.push({ file: rel, line, kind: kind + "-width", value, media: prelude.trim() });
      }
    }
  }
  for (const [rel, entry] of cssFiles) {
    const clean = stripCssComments(entry.source);
    for (const match of clean.matchAll(/@media\b([^{]+)\{/g)) {
      const prelude = match[1];
      const line = countLines(clean.slice(0, match.index + 1));
      checkMedia(rel, line, prelude);
    }
  }
  for (const [rel, module] of await loadJsModules(webDir)) {
    for (const {line, query} of module.mediaQueries) checkMedia(rel, line, query);
  }

  return { actualCount: actual.length, extraCssFiles, missingCssFiles, nonCanonicalBreakpoints };
}

export async function findUnscopedDarkThemeRules(webDir) {
  const cssFiles = await loadCssFiles(webDir);
  const violations = [];
  for (const [rel, entry] of cssFiles) {
    for (const rule of entry.rules) {
      if (!rule.selectors.some(s => s.includes("data-resolved-theme"))) continue;
      const isPrint = rule.atRules.some(at => /@media\b[^]*\bprint\b/i.test(at));
      const isScreen = rule.atRules.some(at => /@media\b[^]*\bscreen\b/i.test(at));
      if (!isPrint && !isScreen) {
        violations.push({ file: rel, line: rule.startLine, header: rule.header });
      }
    }
  }
  return violations;
}

// --- Group 5: HTML / Asset / Export / Backend-Anchor Parity ---

function extractHtmlTags(html) {
  const links = [...html.matchAll(/<link\b[^>]*\bhref=["']([^"']+)["']/gi)]
    .map(m => m[1])
    .filter(h => !h.startsWith("data:"));
  const scripts = [...html.matchAll(/<script\b[^>]*\bsrc=["']([^"']+)["']/gi)].map(m => m[1]);
  const dataPages = [...html.matchAll(/\bdata-page=["']([^"']+)["']/gi)].map(m => m[1]);
  return { links, scripts, dataPages };
}

function moduleHasExport(modules, targetRel, bindingName, visited = new Set()) {
  if (visited.has(targetRel)) return false;
  visited.add(targetRel);
  const mod = modules.get(targetRel);
  if (!mod) return false;
  if (bindingName === "default") {
    if (mod.exports.hasDefault) return true;
  } else if (mod.exports.named.has(bindingName)) {
    return true;
  }
  for (const starSpec of mod.exports.starReexports) {
    const resolved = path.posix.normalize(path.posix.join(path.posix.dirname(targetRel), starSpec));
    if (moduleHasExport(modules, resolved, bindingName, visited)) return true;
  }
  return false;
}

export async function findAssetAndModuleParityViolations(webDir, interfacesWebDir = null) {
  const missingAssets = [];
  const unresolvedImports = [];
  const anchorViolations = [];

  // 1. HTML asset references
  const htmlFiles = await walkFiles(webDir, r => r.endsWith(".html"));
  const htmlContents = new Map();
  for (const rel of htmlFiles) {
    const content = await readFile(path.join(webDir, rel), "utf8");
    htmlContents.set(rel, content);
    const { links, scripts } = extractHtmlTags(content);
    for (const ref of [...links, ...scripts]) {
      if (!ref.startsWith("/")) continue;
      const diskRel = ref.slice(1).split("?")[0];
      try {
        await readFile(path.join(webDir, diskRel));
      } catch {
        missingAssets.push({ source: rel, asset: ref });
      }
    }
  }

  // 2. Python interfaces/web/*.py asset references
  if (interfacesWebDir) {
    for (const pyRel of await walkFiles(interfacesWebDir, r => r.endsWith(".py"))) {
      const pySrc = await readFile(path.join(interfacesWebDir, pyRel), "utf8");
      for (const m of pySrc.matchAll(/["'](\/(?:[a-zA-Z0-9_-]+\/)*[a-zA-Z0-9_.-]+\.(?:css|js))["']/g)) {
        const ref = m[1];
        const diskRel = ref.slice(1);
        try {
          await readFile(path.join(webDir, diskRel));
        } catch {
          missingAssets.push({ source: pyRel, asset: ref });
        }
      }
    }
  }

  // 3. Relative ESM imports & export bindings
  const modules = await loadJsModules(webDir);
  for (const [rel, mod] of modules) {
    for (const imp of mod.importDetails) {
      if (!modules.has(imp.target)) {
        unresolvedImports.push({ file: rel, line: imp.line, target: imp.target, reason: "missing_file" });
        continue;
      }
      if (imp.hasDefault && !moduleHasExport(modules, imp.target, "default")) {
        unresolvedImports.push({ file: rel, line: imp.line, target: imp.target, reason: "missing_default_export" });
      }
      for (const name of imp.names) {
        if (!moduleHasExport(modules, imp.target, name)) {
          unresolvedImports.push({ file: rel, line: imp.line, target: imp.target, symbol: name, reason: "missing_named_export" });
        }
      }
    }
  }

  // 4. HTML & Backend-Anchor Parity
  const wsHtml = htmlContents.get("workspace.html");
  if (wsHtml !== undefined) {
    for (const anchor of ['<div class="masthead-utilities">', 'type="module" src="/workspace.js"', "</head>"]) {
      if (!wsHtml.includes(anchor)) {
        anchorViolations.push({ file: "workspace.html", missingAnchor: anchor });
      }
    }
  }

  const aboutHtml = htmlContents.get("about.html");
  if (aboutHtml !== undefined) {
    for (const anchor of ['<a class="about-home"', "</head>"]) {
      if (!aboutHtml.includes(anchor)) {
        anchorViolations.push({ file: "about.html", missingAnchor: anchor });
      }
    }
  }

  return { missingAssets, unresolvedImports, anchorViolations };
}

export function isMessageDictionaryPath(rel) {
  return rel === "workspace-messages-en.js" || /^(?:shared\/)?messages\/[a-z0-9-]+\.en\.js$/.test(rel);
}

function hasAnyExports(mod) {
  return Boolean(mod && (mod.exports.named.size > 0 || mod.exports.hasDefault || mod.exports.starReexports.length > 0));
}

function parseTestImportsAndUsage(source) {
  const tokens = tokenizeJs(source);
  let hasTestCall = false;
  for (let i = 0; i < tokens.length - 1; i++) {
    const t = tokens[i];
    if (t.type === "ident" && (t.value === "test" || t.value === "it") && tokens[i + 1]?.type === "punct" && tokens[i + 1].value === "(") {
      hasTestCall = true;
      break;
    }
  }

  const directImports = [];
  const excludedTokenIndices = new Set();
  const markRange = (start, end) => {
    for (let k = start; k <= end; k++) excludedTokenIndices.add(k);
  };

  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];
    if (t.type !== "ident" || t.value !== "import") continue;
    const next = tokens[i + 1];
    if (next?.type === "punct" && next.value === ".") continue;

    // Dynamic import("spec")
    if (next?.type === "punct" && next.value === "(") {
      if (tokens[i + 2]?.type === "string" && tokens[i + 3]?.type === "punct" && tokens[i + 3].value === ")") {
        const spec = decodeJsStringToken(tokens[i + 2]);
        let eqIdx = -1;
        if (tokens[i - 1]?.type === "ident" && tokens[i - 1].value === "await" && tokens[i - 2]?.type === "punct" && tokens[i - 2].value === "=") {
          eqIdx = i - 2;
        } else if (tokens[i - 1]?.type === "punct" && tokens[i - 1].value === "=") {
          eqIdx = i - 1;
        }
        const bindings = [];
        let declStart = i;
        if (eqIdx > 0) {
          let p = eqIdx - 1;
          if (tokens[p]?.type === "ident") {
            const local = tokens[p].value;
            if (tokens[p - 1]?.type === "ident" && ["const", "let", "var"].includes(tokens[p - 1].value)) {
              declStart = p - 1;
            } else {
              declStart = p;
            }
            bindings.push({ exported: "*", local });
          } else if (tokens[p]?.type === "punct" && tokens[p].value === "}") {
            let depth = 0;
            let openIdx = -1;
            for (let k = p; k >= 0; k--) {
              if (tokens[k].type === "punct" && tokens[k].value === "}") depth++;
              else if (tokens[k].type === "punct" && tokens[k].value === "{") {
                depth--;
                if (depth === 0) { openIdx = k; break; }
              }
            }
            if (openIdx >= 0) {
              declStart = tokens[openIdx - 1]?.type === "ident" && ["const", "let", "var"].includes(tokens[openIdx - 1].value)
                ? openIdx - 1
                : openIdx;
              let k = openIdx + 1;
              while (k < p) {
                if (tokens[k].type === "ident") {
                  const exported = tokens[k].value;
                  if (tokens[k + 1]?.type === "punct" && tokens[k + 1].value === ":" && tokens[k + 2]?.type === "ident") {
                    bindings.push({ exported, local: tokens[k + 2].value });
                    k += 3;
                    continue;
                  }
                  bindings.push({ exported, local: exported });
                }
                k++;
              }
            }
          }
        }
        markRange(declStart, i + 3);
        directImports.push({ specifier: spec, bindings, isSideEffectOnly: bindings.length === 0 });
        i = i + 3;
      }
      continue;
    }

    // Static import
    let j = i + 1;
    if (tokens[j]?.type === "string") {
      const spec = decodeJsStringToken(tokens[j]);
      markRange(i, j);
      directImports.push({ specifier: spec, bindings: [], isSideEffectOnly: true });
      i = j;
      continue;
    }
    const bindings = [];
    while (j < tokens.length && !(tokens[j].type === "ident" && tokens[j].value === "from") && !(tokens[j].type === "punct" && tokens[j].value === ";")) {
      if (tokens[j].type === "punct" && tokens[j].value === "{") {
        j++;
        while (j < tokens.length && !(tokens[j].type === "punct" && tokens[j].value === "}")) {
          if (tokens[j].type === "ident" && tokens[j].value !== "type") {
            const exported = tokens[j].value;
            if (tokens[j + 1]?.type === "ident" && tokens[j + 1].value === "as" && tokens[j + 2]?.type === "ident") {
              bindings.push({ exported, local: tokens[j + 2].value });
              j += 3;
            } else {
              bindings.push({ exported, local: exported });
              j++;
            }
          } else {
            j++;
          }
        }
        j++;
      } else if (tokens[j].type === "punct" && tokens[j].value === "*") {
        if (tokens[j + 1]?.type === "ident" && tokens[j + 1].value === "as" && tokens[j + 2]?.type === "ident") {
          bindings.push({ exported: "*", local: tokens[j + 2].value });
          j += 3;
        } else {
          j++;
        }
      } else if (tokens[j].type === "ident" && tokens[j].value !== "as" && tokens[j - 1]?.value !== "as") {
        bindings.push({ exported: "default", local: tokens[j].value });
        j++;
      } else {
        j++;
      }
    }
    if (tokens[j]?.type === "ident" && tokens[j].value === "from" && tokens[j + 1]?.type === "string") {
      const spec = decodeJsStringToken(tokens[j + 1]);
      markRange(i, j + 1);
      directImports.push({ specifier: spec, bindings, isSideEffectOnly: bindings.length === 0 });
      i = j + 1;
    }
  }

  const usedIdents = new Set();
  for (let i = 0; i < tokens.length; i++) {
    if (excludedTokenIndices.has(i)) continue;
    if (tokens[i].type === "ident") usedIdents.add(tokens[i].value);
  }
  return { hasTestCall, directImports, usedIdents };
}

export async function findDirectUnitCoverage(testsDir, webDir, baseline = {}) {
  const minPct = Number(baseline.min_direct_unit_coverage_pct ?? 85);
  const webModules = await loadJsModules(webDir);
  const totalModules = [...webModules.keys()].filter(rel => !isMessageDictionaryPath(rel)).sort();
  const logicalSet = new Set(totalModules);

  let entries;
  try {
    entries = await readdir(testsDir, { withFileTypes: true });
  } catch {
    entries = [];
  }
  const testFiles = entries
    .filter(e => e.isFile() && e.name.endsWith(".mjs") && e.name !== "frontend-architecture.test.mjs" && e.name !== "dom-fake.test.mjs")
    .map(e => e.name)
    .sort();

  const coveredSet = new Set();
  for (const fileName of testFiles) {
    const testPath = path.join(testsDir, fileName);
    const source = await readFile(testPath, "utf8");
    const parsed = parseTestImportsAndUsage(source);
    if (!parsed.hasTestCall) continue;

    for (const imp of parsed.directImports) {
      if (!imp.specifier || (!imp.specifier.startsWith("./") && !imp.specifier.startsWith("../"))) continue;
      const cleanSpec = imp.specifier.split(/[?#]/)[0];
      const absTarget = path.resolve(testsDir, cleanSpec);
      const relTarget = path.relative(webDir, absTarget).split(path.sep).join("/");
      if (!logicalSet.has(relTarget)) continue;
      const targetMod = webModules.get(relTarget);

      if (imp.isSideEffectOnly) {
        if (!hasAnyExports(targetMod)) {
          coveredSet.add(relTarget);
        }
        continue;
      }

      const validUsedBinding = imp.bindings.some(b => {
        if (!parsed.usedIdents.has(b.local)) return false;
        if (b.exported === "*") return hasAnyExports(targetMod);
        return moduleHasExport(webModules, relTarget, b.exported);
      });
      if (validUsedBinding) coveredSet.add(relTarget);
    }
  }

  const covered = totalModules.filter(rel => coveredSet.has(rel));
  const uncovered = totalModules.filter(rel => !coveredSet.has(rel));
  const coveragePct = totalModules.length === 0 ? 100 : (covered.length / totalModules.length) * 100;
  return {
    totalModules,
    covered,
    uncovered,
    coveragePct,
    minPct,
    passes: coveragePct >= minPct,
  };
}

export async function buildBaseline(webDir = WEB_DIR) {
  const modules = await loadJsModules(webDir);
  const cssFiles = await loadCssFiles(webDir);

  const dataTableJsFiles = {};
  const oversizedJsFiles = {};
  const oversizedJsFunctions = {};
  const fanoutExceptions = {};

  const entrypoints = ["workspace.js", "app/workspace.js", "gantt/gantt.js", "gantt/gantt-view.js"];
  const entrypointSet = new Set(entrypoints);

  for (const [rel, mod] of [...modules.entries()].sort((a, b) => a[0].localeCompare(b[0]))) {
    if (rel === "workspace-messages-en.js" || rel.endsWith(".en.js")) {
      if (mod.lines > DEFAULT_MAX_JS_FILE_LINES) dataTableJsFiles[rel] = mod.lines;
    } else if (mod.lines > DEFAULT_MAX_JS_FILE_LINES) {
      oversizedJsFiles[rel] = mod.lines;
    }
    for (const fn of mod.functions) {
      if (fn.lines > DEFAULT_MAX_JS_FUNCTION_LINES) {
        const key = `${rel}:${fn.qualname}`;
        oversizedJsFunctions[key] = Math.max(oversizedJsFunctions[key] || 0, fn.lines);
      }
    }
    const fanoutLimit = entrypointSet.has(rel) ? DEFAULT_MAX_ENTRYPOINT_FANOUT : DEFAULT_MAX_DOMAIN_FANOUT;
    if (mod.edges.size > fanoutLimit) {
      fanoutExceptions[rel] = mod.edges.size;
    }
  }

  const oversizedCssFiles = {};
  const rawHexCounts = {};

  for (const [rel, entry] of [...cssFiles.entries()].sort((a, b) => a[0].localeCompare(b[0]))) {
    if (entry.lines > DEFAULT_MAX_CSS_FILE_LINES) oversizedCssFiles[rel] = entry.lines;
    if (rel !== "tokens.css") {
      let total = 0;
      for (const rule of entry.rules) {
        const noUrls = rule.body.replace(/url\([^)]*\)/g, "");
        const m = noUrls.match(RAW_COLOR);
        if (m) total += m.length;
      }
      rawHexCounts[rel] = total;
    }
  }

  const sortObj = obj => Object.fromEntries(Object.keys(obj).sort().map(k => [k, obj[k]]));
  const uiPolish = cssFiles.get("ui-polish.css");

  return {
    schema_version: 1,
    max_js_file_lines: DEFAULT_MAX_JS_FILE_LINES,
    hard_max_js_file_lines: HARD_MAX_JS_FILE_LINES,
    max_js_function_lines: DEFAULT_MAX_JS_FUNCTION_LINES,
    max_css_file_lines: DEFAULT_MAX_CSS_FILE_LINES,
    max_entrypoint_fanout: DEFAULT_MAX_ENTRYPOINT_FANOUT,
    max_domain_fanout: DEFAULT_MAX_DOMAIN_FANOUT,
    min_direct_unit_coverage_pct: 85,
    max_innerhtml_files: 0,
    max_direct_fetch_files: 1,
    max_non_print_important_outside_hidden_reduced_motion: 0,
    max_print_important_decls: 19,
    max_non_print_important_decls: 4,
    allowed_innerhtml_files: [],
    allowed_fetch_files: ["shared/api.js"],
    leaf_primitive_files: [
      "shared/i18n.js",
      "shared/toast.js",
      "shared/theme.js",
      "shared/markdown-format.js",
      "shared/note-links.js",
    ],
    entrypoint_files: entrypoints,
    data_table_js_files: sortObj(dataTableJsFiles),
    oversized_js_files: sortObj(oversizedJsFiles),
    oversized_js_functions: sortObj(oversizedJsFunctions),
    oversized_css_files: sortObj(oversizedCssFiles),
    fanout_exceptions: sortObj(fanoutExceptions),
    raw_hex_counts: sortObj(rawHexCounts),
    ui_polish_max_lines: uiPolish ? uiPolish.lines : 0,
    ui_polish_max_rules: uiPolish ? uiPolish.rules.length : 0,
    ui_polish_cross_file_selectors: extractUiPolishCrossFileSelectors(cssFiles),
  };
}

async function loadBaseline(baselinePath = BASELINE_PATH) {
  return JSON.parse(await readFile(baselinePath, "utf8"));
}

// CLI baseline generator: `node tests/frontend-architecture.test.mjs --write-baseline`
if (process.argv.includes("--write-baseline")) {
  const generated = await buildBaseline(WEB_DIR);
  await writeFile(BASELINE_PATH, JSON.stringify(generated, null, 2) + "\n", "utf8");
  process.exit(0);
}

// --- Live Repository Architectural Ratchet Tests ---

test("module exports distinguish binding patterns from function arguments and initializer values", () => {
  const parsed = analyzeJsModule([
    "export const title = (id, unit) => f(id, unit);",
    "export const form = {id, label: uiText(name)};",
    "export const {row, field: renamed} = data, [start, end] = limits;",
  ].join("\n"));
  assert.deepEqual([...parsed.exports.named], ["title", "form", "row", "renamed", "start", "end"]);
});

test("UI code avoids dynamic execution and document parsing sinks", async () => {
  for (const [rel, mod] of await loadJsModules(WEB_DIR)) assert.deepEqual(mod.unsafeCalls, [], rel);
  const synthetic = analyzeJsModule('document.write(markup); new DOMParser(); eval(code); const text="eval(1)";');
  assert.deepEqual(synthetic.unsafeCalls.map(call => call.name), ["write", "DOMParser", "eval"]);
});

test("frontend JS module graph has 0 circular imports, 0 dynamic imports, 0 global writes, and restricted innerHTML/fetch", async () => {
  const baseline = await loadBaseline();
  const sccs = await findJsCircularImports(WEB_DIR);
  assert.deepEqual(sccs, [], `Circular JS imports detected: ${JSON.stringify(sccs)}`);

  const dynImports = await findDynamicImports(WEB_DIR);
  assert.deepEqual(dynImports, [], `Dynamic import() calls forbidden: ${JSON.stringify(dynImports)}`);

  const globalWrites = await findGlobalWrites(WEB_DIR);
  assert.deepEqual(globalWrites, [], `window.*/globalThis.* writes forbidden: ${JSON.stringify(globalWrites)}`);

  const innerHtml = await findInnerHtmlViolations(WEB_DIR, baseline);
  assert.deepEqual(innerHtml.disallowed, [], `New innerHTML usage forbidden: ${JSON.stringify(innerHtml.disallowed)}`);
  assert.equal(innerHtml.exceedsCount, false, `innerHTML file count ${innerHtml.matched.length} exceeds ${innerHtml.maxFiles}`);

  const directFetch = await findDirectFetchViolations(WEB_DIR, baseline);
  assert.deepEqual(directFetch.disallowed, [], `Direct fetch() outside allowed modules: ${JSON.stringify(directFetch.disallowed)}`);
  assert.equal(directFetch.exceedsCount, false, `Direct fetch() file count ${directFetch.matched.length} exceeds ${directFetch.maxFiles}`);

  const enAssets = await findForbiddenEnAssets(WEB_DIR);
  assert.deepEqual(enAssets, [], `Files forbidden inside second_brain/web/en/: ${JSON.stringify(enAssets)}`);
});

test("frontend JS/CSS files and JS functions respect size ratchets", async () => {
  const baseline = await loadBaseline();
  const { fileViolations, funcViolations } = await findJsSizeViolations(WEB_DIR, baseline);
  assert.deepEqual(fileViolations, [], `JS file size ratchet exceeded: ${JSON.stringify(fileViolations)}`);
  assert.deepEqual(funcViolations, [], `JS function size ratchet exceeded: ${JSON.stringify(funcViolations)}`);

  const cssViolations = await findCssSizeViolations(WEB_DIR, baseline);
  assert.deepEqual(cssViolations, [], `CSS file size ratchet exceeded: ${JSON.stringify(cssViolations)}`);
});

test("frontend layering and fan-out ratchets hold", async () => {
  const baseline = await loadBaseline();
  const { reverseWorkspaceImports, leafLayerViolations, fanoutViolations } = await findLayeringAndFanoutViolations(WEB_DIR, baseline);
  assert.deepEqual(reverseWorkspaceImports, [], `Domain modules must not import workspace.js: ${JSON.stringify(reverseWorkspaceImports)}`);
  assert.deepEqual(leafLayerViolations, [], `shared/ and leaf primitives must not import domain/app modules: ${JSON.stringify(leafLayerViolations)}`);
  assert.deepEqual(fanoutViolations, [], `Module fan-out ratchet exceeded: ${JSON.stringify(fanoutViolations)}`);
});

test("frontend CSS custom properties, !important, raw hex, dead CSS classes, and ui-polish.css ratchets hold", async () => {
  const baseline = await loadBaseline();
  const vars = await findCustomPropertyViolations(WEB_DIR);
  assert.deepEqual(vars.undefinedVars, [], `Undefined CSS custom properties: ${JSON.stringify(vars.undefinedVars)}`);
  assert.deepEqual(vars.unusedVars, [], `Unused CSS custom properties: ${JSON.stringify(vars.unusedVars)}`);

  const imp = await findImportantViolations(WEB_DIR, baseline);
  assert.deepEqual(imp.disallowed, [], `Non-print !important outside [hidden]/prefers-reduced-motion: ${JSON.stringify(imp.disallowed)}`);
  assert.equal(imp.exceedsPrint, false, `Print !important count ${imp.printImportantDecls} exceeds limit`);
  assert.equal(imp.exceedsNonPrint, false, `Non-print !important count ${imp.nonPrintImportantDecls} exceeds limit`);

  const hex = await findRawHexViolations(WEB_DIR, baseline);
  assert.deepEqual(hex.violations, [], `Raw hex literal count increased: ${JSON.stringify(hex.violations)}`);

  const deadClasses = await findDeadCssClasses(WEB_DIR, INTERFACES_WEB_DIR);
  assert.deepEqual(deadClasses.dead, [], `Dead CSS classes detected: ${JSON.stringify(deadClasses.dead)}`);

  const uiPolish = await findUiPolishViolations(WEB_DIR, baseline);
  assert.equal(uiPolish.exists, false, "ui-polish.css must remain deleted after Wave 2");
  assert.equal(uiPolish.lineViolation, null, `ui-polish.css line count exceeded: ${JSON.stringify(uiPolish.lineViolation)}`);
  assert.equal(uiPolish.ruleViolation, null, `ui-polish.css rule count exceeded: ${JSON.stringify(uiPolish.ruleViolation)}`);
  assert.deepEqual(uiPolish.newCrossFileSelectors, [], `New cross-file patch selectors in ui-polish.css forbidden: ${JSON.stringify(uiPolish.newCrossFileSelectors)}`);

  const cssFiles = await loadCssFiles(WEB_DIR);
  assert.equal(cssFiles.has("app.css"), false, "app.css must remain deleted after Wave 2");

  const darkThemeLeaks = await findUnscopedDarkThemeRules(WEB_DIR);
  assert.deepEqual(darkThemeLeaks, [], `Dark theme selectors must be scoped inside @media screen: ${JSON.stringify(darkThemeLeaks)}`);

  const cssLayout = await findCssConsolidationViolations(WEB_DIR);
  assert.equal(cssLayout.actualCount, CANONICAL_CSS_FILES.length, `Expected ${CANONICAL_CSS_FILES.length} CSS files, found ${cssLayout.actualCount}`);
  assert.deepEqual(cssLayout.extraCssFiles, [], `Unexpected CSS files: ${JSON.stringify(cssLayout.extraCssFiles)}`);
  assert.deepEqual(cssLayout.missingCssFiles, [], `Missing canonical CSS files: ${JSON.stringify(cssLayout.missingCssFiles)}`);
  assert.deepEqual(cssLayout.nonCanonicalBreakpoints, [], `Non-canonical @media width breakpoints: ${JSON.stringify(cssLayout.nonCanonicalBreakpoints)}`);
});

test("frontend unit tests directly cover >= 85% of logical web JS modules", async () => {
  const baseline = await loadBaseline();
  const cov = await findDirectUnitCoverage(TESTS_DIR, WEB_DIR, baseline);
  assert.ok(
    cov.coveragePct >= cov.minPct,
    `Direct JS module unit coverage ${cov.covered.length}/${cov.totalModules.length} (${cov.coveragePct.toFixed(1)}%) is below ${cov.minPct}%. Uncovered (${cov.uncovered.length}): ${cov.uncovered.join(", ")}`,
  );
});

test("frontend HTML assets, ESM exports, theme-init order, and backend anchors are in sync", async () => {
  const parity = await findAssetAndModuleParityViolations(WEB_DIR, INTERFACES_WEB_DIR);
  assert.deepEqual(parity.missingAssets, [], `Missing referenced CSS/JS assets: ${JSON.stringify(parity.missingAssets)}`);
  assert.deepEqual(parity.unresolvedImports, [], `Unresolved ESM imports or exports: ${JSON.stringify(parity.unresolvedImports)}`);
  assert.deepEqual(parity.anchorViolations, [], `HTML/backend anchor parity violations: ${JSON.stringify(parity.anchorViolations)}`);

  for (const rel of ["workspace.html", "about.html"]) {
    const html = await readFile(path.join(WEB_DIR, rel), "utf8");
    assert.ok(html.includes('<meta name="theme-color"'), `${rel} missing <meta name="theme-color">`);
    const themeIdx = html.indexOf('<script src="/theme-init.js"></script>');
    const linkIdx = html.indexOf('<link rel="stylesheet"');
    assert.ok(themeIdx >= 0 && linkIdx > themeIdx, `${rel} must load /theme-init.js before <link rel="stylesheet">`);
  }
  for (const pyRel of ["intake_web.py", "guide_web.py"]) {
    const pySrc = await readFile(path.join(INTERFACES_WEB_DIR, pyRel), "utf8");
    assert.ok(pySrc.includes('<meta name="theme-color"'), `${pyRel} missing <meta name="theme-color">`);
    const themeIdx = pySrc.indexOf('<script src="/theme-init.js"></script>');
    const linkIdx = pySrc.indexOf('<link rel="stylesheet"');
    assert.ok(themeIdx >= 0 && linkIdx > themeIdx, `${pyRel} must emit /theme-init.js before <link rel="stylesheet">`);
  }
});

// --- Synthetic Negative Unit Tests (Isolated mkdtemp Fixtures) ---

async function withTempFrontend(files, fn) {
  const root = await mkdtemp(path.join(os.tmpdir(), "sb-fe-arch-"));
  const webDir = path.join(root, "web");
  const pyDir = path.join(root, "interfaces_web");
  await mkdir(webDir, { recursive: true });
  await mkdir(pyDir, { recursive: true });
  try {
    for (const [rel, content] of Object.entries(files)) {
      const target = rel.startsWith("py/") ? path.join(pyDir, rel.slice(3)) : path.join(webDir, rel);
      await mkdir(path.dirname(target), { recursive: true });
      await writeFile(target, content, "utf8");
    }
    return await fn(webDir, pyDir);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

test("ratchet rejects synthetic JS cycles, dynamic imports, global writes, innerHTML, fetch, and en/ assets", async () => {
  const emptyBaseline = {
    allowed_innerhtml_files: [],
    allowed_fetch_files: [],
    max_innerhtml_files: 0,
    max_direct_fetch_files: 0,
  };
  await withTempFrontend(
    {
      "a.js": 'import "./b.js"; export const a = 1;\n',
      "b.js": 'import "./a.js"; export const b = 2;\n',
      "bad.js": [
        'const mod = await import("./a.js");',
        "window.myGlobal = 1;",
        "globalThis.other += 2;",
        "delete window.foo;",
        "Object.assign(window, { x: 1 });",
        "Object.defineProperty(globalThis, 'y', { value: 2 });",
        'function plot(row, window) { return window.start + row; }',
        'document.body.innerHTML = "<b>hi</b>";',
        'fetch("/api/test");',
      ].join("\n"),
      "en/extra.js": "export const bad = true;\n",
      "en/extra.css": ".bad { color: red; }\n",
      "en/extra.html": "<!doctype html><html></html>\n",
    },
    async webDir => {
      const sccs = await findJsCircularImports(webDir);
      assert.deepEqual(sccs, [["a.js", "b.js"]]);

      const dyn = await findDynamicImports(webDir);
      assert.equal(dyn.length, 1);

      const writes = await findGlobalWrites(webDir);
      assert.equal(writes.length, 5, `Expected 5 global writes (ignoring local param window): ${JSON.stringify(writes)}`);

      const ih = await findInnerHtmlViolations(webDir, emptyBaseline);
      assert.deepEqual(ih.disallowed, ["bad.js"]);

      const ft = await findDirectFetchViolations(webDir, emptyBaseline);
      assert.deepEqual(ft.disallowed, ["bad.js"]);

      const enAssets = await findForbiddenEnAssets(webDir);
      assert.deepEqual(enAssets, ["en/extra.css", "en/extra.html", "en/extra.js"]);
    },
  );
});

test("ratchet rejects synthetic oversized JS/CSS files, oversized functions, layering violations, and excess fan-out", async () => {
  const baseline = {
    max_js_file_lines: 500,
    hard_max_js_file_lines: 650,
    max_js_function_lines: 150,
    max_css_file_lines: 450,
    max_entrypoint_fanout: 12,
    max_domain_fanout: 8,
    oversized_js_files: { "mono.js": 510 },
    oversized_js_functions: {},
    oversized_css_files: {},
    fanout_exceptions: {},
    leaf_primitive_files: ["toast.js"],
  };
  const bigJs = Array.from({ length: 501 }, (_, idx) => `export const x${idx} = ${idx};`).join("\n") + "\n";
  const bigMono = Array.from({ length: 511 }, (_, idx) => `export const m${idx} = ${idx};`).join("\n") + "\n";
  const bigFnBody = Array.from({ length: 150 }, (_, idx) => `  const v${idx} = ${idx};`).join("\n");
  const bigFn = `export function tooLong() {\n${bigFnBody}\n  return 1;\n}\n`;
  const templateFiller = Array.from({ length: 147 }, (_, idx) => `line ${idx}`).join("\n");
  const bigTemplateFn = [
    "export function tooLongWithTemplate(x) {",
    `  const tpl = \`head\n${templateFiller}\n\${x}\ntail\`;`,
    "  return tpl;",
    "}",
  ].join("\n") + "\n";
  const bigCss = Array.from({ length: 451 }, (_, idx) => `.c${idx} { margin: ${idx}px; }`).join("\n") + "\n";

  const extraImports = Array.from({ length: 9 }, (_, i) => `import "./d${i}.js";`).join("\n");
  const extraFiles = Object.fromEntries(Array.from({ length: 9 }, (_, i) => [`d${i}.js`, `export const d${i} = ${i};\n`]));

  await withTempFrontend(
    {
      ...extraFiles,
      "big.js": bigJs,
      "mono.js": bigMono,
      "fn.js": bigFn,
      "tpl-fn.js": bigTemplateFn,
      "big.css": bigCss,
      "workspace.js": "export const ws = 1;\n",
      "domain.js": `import "./workspace.js";\n${extraImports}\n`,
      "toast.js": 'import "./domain.js";\n',
      "shared/util.js": 'import "../domain.js";\n',
    },
    async webDir => {
      const { fileViolations, funcViolations } = await findJsSizeViolations(webDir, baseline);
      assert.deepEqual(fileViolations.map(v => v.file).sort(), ["big.js", "mono.js"]);
      assert.deepEqual(
        funcViolations.map(v => v.key).sort(),
        ["fn.js:tooLong", "tpl-fn.js:tooLongWithTemplate"],
      );

      const cssViolations = await findCssSizeViolations(webDir, baseline);
      assert.deepEqual(cssViolations.map(v => v.file), ["big.css"]);

      const layers = await findLayeringAndFanoutViolations(webDir, baseline);
      assert.deepEqual(layers.reverseWorkspaceImports, [{ caller: "domain.js", target: "workspace.js" }]);
      assert.deepEqual(
        layers.leafLayerViolations.map(v => v.caller).sort(),
        ["shared/util.js", "toast.js"],
      );
      assert.deepEqual(layers.fanoutViolations, [{ file: "domain.js", fanout: 10, limit: 8 }]);
    },
  );
});

test("ratchet rejects synthetic CSS custom property defects, !important, raw hex, dead CSS classes (no prefix wildcards), ui-polish patches, and asset/anchor drift", async () => {
  const baseline = {
    max_non_print_important_outside_hidden_reduced_motion: 0,
    max_print_important_decls: 19,
    max_non_print_important_decls: 4,
    raw_hex_counts: { "style.css": 1 },
    ui_polish_max_lines: 5,
    ui_polish_max_rules: 1,
    ui_polish_cross_file_selectors: [".btn"],
  };
  await withTempFrontend(
    {
      "style.css": [
        ":root { --unused-token: #112233; --used-token: #445566; }",
        ".btn { color: var(--used-token); background: var(--missing-token); border-color: #778899; }",
        ".btn-bad { color: red !important; }",
        "[hidden] { display: none !important; }",
        ".okr-form [hidden] { display: none !important; }",
        "[hidden] .child { color: red !important; }",
        ".gantt-dead-probe { display: block; }",
        ':root[data-resolved-theme="dark"] .btn { color: #ffffff; }',
      ].join("\n"),
      "ui-polish.css": [
        ".btn { color: #000000; }",
        ".gantt-dead-probe { color: #111111; }",
      ].join("\n"),
      "app.js": [
        'import { missingSymbol } from "./lib.js";',
        'export const el = "btn btn-bad child okr-form";',
      ].join("\n"),
      "lib.js": "export const presentSymbol = 1;\n",
      "common.en.js": "export const ok = true;\n",
      "workspace.html": '<!doctype html><html><head><link rel="stylesheet" href="/missing.css"></head><body></body></html>',
      "about.html": '<!doctype html><html><head></head><body></body></html>',
      "py/intake_web.py": 'CSS = "/nonexistent.css"\nJS_OK = "/common.en.js"\nJS_BAD = "/missing.en.js"\n',
    },
    async (webDir, pyDir) => {
      const vars = await findCustomPropertyViolations(webDir);
      assert.deepEqual(vars.undefinedVars, ["--missing-token"]);
      assert.deepEqual(vars.unusedVars, ["--unused-token"]);

      const imp = await findImportantViolations(webDir, baseline);
      assert.equal(imp.exceedsOutside, true);
      assert.deepEqual(
        imp.disallowed.map(d => d.header),
        [".btn-bad", "[hidden] .child"],
      );

      const hex = await findRawHexViolations(webDir, baseline);
      assert.deepEqual(hex.violations.map(v => v.file), ["style.css", "ui-polish.css"]);

      const dead = await findDeadCssClasses(webDir, pyDir);
      assert.deepEqual(dead.dead.map(d => d.className), ["gantt-dead-probe"]);

      const darkLeaks = await findUnscopedDarkThemeRules(webDir);
      assert.deepEqual(darkLeaks.map(d => d.header), [':root[data-resolved-theme="dark"] .btn']);

      const uiPolish = await findUiPolishViolations(webDir, baseline);
      assert.ok(uiPolish.ruleViolation);
      assert.deepEqual(uiPolish.newCrossFileSelectors, [".gantt-dead-probe"]);

      const parity = await findAssetAndModuleParityViolations(webDir, pyDir);
      assert.deepEqual(
        parity.missingAssets.map(m => m.asset).sort(),
        ["/missing.css", "/missing.en.js", "/nonexistent.css"],
      );
      assert.equal(parity.unresolvedImports[0].reason, "missing_named_export");
      assert.ok(parity.anchorViolations.length >= 3);

      const cssLayout = await findCssConsolidationViolations(webDir);
      assert.deepEqual(cssLayout.extraCssFiles, ["style.css", "ui-polish.css"]);
      assert.deepEqual(cssLayout.missingCssFiles, CANONICAL_CSS_FILES);
    },
  );
});

test("ratchet rejects non-canonical @media width breakpoints while allowing canonical widths and non-width queries", async () => {
  await withTempFrontend(
    {
      ...Object.fromEntries(CANONICAL_CSS_FILES.map(f => [f, "body { margin: 0; }\n"])),
      "small.js": 'window.matchMedia?.("(max-width: 600px)");',
      "base.css": [
        ".keycap { background: rgba(255,255,255,.18); }",
        "@media (max-width: 480px) { .a { color: red; } }",
        "@media (min-width: 681px) { .b { color: red; } }",
        "@media (max-width: 650px) { .c { color: red; } }",
        "@media (min-width: 1000px) { .d { color: red; } }",
        "@media (max-height: 590px) { .e { color: red; } }",
        "@media (prefers-reduced-motion: reduce) { .f { transition: none; } }",
      ].join("\n"),
    },
    async webDir => {
      const cssLayout = await findCssConsolidationViolations(webDir);
      assert.deepEqual((await findRawHexViolations(webDir, {})).violations, [{file:"base.css", count:1, limit:0}]);
      assert.deepEqual(cssLayout.extraCssFiles, []);
      assert.deepEqual(cssLayout.missingCssFiles, []);
      assert.deepEqual(
        cssLayout.nonCanonicalBreakpoints.map(b => `${b.kind}:${b.value}`),
        ["max-width:650px", "min-width:1000px", "max-width:600px"],
      );
    },
  );
});

test("ratchet rejects <85% unit coverage, transitive web imports, unused/side-effect imports of exported modules, non-message .en.js exclusions, and testless helpers", async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), "sb-fe-cov-"));
  const webDir = path.join(root, "web");
  const testsDir = path.join(root, "tests");
  await mkdir(path.join(webDir, "messages"), { recursive: true });
  await mkdir(testsDir, { recursive: true });
  try {
    await writeFile(path.join(webDir, "messages", "common.en.js"), "export const common = {};\n", "utf8");
    await writeFile(path.join(webDir, "evil.en.js"), "export function evil() { return 1; }\n", "utf8");
    await writeFile(path.join(webDir, "used.js"), "export function usedFn() { return 1; }\n", "utf8");
    await writeFile(path.join(webDir, "unused.js"), "export function unusedFn() { return 2; }\n", "utf8");
    await writeFile(path.join(webDir, "side-with-export.js"), "export function exportedFn() { return 3; }\n", "utf8");
    await writeFile(path.join(webDir, "transitive.js"), "export function transFn() { return 4; }\n", "utf8");
    await writeFile(path.join(webDir, "entry.js"), 'import { transFn } from "./transitive.js";\nexport function run() { return transFn(); }\n', "utf8");
    await writeFile(path.join(webDir, "iife.js"), "document.documentElement.dataset.ready = '1';\n", "utf8");
    await writeFile(path.join(webDir, "helper-only.js"), "export function helperOnly() { return 5; }\n", "utf8");

    await writeFile(
      path.join(testsDir, "unit.test.mjs"),
      [
        'import test from "node:test";',
        'import assert from "node:assert/strict";',
        'import { usedFn } from "../web/used.js";',
        'import { unusedFn } from "../web/unused.js";',
        'import "../web/side-with-export.js";',
        'import { run } from "../web/entry.js";',
        'await import("../web/iife.js?case=1");',
        'test("genuine checks", () => {',
        '  assert.equal(usedFn() + run(), 5);',
        '});',
      ].join("\n") + "\n",
      "utf8",
    );
    await writeFile(
      path.join(testsDir, "not-a-test.mjs"),
      [
        'import { helperOnly } from "../web/helper-only.js";',
        'export const v = helperOnly();',
      ].join("\n") + "\n",
      "utf8",
    );

    const cov = await findDirectUnitCoverage(testsDir, webDir, { min_direct_unit_coverage_pct: 85 });
    assert.equal(cov.totalModules.length, 8, `evil.en.js must not be excluded; messages/common.en.js must be excluded: ${cov.totalModules.join(", ")}`);
    assert.deepEqual(cov.covered, ["entry.js", "iife.js", "used.js"]);
    assert.deepEqual(cov.uncovered, ["evil.en.js", "helper-only.js", "side-with-export.js", "transitive.js", "unused.js"]);
    assert.equal(cov.passes, false);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
