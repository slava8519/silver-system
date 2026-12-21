import {uiText} from "../shared/i18n.js";
import {button, el, labelled, link, node, notice, option} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {obsidianOpenUrl} from "../shared/obsidian.js";
import {
  buildTargetLabel,
  contextActions,
  contextCoverages,
  contextMatches,
  contextOrigins,
  contextPurposes,
  contextStatuses,
  describeContextError,
  formatContextDateTime,
  formatOperationsLabel,
  targetKey,
} from "./context-labels.js";
import {openContextEditor} from "./context-editor.js";
import {openContextSimulation} from "./context-simulate.js";

export function buildTargetTitlesMap(directions = [], projects = []) {
  const map = new Map();
  for (const d of directions) map.set(targetKey({kind: "direction", id: d.id}), d.title || d.id);
  for (const p of projects) map.set(targetKey({kind: "project", id: p.id}), p.title || p.id);
  return map;
}

export function filterContextItems(items = [], kindFilter = "") {
  if (!kindFilter) return items;
  return items.filter(item => item.kind === kindFilter);
}

function buildModeSwitches(ctx, state) {
  const panel = el("section", {className: "pref-modes ctx-modes", "aria-label": uiText("Режим ситуативных навыков")},
    node("h3", "work-heading", uiText("Режим ситуативных навыков")));
  const rows = [
    ["enabled", uiText("Использовать ситуативные навыки"),
      uiText("Автономный режим, не зависит от общих настроек ответов. Пауза останавливает и приём предложений.")],
    ["proposals", uiText("Предложения из чата"),
      uiText("Просьбы запомнить методику попадут во Входящие для вашего подтверждения.")],
  ];
  for (const [key, title, desc] of rows) {
    const next = !state[key];
    const nextSettings = {enabled: state.enabled, proposals: state.proposals, [key]: next};
    const toggle = button("", "pref-switch", () => openContextEditor(ctx, "configure", nextSettings));
    toggle.dataset.ctxMode = key;
    toggle.setAttribute("role", "switch");
    toggle.setAttribute("aria-label", title);
    toggle.setAttribute("aria-checked", String(Boolean(state[key])));
    toggle.disabled = key !== "enabled" && !state.enabled;
    const statusText = toggle.disabled && state[key] ? uiText("На паузе") : state[key] ? uiText("Вкл") : uiText("Выкл");
    const help = node("p", "", desc);
    help.id = "ctx-mode-" + key;
    toggle.setAttribute("aria-describedby", help.id);
    toggle.append(node("span", "", statusText), el("i", {"aria-hidden": "true"}));
    panel.append(el("div", {className: "pref-mode"},
      el("div", {className: "pref-line"}, node("strong", "", title), toggle), help));
  }
  return panel;
}

