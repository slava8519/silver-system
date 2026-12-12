import {markdownLines} from "../shared/report-document.js";

// Fixed note headings are independent of the language in which an existing card is opened.
const environment = {
  purpose: ["Назначение", "Purpose"], scope: ["Границы", "Scope"], objects: ["Объекты", "Objects"],
  sources: ["Источники", "Sources"], matching: ["Сопоставление", "Matching"],
  verification: ["Связи и проверка", "Links and verification"]
};
const analysis = {
  question: ["Вопрос", "Question"], conclusion: ["Вывод", "Conclusion"], evidence: ["Основания", "Evidence"],
  limitations: ["Ограничения", "Limitations"], next: ["Следующая проверка", "Next check"], links: ["Связи", "Links"]
};

export function noteTemplate(isAnalysis, english, relation = "") {
  const headings = Object.values(isAnalysis ? analysis : environment);
  return headings.map(pair => "## " + pair[Number(english)]).join("\n\n") + "\n" + (relation ? relation + "\n" : "");
}

// Match core.markdown_sections.prose_lines. The renderer handles HTML comments,
// but an Obsidian comment can contain HTML delimiters (and vice versa). Strip
// both in one pass for validation only, respecting literal code and escapes.
function referenceText(body) {
  if (!body.includes("%%") && !body.includes("<!--")) return body;
  const token = /(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)|\\[\\<%`]|(<!--|%%)/g;
  let fence = "", closer = "";
  return body.split(/\r\n?|\n/).map(line => {
    if (!closer) {
      const delimiter = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
      if (fence) {
        if (delimiter?.[1].startsWith(fence) && !delimiter[2].trim()) fence = "";
        return "";
      }
      if (delimiter && (delimiter[1][0] !== "`" || !delimiter[2].includes("`"))) {
        fence = delimiter[1];
        return "";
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

// A manual draft can contain additional headings, comments or code examples.
// Validate the one explicit link independently of structured editing eligibility.
export function analysisReference(body) {
  let active = false, seen = false, id = null;
  for (const {kind, level, text} of markdownLines(referenceText(body))) {
    if (kind === "heading") {
      active = level === 2 && analysis.links.some(name => name.toLowerCase() === text.toLowerCase());
      if (active && seen) return null;
      if (active) seen = true;
    } else if (active && kind === "text" && text.startsWith("- environment:")) {
      const match = /^- environment:[ \t]+([^\s\[\]]+)(?:[ \t]+\[[^\]]+\]\([^\s()]+\))?[ \t]*$/.exec(text);
      if (id || !match) return null;
      id = match[1];
    }
  }
  return id;
}

// Only expose fields where the boundaries are unambiguous. Preserve every untouched
// slice, including extra blank lines, Markdown line breaks and the final newline.
export function noteSections(body, isAnalysis, {allowExtra = false} = {}) {
  if (/^ {0,3}(?:```|~~~|#\s)|<!--|%%/m.test(body)) return null;
  const labels = isAnalysis ? analysis : environment;
  const matches = [...body.matchAll(/^##[ \t]+([^\n]*)$/gm)];
  const first = matches[0]?.[1].toLowerCase();
  const lang = labels[isAnalysis ? "question" : "purpose"].findIndex(name => name.toLowerCase() === first);
  if (lang < 0 || matches[0].index !== 0) return null;
  const sections = new Map();
  for (const [i, match] of matches.entries()) {
    const heading = match[1].toLowerCase();
    const key = Object.keys(labels).find(key => labels[key][lang].toLowerCase() === heading);
    if (!key && allowExtra) continue;
    if (!key || sections.has(key)) return null;
    const start = match.index + match[0].length;
    const block = body.slice(start, matches[i + 1]?.index);
    const value = block.replace(/^\n/, "").replace(/\n+$/, "");
    sections.set(key, {start, end: start + (value ? value.length + 1 : 0), value, index: match.index});
  }
  if (Object.keys(labels).some(key => key !== "objects" && !sections.has(key))) return null;
  return {
    get: key => sections.get(key)?.value ?? "",
    update(changes) {
      const patches = [];
      for (const [key, value] of Object.entries(changes)) {
        const part = sections.get(key);
        if (part && part.value !== value) {
          patches.push({...part, text: value ? "\n" + value : ""});
        } else if (!part && key === "objects" && value) {
          // Older environment notes have five headings. Add the sixth only on an explicit edit.
          const index = sections.get("sources").index;
          patches.push({start: index, end: index, text: "## " + labels.objects[lang] + "\n" + value + "\n\n"});
        }
      }
      let next = body;
      for (const {start, end, text} of patches.sort((a, b) => b.start - a.start)) {
        next = next.slice(0, start) + text + next.slice(end);
      }
      return next;
    }
  };
}

// A changed section can be applied to the newly read file only if it was untouched there.
// The latest file supplies the heading order, optional sections, language and spacing.
export function mergeNoteSections(base, draft, current, isAnalysis) {
  const [before, ours, theirs] = [base, draft, current].map(body => noteSections(body, isAnalysis, {allowExtra:true}));
  if (!before || !ours || !theirs) return null;
  const changes = {};
  for (const key of Object.keys(isAnalysis ? analysis : environment)) {
    if (before.get(key) === ours.get(key)) continue;
    if (before.get(key) !== theirs.get(key) && ours.get(key) !== theirs.get(key)) return null;
    changes[key] = ours.get(key);
  }
  // Manual changes to separators, headings or extra blocks also require explicit review.
  return before.update(changes) === draft ? theirs.update(changes) : null;
}

export function noteLink(path, target, line) {
  const folder = path.split("/").slice(0, -1), parts = target.path.split("/");
  while (folder.length && folder[0] === parts[0]) { folder.shift(); parts.shift(); }
  const url = "../".repeat(folder.length) + parts.map(part =>
    encodeURIComponent(part).replaceAll("(", "%28").replaceAll(")", "%29")).join("/");
  const label = target.title.replaceAll("[", "［").replaceAll("]", "］").replace(/[\r\n\\]/g, " ");
  const fragment = line ? "#L" + line + "@" + target.revision : "";
  return "[" + label + "](" + url + fragment + ")";
}

export function relationLine(kind, path, target) {
  return "- " + kind + ": " + target.id + " " + noteLink(path, target);
}
