import {node as domNode} from "./dom.js";

/**
 * Render an AI prompt card container with heading, optional description, body nodes, and action controls.
 * @param {{
 *   title: string,
 *   description?: string,
 *   className?: string,
 *   headingTag?: string,
 *   headingClass?: string,
 *   body?: Node[],
 *   actions?: Node[],
 *   nodeFn?: any
 * }} options
 * @returns {HTMLElement}
 */
export function renderAiPromptCard({
  title,
  description = "",
  className = "work-panel",
  headingTag = "h2",
  headingClass = "work-heading",
  body = [],
  actions = [],
  nodeFn = domNode
}) {
  const card = nodeFn("section", className);
  if (title) card.append(nodeFn(headingTag, headingClass, title));
  if (description) card.append(nodeFn("p", "", description));
  if (body.length) card.append(...body);
  if (actions.length) card.append(...actions);
  return card;
}
