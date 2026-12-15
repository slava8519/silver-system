import assert from "node:assert/strict";
import test from "node:test";
import {liveInline} from "../second_brain/web/shared/markdown-live-inline.js";
import {createDocument} from "./helpers/dom-fake.mjs";

function render(source) {
  globalThis.document = createDocument();
  const line = document.createElement("div");
  liveInline(line, source);
  assert.equal(line.textContent, source);
  return line;
}

function hideSyntax(line) {
  for (const delimiter of line.querySelectorAll(".md-syntax")) delimiter.remove();
  return line.textContent;
}

test("live tokens retain source ranges while nested emphasis remains semantic", () => {
  const line = render("==**Важно** *сейчас*== и ***завтра***, ~~позже~~.");
  const mark = line.querySelector('[data-md-token="highlight"]');
  assert.equal(mark.textContent, "==**Важно** *сейчас*==");
  assert.equal(mark.querySelector('mark [data-md-token="bold"]').textContent, "**Важно**");
  assert.equal(mark.querySelector("strong").textContent, "Важно");
  assert.equal(line.querySelector("em strong").textContent, "завтра");
  assert.equal(line.querySelector("del").textContent, "позже");
  assert.equal(hideSyntax(line), "Важно сейчас и завтра, позже.");
});

test("code run widths, padding and escaped punctuation stay editable and literal", () => {
  const line = render("  `` `==код==` `` и \\*текст\\* с file_name_part <img src=x> &amp; ^block");
  assert.equal(line.querySelector("code").textContent, "`==код==`");
  assert.equal(line.querySelector("mark, img, em, [id]"), null);
  assert.deepEqual(line.querySelectorAll(".md-syntax").map(part => part.textContent), ["`` ", " ``", "\\", "\\"]);
  assert.equal(hideSyntax(line), "  `==код==` и *текст* с file_name_part <img src=x> &amp; ^block");
});

test("aliases and Markdown links reveal their raw destinations without navigating", () => {
  const line = render("[[Notes/Путь.md]] [[Путь#Место| Путь ]] [[Раздел\\|здесь]] [а\\]б](<x y>) [⚠](javascript:alert(1))");
  assert.equal(line.querySelector("a, [href], [src]"), null);
  assert.equal(line.querySelectorAll(".md-link").length, 5);
  assert.equal(hideSyntax(line), "Путь Путь здесь а]б ⚠");
});

test("each incremental edit, including unpaired markers, retains exact text and offsets", () => {
  const sample = "  🪻 __по *строке*__ [[папка/|]] [[|а]] **[текст](a(b)c)** ``` ` ```  **нет конца ~~";
  for (let end = 0; end <= sample.length; end++) render(sample.slice(0, end));
  const line = render("**нет конца ~~");
  assert.equal(line.querySelector("[data-md-token]"), null);
});
