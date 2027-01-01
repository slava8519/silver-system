import {uiText} from "../shared/i18n.js";
import {button, el, node} from "../shared/dom.js";
import {renderGatePassportStrip} from "../personalization/context-gate-passport.js";

const ACTION_ORDER = [
  "migrate_skill",
  "split_skill",
  "migrate_proposal",
  "disable_redundant",
];

function actionGroupLabel(action) {
  const labels = {
    migrate_skill: uiText("Перевод навыка в skill-spec/v2"),
    split_skill: uiText("Разделение навыка на v2-модули"),
    migrate_proposal: uiText("Миграция предложений"),
    disable_redundant: uiText("Отключение избыточных навыков"),
  };
  return labels[action] || action || uiText("Миграция");
}

function actionBadgeLabel(action) {
  const labels = {
    migrate_skill: uiText("Миграция v2"),
    split_skill: uiText("Разбиение v2"),
    migrate_proposal: uiText("Предложение"),
    disable_redundant: uiText("Отключение"),
  };
  return labels[action] || action;
}

function isItemStale(item) {
  return Boolean(item?.stale || item?.rowStatus === "stale_revision");
}

function itemOpKey(item) {
  return String(item?.opKey || item?.id || "");
}

export function buildSkillMigrationSelection(migration) {
  const selected = new Set();
  for (const item of Array.isArray(migration?.items) ? migration.items : []) {
    const key = itemOpKey(item);
    if (!key || isItemStale(item) || item.defaultSelected === false) continue;
    selected.add(key);
  }
  return selected;
}

export function collectSkillMigrationCommit(migration, selectedSet) {
  const selectedIds = [];
  for (const item of Array.isArray(migration?.items) ? migration.items : []) {
    const key = itemOpKey(item);
    if (!key || isItemStale(item) || !selectedSet.has(key)) continue;
    selectedIds.push(key);
  }
  return {selectedIds};
}

function renderSummaryBar(migration, items) {
  const summary = migration?.summary && typeof migration.summary === "object" ? migration.summary : {};
  const totalOps = Number(summary.totalOps ?? items.length);
  const beforeTok = Number(summary.totalBeforeTokens ?? 0);
  const afterTok = Number(summary.totalAfterTokens ?? 0);
  const savedPct = Number.isFinite(Number(summary.tokenSavedPct))
    ? Math.round(Number(summary.tokenSavedPct))
    : (beforeTok > 0 ? Math.round(((beforeTok - afterTok) / beforeTok) * 100) : 0);
  const zeroNetLift = Number(summary.zeroNetLiftCount ?? 0);
  const conflicts = Number(summary.conflictCount ?? 0);
  const staleCount = items.filter(item => isItemStale(item)).length;

  const bar = el("div", {className: "mig-summary-bar", dataset: {skillMigrationSummary: "1"}});
  bar.append(node("span", "triage-summary", `${uiText("Всего операций: ")}${totalOps}`));
  if (beforeTok > 0 || afterTok > 0) {
    const pctText = savedPct >= 0 ? `−${savedPct}%` : `+${Math.abs(savedPct)}%`;
    bar.append(el("span", {
      className: savedPct >= 0 ? "ops-pill is-ok" : "ops-pill is-warn",
      dataset: {migTokenSavings: String(savedPct)},
    }, `${uiText("Экономия токенов")}: ${beforeTok} → ${afterTok} (${pctText})`));
  }
  if (zeroNetLift > 0) {
    bar.append(el("span", {
      className: "ops-pill is-warn",
      dataset: {migZeroNetLift: String(zeroNetLift)},
    }, `${uiText("Без прироста (Net Lift ≤ 0%)")}: ${zeroNetLift}`));
  }
  if (conflicts > 0) {
    bar.append(el("span", {
      className: "ops-pill is-danger",
      dataset: {migConflicts: String(conflicts)},
    }, `${uiText("Конфликтов")}: ${conflicts}`));
  }
  if (staleCount > 0) {
    bar.append(el("span", {className: "ops-pill is-danger"}, `${uiText("Устаревших строк: ")}${staleCount}`));
  }
  return bar;
}

