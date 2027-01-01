import {uiText} from "../shared/i18n.js";
import {button, el, labelled, link, node, notice, option} from "../shared/dom.js";
import {renderPager} from "../shared/pager.js";
import {
  bindingSkillStatusLabel, buildTargetLabel, contextActions, contextCoverages, contextMatches, contextOrigins,
  contextPurposes, contextStatuses, contextTargetKinds, describeContextError, formatContextDateTime,
  formatOperationsLabel, mergeTargetTitles, TARGET_KINDS, targetKey,
} from "./context-labels.js";
import {buildDirectionProjectSelects, buildToggleSwitch, openContextEditor} from "./context-editor.js";
import {openContextSimulation} from "./context-simulate.js";
import {openContextDetail, renderAuditBadge, renderContextProposalCard} from "./context-proposal-card.js";
import {openStarterPacks} from "./starter-packs.js";

export {describeContextError, mergeTargetTitles, openContextDetail, renderContextProposalCard};

export function buildTargetTitlesMap(directions = [], projects = []) {
  const map = new Map();
  for (const d of directions) map.set(targetKey({kind: "direction", id: d.id}), d.title || d.id);
  for (const p of projects) map.set(targetKey({kind: "project", id: p.id}), p.title || p.id);
  return map;
}

export function filterContextItems(items = [], kindFilter = "", targetKind = "") {
  return items.filter(item => {
    if (kindFilter && item.kind !== kindFilter) return false;
    if (targetKind && (item.kind !== "context_binding" || item.target?.kind !== targetKind)) return false;
    return true;
  });
}

function buildModeSwitches(ctx, state) {
  const panel = el("section", {className: "pref-modes ctx-modes", "aria-label": uiText("Режим ситуативных навыков")},
    node("h3", "work-heading", uiText("Режим ситуативных навыков")));
  const rows = [
    ["enabled", uiText("Использовать ситуативные навыки"),
      uiText("Автономный режим, не зависит от общих настроек ответов. Пауза останавливает и приём предложений.")],
    ["proposals", uiText("Предложения из чата"),
      uiText("Просьбы запомнить методику попадут во Входящие для вашего подтверждения.")],
    ["allowInteractiveSkills", uiText("Разрешить прямое применение навыков из чата (opt-in)"),
      uiText("Узкие owner-навыки (project/direction), прошедшие гейт в чистой сессии, применятся с записью в журнале операций (ops undo). Область vault, deliverable, tainted-сессии и конфликты всегда требуют подтверждения в панели.")],
  ];
  for (const [key, title, desc] of rows) {
    const next = !state[key];
    const nextSettings = {
      enabled: Boolean(state.enabled),
      proposals: Boolean(state.proposals),
      allowInteractiveSkills: Boolean(state.allowInteractiveSkills),
      [key]: next,
    };
    const help = node("p", "", desc);
    help.id = "ctx-mode-" + key;
    const toggle = buildToggleSwitch({
      title, checked: Boolean(state[key]), disabled: key !== "enabled" && !state.enabled,
      dataset: {ctxMode: key}, describedBy: help.id,
      onClick: () => openContextEditor(ctx, "configure", nextSettings),
    });
    panel.append(el("div", {className: "pref-mode"},
      el("div", {className: "pref-line"}, node("strong", "", title), toggle), help));
  }
  return panel;
}

