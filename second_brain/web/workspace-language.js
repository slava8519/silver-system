import {enMessages} from "./workspace-messages-en.js";

export const english = globalThis.document?.documentElement?.lang?.split("-")[0] === "en";
export const uiLocale = english ? "en-US" : "ru-RU";

// Call only with fixed interface copy. Vault titles, Markdown, paths and
// user-defined statuses are rendered directly by their respective views.
export function uiText(message) {
  return english ? enMessages[message] ?? message : message;
}
