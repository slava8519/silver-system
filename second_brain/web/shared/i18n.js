// Product interface copy index. Keys are fixed Russian UI messages.
import { commonMessages } from "./messages/common.en.js";
import { ganttMessages } from "./messages/gantt.en.js";
import { intakePeopleMessages } from "./messages/intake-people.en.js";
import { reportsMessages } from "./messages/reports.en.js";
import { overviewMapMessages } from "./messages/overview-map.en.js";
import { environmentMessages } from "./messages/environment.en.js";
import { environmentEditorMessages } from "./messages/environment-editor.en.js";
import { gatewayMessages } from "./messages/gateway.en.js";

export const enMessages = {
  ...gatewayMessages,
  ...commonMessages,
  ...ganttMessages,
  ...intakePeopleMessages,
  ...reportsMessages,
  ...overviewMapMessages,
  ...environmentMessages,
  ...environmentEditorMessages,
};

export const english = globalThis.document?.documentElement?.lang?.split("-")[0] === "en";
export const uiLocale = english ? "en-US" : "ru-RU";

// Call only with fixed interface copy. Vault titles, Markdown, paths and
// user-defined statuses are rendered directly by their respective views.
export function uiText(message) {
  return english ? enMessages[message] ?? message : message;
}

// Vault search accepts Russian spelling variants regardless of the interface language.
export const catalogSearchText = value => (value || "").normalize("NFKC").toLocaleLowerCase("ru").replace(/ё/g, "е");
