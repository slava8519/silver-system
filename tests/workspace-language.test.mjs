import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtemp, mkdir, readdir, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

// A tab chooses its language before importing any workspace modules.
globalThis.document = { documentElement: { lang: "en" } };
const { uiText, uiLocale, enMessages, guideURL } = await import("../second_brain/web/shared/i18n.js");
const { scheduleState, dayOf, progressText } = await import("../second_brain/web/gantt/gantt-axis.js");
const { formatMarkdown } = await import("../second_brain/web/shared/markdown-format.js");
const { reportRequestText } = await import("../second_brain/web/reports/reports.js");
const { quantity } = await import("../second_brain/web/gantt/gantt-okr-values.js");
const { kindPrefix } = await import("../second_brain/web/gantt/gantt-tree.js");
const { batchViews } = await import("../second_brain/web/intake/batch.js");
const { installDOM, makeUI } = await import("./helpers/dom-fake.mjs");

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, "..");
const WEB_DIR = path.join(REPO_ROOT, "second_brain", "web");
const SECOND_BRAIN_DIR = path.join(REPO_ROOT, "second_brain");
const INTERFACES_WEB_DIR = path.join(REPO_ROOT, "second_brain", "interfaces", "web");
const WEB_MESSAGES_PATH = path.join(REPO_ROOT, "second_brain", "web-messages.en.json");

export const INDIRECT_SERVER_MESSAGE_ALLOWLIST = new Set([
  // vault/ops_common.py verify_source_revision_guard constructs suffix/dot dynamically
  "Файл-основание изменился или удалён.",
  "Не удалось проверить файл-основание.",
  "Файл-основание изменился или удалён: {0}",
  "Не удалось проверить файл-основание: {0}",
]);

export const INDIRECT_MESSAGE_ALLOWLIST = new Set([
  // relation-map-source.js (relationCaptions -> uiText(value))
  "Задачи и вехи",
  "Проекты направления",
  "Заметки направления",
  "Работы направления",
  "Направление проекта",
  "Включён в планы",
  "Направление заметки",
  "В направлении",
  "В проекте",
  "Входит в планы",
  "Работы плана",
  "Работы на момент закрытия",
  "Проекты на момент закрытия",
  "В снимках закрытых планов",
  "Действующие и закрытые планы",
  "Относится к направлению",
  "В этом направлении",
  "В снимке плана",
  "Работа включена в план",
]);

async function walkJsFiles(dir) {
  const results = [];
  async function visit(current) {
    const entries = await readdir(current, { withFileTypes: true });
    entries.sort((a, b) => a.name.localeCompare(b.name));
    for (const entry of entries) {
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) {
        await visit(full);
      } else if (entry.isFile() && entry.name.endsWith(".js")) {
        if (entry.name.endsWith(".en.js")) continue;
        results.push({ rel: path.relative(dir, full).split(path.sep).join("/"), full });
      }
    }
  }
  await visit(dir);
  return results;
}

function decodeJsStringLiteral(literal) {
  if (literal.startsWith('"')) {
    return JSON.parse(literal);
  }
  const inner = literal.slice(1, -1);
  return inner.replace(/\\(\r\n|\n|\r|x[0-9a-fA-F]{2}|u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|.)/g, (_, esc) => {
    if (esc === "\r\n" || esc === "\n" || esc === "\r") return "";
    if (esc === "n") return "\n";
    if (esc === "r") return "\r";
    if (esc === "t") return "\t";
    if (esc === "b") return "\b";
    if (esc === "f") return "\f";
    if (esc === "v") return "\v";
    if (esc === "0") return "\0";
    if (esc.startsWith("x")) return String.fromCharCode(parseInt(esc.slice(1), 16));
    if (esc.startsWith("u{")) return String.fromCodePoint(parseInt(esc.slice(2, -1), 16));
    if (esc.startsWith("u")) return String.fromCharCode(parseInt(esc.slice(1), 16));
    return esc;
  });
}