function renderContextCard(ctx, state, item, onFilterSkill, deadSkillIds = new Set()) {
  if (item.kind === "context_proposal") return renderContextProposalCard(ctx, item);
  const isSkill = item.kind === "context_skill";
  const card = el("article", {className: "ctx-card", dataset: {status: item.status, kind: item.kind, id: item.id}});
  let statusLabel = !state.enabled && item.status === "active"
    ? uiText("На паузе")
    : (contextStatuses[item.status] || item.status);
  if (!isSkill && state.enabled && item.status === "active" && item.skillStatus != null && item.skillStatus !== "active") {
    statusLabel = bindingSkillStatusLabel(item.skillStatus);
  }
  const titleText = isSkill
    ? (item.title || item.id)
    : `${item.skillTitle || item.skillId || item.id}${item.skillVersion != null ? ` · v${item.skillVersion}` : ""}`;
  const badges = el("div", {className: "ctx-badges"},
    node("span", "ctx-badge", statusLabel),
    node("span", "muted", isSkill ? uiText("Навык") : uiText("Привязка")),
    node("span", "muted", `v${item.version}`),
    node("span", "muted", contextOrigins[item.origin] || item.origin));
  if (isSkill && item.specVersion) {
    const isV2 = item.specVersion === "skill-spec/v2";
    badges.append(el("span", {
      className: isV2 ? "ctx-badge ctx-badge-v2" : "ctx-badge ctx-badge-v1",
      dataset: {specVersion: item.specVersion},
    }, isV2 ? "v2" : uiText("v1 legacy")));
  }
  if (isSkill && item.approvedVia) {
    const auditEl = renderAuditBadge(item.approvedVia);
    if (auditEl) badges.append(auditEl);
  }
  if (isSkill && (item.isDead || deadSkillIds.has(item.id))) {
    badges.append(el("span", {className: "ctx-badge gl-badge-warn", dataset: {ctxDeadBadge: "1"}}, uiText("0 срабатываний за 60 дн.")));
  }
  card.append(badges, node("h4", "ctx-card-title", titleText));

  if (isSkill) {
    const skillMeta = [
      `${uiText("Привязок: ")}${item.bindingCount ?? 0}`,
      item.bodyTokens != null ? `${item.bodyTokens} tok` : "",
      item.lastTriggeredAt ? `${uiText("Последнее срабатывание")}: ${formatContextDateTime(item.lastTriggeredAt)}` : "",
    ].filter(Boolean);
    card.append(node("p", "muted ctx-meta", skillMeta.join(" · ")));
  } else {
    const metaParts = [
      buildTargetLabel(item.target, ctx.targetTitles), contextCoverages[item.coverage] || item.coverage,
      formatOperationsLabel(item.operations), contextPurposes[item.purpose] || item.purpose,
    ];
    if (item.group) metaParts.push(`${uiText("Группа правил")}: ${item.group}`);
    if (item.validUntil) metaParts.push(uiText("До ") + formatContextDateTime(item.validUntil));
    card.append(node("p", "muted ctx-meta", metaParts.filter(Boolean).join(" · ")),
      item.match === "when" ? node("p", "ctx-condition", item.condition || "") : node("p", "muted", contextMatches.always));
    if (item.match === "when" && item.whenNot) {
      card.append(node("p", "muted ctx-meta", `${uiText("Не применять")}: ${item.whenNot}`));
    }
  }

  const tools = el("div", {className: "work-tools"});
  tools.append(button(uiText("Подробнее"), "button button-secondary", () => openContextDetail(ctx, item)));
  if (isSkill) {
    tools.append(button(uiText("Где применяется"), "button button-secondary", () => onFilterSkill(item)));
    if (item.status === "active" || item.status === "paused") {
      tools.append(button(uiText("Привязать"), "button button-secondary", () => openContextEditor(ctx, "save_binding", {skill: item})));
      tools.append(button(uiText("Изменить"), "button button-secondary", () => openContextEditor(ctx, "save_skill", {skill: item})));
    }
  } else {
    if (item.status === "active" || item.status === "paused") {
      tools.append(button(uiText("Изменить связь"), "button button-secondary", () => openContextEditor(ctx, "save_binding", {binding: item})));
      tools.append(button(uiText("Создать копию"), "button button-secondary", () => openContextEditor(ctx, "fork", {binding: item})));
    }
    if (item.status === "active" && state.enabled) {
      tools.append(button(uiText("Почему так?"), "pager-action", () => openContextSimulation(ctx, item.target)));
    }
    if (item.skillStatus != null && item.skillStatus !== "active" && item.skillId) {
      tools.append(button(uiText("Открыть навык"), "button button-secondary", () =>
        openContextDetail(ctx, {id: item.skillId, kind: "context_skill", title: item.skillTitle})));
    }
  }
  if (item.status === "needs_review") {
    const scopeProblem = Boolean(item.brokenScope || item.scopeMismatch);
    tools.append(button(uiText("Сверить"), "button button-secondary", () =>
      openContextEditor(ctx, "reconcile", {
        id: item.id, kind: item.kind,
        brokenScope: item.brokenScope, scopeMismatch: item.scopeMismatch,
        reconcileMode: scopeProblem ? "confirm_scope" : "accept_edit",
      })));
  } else if (item.status === "revoked" || item.status === "expired") {
    tools.append(button(uiText("Восстановить"), "button button-secondary", () =>
      openContextEditor(ctx, "restore", {id: item.id, version: item.version, kind: item.kind, validUntil: item.validUntil})));
  }
  if (item.status === "active" || item.status === "paused") {
    const act = item.status === "active" ? "pause" : "resume";
    tools.append(button(contextActions[act], "button button-secondary", () => openContextEditor(ctx, act, {id: item.id, kind: item.kind})));
  }
  if (item.status !== "revoked") {
    tools.append(button(uiText("Отозвать"), "pager-action", () => openContextEditor(ctx, "revoke", {id: item.id, kind: item.kind})));
  }
  tools.append(button(uiText("Забыть"), "pager-action pref-forget", () => openContextEditor(ctx, "forget", {id: item.id, kind: item.kind})));
  card.append(tools);
  return card;
}

