import {uiText} from "./i18n.js";
import {button as domButton, link as domLink, node as domNode} from "./dom.js";

/**
 * Format a "first–last<separator>total" page range; empty when nothing is shown.
 * The default separator is the localized " из " (" of " in English).
 * @param {number} offset
 * @param {number} shown
 * @param {number} total
 * @param {string} [separator]
 * @returns {string}
 */
export function pagerRangeText(offset, shown, total, separator = uiText(" из ")) {
  if (!(total > 0 && shown > 0)) return "";
  return `${offset + 1}–${Math.min(offset + shown, total)}${separator}${total}`;
}

/**
 * Render a reusable prev/next pagination bar using caller-provided or shared `.pager` classes.
 * Returns `null` when no pagination controls or range need rendering.
 * @param {{
 *   offset?: number,
 *   limit?: number,
 *   total?: number,
 *   shown?: number,
 *   truncated?: boolean,
 *   hasPrev?: boolean,
 *   hasNext?: boolean,
 *   showDisabled?: boolean,
 *   prevDisabled?: boolean,
 *   nextDisabled?: boolean,
 *   alwaysRender?: boolean,
 *   firstLabel?: string,
 *   firstHref?: string,
 *   prevLabel?: string,
 *   nextLabel?: string,
 *   navClass?: string,
 *   buttonClass?: string,
 *   rangeClass?: string,
 *   ariaLabel?: string,
 *   prevHref?: string,
 *   nextHref?: string,
 *   onFirst?: () => any,
 *   onPrev?: () => any,
 *   onNext?: () => any,
 *   rangeText?: string,
 *   localizedRange?: boolean,
 *   rangeSeparator?: string,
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
  showDisabled = false,
  prevDisabled = false,
  nextDisabled = false,
  alwaysRender = false,
  firstLabel = uiText("К началу"),
  firstHref = "",
  prevLabel = uiText("Назад"),
  nextLabel = uiText("Дальше"),
  navClass = "pager",
  buttonClass = "pager-action",
  rangeClass = "pager-range",
  ariaLabel = uiText("Страницы списка"),
  prevHref,
  nextHref,
  onFirst,
  onPrev,
  onNext,
  rangeText,
  localizedRange = false,
  rangeSeparator = localizedRange ? uiText(" из ") : " / ",
  nodeFn = domNode,
  linkFn = domLink,
  buttonFn = domButton
} = {}) {
  if (!alwaysRender && !showDisabled && !hasPrev && !hasNext && !firstHref && !onFirst) return null;
  const nav = nodeFn("nav", navClass);
  nav.setAttribute("aria-label", ariaLabel);
  if (firstHref) nav.append(linkFn(firstLabel, firstHref, buttonClass));
  else if (onFirst) nav.append(buttonFn(firstLabel, buttonClass, onFirst));
  if (hasPrev || showDisabled) {
    if (prevHref && !prevDisabled) nav.append(linkFn(prevLabel, prevHref, buttonClass));
    else if (onPrev) {
      const btn = buttonFn(prevLabel, buttonClass, onPrev);
      if (prevDisabled) btn.disabled = true;
      nav.append(btn);
    }
  }
  const computedRange = rangeText !== undefined
    ? rangeText
    : pagerRangeText(offset, shown, total, rangeSeparator);
  if (computedRange) nav.append(nodeFn("span", rangeClass, computedRange));
  if (hasNext || showDisabled) {
    if (nextHref && !nextDisabled) nav.append(linkFn(nextLabel, nextHref, buttonClass));
    else if (onNext) {
      const btn = buttonFn(nextLabel, buttonClass, onNext);
      if (nextDisabled) btn.disabled = true;
      nav.append(btn);
    }
  }
  return nav;
}

/**
 * Render an incremental "Show more" button with shared `.pager-more` hook.
 * @param {{
 *   label?: string,
 *   className?: string,
 *   hidden?: boolean,
 *   ariaLabel?: string,
 *   onClick?: (event: Event) => any,
 *   buttonFn?: any
 * }} [options]
 * @returns {HTMLButtonElement}
 */
export function renderShowMore({
  label = uiText("Показать ещё"),
  className = "button button-secondary pager-more",
  hidden = true,
  ariaLabel = "",
  onClick,
  buttonFn = domButton
} = {}) {
  const control = buttonFn(label, className, onClick);
  control.hidden = hidden;
  if (ariaLabel) control.setAttribute("aria-label", ariaLabel);
  return control;
}
