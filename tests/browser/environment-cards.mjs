import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);
const q = JSON.stringify;
async function evaluate(expression) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression, returnByValue:true});
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

async function until(expression) {
  const end = Date.now() + 5000;
  do {
    if (await evaluate(expression)) return;
    await delay(35);
  } while (Date.now() < end);
  throw Error(expression + " · " + await evaluate("document.body.innerText.slice(-1100)") + diagnostics.join(" "));
}
async function ready(selector) {
  await until(`document.querySelector("main:not([aria-busy=true])") && Boolean(document.querySelector(${q(selector)}))`);
}

async function click(selector) {
  await ready(selector);
  await evaluate(`document.querySelector(${q(selector)}).click()`);
}
async function set(name, value) {
  await evaluate(`(() => {
    const field = document.querySelector('[name="${name}"]');
    const text = ${q(value)};
    field.value = field.options ? [...field.options].find(o => o.textContent.startsWith(text)).value : text;
    field.dispatchEvent(new Event("input",{bubbles:true}));
    field.dispatchEvent(new Event("change",{bubbles:true}));
  })()`);
}

async function checkMobile(selector) {
  await command("Emulation.setDeviceMetricsOverride", {width:375, height:812, mobile:true, deviceScaleFactor:1});
  try {
    assert.ok(await evaluate(`(() => {
      const box = document.querySelector(${q(selector)});
      return box.clientWidth > 0 && box.scrollWidth <= box.clientWidth + 1 &&
        box.getBoundingClientRect().right <= innerWidth + 1;
    })()`), selector);
  } finally { await command("Emulation.clearDeviceMetricsOverride"); }
}

