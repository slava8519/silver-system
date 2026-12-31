// Product interface copy index. Keys are fixed Russian UI messages.
import {enMessages} from "./messages/index.en.js";

export {enMessages};

export const english = globalThis.document?.documentElement?.lang?.split("-")[0] === "en";
export const uiLocale = english ? "en-US" : "ru-RU";

// Call only with fixed interface copy. Vault titles, Markdown, paths and
// user-defined statuses are rendered directly by their respective views.
export function uiText(message) {
  return english ? enMessages[message] ?? message : message;
}

export function guideURL(enAnchor, ruAnchor = enAnchor, page = "guide") {
  const lang = english ? "en" : "ru";
  const anchor = english ? enAnchor : ruAnchor;
  return `/guide?page=${encodeURIComponent(page)}&lang=${lang}${anchor ? "#" + anchor : ""}`;
}

// Vault search accepts Russian spelling variants regardless of the interface language.
export const catalogSearchText = value => (value || "").normalize("NFKC").toLocaleLowerCase("ru").replace(/ё/g, "е");
