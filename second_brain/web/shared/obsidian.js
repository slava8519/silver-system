/**
 * Build an `obsidian://open?...` URL by absolute path or `{vault, file}` pair.
 * @param {{path?: string, root?: string, vault?: string, file?: string, subpath?: string}} [options]
 * @returns {string}
 */
export function obsidianOpenUrl({path = "", root = "", vault = "", file = "", subpath = ""} = {}) {
  if (vault && file) {
    return "obsidian://open?" + new URLSearchParams({vault, file: file + (subpath || "")});
  }
  const fullPath = (root ? root + "/" : "") + path + (subpath || "");
  return "obsidian://open?" + new URLSearchParams({path: fullPath});
}
