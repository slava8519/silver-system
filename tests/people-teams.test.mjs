import assert from "node:assert/strict";
import test from "node:test";

import {createMemoryStorage, installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {teamViews} from "../second_brain/web/people/teams.js";
import {renderTeamsDirectory} from "../second_brain/web/people/teams-directory.js";
import {renderPersonTeams, renderTeamCard} from "../second_brain/web/people/team-detail.js";
import {
  readTeamContext,
  renderContextPanel,
  teamAction,
  teamNamedForm,
  teamPages,
  teamPicker,
} from "../second_brain/web/people/team-context.js";
import {openPersonPage, personRow} from "../second_brain/web/people/person-page.js";

test("teamViews, renderTeamsDirectory, and renderTeamCard manage org tree, scope filter, rename, and members", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#people?scope=mine"});
  try {
    const apiCalls = [];
    const api = async (endpoint, payload) => {
      apiCalls.push({endpoint, payload});
      if (endpoint.startsWith("people/context")) {
        return {
          revision: "ctx-1",
          owner: {id: "p1", name: "Анна", path: "People/Anna.md"},
          team: {id: "t1", name: "Команда А", path: "Teams/A.md"},
          total: 2,
        };
      }
      if (endpoint.startsWith("org/tree")) {
        return {totalUnits: 1, totalPeople: 2, unassignedCount: 0, roots: [{id: "t1", name: "Команда А", groupKind: "team", status: "active", leads: [], memberCount: 2, totalSubtreeCount: 2, children: []}]};
      }
      if (endpoint.startsWith("people?")) {
        return {items: [{id: "p1", name: "Анна", path: "People/Anna.md"}], total: 1};
      }
      if (endpoint.startsWith("team?")) {
        return {
          id: "t1", name: "Команда А", path: "Teams/A.md", revision: "tr-1",
          summary: "Описание команды",
          leads: [{id: "p1", name: "Анна"}, {id: "missing-lead", missing: true}],
          members: [{id: "p1", name: "Анна", path: "People/Anna.md"}],
          total: 1,
        };
      }
      if (endpoint.startsWith("org/chain")) {
        return {entityType: "team", orgPath: [{id: "co", name: "Орг"}, {id: "t1", name: "Команда А"}], escalationChain: [], directReports: []};
      }
      if (endpoint === "teams/rename" || endpoint === "teams/member") return {ok: true};
      return {};
    };
    const navigated = [];
    const ui = makeUI(doc, {api, go: h => navigated.push(h)});
    const views = teamViews(ui);
    const view = doc.createElement("div");
    doc.body.append(view);

    await views.directory(view, {params: new URLSearchParams("scope=mine"), vault: "V", directions: []}, (p, d) => personRow(ui, p, d));
    assert.ok(view.querySelector(".org-tree-panel"));
    assert.ok(apiCalls.some(c => c.endpoint.includes("teamId=t1") && c.endpoint.includes("subtree=1")));

    // Open team card directly
    view.replaceChildren();
    await renderTeamCard(ui, view, "t1", "V");
    assert.ok(view.textAll().includes("Моя команда"));
    assert.ok(view.textAll().includes("missing-lead"));
    const renameForm = view.querySelector("details.team-form form");
    renameForm.querySelector("input").value = "Команда Б";
    await renameForm.trigger("submit");
    assert.ok(apiCalls.some(c => c.endpoint === "teams/rename" && c.payload.name === "Команда Б"));

    // renderTeamsDirectory delegates ?team=id to openTeamCard
    let delegated = null;
    await renderTeamsDirectory(ui, (_v, id) => { delegated = id; }, view, {
      params: new URLSearchParams("team=t9"), vault: "V", directions: [],
    }, () => {});
    assert.equal(delegated, "t9");
  } finally {
    cleanup();
  }
});

