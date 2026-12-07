import assert from "node:assert/strict";
import test from "node:test";
import {formatMarkdown} from "../second_brain/web/shared/markdown-format.js";

function apply(id, value, start, end = start) {
  const change = formatMarkdown(id, value, start, end);
  if (!change) return {value, start, end, selected:value.slice(start, end)};
  const {from, to, replacement, selectionStart, selectionEnd} = change;
  const result = value.slice(0, from) + replacement + value.slice(to);
  assert.ok(0 <= selectionStart && selectionStart <= selectionEnd && selectionEnd <= result.length);
  return {value:result, start:selectionStart, end:selectionEnd, selected:result.slice(selectionStart, selectionEnd)};
}

function repeat(id, state) { return apply(id, state.value, state.start, state.end); }

test("inline commands toggle a selection, including placeholders and nested emphasis", () => {
  for (const [id, marker] of [["bold", "**"], ["italic", "*"], ["strike", "~~"], ["highlight", "=="]]) {
    const note = apply(id, "🌲Смола в пробе", 2, 7);
    assert.equal(note.value, "🌲" + marker + "Смола" + marker + " в пробе");
    assert.equal(note.selected, "Смола");
    assert.equal(repeat(id, note).value, "🌲Смола в пробе");
    assert.equal(apply(id, "", 0).selected, "текст");
  }
  const plain = "срок";
  const bold = apply("bold", plain, 0, plain.length);
  const both = repeat("italic", bold);
  assert.equal(both.value, "***срок***");
  assert.equal(repeat("italic", both).value, bold.value);
  assert.equal(repeat("bold", both).value, "*срок*");
  const underscores = apply("italic", "__срок__", 2, 6);
  assert.equal(underscores.value, "___срок___");
  assert.equal(repeat("bold", underscores).value, "_срок_");
  assert.equal(apply("italic", "март и май", 5, 7).value, "март *и* май");
  assert.equal(apply("bold", "**срок**", 0, 8).value, plain);
});

test("inline styling formats individual lines and preserves blank lines", () => {
  const original = "Обсудить стенд.\n\n  Передать смене.";
  const marked = apply("highlight", original, 0, original.length);
  assert.equal(marked.value, "==Обсудить стенд.==\n\n  ==Передать смене.==");
  assert.equal(repeat("highlight", marked).value, original);
  const coded = apply("code", original, 0, original.length);
  assert.equal(repeat("code", coded).value, original);
});

test("code preserves literal backticks, leading and trailing spaces and Unicode", () => {
  for (const [word, markdown] of [["код", "`код`"], ["a`b", "``a`b``"], ["`a``", "``` `a`` ```"],
    ["  🌲  ", "`   🌲   `"], ["   ", "`   `"]]) {
    const code = apply("code", word, 0, word.length);
    assert.equal(code.value, markdown);
    assert.equal(code.selected, word);
    assert.equal(repeat("code", code).value, word);
  }
});

test("links leave the editable URL or note name selected", () => {
  const link = apply("link", "Протокол [A]", 0, 12);
  assert.equal(link.value, "[Протокол \\[A\\]](https://)");
  assert.equal(link.selected, "https://");
  assert.equal(repeat("link", link).value, link.value);
  const wiki = apply("wiki", "План", 0, 4);
  assert.equal(wiki.value, "[[План]]");
  assert.equal(wiki.selected, "План");
  assert.equal(repeat("wiki", wiki).value, "План");
});

test("line commands convert the current line and retain the caret in its text", () => {
  const original = "Начало\n## Маршрут\nКонец";
  const position = original.indexOf("шрут");
  const changed = apply("h3", original, position);
  assert.equal(changed.value, "Начало\n### Маршрут\nКонец");
  assert.equal(changed.value.slice(changed.start, changed.end + 4), "шрут");
  assert.equal(repeat("h3", changed).value, "Начало\nМаршрут\nКонец");
  assert.equal(apply("h1", original, original.length).value, "Начало\n## Маршрут\n# Конец");
  assert.equal(apply("task", "первая\n  ", 9).selected, "Задача");
  assert.equal(apply("h2", "# [x] Важный заголовок", 5).value, "## [x] Важный заголовок");
  assert.equal(apply("task", "- [x]", 5).value, "");
  assert.equal(apply("h2", "#", 0).selected, "Заголовок");
});

test("multiline lists convert existing markers, leave blank lines and exclude the line after a trailing LF", () => {
  const original = "- Первая\n  5) Вложенная\n\n- [x] Готовая\nСоседняя";
  const end = original.indexOf("Соседняя");
  const tasks = apply("task", original, 2, end);
  assert.equal(tasks.value, "- [ ] Первая\n  - [ ] Вложенная\n\n- [x] Готовая\nСоседняя");
  assert.equal(tasks.end, tasks.value.indexOf("Соседняя"));
  const ordered = repeat("ordered", tasks);
  assert.equal(ordered.value, "1. Первая\n  1. Вложенная\n\n2. Готовая\nСоседняя");
  assert.equal(repeat("ordered", ordered).value, "Первая\n  Вложенная\n\nГотовая\nСоседняя");
  assert.equal(apply("bullet", "1. Один\n2. Два", 0, 14).value, "- Один\n- Два");
});

test("quotes toggle whole selected lines without removing literal list markers", () => {
  const original = "Один\n- Два";
  const quoted = apply("quote", original, 1, original.length);
  assert.equal(quoted.value, "> Один\n> - Два");
  assert.equal(repeat("quote", quoted).value, original);
});

test("blocks occupy separate paragraphs and keep the surrounding and selected text", () => {
  const body = "до\n```\nпосле";
  const fence = apply("fence", body, 3, 6);
  assert.equal(fence.value, "до\n\n````\n```\n````\n\nпосле");
  assert.equal(fence.selected, "```");
  const original = "до | A | B\nпосле";
  const table = apply("table", original, 2, 10);
  assert.ok(table.value.startsWith("до | A | B\n\n| Столбец 1 | Столбец 2 |\n"));
  assert.ok(table.value.endsWith("|\n\nпосле"));
  assert.equal(table.selected, "Столбец 1");
  const divider = apply("divider", "До", 0, 2);
  assert.equal(divider.value, "До\n\n---\n\n");
  assert.equal(divider.end, divider.value.length);
  const between = apply("divider", "До\n\nПосле", 2);
  assert.equal(between.value.slice(between.start), "После");
});
