// Markdown destinations are relative to the task card, including cards in subfolders.
export function localNote(cardPath, href, {wiki = false} = {}) {
  const hash = href.indexOf("#");
  const relative = hash < 0 ? href : href.slice(0, hash);
  let subpath;
  if (hash >= 0) {
    try { subpath = wiki ? href.slice(hash) : decodeURIComponent(href.slice(hash)); } catch { return null; }
    if (/[\u0000-\u001f\u007f]/.test(subpath)) return null;
    if (subpath === "#") subpath = undefined;
  }
  if (!relative) return subpath ? {path: cardPath, subpath} : null;
  if (/^(?:\/|[a-z][\w+.-]*:)/i.test(relative) || relative.includes("?")) return null;
  const wikiPath = wiki && relative.includes("/") && !relative.startsWith("./") && !relative.startsWith("../");
  const parts = wikiPath ? [] : cardPath.split("/").slice(0, -1);
  for (const raw of relative.split("/")) {
    let part;
    try { part = wiki ? raw : decodeURIComponent(raw); } catch { return null; }
    if (part === ".") continue;
    if (part === "..") {
      if (raw !== ".." || !parts.length) return null;
      parts.pop();
    } else {
      if (!part || part.startsWith(".") || /[\\/#:\u0000-\u001f\u007f]/.test(part)) return null;
      parts.push(part);
    }
  }
  const filename = parts.at(-1) || "";
  // A dotted title such as “Weekly Digest 08.06.26” can still be an extensionless note.
  const attachment = /\.(?:pdf|png|jpe?g|gif|bmp|webp|avif|svg|tiff?|heic|mp[34]|m4[av]|mov|ogg|ogv|webm|wav|flac)$/i.test(filename)
    || (parts[0] === "Sources" && parts[1] === "Attachments" && /\.[^.]+$/.test(filename));
  if (attachment && !/\.md$/i.test(filename)) return {path:parts.join("/"), subpath, attachment:true};
  if (wiki && parts.length && !/\.md$/i.test(filename)) parts[parts.length - 1] += ".md";
  return /\.md$/i.test(parts.at(-1) || "") ? {path: parts.join("/"), subpath} : null;
}

export function planSourceLink(ui, label, kind, id, member) {
  const params = new URLSearchParams({kind, member});
  const a = ui.link(label, "/source/" + encodeURIComponent(id) + "?" + params + "#cited-line", "text-link");
  a.target = "_blank";
  a.rel = "noopener";
  return a;
}

