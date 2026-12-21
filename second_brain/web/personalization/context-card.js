import {uiText} from "../shared/i18n.js";
import {button, el, link, node, notice} from "../shared/dom.js";
import {
  buildTargetLabel,
  contextActions,
  contextMatches,
  contextStatuses,
  describeContextError,
  formatContextDateTime,
  formatOperationsLabel,
  sameTarget,
  targetKey,
} from "./context-labels.js";
import {openContextEditor} from "./context-editor.js";
import {openContextSimulation} from "./context-simulate.js";

export function splitDirectAndInherited(items = [], target) {
  const direct = [];
  const inherited = [];
  for (const item of items) {
    if (item.kind !== "context_binding") continue;
    if (sameTarget(item.target, target)) direct.push(item);
    else if (item.coverage === "subtree") inherited.push(item);
  }
  return {direct, inherited};
}

export function sourceScopeLabel(item, currentTarget, targetTitles = null) {
  if (sameTarget(item?.target, currentTarget)) {
    if (currentTarget?.kind === "project") return uiText("Этот проект");
    if (currentTarget?.kind === "direction") return uiText("Это направление");
    return buildTargetLabel(currentTarget, targetTitles);
  }
  return buildTargetLabel(item?.target, targetTitles);
}

export function whenSummary(item) {
  if (!item) return "—";
  const base = item.match === "always" ? contextMatches.always : (item.condition || contextMatches.when);
  const ops = formatOperationsLabel(item.operations);
  const until = item.validUntil ? ` · ${uiText("До ")}${formatContextDateTime(item.validUntil)}` : "";
  return ops && ops !== contextMatches.always ? `${base} (${ops}${until})` : `${base}${until}`;
}

export function activeFlagLabel(item, globalEnabled) {
  if (!globalEnabled && item.status === "active") return uiText("На паузе");
  if (item.status === "active") return uiText("Да");
  if (item.status === "needs_review") return uiText("Требует сверки");
  return contextStatuses[item.status] || item.status;
}

function buildBindingRow(ctx, item, target, globalEnabled) {
  const isDirect = sameTarget(item.target, target);
  const row = el("tr", {dataset: {bindingId: item.id, status: item.status, originScope: isDirect ? "direct" : "inherited"}});
  row.append(
    node("td", "", activeFlagLabel(item, globalEnabled)),
    node("td", "", `${item.skillTitle || item.skillId} · v${item.skillVersion ?? item.version}`),
    node("td", "ctx-condition", whenSummary(item)),
    node("td", "", sourceScopeLabel(item, target, ctx.targetTitles)),
  );

  const actionsCell = el("td", {className: "ctx-row-actions"});
  const tools = el("div", {className: "work-tools"});
  if (isDirect) {
    if (item.status === "needs_review") {
      const recMode = item.brokenScope ? "confirm_scope" : "accept_edit";
      tools.append(button(uiText("Сверить"), "button button-secondary", () =>
        openContextEditor(ctx, "reconcile", {id: item.id, reconcileMode: recMode, target})));
    } else if (item.status === "active" || item.status === "paused") {
      tools.append(
        button(uiText("Изменить связь"), "text-link", () =>
          openContextEditor(ctx, "save_binding", {binding: item, target})),
        button(uiText("Изменить навык во всех местах"), "text-link", () =>
          openContextEditor(ctx, "save_skill", {skill: {id: item.skillId, title: item.skillTitle}, target})),
        button(uiText("Создать копию"), "text-link", () =>
          openContextEditor(ctx, "fork", {binding: item, target})),
        button(contextActions[item.status === "active" ? "pause" : "resume"], "text-link", () =>
          openContextEditor(ctx, item.status === "active" ? "pause" : "resume", {id: item.id, kind: "context_binding", target})),
      );
    }
  } else {
    tools.append(
      button(uiText("Почему так?"), "text-link", () => openContextSimulation(ctx, target)),
      link(uiText("Открыть источник"), "#personalization?section=context", "text-link"),
    );
  }
  actionsCell.append(tools);
  row.append(actionsCell);
  return row;
}

