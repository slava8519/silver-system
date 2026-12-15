import {renderMarkdownInline} from "./report-document.js";

const tokenNames = {STRONG:"bold", EM:"italic", MARK:"highlight", DEL:"strike", CODE:"code"};

function syntax(value) {
  const part = document.createElement("span");
  part.className = "md-syntax";
  part.textContent = value;
  return part;
}

// Keep delimiters in the DOM even while hidden. A token contains precisely one
// source range and its nested tokens can be revealed independently.
function token(name, open, content, close = "") {
  const span = document.createElement("span");
  span.dataset.mdToken = name;
  span.append(syntax(open), content);
  if (close) span.append(syntax(close));
  return span;
}

function escaped(char) {
  return token("escape", "\\", char);
}

// Links are text while editing. Their destinations never enter a URL attribute.
function link(label, target) {
  const content = document.createElement("span");
  content.className = "md-link";
  let start = 0;
  for (const match of label.matchAll(/\\([\\\[\]*_`])/g)) {
    if (match.index > start) content.append(label.slice(start, match.index));
    content.append(escaped(match[1]));
    start = match.index + 2;
  }
  if (start < label.length) content.append(label.slice(start));
  return token("link", "[", content, "](" + target + ")");
}

function wikiLink(wiki) {
  const content = document.createElement("span");
  content.className = "md-link";
  const pipe = wiki.indexOf("|");
  const alias = pipe < 0 ? "" : wiki.slice(pipe + 1).trim();
  const destination = pipe < 0 ? wiki : wiki.slice(0, pipe);
  const title = destination.split("#", 1)[0];
  const start = alias ? pipe + 1 : title.lastIndexOf("/") + 1;
  const name = alias || destination.slice(start).replace(/\.md$/i, "").trim();
  const index = name ? wiki.indexOf(name, start) : 0;
  content.textContent = name || wiki;
  return token("wiki", "[[" + wiki.slice(0, index), content, wiki.slice(index + content.textContent.length) + "]]");
}

const handlers = {
  plain:value => value,
  escape:escaped,
  wrap:(element, open, close) => token(tokenNames[element.tagName], open, element, close),
  link,
  wikiLink,
};

export function liveInline(parent, text) {
  renderMarkdownInline(parent, text, handlers);
}
