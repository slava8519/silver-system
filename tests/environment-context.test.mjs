import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";

import {installDOM} from "./helpers/dom-fake.mjs";
import {sourceKeys, environmentKeys} from "../second_brain/web/shared/environment.js";
import {contextLine, contextRows, sourceProse} from "../second_brain/web/environments/source-context.js";
import {contextEditor} from "../second_brain/web/environments/editor-contexts.js";
import {promptText} from "../second_brain/web/environments/question.js";
import {recordPage} from "../second_brain/web/app/record-page.js";

const hint = {source:"metrics", instance:"North", resource:"sales", status:"candidate", checked:"-", purpose:"Orders", line:8};
const declaration = "- mcp: metrics — Shop";
const line = contextLine(hint);

test("the editor accepts the same MCP declarations as the shared note parser", () => {
  const cases = JSON.parse(readFileSync(new URL("./environment-source-keys.json", import.meta.url), "utf8"));
  for (const [source, expected] of cases) {
    assert.deepEqual(sourceKeys(source), expected ? [expected] : [], JSON.stringify(source));
  }
  const rows = contextRows(["- mcp: metrics\u00a0— Shop", line, contextLine({...hint, instance:"West"})].join("\n"));
  assert.deepEqual(rows.map(row => row.problem), [null, null]);
});

test("only visible top-level declarations and exact identities participate", () => {
  const examples = ["~~~", "- mcp: code", line, "~~~", "%%", "- mcp: hidden", "%%",
    "<!--", "- mcp: private", "-->", "  - mcp: indent", "  " + line, "- mcp:bad",
    "- mcp: " + "x".repeat(97), "### Example", "- mcp: example", line].join("\n");
  const sources = [declaration, line, "* logs-lab — Logs", examples].join("\n");
  assert.deepEqual(sourceKeys(sources), ["metrics", "logs-lab"]);
  assert.deepEqual(environmentKeys({sections:{sources}, sourceKeys:[]}), []);
  assert.equal(contextRows(sources).length, 1);
  assert.equal(sourceProse(sources, [hint]), [declaration, "* logs-lab — Logs", examples].join("\n"));
  assert.equal(sourceProse(sources, []), sources);
  const rows = contextRows([declaration, line, line.replace("candidate", "retired"), line.replace("North", "north")].join("\n"));
  assert.deepEqual(rows.map(row => row.problem?.[0]), ["resource", "resource", undefined]);
});

test("context values use code point bounds, exact fields and real calendar dates", () => {
  const check = patch => contextRows(declaration + "\n" + contextLine({...hint, ...patch}))[0].problem;
  assert.equal(check({instance:"🌿".repeat(100), resource:"a".repeat(160), purpose:"x".repeat(320)}), null);
  assert.equal(check({checked:"2024-02-29", status:"current"}), null);
  for (const change of [{source:"Metrics"}, {resource:"x".repeat(161)}, {instance:"🌿".repeat(101)},
    {purpose:"x".repeat(321)}, {purpose:"a|b"}, {resource:"a | b"}, {purpose:"  "}, {status:"unknown"},
    {status:"current"}, {checked:"2025-02-29"}, {checked:"2025-1-1"}, {checked:"0000-01-01"}]) {
    assert.ok(check(change), JSON.stringify(change));
  }
});

test("a conflicting hint marks both rows and a correction clears both errors", t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const text = doc.createElement("textarea");
  text.value = [declaration, line, line].join("\n");
  const editor = contextEditor(text, () => editor.sync(text.value, false), () => editor.sync(text.value, true));
  editor.sync(text.value, true);
  const invalid = () => editor.element.querySelectorAll('[aria-invalid="true"]');
  assert.equal(invalid().length, 2);
  const field = invalid()[1];
  field.value = "inventory";
  field.dispatch("input");
  assert.equal(invalid().length, 0);
  assert.equal(text.value, [declaration, line, line.replace("sales", "inventory")].join("\n"));
});

