import {catalogSearchText, uiText} from "../shared/i18n.js";

const teamURL = id => "#people?" + new URLSearchParams({team: id});
const personURL = id => "#person/" + encodeURIComponent(id);

function kindLabel(kind) {
  if (kind === "company") return uiText("Компания");
  if (kind === "division") return uiText("Дирекция");
  if (kind === "department") return uiText("Отдел");
  if (kind === "team") return uiText("Команда");
  if (kind === "group") return uiText("Группа");
  return "";
}

const norm = value => catalogSearchText(String(value || "")).trim();

export function unitMatchesQuery(unit, term) {
  if (!term) return true;
  if (norm(unit.name).includes(term)) return true;
  if (unit.summary && norm(unit.summary).includes(term)) return true;
  if (unit.groupKind && norm(unit.groupKind).includes(term)) return true;
  for (const lead of unit.leads || []) {
    if (norm(lead.name).includes(term) || (lead.role && norm(lead.role).includes(term))) return true;
  }
  for (const member of unit.members || []) {
    if (norm(member.name).includes(term) || (member.role && norm(member.role).includes(term))
        || (member.focus && norm(member.focus).includes(term))) return true;
  }
  return false;
}

export function filterOrgTree(roots, query) {
  const term = norm(query);
  if (!term) return roots || [];
  const walk = nodes => {
    const out = [];
    for (const unit of nodes || []) {
      const filteredChildren = walk(unit.children || []);
      if (unitMatchesQuery(unit, term) || filteredChildren.length > 0) {
        out.push({...unit, children: filteredChildren, _forceOpen: true});
      }
    }
    return out;
  };
  return walk(roots || []);
}

export function renderOrgBreadcrumbs(orgPath, ui) {
  const {node, link} = ui;
  const nav = node("nav", "org-breadcrumbs");
  nav.setAttribute("aria-label", uiText("Оргструктура"));
  (orgPath || []).forEach((item, idx) => {
    if (idx > 0) nav.append(node("span", "org-crumb-sep", " → "));
    nav.append(link(item.name, teamURL(item.id), "text-link org-crumb"));
  });
  return nav;
}

export function renderOrgTree(treeData, ui, {query = "", maxAutoOpenDepth = 2, onSelectUnit = null} = {}) {
  const {node, link, counted} = ui;
  const container = node("div", "org-tree");
  const filtered = filterOrgTree(treeData?.roots || [], query);
  if (!filtered.length) {
    container.append(node("p", "empty-state", query ? uiText("Совпадений не найдено.") : uiText("Подразделений пока нет.")));
    return container;
  }

  function renderNode(unit, depth) {
    const hasChildren = (unit.children && unit.children.length > 0);
    const wrap = node("div", "org-node");
    wrap.dataset.depth = String(depth);
    wrap.dataset.unitId = unit.id;

    const head = node("div", "org-node-head");
    const titleBox = node("div", "org-node-title");
    const unitLink = link(unit.name, teamURL(unit.id), "text-link org-unit-link");
    if (onSelectUnit) {
      unitLink.addEventListener("click", ev => {
        ev.preventDefault();
        onSelectUnit(unit);
      });
    }
    titleBox.append(unitLink);
    const unitKindLabel = unit.groupKind ? kindLabel(unit.groupKind) : "";
    if (unitKindLabel) {
      titleBox.append(node("span", "org-kind-badge", unitKindLabel));
    }
    if (unit.status === "archived") {
      titleBox.append(node("span", "org-status-badge", uiText("Архив")));
    }

    const meta = node("div", "org-node-meta");
    for (const lead of unit.leads || []) {
      if (lead.missing) continue;
      const badge = node("span", "org-lead-badge");
      badge.append(node("span", "org-lead-prefix", uiText("Рук.: ")), link(lead.name, personURL(lead.id), "text-link"));
      meta.append(badge);
    }
    const directLabel = counted(unit.memberCount || 0, [uiText("участник"), uiText("участника"), uiText("участников")]);
    const countsText = (unit.totalSubtreeCount || 0) > (unit.memberCount || 0)
      ? `${directLabel} · ${uiText("всего")} ${unit.totalSubtreeCount}`
      : directLabel;
    meta.append(node("span", "org-counts", countsText));

    head.append(titleBox, meta);
    if (unit.summary) {
      head.append(node("p", "muted org-node-summary", unit.summary));
    }

    if (hasChildren) {
      const details = node("details", "org-branch");
      details.open = Boolean(unit._forceOpen || depth < maxAutoOpenDepth);
      const summary = node("summary", "org-branch-summary");
      summary.setAttribute("aria-label", uiText("Подразделения") + " · " + unit.name);
      summary.title = uiText("Подразделения") + " · " + unit.name;
      details.append(summary);
      const childrenBox = node("div", "org-children");
      for (const child of unit.children) {
        childrenBox.append(renderNode(child, depth + 1));
      }
      details.append(childrenBox);
      wrap.append(head, details);
    } else {
      wrap.append(head);
    }
    return wrap;
  }

  for (const rootUnit of filtered) {
    container.append(renderNode(rootUnit, 0));
  }
  return container;
}

export function renderOrgChainPanel(chain, ui) {
  const {node, link} = ui;
  const panel = node("div", "org-chain-panel");
  if (!chain) return panel;

  const esc = chain.escalationChain || [];
  const upBox = node("div", "org-chain-group");
  upBox.append(node("h4", "", uiText("Цепочка вверх")));
  if (!esc.length) {
    upBox.append(node("p", "muted", uiText("Руководитель выше не указан.")));
  } else {
    const list = node("ol", "org-chain-list");
    for (const step of esc) {
      const li = node("li", "org-chain-item");
      if (step.missing) {
        li.append(node("span", "muted", step.id));
      } else {
        li.append(link(step.name, personURL(step.id), "text-link"));
        if (step.role) li.append(node("span", "muted", " · " + step.role));
        if (step.viaTeamName) li.append(node("small", "record-path", " (" + step.viaTeamName + ")"));
      }
      list.append(li);
    }
    upBox.append(list);
  }
  panel.append(upBox);

  const reports = chain.directReports || [];
  if (chain.entityType === "person") {
    const downBox = node("div", "org-chain-group");
    downBox.append(node("h4", "", uiText("Прямые подчинённые")));
    if (!reports.length) {
      downBox.append(node("p", "muted", uiText("Прямых подчинённых нет.")));
    } else {
      const list = node("ul", "org-chain-list");
      for (const rep of reports) {
        const li = node("li", "org-chain-item");
        li.append(link(rep.name, personURL(rep.id), "text-link"));
        if (rep.role) li.append(node("span", "muted", " · " + rep.role));
        list.append(li);
      }
      downBox.append(list);
    }
    panel.append(downBox);
  }
  return panel;
}
