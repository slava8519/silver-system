// A reserved alias is meaningful only on a note with one unambiguous role.
export const ENVIRONMENT_MARKER = "environment/v1";
export const ANALYSIS_MARKER = "analysis/v1";
export const SOURCE_KEY_PATTERN = "[A-Za-z0-9][A-Za-z0-9._\\-]*";

// These are display hints, never a list of authorised tools. Also recognise
// the original lab's unprefixed keys without treating arbitrary prose as MCP.
export function sourceKeys(text) {
  const keys = new Set();
  const pattern = new RegExp("^\\s*[-*]\\s+(?:mcp:\\s*(" + SOURCE_KEY_PATTERN +
    ")(?=\\s|$)|(" + SOURCE_KEY_PATTERN + "-lab)\\s+—\\s+)", "i");
  for (const line of (text || "").split("\n")) {
    const match = pattern.exec(line);
    if (match) keys.add(match[1] || match[2]);
  }
  return [...keys];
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

export function environmentsURL(direction = "") {
  const params = new URLSearchParams({type: "note", view: "environments"});
  if (direction) params.set("direction", direction);
  return "#records?" + params;
}

export function newEnvironmentURL(direction = "", project = "") {
  const params = new URLSearchParams();
  if (direction) params.set("direction", direction);
  if (project) params.set("project", project);
  return "#new/environment" + (params.size ? "?" + params : "");
}