test("saved hints render once as inert text with line citations, outside the question payload", async t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const main = doc.createElement("main");
  const hints = [hint, {...hint, instance:"South", purpose:"<img> [private](https://example.test)",
    status:"current", checked:"2026-03-10", line:9}];
  const sources = [declaration, ...hints.map(contextLine), "Manual prose"].join("\n");
  const record = {id:"env", title:"Area", type:"note", aliases:["environment/v1"], revision:"a".repeat(64),
    environment:{sourceKeys:["metrics"], sourceContexts:hints, sections:{sources}, analyses:[], warnings:["Review me"]}};
  const calls = [];
  await recordPage(main, {getPageVersion:() => 1, api(route) {
    calls.push(route);
    if (route === "personalization/context/view") {
      return {enabled:true, proposals:true, revision:"0".repeat(64), items:[]};
    }
    return record;
  }}, record.id,
    new URLSearchParams(), 1);
  assert.deepEqual(calls.filter(c => !c.startsWith("personalization/context/")), ["record?id=env&view=current"]);
  assert.ok(calls.includes("personalization/context/view"));
  assert.match(main.textAll(), /Manual prose/);
  assert.match(main.textAll(), /Review me/);
  assert.doesNotMatch(main.textAll(), /context:/);
  assert.equal(main.querySelectorAll(".env-context-group").length, 1);
  assert.equal(main.querySelectorAll(".env-context-row").length, 2);
  assert.equal(main.querySelector(".env-contexts img"), null);
  assert.equal(main.querySelector(".env-contexts time").textContent, "2026-03-10");
  assert.ok(main.querySelector(".env-contexts a").href.includes("line=8&revision=" + record.revision));
  assert.ok(main.querySelectorAll(".env-contexts a").every(a => a.href.startsWith("#record/")));
  const options = {mode:"ask", question:"Why?", period:"", external:true};
  const context = {root:"/Vault", record};
  for (const mode of ["ask", "check"]) {
    const text = promptText(context, {...options, mode});
    assert.match(text, /перечитай контекст источников/);
    assert.doesNotMatch(text, /North|South|sales|metrics|private|Orders|example\.test/);
  }
  assert.doesNotMatch(promptText(context, {...options, external:false}), /перечитай контекст источников/);
});

test("hint citation links select the same resource as read_lines after Unicode separators", async t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  const main = doc.createElement("main");
  const hints = [{...hint, line:5}, {...hint, instance:"West", line:6}];
  const sources = [declaration, ...hints.map(contextLine)].join("\r\n");
  for (const sep of ["\u2028", "\u2029", "\u0085", "\r\n"]) {
    const body = "Intro" + sep + "Details\r\n## Sources\r\n" + sources;
    const record = {id:"env", title:"Area", type:"note", aliases:["environment/v1"], revision:"a".repeat(64),
      path:"Notes/Area.md", body, raw:body,
      environment:{sourceKeys:["metrics"], sourceContexts:hints, sections:{sources}, analyses:[]}};
    const ctx = {getPageVersion:() => 1, api:() => record};
    await recordPage(main, ctx, record.id, new URLSearchParams(), 1);
    const links = [...main.querySelectorAll(".env-contexts a")].map(a => new URLSearchParams(a.href.split("?")[1]));
    assert.equal(links.length, 2);
    for (const [i, params] of links.entries()) {
      await recordPage(main, ctx, record.id, params, 1);
      assert.equal(main.querySelector(".source-line.highlight .line-text")?.textContent, contextLine(hints[i]));
    }
  }
});

test("comment boundaries on hint lines stay in Markdown and keep other sources hidden", async t => {
  const {doc, cleanup} = installDOM();
  t.after(cleanup);
  for (const [open, close] of [["<!--", "-->"], ["%%", "%%"]]) {
    const sources = [declaration, line + " " + open, "- mcp: elsewhere",
      "- context: elsewhere | West | transactions | candidate | - | HIDDEN",
      close, "After", "~~~", "Example", "~~~"].join("\n");
    assert.deepEqual(sourceKeys(sources), ["metrics"]);
    assert.deepEqual(contextRows(sources), []);
    assert.equal(sourceProse(sources, [hint]), sources);
    const main = doc.createElement("main");
    const record = {id:"env", title:"Area", type:"note", aliases:["environment/v1"],
      environment:{sourceKeys:["metrics"], sourceContexts:[hint], sections:{sources}, analyses:[]}};
    await recordPage(main, {getPageVersion:() => 1, api:() => record}, record.id, new URLSearchParams(), 1);
    assert.doesNotMatch(main.textAll(), /HIDDEN|elsewhere|transactions/);
    assert.match(main.textAll(), /After/);
    assert.match(main.textAll(), /Example/);
    assert.equal(main.querySelectorAll(".env-context-row").length, 1);
  }
});
