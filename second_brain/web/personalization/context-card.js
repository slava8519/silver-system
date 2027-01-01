import {uiText} from "../shared/i18n.js";
import {button, el, link, node, notice} from "../shared/dom.js";
import {fetchContextCatalog, isOwnerSession, postContextAction} from "../shared/api.js";
import {
  bindingSkillStatusLabel,
  buildTargetLabel,
  contextActions,
  contextMatches,
  contextStatuses,
  describeContextError,
  formatContextDateTime,
  formatOperationsLabel,
  mergeTargetTitles,
  sameTarget,
  targetKey,
} from "./context-labels.js";
import {openContextEditor} from "./context-editor.js";
import {openContextSimulation} from "./context-simulate.js";
import {openContextDetail} from "./context-panel.js";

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
  const notPart = item.match === "when" && item.whenNot ? ` · ${uiText("Не применять")}: ${item.whenNot}` : "";
  const ops = formatOperationsLabel(item.operations);
  const until = item.validUntil ? ` · ${uiText("До ")}${formatContextDateTime(item.validUntil)}` : "";
  return ops && ops !== contextMatches.always ? `${base}${notPart} (${ops}${until})` : `${base}${notPart}${until}`;
}

export function activeFlagLabel(item, globalEnabled) {
  if (!globalEnabled && item.status === "active") return uiText("На паузе");
  if (item.status === "active" && item.skillStatus != null && item.skillStatus !== "active") {
    return bindingSkillStatusLabel(item.skillStatus);
  }
  if (item.status === "active") return uiText("Да");
  if (item.status === "needs_review") return uiText("Требует сверки");
  return contextStatuses[item.status] || item.status;
}

function buildTargetFilterUrl(target) {
  const p = new URLSearchParams({section: "context"});
  if (target?.kind) p.set("targetKind", target.kind);
  if (target?.id) p.set("targetId", target.id);
  if (target?.sourceKey) p.set("sourceKey", target.sourceKey);
  if (target?.version != null) p.set("templateVersion", String(target.version));
  return "#personalization?" + p.toString();
}

function buildInheritedSourceHref(item) {
  const t = item?.target;
  if (t?.id && ["direction", "project", "note"].includes(t.kind)) {
    return "#record/" + encodeURIComponent(t.id);
  }
  const p = new URLSearchParams({section: "context"});
  if (item?.skillId) p.set("skillId", item.skillId);
  if (t?.kind) p.set("targetKind", t.kind);
  if (t?.id) p.set("targetId", t.id);
  if (t?.sourceKey) p.set("sourceKey", t.sourceKey);
  if (t?.version != null) p.set("templateVersion", String(t.version));
  return "#personalization?" + p.toString();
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
      const scopeProblem = Boolean(item.brokenScope || item.scopeMismatch);
      const recMode = scopeProblem ? "confirm_scope" : "accept_edit";
      tools.append(button(uiText("Сверить"), "button button-secondary", () =>
        openContextEditor(ctx, "reconcile", {
          id: item.id, kind: "context_binding",
          brokenScope: item.brokenScope, scopeMismatch: item.scopeMismatch,
          reconcileMode: recMode, target,
        })));
    } else if (item.status === "revoked" || item.status === "expired") {
      tools.append(button(uiText("Восстановить"), "text-link", () =>
        openContextEditor(ctx, "restore", {id: item.id, version: item.version, kind: "context_binding", validUntil: item.validUntil, target})));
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
    tools.append(button(uiText("Подробнее"), "text-link", () => openContextDetail(ctx, item)));
  } else {
    tools.append(
      button(uiText("Почему так?"), "text-link", () => openContextSimulation(ctx, target)),
      link(uiText("Открыть источник"), buildInheritedSourceHref(item), "text-link"),
    );
  }
  if (item.skillStatus != null && item.skillStatus !== "active" && item.skillId) {
    tools.append(button(uiText("Открыть навык"), "text-link", () =>
      openContextDetail(ctx, {id: item.skillId, kind: "context_skill", title: item.skillTitle})));
  }
  actionsCell.append(tools);
  row.append(actionsCell);
  return row;
}