function resolveFilterTarget(filter, directions = [], projects = []) {
  const k = filter.targetKind;
  if (!k) return null;
  if (k === "vault") return {kind: "vault"};
  const id = k === "direction" && directions.length ? (filter.targetId || "")
    : k === "project" && projects.length ? (filter.targetId || "")
    : (filter.targetId || "").trim();
  if (!id) return null;
  if (k === "source") {
    const sk = (filter.sourceKey || "").trim();
    return sk ? {kind: "source", id, sourceKey: sk} : null;
  }
  if (k === "report_template") return {kind: "report_template", id, version: Number(filter.templateVersion) || 1};
  return {kind: k, id};
}

function buildTargetFilterControls(filter, directions, projects, onApply) {
  const kindSel = el("select", {name: "ctxTargetKind"});
  kindSel.append(option("", uiText("Все цели")));
  for (const k of TARGET_KINDS) kindSel.append(option(k, contextTargetKinds[k] || k));
  kindSel.value = filter.targetKind;
  const {dirSel, projSel} = buildDirectionProjectSelects({
    directions, projects, dirName: "ctxTargetDir", projName: "ctxTargetProj",
    dirAllLabel: uiText("Все направления"), projAllLabel: uiText("Все проекты"),
  });
  const idInput = el("input", {name: "ctxTargetId", maxLength: 128, value: filter.targetId, placeholder: uiText("ID цели (необязательно)")});
  const srcInput = el("input", {name: "ctxSourceKey", maxLength: 64, value: filter.sourceKey, placeholder: uiText("Ключ mcp")});
  const verInput = el("input", {name: "ctxTemplateVersion", type: "number", min: 1, value: filter.templateVersion || 1});

  const dirWrap = labelled(uiText("Направление"), dirSel);
  const projWrap = labelled(uiText("Проект"), projSel);
  const idWrap = labelled(uiText("ID цели"), idInput);
  const srcWrap = labelled(uiText("Ключ источника (mcp)"), srcInput);
  const verWrap = labelled(uiText("Версия шаблона"), verInput);
  if (filter.targetKind === "direction") dirSel.value = filter.targetId;
  if (filter.targetKind === "project") projSel.value = filter.targetId;

  function sync() {
    const k = kindSel.value;
    dirWrap.hidden = k !== "direction" || !directions.length;
    projWrap.hidden = k !== "project" || !projects.length;
    idWrap.hidden = !k || k === "vault" || !dirWrap.hidden || !projWrap.hidden;
    srcWrap.hidden = k !== "source";
    verWrap.hidden = k !== "report_template";
  }
  const read = () => {
    filter.targetKind = kindSel.value;
    filter.targetId = !dirWrap.hidden ? dirSel.value : !projWrap.hidden ? projSel.value : idInput.value.trim();
    filter.sourceKey = srcInput.value.trim();
    filter.templateVersion = Number(verInput.value) || 1;
  };
  kindSel.addEventListener("change", () => {
    filter.targetId = "";
    dirSel.value = "";
    projSel.value = "";
    idInput.value = "";
    sync();
    read();
    onApply();
  });
  dirSel.addEventListener("change", () => { read(); onApply(); });
  projSel.addEventListener("change", () => { read(); onApply(); });
  for (const input of [idInput, srcInput, verInput]) {
    input.addEventListener("keydown", ev => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        read();
        onApply();
      }
    });
  }
  sync();
  return {
    row: el("div", {className: "ctx-target-filter"}, labelled(uiText("Область цели"), kindSel), dirWrap, projWrap, idWrap, srcWrap, verWrap),
    read,
  };
}

