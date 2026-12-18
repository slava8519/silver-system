import assert from "node:assert/strict";
import test from "node:test";
import {formatMarkdown} from "../second_brain/web/shared/markdown-format.js";
import {recordDocument, recordSection} from "../second_brain/web/shared/record-document.js";
import {reportDocument, reportPlainText} from "../second_brain/web/shared/report-document.js";
import {createDocument, makeElement} from "./helpers/dom-fake.mjs";

const body = [
  "## Повестка поездки",
  "",
  "- **Выезд**",
  "    - Изменили маршрут.",
  "\t  - Остался один открытый вопрос.",
  "\t\t- [ToDo] Согласовать окно въезда.",
  "    - [Расписание](https://example.org/train)",
  "- <img src=x> — запись автора.",
].join("\n");

test("agenda keeps four list levels and returns to the right parent after dedenting", () => {
  globalThis.document = createDocument();
  const doc = reportDocument(body);
  const top = doc.elements("ul")[0].elements("li");
  const second = top[0].elements("ul")[0].elements("li");
  const third = second[0].elements("ul")[0].elements("li");
  const fourth = third[0].elements("ul")[0].elements("li");
  assert.equal(top[0].elements("strong")[0].textContent, "Выезд");
  assert.equal(top.length, 2);
  assert.equal(second.length, 2);
  assert.equal(second[1].textContent, "Расписание");
  assert.equal(third.length, 1);
  assert.equal(fourth.length, 1);
  assert.equal(fourth[0].textContent, "[ToDo] Согласовать окно въезда.");
  assert.equal(top[1].textContent, "<img src=x> — запись автора.");
  assert.equal(top[1].elements("img").length, 0);
});

test("chat copy keeps the original indentation, task markers, link target and plain headings", () => {
  globalThis.document = createDocument();
  assert.equal(reportPlainText(body), body
    .replace("## Повестка", "Повестка")
    .replace("**Выезд**", "Выезд")
    .replace("[Расписание](https://example.org/train)", "Расписание (https://example.org/train)"));
  assert.equal(reportPlainText("Пример\n\n```\n**данные**\n```"), "Пример\n\n**данные**");
});

test("highlight, emphasis combinations and exact backtick spans survive the editor preview and plain-text copy", () => {
  globalThis.document = createDocument();
  const body = [
    "==**Важно**: <img src=x>==, ~~отложено~~, ***сегодня*** и **_завтра_**.",
    "`==буквально==` и `` `a|b` ``.", "", "\\==без выделения\\==",
    "", "| Код | Срок |", "| --- | --- |", "| `` `a|b` `` | ==сейчас== |",
    "", "```md", "==исходник==", "```"
  ].join("\n");
  const doc = reportDocument(body);
  const [paragraph, escaped] = doc.elements("p");
  const [mark] = paragraph.elements("mark");
  assert.equal(mark.elements("strong")[0].textContent, "Важно");
  assert.equal(mark.textContent, "Важно: <img src=x>");
  assert.equal(mark.elements("img").length, 0);
  assert.equal(paragraph.elements("del")[0].textContent, "отложено");
  assert.equal(paragraph.elements("em")[0].elements("strong")[0].textContent, "сегодня");
  assert.equal(paragraph.elements("strong")[0].elements("em")[0].textContent, "завтра");
  assert.deepEqual(paragraph.elements("code").map(el => el.textContent), ["==буквально==", "`a|b`"]);
  assert.equal(escaped.textContent, "==без выделения==");
  assert.equal(escaped.elements("mark").length, 0);
  const cells = doc.elements("div")[0].elements("table")[0].elements("tbody")[0].elements("tr")[0].elements("td");
  assert.equal(cells[0].elements("code")[0].textContent, "`a|b`");
  assert.equal(cells[1].elements("mark")[0].textContent, "сейчас");
  assert.equal(doc.elements("pre")[0].textContent.trim(), "==исходник==");
  assert.match(reportPlainText(body), /^Важно: <img src=x>, отложено, сегодня и завтра\.\n==буквально== и `a\|b`\./);
});