function renderTokenDelta(item) {
  const before = Number(item.beforeTokens);
  const after = Number(item.afterTokens);
  if (!Number.isFinite(before) && !Number.isFinite(after)) return null;
  const bVal = Number.isFinite(before) ? Math.trunc(before) : 0;
  const aVal = Number.isFinite(after) ? Math.trunc(after) : 0;
  const pct = bVal > 0 ? Math.round(((bVal - aVal) / bVal) * 100) : null;
  const pctLabel = pct != null ? ` (${pct >= 0 ? `−${pct}%` : `+${Math.abs(pct)}%`})` : "";
  return node("p", "mig-token-delta", `${uiText("Токены")}: ${bVal} → ${aVal}${pctLabel}`);
}

function renderBodyDiffSpoiler(item, key) {
  const hasReplacements = Array.isArray(item.replacements) && item.replacements.length > 0;
  const hasBodies = Boolean(item.beforeBody || item.afterBody || hasReplacements);
  if (!hasBodies) return null;
  const spoiler = el("details", {className: "ctx-prop-spoiler", dataset: {migDiff: key}},
    node("summary", "", uiText("Сравнение Было / Стало")));
  if (hasReplacements) {
    if (item.beforeBody) {
      spoiler.append(node("span", "muted", uiText("Было")), node("pre", "ctx-sim-body", item.beforeBody));
    }
    const list = el("div", {className: "mig-replacements"});
    for (const rep of item.replacements) {
      if (!rep || typeof rep !== "object") continue;
      const card = el("div", {className: "mig-replacement-card"},
        node("strong", "", rep.title || uiText("Новый модуль v2")));
      if (rep.when) card.append(node("p", "muted ops-meta", `${uiText("Когда")}: ${rep.when}`));
      if (rep.whenNot) card.append(node("p", "muted ops-meta", `${uiText("Не применять (when_not)")}: ${rep.whenNot}`));
      if (rep.gateReport) card.append(renderGatePassportStrip(rep.gateReport, {fallbackBodyTokens: rep.bodyTokens ?? null}));
      if (rep.body) card.append(node("pre", "ctx-sim-body", rep.body));
      list.append(card);
    }
    spoiler.append(list);
    return spoiler;
  }
  spoiler.append(el("div", {className: "pref-pair ctx-diff"},
    el("div", {}, node("span", "muted", uiText("Было")), node("pre", "ctx-sim-body", item.beforeBody || "—")),
    el("div", {}, node("span", "muted", uiText("Стало")), node("pre", "ctx-sim-body", item.afterBody || "—"))));
  return spoiler;
}

function renderMigrationRow(item, {mutable, selectedSet, onChange}) {
  const key = itemOpKey(item);
  const isStale = isItemStale(item);
  const tr = el("tr", {
    className: isStale ? "triage-row-stale" : "",
    dataset: {migRow: key, migAction: String(item.action || ""), migStale: isStale ? "1" : "0"},
  });

  const check = el("input", {
    type: "checkbox",
    checked: !isStale && selectedSet.has(key),
    disabled: !mutable || isStale,
    "aria-label": `${uiText("Выбрать операцию")} ${item.title || key}`,
    dataset: {migSelect: key},
  });
  check.addEventListener("change", () => {
    if (check.checked) selectedSet.add(key);
    else selectedSet.delete(key);
    onChange();
  });

  const titleTd = el("td", {className: "triage-term-col"},
    node("strong", "", item.title || key));
  const badges = el("div", {className: "triage-badges"},
    node("span", "ops-pill is-info", actionBadgeLabel(item.action)));
  if (isStale) {
    badges.append(el("span", {className: "ops-pill is-danger", dataset: {migStaleBadge: "1"}}, uiText("Устаревшая ревизия")));
  }
  titleTd.append(badges);
  if (item.targetLabel) titleTd.append(node("p", "muted ops-meta", item.targetLabel));
  if (item.when) titleTd.append(node("p", "ops-meta", `${uiText("Когда")}: ${item.when}`));
  if (item.whenNot) titleTd.append(node("p", "muted ops-meta", `${uiText("Не применять (when_not)")}: ${item.whenNot}`));
  for (const w of Array.isArray(item.warnings) ? item.warnings : []) {
    const msg = typeof w === "string" ? w : w?.message || w?.title || "";
    if (msg) titleTd.append(node("p", "ops-warn-text", msg));
  }

  const gateTd = el("td", {});
  const tokEl = renderTokenDelta(item);
  if (tokEl) gateTd.append(tokEl);
  gateTd.append(renderGatePassportStrip(item.gateReport, {fallbackBodyTokens: item.afterTokens ?? null}));

  const detailTd = el("td", {});
  if (item.rationale) detailTd.append(node("p", "ops-meta", item.rationale));
  const diffSpoiler = renderBodyDiffSpoiler(item, key);
  if (diffSpoiler) detailTd.append(diffSpoiler);

  tr.append(el("td", {className: "triage-check-col"}, check), titleTd, gateTd, detailTd);
  return tr;
}

