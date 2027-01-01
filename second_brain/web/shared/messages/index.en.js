// Aggregated English UI message catalog. Keys are fixed Russian UI messages.
import {commonMessages} from "./common.en.js";
import {ganttMessages} from "./gantt.en.js";
import {intakePeopleMessages} from "./intake-people.en.js";
import {reportsMessages} from "./reports.en.js";
import {overviewMapMessages} from "./overview-map.en.js";
import {environmentMessages} from "./environment.en.js";
import {gatewayMessages} from "./gateway.en.js";
import {glossaryTriageMessages} from "./glossary-triage.en.js";

export const enMessages = {
  ...gatewayMessages,
  ...glossaryTriageMessages,
  ...commonMessages,
  ...ganttMessages,
  ...intakePeopleMessages,
  ...reportsMessages,
  ...overviewMapMessages,
  ...environmentMessages,
};
