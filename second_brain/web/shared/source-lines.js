import {uiText} from "./i18n.js";
import {node as domNode} from "./dom.js";

// Match Python str.splitlines() in read_lines, including CRLF as one break.
// Markdown editing still uses physical CR/LF boundaries for structured rows.
export function sourceTextLines(raw) {
  const lines = raw.split(/\r\n|[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]/);
  if (lines.at(-1) === "") lines.pop();
  return lines;
}

/**
 * Render a scrollable `.source-lines` region with optional cited-line highlighting.
 * @param {{
 *   raw?: string,
 *   path?: string,
 *   selectedLine?: number | null,
 *   containerClass?: string,
 *   nodeFn?: any
 * }} [options]
 * @returns {{element: HTMLElement, populate: () => void, scrollToHighlight: () => void}}
 */
export function renderSourceLines({
  raw = "",
  path = "",
  selectedLine = null,
  containerClass = "source-lines",
  nodeFn = domNode
} = {}) {
  const element = nodeFn("div", containerClass);
  element.tabIndex = 0;
  element.setAttribute("role", "region");
  element.setAttribute("aria-label", uiText("Строки файла ") + path);

  function populate() {
    if (element.childElementCount) return;
    sourceTextLines(raw).forEach((line, index) => {
      const n = index + 1;
      const row = nodeFn("div", "source-line" + (n === selectedLine ? " highlight" : ""));
      if (n === selectedLine) row.setAttribute("aria-current", "true");
      row.append(nodeFn("span", "line-number", n), nodeFn("code", "line-text", line || " "));
      element.append(row);
    });
  }

  function scrollToHighlight() {
    if (!selectedLine) return;
    const highlight = element.querySelector(".highlight");
    if (highlight) {
      element.scrollTop = highlight.offsetTop - (element.clientHeight - highlight.offsetHeight) / 2;
    }
  }

  return {element, populate, scrollToHighlight};
}