test("team-context handles renderPager integration, teamAction 409 conflict, teamNamedForm, teamPicker lazy toggle, and context panel", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#people"});
  try {
    const navigated = [];
    let failAction = true;
    const api = async endpoint => {
      if (endpoint.startsWith("people/context")) throw new Error("context error");
      if (endpoint.startsWith("teams?")) return {items: [{id: "t1", name: "Команда 1", path: "Teams/1.md"}], total: 1};
      return {};
    };
    const ui = makeUI(doc, {api, go: h => navigated.push(h)});

    // readTeamContext catches errors
    const errCtx = await readTeamContext(ui);
    assert.equal(errCtx.error, "context error");
    const errBox = renderContextPanel(ui, errCtx);
    errBox.querySelector("button.intake-action").click();
    assert.deepEqual(navigated, ["#people"]);

    // teamAction 409 conflict renders reload button
    const feedback = doc.createElement("div");
    const btn = teamAction(ui, "Сохранить", "button", feedback, async () => {
      if (failAction) {
        failAction = false;
        const err = new Error("Conflict");
        err.status = 409;
        throw err;
      }
      return "#people?ok=1";
    });
    doc.body.append(btn, feedback);
    await btn.trigger("click");
    assert.ok(feedback.querySelector("button.intake-action"));
    await btn.trigger("click");
    assert.equal(navigated.at(-1), "#people?ok=1");

    // teamNamedForm reportValidity guard
    let savedValue = null;
    const named = teamNamedForm(ui, "Создать", "Имя", "OK", "", v => { savedValue = v; return false; });
    doc.body.append(named);
    await named.querySelector("form").trigger("submit");
    assert.equal(savedValue, null);
    named.querySelector("input").value = "Новая";
    await named.querySelector("form").trigger("submit");
    assert.equal(savedValue, "Новая");

    // teamPages with renderPager (>20 items)
    const host = doc.createElement("div");
    doc.body.append(host);
    const loadedOffsets = [];
    await teamPages(ui, host, {
      searchLabel: "Поиск",
      load: async ({offset}) => {
        loadedOffsets.push(offset);
        return {
          items: Array.from({length: 20}, (_, i) => ({id: "p" + (offset + i)})),
          total: 25,
        };
      },
      row: item => ui.node("div", "row", item.id),
      empty: "Пусто",
    });
    const pager = host.querySelector("nav.intake-pager");
    assert.ok(pager);
    const nextBtn = pager.querySelectorAll("button").at(-1);
    await nextBtn.trigger("click");
    assert.deepEqual(loadedOffsets, [0, 20]);

    // teamPicker lazy loads only on open toggle
    const picker = teamPicker(ui, "team", "Добавить", () => {});
    doc.body.append(picker);
    assert.equal(picker.querySelector(".team-list"), null);
    picker.open = true;
    picker.dispatch("toggle");
    await new Promise(r => setTimeout(r, 10));
    assert.ok(picker.querySelector(".team-list"));
  } finally {
    cleanup();
  }
});

test("a late person correction response cannot erase newer changes from a reopened card", async () => {
  const session = createMemoryStorage();
  const {doc, cleanup} = installDOM({sessionStorage:session});
  try {
    let resolve;
    const api = async route => {
      if (route === "person/correct") return new Promise(done => { resolve = done; });
      return {id:"p", name:"Test", revision:"v1", facts:[{id:"f", kind:"fact", visibility:"shared", text:"Before", line:2}]};
    };
    const ui = makeUI(doc, {api});
    const state = {correctionDrafts:new Map(), getLastSave:() => null};
    const view = doc.createElement("div");
    doc.body.append(view);
    async function open() {
      view.replaceChildren();
      await openPersonPage(ui, state, () => {}, view, {
        id:"p", params:new URLSearchParams(), vault:"V", binding:"b", directions:[]
      });
    }
    await open();
    view.querySelector(".edit-person-fact").click();
    const form = view.querySelector("form.fact-correction");
    form.querySelector("textarea").value = "Submitted";
    form.querySelector("textarea").dispatch("input");
    const saving = form.trigger("submit");
    await open();
    const input = view.querySelector("textarea");
    input.value = "More recent";
    input.dispatch("input");
    resolve({});
    await saving;
    await open();
    assert.equal(view.querySelector("textarea")?.value, "More recent");
    const key = "second-brain:person-correction:" + JSON.stringify(["b", "p", false, null]);
    assert.equal(JSON.parse(session.getItem(key)).text, "More recent");
  } finally { cleanup(); }
});

