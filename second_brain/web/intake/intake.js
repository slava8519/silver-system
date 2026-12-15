import {batchViews} from "./batch.js";
import {teamViews} from "../people/teams.js";
import {openInboxView} from "./intake-inbox.js";
import {openIntakeForm} from "./intake-review.js";
import {openPersonPage, personRow} from "../people/person-page.js";

export function intakeViews(helpers) {
  const batch = batchViews(helpers);
  const teams = teamViews(helpers);
  // Keep composers and draft state for the lifetime of this workspace, including pending uploads.
  let lastSave = null;
  const state = {
    composers: new Map(),
    reviewDrafts: new Map(),
    correctionDrafts: new Map(),
    getLastSave: () => lastSave,
    setLastSave: value => { lastSave = value; }
  };
  const openForm = (view, vault, directions, path, binding, line) =>
    openIntakeForm(helpers, state, view, vault, directions, path, binding, line);
  return {
    inbox: (view, options) => openInboxView(helpers, state, batch, openForm, view, options),
    people: (view, options) => teams.directory(view, options, (p, dir) => personRow(helpers, p, dir)),
    person: (view, options) => openPersonPage(helpers, state, teams.personTeams, view, options)
  };
}