const ids = [];
try {
  await command("Page.navigate", {url});
  for (const [area, title, scope] of [
    ["Управление ИТ-проектами", "Время заказа", "Только стенд"],
    ["Личное", "Поездка", "Бронь TR42"],
    ["Парфюмерия", "Наблюдения за пробами", "Проба F03"]
  ]) {
    if (ids.length) await evaluate(`location.hash=${q(new URL(url).hash)}`);
    await ready(".environment-editor [name=purpose]");
    await set("title", title);
    await set("direction", area);
    await set("purpose", "Сопоставить результаты");
    await set("objects", scope);
    await set("scope", scope);
    await set("document", "Основание " + area);
    await click(".env-editor-pick button");
    if (!ids.length) {
      await click(".env-editor-sources > button.text-link");
      await set("sourceKey", "logs-lab");
      await set("sourceName", "Логи");
      await click(".env-context-head button");
      await set("contextTemplate", "Логи");
      assert.equal(await evaluate("document.querySelector('[name=contextResource]').placeholder"), "stream:assembly");
      assert.ok(!await evaluate("document.querySelector('[name=body]').value.includes('stream:assembly')"));
      await set("contextInstance", "Loki Lab");
      await set("contextResource", "stream:orders");
      await set("contextPurpose", "Ключ корреляции order_id");
      await set("contextStatus", "Актуально");
      assert.equal(await evaluate("document.querySelector('.environment-editor').checkValidity()"), false);
      await set("contextChecked", "2026-03-10");
      assert.equal(await evaluate("document.querySelector('.environment-editor').checkValidity()"), true);
      const clean = await evaluate("document.querySelector('[name=body]').value");
      for (const delimiter of ["<!--", "%%"]) {
        for (const [field, original] of [["sourceName", "Логи"], ["sourceData", ""]]) {
          await set(field, "Фильтр " + delimiter);
          assert.equal(await evaluate("document.querySelector('.environment-editor').checkValidity()"), false);
          assert.equal(await evaluate("document.querySelector('[name=body]').value"), clean);
          await set(field, original);
        }
        await set("contextPurpose", "Ключ корреляции order_id " + delimiter);
        assert.equal(await evaluate("document.querySelector('.environment-editor').checkValidity()"), false);
        assert.equal(await evaluate("document.querySelector('[name=body]').value"), clean);
        await click(".env-context-head button");
        assert.equal(await evaluate("document.activeElement.name"), "contextPurpose");
        assert.equal(await evaluate("document.activeElement.value"), "Ключ корреляции order_id " + delimiter);
        assert.equal(await evaluate("document.querySelectorAll('.env-context-form').length"), 1);
      }
      await set("contextPurpose", "Ключ корреляции order_id");
      await set("contextInstance", "Loki Lab West");
      assert.equal(await evaluate("document.querySelector('[name=contextStatus]').value"), "candidate");
      assert.equal(await evaluate("document.querySelector('[name=contextChecked]').value"), "");
      await set("contextStatus", "Актуально");
      await set("contextChecked", "2026-03-11");
      await checkMobile(".env-context-fields");
    }
    await click(".environment-editor button[type=submit]");
    await ready(".env-sheet .env-tabs");
    const id = await evaluate("location.hash.slice(8)");
    if (!ids.length) {
      await ready(".env-context-row");
      const card = await evaluate("document.querySelector('.env-tab-content').innerText");
      assert.match(card, /stream:orders/);
      assert.doesNotMatch(card, /context:/);
      await checkMobile(".env-context-row");
      await click("[data-prompt=check]");
      await until("document.querySelector('.env-preview')?.value.includes('brain-environment')");
      const check = await evaluate("document.querySelector('.env-preview').value");
      assert.match(check, /контекст источников/);
      assert.doesNotMatch(check, /Loki Lab|stream:orders|order_id/);
      await click(".env-prompt .button-secondary");
      await click("[data-prompt=change]");
      await ready(".env-prompt datalist option[value=logs-lab]");
      await set("key", "https://example.test");
      assert.equal(await evaluate("document.querySelector('.env-prompt .button-primary').disabled"), true);
      await set("key", "logs-lab");
      assert.ok(await evaluate("document.querySelector('.env-preview').value.includes('logs-lab')"));
      await click(".env-prompt .button-secondary");
      await click(".editor-discard .button-secondary");
    } else {
      assert.equal(await evaluate("!!document.querySelector('.env-access')"), false);
    }
    await click("[data-prompt=ask]");
    assert.equal(await evaluate("!!document.querySelector('.env-prompt [name=access]')"), !ids.length);
    await set("question", "Разбери эти данные");
    const text = await evaluate("document.querySelector('.env-preview').value");
    assert.ok(text.includes(id) && text.includes("только записи"));
    assert.ok(!text.includes("logs-lab") && !text.includes("Сопоставить результаты"));
    for (const old of ids) assert.ok(!text.includes(old));
    if (!ids.length) {
      assert.doesNotMatch(await evaluate("document.querySelector('.env-status').innerText"), /Gateway/);
      await set("access", "Локальные записи");
      assert.match(await evaluate("document.querySelector('.env-status').innerText"), /локальный чат.*без пути/);
      const prompt = await evaluate("document.querySelector('.env-preview').value");
      assert.match(prompt, /CLI source-context/);
      assert.match(prompt, /отдельного сеанса Gateway/);
      assert.doesNotMatch(prompt, /Loki Lab|stream:orders|order_id|logs-lab/);
    }
    ids.push(id);
    await click(".env-prompt .button-secondary");
    await click(".editor-discard .button-secondary");
    await click(".env-tools summary");
    await click("[data-edit-document]");
    await ready(".environment-editor [name=matching]");
    await set("matching", "Дополнение");
    if (ids.length === 1) {
      await click(".env-context-form summary");
      await set("contextPurpose", "Сверить по order_id");
    }
    await click(".environment-editor button[type=submit]");
    await until("!document.querySelector('.editor-dialog[open]') && document.querySelector('[data-tab=rules]')");
    if (ids.length === 1) await until("document.querySelector('.env-context-row')?.innerText.includes('Сверить по order_id')");
    await click("[data-tab=rules]");
    await until("document.querySelector('.env-tab-content')?.innerText.includes('Дополнение')");
    await click("[data-tab=saved]");
    await click("a[href^='#new/analysis?']");
    await ready(".environment-editor [name=question]");
    await set("title", "Итог · " + title);
    await set("question", "Что изменилось?");
    await set("conclusion", "Недостаточно данных");
    await set("document", "Основание " + area);
    await set("evidenceLine", "9");
    await click(".env-editor-pick:has([name=document]) > button");
    await ready(".env-editor-line .record-body");
    assert.equal(await evaluate("document.querySelector('.env-editor-line .record-body').textContent"), "Проверяемая запись.");
    await click(".env-editor-line button");
    assert.match(await evaluate("document.querySelector('[name=evidence]').value"), /#L9@[a-f0-9]{64}/);
    await click(".environment-editor button[type=submit]");
    await ready(".env-conclusion");
    await click(".record-meta a[href*='tab=saved']");
    await until("document.querySelector('.env-result-detail')?.innerText.includes('Недостаточно данных')");
    assert.equal(await evaluate("document.querySelector('.env-result summary').textContent"), "Итог · " + title);
  }

  await evaluate("location.hash='#records?view=compare'");
  await ready(".env-choice input");
  await evaluate("document.querySelectorAll('.env-choice input').forEach((box,i)=>{if(i<2)box.click()})");
  await click(".env-compare .button-primary");
  await set("question", "Сравни редакции");
  assert.equal(await evaluate("document.querySelectorAll('.env-chosen li').length"), 2);
  assert.equal(await evaluate("document.querySelector('.env-preview').value.includes('ID окружения')"), false);
  assert.deepEqual(diagnostics, []);
  process.stdout.write(JSON.stringify(ids));
} finally {
  await close();
}
