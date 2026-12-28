import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {dayOf} from "../second_brain/web/gantt/gantt-axis.js";
import {
  draftModeBadge,
  draftToggleControl,
  isDraftShowMode,
  planQuarter,
  quarterMonths,
  readDraftParam,
  withDraftParam,
} from "../second_brain/web/gantt/draft-mode.js";

test("planQuarter and quarterMonths prefer explicit period and start/end over plan title", () => {
  const fromPeriod = planQuarter({id: "p1", title: "Драфт OKR Q1 2027", period: "2027-Q2"});
  assert.equal(fromPeriod.start, dayOf("2027-04-01"));
  assert.equal(fromPeriod.size, 91);
  assert.deepEqual(quarterMonths({period: "2027-Q2"}), ["2027-04", "2027-05", "2027-06"]);

  const customBounds = planQuarter({period: "2027-Q1", start: "2027-01-10", end: "2027-03-20"});
  assert.equal(customBounds.start, dayOf("2027-01-10"));
  assert.equal(customBounds.size, dayOf("2027-03-20") - dayOf("2027-01-10") + 1);

  const legacyFallback = planQuarter({title: "OKR Q4 2026"});
  assert.equal(legacyFallback.start, dayOf("2026-10-01"));
  assert.deepEqual(quarterMonths({title: "OKR Q4 2026"}), ["2026-10", "2026-11", "2026-12"]);
});

test("isDraftShowMode enforces ?draft overrides, draft status, pre-quarter active plans, and closed/readOnly guards", () => {
  const activeFuture = {status: "active", period: "2027-Q1", asOf: "2027-01-10"};
  assert.equal(isDraftShowMode(activeFuture, "", "2026-12-20"), true);
  assert.equal(isDraftShowMode({...activeFuture, asOf: "2026-12-15"}, "", "2027-01-15"), true);
  assert.equal(isDraftShowMode(activeFuture, "", "2027-01-15"), false);
  assert.equal(isDraftShowMode(activeFuture, "?draft=1", "2027-02-01"), true);
  assert.equal(isDraftShowMode({status: "draft", period: "2027-Q1"}, "", "2027-02-01"), true);
  assert.equal(isDraftShowMode({status: "draft", period: "2027-Q1"}, "?draft=0", "2027-02-01"), false);

  assert.equal(isDraftShowMode({status: "closed", period: "2027-Q1", readOnly: true}, "", "2026-12-01"), false);
  assert.equal(isDraftShowMode({status: "active", period: "2027-Q1", snapshotId: "s1"}, "", "2026-12-01"), false);
  assert.equal(readDraftParam("#plan/p1?tab=report&draft=1"), "1");
  assert.equal(readDraftParam("?draft=0"), "0");
  assert.equal(readDraftParam("?tab=report"), null);
});

test("withDraftParam, draftToggleControl, and draftModeBadge preserve draft state across navigation", () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);
    assert.equal(withDraftParam("#plan/p1?tab=report", "1"), "#plan/p1?tab=report&draft=1");
    assert.equal(withDraftParam("#plan/p1?draft=1&tab=list", false), "#plan/p1?draft=0&tab=list");
    assert.equal(withDraftParam("#plan/p1?draft=1", null), "#plan/p1");
    assert.equal(withDraftParam("http://127.0.0.1/#okr?plan=p1", "1"), "http://127.0.0.1/#okr?plan=p1&draft=1");

    let toggledTo = null;
    const btn = draftToggleControl({
      ui,
      data: {status: "active", period: "2027-Q1"},
      draftShowMode: true,
      onToggle: next => { toggledTo = next; },
    });
    assert.ok(btn);
    assert.equal(btn.getAttribute("aria-pressed"), "true");
    assert.ok(btn.classList.contains("gantt-draft-toggle"));
    btn.click();
    assert.equal(toggledTo, false);

    assert.equal(draftToggleControl({ui, data: {status: "closed", readOnly: true}, draftShowMode: false}), null);
    assert.equal(draftToggleControl({ui, data: {status: "active", snapshotId: "s1"}, draftShowMode: false}), null);

    const badge = draftModeBadge(ui);
    assert.ok(badge.classList.contains("kr-draft-badge"));
    assert.match(badge.textContent, /Драфт плана/);
  } finally {
    cleanup();
  }
});