test("formatting one word of an emphasized phrase respects the boundaries of code, links and nested marks", () => {
  globalThis.document = createDocument();
  const source = "**Жирный и *курсив***. ***Оба** и курсив*. ==`a == b`==. **[Сайт](https://example.org/x**y)**";
  const link = (label, href) => Object.assign(makeElement("a"), {textContent:label, href});
  const [paragraph] = reportDocument(source, link).elements("p");
  const [bold, linked] = paragraph.elements("strong");
  assert.equal(bold.textContent, "Жирный и курсив");
  assert.equal(bold.elements("em")[0].textContent, "курсив");
  assert.equal(paragraph.elements("em")[0].elements("strong")[0].textContent, "Оба");
  assert.equal(paragraph.elements("mark")[0].elements("code")[0].textContent, "a == b");
  assert.equal(linked.elements("a")[0].href, "https://example.org/x**y");
  assert.equal(reportPlainText("file_name_part и *без конца"), "file_name_part и *без конца");
});

test("a long inline code delimiter at the beginning of a line stays inline after formatting", () => {
  globalThis.document = createDocument();
  const literal = "`a``";
  const edit = formatMarkdown("code", literal, 0, literal.length);
  const body = [edit.replacement + " <!-- скрыто -->", "Дальше", "", "```js", "**в блоке**", "```"].join("\n");
  const doc = reportDocument(body);
  assert.equal(doc.elements("p")[0].elements("code")[0].textContent, literal);
  assert.match(doc.elements("p")[0].textContent, /Дальше$/);
  assert.deepEqual(doc.elements("pre").map(el => el.textContent), ["**в блоке**\n"]);
  assert.equal(reportPlainText(body), literal + " \nДальше\n\n**в блоке**");
});

test("heading levels stay distinct inside a card and consecutive quoted lines stay together", () => {
  globalThis.document = createDocument();
  const source = "# Раздел\n  ## Подраздел\n### Детали\n > Первая строка\n> **вторая**\n>\n> Новый абзац\nДальше";
  const doc = reportDocument(source);
  assert.deepEqual(doc.elements("h2").map(el => [el.className, el.textContent]),
    [["markdown-heading-1", "Раздел"], ["markdown-heading-2", "Подраздел"]]);
  assert.equal(doc.elements("h3")[0].textContent, "Детали");
  const [quote] = doc.elements("blockquote");
  assert.equal(doc.elements("blockquote").length, 1);
  assert.deepEqual(quote.elements("p").map(el => el.textContent), ["Первая строка\nвторая", "Новый абзац"]);
  assert.equal(quote.elements("p")[0].elements("strong")[0].textContent, "вторая");
  assert.equal(doc.elements("p")[0].textContent, "Дальше");
});

test("copying a report omits editor comments and preserves literal Markdown examples", () => {
  globalThis.document = createDocument();
  const body = [
    "## Выпуск", "", "    - Готово. <!-- личная пометка", "ещё один черновик --> Проверено.",
    "<!--", "не отправлять", "-->", "В примере `<!-- текст -->`.",
    "~~~~", "    <!-- в коде -->", "~~~", "**сохранить**", "~~~~", "Итог <!-- скрыт --> виден."
  ].join("\n");
  const copy = reportPlainText(body);
  assert.equal(copy, [
    "Выпуск", "", "    - Готово. ", " Проверено.", "В примере <!-- текст -->.",
    "    <!-- в коде -->", "~~~", "**сохранить**", "Итог  виден."
  ].join("\n"));
  const rendered = reportDocument(body).textContent;
  for (const draft of ["личная пометка", "черновик", "не отправлять", "скрыт"]) assert.ok(!rendered.includes(draft));
  assert.ok(rendered.includes("<!-- текст -->"));
  assert.ok(rendered.includes("    <!-- в коде -->\n~~~\n**сохранить**"));
});

