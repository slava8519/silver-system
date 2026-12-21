import test from "node:test";
import assert from "node:assert/strict";
import {installDOM} from "./helpers/dom-fake.mjs";
import {buildFields, scopeCode, scopeFields, resolveFields} from "../second_brain/web/personalization/controls.js";
import {tabFor, personalizationPage, proposalInbox} from "../second_brain/web/personalization/panel.js";
import {describeResolution, previewExample} from "../second_brain/web/personalization/review.js";
import {valueLabel, scopeLabel} from "../second_brain/web/personalization/labels.js";

const scope = {scope:"direction", scope_id:"area:one"};
const item = {...scope, status:"active", key:"answer.detail", value:"brief", operation:"ask", id:"a1", revision:"v1", origin:"owner_entry"};
const state = {
  enabled:true, learning:true, proposals:true, revision:"v1", issues:[], signals:[],
  directions:[{id:"area:one", title:"Work"}], projects:[], items:[item]
};

test("editing a setting tolerates invalid expiration and round-trips valid dates in local time", () => {
  const {doc, cleanup} = installDOM();
  try {
    for (const valid_until of ["invalid", "2026-03-16T17:10:47Z"]) {
      const form = doc.createElement("form");
      form.checkValidity = () => true;
      const read = buildFields(form, state, "save", {...item, valid_until});
      assert.equal(read().valid_until, valid_until === "invalid" ? undefined : valid_until);
    }
  } finally { cleanup(); }
});

test("owner projection keeps untrusted vault labels literal and separates statuses", () => {
  assert.deepEqual(scopeFields(scopeCode(scope)), scope);
  assert.deepEqual(scopeFields("vault"), {scope:"vault"});
  assert.equal(scopeFields(""), null);
  assert.equal(scopeLabel(state, item), "Направление · Work");
  assert.deepEqual(["active","paused","needs_review","proposed","superseded","rejected","expired","revoked"].map(status => tabFor({status})),
    ["active","active","active","proposed","history","history","history","history"]);
  const term = {...scope, key:"glossary.term", operation:"glossary", term:"A", value:"<b>literal</b>"};
  assert.equal(valueLabel(term), "A — <b>literal</b>");
  assert.deepEqual(resolveFields(term), {action:"resolve", operation:"glossary", direction_id:"area:one", term:"A", audience:"owner"});
  assert.deepEqual(resolveFields(item, ["answer.detail"]), {
    action:"resolve", operation:"ask", direction_id:"area:one", audience:"owner", override_keys:["answer.detail"]
  });
  assert.deepEqual(resolveFields({scope:"project", scope_id:"p", operation:"workflow", value:"Review", steps:[]}),
    {action:"resolve", operation:"workflow", project_id:"p", name:"Review", audience:"owner"});
});

test("why preview renders selected version and explains suppressed instructions", () => {
  const {cleanup} = installDOM();
  try {
    const response = {status:"partial", selected:[{...item, reason:"direction"}], omitted:[{key:"workflow.steps", reason:"incompatible"}]};
    const details = describeResolution(response, true);
    assert.match(details.textContent, /Кратко · Направление/);
    assert.match(details.textContent, /a1 · v1/);
    assert.match(details.textContent, /несовместимы/);
    assert.equal(describeResolution(response).querySelector(".pref-version"), null);
    assert.match(previewExample({key:"workflow.steps", steps:["scope","search","sources","review"]}).textContent,
      /Найти материалы → Открыть источники/);
  } finally { cleanup(); }
});

test("personalization and Inbox use the same vault binding and separate projections", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const view = doc.createElement("main");
    const calls = [];
    const api = async (endpoint, payload, binding) => {
      calls.push([endpoint,payload,binding]);
      if (endpoint === "planning-vault") return {name:"Test",binding:"vault",root:"/Test"};
      if (endpoint === "personalization/proposals") return {...state,items:[{...item,status:"proposed"}]};
      if (endpoint === "personalization/context/proposals") return {enabled:true,proposals:true,revision:"0".repeat(64),items:[]};
      return state;
    };
    await personalizationPage(view, new URLSearchParams(), api);
    assert.equal(view.querySelectorAll(".pref-card").length, 1, view.textContent);
    assert.match(view.textContent, /Направление · Work/);
    assert.equal(view.querySelector("[data-action=accept]"), null);
    const inbox = doc.createElement("main");
    await proposalInbox(inbox, api, "vault");
    assert.equal(inbox.querySelectorAll(".pref-card").length, 1);
    assert.match(inbox.textContent, /Принять/);
    assert.doesNotMatch(inbox.textContent, /Мои правки/);
    assert.deepEqual(calls, [
      ["planning-vault",undefined,undefined],
      ["personalization/view",{},"vault"],
      ["personalization/proposals",{},"vault"],
      ["personalization/context/proposals",{},"vault"],
    ]);
  } finally { cleanup(); }
});
