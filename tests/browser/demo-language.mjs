import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);

async function read(expression) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression, returnByValue:true});
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

async function until(expression) {
  const deadline = Date.now() + 8000;
  while (Date.now() < deadline) {
    if (await read(expression)) return;
    await delay(50);
  }
  throw Error("The demo did not reach " + expression);
}

const switchLanguage = () => read("document.querySelector('[data-language-switch]').click()");
try {
  await command("Page.navigate", {url: url + "?lang=en#example/2"});
  await until("document.querySelector('.question-button')?.textContent.includes('spare key')");
  await read("document.querySelector('.question-button').click()");
  await until("document.querySelector('.source-button')");
  await read("document.querySelector('.source-button').click()");
  for (const [lang, text, path] of [
    ["en", "The spare key is in the blue pouch.", "Notes/Travel checklist.md"],
    ["ru", "Запасной ключ хранится в синем чехле.", "Notes/Памятка для поездок.md"],
  ]) {
    await until("document.documentElement.lang === " + JSON.stringify(lang)
      + " && document.querySelector('.source-button')?.getAttribute('aria-expanded') === 'true'"
      + " && document.querySelector('#active-source .highlight .line-text')?.textContent === " + JSON.stringify(text));
    assert.equal(await read("location.hash"), "#example/2");
    assert.equal(await read("document.querySelector('.source-path').textContent"), path);
    assert.equal(await read("document.querySelector('.highlight .line-number').textContent"), "9");
    assert.equal(await read("document.querySelector('.question-button.was-read')?.getAttribute('aria-pressed')"), "true");
    if (lang === "en") await switchLanguage();
  }
  await read("location.hash = '#new'");
  await until("document.querySelector('.direction-form')");
  const draft = {title:"Мой сад", noteTitle:"Seedlings", body:"Листья пахнут мятой."};
  await read("Object.entries(" + JSON.stringify(draft) + ").forEach(([name, value]) => {"
    + "const field = document.querySelector('.direction-form').elements[name];"
    + "field.value = value; field.dispatchEvent(new Event('input', {bubbles:true}));})");
  await switchLanguage();
  await until("document.documentElement.lang === 'en' && document.querySelector('.direction-form')");
  assert.equal(await read("location.hash"), "#new");
  assert.deepEqual(await read("Object.fromEntries(new FormData(document.querySelector('.direction-form')))"), draft);
  await read("document.querySelector('.direction-form').requestSubmit()");
  await until("location.hash.startsWith('#direction/') && document.querySelector('.detail-title')?.textContent === 'Мой сад'");
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