function renderActionGroup(action, rows, shared) {
  const details = el("details", {className: "triage-group", open: true, dataset: {migGroup: action}});
  details.setAttribute("open", "");
  details.append(el("summary", {className: "triage-group-summary"},
    node("strong", "", `${actionGroupLabel(action)} (${rows.length})`)));
  const tbody = el("tbody", {}, ...rows.map(row => renderMigrationRow(row, shared)));
  const table = el("table", {className: "triage-table"},
    el("thead", {}, el("tr", {},
      node("th", "", uiText("Выбор")),
      node("th", "", uiText("Навык и область")),
      node("th", "", uiText("Токены и паспорт гейта")),
      node("th", "", uiText("Изменения и обоснование")))),
    tbody);
  details.append(el("div", {className: "triage-table-wrap"}, table));
  return details;
}

export function renderSkillMigrationSection(detail, mutable, handlers) {
  const migration = detail.skillMigration || {};
  const items = Array.isArray(migration.items) ? migration.items : [];
  const totalOps = Number(migration.summary?.totalOps ?? items.length);
  const selectedSet = buildSkillMigrationSelection(migration);

  const wrap = el("div", {className: "triage-wrap", dataset: {skillMigration: "1"}});
  wrap.append(renderSummaryBar(migration, items));

  const commitBtn = button("", "button button-primary", () => {
    const payload = collectSkillMigrationCommit(migration, selectedSet);
    handlers.onCommit(detail.draftId, detail.reviewRevision, commitBtn, payload);
  });
  commitBtn.dataset.migCommit = "1";

  const syncCommitButton = () => {
    const k = selectedSet.size;
    commitBtn.textContent = `${uiText("Применить выбранные")} (${k} ${uiText("из")} ${totalOps})`;
    commitBtn.disabled = !(mutable && detail.generation > 0 && detail.reviewRevision && k > 0);
  };

  if (!items.length) {
    wrap.append(node("p", "empty-state", uiText("Операций миграции навыков пока нет.")));
  } else {
    const byAction = new Map();
    for (const item of items) {
      const act = String(item?.action || "migrate_skill");
      if (!byAction.has(act)) byAction.set(act, []);
      byAction.get(act).push(item);
    }
    const orderedActions = [
      ...ACTION_ORDER.filter(act => byAction.has(act)),
      ...[...byAction.keys()].filter(act => !ACTION_ORDER.includes(act)),
    ];
    const shared = {mutable, selectedSet, onChange: syncCommitButton};
    for (const act of orderedActions) {
      wrap.append(renderActionGroup(act, byAction.get(act), shared));
    }
  }

  syncCommitButton();
  if (mutable) {
    wrap.append(el("div", {className: "triage-commit-bar"},
      commitBtn,
      node("span", "muted ops-meta", uiText("Снятые строки останутся без изменений. Вся миграция откатывается через ops undo."))));
  }
  return wrap;
}
