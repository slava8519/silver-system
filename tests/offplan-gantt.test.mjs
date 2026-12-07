import assert from "node:assert/strict";
import test from "node:test";

import {parentView} from "../second_brain/web/app/workspace-navigation.js";
import {quickCommands} from "../second_brain/web/app/command-palette.js";
import {mountOkrBoardSuggestions, offplanGanttView} from "../second_brain/web/gantt/offplan-gantt.js";
import {installDOM, makeElement, makeUI} from "./helpers/dom-fake.mjs";

test("parentView and quickCommands support #offplan-gantt navigation", () => {
  assert.equal(parentView("#offplan-gantt"), "#activity?view=projects");
  assert.equal(parentView("#offplan-gantt?standalone=1"), "#activity?view=projects");
  let destination = null;
  const cmds = quickCommands({go: href => { destination = href; }});
  const offplanCmd = cmds.find(c => c.id === "nav-offplan-gantt");
  assert.ok(offplanCmd, "Expected nav-offplan-gantt command in command palette");
  offplanCmd.run();
  assert.equal(destination, "#offplan-gantt");
});

test("offplanGanttView renders projects, toggles standalone tasks, and applies KR link suggestion", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#offplan-gantt"});

  const apiCalls = [];
  const sampleOffplan = {
    name: "TestVault",
    scope: "offplan",
    title: "Проекты вне планов",
    directions: [{id: "d-it", title: "ИТ-проекты"}],
    activePlans: [{id: "pl-q4", title: "OKR Q4", revision: "rev-plan", hasOKR: true}],
    activeKeyResults: [{id: "kr-1", title: "Автотесты < 10 мин", planId: "pl-q4", planTitle: "OKR Q4", direction: "d-it", revision: "rev-kr"}],
    summary: {offplanProjectCount: 1, completedProjectCount: 0, offplanTaskCount: 1, standaloneTaskCount: 1, includedStandaloneCount: 0},
    projects: [{
      id: "p-pw",
      title: "Пилот Playwright",
      direction: "d-it",
      directionTitle: "ИТ-проекты",
      status: "active",
      closed: false,
      projectStart: "2026-10-10",
      due: "2026-11-10",
      start: "2026-10-10",
      end: "2026-11-10",
      taskCount: 1,
      tasks: [{id: "t-pw1", title: "Собрать стенд", start: "2026-10-12", due: "2026-10-20"}],
    }],
    standaloneTasks: [],
    items: [],
  };
  const sampleSuggestions = {
    projectCandidates: [{
      kind: "direction_initiative",
      defaultScope: "offplan",
      directionId: "d-it",
      directionTitle: "ИТ-проекты",
      directionRevision: "rev-dir",
      suggestedTitle: "Тестирование k6",
      entryIds: ["dk_111111111111"],
      reasons: ["Обнаружен старт пилота, тестирования или проектной инициативы"],
    }],
    okrCandidates: [{
      kind: "task",
      suggestedAction: "link_task_to_kr",
      taskId: "t-extra",
      taskTitle: "Ретраи флаки-тестов",
      krId: "kr-1",
      krTitle: "Автотесты < 10 мин",
      krRevision: "rev-kr",
      planId: "pl-q4",
      planTitle: "OKR Q4",
      reason: "Задача принадлежит проекту, связанному с этим КР",
    }],
  };

  try {
    const api = async (path, body) => {
      apiCalls.push({path, body});
      if (path.startsWith("plan/offplan-gantt")) {
        const withStandalone = path.includes("includeStandalone=1");
        return {
          ...sampleOffplan,
          includeStandalone: withStandalone,
          standaloneTasks: withStandalone ? [{id: "t-free", title: "Разовая задача", direction: "d-it", directionTitle: "ИТ-проекты", due: "2026-10-25"}] : [],
        };
      }
      if (path.startsWith("plan/suggestions")) return sampleSuggestions;
      if (path === "plan/okr/link") return {ok: true};
      return {};
    };

    const view = makeElement("div");
    await offplanGanttView(makeUI(doc, {api, go: () => {}}), view);

    const rendered = view.textAll();
    assert.ok(rendered.includes("Пилот Playwright"));
    assert.ok(rendered.includes("Собрать стенд"));
    assert.ok(rendered.includes("Тестирование k6"));
    assert.ok(rendered.includes("Ретраи флаки-тестов"));
    assert.ok(!rendered.includes("Разовая задача"), "Standalone tasks must be hidden by default");

    // Toggle standalone tasks checkbox ON -> reloads with includeStandalone=1
    const checkboxes = view.findAll(el => el.tagName === "INPUT" && el.type === "checkbox");
    assert.ok(checkboxes.length >= 2);
    checkboxes[0].checked = true;
    await checkboxes[0].trigger("change");
    await new Promise(r => setTimeout(r, 0));
    assert.ok(apiCalls.some(c => c.path.includes("includeStandalone=1")));
    assert.ok(view.textAll().includes("Разовая задача"));

    // Click "Привязать к КР" on the task suggestion -> calls POST plan/okr/link
    const linkBtn = view.findAll(el => el.tagName === "BUTTON" && el.textContent === "Привязать к КР")[0];
    assert.ok(linkBtn);
    await linkBtn.trigger("click");
    await new Promise(r => setTimeout(r, 0));
    const linkCall = apiCalls.find(c => c.path === "plan/okr/link");
    assert.deepEqual(linkCall?.body, {id: "kr-1", taskId: "t-extra", revision: "rev-kr"});

    // mountOkrBoardSuggestions mounts collapsible <details> on an active OKR board
    const host = makeElement("section");
    await mountOkrBoardSuggestions(makeUI(doc, {api, go: () => {}}), host, {planId: "pl-q4"});
    const details = host.findAll(el => el.tagName === "DETAILS");
    assert.equal(details.length, 1);
    assert.ok(details[0].textAll().includes("Кандидаты в КР вне расчёта"));
  } finally {
    cleanup();
  }
});
