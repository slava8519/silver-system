import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {eventCard, workEvents} from "../second_brain/web/gantt/gantt-work-events.js";

const effects = [
  {taskId: "a", taskTitle: "База", taskPath: "Tasks/a.md", text: "Можно восстановить базу."},
  {taskId: "b", taskTitle: "Кабинет", taskPath: "Tasks/b.md", text: "Можно переключить вход."},
];
const event = {...effects[0], date: "2026-04-15", sources: [{quote: "Окно согласовано."}]};

function display(ui) {
  return {
    markdownLink: (n, p) => ui.link(n, p),
    authorText: () => "ИИ",
    evidence: item => ui.node("div", "sources", item.sources.map(s => s.quote).join(" ")),
  };
}

test("one fact shows a link to each affected task, and consumes one slot in the feed", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);
    const selected = [], offsets = [];
    const panel = workEvents(ui, {
      ...display(ui),
      open: false,
      selectMember: id => selected.push(id),
      load: async offset => {
        offsets.push(offset);
        const row = offset === 0 ? {...event, factId: "shared", effects} : {...event, text: "Предыдущая запись."};
        return {total: 2, items: [row], truncated: offset === 0};
      },
    });
    doc.body.append(panel);
    panel.open = true;
    await panel.trigger("toggle");
    const cards = panel.querySelectorAll("article.gantt-event");
    assert.equal(cards.length, 1);
    assert.equal(cards[0].querySelectorAll(".sources").length, 1);
    assert.equal(cards[0].querySelectorAll(".gantt-event-text").length, 2);
    for (const effect of effects) assert.ok(cards[0].textAll().includes(effect.text));
    const links = cards[0].querySelectorAll("button.gantt-action");
    assert.deepEqual(links.map(button => button.textAll()), ["База", "Кабинет"]);
    for (const link of links) link.click();
    assert.deepEqual(selected, ["a", "b"]);
    const more = panel.querySelectorAll("button.gantt-action").at(-1);
    await more.trigger("click");
    assert.deepEqual(offsets, [0, 1]);
    assert.equal(panel.querySelectorAll("article.gantt-event").length, 2);
    assert.ok(panel.textAll().includes("Предыдущая запись."));
    assert.equal(more.hidden, true);
  } finally { cleanup(); }
});

test("a second source is shown only on the task it corroborates", () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);
    const second = {...effects[1], sources: [...event.sources, {quote: "Вход проверен."}]};
    const card = eventCard(ui, {...event, effects: [effects[0], second]}, display(ui));
    assert.deepEqual(card.querySelectorAll(".sources").map(item => item.textAll()),
      ["Окно согласовано.", "Окно согласовано. Вход проверен."]);
  } finally { cleanup(); }
});
