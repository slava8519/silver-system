import assert from "node:assert/strict";
import test from "node:test";
import {dateText} from "../second_brain/web/gantt/gantt-axis.js";
import {taskInspector} from "../second_brain/web/gantt/gantt-detail.js";
import {snapshotInspector} from "../second_brain/web/gantt/gantt-cycle.js";
import {evidence} from "../second_brain/web/gantt/gantt-okr-source.js";
import {planSourceLink} from "../second_brain/web/shared/note-links.js";
import {updateDocument} from "../second_brain/web/shared/update-document.js";
import {projectUpdatesPanel} from "../second_brain/web/overview/project-updates.js";
import {createDocument, makeElement, makeUI} from "./helpers/dom-fake.mjs";

const node = (tag, cls, text) => makeElement(tag, cls, text);
const ui = makeUI(null, {button: label => node("button", "", label)});
const path = "Tasks/Operations/Launch.md";
const row = {id: "launch", title: "Запуск", path, kind: "task"};
const plan = {items: [row]};
const root = "/vaults/Example";
test("English structured brief fields stay readable in the original language of the record", () => {
  const text = "Outcome: launch agreed. • Done: checked Протокол • Next: notify team "
    + "• Blocker: wait for Личное • Risk: delay • Due date: Friday • Decision: proceed";
  const panel = render({brief:{text}, latest:[], latestTotal:0});
  const fields = [...panel.all()].filter(item => item.tag === "dt");
  assert.deepEqual(fields.filter(item => /^(?:Outcome|Done|Next|Blocker|Risk|Due date|Decision)$/.test(item.textContent))
    .map(item => item.textContent), ["Outcome","Done","Next","Blocker","Risk","Due date","Decision"]);
  assert.ok(fields.some(item => item.textContent === "Risk" && item.className === "gantt-reading-risk"));
  assert.ok(fields.some(item => item.textContent === "Decision" && item.className === "gantt-reading-decision"));
  assert.match(panel.textContent, /checked Протокол/);
});

test("Gantt source actions link directly to the verified source route", () => {
  for (const kind of ["snapshot", "dependency"]) {
    const source = planSourceLink(ui, "Строка 39", kind, "owner", "member");
    assert.equal(source.href, `/source/owner?kind=${kind}&member=member#cited-line`);
    assert.equal(source.target, "_blank");
    assert.equal(source.rel, "noopener");
  }
});
const readiness = {value:"0", date:"2026-11-03", kind:"estimate", reason:"Проверка ещё впереди."};
function render(extra = {}, options = {}) {
  globalThis.document = createDocument();
  const task = {...row, latest:[], latestTotal:0, relations: {predecessors:[], successors:[]}, ...extra};
  return taskInspector({...ui, ...options}, {row, root, plan, task}).element;
}

test("named fields and journal operations remain readable with Markdown and evidence links", () => {
  const text = "Готов черновик. • Сделано: проверен [образец · серия A](../../Notes/Test.md) " +
    "• Дальше: сверить `значение • Срок: по договору` • Срок: пятница";
  const history = "сводка · " + text + " · [Запись](../../Notes/Report.md)";
  const panel = render({brief: {text}, latest: [{text: history}, {text: "Скорость · точность."}], latestTotal: 2});
  const byClass = (root, name) => [...root.all()].find(e => e.className === name);
  for (const name of ["gantt-summary-text", "gantt-event-text"]) {
    const prose = byClass(panel, name);
    const fields = byClass(prose, "gantt-reading-fields");
    assert.deepEqual(fields.children.filter(n => n.tag === "dt").map(n => n.textContent), ["Сделано", "Дальше", "Срок"]);
    const values = fields.children.filter(n => n.tag === "dd");
    assert.equal(values[0].children.find(n => n.tag === "a").textContent, "образец · серия A");
    assert.equal(values[1].children.find(n => n.tag === "code").textContent, "значение • Срок: по договору");
    assert.equal(values[2].textContent, "пятница");
  }
  assert.equal(byClass(panel, "gantt-event-kind").textContent, "сводка");
  const journal = byClass(panel, "gantt-event-text");
  assert.equal(journal.lastElementChild.textContent, "Запись");
  assert.equal(journal.lastElementChild.lastElementChild.tag, "a");
  assert.ok(panel.textContent.includes("Скорость · точность."));
});

