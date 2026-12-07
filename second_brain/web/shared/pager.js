import {uiText} from "../workspace-language.js";
import {button as domButton, link as domLink, node as domNode} from "./dom.js";

/**
 * Render a reusable prev/next pagination bar using caller-provided CSS classes.
 * Returns `null` when neither previous nor next page exists.
 * @param {{
 *   offset?: number,
 *   limit?: number,
 *   total?: number,
 *   shown?: number,
 *   truncated?: boolean,
 *   hasPrev?: boolean,
 *   hasNext?: boolean,
 *   prevLabel?: string,
 *   nextLabel?: string,
 *   navClass?: string,
 *   buttonClass?: string,
 *   rangeClass?: string,
 *   ariaLabel?: string,
 *   prevHref?: string,
 *   nextHref?: string,
 *   onPrev?: () => any,
 *   onNext?: () => any,
 *   rangeText?: string,
 *   nodeFn?: any,
 *   linkFn?: any,
 *   buttonFn?: any
 * }} [options]
 * @returns {HTMLElement | null}
 */
export function renderPager({
  offset = 0,
  limit = 20,
  total = 0,
  shown = 0,
  truncated = false,
  hasPrev = offset > 0,
  hasNext = Boolean(truncated),
  prevLabel = uiText("Назад"),
  nextLabel = uiText("Дальше"),
  navClass = "work-tools",
  buttonClass = "button button-secondary",
  rangeClass = "muted",
  ariaLabel = uiText("Страницы списка"),
  prevHref,
  nextHref,
  onPrev,
  onNext,
  rangeText,
  nodeFn = domNode,
  linkFn = domLink,
  buttonFn = domButton
} = {}) {
  if (!hasPrev && !hasNext) return null;
  const nav = nodeFn("nav", navClass);
  nav.setAttribute("aria-label", ariaLabel);
  if (hasPrev) {
    if (prevHref) nav.append(linkFn(prevLabel, prevHref, buttonClass));
    else if (onPrev) nav.append(buttonFn(prevLabel, buttonClass, onPrev));
  }
  const computedRange = rangeText !== undefined
    ? rangeText
    : total > 0 && shown > 0
      ? `${offset + 1}–${Math.min(offset + shown, total)} / ${total}`
      : "";
  if (computedRange) nav.append(nodeFn("span", rangeClass, computedRange));
  if (hasNext) {
    if (nextHref) nav.append(linkFn(nextLabel, nextHref, buttonClass));
    else if (onNext) nav.append(buttonFn(nextLabel, buttonClass, onNext));
  }
  return nav;
}