function initFilterFromParams(params) {
  const get = k => (typeof params?.get === "function" ? params.get(k) : params?.[k]) || "";
  const validStatuses = new Set(["active", "paused", "revoked", "expired", "needs_review"]);
  const validKinds = new Set(["context_skill", "context_binding"]);
  const status = get("status");
  const kind = get("kind");
  const targetKind = get("targetKind");
  const tplVerRaw = Number(get("templateVersion"));
  const offsetRaw = Number(get("offset"));
  return {
    query: get("query"),
    status: validStatuses.has(status) ? status : "",
    kind: validKinds.has(kind) ? kind : "",
    skillId: get("skillId"),
    skillTitle: get("skillTitle"),
    targetKind: TARGET_KINDS.includes(targetKind) ? targetKind : "",
    targetId: get("targetId"),
    sourceKey: get("sourceKey"),
    templateVersion: Number.isInteger(tplVerRaw) && tplVerRaw >= 1 ? tplVerRaw : 1,
    deadOnly: get("dead") === "1" || get("dead") === "true",
    offset: Number.isInteger(offsetRaw) && offsetRaw >= 0 ? offsetRaw : 0,
    limit: 20,
  };
}

function renderDeadSkillsBanner(ctx, deadSkills, filter, onToggleDead) {
  if (!deadSkills.length) return null;
  const bar = el("div", {className: "ctx-dead-banner", dataset: {ctxDeadBanner: "1"}},
    node("span", "", `${uiText("Неиспользуемые навыки (0 срабатываний за 60 дней)")}: ${deadSkills.length}`));
  const tools = el("div", {className: "work-tools"});
  const filterBtn = button(
    filter.deadOnly ? uiText("Показать все навыки") : uiText("Показать неиспользуемые"),
    "button button-secondary",
    onToggleDead,
  );
  filterBtn.dataset.ctxDeadFilter = "1";
  tools.append(filterBtn);
  bar.append(tools);
  if (filter.deadOnly) {
    const quickList = el("ul", {className: "ctx-dead-list"});
    for (const ds of deadSkills) {
      if (!ds?.id) continue;
      const days = ds.daysSinceLastUse != null ? ` · ${ds.daysSinceLastUse} ${uiText("дн.")}` : "";
      const li = el("li", {className: "ctx-dead-row", dataset: {ctxDeadId: ds.id}},
        node("span", "", `${ds.title || ds.id}${days}`),
        el("div", {className: "work-tools"},
          button(uiText("Приостановить"), "pager-action", () => openContextEditor(ctx, "pause", {id: ds.id, kind: "context_skill"})),
          button(uiText("Отозвать"), "pager-action", () => openContextEditor(ctx, "revoke", {id: ds.id, kind: "context_skill"}))));
      quickList.append(li);
    }
    if (quickList.childElementCount) bar.append(quickList);
  }
  return bar;
}