test("the same brief and dated event render the same fields on tasks, KRs, projects and directions", () => {
  globalThis.document = createDocument();
  const text = "Стенд готов. • Сделано — проверили доступ; записали `p50; p99` " +
    "• Дальше – открыть [отчёт • Срок: сегодня](https://example.org) • Срок - в пятницу";
  const entry = {date:"2026-12-14", text:"14.12.26. " + text, author:"ai"};
  const task = {...row, brief:{text}, latest:[entry], latestTotal:1};
  const group = {kind:"key_result", id:"ready", label:"КР", rows:[]};
  const panels = [
    render(task),
    taskInspector(ui, {group, task:{...task, readOnly:true}, plan, root}).element,
    ...["project", "direction"].map(type => projectUpdatesPanel(ui, {
      type, projectUpdates:{brief:task.brief, events:[entry], total:1},
    }, undefined, {compact:true})),
  ];
  for (const panel of panels) {
    assert.equal(panel.querySelector(".project-history h2")?.textContent ?? panel.querySelector(".gantt-history h3").textContent, "История");
    assert.equal(panel.querySelector(".project-event-list small")?.textContent ?? panel.querySelector(".gantt-event-head .gantt-byline").textContent, "ИИ");
    const fields = panel.querySelectorAll(".gantt-reading-fields");
    assert.equal(fields.length, 2);
    for (const list of fields) {
      assert.deepEqual([...list.querySelectorAll("dt")].map(n => n.textContent), ["Сделано", "Дальше", "Срок"]);
      assert.deepEqual([...list.querySelectorAll("li")].map(n => n.textContent), ["проверили доступ", "записали p50; p99"]);
      assert.equal(list.querySelector("a").textContent, "отчёт • Срок: сегодня");
      assert.equal(list.querySelector("code").textContent, "p50; p99");
    }
    assert.equal(panel.querySelector("time").dateTime, entry.date);
    assert.ok(!panel.textContent.includes("14.12.26."));
  }
  assert.equal(entry.text, "14.12.26. " + text);
});

test("history only suppresses an exact duplicate stamp and leaves other dates and literal Markdown alone", () => {
  globalThis.document = createDocument();
  const body = (text, eventDate) => updateDocument({path}, text, ui, {eventDate});
  const date = "2026-12-14";
  assert.equal(body("2026-12-14. Done — checked", date).querySelector("dt").textContent, "Done");
  assert.equal(body("14.12.2026. **Подтвердили**", date).querySelector("strong").textContent, "Подтвердили");
  assert.equal(body("14.12.26. Запись без даты").textContent, "14.12.26. Запись без даты");
  assert.equal(body("13.12.26. Другой день.", date).textContent, "13.12.26. Другой день.");
  assert.equal(body("14.12.26.01 — версия", date).textContent, "14.12.26.01 — версия");
  assert.equal(body("`14.12.26. Дата в коде.`", date).querySelector("code").textContent, "14.12.26. Дата в коде.");
  const fields = body("Итог.\nДальше — проверить **метки • Риск — текст**\nРешение: принято", date);
  assert.deepEqual([...fields.querySelectorAll("dt")].map(n => n.textContent), ["Дальше", "Решение"]);
  assert.equal(fields.querySelector("strong").textContent, "метки • Риск — текст");
});

test("dated history hides a matching plain or emphasized stamp before a dash", () => {
  globalThis.document = createDocument();
  const body = text => updateDocument({path}, text, ui, {eventDate:"2026-11-23", journalEntry:true});
  for (const prefix of ["23.11.26 —", "**23.11.26** —", "**23.11.2026:**", "__2026-11-23__ –", "*23.11.26* -"]) {
    const doc = body(prefix + " **Сделано:** [проверка](../../Notes/Check.md)");
    assert.equal(doc.querySelector("dt").textContent, "Сделано");
    assert.equal(doc.querySelector("dd a").textContent, "проверка");
    assert.equal(doc.textContent, "Сделанопроверка");
  }
  for (const [literal, selector, expected] of [
    ["**22.11.26**", "strong", "22.11.26"],
    ["**23.11.25**", "strong", "23.11.25"],
    ["`23.11.26`", "code", "23.11.26"],
    ["[23.11.26](../../Notes/Check.md)", "a", "23.11.26"],
    ["**`23.11.26`**", "strong code", "23.11.26"],
    ["**23**.11.26", "strong", "23"],
  ]) {
    const doc = body(literal + " — проверка");
    assert.equal(doc.querySelector(selector).textContent, expected);
    assert.ok(doc.textContent.endsWith(" — проверка"));
  }
  assert.equal(body("**23.11.26** —").textContent, "23.11.26 —");
  assert.equal(body("**23.11.26 — цитата**").querySelector("strong").textContent, "23.11.26 — цитата");
});

