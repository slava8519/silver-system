import test from "node:test";
import assert from "node:assert/strict";
import {readdir, readFile} from "node:fs/promises";

// A tab chooses its language before importing any workspace modules.
globalThis.document = {documentElement: {lang: "en"}};
const {uiText, uiLocale} = await import("../second_brain/web/workspace-language.js");
const {enMessages} = await import("../second_brain/web/workspace-messages-en.js");
const {scheduleState, dayOf, progressText} = await import("../second_brain/web/gantt-axis.js");
const {formatMarkdown} = await import("../second_brain/web/markdown-format.js");
const {reportRequestText} = await import("../second_brain/web/reports.js");
const {quantity} = await import("../second_brain/web/gantt-okr-values.js");
const {kindPrefix} = await import("../second_brain/web/gantt-tree.js");

test("English workspace formats measurements and dates while preserving recorded statuses", () => {
  assert.equal(uiLocale, "en-US");
  assert.equal(uiText("Направление"), "Area");
  assert.equal(progressText(12.5), "12.5%");
  assert.equal(quantity(1.25, "литра"), "1.25 литра");
  assert.equal(progressText(0.0001), "<0.01%");
  assert.deepEqual(scheduleState({status:"закрыто"}, dayOf("2026-03-16")),
    {kind:"closed", text:"Status in card · закрыто"});
  assert.equal(kindPrefix("KR", "Key result 12"), "");
  assert.equal(kindPrefix("KR", "Ключевой результат 12"), "");
  assert.equal(kindPrefix("Objective", "Objective 12"), "");
});

test("English editor placeholders and prompts leave the selected text and vault evidence verbatim", () => {
  assert.equal(formatMarkdown("bold", "", 0, 0).replacement, "**text**");
  const ownerText = "Сохранить";
  assert.equal(formatMarkdown("bold", ownerText, 0, ownerText.length).replacement, "**Сохранить**");
  const draft = reportRequestText({root:"/Vault/Материалы"}, {
    template:{id:"owner", title:ownerText, body:""}, title:ownerText, body:"Карточка",
    sources:[{path:"Notes/Русский.md", line:8, quote:"Следующий шаг", claim:"Личное"}],
  });
  assert.match(draft, /Template “Сохранить”, ID owner/);
  assert.match(draft, /Owner’s text\nКарточка/);
  assert.match(draft, /Notes\/Русский.md · line 8\nQuotation: Следующий шаг\nClaim: Личное/);
  assert.ok(draft.endsWith("/Vault/Материалы"));
});

test("all marked workspace copy has an English entry, including navigation and accessibility", async () => {
  const web = new URL("../second_brain/web/", import.meta.url);
  for (const name of await readdir(web)) {
    if (!name.endsWith(".js") || name === "workspace-messages-en.js") continue;
    const source = await readFile(new URL(name, web), "utf8");
    for (const [, literal] of source.matchAll(/\buiText\(("(?:\\.|[^"\\])*")\)/g)) {
      const key = JSON.parse(literal);
      assert.ok(Object.hasOwn(enMessages, key), name + " is missing a translation for " + literal);
    }
  }
  for (const [key, value] of Object.entries(enMessages)) {
    assert.ok(value.trim() && !/[а-яё]/i.test(value), key);
    assert.equal(value.match(/^\s*/)[0], key.match(/^\s*/)[0], key);
    assert.equal(value.match(/\s*$/)[0], key.match(/\s*$/)[0], key);
  }
  const page = await readFile(new URL("en/workspace.html", web), "utf8");
  assert.match(page, /<html lang="en">/);
  assert.match(page, /href="#content">Skip to content/);
  assert.match(page, /aria-label="Second Brain — vault overview"/);
  assert.match(page, /aria-controls="workspace-nav"/);
  assert.doesNotMatch(page, /[а-яё]/i);
});
