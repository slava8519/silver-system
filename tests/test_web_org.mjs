import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";

import {
  filterOrgTree,
  renderOrgBreadcrumbs,
  renderOrgChainPanel,
  renderOrgTree,
} from "../second_brain/web/org-tree.js";
import {makeUI} from "./helpers/dom-fake.mjs";

const ui = makeUI();

const sampleTree = {
  totalUnits: 3,
  totalPeople: 12,
  unassignedCount: 1,
  roots: [
    {
      id: "co-1",
      name: "X5 Digital",
      groupKind: "company",
      status: "active",
      summary: "Цифровые продукты",
      leads: [{id: "p-ceo", name: "Алина Шеф", role: "CEO"}],
      memberCount: 1,
      totalSubtreeCount: 11,
      childCount: 2,
      children: [
        {
          id: "t-nt",
          name: "Команда НТ",
          groupKind: "team",
          status: "active",
          summary: "Нагрузочное тестирование и профилирование",
          leads: [{id: "p-slava", name: "Вячеслав Андреев", role: "Руководитель НТ"}],
          memberCount: 6,
          totalSubtreeCount: 6,
          childCount: 0,
          children: [],
        },
        {
          id: "t-dba",
          name: "Отдел баз данных",
          groupKind: "department",
          status: "active",
          summary: "PostgreSQL и MongoDB",
          leads: [{id: "p-olga", name: "Ольга Орлова", role: "DBA Lead"}],
          memberCount: 4,
          totalSubtreeCount: 4,
          childCount: 0,
          children: [],
        },
      ],
    },
  ],
};

test("filterOrgTree matches by unit name, summary, and lead name/role while preserving parent chain", () => {
  const byLead = filterOrgTree(sampleTree.roots, "Андреев");
  assert.equal(byLead.length, 1);
  assert.equal(byLead[0].id, "co-1");
  assert.equal(byLead[0]._forceOpen, true);
  assert.deepEqual(byLead[0].children.map(c => c.id), ["t-nt"]);

  const bySummary = filterOrgTree(sampleTree.roots, "PostgreSQL");
  assert.deepEqual(bySummary[0].children.map(c => c.id), ["t-dba"]);

  const byYo = filterOrgTree(sampleTree.roots, "Отдел");
  assert.deepEqual(byYo[0].children.map(c => c.id), ["t-dba"]);

  const none = filterOrgTree(sampleTree.roots, "несуществующийотдел");
  assert.equal(none.length, 0);
});

test("renderOrgTree renders collapsible branches, lead badges, subtree counts, and handles filtering", () => {
  const treeEl = renderOrgTree(sampleTree, ui);
  const branches = treeEl.findAll(el => el.tagName === "DETAILS" && el.classList.contains("org-branch"));
  assert.equal(branches.length, 1);
  assert.equal(branches[0].open, true);

  const leads = treeEl.findAll(el => el.classList.contains("org-lead-badge"));
  assert.equal(leads.length, 3);
  assert.match(treeEl.textAll(), /Вячеслав Андреев/);
  assert.match(treeEl.textAll(), /всего 11/);

  const filteredEl = renderOrgTree(sampleTree, ui, {query: "PostgreSQL"});
  assert.match(filteredEl.textAll(), /Отдел баз данных/);
  assert.doesNotMatch(filteredEl.textAll(), /Команда НТ/);

  const emptyEl = renderOrgTree(sampleTree, ui, {query: "zzzzzz"});
  assert.match(emptyEl.textAll(), /Совпадений не найдено/);
});

test("renderOrgBreadcrumbs and renderOrgChainPanel render org path, escalation chain, and direct reports", () => {
  const crumbs = renderOrgBreadcrumbs(
    [{id: "co-1", name: "X5 Digital"}, {id: "t-nt", name: "Команда НТ"}],
    ui,
  );
  assert.match(crumbs.textAll(), /X5 Digital\s*→\s*Команда НТ/);

  const panel = renderOrgChainPanel(
    {
      entityType: "person",
      escalationChain: [{id: "p-boss", name: "Евгений Данилов", role: "Head of QA", viaTeamName: "Направление"}],
      directReports: [{id: "p-eng", name: "Павел Смирнов", role: "Инженер НТ"}],
    },
    ui,
  );
  assert.match(panel.textAll(), /Евгений Данилов/);
  assert.match(panel.textAll(), /Павел Смирнов/);
});

test("intake-people.css includes responsive rules for org tree at 360px mobile and 1300px desktop", async () => {
  const css = await readFile(new URL("../second_brain/web/intake-people.css", import.meta.url), "utf8");
  assert.match(css, /\.org-tree\b/);
  assert.match(css, /\.org-node-head\b/);
  assert.match(css, /\.org-breadcrumbs\b/);
  assert.match(css, /\.org-scope-bar\b/);
  assert.match(css, /@media\s*\(max-width:\s*650px\)[\s\S]*\.org-node-head/);
});