test("only explicit emphasized field names become terms, with values kept as Markdown", () => {
  globalThis.document = createDocument();
  const text = "**Сделано:** **замеры; выводы**; `p50; p99` • **Дальше** — [план](../../Notes/Plan.md)\n"
    + "**Риск**: пример **Дальше** — часть фразы · __Decision:__ accepted";
  for (const journalEntry of [false, true]) {
    const doc = updateDocument({path}, text, ui, {journalEntry});
    assert.deepEqual([...doc.querySelectorAll("dt")].map(n => n.textContent), ["Сделано", "Дальше", "Риск", "Decision"]);
    assert.equal(doc.querySelector("li strong").textContent, "замеры; выводы");
    assert.equal(doc.querySelector("li code").textContent, "p50; p99");
    assert.ok(doc.querySelector("dd a").href.includes("Plan.md"));
    assert.equal(doc.querySelectorAll("dd")[2].querySelector("strong").textContent, "Дальше");
    assert.equal(doc.querySelector(".gantt-reading-risk").textContent, "Риск");
    assert.equal(doc.querySelector(".gantt-reading-decision").textContent, "Decision");
  }
  const literal = updateDocument({path}, "**[Сделано:](../../Notes/Check.md)** текст • **`Next`** — код • **Срок: пятница**", ui);
  assert.equal(literal.querySelector("dt"), null);
  assert.equal(literal.querySelector("strong a").textContent, "Сделано:");
  assert.equal(literal.querySelector("strong code").textContent, "Next");
});

test("compact sections start on the brief and the selected work can switch to history or dates", () => {
  const panel = render({}, {button: (label, cls, click) => Object.assign(node("button", cls, label), {click})});
  const tabs = [...panel.all()].filter(e => e.className === "gantt-inspector-tab");
  assert.equal(panel.getAttribute("data-pane"), "brief");
  for (const tab of tabs) {
    tab.click();
    assert.equal(panel.getAttribute("data-pane"), tab.value);
    assert.deepEqual(tabs.filter(t => t.getAttribute("aria-pressed") === "true"), [tab]);
    assert.ok([...panel.all()].some(e => e.id === tab.getAttribute("aria-controls")));
  }
});