export async function mountContextPanel(host, {
  request, vault = "", root = "", directions = [], projects = [], params = null, onChanged = null,
}) {
  const filter = initFilterFromParams(params);
  const targetTitles = buildTargetTitlesMap(directions, projects);
  let seq = 0;

  async function refresh(action = "", result = null) {
    if (!host.isConnected) return;
    const ticket = ++seq;
    host.replaceChildren(node("p", "muted", uiText("Загружаем ситуативные навыки…")));
    try {
      const targetFilter = resolveFilterTarget(filter, directions, projects);
      const payload = {offset: filter.offset, limit: filter.limit};
      if (filter.query.trim()) payload.query = filter.query.trim();
      if (filter.status) payload.status = filter.status;
      if (filter.kind) payload.kind = filter.kind;
      if (filter.skillId) payload.skillId = filter.skillId;
      if (targetFilter) payload.target = targetFilter;
      else if (filter.targetKind) payload.targetKind = filter.targetKind;
      const data = await request("view", payload);
      if (ticket !== seq || !host.isConnected) return;
      if (data?.targetTitles) mergeTargetTitles(targetTitles, data.targetTitles);
      const ctx = {request, refresh, vault, root, directions, projects, targetTitles, revision: data.revision, items: data.items || [], skills: []};
      renderPanel(ctx, data, result, targetFilter);
      if (action && onChanged) onChanged(action, result);
    } catch (error) {
      if (ticket !== seq || !host.isConnected) return;
      host.replaceChildren(notice(describeContextError(error)), button(uiText("Повторить"), "button button-secondary", () => refresh()));
    }
  }

  function renderPanel(ctx, data, result, targetFilter) {
    const section = el("section", {className: "ctx-panel", "aria-label": uiText("Ситуативные навыки")});
    const activeTarget = targetFilter || {kind: "vault"};
    const toolbar = el("div", {className: "work-tools ctx-toolbar"},
      button(uiText("Создать навык"), "button button-primary", () => openContextEditor(ctx, "save_skill")),
      button(uiText("Привязать к карточке"), "button button-secondary", () => openContextEditor(ctx, "save_binding", targetFilter ? {target: targetFilter} : {})),
      button(uiText("Стартовые пакеты"), "button button-secondary", () => openStarterPacks(ctx, targetFilter ? {target: targetFilter} : {})),
      button(uiText("Почему так?"), "button button-secondary", () => openContextSimulation(ctx, activeTarget)));
    section.append(el("div", {className: "pref-bar"}, node("h2", "work-heading", uiText("Ситуативные навыки")), toolbar));
    if (result) section.append(el("p", {role: "status", className: "pref-saved"}, uiText("Изменения сохранены.")));
    if (!data.enabled) {
      section.append(node("p", "pref-caution", uiText("Ситуативные навыки на паузе. Включите режим справа, чтобы они применялись в чатах.")));
    }
    if (Array.isArray(data.issues) && data.issues.length) {
      section.append(el("p", {className: "pref-caution"},
        uiText("Есть записи ситуативных навыков, требующие сверки. "),
        link(uiText("Проверить хранилище"), "#check", "text-link")));
    }
    const deadSkills = Array.isArray(data.deadSkills) ? data.deadSkills : [];
    const deadSkillIds = new Set(deadSkills.map(d => d?.id).filter(Boolean));
    const deadBanner = renderDeadSkillsBanner(ctx, deadSkills, filter, () => {
      filter.deadOnly = !filter.deadOnly;
      if (filter.deadOnly) filter.kind = "context_skill";
      filter.offset = 0;
      refresh();
    });
    if (deadBanner) section.append(deadBanner);
    if (Number(data.legacySpecCount) > 0) {
      section.append(el("p", {className: "gl-legacy-banner", dataset: {ctxLegacyCount: String(data.legacySpecCount)}},
        `${uiText("Навыков в прежнем формате v1")}: ${data.legacySpecCount}. `,
        uiText("При редактировании или пакетной миграции их можно перевести в формат skill-spec/v2.")));
    }

    const searchInput = el("input", {type: "search", name: "ctxQuery", value: filter.query, placeholder: uiText("Поиск по названию или условию…")});
    const statusSel = el("select", {name: "ctxStatus"});
    statusSel.append(option("", uiText("Все статусы")));
    for (const st of ["active", "paused", "revoked", "expired", "needs_review"]) statusSel.append(option(st, contextStatuses[st]));
    statusSel.value = filter.status;
    const kindSel = el("select", {name: "ctxKind"});
    kindSel.append(option("", uiText("Навыки и привязки")), option("context_skill", uiText("Только навыки")), option("context_binding", uiText("Только привязки")));
    kindSel.value = filter.kind;
    let applyFilter = () => { filter.offset = 0; refresh(); };
    const targetCtl = buildTargetFilterControls(filter, directions, projects, () => applyFilter());
    applyFilter = () => {
      filter.query = searchInput.value;
      filter.status = statusSel.value;
      filter.kind = kindSel.value;
      targetCtl.read();
      filter.offset = 0;
      refresh();
    };
    const searchBtn = button(uiText("Найти"), "button button-secondary", applyFilter);
    searchInput.addEventListener("keydown", ev => { if (ev.key === "Enter") { ev.preventDefault(); applyFilter(); } });
    statusSel.addEventListener("change", applyFilter);
    kindSel.addEventListener("change", applyFilter);

    const filtersBar = el("div", {className: "ctx-filters"},
      labelled(uiText("Поиск"), searchInput), labelled(uiText("Статус"), statusSel),
      labelled(uiText("Тип записи"), kindSel), searchBtn);
    if (filter.skillId) {
      filtersBar.append(button(`${uiText("Навык")}: ${filter.skillTitle || filter.skillId.slice(0, 8)} ×`, "pager-action", () => {
        filter.skillId = ""; filter.skillTitle = ""; filter.offset = 0; refresh();
      }));
    }

    if (filter.deadOnly) {
      filtersBar.append(button(`${uiText("Неиспользуемые (60+ дн.)")} ×`, "pager-action", () => {
        filter.deadOnly = false; filter.offset = 0; refresh();
      }));
    }

    const listWrap = el("div", {className: "ctx-list"});
    let visible = filterContextItems(data.items || [], filter.kind, targetFilter ? "" : filter.targetKind);
    if (filter.deadOnly) visible = visible.filter(item => item.isDead || deadSkillIds.has(item.id));
    if (!visible.length) {
      listWrap.append(node("p", "empty-state", uiText("Подходящих записей ситуативных навыков пока нет.")));
    } else {
      for (const item of visible) {
        listWrap.append(renderContextCard(ctx, data, item, skill => {
          filter.skillId = skill.id; filter.skillTitle = skill.title || ""; filter.kind = ""; filter.offset = 0; refresh();
        }, deadSkillIds));
      }
    }

    const pager = renderPager({
      offset: filter.offset,
      limit: filter.limit,
      total: data.total ?? visible.length,
      shown: visible.length,
      hasPrev: filter.offset > 0,
      hasNext: data.nextOffset != null,
      alwaysRender: true,
      rangeText: `${uiText("Всего записей: ")}${data.total ?? visible.length}`,
      onPrev: () => { filter.offset = Math.max(0, filter.offset - filter.limit); refresh(); },
      onNext: () => { filter.offset = data.nextOffset; refresh(); },
      nodeFn: node,
      buttonFn: button,
    });

    const mainCol = el("div", {className: "pref-library"}, filtersBar, targetCtl.row, listWrap, pager);
    const aside = el("aside", {className: "pref-sidebar"}, buildModeSwitches(ctx, data));
    section.append(el("div", {className: "pref-layout"}, mainCol, aside));
    host.replaceChildren(section);
  }

  await refresh();
}