export function openContextDetail(ctx, item) {
  if (editorDialogOpen()) return null;
  const content = el("div", {className: "pref-grid ctx-detail"});
  const statusEl = el("div", {className: "ctx-detail-body"}, node("p", "muted", uiText("Загружаем карточку…")));
  content.append(statusEl);
  const closeBtn = button(uiText("Закрыть"), "button button-secondary", () => session.requestClose());
  const session = openEditorDialog({
    title: item.title || item.skillTitle || item.id,
    context: item.kind === "context_skill" ? uiText("Ситуативный навык") : uiText("Привязка навыка"),
    content,
    size: "full",
    trigger: ctx.trigger,
  });

  async function loadVersion(version = null) {
    statusEl.replaceChildren(node("p", "muted", uiText("Загружаем карточку…")));
    try {
      const payload = version != null ? {id: item.id, version} : {id: item.id};
      const detail = await ctx.request("detail", payload);
      if (!content.isConnected) return;
      renderDetailBody(detail, version);
    } catch (error) {
      if (content.isConnected) statusEl.replaceChildren(notice(describeContextError(error)));
    }
  }

  function renderDetailBody(detail, requestedVersion) {
    statusEl.replaceChildren();
    const meta = el("div", {className: "ctx-badges"},
      node("span", "ctx-badge", contextStatuses[detail.status] || detail.status),
      node("span", "muted", `v${detail.version}`),
      node("span", "muted", contextOrigins[detail.origin] || detail.origin));
    if (detail.cardPath && (ctx.root || ctx.vault)) {
      const href = ctx.root
        ? obsidianOpenUrl({root: ctx.root, path: detail.cardPath})
        : obsidianOpenUrl({vault: ctx.vault, file: detail.cardPath});
      meta.append(link(uiText("Открыть в Obsidian ↗"), href, "text-link obsidian-open-link"));
    }
    statusEl.append(meta, node("code", "pref-version", `${detail.id} · ${detail.revision}`));

    if (Array.isArray(detail.versions) && detail.versions.length > 0) {
      const verSel = el("select", {name: "detailVersion"});
      for (const v of [...detail.versions].sort((a, b) => b.version - a.version)) {
        const suffix = v.unavailable ? ` (${uiText("недоступна")})` : v.version === detail.version ? ` (${uiText("текущая")})` : "";
        const opt = option(String(v.version), `v${v.version}${suffix}`);
        if (v.unavailable) opt.disabled = true;
        verSel.append(opt);
      }
      verSel.value = String(requestedVersion ?? detail.version);
      verSel.addEventListener("change", () => loadVersion(Number(verSel.value)));
      statusEl.append(labelled(uiText("Версия снимка"), verSel));
    }

    if (detail.body != null) {
      statusEl.append(node("h3", "", uiText("Текст методики")), node("pre", "ctx-sim-body", detail.body));
    } else if (detail.fields?.target) {
      const f = detail.fields;
      statusEl.append(el("div", {className: "pref-example"},
        node("p", "", `${uiText("Область")}: ${buildTargetLabel(f.target, ctx.targetTitles)}`),
        node("p", "", `${uiText("Охват")}: ${contextCoverages[f.coverage] || f.coverage}`),
        node("p", "", `${uiText("Действие")}: ${formatOperationsLabel(f.operations)}`),
        node("p", "", `${uiText("Когда")}: ${f.match === "always" ? contextMatches.always : (f.condition || "")}`)));
    }

    if (detail.approvedText && detail.currentText && detail.approvedText !== detail.currentText) {
      statusEl.append(el("div", {className: "pref-pair ctx-diff"},
        el("div", {}, node("span", "muted", uiText("Одобрено")), node("pre", "ctx-sim-body", detail.approvedText)),
        el("div", {}, node("span", "muted", uiText("В файле")), node("pre", "ctx-sim-body", detail.currentText))));
    }

    const actions = el("div", {className: "work-tools"});
    const shownVer = Number(requestedVersion ?? detail.version);
    if (detail.status === "needs_review") {
      for (const recMode of detail.brokenScope ? ["confirm_scope", "accept_edit", "return_approved"] : ["accept_edit", "return_approved"]) {
        if (recMode === "confirm_scope" && detail.kind !== "context_binding") continue;
        actions.append(button(contextActions[recMode], "button button-secondary", () => {
          session.close();
          openContextEditor(ctx, "reconcile", {id: detail.id, reconcileMode: recMode});
        }));
      }
    } else if (detail.status === "revoked" || (requestedVersion != null && requestedVersion !== detail.version)) {
      actions.append(button(uiText("Восстановить эту версию"), "button button-primary", () => {
        session.close();
        openContextEditor(ctx, "restore", {
          id: detail.id, version: shownVer, kind: detail.kind, validUntil: detail.fields?.validUntil,
        });
      }));
    }
    actions.append(closeBtn);
    statusEl.append(actions);

    if (Array.isArray(detail.events) && detail.events.length) {
      const evBox = el("details", {className: "pref-details"}, node("summary", "", uiText("История изменений · ") + detail.events.length));
      for (const ev of [...detail.events].reverse()) {
        const label = contextActions[ev.action] || ev.action;
        const ver = ev.version ? ` · v${ev.version}` : "";
        evBox.append(node("p", "muted", `${formatContextDateTime(ev.at)} · ${label}${ver}`));
      }
      statusEl.append(evBox);
    }
  }

  loadVersion();
  return session;
}

