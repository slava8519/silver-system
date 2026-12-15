import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);
const origin = new URL(url).origin;
const back = 'document.querySelector("#workspace-back").click()';
// Inbox also renders a people picker while the directory route is loading.
const field = 'main:not([aria-busy]) .directory-content form[role=search] input[type=search]';
const results = [];
async function evaluate(expression) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression, returnByValue:true});
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}
async function until(condition) {
  const end = Date.now() + 8000;
  while (Date.now() < end) {
    if (await evaluate(condition)) return;
    await delay(30);
  }
  throw Error("Не выполнено условие " + condition + "\n" + await evaluate("document.body.innerText.slice(0, 1500)"));
}
async function page(hash) {
  await command("Page.navigate", {url:origin + "/" + hash});
  await until('location.hash === ' + JSON.stringify(hash) + ' && document.querySelector("main:not([aria-busy]) h1")');
}
async function openDirectory() {
  await page("#people");
  await until('document.querySelector(' + JSON.stringify(field) + ')');
}
async function submitSearch(value) {
  await evaluate("var searchInput = document.querySelector(" + JSON.stringify(field) + "); searchInput.value = "
    + JSON.stringify(value) + "; searchInput.form.requestSubmit()");
}
async function directoryCount(count) {
  await until('document.querySelector("main:not([aria-busy])") && document.querySelectorAll(".team-list a.record-row").length === ' + count);
}
try {
  for (const width of [390, 1366]) {
    await command("Emulation.setDeviceMetricsOverride", {width, height:844, deviceScaleFactor:1, mobile:width < 600});
    for (const [route, parent] of [["#inbox?view=rules", "#inbox"], ["#people?view=teams", "#people"]]) {
      await command("Page.navigate", {url:"about:blank"});
      await until('location.href === "about:blank"');
      await page(route);
      assert.equal(await evaluate('document.querySelector("#workspace-back").getAttribute("href")'), parent);
      await evaluate(back);
      await until('location.hash === ' + JSON.stringify(parent));
    }
    await page("#inbox");
    await until('document.querySelector(".capture-form textarea")');
    await evaluate('document.querySelector(".capture-form input").value = "Запись в пути"; document.querySelector(".capture-form textarea").value = "Уточнить время встречи."');
    for (const [view, action] of [["rules", back], ["triage", "history.back()"]]) {
      await evaluate('document.querySelector(' + JSON.stringify('a[href="#inbox?view=' + view + '"]') + ').click()');
      await until('location.hash.includes("view=' + view + '") && !document.querySelector(".capture-form")');
      await evaluate(action);
      await until('location.hash === "#inbox" && document.querySelector(".capture-form textarea")');
      assert.deepEqual(await evaluate('[document.querySelector(".capture-form input").value, document.querySelector(".capture-form textarea").value]'),
        ["Запись в пути", "Уточнить время встречи."]);
    }
    await evaluate('document.querySelector(".capture-form").requestSubmit()');
    await until('document.querySelector(".capture-receipt") && document.querySelector(".capture-form textarea").value === ""');

    const material = await evaluate('document.querySelector(".capture-receipt code").textContent');
    await page("#inbox?" + new URLSearchParams({path:material}));
    await until('document.querySelector(".intake-pick")');
    await evaluate('document.querySelector(".intake-pick").click(); document.querySelector(".intake-entry textarea").value = "время встречи"');
    await openDirectory();
    await evaluate(back);
    await until('document.querySelector(".intake-entry textarea")');
    assert.equal(await evaluate('document.querySelector(".intake-entry textarea").value'), "время встречи");

    await openDirectory();
    for (const [match, count, pageTwo] of [["Тестовый участник 24", 1, false], ["Тестовый участник", 20, true]]) {
      await submitSearch(match);
      await directoryCount(count);
      if (pageTwo) {
        await evaluate('Array.from(document.querySelectorAll(".team-list button")).find(el => el.textContent === "Дальше").click()');
        await directoryCount(5);
      }
      const hash = await evaluate("location.hash");
      const names = await evaluate('Array.from(document.querySelectorAll(".team-list .row-title"), row => row.textContent)');
      await evaluate('document.querySelector(".team-list a.record-row").click()');
      await until('location.hash.startsWith("#person/")');
      await until('document.querySelector("main:not([aria-busy]) h1")?.textContent === ' + JSON.stringify(names[0]));
      if (names[0] === "Тестовый участник 24") {
        await evaluate('document.querySelector(".edit-person-fact").click()');
        await evaluate('var editor=document.querySelector(".fact-correction textarea"); editor.value="Сверяет обложки."; editor.dispatchEvent(new Event("input"))');
        const vault = await (await fetch(origin + "/api/planning-vault")).json();
        const key = await evaluate('Object.keys(sessionStorage).find(key=>key.startsWith("second-brain:person-correction:"))');
        assert.equal(JSON.parse(key.slice("second-brain:person-correction:".length))[0], vault.binding);
        await evaluate('document.querySelector(".person-fact a[href^=\'/evidence/\']").click()');
        await until('location.pathname.startsWith("/evidence/")');
        await evaluate('history.back()');
        await until('document.querySelector(".fact-correction textarea")?.value === "Сверяет обложки."');
        await evaluate('document.querySelector(".fact-correction button:last-child").click()');
      }
      await evaluate(back);
      await directoryCount(names.length);
      assert.equal(await evaluate("location.hash"), hash);
      assert.equal(await evaluate("document.querySelector(" + JSON.stringify(field) + ").value"), match);
      assert.deepEqual(await evaluate('Array.from(document.querySelectorAll(".team-list .row-title"), row => row.textContent)'), names);
    }
    results.push({width, inboxDraftRestored:["rules","triage"], savedDraftCleared:true,
      peopleSingleResult:true, peopleSecondPage:5, directParents:["#inbox","#people"]});
  }
  await page("#inbox");
  await until('document.querySelector(".capture-form textarea")');
  const mixedPaste = await evaluate(`(() => {
    const textarea = document.querySelector(".capture-form textarea");
    const data = new DataTransfer();
    data.setData("text/plain", "Ячейка");
    data.items.add(new File(["image"], "image.png", {type:"image/png"}));
    const mixed = new ClipboardEvent("paste", {clipboardData:data, bubbles:true, cancelable:true});
    textarea.dispatchEvent(mixed);
    return [mixed.defaultPrevented, document.querySelector(".capture-uploads").childElementCount];
  })()`);
  assert.deepEqual(mixedPaste, [false, 0]);
  await evaluate(`(() => {
    const data = new DataTransfer();
    data.items.add(new File(["image"], "screenshot.png", {type:"image/png"}));
    document.querySelector(".capture-form textarea").dispatchEvent(
      new ClipboardEvent("paste", {clipboardData:data, bubbles:true, cancelable:true}));
  })()`);
  await until('document.querySelector(".capture-uploads .capture-receipt")?.textContent.includes("screenshot.png")');
  assert.deepEqual(diagnostics, []);
  process.stdout.write(JSON.stringify(results));
} finally {
  await close();
}
