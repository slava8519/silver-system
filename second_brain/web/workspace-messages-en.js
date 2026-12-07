// Product interface copy index. Keys are fixed Russian UI messages.
import { commonMessages } from "./messages/common.en.js";
import { ganttMessages } from "./messages/gantt.en.js";
import { intakePeopleMessages } from "./messages/intake-people.en.js";
import { reportsMessages } from "./messages/reports.en.js";
import { overviewMapMessages } from "./messages/overview-map.en.js";

export const enMessages = {
  ...commonMessages,
  ...ganttMessages,
  ...intakePeopleMessages,
  ...reportsMessages,
  ...overviewMapMessages,
};
