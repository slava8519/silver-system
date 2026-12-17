import assert from "node:assert/strict";
import {writeFile} from "node:fs/promises";
import {join} from "node:path";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

async function find(selector, text = "") {
  const until = Date.now() + 7000;
  do {
    const match = [...document.querySelectorAll(selector)].find(el =>
      el.textContent.includes(text) && !!el.getClientRects().length);
    if (match) return match;
    await new Promise(resolve => setTimeout(resolve, 40));
  } while (Date.now() < until);
  throw Error("Не найдено " + selector + " " + text + "\n" + document.body.innerText);
}

async function start(find) {
  await find(".gantt-member-back", "Проверка стенда");
  if (document.querySelector(".gantt-member-add,.gantt-parent-editor,.gantt-tree-toggle")) throw Error("Доступна подинициатива");
  if (document.querySelectorAll("tr.gantt-result-task").length !== 1) throw Error("Ожидалась одна инициатива");
  (await find(".gantt-member-back")).click();
  await find(".gantt-initiative-caption h2", "Инициатива 1.1.2 · Проверка стенда");
  await find(".gantt-initiative-caption .gantt-member-status", "✓ Закрыта 13.11");
  const title = await find(".gantt-member-title", "Подготовить стенд");
  if (title.textContent.includes("д1")) throw Error("Лишний номер работы");
  await find(".gantt-member-piece .gantt-member-status", "✓ Закрыта 14.10");
  await find(".gantt-member-piece .gantt-member-status", "✓ Закрыта 29.10");
}

async function checkPanel(find) {
  const inspector = await find(".gantt-detail-place");
  const workTab = await find(".gantt-inspector-tab[value=work]");
  if (workTab.getAttribute("aria-pressed") !== "true") throw Error("Потерян раздел «Работа»");
  const badge = await find(".gantt-task + .gantt-work-count", "2 работы");
  const label = badge.previousElementSibling.querySelector(".gantt-task-title");
  if (badge.getBoundingClientRect().top < label.getBoundingClientRect().bottom - 1) throw Error("Счётчик над названием");
  if (document.querySelector(".gantt-initiative-more").open) throw Error("Редактор заслоняет состав");
  if (inspector.scrollWidth > inspector.clientWidth) throw Error("Состав шире инспектора");
  const last = document.querySelector(".gantt-initiative-members li:last-child .gantt-member-piece");
  if (innerWidth >= 580 && last.getBoundingClientRect().bottom > inspector.getBoundingClientRect().bottom) {
    throw Error("Вторая работа не помещается");
  }
  (await find(".gantt-inspector-tab[value=history]")).click();
  await find(".gantt-history");
  if (last.getClientRects().length) throw Error("Состав остался поверх истории");
  (await find(".gantt-inspector-tab[value=brief]")).click();
  await find(".gantt-brief .gantt-summary-text", "Ручной итог");
  await find(".gantt-work-context", "Стенд готов");
  if (document.querySelector(".gantt-history").getClientRects().length) throw Error("История осталась поверх сводки");
  workTab.click();
}

async function exercise(find) {
  const more = await find(".gantt-initiative-more > summary");
  more.click();
  await find(".gantt-readiness-edit");
  await find(".gantt-date-actions");
  await find(".gantt-dependencies");
  await find(".gantt-obsidian-chip");
  more.click();
  const part = await find(".gantt-member-piece > summary", "Подготовить стенд");
  part.click();
  await find(".gantt-member-body .gantt-event", "Стенд готов");
  (await find(".gantt-member-open")).click();
  await find(".gantt-inspector-head h2", "1.1.2.д1 · Подготовить стенд");
  (await find(".gantt-work-count", "2 работы")).click();
  (await find(".gantt-member-add")).click();
  const title = await find("dialog[open] [name=taskTitle]");
  title.value = "Собрать результаты";
  title.form.requestSubmit();
  await find(".gantt-member-title", title.value);
  (await find(".gantt-member-link")).click();
  const select = await find("dialog[open] select[name=taskId]");
  const option = [...select.options].find(item => item.textContent.includes("Уточнить протокол"));
  if (!option) throw Error("Не найдена работа плана");
  select.value = option.value;
  select.form.requestSubmit();
  await find(".gantt-member-title", "Уточнить протокол");
  await find(".gantt-work-count", "4 работы");
  if (document.querySelectorAll("tr[data-task]").length !== 1) throw Error("Появились вложенные строки");
  (await find(".gantt-result .gantt-group-select", "Провести прогон")).click();
  await find(".gantt-inspector-head h2", "Провести прогон");
  (await find(".gantt-inspector-tab[value=work]")).click();
  (await find(".gantt-add-initiative")).click();
  const initiative = await find("dialog[open] [name=title]");
  initiative.value = "Проверка базы";
  initiative.form.requestSubmit();
  await find(".gantt-task-title", initiative.value);
  if (!document.querySelector(".gantt-create-select")?.getClientRects().length) (await find(".gantt-more-tools")).click();
  const add = await find(".gantt-create-select");
  add.value = "initiative";
  add.dispatchEvent(new Event("change"));
  const extra = await find("dialog[open] [name=title]");
  const kr = await find("dialog[open] select[name=resultId]");
  if (kr.selectedOptions[0].textContent !== "Провести прогон") throw Error("Выбран другой ключевой результат");
  extra.value = "Проверка кеша";
  extra.form.requestSubmit();
  await find(".gantt-task-title", extra.value);
  if (document.querySelectorAll("tr.gantt-result-task").length !== 3) throw Error("Неверное число инициатив");
  if (document.documentElement.scrollWidth > innerWidth) throw Error("Панель вышла за ширину окна");
}

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);
async function run(action) {
  const {exceptionDetails} = await command("Runtime.evaluate", {expression: `(${action})(${find})`, awaitPromise: true});
  assert.ok(!exceptionDetails, exceptionDetails?.exception?.description || exceptionDetails?.text);
}
async function resize(width) {
  await command("Emulation.setDeviceMetricsOverride", {width, height: 844, deviceScaleFactor: 1, mobile: width < 500});
  await assertViewportWidth(command, width);
}
try {
  await command("Emulation.setDeviceMetricsOverride", {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
  await command("Page.navigate", {url});
  await run(start);
  for (const width of [580, 1366, 390]) {
    await resize(width);
    if (process.env.SB_GANTT_PANEL_SHOTS) {
      const {data} = await command("Page.captureScreenshot", {format: "png"});
      await writeFile(join(process.env.SB_GANTT_PANEL_SHOTS, width + ".png"), Buffer.from(data, "base64"));
    }
    await run(checkPanel);
  }
  await run(exercise);
  for (const width of [390, 580, 1366]) {
    await resize(width);
    const {result} = await command("Runtime.evaluate", {expression: `(() => {
      const bar = document.querySelector(".gantt-toolbar-main");
      const add = document.querySelector(".gantt-create-select");
      return [bar.scrollWidth, bar.clientWidth, add.offsetTop, bar.firstElementChild.offsetTop,
        document.querySelector(".gantt-work-count").textContent, Boolean(add.getClientRects().length)];
    })()`, returnByValue: true});
    const [scroll, client, top, first, text, shown] = result.value;
    assert.ok(scroll <= client && (!shown || Math.abs(top - first) <= 3) && text === "4 работы",
      width + "px " + JSON.stringify(result.value));
  }
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
