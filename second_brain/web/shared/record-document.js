import {uiText} from "./i18n.js";
import {node as domNode} from "./dom.js";
import {cardLinks, obsidianOpenUrl} from "./obsidian.js";
import {reportDocument} from "./report-document.js";
import {localNote, originalURL, planSourceLink} from "./note-links.js";

export {cardLinks};

export const typeNames = {
  direction: uiText("Направление"),
  project: uiText("Проект"),
  note: uiText("Заметка"),
};

export const recordFields = {
  status: uiText("Статус"),
  projectStart: uiText("Согласованное начало"),
  due: uiText("Срок"),
  nextStep: uiText("Следующий шаг"),
};

/**
 * Render a collapsible source citation (`<details>` with summary, optional quote, and extra body nodes).
 * @param {{node?: typeof domNode}} ui
 * @param {{path: string, line?: number | string, quote?: string}} source
 * @param {{detailsClass?: string, body?: Array<Node | string | null | undefined>}} [options]
 * @returns {HTMLElement}
 */
export function renderSourceCitation(ui, source, {detailsClass = "", body = []} = {}) {
  const makeNode = ui?.node || domNode;
  const details = makeNode("details", detailsClass);
  const archived = source.path.startsWith("Sources/Originals/");
  const label = archived ? uiText("Оригинал") : source.path.split("/").pop().replace(/\.md$/i, "");
  const summary = makeNode("summary", "", label + uiText(" · строка ") + source.line);
  summary.title = source.path;
  details.append(summary);
  if (source.quote) details.append(makeNode("blockquote", "", source.quote));
  for (const item of body) {
    if (item) details.append(item);
  }
  return details;
}

// A numbered link locates a passage. Only a pinned revision can detect that
// another version of the same card has replaced the cited one.
function lineTarget(label, subpath) {
  const caption = /^(?:Источник, строка|Source, line) ([1-9]\d*)$/.exec(label)?.[1];
  const anchor = /^#L([1-9]\d*)(?:@([0-9a-f]{64}))?$/i.exec(subpath || "");
  if (subpath && !anchor) return null;
  const number = Number(anchor?.[1] || caption);
  if (!Number.isSafeInteger(number) || (caption && Number(caption) !== number)) return null;
  return {number, revision:anchor?.[2]?.toLowerCase(), caption};
}

function reportRoute(href) {
  if (!/^\/(?:#|source\/|report-source\/|evidence\/|original\/)/.test(href)) return false;
  try {
    const url = new URL(href, "https://workspace.invalid");
    const path = decodeURIComponent(href.split(/[?#]/, 1)[0]);
    return url.origin === "https://workspace.invalid" && !/[\\\u0000-\u001f\u007f]/.test(path) &&
      !path.split("/").some(part => part === "." || part === "..") &&
      (href.startsWith("/#") || /^\/(?:source|report-source|evidence|original)\//.test(url.pathname));
  } catch {
    return false;
  }
}

export function recordDocument(record, markdown, ui, {
  omitTitle = null, nativeLink = null, reportLinks = false, legacySnapshotLinks = null
} = {}) {
  function fileLink(label, href, wiki = false) {
    if (reportLinks && !wiki && href.startsWith("obsidian://second-brain-snapshot?")) {
      const params = new URL(href).searchParams;
      if (!params.get("plan") || !params.get("task")) return label;
      return planSourceLink(ui, label, "snapshot", params.get("plan"), params.get("task"));
    }
    if (!wiki && (/^https?:\/\//i.test(href) || (reportLinks && reportRoute(href)))) {
      const a = ui.link(label, href, "text-link");
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      return a;
    }
    if (!record.path) return label;
    const target = localNote(record.path, href, {wiki});
    if (!target) return label;
    const line = lineTarget(label, target.subpath);
    if (!target.subpath || line) {
      const original = originalURL(target.path, line?.number);
      if (original) {
        if (line?.revision) return label;
        const name = line?.caption ? uiText("Оригинал · строка ") + line.number : label;
        return ui.link(name, original, "text-link");
      }
    }
    if (reportLinks && ["#Итог цикла", "#Cycle summary"].includes(target.subpath) && target.path.startsWith("Plans/")) {
      const n = / · (?:строка|line) ([1-9]\d*)$/.exec(label)?.[1];
      const row = n && legacySnapshotLinks?.[target.path]?.[n];
      if (row) return planSourceLink(ui, label, "snapshot", row.plan, row.task);
      if (n) label = uiText("Файл плана · Итог цикла");
    }
    const shortName = wiki && /^[^/#]+(?:#|$)/.test(href);
    if (shortName && target.attachment) target.path = target.path.split("/").pop();
    const cardFolder = /^(?:Directions|Notes|Projects|Archive\/(?:ProjectHistory|DirectionHistory))\//.test(target.path);
    let url;
    if (!target.attachment && (cardFolder || shortName)) {
      const query = new URLSearchParams();
      if (line) {
        query.set("line", String(line.number));
        if (line.revision) query.set("revision", line.revision);
      } else if (target.subpath) query.set("section", target.subpath.slice(1));
      if (!shortName && target.path === record.path && record.id && record.type !== "markdown") {
        if (line?.revision) query.set("via", "citation");
        url = "#record/" + encodeURIComponent(record.id) + (query.size ? "?" + query : "");
      } else {
        query.set("path", shortName ? target.path.split("/").pop() : target.path);
        if (shortName) query.set("short", "1");
        url = "#record?" + query;
      }
    } else {
      // Non-card folders have their own visibility rules and stay in the native reader.
      if (nativeLink) {
        const native = nativeLink(label, target.path, null, null, target.subpath);
        native.title = target.path + (target.subpath || "");
        return native;
      }
      if (!record.vaultName) return label;
      url = obsidianOpenUrl({vault: record.vaultName, file: target.path, subpath: target.subpath});
    }
    const a = ui.link(label, url, "text-link");
    a.title = target.path + (target.subpath || "");
    return a;
  }
  const doc = reportDocument(markdown, fileLink, {wikiLink:(label, href) => fileLink(label, href, true), omitTitle});
  doc.className += " record-prose";
  return doc;
}

export function recordSection(container, section) {
  if (!section) return null;
  if (section.startsWith("^")) {
    return [...container.querySelectorAll('[id^="md-block-"]')].find(el => el.id === "md-block-" + section.slice(1));
  }
  const normalize = text => text.normalize("NFC").trim().toLowerCase();
  const wanted = normalize(section);
  const headings = [...container.querySelectorAll("h1,h2,h3,h4,h5,h6")];
  return headings.find(el => normalize(el.textContent) === wanted) ||
    headings.find(el => normalize(el.textContent).replace(/[^\p{L}\p{N}\s_-]/gu, "").replace(/\s+/g, "-") === wanted);
}