test("task summary and events show labels with safe targets and preserve the Obsidian heading", async () => {
  const href = "../../Notes/%D0%9F%D0%BB%D0%B0%D0%BD%20A.md#%D0%AD%D1%82%D0%B0%D0%BF";
  const brief = {text: "См. [План A](" + href + ") и [место](#^update). [[Notes/План A#Этап|Тот же этап]]."};
  const invalid = ["../../../outside.md", "%2e%2e/out.md", ".hidden/doc.md", "%2Foutside.md",
    "data:text/html,bad", "//example.com/a.md", "file:///private.md", "a%5Cb.md", "%zz.md"];
  const events = [{text: invalid.map((s,i) => "[запись " + i + "](" + s + ")").join(" ") + " <img src=x> [сайт](https://example.org/x)", date:"2026-11-01"}];
  const panel = render({brief, latest:events, latestTotal:events.length});
  const links = [...panel.all()].filter(n => n.tag === "a");
  const entry = links.find(n => n.textContent === "План A");
  const params = new URLSearchParams(entry.href.split("?")[1]);
  assert.match(entry.href, /^#record\?/);
  assert.equal(params.get("path"), "Notes/План A.md");
  assert.equal(params.get("section"), "Этап");
  assert.equal(links.find(n => n.textContent === "Тот же этап").href, entry.href);
  assert.equal(new URL(links.find(n => n.textContent === "место").href).searchParams.get("path"), root + "/" + path + "#^update");
  assert.equal(links.find(n => n.textContent === "сайт").rel, "noopener noreferrer");
  assert.ok(!links.some(n => n.textContent.startsWith("запись")));
  assert.ok(!panel.textContent.includes("%D0"));
  assert.ok(panel.textContent.includes("<img src=x>"));
  assert.ok(![...panel.all()].some(n => n.tag === "img"));
});

test("selected task separates readiness from completion and an old snapshot never reads live readiness", () => {
  const live = render({readiness, completed: "2026-11-07"});
  assert.ok(live.textContent.includes("Готовность0% · Оценка · " + dateText(readiness.date)));
  assert.ok(live.textContent.includes("Факт завершения" + dateText("2026-11-07")));
  assert.ok(live.textContent.includes(readiness.reason));
  assert.ok(render().textContent.includes("ГотовностьНе указана"));
  const snapshot = data => snapshotInspector(ui, {plan, row:{...row, ...data}, root});
  assert.ok(!snapshot({}).textContent.includes("Готовность при закрытии"));
  assert.ok(snapshot({readiness:{...readiness, value:"32.5", kind:"fact"}}).textContent
    .includes("Готовность при закрытии32,5% · Факт · " + dateText(readiness.date)));
});

test("task, KR and closed plan open the cited Inbox original in a new browser tab", () => {
  const id = "af".repeat(32), base = "http://127.0.0.1:8766";
  const quote = "Первый комплект проверен.";
  for (const ext of ["txt", "md"]) {
    const source = {path:`Sources/Originals/${id}.${ext}`, id, line:4, quote, ref:"dd".repeat(32)};
    const state = {...readiness, source};
    const panels = [render({readiness:state}, ui), evidence(ui, root, source),
      snapshotInspector(ui, {plan, row:{...row, readiness:state}, root})];
    for (const panel of panels) {
      assert.ok(panel.textContent.includes(quote));
      const a = [...panel.all()].find(n => n.tag === "a" && n.textContent === "Открыть оригинал");
      const url = new URL(a.href, base);
      assert.equal(url.origin, base);
      assert.equal(url.pathname, "/original/" + id);
      assert.equal(url.searchParams.get("start"), "4");
      assert.equal(a.target, "_blank");
      assert.equal(a.rel, "noopener");
      assert.equal(a.hasEventListener("click"), false);
    }
    for (const broken of [{unavailable:true}, {id:"another-id"}, {line:0}]) {
      const panel = evidence(ui, root, {...source, ...broken, href:"https://other.example/"});
      assert.ok(panel.textContent.includes(quote));
      assert.ok(![...panel.all()].some(n => n.tag === "a"));
    }
  }
});

test("native Markdown evidence opens its verified document URL in the browser", () => {
  const source = {path:"Notes/Report.md", id:"note-1", line:8, ref:"dd".repeat(32), quote:"Проверено.",
    href:"/source/note-1?line=8#cited-line"};
  globalThis.location = new URL("http://127.0.0.1:8766/");
  try {
    const a = [...evidence(ui,root,source).all()].find(n => n.tag === "a");
    assert.equal(a.href,location.origin + source.href);
    assert.equal(a.target,"_blank");
    const unsafe = evidence(ui,root,{...source, href:"https://other.example/source/note-1"});
    assert.ok(![...unsafe.all()].some(n => n.tag === "a"));
  } finally { delete globalThis.window; delete globalThis.location; }
});

test("aggregate rows edit their own journal and frozen rows expose only the recorded slice", () => {
  globalThis.document = createDocument();
  const group = {kind:"key_result", label:"КР", id:"quality", progress:{value:44,hasEstimates:true}, rows:[row]};
  const task = {id:"quality", title:"Стабильность", path:"Plans/Result.md", brief:{text:"Результат сверили."},
    latest:[{text:"Проверен график",date:"2026-11-20"}],latestTotal:1};
  for (const readOnly of [false,true]) {
    const panel = taskInspector(ui, {group,task:{...task,readOnly}, plan:{id:"period"},root}).element;
    const buttons = [...panel.all()].filter(item => item.tag === "button").map(item => item.textContent);
    for (const action of ["Изменить","Добавить","Исправить"]) assert.equal(buttons.includes(action), !readOnly);
    assert.ok(!buttons.includes("Изменить даты"));
    assert.match(panel.textContent,/Готовность работ≈44%/);
    assert.match(panel.textContent,/Результат сверили/);
    assert.match(panel.textContent,/Проверен график/);
    const kr = [...panel.all()].find(item => item.textContent === "Критерии и замеры");
    assert.equal(kr.href,"#okr/quality?plan=period");
  }
});

test("brief fields split plain semicolon-delimited items and preserve inline Markdown", () => {
  const text = [
    "Итог принят; сроки уточняются.",
    "Сделано: согласовали окно; измерили `p50; p99`; сохранили [замер; сводку](../../Notes/Measure.md)",
    "Мешает: ожидание ответа",
    "Риск: брака много; тестов мало",
    "Срок: **пятница; до встречи**",
    "Решение: оставили исходный план"
  ].join(" • ");
  const panel = render({brief:{text}, latest:[{text}], latestTotal:1});
  for (const name of ["gantt-summary-text", "gantt-event-text"]) {
    const prose = [...panel.all()].find(item => item.className === name);
    assert.equal(prose.children[0].textContent, "Итог принят; сроки уточняются.");
    const fields = [...prose.all()].find(item => item.tag === "dl");
    const [done, blocker, risk, due, decision] = fields.children.filter(item => item.tag === "dd");
    assert.deepEqual(done.children[0].children.map(item => item.textContent),
      ["согласовали окно", "измерили p50; p99", "сохранили замер; сводку"]);
    assert.equal([...done.all()].find(item => item.tag === "code").textContent, "p50; p99");
    const link = [...done.all()].find(item => item.tag === "a");
    assert.ok(link.href.includes("Measure.md")); assert.equal(link.textContent, "замер; сводку");
    assert.deepEqual(risk.children[0].children.map(item => item.textContent), ["брака много", "тестов мало"]);
    assert.equal([...due.all()].find(item => item.tag === "strong").textContent, "пятница; до встречи");
    for (const single of [blocker, due, decision]) assert.ok(![...single.all()].some(item => item.tag === "ul"));
    assert.deepEqual(fields.children.filter(item => item.className === "gantt-reading-risk").map(item => item.textContent),
      ["Мешает","Риск"]);
    assert.equal(fields.children.find(item => item.className === "gantt-reading-decision").textContent, "Решение");
  }
});

test("nested work events load only when expanded and keep task links and evidence separate from the row journal", async () => {
  globalThis.document = createDocument();
  const calls = [], chosen = [];
  const group = {kind:"plan", label:"План", id:"period", rows:[row]};
  const controls = {...ui, button:(label, cls, click) => Object.assign(node("button",cls,label), {click})};
  const journal = {workEvents: async offset => {
    calls.push(offset);
    const entry = {taskId:row.id,taskTitle:row.title,taskPath:row.path,id:String(offset),date:"2026-11-25",
      author:"manual", text:"См. [протокол](../../Notes/Check.md)", sources:[{path:"Notes/Check.md",line:3,quote:"Цитата из проверки",unavailable:true}]};
    return {items:[entry],total:2,truncated:offset === 0};
  }};
  const base = {task:{id:"period",title:"Период",path:"Plans/Period.md",latest:[{text:"Собственное событие"}],latestTotal:1},group,plan,root,journal,
    selectMember:id => chosen.push(id)};
  const panel = taskInspector(controls,base).element;
  const nested = [...panel.all()].find(n => n.className === "gantt-work-events");
  assert.equal(nested.open,false);
  assert.deepEqual(calls,[]);
  nested.isConnected = nested.open = true;
  nested.dispatch("toggle");
  await new Promise(resolve => setImmediate(resolve));
  const find = (tag, text) => [...nested.all()].find(n => n.tag === tag && n.textContent === text);
  assert.deepEqual(calls,[0]);
  assert.ok(nested.textContent.includes("Цитата из проверки"));
  assert.equal(new URLSearchParams(find("a","протокол").href.split("?")[1]).get("path"), "Notes/Check.md");
  find("button",row.title).click();
  assert.deepEqual(chosen,[row.id]);
  await find("button","Показать ещё").click();
  assert.deepEqual(calls,[0,1]);
  assert.ok(find("button","Показать ещё").hidden);
  nested.open = false; nested.dispatch("toggle"); nested.open = true; nested.dispatch("toggle");
  assert.deepEqual(calls,[0,1]);
  const frozen = taskInspector(controls,{...base,task:{...base.task,readOnly:true}}).element;
  assert.ok(![...frozen.all()].some(n => n.className === "gantt-work-events"));
  const empty = taskInspector(controls,{...base,task:{...base.task,latest:[],latestTotal:0}}).element;
  assert.ok([...empty.all()].find(n => n.className === "gantt-work-events").open);
  const noWorks = taskInspector(controls,{...base,group:{...group,rows:[]}}).element;
  assert.ok(![...noWorks.all()].some(n => n.className === "gantt-work-events"));
});
