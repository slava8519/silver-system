import assert from "node:assert/strict";
import test from "node:test";

import {installDOM} from "./helpers/dom-fake.mjs";
import {sourceKeys} from "../second_brain/web/shared/environment.js";
import {promptText} from "../second_brain/web/environments/question.js";
import {comparisonCandidates} from "../second_brain/web/environments/compare.js";
import {streamEnvironments} from "../second_brain/web/environments/view.js";

const context = {root:"/Vault", record:{
  id:"env-1", title:"private-title", body:"private-body",
  environment:{sections:{scope:"private-scope", sources:"- mcp: metrics-lab — private-config"}}
}};

test("a prompt contains only the chosen identifiers, instructions and owner inputs", () => {
  const values = {mode:"ask", question:"  Как изменилось время?  ", period:" 12 мая UTC "};
  const text = promptText(context, values);
  for (const word of ["/Vault", "env-1", "Как изменилось время?", "12 мая UTC", "только записи", "brain-analyze"]) {
    assert.ok(text.includes(word), word);
  }
  assert.doesNotMatch(text, /private-|metrics-lab/);
  const external = promptText(context, {...values, external:true});
  assert.match(external, /одного проверенного профиля/);
  assert.match(external, /CLI source-context/);
  assert.match(external, /отдельного сеанса Gateway/);
  assert.match(external, /Не переключай контур/);
  assert.doesNotMatch(external, /private-|metrics-lab/);
});

test("checking access and planning a change are separate from applying it", () => {
  const check = promptText(context, {mode:"check"});
  assert.match(check, /brain-environment/);
  assert.match(check, /сверку схемы/);
  assert.match(check, /Ничего не меняй/);
  const change = promptText(context, {mode:"change", operation:"Отвязать", key:"orders-logs"});
  assert.match(change, /Отвязать · orders-logs/);
  assert.match(change, /ничего не применяй/);
  assert.doesNotMatch(change + check, /private-|metrics-lab/);
});

test("only explicit source keys and original lab entries supply suggestions", () => {
  assert.deepEqual(sourceKeys("- mcp: orders.v2\n- mcp: orders.v2 — Logs\n* metrics-lab — Metrics"), ["orders.v2", "metrics-lab"]);
  assert.deepEqual(sourceKeys("- [Document](a.md)\n- TR42 — flight\n- mcp: https://bad.test\n- mcp: x/y\n- mcp: ."), []);
  assert.deepEqual(sourceKeys(), []);
});

test("one-off comparison keeps ambiguous title choices and stays local", () => {
  const note = {type:"note", title:"Письмо", aliases:["Бронь"], body:"private-message"};
  const a = {...note, id:"one"}, b = {...note, id:"two"};
  const items = [a, {...note, type:"task"}, {...note, aliases:["environment/v1"]}, b];
  const cards = comparisonCandidates(items, "пиСьмО");
  assert.deepEqual(cards, [a, b]);
  assert.deepEqual(comparisonCandidates(items, "бронь"), [a, b]);
  const text = promptText({...context, cards}, {mode:"ask", question:"Сравни", period:"", external:true});
  assert.match(text, /one, two/);
  assert.match(text, /только записи/);
  assert.doesNotMatch(text, /env-1|Письмо|private-/);
});

test("shared projects show paths for namesakes and explicitly scope the creation link", () => {
  const {doc, cleanup} = installDOM();
  try {
    const panel = doc.createElement("section"), meta = doc.createElement("div");
    const project = {type:"project", id:"p-1", direction:"d-1"};
    streamEnvironments(project, panel, meta);
    assert.ok(meta.querySelector("a").href.endsWith("#new/environment?direction=d-1&project=p-1"));
    const environments = ["a","b"].map(id => ({id, title:"<shop>", path:"Notes/" + id + ".md"}));
    streamEnvironments({...project, environments}, panel, meta);
    assert.equal(panel.querySelectorAll(".env-related-row").length, 2);
    assert.equal(panel.querySelectorAll(".record-path").length, 2);
    assert.equal(panel.querySelector("shop"), null);
    assert.match(panel.textContent, /Notes\/b.md/);
  } finally { cleanup(); }
});