test("openPersonPage and renderPersonTeams restore sessionStorage draft, handle 409 conflict, and render lastSave banner", async () => {
  const session = createMemoryStorage();
  const {doc, cleanup} = installDOM({sessionStorage: session});
  try {
    const draftKey = "second-brain:person-correction:" + JSON.stringify(["b1", "p1", false, null]);
    session.setItem(draftKey, JSON.stringify({factId: "f1", revision: "r1", text: "Черновик правки"}));

    let currentPerson = {
      id: "p1",
      name: "Анна",
      path: "People/Anna.md",
      role: "Lead",
      focus: "Quality",
      revision: "r1",
      facts: [{
        id: "f1",
        kind: "role",
        direction: "d1",
        visibility: "shared",
        text: "Ведёт качество",
        line: 5,
        history: [{action: "imported", text: "Исходный"}],
      }],
    };
    let conflictOnce = true;
    const api = async (endpoint, payload) => {
      if (endpoint.startsWith("person?")) return currentPerson;
      if (endpoint.startsWith("people/context")) return {revision: "ctx-1", owner: {id: "p1", name: "Анна", path: "People/Anna.md"}, team: null};
      if (endpoint.startsWith("org/chain")) return {entityType: "person", orgPath: [{id: "co", name: "Орг"}], manager: {id: "m1", name: "Босс", role: "CTO"}, escalationChain: [], directReports: []};
      if (endpoint.startsWith("person/teams")) return {items: [], total: 0};
      if (endpoint === "person/correct") {
        if (conflictOnce) {
          conflictOnce = false;
          currentPerson = {...currentPerson, revision: "r2", facts: [{...currentPerson.facts[0], text: "Обновлённый текст"}]};
          const err = new Error("Conflict");
          err.status = 409;
          throw err;
        }
        return {ok: true, payload};
      }
      return {};
    };
    const ui = makeUI(doc, {api, go: () => {}});
    let lastSave = {
      id: "p1",
      personal: true,
      remainingQueued: true,
      check: {status: "issues", issues: {total: 1, items: [{path: "People/Anna.md", line: 5, message: "Проверить"}]}},
    };
    const state = {
      correctionDrafts: new Map(),
      getLastSave: () => lastSave,
      setLastSave: v => { lastSave = v; },
    };
    const view = doc.createElement("div");
    doc.body.append(view);

    await openPersonPage(ui, state, (v, p) => renderPersonTeams(ui, v, p), view, {
      id: "p1", params: new URLSearchParams(), vault: "V", binding: "b1", directions: [{id: "d1", title: "ИТ"}],
    });

    assert.equal(lastSave, null);
    assert.ok(view.querySelector(".intake-success").textAll().includes("Личные сведения доступны"));
    assert.ok(view.textAll().includes("Моя карточка"));
    assert.ok(view.querySelector(".org-chain-toggle"));

    // Auto-resumed draft opened the correction form automatically
    const corrForm = view.querySelector("form.fact-correction");
    assert.ok(corrForm);
    assert.equal(corrForm.querySelector("textarea").value, "Черновик правки");

    // 409 conflict displays server text + resume button; retrying clears draft
    const save = corrForm.trigger("submit");
    assert.equal(corrForm.inert, true);
    await save;
    assert.equal(corrForm.inert, false);
    assert.ok(corrForm.querySelector("blockquote").textContent.includes("Обновлённый текст"));
    corrForm.querySelector(".editor-feedback button").click();
    await corrForm.trigger("submit");
    assert.equal(session.getItem(draftKey), null);
  } finally {
    cleanup();
  }
});
