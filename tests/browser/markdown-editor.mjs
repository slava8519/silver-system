import assert from "node:assert/strict";
import {readFile, writeFile} from "node:fs/promises";
import {setTimeout as delay} from "node:timers/promises";
import {checkLiveEditing} from "./markdown-live.mjs";
import {connectPage} from "./chromium.mjs";

const [portFile, base, fixture] = process.argv.slice(2);
const {card, project, issue, template, plan, task, predecessor, closed, issuePath} = JSON.parse(fixture);
const {command, diagnostics, close} = await connectPage(portFile);
const dialog = 'document.querySelector("dialog.editor-dialog[open]")';
const textarea = `${dialog}?.querySelector('textarea[name="body"], textarea[name="text"], .markdown-editor textarea')`;
const live = `${dialog}?.querySelector(".markdown-live[contenteditable]")`;
const quote = JSON.stringify;

async function evaluate(expression) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression, returnByValue:true, awaitPromise:true});
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

async function until(expression) {
  const deadline = Date.now() + 7000;
  do {
    const value = await evaluate(expression);
    if (value) return value;
    await delay(40);
  } while (Date.now() < deadline);
  const visible = await evaluate("document.body?.innerText.slice(-2500)");
  throw Error(`Timed out waiting for ${expression}\n${visible}\n${diagnostics.join("\n")}`);
}

async function click(label, scope = "document") {
  const button = `[...(${scope}?.querySelectorAll('button,a,summary') || [])]
    .find(el => el.textContent.trim() === ${quote(label)} && el.checkVisibility() && !el.disabled)`;
  await clickElement(button);
}

async function clickElement(button) {
  const {x, y} = await until(`(() => {
    const el = ${button}; if (!el) return;
    el.scrollIntoView({block:"center", inline:"nearest"});
    const r = el.getBoundingClientRect();
    return {x:r.left+r.width/2, y:r.top+r.height/2};
  })()`);
  for (const type of ["mousePressed", "mouseReleased"]) {
    await command("Input.dispatchMouseEvent", {type, x, y, button:"left", clickCount:1});
  }
}

async function key(name, code, modifiers = 0) {
  const keyCode = {Escape:27, Enter:13, Tab:9, KeyI:73, KeyK:75, KeyS:83, KeyZ:90, KeyA:65, Backspace:8, ArrowLeft:37, ArrowRight:39}[code];
  for (const type of [code === "Enter" ? "keyDown" : "rawKeyDown", "keyUp"]) {
    await command("Input.dispatchKeyEvent", {type, key:name, code, modifiers, windowsVirtualKeyCode:keyCode,
      ...(type === "keyDown" ? {text:"\r"} : {})});
  }
}

const palette = `${dialog}?.querySelector(".markdown-palette")`;
const disclosure = `${dialog}?.querySelector(".markdown-editor button[aria-expanded]")`;
const paletteOpen = `${palette}?.checkVisibility() && ${disclosure}.getAttribute("aria-expanded") === "true"`;

async function openFormats() {
  await clickElement(disclosure);
  await until(paletteOpen);
}

// Run in Chromium. Each block contains a source line, including hidden delimiters.
function editorRange(editor, text) {
  const lines = [...editor.children];
  const start = lines.map(line => line.textContent).join("\n").indexOf(text);
  if (start < 0) throw Error("Missing editor text: " + text);
  function point(offset) {
    for (const line of lines) {
      if (offset > line.textContent.length) {
        offset -= line.textContent.length + 1;
        continue;
      }
      const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const node = walker.currentNode;
        if (offset <= node.length) return [node, offset];
        offset -= node.length;
      }
      return [line, 0];
    }
    throw Error("Selection outside editor");
  }
  const range = document.createRange();
  range.setStart(...point(start));
  range.setEnd(...point(start + text.length));
  return range;
}

async function selectText(text) {
  await evaluate(`(() => {
    const field = ${live};
    field.focus();
    const range = (${editorRange})(field, ${quote(text)});
    getSelection().removeAllRanges();
    getSelection().addRange(range);
  })()`);
}