function buildSectionBody(ctx, data, target, rows) {
  const nodes = [];
  if (!data.enabled) {
    nodes.push(el("p", {className: "pref-caution"},
      uiText("Ситуативные навыки на паузе и не участвуют в ответах. "),
      link(uiText("Перейти к настройке режима"), "#personalization?section=context", "text-link")));
  }
  if (data.truncated) {
    nodes.push(el("p", {className: "pref-caution"},
      `${uiText("Показана часть правил. Всего в списке: ")}${data.totalCount ?? rows.length}. `,
      link(uiText("Открыть весь список"), buildTargetFilterUrl(target), "text-link")));
  }
  if (!rows.length) {
    nodes.push(node("p", "empty-state",
      uiText("Связанных навыков пока нет. Создайте методику или привяжите существующую, чтобы ИИ учитывал её при работе с этой карточкой.")));
    return nodes;
  }
  const table = el("table", {className: "ctx-table"},
    el("thead", {}, el("tr", {},
      node("th", "", uiText("Действует")),
      node("th", "", uiText("Навык")),
      node("th", "", uiText("Когда")),
      node("th", "", uiText("Откуда")),
      node("th", "", uiText("Доступные действия")))),
    el("tbody", {}, ...rows.map(item => buildBindingRow(ctx, item, target, data.enabled))));
  nodes.push(el("div", {className: "ctx-table-wrap"}, table));
  return nodes;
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
  compact = false,
}) {
  if (!host || !api || !target?.kind || (target.kind !== "vault" && !target?.id)) return;
  if (!isOwnerSession()) return;
  const request = (endpoint, payload = {}) => postContextAction(endpoint, payload, api);
  const targetTitles = new Map();
  targetTitles.set(targetKey(target), targetTitle || target.id || uiText("Всё хранилище"));
  if (directionId) targetTitles.set(targetKey({kind: "direction", id: directionId}), directionTitle || directionId);

  const ownerDoc = host.ownerDocument || globalThis.document;
  const section = el("section", {
    className: compact ? "work-panel ctx-card-section ctx-card-compact" : "work-panel ctx-card-section",
    "aria-label": uiText("Связанные навыки"),
  });
  host.append(section);
  let compactOpen = false;
  const stillActive = () => section.isConnected
    && (!ownerDoc || globalThis.document === ownerDoc)
    && (!getPageVersion || pageVersion == null || getPageVersion() === pageVersion);

  async function refresh() {
    if (!section.isConnected) await Promise.resolve();
    if (!stillActive()) return;
    try {
      const MAX_PAGES = 20;
      const allItems = [];
      let offset = 0;
      let last = null;
      let truncated = false;
      for (let page = 0; page < MAX_PAGES; page++) {
        const data = await fetchContextCatalog({target, offset, limit: 50}, api);
        if (!stillActive()) return;
        if (!data || !Array.isArray(data.items)) {
          section.remove();
          return;
        }
        last = data;
        if (data.targetTitles) mergeTargetTitles(targetTitles, data.targetTitles);
        for (const row of data.items) allItems.push(row);
        if (data.nextOffset == null || data.nextOffset <= offset) break;
        offset = data.nextOffset;
        if (page === MAX_PAGES - 1) truncated = true;
      }
      const merged = {...last, items: allItems, truncated, totalCount: last?.total ?? allItems.length};
      const ctx = {
        request, refresh, vault: vaultName, root, targetTitles,
        revision: merged.revision, items: merged.items, skills: [],
      };
      renderSection(ctx, merged);
    } catch (error) {
      if (!stillActive()) return;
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
    const rows = [...direct, ...inherited];
    const tools = el("div", {className: "work-tools"},
      button(uiText("Создать навык"), "button button-primary", () => openContextEditor(ctx, "save_pair", {target})),
      button(uiText("Привязать существующий"), "button button-secondary", () => openContextEditor(ctx, "save_binding", {target})),
      button(uiText("Почему так?"), "button button-secondary", () => openContextSimulation(ctx, target)));
    const bodyNodes = buildSectionBody(ctx, data, target, rows);

    if (compact) {
      const summary = el("summary", {className: "ctx-compact-summary"},
        node("strong", "", uiText("Связанные навыки")),
        node("span", "ctx-badge", countsLabel),
        !data.enabled ? node("span", "ctx-badge", uiText("На паузе")) : null,
        rows.some(r => r.status === "needs_review" || r.skillStatus === "needs_review") ? node("span", "ctx-badge", uiText("Нужна сверка")) : null);
      const fold = el("details", {className: "ctx-compact-fold", open: compactOpen},
        summary, el("div", {className: "ctx-compact-body"}, tools, ...bodyNodes));
      fold.addEventListener("toggle", () => { compactOpen = fold.open; });
      section.replaceChildren(fold);
      return;
    }

    const head = el("div", {className: "pref-bar"},
      el("div", {className: "ctx-badges"}, node("h2", "work-heading", uiText("Связанные навыки")), node("span", "ctx-badge", countsLabel)),
      tools);
    section.replaceChildren(head, ...bodyNodes);
  }

  await refresh();
}
