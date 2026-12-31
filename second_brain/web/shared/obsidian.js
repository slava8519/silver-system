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

/**
 * Return a link factory that opens vault-relative Markdown paths in Obsidian.
 * @param {{link: (text: string, href: string, className?: string) => HTMLElement}} ui
 * @param {string} root
 * @returns {(name: string, path: string, source?: unknown, line?: unknown, subpath?: string) => HTMLElement}
 */
export function cardLinks(ui, root) {
  return function markdownLink(name, path, source, line, subpath) {
    return ui.link(name, obsidianOpenUrl({root, path, subpath}), "text-link");
  };
}
