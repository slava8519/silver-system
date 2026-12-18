import assert from "node:assert/strict";
import {connectPage} from "./chromium.mjs";

async function exercise() {
  async function find(selector, text = "") {
    const until = Date.now() + 6000;
    do {
      const match = [...document.querySelectorAll(selector)].find(e => e.textContent.includes(text));
      if (match) return match;
      await new Promise(resolve => setTimeout(resolve, 35));
    } while (Date.now() < until);
    throw Error("Нет " + selector + " " + text + "\n" + document.body.innerText.slice(-1200));
  }
  function change(input, value) {
    input.value = value;
    if (input.value !== value) throw Error(input.name + " ≠ " + value);
    input.dispatchEvent(new Event("change", {bubbles:true}));
  }
  async function edit(label) {
    (await find(".okr-editor", label)).click();
    return find("dialog[open] form.okr-form");
  }
  const add = await edit("Добавить критерий");
  const controls = add.elements;
  change(controls.title, "Доля прогонов");
  change(controls.period, "month");
  controls.ratio.click();
  if (controls.unit.value !== "%" || !controls.unit.readOnly) throw Error("Единица доли");
  change(controls.mode, "once");
  change(controls.operator, ">=");
  change(controls.target, "60");
  add.requestSubmit();

  await find(".okr-criteria-table", "Доля прогонов");
  const measure = await edit("Записать замер или проверку");
  change(measure.elements.numerator, "60");
  change(measure.elements.denominator, "100");
  change(measure.elements.date, "2026-02-28");
  for (const text of ["Протокол", "60 из 100"]) {
    const option = await find(".okr-proof-picker option", text);
    change(option.parentElement, option.value);
  }
  if (!measure.reportValidity()) throw Error("Недоступная форма замера");
  measure.requestSubmit();
  await find(".okr-proof", "60 из 100");
  const settings = await edit("Изменить порог");
  if (settings.elements.period.value !== "month" || !settings.elements.ratio.checked) {
    throw Error("Редактор не восстановил условия");
  }
  change(settings.elements.period, "test");
  if (!settings.elements.ratio.disabled || settings.elements.unit.readOnly) throw Error("Нельзя сменить единицу");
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