function renderContextCard(ctx, state, item, onFilterSkill) {
  const isSkill = item.kind === "context_skill";
  const card = el("article", {className: "ctx-card", dataset: {status: item.status, kind: item.kind, id: item.id}});
  const statusLabel = !state.enabled && item.status === "active"
    ? uiText("На паузе")
    : (contextStatuses[item.status] || item.status);
  const titleText = isSkill
    ? (item.title || item.id)
    : `${item.skillTitle || item.skillId || item.id}${item.skillVersion != null ? ` · v${item.skillVersion}` : ""}`;
  const badges = el("div", {className: "ctx-badges"},
    node("span", "ctx-badge", statusLabel),
    node("span", "muted", isSkill ? uiText("Навык") : uiText("Привязка")),
    node("span", "muted", `v${item.version}`),
    node("span", "muted", contextOrigins[item.origin] || item.origin));
  card.append(badges, node("h4", "ctx-card-title", titleText));

  if (isSkill) {
    card.append(node("p", "muted ctx-meta", `${uiText("Привязок: ")}${item.bindingCount ?? 0}`));
  } else {
    const scopeText = buildTargetLabel(item.target, ctx.targetTitles);
    const metaParts = [
      scopeText,
      contextCoverages[item.coverage] || item.coverage,
      formatOperationsLabel(item.operations),
      contextPurposes[item.purpose] || item.purpose,
    ];
    if (item.group) metaParts.push(`${uiText("Группа правил")}: ${item.group}`);
    if (item.validUntil) metaParts.push(uiText("До ") + formatContextDateTime(item.validUntil));
    card.append(node("p", "muted ctx-meta", metaParts.filter(Boolean).join(" · ")));
    if (item.match === "when") card.append(node("p", "ctx-condition", item.condition || ""));
    else card.append(node("p", "muted", contextMatches.always));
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

export async function mountContextPanel(host, {
  request, vault = "", root = "", directions = [], projects = [], onChanged = null,
}) {
  const filter = {query: "", status: "", kind: "", skillId: "", skillTitle: "", offset: 0, limit: 20};
  const targetTitles = buildTargetTitlesMap(directions, projects);
  let seq = 0;

  async function refresh(action = "", result = null) {
    if (!host.isConnected) return;
    const ticket = ++seq;
    host.replaceChildren(node("p", "muted", uiText("Загружаем ситуативные навыки…")));
    try {
      const payload = {offset: filter.offset, limit: filter.limit};
      if (filter.query.trim()) payload.query = filter.query.trim();
      if (filter.status) payload.status = filter.status;
      if (filter.skillId) payload.skillId = filter.skillId;
      const data = await request("view", payload);
      if (ticket !== seq || !host.isConnected) return;

      const skills = (data.items || []).filter(i => i.kind === "context_skill");
      const ctx = {
        request, refresh, vault, root, directions, projects, targetTitles,
        revision: data.revision, items: data.items || [], skills,
      };
      renderPanel(ctx, data, result);
      if (action && onChanged) onChanged(action, result);
    } catch (error) {
      if (ticket !== seq || !host.isConnected) return;
      host.replaceChildren(notice(describeContextError(error)), button(uiText("Повторить"), "button button-secondary", () => refresh()));
    }
  }

  function renderPanel(ctx, data, result) {
    const section = el("section", {className: "ctx-panel", "aria-label": uiText("Ситуативные навыки")});
    const toolbar = el("div", {className: "work-tools ctx-toolbar"},
      button(uiText("Создать навык"), "button button-primary", () => openContextEditor(ctx, "save_skill")),
      button(uiText("Привязать к карточке"), "button button-secondary", () => openContextEditor(ctx, "save_binding")),
      button(uiText("Почему так?"), "button button-secondary", () => openContextSimulation(ctx, {kind: "vault"})));

    const headerRow = el("div", {className: "pref-bar"},
      node("h2", "work-heading", uiText("Ситуативные навыки")), toolbar);
    section.append(headerRow);
    if (result) section.append(el("p", {role: "status", className: "pref-saved"}, uiText("Изменения сохранены.")));
    if (!data.enabled) {
      section.append(node("p", "pref-caution", uiText("Ситуативные навыки на паузе. Включите режим справа, чтобы они применялись в чатах.")));
    }
    if (Array.isArray(data.issues) && data.issues.length) {
      section.append(el("p", {className: "pref-caution"},
        uiText("Есть записи ситуативных навыков, требующие сверки. "),
        link(uiText("Проверить хранилище"), "#check", "text-link")));
    }

    const searchInput = el("input", {type: "search", name: "ctxQuery", value: filter.query, placeholder: uiText("Поиск по названию или условию…")});
    const statusSel = el("select", {name: "ctxStatus"});
    statusSel.append(option("", uiText("Все статусы")));
    for (const st of ["active", "paused", "revoked", "expired", "needs_review"]) statusSel.append(option(st, contextStatuses[st]));
    statusSel.value = filter.status;
    const kindSel = el("select", {name: "ctxKind"});
    kindSel.append(option("", uiText("Навыки и привязки")), option("context_skill", uiText("Только навыки")), option("context_binding", uiText("Только привязки")));
    kindSel.value = filter.kind;
    const applyFilter = () => {
      filter.query = searchInput.value;
      filter.status = statusSel.value;
      filter.kind = kindSel.value;
      filter.offset = 0;
      refresh();
    };
    const searchBtn = button(uiText("Найти"), "button button-secondary", applyFilter);
    searchInput.addEventListener("keydown", ev => { if (ev.key === "Enter") { ev.preventDefault(); applyFilter(); } });
    statusSel.addEventListener("change", applyFilter);
    kindSel.addEventListener("change", () => { filter.kind = kindSel.value; renderPanel(ctx, data, null); });

    const filtersBar = el("div", {className: "ctx-filters"},
      labelled(uiText("Поиск"), searchInput),
      labelled(uiText("Статус"), statusSel),
      labelled(uiText("Тип записи"), kindSel),
      searchBtn);
    if (filter.skillId) {
      filtersBar.append(button(`${uiText("Навык")}: ${filter.skillTitle || filter.skillId.slice(0, 8)} ×`, "pager-action", () => {
        filter.skillId = "";
        filter.skillTitle = "";
        filter.offset = 0;
        refresh();
      }));
    }

    const listWrap = el("div", {className: "ctx-list"});
    const visible = filterContextItems(data.items || [], filter.kind);
    if (!visible.length) {
      listWrap.append(node("p", "empty-state", uiText("Подходящих записей ситуативных навыков пока нет.")));
    } else {
      for (const item of visible) {
        listWrap.append(renderContextCard(ctx, data, item, skill => {
          filter.skillId = skill.id;
          filter.skillTitle = skill.title || "";
          filter.kind = "";
          filter.offset = 0;
          refresh();
        }));
      }
    }

    const pager = el("div", {className: "pager"});
    pager.append(node("span", "pager-range", `${uiText("Всего записей: ")}${data.total ?? visible.length}`));
    if (filter.offset > 0) {
      pager.append(button(uiText("Назад"), "pager-action", () => {
        filter.offset = Math.max(0, filter.offset - filter.limit);
        refresh();
      }));
    }
    if (data.nextOffset != null) {
      pager.append(button(uiText("Дальше"), "pager-action", () => {
        filter.offset = data.nextOffset;
        refresh();
      }));
    }

    const mainCol = el("div", {className: "pref-library"}, filtersBar, listWrap, pager);
    const aside = el("aside", {className: "pref-sidebar"}, buildModeSwitches(ctx, data));
    section.append(el("div", {className: "pref-layout"}, mainCol, aside));
    host.replaceChildren(section);
  }

  await refresh();
}
