import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";

import {
  canonicalProjectStatuses,
  formatProjectStatus,
  matchesStatusFilter,
  planStatusGroup,
  projectStatusGroup,
  projectStatusSortRank,
  statusFilterOptions,
} from "../second_brain/web/shared/project-status.js";

test("projectStatusGroup classifies canonical EN, RU, emoji-prefixed, blank, and custom project statuses", () => {
  assert.equal(projectStatusGroup(null), "active");
  assert.equal(projectStatusGroup(""), "active");
  assert.equal(projectStatusGroup("active"), "active");
  assert.equal(projectStatusGroup("В работе"), "active");
  assert.equal(projectStatusGroup("На согласовании"), "active");
  assert.equal(projectStatusGroup("planned"), "planned");
  assert.equal(projectStatusGroup("Идея"), "planned");
  assert.equal(projectStatusGroup("В планах"), "planned");
  assert.equal(projectStatusGroup("on_hold"), "on_hold");
  assert.equal(projectStatusGroup("На паузе"), "on_hold");
  assert.equal(projectStatusGroup("Заморожен"), "on_hold");
  assert.equal(projectStatusGroup("⏸ Отложен"), "on_hold");
  assert.equal(projectStatusGroup("done"), "done");
  assert.equal(projectStatusGroup("Завершён"), "done");
  assert.equal(projectStatusGroup("Закрыт"), "done");
  assert.equal(projectStatusGroup("В архиве"), "done");
  assert.equal(projectStatusGroup("cancelled"), "cancelled");
  assert.equal(projectStatusGroup("Отменён"), "cancelled");
});

test("planStatusGroup, matchesStatusFilter, and sort rank separate active, paused, planned, and archive items", () => {
  assert.equal(planStatusGroup({status: "active"}), "active");
  assert.equal(planStatusGroup({status: "closed"}), "closed");
  assert.equal(matchesStatusFilter("active", ""), true);
  assert.equal(matchesStatusFilter("on_hold", "active"), false);
  assert.equal(matchesStatusFilter("on_hold", "on_hold"), true);
  assert.equal(matchesStatusFilter("done", "closed"), true);
  assert.equal(matchesStatusFilter("cancelled", "closed"), true);
  assert.equal(matchesStatusFilter("closed", "closed"), true);
  assert.equal(matchesStatusFilter("done", "cancelled"), false);
  assert.equal(matchesStatusFilter("cancelled", "cancelled"), true);

  assert.ok(projectStatusSortRank("active") < projectStatusSortRank("planned"));
  assert.ok(projectStatusSortRank("planned") < projectStatusSortRank("on_hold"));
  assert.ok(projectStatusSortRank("on_hold") < projectStatusSortRank("done"));
  assert.ok(projectStatusSortRank("done") < projectStatusSortRank("cancelled"));
});

test("formatProjectStatus localizes canonical tokens and preserves custom status text", () => {
  assert.equal(formatProjectStatus("active"), "В работе");
  assert.equal(formatProjectStatus("on_hold"), "На паузе");
  assert.equal(formatProjectStatus("done"), "Завершён");
  assert.equal(formatProjectStatus("cancelled"), "Отменён");
  assert.equal(formatProjectStatus("На согласовании"), "На согласовании");
  assert.equal(formatProjectStatus(""), "");
  assert.deepEqual(canonicalProjectStatuses().map(s => s.value), ["active", "planned", "on_hold", "done", "cancelled"]);
  assert.deepEqual(statusFilterOptions().map(s => s.value), ["", "active", "planned", "on_hold", "closed", "cancelled"]);
});

test("status fallback uses the same free-form boundary cases as the server", () => {
  const cases = JSON.parse(readFileSync(new URL("./helpers/project-status.json", import.meta.url), "utf8"));
  for (const [status, group] of cases) assert.equal(projectStatusGroup(status), group, status);
});
