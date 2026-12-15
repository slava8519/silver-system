import assert from "node:assert/strict";

// Exercise the visible contenteditable using real Chromium editing events. The
// backing field is read only for assertions about the exact Markdown to be saved.
export async function checkLiveEditing({evaluate, command, key, writeText, selectText, clickElement, live, textarea}) {
  const insert = text => command("Input.insertText", {text});
  const source = () => evaluate(textarea + ".value");
  const collapse = selector => evaluate(`getSelection().collapse(${live}.querySelector('${selector}').firstChild,0)`);
  await writeText("**Маяк**\nПереключение");
  await collapse(".md-line:last-child");
  await key("Backspace", "Backspace");
  assert.equal(await source(), "**Маяк**Переключение");
  await key("z", "KeyZ", 4);
  assert.equal(await source(), "**Маяк**\nПереключение");
  await key("z", "KeyZ", 12);
  assert.equal(await source(), "**Маяк**Переключение");
  await writeText("[Маяк](https://example.com) ");
  await key("ArrowLeft", "ArrowLeft");
  await key("Enter", "Enter");
  assert.equal(await source(), "[Маяк](https://example.com)\n ");
  await key("ArrowLeft", "ArrowLeft");
  await insert("!");
  assert.equal(await source(), "[Маяк](https://example.com)!\n ");
  await key("a", "KeyA", 2);
  await insert("- [ ] Первый");
  await key("Enter", "Enter");
  await insert("Второй");
  assert.equal(await source(), "- [ ] Первый\n- [ ] Второй");
  await key("Enter", "Enter", 2);
  assert.equal(await source(), "- [ ] Первый\n- [x] Второй");
  await clickElement(live + ".querySelector('.md-check')");
  assert.equal(await source(), "- [x] Первый\n- [x] Второй");
  await key("z", "KeyZ", 2);
  assert.equal(await source(), "- [ ] Первый\n- [x] Второй");
  await key("Enter", "Enter");
  assert.equal(await source(), "- [ ] Первый\n- [x] Второй\n- [ ] ");
  await key("Enter", "Enter");
  assert.equal(await source(), "- [ ] Первый\n- [x] Второй\n");
  await insert("👩‍💻");
  await key("Backspace", "Backspace");
  assert.equal(await source(), "- [ ] Первый\n- [x] Второй\n");

  await writeText("| Этап | Ответ |\n| --- | --- |\n| А | ~~Нет~~ |");
  await selectText("Этап");
  await key("Tab", "Tab");
  assert.equal(await evaluate("getSelection().toString()"), "Ответ");
  await insert("Статус");
  assert.equal(await source(), "| Этап | Статус |\n| --- | --- |\n| А | ~~Нет~~ |");

  await writeText("**Имя** и [[Папка/Файл|ссылка]]");
  await key("a", "KeyA", 4);
  const original = await source();
  assert.equal(await evaluate(`(() => {
    const data = new DataTransfer();
    ${live}.dispatchEvent(new ClipboardEvent("copy",{clipboardData:data, bubbles:true, cancelable:true}));
    return data.getData("text/plain");
  })()`), original);
  await evaluate(`(() => {
    const data = new DataTransfer();
    data.setData("text/html", "<img src=x>");
    data.setData("text/plain", "## Город\\r\\n\\r\\n==Текст==");
    ${live}.dispatchEvent(new ClipboardEvent("paste",{clipboardData:data, bubbles:true, cancelable:true}));
  })()`);
  assert.equal(await source(), "## Город\n\n==Текст==");
  assert.equal(await evaluate(live + ".querySelector('img')"), null);
  await key("z", "KeyZ", 2);
  assert.equal(await source(), original);

  await writeText("База **данных**");
  await selectText("данных");
  await command("Input.imeSetComposition", {text:"дан", selectionStart:3, selectionEnd:3});
  await insert("знаний");
  assert.equal(await source(), "База **знаний**");
  await key("z", "KeyZ", 2);
  assert.equal(await source(), "База **данных**");

  await writeText("- one\n- two\n- three");
  await selectText("one\n- two");
  await command("Input.imeSetComposition", {text:"へ", selectionStart:1, selectionEnd:1});
  await insert("平");
  assert.equal(await source(), "- 平\n- three");

  const long = Array.from({length:160}, (_, i) => "Этап " + i + " · **готово**").join("\n");
  await writeText(long);
  await insert("!");
  assert.equal(await source(), long + "!");
  assert.ok(await evaluate(`(() => {
    const box = getSelection().getRangeAt(0).getBoundingClientRect();
    const form = ${live}.closest("form");
    return box.top > form.querySelector(".markdown-tools").getBoundingClientRect().bottom
      && box.bottom < form.querySelector(".editor-actions").getBoundingClientRect().top;
  })()`), "Typing at the end of a long card keeps the caret in view");
}