export async function mountTargetContextSkills(host, {
  api,
  target,
  targetTitle = "",
  directionTitle = "",
  directionId = "",
  root = "",
  vaultName = "",
  getPageVersion = null,
  pageVersion = null,
}) {
  if (!host || !api || !target?.kind || !target?.id) return;
  const request = (endpoint, payload = {}) => api("personalization/context/" + endpoint, payload);
  const targetTitles = new Map();
  targetTitles.set(targetKey(target), targetTitle || target.id);
  if (directionId) targetTitles.set(targetKey({kind: "direction", id: directionId}), directionTitle || directionId);

  const section = el("section", {className: "work-panel ctx-card-section", "aria-label": uiText("Связанные навыки")});
  host.append(section);

  async function refresh() {
    if (!section.isConnected) return;
    if (getPageVersion && pageVersion != null && getPageVersion() !== pageVersion) return;
    try {
      const data = await request("view", {target, limit: 50});
      if (!section.isConnected) return;
      if (getPageVersion && pageVersion != null && getPageVersion() !== pageVersion) return;
      if (!data || !Array.isArray(data.items)) {
        section.remove();
        return;
      }
      const ctx = {
        request,
        refresh,
        vault: vaultName,
        root,
        targetTitles,
        revision: data.revision,
        items: data.items,
        skills: [],
      };
      renderSection(ctx, data);
    } catch (error) {
      if (!section.isConnected) return;
      if ((error?.status === 403 || error?.status === 404) && !error?.payload?.code) {
        section.remove();
        return;
      }
      section.replaceChildren(
        node("h2", "work-heading", uiText("Связанные навыки")),
        notice(describeContextError(error)),
        button(uiText("Повторить"), "button button-secondary", refresh),
      );
    }
  }

  function renderSection(ctx, data) {
    const {direct, inherited} = splitDirectAndInherited(data.items, target);
    const countsLabel = `${uiText("Прямых")}: ${direct.length} · ${uiText("Унаследованных")}: ${inherited.length}`;
    const head = el("div", {className: "pref-bar"},
      el("div", {className: "ctx-badges"},
        node("h2", "work-heading", uiText("Связанные навыки")),
        node("span", "ctx-badge", countsLabel)),
      el("div", {className: "work-tools"},
        button(uiText("Создать навык"), "button button-primary", () => openContextEditor(ctx, "save_pair", {target})),
        button(uiText("Привязать существующий"), "button button-secondary", () => openContextEditor(ctx, "save_binding", {target})),
        button(uiText("Почему так?"), "button button-secondary", () => openContextSimulation(ctx, target))));

    section.replaceChildren(head);
    if (!data.enabled) {
      section.append(el("p", {className: "pref-caution"},
        uiText("Ситуативные навыки на паузе и не участвуют в ответах. "),
        link(uiText("Перейти к настройке режима"), "#personalization?section=context", "text-link")));
    }

    const rows = [...direct, ...inherited];
    if (!rows.length) {
      section.append(node("p", "empty-state",
        uiText("Связанных навыков пока нет. Создайте методику или привяжите существующую, чтобы ИИ учитывал её при работе с этой карточкой.")));
      return;
    }

    const table = el("table", {className: "ctx-table"},
      el("thead", {}, el("tr", {},
        node("th", "", uiText("Действует")),
        node("th", "", uiText("Навык")),
        node("th", "", uiText("Когда")),
        node("th", "", uiText("Откуда")),
        node("th", "", uiText("Доступные действия")))),
      el("tbody", {}, ...rows.map(item => buildBindingRow(ctx, item, target, data.enabled))));
    section.append(el("div", {className: "ctx-table-wrap"}, table));
  }

  await refresh();
}
