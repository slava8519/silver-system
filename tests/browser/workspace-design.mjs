import assert from "node:assert/strict";

export async function verifyWorkspace(command, evaluate, waitFor) {
  const size = width => command("Emulation.setDeviceMetricsOverride", {
    width, height: 850, mobile: width < 600, deviceScaleFactor: 1
  });
  const click = selector => evaluate(`document.querySelector('${selector}').click()`);
  const press = async (key, modifiers = 0) => {
    await command("Input.dispatchKeyEvent", {type: "rawKeyDown", key, modifiers});
    await command("Input.dispatchKeyEvent", {type: "keyUp", key, modifiers});
  };
  const nav = "document.getElementById('workspace-nav')";
  const open = `${nav}.offsetWidth > 0`;
  const ready = "document.querySelector('main:not([aria-busy]) .quick-form') !== null";
  const count = 'document.querySelector(\'.attention-signal[href="#inbox"] .attention-signal-value\')?.textContent';

  await size(1440);
  await waitFor(open, "desktop rail");
  await click(".section-picker");
  assert.equal(await evaluate(open), false);
  const started = await evaluate("performance.timeOrigin");
  await command("Page.reload");
  await waitFor(`performance.timeOrigin !== ${started} && ${ready}`, "reloaded dashboard");
  assert.equal(await evaluate(open), false);
  await click(".section-picker");
  assert.equal(await evaluate(open), true);

  for (const width of [1201, 1200, 901, 681, 390, 320]) {
    await size(width);
    await waitFor(`innerWidth === ${width} && (${open}) === ${width > 1200}`, "responsive navigation");
    assert.equal(await evaluate("document.documentElement.scrollWidth <= innerWidth"), true, String(width));
    if (width > 1200) continue;
    await click(".section-picker");
    const drawer = await evaluate(`({visible: ${open}, overflow: ${nav}.scrollWidth - ${nav}.clientWidth})`);
    assert.deepEqual(drawer, {visible: true, overflow: 0}, "drawer at " + width + "px");
    assert.equal(await evaluate("document.activeElement.dataset.page"), "overview");
    await press("Escape");
    assert.equal(await evaluate(open), false);
    assert.ok(await evaluate("document.activeElement.matches('.section-picker')"));
  }

  await evaluate("document.querySelector('.create-trigger').focus()");
  await press("ArrowDown");
  assert.equal(await evaluate("document.activeElement.hash"), "#inbox?view=capture");
  await press("ArrowUp");
  assert.equal(await evaluate("document.activeElement.hash"), "#new/environment");
  await press("Escape");
  assert.ok(await evaluate("document.activeElement.matches('.create-trigger') && document.querySelector('.create-options').hidden"));

  await evaluate("document.querySelector('.quick-form textarea').focus()");
  await command("Input.insertText", {text: "Проверка заметки из обзора"});
  await click(".section-picker");
  await click('[data-page="records"]');
  await waitFor("!!document.querySelector('.catalog .record-row')", "mobile catalog");
  assert.equal(await evaluate(open), false);
  await click(".catalog-paths");
  await click(".catalog .record-row");
  await waitFor("!!document.querySelector('.record-head')", "card");
  await click("#workspace-back");
  await waitFor("!!document.querySelector('.catalog.show-paths .record-row:focus')", "restored catalog focus");
  await click("#workspace-back");
  await waitFor(`${ready} && ${count} === '1'`, "original attention count");
  assert.equal(await evaluate("document.querySelector('.quick-form textarea').value"), "Проверка заметки из обзора");
  await evaluate("document.querySelector('.quick-form textarea').focus()");
  await press("Enter", 2);
  await waitFor(`${count} === '2' && !!document.querySelector('.quick-feedback a')`, "refreshed Inbox count");
  assert.equal(await evaluate("document.querySelector('.quick-form textarea').value"), "");
  await click(".quick-feedback a");
  await waitFor("!!document.querySelector('.intake-form') && document.querySelector('main').innerText.includes('Проверка заметки из обзора')", "saved source");

  await size(1440);
  await waitFor(open, "expanded rail");
  await click(".area-header .icon-action");
  await waitFor("!!document.querySelector('form.work-editor input[name=title]')", "direction editor");
  await evaluate(`document.querySelector('input[name=title]').value = 'Парфюмерия';
    document.querySelector('form.work-editor').requestSubmit()`);
  await waitFor("!!document.querySelector('.record-head') && document.querySelector('.rail-areas').textContent.includes('Парфюмерия')", "new direction in rail");
  await click('[data-page="overview"]');
  await waitFor(`${ready} && ${count} === '2'`, "desktop overview");
}