test("Setext and ATX sections share navigation, title omission and readable text", () => {
  globalThis.document = createDocument();
  const source = [
    "Название", "===", "", "Итог", "**проверки**", "---", "Принято.", "",
    "| Этап | Итог |", "| --- | --- |", "| Работа | 7 |", "---", "",
    "- Пункт", "  Продолжение", "  ---", "", "```md", "Образец", "===", "```",
    "", "### Следующий шаг"
  ].join("\n");
  const reader = reportDocument(source, null, {omitTitle:"Название"});
  const headings = reader.children.filter(child => /^H[1-6]$/.test(child.tagName));
  assert.deepEqual(headings.map(el => [el.className, el.textContent]), [
    ["markdown-heading-2", "Итог проверки"], ["markdown-heading-3", "Следующий шаг"]
  ]);
  assert.equal(headings[0].elements("strong")[0].textContent, "проверки");
  const container = {querySelectorAll:() => headings};
  assert.equal(recordSection(container, "итог-проверки"), headings[0]);
  assert.equal(recordSection(container, "Следующий шаг"), headings[1]);
  assert.equal(reader.elements("hr").length, 1);
  assert.equal(reportPlainText("Итог\nпроверки\n====\nРешение."), "Итог проверки\nРешение.");
});

test("card reader formats a note and opens headings, named wiki links and original evidence in the workspace", () => {
  globalThis.document = createDocument();
  const record = {id:"kit", path:"Directions/Workshop/Набор.md", title:"Набор", vaultName:"Демо"};
  const link = (label, href) => {
    const a = document.createElement("a");
    a.textContent = label;
    a.href = href;
    return a;
  };
  const digest = "af".repeat(32);
  const markdown = [
    "# Набор", "", "## Окна проверки", "Окно выбрано. ^window", "", "**Ход** и _срок_. Читайте [[Projects/Замена#Порядок|план]].",
    "[Сверка](<../../Notes/Сверка дат.md#Итоги>) [в начало](#Окна%20проверки) [[Проверка]]", "",
    "| Окно | В работе |", "| --- | --- |", "| [[Projects/План\\|Май]] | `A|B` |", "",
    "- [x] Собрано", "- [ ] <img src=x onerror=alert(1)>", "",
    "[Квартал](../../Archive/ProjectHistory/kit/2026-Q2-" + digest + ".md#Май)", "",
    "![[Sources/Attachments/Летний день.PNG|Снимок]] · [[Archive/Проверки/Смена.pdf|Памятка]] · [[Итог 08.06.26|Отчёт]]",
    "[Источник, строка 17](../../Sources/Originals/" + digest + ".txt) [сайт](https://example.org/)", "",
    "~~~", "[[Совпадение|не ссылка]]", "~~~", "<!-- внутренний маркер -->",
    "[плохая ссылка](javascript:alert(1)) [наружу](../../../file.md) [[.hidden/Secret|скрытая]]",
  ].join("\n");
  const doc = recordDocument(record, markdown, {link}, {omitTitle:record.title});
  const all = (node, tag) => node.all(tag);
  assert.deepEqual(all(doc, "H2").map(el => el.textContent), ["Окна проверки"]);
  assert.equal(recordSection({querySelectorAll:() => all(doc,"H2")}, "окна-проверки").textContent, "Окна проверки");
  const block = recordSection({querySelectorAll:() => all(doc, "P")}, "^window");
  assert.equal(block.textContent, "Окно выбрано.");
  assert.equal(all(doc, "STRONG")[0].textContent, "Ход");
  assert.equal(all(doc, "EM")[0].textContent, "срок");
  const byName = new Map(all(doc, "A").map(a => [a.textContent, a]));
  function route(label) { return new URLSearchParams(byName.get(label).href.split("?")[1]); }
  assert.equal(route("план").get("path"), "Projects/Замена.md");
  assert.equal(route("план").get("section"), "Порядок");
  assert.equal(route("Сверка").get("path"), "Notes/Сверка дат.md");
  assert.equal(route("Проверка").get("short"), "1");
  assert.equal(route("Май").get("path"), "Projects/План.md");
  assert.equal(route("Квартал").get("path"), "Archive/ProjectHistory/kit/2026-Q2-" + digest + ".md");
  assert.equal(route("Квартал").get("section"), "Май");
  assert.equal(route("Снимок").get("file"), "Sources/Attachments/Летний день.PNG");
  assert.equal(route("Памятка").get("file"), "Archive/Проверки/Смена.pdf");
  assert.equal(route("Отчёт").get("path"), "Итог 08.06.26.md");
  assert.match(byName.get("в начало").href, /^#record\/kit\?/);
  assert.equal(byName.get("Оригинал · строка 17").href, "/original/" + digest + "?start=17");
  assert.equal(byName.get("сайт").rel, "noopener noreferrer");
  for (const label of ["плохая ссылка", "наружу", "скрытая", "не ссылка"]) assert.equal(byName.has(label), false);
  assert.equal(all(doc, "TABLE").length, 1);
  assert.equal(all(doc, "TD").length, 2);
  assert.equal(all(doc, "CODE")[0].textContent, "A|B");
  assert.deepEqual(all(doc, "INPUT").map(c => [c.checked, c.disabled]), [[true,true],[false,true]]);
  assert.equal(all(doc, "IMG").length, 0);
  assert.equal(all(doc, "PRE")[0].textContent.trim(), "[[Совпадение|не ссылка]]");
  assert.equal(doc.textContent.includes("внутренний маркер"), false);
});


test("reports open source routes in a new tab and open Markdown references in the reader", () => {
  globalThis.document = createDocument();
  const issue = {path:"Reports/Weekly/Issue.md", vaultName:"Демо"};
  const link = (label, href) => Object.assign(makeElement("a"), {textContent:label, href});
  const body = "[цитата](/report-source/123?index=1) [Гант](/#plan/period) [заметка](../../Notes/Proof.md#Итог) [[Proof]]";
  const doc = recordDocument(issue, body, {link}, {reportLinks:true});
  const [source, gantt, note, short] = doc.elements("p")[0].elements("a");
  assert.equal(source.href, "/report-source/123?index=1");
  assert.equal(gantt.href, "/#plan/period");
  assert.equal(source.target, "_blank");
  assert.equal(gantt.target, "_blank");
  assert.equal(new URLSearchParams(note.href.split("?")[1]).get("section"), "Итог");
  assert.equal(new URLSearchParams(short.href.split("?")[1]).get("path"), "Proof.md");
  const invalid = [
    "/source/../api/workspace", "/source/%2e%2e/api/workspace",
    "/original/name%2F..%2F..%2Fapi/workspace", "/evidence/./path", "/report-source/%zz", "//other/source/item",
  ];
  for (const href of invalid) {
    const body = recordDocument(issue, "[external](" + href + ")", {link}, {reportLinks:true});
    assert.equal(body.elements("p")[0].elements("a").length, 0, href);
  }
});

test("recordDocument resolves both Russian and English legacy plan snapshot line citations", () => {
  globalThis.document = createDocument();
  const issue = {path:"Reports/Weekly/Issue.md", vaultName:"Demo"};
  const link = (label, href) => Object.assign(makeElement("a"), {textContent:label, href});
  const legacySnapshotLinks = {
    "Plans/Week-42.md": {
      "12": {plan:"plan-42", task:"task-ru"},
      "17": {plan:"plan-42", task:"task-en"},
      "0": {plan:"plan-42", task:"task-zero"},
    },
  };
  const markdown = [
    "[План · строка 12](<../../Plans/Week-42.md#Итог цикла>)",
    "[Plan · line 17](<../../Plans/Week-42.md#Cycle summary>)",
    "[Plan · line 0](<../../Plans/Week-42.md#Cycle summary>)",
  ].join(" ");
  const doc = recordDocument(issue, markdown, {link}, {reportLinks:true, legacySnapshotLinks});
  const links = doc.elements("p")[0].elements("a");
  assert.equal(links.length, 3);
  assert.equal(links[0].href, "/source/plan-42?kind=snapshot&member=task-ru#cited-line");
  assert.equal(links[0].textContent, "План · строка 12");
  assert.equal(links[1].href, "/source/plan-42?kind=snapshot&member=task-en#cited-line");
  assert.equal(links[1].textContent, "Plan · line 17");
  assert.ok(links[2].href.startsWith("obsidian://open?"));
});