function selectedText() {
  return evaluate("getSelection().toString()");
}

// Measure the rendered text, allowing for variable-width fonts and hidden syntax.
async function dragSelectWord(word) {
  await evaluate(`(() => {
    const field = ${live};
    getSelection().collapse(field.lastElementChild, field.lastElementChild.childNodes.length);
    field.firstElementChild.scrollIntoView({block:"center"});
  })()`);
  // selectionchange can arrive after a paint. Wait for the previous word's
  // Markdown markers to fold before measuring the next word's position.
  await until(`!${live}.querySelector(".md-active")`);
  const points = await evaluate(`(async () => {
    const field = ${live};
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const rect = (${editorRange})(field, ${quote(word)}).getBoundingClientRect();
    return {from:rect.left + 1, to:rect.right - 1, y:rect.top + rect.height/2};
  })()`);
  await command("Input.dispatchMouseEvent", {type:"mousePressed", x:points.from, y:points.y, button:"left", buttons:1, clickCount:1});
  await command("Input.dispatchMouseEvent", {type:"mouseMoved", x:points.to, y:points.y, button:"left", buttons:1});
  await command("Input.dispatchMouseEvent", {type:"mouseReleased", x:points.to, y:points.y, button:"left", clickCount:1});
  assert.equal(await selectedText(), word);
}

async function useFormat(format, scope = palette) {
  const selector = quote(`[data-format="${format}"]`);
  await clickElement(`[...(${scope}?.querySelectorAll(${selector}) || [])].find(el => el.checkVisibility())`);
  await until(`document.activeElement === ${live}`);
}

function availableFormats() {
  return evaluate(`[...${palette}.querySelectorAll("[data-format]")]
    .filter(el => el.checkVisibility() && !el.disabled).map(el => el.dataset.format)`);
}

async function writeText(value) {
  await until(`${live}?.checkVisibility() && ${live}.isContentEditable`);
  assert.equal(await evaluate(`${textarea}.checkVisibility()`), false);
  assert.equal(await evaluate(`${dialog}.querySelector(".markdown-preview, .markdown-editor .markdown-mode")`), null);
  assert.ok(await evaluate(`[...${dialog}.querySelectorAll(".markdown-editor button")].every(el => el.textContent.trim() !== "Предпросмотр")`));
  await evaluate(`${live}.focus(); getSelection().selectAllChildren(${live})`);
  await command("Input.insertText", {text:value});
  assert.equal(await evaluate(`${textarea}.value`), value);
  assert.equal(await evaluate(`[...${live}.children].map(line => line.textContent).join("\\n")`), value);
}

