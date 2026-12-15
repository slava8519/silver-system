import assert from "node:assert/strict";
import {connectPage} from "./chromium.mjs";

async function exercise() {
  async function find(selector, text = "") {
    const until = Date.now() + 6000;
    do {
      const el = [...document.querySelectorAll(selector)].find(item => item.textContent.includes(text));
      if (el) return el;
      await new Promise(resolve => setTimeout(resolve, 35));
    } while (Date.now() < until);
    throw Error("Не найдено " + selector + " " + text + "\n" + location.hash +
      "\nФокус: " + document.activeElement.tagName + " " + document.activeElement.className +
      "\n" + document.body.innerText);
  }
  async function selectSource(text) {
    const option = await find(".okr-form .okr-proof-picker option", text);
    option.selected = true;
    option.parentElement.dispatchEvent(new Event("change", {bubbles:true}));
  }

  const cell = 'td[data-label="Проверка КР"]';
  await find(cell, "Исходно · 3 ч");
  const link = await find(cell + " a", "0 из 2");
  if (!link.hash.includes("section=criteria")) throw Error("Ссылка не ведёт в раздел критериев");
  link.click();
  const heading = await find("h2", "Критерии и измерения");
  if (document.activeElement !== heading) throw Error("Фокус вне раздела критериев");
  (await find("button.okr-editor", "Записать замер или проверку")).click();
  const value = await find(".okr-form input[name=value]");
  value.value = "0";
  const dialog = value.closest("dialog[open]");
  if (!dialog?.matches(":modal")) throw Error("Нет защиты черновика");
  dialog.querySelector(".work-tools .button-secondary").click();
  (await find(".editor-discard .button-primary")).click();
  if (!dialog.open || value.value !== "0") throw Error("Потерян черновик замера");
  value.form.elements.date.value = "2026-11-23";
  await selectSource("Журнал проб");
  await selectSource("Стойкость 0 ч");
  const quote = await find(".okr-proof-picker textarea");
  if (!quote.value.includes("Стойкость 0 ч.")) throw Error("В поле нет исходной строки");
  if (dialog.scrollWidth > dialog.clientWidth || dialog.querySelector(".editor-dialog-scroll").scrollWidth > dialog.clientWidth) {
    throw Error("Форма выходит за границы диалога");
  }
  quote.value = "Стойкость 0 ч.";
  value.form.requestSubmit();
  await find(".okr-criteria-table td[data-label='Последняя проверка'] strong", "0 ч");
  (await find("#workspace-back")).click();
  const updated = await find(cell, "Выполнено 0 из 2");
  if (!updated.textContent.includes("1 из 2") || !updated.textContent.includes("0 ч")) {
    throw Error("Неверная сводка после записи: " + updated.textContent);
  }
}

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);
try {
  await command("Page.navigate", {url});
  const {exceptionDetails} = await command("Runtime.evaluate", {expression:`(${exercise})()`, awaitPromise:true});
  assert.ok(!exceptionDetails, exceptionDetails?.exception?.description || exceptionDetails?.text);
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