export async function checkWorkspaceMessages(webDir, messages, allowlist = INDIRECT_MESSAGE_ALLOWLIST) {
  const jsFiles = await walkJsFiles(webDir);
  const directKeys = new Set();
  const missingKeys = [];
  const allSources = [];

  for (const { rel, full } of jsFiles) {
    const source = await readFile(full, "utf8");
    allSources.push(source);
    for (const [, literal] of source.matchAll(/\buiText\(\s*("(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*')\s*\)/g)) {
      const key = decodeJsStringLiteral(literal);
      directKeys.add(key);
      if (!Object.hasOwn(messages, key)) {
        missingKeys.push({ file: rel, key });
      }
    }
  }

  const combinedSource = allSources.join("\n");
  const invalidAllowlistKeys = [];
  for (const key of allowlist) {
    if (!Object.hasOwn(messages, key)) {
      invalidAllowlistKeys.push({ key, reason: "missing_in_messages" });
    } else if (directKeys.has(key)) {
      invalidAllowlistKeys.push({ key, reason: "already_direct_key" });
    } else if (!combinedSource.includes(JSON.stringify(key))) {
      invalidAllowlistKeys.push({ key, reason: "missing_literal_in_js" });
    }
  }

  const deadKeys = Object.keys(messages).filter(k => !directKeys.has(k) && !allowlist.has(k));

  const badTranslations = [];
  for (const [key, value] of Object.entries(messages)) {
    if (!value.trim() || /[а-яё]/i.test(value)) {
      badTranslations.push({ key, reason: "empty_or_cyrillic" });
    } else if (value.match(/^\s*/)[0] !== key.match(/^\s*/)[0] || value.match(/\s*$/)[0] !== key.match(/\s*$/)[0]) {
      badTranslations.push({ key, reason: "whitespace_mismatch" });
    }
  }

  return {
    scannedFiles: jsFiles.length,
    directKeys,
    missingKeys,
    invalidAllowlistKeys,
    deadKeys,
    badTranslations,
  };
}

// --- Zero-dependency Python diagnostic extractor & translator (mirrors test_interface_language.py & web_language.py) ---

function escapeRegex(str) {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function compileDiagnostics(entries) {
  const slotRe = /(\{\d+\})/;
  const patterns = [];
  for (const [template, translation] of Object.entries(entries)) {
    const parts = template.split(slotRe);
    if (parts.length > 1) {
      const regexSrc = parts
        .map(p => (/^\{\d+\}$/.test(p) ? "([\\s\\S]*?)" : escapeRegex(p)))
        .join("");
      patterns.push({
        prefix: parts[0],
        pattern: new RegExp(`^${regexSrc}$`),
        regexLen: regexSrc.length,
        translation,
      });
    }
  }
  patterns.sort((a, b) => (b.prefix.length - a.prefix.length) || (b.regexLen - a.regexLen));
  return { entries, patterns };
}

export function translateDiagnostic(message, compiled) {
  if (!message || !/[А-Яа-яЁё]/.test(message)) return message;
  if (Object.hasOwn(compiled.entries, message)) return compiled.entries[message];
  if (message.length < 4000) {
    for (const { prefix, pattern, translation } of compiled.patterns) {
      if (message.startsWith(prefix)) {
        const matched = pattern.exec(message);
        if (matched) {
          return translation.replace(/\{(\d+)\}/g, (_, idx) => matched[Number(idx) + 1] ?? "");
        }
      }
    }
  }
  return message;
}

function decodePythonStringBody(raw, isRaw, isFString, slotMarker = "sample") {
  let out = "";
  let i = 0;
  while (i < raw.length) {
    if (isFString && raw[i] === "{") {
      if (raw[i + 1] === "{") {
        out += "{";
        i += 2;
        continue;
      }
      // Consume interpolated expression {...} respecting nested braces and strings
      i++;
      let depth = 1;
      while (i < raw.length && depth > 0) {
        const c = raw[i];
        if (c === '"' || c === "'") {
          const q = c;
          i++;
          while (i < raw.length) {
            if (raw[i] === "\\") { i += 2; continue; }
            if (raw[i] === q) { i++; break; }
            i++;
          }
          continue;
        }
        if (c === "{") depth++;
        else if (c === "}") depth--;
        i++;
      }
      out += slotMarker;
      continue;
    }
    if (isFString && raw[i] === "}" && raw[i + 1] === "}") {
      out += "}";
      i += 2;
      continue;
    }
    if (!isRaw && raw[i] === "\\") {
      const next = raw[i + 1];
      if (next === undefined) { out += "\\"; i++; continue; }
      if (next === "\n") { i += 2; continue; }
      if (next === "n") { out += "\n"; i += 2; continue; }
      if (next === "t") { out += "\t"; i += 2; continue; }
      if (next === "r") { out += "\r"; i += 2; continue; }
      if (next === "\\" || next === '"' || next === "'") { out += next; i += 2; continue; }
      out += "\\" + next;
      i += 2;
      continue;
    }
    out += raw[i];
    i++;
  }
  return out;
}

function tokenizePython(source, slotMarker = "sample") {
  const rawTokens = [];
  let line = 1;
  let i = 0;
  let parenDepth = 0;
  const len = source.length;

  while (i < len) {
    const ch = source[i];
    if (ch === " " || ch === "\t" || ch === "\r" || ch === "\f") { i++; continue; }
    if (ch === "\n") { line++; i++; continue; }
    if (ch === "\\" && source[i + 1] === "\n") { line++; i += 2; continue; }
    if (ch === "#") {
      while (i < len && source[i] !== "\n") i++;
      continue;
    }

    // String prefix + quote
    const prefixMatch = /^([fFrRuUbB]{0,2})("""|'''|"|')/.exec(source.slice(i, i + 5));
    if (prefixMatch) {
      const prefix = prefixMatch[1].toLowerCase();
      const quote = prefixMatch[2];
      const startLine = line;
      const isRaw = prefix.includes("r");
      const isFString = prefix.includes("f");
      i += prefixMatch[0].length;
      let body = "";
      while (i < len) {
        if (quote.length === 3) {
          if (source.startsWith(quote, i)) { i += 3; break; }
          if (source[i] === "\n") line++;
          if (!isRaw && source[i] === "\\" && i + 1 < len) {
            if (source[i + 1] === "\n") line++;
            body += source[i] + source[i + 1];
            i += 2;
            continue;
          }
          body += source[i];
          i++;
        } else {
          if (source[i] === quote) { i++; break; }
          if (source[i] === "\n") { line++; break; }
          if (!isRaw && source[i] === "\\" && i + 1 < len) {
            if (source[i + 1] === "\n") line++;
            body += source[i] + source[i + 1];
            i += 2;
            continue;
          }
          body += source[i];
          i++;
        }
      }
      rawTokens.push({
        type: "string",
        value: decodePythonStringBody(body, isRaw, isFString, slotMarker),
        line: startLine,
        endLine: line,
        parenDepth,
      });
      continue;
    }

    if (/[a-zA-Z_]/.test(ch)) {
      const startLine = line;
      let val = "";
      while (i < len && /[a-zA-Z0-9_]/.test(source[i])) { val += source[i]; i++; }
      rawTokens.push({ type: "ident", value: val, line: startLine, endLine: line, parenDepth });
      continue;
    }

    if (/[0-9]/.test(ch)) {
      const startLine = line;
      let val = "";
      while (i < len && /[0-9a-fA-FxXoObB._]/.test(source[i])) { val += source[i]; i++; }
      rawTokens.push({ type: "number", value: val, line: startLine, endLine: line, parenDepth });
      continue;
    }

    if (ch === "(" || ch === "[" || ch === "{") parenDepth++;
    else if ((ch === ")" || ch === "]" || ch === "}") && parenDepth > 0) parenDepth--;

    const two = source.slice(i, i + 2);
    if (["==", "!=", "<=", ">=", "->", "**", "//", ":="].includes(two)) {
      rawTokens.push({ type: "punct", value: two, line, endLine: line, parenDepth });
      i += 2;
      continue;
    }

    rawTokens.push({ type: "punct", value: ch, line, endLine: line, parenDepth });
    i++;
  }

  // Coalesce adjacent Python string literals
  const tokens = [];
  for (const tok of rawTokens) {
    const prev = tokens[tokens.length - 1];
    if (
      tok.type === "string" &&
      prev?.type === "string" &&
      (tok.parenDepth > 0 || tok.line === prev.endLine)
    ) {
      prev.value += tok.value;
      prev.endLine = tok.endLine;
    } else {
      tokens.push(tok);
    }
  }
  return tokens;
}

function findPyMatching(tokens, openIdx, openCh, closeCh) {
  let depth = 0;
  for (let i = openIdx; i < tokens.length; i++) {
    if (tokens[i].type === "punct" && tokens[i].value === openCh) depth++;
    else if (tokens[i].type === "punct" && tokens[i].value === closeCh) {
      depth--;
      if (depth === 0) return i;
    }
  }
  return -1;
}

export function extractPythonDiagnosticStrings(source) {
  const tokens = tokenizePython(source);
  const cyrillicRe = /[А-Яа-яЁё]/;
  const results = [];

  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];

    // 1. raise Exc(...)
    if (t.type === "ident" && t.value === "raise") {
      let j = i + 1;
      while (tokens[j]?.type === "ident") {
        j++;
        if (tokens[j]?.type === "punct" && tokens[j].value === ".") j++;
        else break;
      }
      if (tokens[j]?.type === "punct" && tokens[j].value === "(") {
        const closeIdx = findPyMatching(tokens, j, "(", ")");
        if (closeIdx !== -1) {
          let k = j + 1;
          while (k < closeIdx) {
            if (tokens[k].type === "string" && (tokens[k + 1]?.value === "," || tokens[k + 1]?.value === ")")) {
              if (cyrillicRe.test(tokens[k].value)) {
                results.push({ line: tokens[k].line, value: tokens[k].value, context: "raise" });
              }
              k++;
              continue;
            }
            // Skip nested call/collection expressions and keyword args
            if (tokens[k].type === "punct" && tokens[k].value === "(") {
              const inner = findPyMatching(tokens, k, "(", ")");
              k = inner === -1 ? k + 1 : inner + 1;
            } else if (tokens[k].type === "punct" && tokens[k].value === "{") {
              const inner = findPyMatching(tokens, k, "{", "}");
              k = inner === -1 ? k + 1 : inner + 1;
            } else if (tokens[k].type === "punct" && tokens[k].value === "[") {
              const inner = findPyMatching(tokens, k, "[", "]");
              k = inner === -1 ? k + 1 : inner + 1;
            } else {
              k++;
            }
          }
        }
      }
      continue;
    }

    // 2. closed_message=...
    if (
      t.type === "ident" &&
      t.value === "closed_message" &&
      tokens[i + 1]?.type === "punct" &&
      tokens[i + 1].value === "=" &&
      tokens[i + 2]?.type === "string"
    ) {
      if (cyrillicRe.test(tokens[i + 2].value)) {
        results.push({ line: tokens[i + 2].line, value: tokens[i + 2].value, context: "closed_message" });
      }
      continue;
    }

    // 3. ..._send(..., {"error": ...})
    if (
      t.type === "ident" &&
      t.value === "_send" &&
      tokens[i - 1]?.type === "punct" &&
      tokens[i - 1].value === "." &&
      tokens[i + 1]?.type === "punct" &&
      tokens[i + 1].value === "("
    ) {
      const closeCall = findPyMatching(tokens, i + 1, "(", ")");
      if (closeCall !== -1) {
        for (let k = i + 2; k < closeCall; k++) {
          if (tokens[k].type === "punct" && tokens[k].value === "{") {
            const closeDict = findPyMatching(tokens, k, "{", "}");
            if (closeDict === -1) continue;
            // Scan top-level entries inside dict
            let d = k + 1;
            while (d < closeDict) {
              if (
                tokens[d].type === "string" &&
                tokens[d].value === "error" &&
                tokens[d + 1]?.type === "punct" &&
                tokens[d + 1].value === ":" &&
                tokens[d + 2]?.type === "string"
              ) {
                if (cyrillicRe.test(tokens[d + 2].value)) {
                  results.push({ line: tokens[d + 2].line, value: tokens[d + 2].value, context: "_send.error" });
                }
                d += 3;
                continue;
              }
              if (tokens[d].type === "punct" && ["(", "{", "["].includes(tokens[d].value)) {
                const closeChar = tokens[d].value === "(" ? ")" : tokens[d].value === "{" ? "}" : "]";
                const inner = findPyMatching(tokens, d, tokens[d].value, closeChar);
                d = inner === -1 ? d + 1 : inner + 1;
              } else {
                d++;
              }
            }
          }
        }
      }
      continue;
    }

    // 4. ["weeklyReviewError"] = ...
    if (
      t.type === "punct" &&
      t.value === "[" &&
      tokens[i + 1]?.type === "string" &&
      tokens[i + 1].value === "weeklyReviewError" &&
      tokens[i + 2]?.type === "punct" &&
      tokens[i + 2].value === "]" &&
      tokens[i + 3]?.type === "punct" &&
      tokens[i + 3].value === "=" &&
      tokens[i + 4]?.type === "string"
    ) {
      if (cyrillicRe.test(tokens[i + 4].value)) {
        results.push({ line: tokens[i + 4].line, value: tokens[i + 4].value, context: "weeklyReviewError" });
      }
    }
  }

  return results;
}

export async function checkServerErrorParity(interfacesWebDir, messagesPath) {
  const entries = JSON.parse(await readFile(messagesPath, "utf8"));
  const compiled = compileDiagnostics(entries);
  const pyFiles = (await readdir(interfacesWebDir)).filter(f => f.endsWith(".py")).sort();
  const missing = [];
  let extractedCount = 0;

  for (const pyName of pyFiles) {
    const source = await readFile(path.join(interfacesWebDir, pyName), "utf8");
    const items = extractPythonDiagnosticStrings(source);
    extractedCount += items.length;
    for (const item of items) {
      const translated = translateDiagnostic(item.value, compiled);
      if (/[А-Яа-яЁё]/.test(translated)) {
        missing.push(`${pyName}:${item.line} (${item.context}): ${JSON.stringify(item.value)} -> ${JSON.stringify(translated)}`);
      }
    }
  }
  return { extractedCount, missing };
}

async function walkPyFiles(dir) {
  const results = [];
  async function visit(current) {
    const entries = await readdir(current, { withFileTypes: true });
    entries.sort((a, b) => a.name.localeCompare(b.name));
    for (const entry of entries) {
      if (entry.name === "__pycache__") continue;
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) {
        await visit(full);
      } else if (entry.isFile() && entry.name.endsWith(".py")) {
        results.push(full);
      }
    }
  }
  await visit(dir);
  return results;
}

export async function findDeadServerMessages(secondBrainDir, messages, allowlist = INDIRECT_SERVER_MESSAGE_ALLOWLIST) {
  const pyFiles = await walkPyFiles(secondBrainDir);
  const exactStrings = new Set();
  const templates = new Set();
  const allSources = [];

  for (const pyPath of pyFiles) {
    const source = await readFile(pyPath, "utf8");
    allSources.push(source);
    const tokens = tokenizePython(source, "\x00");
    for (let i = 0; i < tokens.length; i++) {
      const tok = tokens[i];
      if (tok.type !== "string") continue;
      if (tok.value.includes("\x00")) templates.add(tok.value);
      else exactStrings.add(tok.value);
      if (tokens[i + 1]?.type === "punct" && tokens[i + 1].value === "+") {
        let joined = tok.value;
        let k = i + 1;
        while (tokens[k]?.type === "punct" && tokens[k].value === "+") {
          k++;
          if (tokens[k]?.type === "string" && tokens[k + 1]?.value !== "." && tokens[k + 1]?.value !== "[") {
            joined += tokens[k].value;
            k++;
          } else {
            let depth = 0;
            while (k < tokens.length) {
              const val = tokens[k].value;
              if (tokens[k].type === "punct" && (val === "(" || val === "[" || val === "{")) depth++;
              else if (tokens[k].type === "punct" && (val === ")" || val === "]" || val === "}")) {
                if (depth === 0) break;
                depth--;
              } else if (depth === 0 && tokens[k].type === "punct" && (val === "+" || val === "," || val === ";")) {
                break;
              } else if (depth === 0 && tokens[k].line > tokens[k - 1].endLine && tokens[k].parenDepth === 0) {
                break;
              }
              k++;
            }
            joined += "\x00";
          }
        }
        if (joined.includes("\x00")) templates.add(joined);
      }
    }
  }

  const invalidAllowlistKeys = [];
  for (const key of allowlist) {
    if (!Object.hasOwn(messages, key)) {
      invalidAllowlistKeys.push({ key, reason: "missing_in_messages" });
    } else if (exactStrings.has(key)) {
      invalidAllowlistKeys.push({ key, reason: "already_direct_key" });
    }
  }

  const slotRe = /(\{\d+\})/;
  const deadKeys = [];
  for (const key of Object.keys(messages)) {
    if (allowlist.has(key) || exactStrings.has(key)) continue;
    const parts = key.split(slotRe);
    if (parts.length > 1) {
      const regexSrc = parts.map(p => (/^\{\d+\}$/.test(p) ? "[\\s\\S]*?" : escapeRegex(p))).join("");
      const rx = new RegExp(`^${regexSrc}$`);
      let matched = false;
      for (const tpl of templates) {
        if (rx.test(tpl)) {
          matched = true;
          break;
        }
      }
      if (!matched) {
        for (const ex of exactStrings) {
          if (rx.test(ex)) {
            matched = true;
            break;
          }
        }
      }
      if (matched) continue;
    }
    deadKeys.push(key);
  }

  return { scannedFiles: pyFiles.length, invalidAllowlistKeys, deadKeys };
}

// --- Tests ---

test("English workspace formats measurements and dates while preserving recorded statuses", () => {
  assert.equal(uiLocale, "en-US");
  assert.equal(uiText("Направление"), "Area");
  assert.equal(guideURL("project-activity", "проектная-деятельность"), "/guide?page=guide&lang=en#project-activity");
  assert.equal(guideURL("relationship-map"), "/guide?page=guide&lang=en#relationship-map");
  assert.equal(progressText(12.5), "12.5%");
  assert.equal(quantity(1.25, "литра"), "1.25 литра");
  assert.equal(progressText(0.0001), "<0.01%");
  assert.deepEqual(
    scheduleState({
      status: "закрыто",
      terminalState: { kind: "closed", source: "status", text: "Статус в карточке · закрыто", rawStatus: "закрыто" },
    }, dayOf("2026-03-16")),
    { kind: "closed", text: "Status in card · закрыто" },
  );
  assert.deepEqual(scheduleState({ status: "В обсуждении" }, dayOf("2026-03-16")), { kind: "", text: "" });
  assert.equal(kindPrefix("KR", "Key result 12"), "");
  assert.equal(kindPrefix("KR", "Ключевой результат 12"), "");
  assert.equal(kindPrefix("Objective", "Objective 12"), "");
});

test("English editor placeholders and prompts leave the selected text and vault evidence verbatim", () => {
  assert.equal(formatMarkdown("bold", "", 0, 0).replacement, "**text**");
  const ownerText = "Сохранить";
  assert.equal(formatMarkdown("bold", ownerText, 0, ownerText.length).replacement, "**Сохранить**");
  const draft = reportRequestText({ root: "/Vault/Материалы" }, {
    template: { id: "owner", title: ownerText, body: "" }, title: ownerText, body: "Карточка",
    sources: [{ path: "Notes/Русский.md", line: 8, quote: "Следующий шаг", claim: "Личное" }],
  });
  assert.match(draft, /Template “Сохранить”, ID owner/);
  assert.match(draft, /Owner’s text\nКарточка/);
  assert.match(draft, /Notes\/Русский.md · line 8\nQuotation: Следующий шаг\nClaim: Личное/);
  assert.ok(draft.endsWith("/Vault/Материалы"));
});

test("all marked workspace copy has an English entry with 0 dead keys across recursive web JS", async () => {
  const report = await checkWorkspaceMessages(WEB_DIR, enMessages, INDIRECT_MESSAGE_ALLOWLIST);
  assert.deepEqual(report.missingKeys, [], `Missing enMessages keys: ${JSON.stringify(report.missingKeys)}`);
  assert.deepEqual(report.invalidAllowlistKeys, [], `Invalid allowlist entries: ${JSON.stringify(report.invalidAllowlistKeys)}`);
  assert.deepEqual(report.deadKeys, [], `Dead enMessages keys found: ${JSON.stringify(report.deadKeys)}`);
  assert.deepEqual(report.badTranslations, [], `Invalid enMessages translations: ${JSON.stringify(report.badTranslations)}`);

  const ruPage = await readFile(path.join(WEB_DIR, "workspace.html"), "utf8");
  assert.match(ruPage, /<html lang="ru">/);
  const enPage = execFileSync(
    "python3",
    [
      "-c",
      [
        "from pathlib import Path",
        "from second_brain.interfaces.web import intake_web, web_language",
        "web_dir = Path('second_brain/web').resolve()",
        "raw = (web_dir / 'workspace.html').read_text(encoding='utf-8')",
        "print(web_language.translate_html('workspace.html', raw, 'en'), end='')",
        "resp, lang = intake_web.resolve_static_response(web_dir, '/en/workspace.html', '/en/workspace.html', None, language='ru')",
        "assert resp is not None and resp[0] == 200 and lang == 'en'",
        "assert 'src=\"/en/workspace.js\"' in resp[1].decode('utf-8')",
      ].join("; "),
    ],
    { cwd: REPO_ROOT, encoding: "utf8" },
  );
  assert.match(enPage, /<html lang="en">/);
  assert.match(enPage, /href="#content">Skip to content/);
  assert.match(enPage, /aria-label="Second Brain — vault overview"/);
  assert.match(enPage, /aria-controls="workspace-nav"/);
  assert.doesNotMatch(enPage, /[а-яё]/i);
});

test("shared/messages/*.en.js partitions enMessages disjointly with 0 intra-file or cross-file duplicates", async () => {
  const messagesDir = path.join(WEB_DIR, "shared", "messages");
  const files = (await readdir(messagesDir)).filter(f => f.endsWith(".en.js")).sort();
  assert.deepEqual(files, [
    "common.en.js",
    "context-gate.en.js",
    "environment-editor.en.js",
    "environment.en.js",
    "gantt-okr.en.js",
    "gantt.en.js",
    "gateway.en.js",
    "glossary-triage.en.js",
    "index.en.js",
    "intake-people.en.js",
    "overview-map.en.js",
    "personalization.en.js",
    "plan-edits.en.js",
    "reports.en.js",
  ]);
  const seenGlobal = new Map();
  const intraDuplicates = [];
  const crossCollisions = [];
  for (const file of files) {
    const full = path.join(messagesDir, file);
    const source = await readFile(full, "utf8");
    const seenLocal = new Set();
    for (const line of source.split("\n")) {
      const m = /^\s*("(?:\\[\s\S]|[^"\\])*")\s*:\s*"(?:\\[\s\S]|[^"\\])*"\s*,?\s*$/.exec(line);
      if (!m) continue;
      const key = JSON.parse(m[1]);
      if (seenLocal.has(key)) intraDuplicates.push({ file, key });
      seenLocal.add(key);
      if (seenGlobal.has(key)) crossCollisions.push({ key, files: [seenGlobal.get(key), file] });
      else seenGlobal.set(key, file);
    }
  }
  assert.deepEqual(intraDuplicates, [], `Intra-file duplicate keys: ${JSON.stringify(intraDuplicates)}`);
  assert.deepEqual(crossCollisions, [], `Cross-file key collisions: ${JSON.stringify(crossCollisions)}`);
  assert.deepEqual([...seenGlobal.keys()].sort(), Object.keys(enMessages).sort());
});

test("web adapter server diagnostics have complete English parity in web-messages.en.json", async () => {
  const parity = await checkServerErrorParity(INTERFACES_WEB_DIR, WEB_MESSAGES_PATH);
  assert.ok(parity.extractedCount >= 83, `Expected >= 83 extracted Python diagnostic strings, got ${parity.extractedCount}`);
  assert.deepEqual(parity.missing, [], `Untranslated server diagnostics:\n${parity.missing.join("\n")}`);

  const messages = JSON.parse(await readFile(WEB_MESSAGES_PATH, "utf8"));
  const duplicateCrossCatalog = Object.keys(messages).filter(k => Object.hasOwn(enMessages, k)).sort();
  assert.deepEqual(
    duplicateCrossCatalog,
    [],
    `Keys duplicated across web-messages.en.json and shared/messages/*.en.js: ${JSON.stringify(duplicateCrossCatalog)}`,
  );
  const deadReport = await findDeadServerMessages(SECOND_BRAIN_DIR, messages, INDIRECT_SERVER_MESSAGE_ALLOWLIST);
  assert.ok(deadReport.scannedFiles >= 50, `Expected >= 50 Python modules scanned, got ${deadReport.scannedFiles}`);
  assert.deepEqual(deadReport.invalidAllowlistKeys, [], `Invalid server allowlist keys: ${JSON.stringify(deadReport.invalidAllowlistKeys)}`);
  assert.deepEqual(deadReport.deadKeys, [], `Dead web-messages.en.json keys:\n${deadReport.deadKeys.join("\n")}`);
});

test("i18n guardrails reject synthetic unused enMessages keys and missing server error translations", async () => {
  const tmpRoot = await mkdtemp(path.join(os.tmpdir(), "sb-i18n-guard-"));
  try {
    const webDir = path.join(tmpRoot, "web");
    const subDir = path.join(webDir, "sub");
    const pyDir = path.join(tmpRoot, "py");
    await mkdir(subDir, { recursive: true });
    await mkdir(pyDir, { recursive: true });

    await writeFile(path.join(webDir, "main.js"), 'uiText("Привет");\n', "utf8");
    await writeFile(path.join(subDir, "nested.js"), 'uiText("Отсутствует");\nuiText(\'Missing\');\n', "utf8");

    const messages = {
      "Привет": "Hello",
      "Мёртвый ключ": "Dead key",
    };
    const msgReport = await checkWorkspaceMessages(webDir, messages, new Set());
    assert.deepEqual(msgReport.missingKeys, [
      { file: "sub/nested.js", key: "Отсутствует" },
      { file: "sub/nested.js", key: "Missing" },
    ]);
    assert.deepEqual(msgReport.deadKeys, ["Мёртвый ключ"]);

    const msgJsonPath = path.join(tmpRoot, "web-messages.en.json");
    await writeFile(msgJsonPath, JSON.stringify({ "Переведённая ошибка": "Translated error" }), "utf8");
    await writeFile(
      path.join(pyDir, "handler.py"),
      [
        'def handle():',
        '    raise ValueError("Непереведённая ошибка")',
        '    self._send(400, {"error": f"Непереведённая f-ошибка {x}"})',
        '    closed_message="Закрыто без перевода"',
        '    out["weeklyReviewError"] = "Ошибка обзора без перевода"',
        '    ok = ("Переведённая ошибка")',
        '    raise RuntimeError("Переведённая ошибка")',
      ].join("\n"),
      "utf8",
    );

    const pyReport = await checkServerErrorParity(pyDir, msgJsonPath);
    assert.equal(pyReport.extractedCount, 5);
    assert.equal(pyReport.missing.length, 4);

    const deadServer = await findDeadServerMessages(pyDir, {
      "Переведённая ошибка": "Translated error",
      "Мёртвая ошибка сервера": "Dead server error",
    }, new Set());
    assert.deepEqual(deadServer.deadKeys, ["Мёртвая ошибка сервера"]);
  } finally {
    await rm(tmpRoot, { recursive: true, force: true });
  }
});

test("English localization renders technical triage, source_restricted, retryStopped, and structured responses", async () => {
  const { doc, cleanup } = installDOM();
  try {
    const api = async endpoint => {
      if (endpoint.startsWith("inbox/triage")) {
        return {
          items: [
            {
              id: "t1", path: "Inbox/a.md", line: 2, revision: "r1", status: "open",
              triageKind: "technical", reasonCode: "source_restricted", retryable: false,
              reason: "The source or excerpt is unavailable due to visibility restrictions.",
            },
            {
              id: "t2", path: "Inbox/b.md", line: 5, revision: "r2", status: "open",
              triageKind: "technical", reasonCode: "invalid_quote", retryable: false, retryStopped: true,
              reason: "The quotation does not match the original line.",
            },
          ],
          total: 2,
          truncated: false,
        };
      }
      if (endpoint.startsWith("inbox/rules")) {
        return {
          items: [{
            direction: "d1", title: "IT", revision: "rev-1", instructions: "Rules",
            project_fields: ["event"], direction_fields: [], person_visibilities: ["shared"],
            allow_zero_without_data: false,
          }],
          total: 1,
          truncated: false,
        };
      }
      return {};
    };
    const view = doc.createElement("div");
    doc.body.append(view);
    await batchViews(makeUI(doc, { api })).page(view, "V", "triage", new URLSearchParams());
    const text = view.textAll();
    assert.match(text, /Technical check by AI/);
    assert.match(text, /source_restricted/);
    assert.match(text, /Automatic retry is not possible\. No owner clarification is needed\./);
    assert.match(text, /Retries stopped after repeated failures\. Ask AI to review the step\./);
    assert.equal(view.querySelector("form.batch-answer"), null);

    view.replaceChildren();
    await batchViews(makeUI(doc, { api })).page(view, "V", "rules", new URLSearchParams());
    const rulesText = view.textAll();
    assert.match(rulesText, /0% progress without data/);
    assert.match(rulesText, /Not allowed/);
    assert.match(rulesText, /Allow 0% progress without work data/);
  } finally {
    cleanup();
  }

  const pyResult = execFileSync(
    "python3",
    [
      "-c",
      [
        "import json",
        "from second_brain.interfaces.web import web_language",
        "triage = web_language.english_response('/api/inbox/triage', {'items': [" +
        "{'id': 't1', 'triageKind': 'technical', 'reasonCode': 'source_restricted', 'retryable': False, 'reason': 'Источник или фрагмент недоступен по ограничениям видимости.'}," +
        "{'id': 't1b', 'triageKind': 'technical', 'reasonCode': 'source_pending', 'retryable': True, 'reason': 'Дополнительное основание #1 (строка 25) временно заблокировано незавершённым действием q0 (triage, шаг 1). Повторите после его завершения.'}," +
        "{'id': 't2', 'reasonCode': 'invalid_quote', 'retryable': False, 'retryStopped': True, 'reason': 'Цитата не совпадает со строкой оригинала.'}," +
        "{'id': 'q1', 'triageKind': 'owner_question', 'reasonCode': None, 'retryable': False, 'reason': 'Кто заказчик?'}" +
        "]})",
        "draft = web_language.english_response('/api/drafts/diff', {" +
        "'warnings': [{'itemId': 'w1', 'kind': 'warning', 'status': 'open', 'title': '[скрыто]'}, {'itemId': 'w2', 'kind': 'warning', 'status': 'open', 'title': 'Источник требует сверки'}]," +
        "'reviewItems': [" +
        "{'itemId': 'r1', 'itemKind': 'technical', 'status': 'open', 'title': 'Техническая проверка: Цитата не совпадает со строкой оригинала.', 'details': {'triageKind': 'technical', 'reasonCode': 'invalid_quote', 'retryStopped': True}}," +
        "{'itemId': 'r2', 'itemKind': 'warning', 'status': 'open', 'title': 'Кто заказчик?', 'details': {'triageKind': 'owner_question'}}" +
        "]})",
        "plan = web_language.english_response('/api/plan', {'items': [{'id': 'task-1', 'status': 'закрыто', 'statusGroup': 'done', 'terminalState': {'kind': 'closed', 'source': 'status', 'text': 'Статус в карточке · закрыто', 'rawStatus': 'закрыто'}}]})",
        "print(json.dumps({'triage': triage, 'draft': draft, 'plan': plan}, ensure_ascii=False))",
      ].join("; "),
    ],
    { cwd: REPO_ROOT, encoding: "utf8" },
  );
  const parsed = JSON.parse(pyResult);
  assert.equal(parsed.triage.items[0].reason, "The source or excerpt is unavailable due to visibility restrictions.");
  assert.equal(
    parsed.triage.items[1].reason,
    "Additional source #1 (line 25) is temporarily blocked by unfinished action q0 (triage, step 1). Retry after it completes.",
  );
  assert.equal(parsed.triage.items[2].reason, "The quotation does not match the original line.");
  assert.equal(parsed.triage.items[3].reason, "Кто заказчик?");
  assert.equal(parsed.draft.warnings[0].title, "[redacted]");
  assert.equal(parsed.draft.warnings[1].title, "Source requires review");
  assert.equal(parsed.draft.reviewItems[0].title, "Technical check: The quotation does not match the original line.");
  assert.equal(parsed.draft.reviewItems[1].title, "Кто заказчик?");
  assert.equal(parsed.plan.items[0].terminalState.text, "Status in card · закрыто");
});