async function viewport(width, height) {
  await command("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor:1, mobile:width < 600});
}

async function checkDialog(compact = false) {
  await until(`${dialog}?.matches(":modal")`);
  const geometry = await evaluate(`(() => {
    const r = ${dialog}.getBoundingClientRect();
    return {
      edges: [r.left, r.top, innerWidth - r.right, innerHeight - r.bottom],
      width: r.width,
      compact: ${dialog}.classList.contains("editor-dialog--compact"),
    };
  })()`);
  if (compact) {
    assert.equal(geometry.compact, true, "Expected compact dialog modifier");
    assert.ok(geometry.width > 200 && geometry.width <= 580 && geometry.edges.every(edge => edge >= 10),
      `Expected centered compact dialog, got: ${JSON.stringify(geometry)}`);
  } else {
    assert.equal(geometry.compact, false, "Expected full dialog without compact modifier");
    assert.ok(geometry.edges.every(edge => Math.abs(edge) <= 2), `Expected full workspace, gaps: ${geometry.edges}`);
  }
  assert.ok(await evaluate(`${dialog}.contains(document.activeElement)`));
  const actions = await evaluate(`(() => {
    const editor = ${dialog};
    const buttons = [...editor.querySelectorAll("button")].filter(el => el.checkVisibility());
    const exits = buttons.filter(el => ["Закрыть", "Отмена", "Отменить"].includes(el.textContent.trim()));
    const save = buttons.find(el => el.type === "submit");
    const cancel = exits.find(el => el.textContent.trim() === "Отменить");
    if (!save || !cancel) return {labels:exits.map(el => el.textContent)};
    const left = save.getBoundingClientRect(), right = cancel.getBoundingClientRect();
    return {labels:exits.map(el => el.textContent), adjacent:save.nextElementSibling === cancel,
      sameRow:Math.abs((left.top + left.bottom) - (right.top + right.bottom)) < 4,
      gap:right.left - left.right, fits:left.left >= 0 && right.right <= innerWidth + 1};
  })()`);
  assert.deepEqual(actions.labels, ["Отменить"], "Expected one exit action in the editor");
  assert.ok(actions.adjacent && actions.sameRow && actions.fits && actions.gap >= 0 && actions.gap <= 32,
    `Cancel should be directly beside the submit button: ${JSON.stringify(actions)}`);
}

async function visit(hash, selector = "") {
  await command("Page.navigate", {url:base + hash});
  const target = "main#content:not([aria-busy=true])" + (selector ? " " + selector : "");
  await until(`location.hash === ${quote(hash)} && document.querySelector(${quote(target)})`);
}

try {
  await viewport(1366, 650);
  await visit("#records", ".record-list");
  await click("Создать карточку");
  await until("document.querySelector('input[name=title]')");
  await evaluate("document.querySelector('input[name=title]').focus()");
  await command("Input.insertText", {text:"Черновик пробы"});
  await evaluate("document.querySelector('.markdown-live').focus()");
  await command("Input.insertText", {text:"Кедр и ветивер."});
  await evaluate("history.back()");
  await click("Вернуться к правке");
  assert.equal(await evaluate("document.querySelector('textarea[name=body]').value"), "Кедр и ветивер.");
  await click("Отменить");
  await click("Закрыть без сохранения");
  await until("location.hash === '#records' && document.querySelector('.record-list')");
  await click("Создать карточку");
  await until("document.querySelector('input[name=title]')");
  assert.equal(await evaluate("document.querySelector('input[name=title]').value"), "");
  await evaluate("document.querySelector('input[name=title]').focus()");
  await command("Input.insertText", {text:"Сохранённая проба"});
  await click("Сохранить");
  await until("document.querySelector('.record-head h1')?.textContent === 'Сохранённая проба'");

  // Keyboard activation enters the inspector on desktop, including an already selected row.
  await visit("#plan/" + plan + "?task=" + task);
  const rowButton = `document.querySelector('[data-selection="${task}"]')`;
  await until(rowButton);
  await evaluate(rowButton + ".focus()");
  await key("Enter", "Enter");
  await until("document.activeElement === document.querySelector('.gantt-inspector h2')");
  await key("Tab", "Tab");
  assert.ok(await evaluate("Boolean(document.activeElement.closest('.gantt-inspector'))"));
  await key("Escape", "Escape");
  await until(`document.activeElement === ${rowButton} && !document.querySelector('.gantt-inspector')`);
  await key("Enter", "Enter");
  await until("document.activeElement === document.querySelector('.gantt-inspector h2')");
  async function checkSource(selector, marker) {
    const url = await until(`document.querySelector(${quote(selector)})?.href`);
    assert.equal(new URL(url).origin, new URL(base).origin);
    const highlighted = await evaluate(`(async () => {
      const html = await (await fetch(${quote(url)})).text();
      return new DOMParser().parseFromString(html, "text/html").querySelector('#cited-line')?.textContent;
    })()`);
    assert.ok(highlighted?.includes(marker), "Expected the exact cited row: " + marker);
    return url;
  }
  const dependencySource = await checkSource(
    ".gantt-link-source",
    "- [Подготовить блоттеры](%D0%9F%D0%BE%D0%B4%D0%B3%D0%BE%D1%82%D0%BE%D0%B2%D0%B8%D1%82%D1%8C%20%D0%B1%D0%BB%D0%BE%D1%82%D1%82%D0%B5%D1%80%D1%8B.md)"
  );
  assert.equal(new URL(dependencySource).searchParams.get("member"), predecessor);
  const dependencyHtml = await evaluate(`(async () => await (await fetch(${quote(dependencySource)})).text())()`);
  assert.equal(dependencyHtml.includes("predecessor-id:"), false);
  await visit("#plan/" + closed + "?task=" + task);
  const snapshot = await checkSource(".cycle-row a[href*='kind=snapshot']", "Сравнить пробы");
  await visit("#plan/" + closed + "?task=" + predecessor);
  assert.notEqual(await checkSource(".cycle-row a[href*='kind=snapshot']", "Подготовить блоттеры"), snapshot);
  await visit("#records", ".record-list");
  await visit("#record/" + card, ".record-head");
  await click("Редактировать");
  await checkDialog();
  await until(`${live}?.innerText.includes("Стенд доступен.")`);
  await key("Tab", "Tab");
  assert.ok(await evaluate(`${dialog}.contains(document.activeElement)`));
  await key("Escape", "Escape");
  await until(`!${dialog}`);
  assert.equal(await evaluate("document.activeElement.textContent.trim()"), "Редактировать");

  await click("Редактировать");
  await checkLiveEditing({evaluate, command, key, writeText, selectText, clickElement, live, textarea});
  const plain = "## Стенд\n\nДиски заменены.\n\nПроверка\n\nПервый диск\nВторой диск\n\n" +
    "| Узел | Статус |\n| --- | --- |\n| Система | Готова |";
  await writeText(plain);
  await selectText("Диски заменены.");
  await key("i", "KeyI", 2);
  assert.ok((await evaluate(`${textarea}.value`)).includes("*Диски заменены.*"));
  assert.equal(await evaluate(`${live}.querySelector("em").innerText`), "Диски заменены.");
  await key("z", "KeyZ", 2);
  assert.equal(await evaluate(`${textarea}.value`), plain);
  await selectText("Диски заменены.");
  await useFormat("bold", `${dialog}.querySelector(".markdown-format")`);
  assert.equal(await selectedText(), "Диски заменены.");
  assert.equal(await evaluate(`${live}.querySelector("strong").innerText`), "Диски заменены.");

  await selectText("Проверка");
  await until(`!${live}.innerText.includes("**")`);
  await clickElement(`${live}.querySelector("strong")`);
  await until(`${live}.innerText.includes("**Диски заменены.**")`);
  await selectText("Проверка");
  await until(`!${live}.innerText.includes("**")`);
  await key("k", "KeyK", 4);
  assert.equal(await selectedText(), "https://");
  await key("z", "KeyZ", 2);
  assert.equal(await evaluate(`${textarea}.value`), plain.replace("Диски заменены.", "**Диски заменены.**"));
  await selectText("Проверка");
  await openFormats();
  await useFormat("highlight");
  assert.equal(await selectedText(), "Проверка");
  await selectText("Первый диск\nВторой диск");
  await useFormat("task");
  const cardText = await evaluate(`${textarea}.value`);
  assert.ok(cardText.includes("- [ ] Первый диск\n- [ ] Второй диск"));
  assert.ok(await evaluate(`[...${live}.querySelectorAll(".md-cell")].some(cell => cell.checkVisibility() && cell.innerText.trim() === "Готова")`));
  assert.equal(await evaluate(`${live}.querySelector("mark").innerText`), "Проверка");
  assert.equal(await evaluate(`${live}.querySelectorAll('input[type="checkbox"]').length`), 2);
  await key("Escape", "Escape");
  assert.equal(await evaluate(`${palette}.checkVisibility()`), false);
  assert.equal(await evaluate(`${textarea}.value`), cardText);
  for (let attempt = 0; attempt < 2; attempt++) {
    await key("Escape", "Escape");
    await until(`${dialog}?.querySelector("dialog.editor-discard:modal")`);
    await key("Escape", "Escape");
    await until(`${dialog}?.matches(":modal") && !${dialog}.querySelector(".editor-discard")`);
    assert.equal(await evaluate(`${textarea}.value`), cardText);
  }
  await key("Escape", "Escape");
  await click("Вернуться к правке", dialog);
  assert.equal(await evaluate(`${textarea}.value`), cardText);
  await evaluate("history.back()");
  await click("Вернуться к правке", dialog);
  assert.equal(await evaluate(`${textarea}.value`), cardText);
  await key("ы", "KeyS", 2);
  await until(`!${dialog} && document.querySelector(".record-prose strong")?.textContent === "Диски заменены."`);
  assert.equal(await evaluate('document.querySelector(".record-prose mark").textContent'), "Проверка");
  assert.equal(await evaluate(`document.querySelectorAll('.record-prose input[type="checkbox"]').length`), 2);

  await evaluate("history.back()");
  // The URL changes before the async catalog render replaces the old card.
  await until('location.hash === "#records" && document.querySelector("main#content:not([aria-busy]) .record-list")');

  await visit("#record/" + project, ".project-brief");
  await click("Изменить", 'document.querySelector(".project-brief")');
  await checkDialog();
  await openFormats();
  const briefFormats = await availableFormats();
  assert.ok(briefFormats.includes("link") && briefFormats.includes("wiki"));
  assert.ok(["h1", "h2", "h3", "bullet", "ordered", "task", "quote", "fence", "divider", "table"]
    .every(id => !briefFormats.includes(id)));
  await key("Escape", "Escape");
  await until(`${dialog}?.open && !${palette}.checkVisibility() && ${disclosure}.getAttribute("aria-expanded") === "false"`);
  assert.ok(await evaluate(`document.activeElement === ${disclosure}`));
  await key("Enter", "Enter");
  await until(`${palette}.checkVisibility()`);
  await key("Tab", "Tab");
  assert.equal(await evaluate("document.activeElement.dataset.format"), "bold");
  await key("Escape", "Escape");
  assert.ok(await evaluate(`document.activeElement === ${disclosure}`));
  await writeText("A");
  await command("Input.insertText", {text:"Б".repeat(2400)});
  assert.equal(await evaluate(textarea + ".value"), "A");
  await key("a", "KeyA", 4);
  await key("Backspace", "Backspace");
  await click("Сохранить", dialog);
  assert.ok(await evaluate(`document.activeElement === ${live} && ${live}.getAttribute('aria-invalid') === 'true'`));
  await writeText("См. Замена диска");
  await selectText("Замена диска");
  await openFormats();
  await useFormat("wiki");
  await click("Сохранить", dialog);
  await until(`!${dialog} && document.querySelector(".project-brief .record-prose a")?.textContent === "Замена диска"`);

  await click("ИТ-проекты", 'document.querySelector(".record-meta")');
  const deskInput = 'document.querySelector(".stream-desk-form input")';
  await clickElement(deskInput);
  await command("Input.insertText", {text:"Запросить протокол"});
  await click("Добавить", 'document.querySelector(".stream-desk-form")');
  await until('document.querySelector(".stream-desk-item")?.innerText.includes("Запросить протокол")');
  await clickElement(deskInput);
  await command("Input.insertText", {text:"Сверить новую дату"});
  await click("Закрыть", 'document.querySelector(".stream-desk-actions")');
  await until(`${deskInput} && !document.querySelector(".stream-desk-item")`);
  assert.equal(await evaluate(`${deskInput}.value`), "Сверить новую дату");

  await viewport(390, 844);
  await visit("#reports/issue?id=" + issue);
  await click("Редактировать текст");
  await checkDialog();
  await viewport(1366, 650);
  await checkDialog();
  const originalIssue = await readFile(issuePath, "utf8");
  await click("Отменить", dialog);
  await until(`!${dialog}`);
  assert.equal(await evaluate("document.activeElement.textContent.trim()"), "Редактировать текст");
  assert.equal(await readFile(issuePath, "utf8"), originalIssue);
  await click("Изменить источники");
  await click("Добавить источник", dialog);
  const claim = `[...${dialog}.querySelectorAll(".report-source-fields input")].at(-1)`;
  await clickElement(claim);
  await command("Input.insertText", {text:"Перепроверить маршрут"});
  await click("Отменить", dialog);
  await click("Вернуться к правке", dialog);
  assert.equal(await evaluate(`${claim}.value`), "Перепроверить маршрут");
  await click("Отменить", dialog);
  await click("Закрыть без сохранения", dialog);
  await until(`!${dialog}`);
  await viewport(390, 844);
  await click("Редактировать текст");
  const issueText = "## Маршрут\n\nВокзал подтверждён.";
  await writeText(issueText);
  await click("Отменить", dialog);
  await until(`${dialog}?.querySelector("dialog.editor-discard:modal")`);
  await click("Вернуться к правке", dialog);
  assert.equal(await evaluate(`${textarea}.value`), issueText);
  assert.equal(await readFile(issuePath, "utf8"), originalIssue);
  await selectText("Вокзал");
  await openFormats();
  const fitsMobile = await evaluate(`(() => {
    const scroll = ${dialog}.querySelector(".editor-dialog-scroll");
    const panel = ${palette}.getBoundingClientRect();
    return scroll.scrollWidth <= scroll.clientWidth + 1 && panel.left >= 0 && panel.right <= innerWidth + 1;
  })()`);
  assert.ok(fitsMobile, "Formatting controls must fit the mobile editor");
  await useFormat("strike");
  assert.equal(await selectedText(), "Вокзал");
  assert.equal(await evaluate(`${live}.querySelector("del").innerText`), "Вокзал");
  await key("z", "KeyZ", 2);
  assert.equal(await evaluate(`${textarea}.value`), issueText);
  await until(`${live}.innerText.includes("Вокзал подтверждён.")`);
  await click("Сохранить", dialog);
  await until(`!${dialog} && document.querySelector(".report-paper .report-prose")?.innerText.includes("Вокзал подтверждён.")`);

  await click("Редактировать текст");
  await writeText("Устаревший черновик.");
  // Reproduce a concurrent Obsidian edit of the same isolated release.
  const oldFile = await readFile(issuePath, "utf8");
  assert.ok(oldFile.includes(issueText));
  await writeFile(issuePath, oldFile.replace("Вокзал подтверждён.", "Внешняя правка."));
  await key("s", "KeyS", 4);
  await until(`/изменил|изменён|верси[яию]/i.test(${dialog}?.innerText || "")`);
  assert.equal(await evaluate(`${textarea}.value`), "Устаревший черновик.");
  await click("Отменить", dialog);
  await click("Закрыть без сохранения", dialog);
  await until(`!${dialog}`);

  await visit("#reports/template?id=" + template);
  await click("Редактировать шаблон");
  await checkDialog();
  await writeText("## Проверка маршрута\n\n**Место уточнено.**");
  await until(`${live}?.querySelector("strong")?.innerText === "Место уточнено."`);
  // A second editor changes only the audience while the first is revising the structure.
  const endpoint = base + "api/reports/template";
  const original = await (await fetch(endpoint + "?id=" + template)).json();
  const other = await fetch(endpoint, {method:"POST", headers:{"X-Brain-Vault":(await (await fetch(new URL(base).origin + "/api/planning-vault")).json()).binding,
    "Content-Type":"application/json", Origin:new URL(base).origin},
    body:JSON.stringify({id:template, revision:original.revision, title:original.title, audience:"Участники поездки",
      guidance:original.guidance, body:original.body})});
  assert.equal(other.status, 200);
  await click("Сохранить новую версию", dialog);
  await click("Сверил с файлом — продолжить правку", dialog);
  await click("Сохранить новую версию", dialog);
  await until(`!${dialog} && document.querySelector('.report-paper .report-prose strong')?.textContent === "Место уточнено."`);
  await click("Версия 1");
  await until('document.querySelector(".report-paper .report-prose")?.innerText.includes("Встреча")');

  await visit("#plan/" + plan + "?task=" + task);
  await click("Коротко", 'document.querySelector(".gantt-inspector-switch")');
  await click("Изменить", 'document.querySelector(".gantt-brief")');
  await checkDialog();
  await writeText("Предварительный итог.");
  // Hold the chart reload after a successful save while the owner chooses a different row.
  await evaluate(`(() => {
    const original = window.fetch;
    window.fetch = async (...args) => {
      if (new URL(args[0], location.href).pathname === "/api/plan") {
        window.fetch = original;
        await new Promise(resolve => window.resumePlanRead = resolve);
      }
      return original(...args);
    };
  })()`);
  await click("Сохранить", dialog);
  await until("typeof window.resumePlanRead === 'function'");
  await click("Изменить", 'document.querySelector(".gantt-brief")');
  assert.ok(!(await evaluate(`!!${dialog}`)));
  const taskButton = id => `document.querySelector('tr[data-task="' + ${quote(id)} + '"] .gantt-task')`;
  await clickElement(taskButton(predecessor));
  await evaluate("window.resumePlanRead(); delete window.resumePlanRead");
  await until(`location.hash.includes(${quote(predecessor)})`);
  await clickElement(taskButton(task));
  await until(`location.hash.includes(${quote(task)})`);
  await click("Коротко", 'document.querySelector(".gantt-inspector-switch")');
  await click("Изменить", 'document.querySelector(".gantt-brief")');
  assert.equal(await evaluate(`${textarea}.value`), "Предварительный итог.");
  await openFormats();
  const ganttFormats = await availableFormats();
  assert.ok(ganttFormats.includes("h3") && !ganttFormats.includes("h1") && !ganttFormats.includes("h2"));
  await key("Escape", "Escape");
  await until(`${dialog}?.open && !${palette}.checkVisibility()`);
  await writeText("Итог\n\nКедр выбран для второй пробы.");
  await selectText("Итог");
  await openFormats();
  await useFormat("h3");
  await click("Сохранить", dialog);
  await until(`!${dialog} && document.querySelector(".gantt-summary-text h3")?.textContent === "Итог"`);
  assert.ok(await evaluate(`location.hash.includes(${quote(task)})`));

  await click("История", 'document.querySelector(".gantt-inspector-switch")');
  await click("Добавить", 'document.querySelector(".gantt-history")');
  await checkDialog();
  await writeText("Сравнение согласовано.");
  await openFormats();
  for (const [word, format, expected] of [
    ["Сравнение", "highlight", "==Сравнение== согласовано."],
    ["согласовано", "italic", "==Сравнение== *согласовано*."],
  ]) {
    await dragSelectWord(word);
    assert.ok(await evaluate(paletteOpen), "Selecting in the editor should keep formatting open");
    await useFormat(format);
    assert.equal(await evaluate(`${textarea}.value`), expected);
    assert.equal(await selectedText(), word);
    assert.ok(await evaluate(paletteOpen), "Formatting should keep the palette open for the next selection");
  }
  await key("Escape", "Escape");
  assert.ok(await evaluate(`${dialog}?.open && !${palette}.checkVisibility() && document.activeElement === ${disclosure}`));
  assert.deepEqual(await evaluate(`[...${live}.querySelectorAll("mark, em")].map(el => el.innerText)`),
    ["Сравнение", "согласовано"]);
  await click("Сохранить", dialog);
  await until(`!${dialog} && document.querySelector('.gantt-inspector[data-pane="history"] .gantt-history')?.innerText.includes("Сравнение согласовано.")`);

  await viewport(1366, 650);
  await click("Изменить даты");
  await checkDialog(true);
  await evaluate(`(() => {
    const field = ${dialog}.querySelector("select"), date = ${dialog}.querySelector('input[type="date"]');
    field.value = "forecast";
    field.dispatchEvent(new Event("change", {bubbles:true}));
    date.value = "2026-11-29";
    date.dispatchEvent(new Event("input", {bubbles:true}));
  })()`);
  await click("Проверить прогноз", dialog);
  await until(`${dialog}?.querySelector(".gantt-date-preview")?.innerText.includes("Зимние пробы")`);
  await click("Сохранить прогноз", dialog);
  await until(`!${dialog} && document.querySelector(".gantt-inspector")?.innerText.includes("Кедр выбран")`);
  assert.ok(await evaluate(`location.hash.includes(${quote(task)})`));
  const percent = 'document.querySelector("tr[data-task] .gantt-percent-edit")';
  await clickElement(percent);
  await until(`${dialog}?.querySelector('input[name="value"]') === document.activeElement`);
  await evaluate(`${dialog}.querySelector('[name="value"]').value = "0"`);
  await click("Сохранить готовность", dialog);
  await until(`!${dialog} && ${percent}?.textContent === "≈0%"`);
  await viewport(390, 844);
  await click("Работа", 'document.querySelector(".gantt-inspector-switch")');
  await clickElement('document.querySelector(".gantt-readiness-edit")');
  assert.equal(await evaluate(`${dialog}.querySelector('[name="value"]').value`), "0");
  assert.ok(await evaluate(`${dialog}.scrollWidth <= ${dialog}.clientWidth + 1`));
  await evaluate(`${dialog}.querySelector('[name="value"]').value = "75";
    ${dialog}.querySelector('[name="kind"]').value = "fact";
    ${dialog}.querySelector('[name="reason"]').value = "Владелец проверил три пробы из четырёх."`);
  await click("Сохранить готовность", dialog);
  await until(`!${dialog} && ${percent}?.textContent === "75%"`);
  await click("Исключить из расчёта");
  await until(`${dialog}?.querySelector('[name="reason"]') === document.activeElement`);
  await command("Input.insertText", {text:"Перенос на следующий квартал"});
  await click("Проверить изменения", dialog);
  await until(`${dialog}?.querySelector(".gantt-plan-preview")?.innerText.includes("Готовность плана")`);
  await click("Исключить из расчёта", dialog);
  await until(`!${dialog} && document.querySelector("tr[data-task].gantt-excluded")?.innerText.includes("Перенос на следующий квартал")`);
  assert.equal(await evaluate(`${percent}.textContent`), "75%");
  await click("Вернуть в расчёт");
  await click("Проверить изменения", dialog);
  await until(`${dialog}?.querySelector(".gantt-plan-preview")?.innerText.includes("Готовность плана")`);
  await click("Вернуть в расчёт", dialog);
  await until(`!${dialog} && !document.querySelector("tr[data-task].gantt-excluded")`);
  await visit("#records");
  await evaluate(`(() => {
    const RealDate = window.Date;
    window.clockTime = new RealDate(2026, 10, 30, 23, 59, 59, 500).getTime();
    window.Date = class extends RealDate {
      constructor(...args) { super(...(args.length ? args : [window.clockTime])); }
    };
  })()`);
  await visit("#plan/" + plan);
  const marker = 'document.querySelector(".gantt-cursor-stamp")?.dateTime';
  await until(marker + ' === "2026-11-30"');
  await evaluate("window.clockTime += 86400000");
  await until(marker + ' === "2026-12-01"');
  assert.ok(await evaluate('document.querySelector(".gantt-overview").textContent.includes("Предстоящие сроки не указаны.")'));
  await evaluate("window.clockTime += 86400000");
  await click("Фильтры и действия");
  await click("О плане");
  await click("Обновить");
  await until(marker + ' === "2026-12-02"');
} finally {
  await close();
}
