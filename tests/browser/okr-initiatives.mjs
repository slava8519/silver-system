import assert from "node:assert/strict";
import {connectPage} from "./chromium.mjs";

async function exercise() {
  async function find(selector, text = "") {
    const until = Date.now() + 6000;
    do {
      const el = document.querySelector(selector);
      if (el && el.textContent.includes(text)) return el;
      await new Promise(resolve => setTimeout(resolve, 35));
    } while (Date.now() < until);
    throw Error("Не найдено " + selector + " " + text + "\n" + document.body.innerText);
  }
  const toggle = await find('.okr-expand[aria-expanded="false"]');
  (await find(".okr-manage .okr-editor")).click();
  const draft = await find(".okr-form input[name=title]");
  draft.value = "Черновик цели";
  const dialog = draft.closest("dialog");
  if (!dialog.matches(":modal") || dialog.querySelector(".editor-dialog-scroll").scrollWidth > dialog.clientWidth) {
    throw Error("Недоступен редактор на узком экране");
  }
  location.hash = "#activity";
  (await find(".editor-discard .button-primary")).click();
  if (!dialog.open || draft.value !== "Черновик цели") throw Error("Потеряна правка при переходе из OKR");
  draft.form.querySelector(".work-tools .button-secondary").click();
  (await find(".editor-discard .button-secondary")).click();
  toggle.click();
  (await find(".okr-inline-panel .okr-add-initiative")).click();
  const title = await find("dialog[open] input[name=title]");
  if (document.activeElement !== title) throw Error("Фокус вне поля названия инициативы");
  title.value = "Проверить аптечку";
  title.form.requestSubmit();

  const row = await find(".okr-inline-panel th[scope=row]", title.value);
  row.querySelector(".okr-row-actions > summary").click();
  row.querySelector(".okr-row-action").click();
  const wording = await find("dialog[open] textarea[name=title]");
  if (wording.value !== title.value) throw Error("Редактор не восстановил текущую формулировку");
  wording.value = "Собрать аптечку";
  wording.form.requestSubmit();
  await find(".okr-inline-panel th[scope=row]", wording.value);

  (await find(".okr-kr > a")).click();
  await find(".okr-detail-nav");
  (await find("#workspace-back")).click();
  await find('.okr-expand[aria-expanded="true"]');
  await find(".okr-inline-panel th[scope=row]", wording.value);
  if (document.documentElement.scrollWidth > innerWidth) throw Error("Доска вышла за ширину экрана");
  location.hash = "#activity?q=" + encodeURIComponent("Собрать вещи");
  const resultLink = await find(".activity-relations a[href^='#okr/']", "Собрать вещи");
  const [target, query] = resultLink.hash.split("?");
  const params = new URLSearchParams(query);
  params.set("section", "initiatives");
  resultLink.hash = target + "?" + params;
  resultLink.click();
  await find(".okr-period-head", "Собрать вещи");
  const initiatives = (await find(".okr-initiative-tools")).closest("section").querySelector("h2");
  if (document.activeElement !== initiatives) throw Error("Фокус вне раздела инициатив");
}

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);
try {
  await command("Emulation.setDeviceMetricsOverride", {width:390, height:844, deviceScaleFactor:1, mobile:true});
  await command("Page.navigate", {url});
  const {exceptionDetails} = await command("Runtime.evaluate", {expression:`(${exercise})()`, awaitPromise:true});
  assert.ok(!exceptionDetails, exceptionDetails?.exception?.description || exceptionDetails?.text);
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
