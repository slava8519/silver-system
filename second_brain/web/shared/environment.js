import {markdownLines} from "./report-document.js";
import {link, node} from "./dom.js";
import {uiText} from "./i18n.js";

// A reserved alias is meaningful only on a note with one unambiguous role.
export const ENVIRONMENT_MARKER = "environment/v1";
export const ANALYSIS_MARKER = "analysis/v1";
export const SOURCE_KEY_PATTERN = "[A-Za-z0-9][A-Za-z0-9._\\-]{0,95}";

// Match core.markdown_sections.prose_lines. The renderer handles HTML comments,
// but an Obsidian comment can contain HTML delimiters (and vice versa). Strip
// both in one pass, respecting literal code and escapes. Preserve fenced examples
// for the reader, or leave empty lines in their place when matching source rows.
export function referenceText(body, {keepFences = false} = {}) {
  if (!body.includes("%%") && !body.includes("<!--")) return body;
  const token = /(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)|\\[\\<%`]|(<!--|%%)/g;
  let fence = "", closer = "";
  return body.split(/\r\n?|\n/).map(line => {
    if (!closer) {
      const delimiter = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
      if (fence) {
        if (delimiter?.[1].startsWith(fence) && !delimiter[2].trim()) fence = "";
        return keepFences ? line : "";
      }
      if (delimiter && (delimiter[1][0] !== "`" || !delimiter[2].includes("`"))) {
        fence = delimiter[1];
        return keepFences ? line : "";
      }
    }
    let visible = "";
    while (line) {
      if (closer) {
        const end = line.indexOf(closer);
        if (end < 0) break;
        line = line.slice(end + closer.length);
        closer = "";
      } else {
        if (!line.includes("%%") && !line.includes("<!--")) { visible += line; break; }
        token.lastIndex = 0;
        let opening;
        while ((opening = token.exec(line)) && !opening[2]) { /* literal code or escape */ }
        if (!opening) { visible += line; break; }
        visible += line.slice(0, opening.index);
        line = line.slice(token.lastIndex);
        closer = opening[2] === "%%" ? "%%" : "-->";
      }
    }
    // Remaining openers are literal. Prevent a second pass in markdownLines.
    return visible.replaceAll("<!--", "&lt;!--");
  }).join("\n");
}

// Only visible declarations directly inside the sources section can be selected.
// Backend keys, including an explicit empty list, take precedence on saved cards.
export function directSourceLines(text) {
  const direct = [];
  for (const {kind, text:line} of markdownLines(referenceText(text || ""))) {
    if (kind === "heading") break;
    direct.push(kind === "text" ? line : "");
  }
  return direct;
}

// Match core.environment_notes without widening the ASCII key alphabet.
// The gap before a copied label may be a tab or any Unicode space separator.
const keySpace = "[\t \u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]";
const declaration = new RegExp("^[-*][ \\t]+(?:mcp:[ \\t]+(" + SOURCE_KEY_PATTERN +
  ")(?=" + keySpace + "|$)|(" + SOURCE_KEY_PATTERN + "-lab)" + keySpace + "+—" + keySpace + "+)", "i");
const mcpDeclaration = new RegExp("^[-*][ \\t]+mcp:[ \\t]+(" + SOURCE_KEY_PATTERN + ")(?=" + keySpace + "|$)", "i");

// read_lines counts these as breaks inside a single Markdown row.
export function hasSourceBreak(line) {
  return /[\v\f\x1c-\x1e\x85\u2028\u2029]/.test(line);
}

export function sourceKeys(text) {
  const keys = new Set();
  for (const line of directSourceLines(text)) {
    if (hasSourceBreak(line)) continue;
    const match = declaration.exec(line);
    const key = match?.[1] || match?.[2];
    if (key && key.length <= 96) keys.add(key);
  }
  return [...keys];
}

export function environmentKeys(info) {
  return info?.sourceKeys ?? sourceKeys(info?.sections?.sources);
}

export function mcpSourceKeys(info) {
  if (!info) return [];
  const allowed = Array.isArray(info.sourceKeys) ? new Set(info.sourceKeys) : null;
  if (allowed && allowed.size === 0) return [];
  const text = info.sections?.sources;
  if (typeof text === "string") {
    const keys = new Set();
    for (const line of directSourceLines(text)) {
      if (hasSourceBreak(line)) continue;
      const match = mcpDeclaration.exec(line);
      const key = match?.[1];
      if (key && key.length >= 1 && key.length <= 64 && (!allowed || allowed.has(key))) {
        keys.add(key);
      }
    }
    return [...keys];
  }
  return (info.sourceKeys || []).filter(k => typeof k === "string" && k.length >= 1 && k.length <= 64 && !/-lab$/i.test(k));
}

function hasRole(record, marker, other) {
  return record?.type === "note" && Array.isArray(record.aliases) &&
    record.aliases.includes(marker) && !record.aliases.includes(other);
}

export function isEnvironment(record) {
  return hasRole(record, ENVIRONMENT_MARKER, ANALYSIS_MARKER);
}

export function isAnalysis(record) {
  return hasRole(record, ANALYSIS_MARKER, ENVIRONMENT_MARKER);
}

export function userAliases(record) {
  const aliases = Array.isArray(record?.aliases) ? record.aliases : [];
  if (!isEnvironment(record) && !isAnalysis(record)) return aliases;
  return aliases.filter(alias => alias !== ENVIRONMENT_MARKER && alias !== ANALYSIS_MARKER);
}

/** @param {string} [direction] @param {{q?: string, page?: string | number, id?: string}} [options] */
export function environmentsURL(direction = "", {q, page, id} = {}) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries({direction, q, page, id})) {
    if (value) params.set(key, String(value));
  }
  return "#environments" + (params.size ? "?" + params : "");
}

export function environmentNav(current) {
  const nav = node("nav", "env-tabs environment-nav");
  nav.setAttribute("aria-label", uiText("Окружения"));
  const catalog = link(uiText("Все окружения"), environmentsURL(), "env-tab");
  const connections = link(uiText("Подключения"), "#gateway", "env-tab");
  (current === "gateway" ? connections : catalog).setAttribute("aria-current", "page");
  nav.append(catalog, connections);
  return nav;
}

export function newEnvironmentURL(direction = "", project = "") {
  const params = new URLSearchParams();
  if (direction) params.set("direction", direction);
  if (project) params.set("project", project);
  return "#new/environment" + (params.size ? "?" + params : "");
}
