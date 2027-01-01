import {uiText} from "../shared/i18n.js";
import {button, counted, el, node} from "../shared/dom.js";

const REJECT_REASON_ORDER = [
  "duplicate_active",
  "single_source_noise",
  "stale",
  "ambiguous_unneeded",
  "other",
];

function rejectReasonLabel(code) {
  const labels = {
    duplicate_active: uiText("Дубли активного словаря"),
    single_source_noise: uiText("Разовый шум (1 источник)"),
    stale: uiText("Устаревшие кандидаты"),
    ambiguous_unneeded: uiText("Неоднозначные или ненужные"),
    other: uiText("Прочие причины"),
  };
  return labels[code] || code || uiText("Прочие причины");
}

function buildScopeTitles(directions = [], projects = []) {
  const map = new Map();
  for (const d of directions || []) {
    if (d?.id) map.set(`direction:${d.id}`, d.title || d.id);
  }
  for (const p of projects || []) {
    if (p?.id) map.set(`project:${p.id}`, p.title || p.id);
  }
  return map;
}

function formatScope(scope, scopeId, titleMap) {
  if (!scope || scope === "vault") return uiText("Всё хранилище");
  const prefix = scope === "direction" ? uiText("Направление") : scope === "project" ? uiText("Проект") : scope;
  const title = scopeId ? (titleMap.get(`${scope}:${scopeId}`) || scopeId) : "";
  return title ? `${prefix} · ${title}` : prefix;
}

function formatOriginScope(row, titleMap) {
  const raw = row.currentScope || row.originalScope || "";
  if (!raw) return "";
  const idx = String(raw).indexOf(":");
  if (idx > 0) return formatScope(raw.slice(0, idx), raw.slice(idx + 1), titleMap);
  return formatScope(raw, row.currentScopeId ?? row.originalScopeId ?? null, titleMap);
}

function allTriageRows(triage) {
  const groups = triage?.groups || {};
  return [
    ...(Array.isArray(groups.approve) ? groups.approve : []),
    ...(Array.isArray(groups.merge_alias) ? groups.merge_alias : []),
    ...(Array.isArray(groups.defer) ? groups.defer : []),
    ...(Array.isArray(groups.reject) ? groups.reject : []),
  ];
}

export function buildGlossaryTriageSelection(triage) {
  const selected = new Set();
  for (const row of allTriageRows(triage)) {
    if (!row?.proposedId) continue;
    const isValid = (row.rowStatus || "valid") === "valid";
    const defaultOn = row.defaultSelected !== false && !row.scopeWidened;
    if (isValid && defaultOn) selected.add(String(row.proposedId));
  }
  return selected;
}

export function collectGlossaryTriageCommit(triage, selectedSet, editsMap) {
  const rows = allTriageRows(triage);
  const selectedIds = [];
  const overrides = {};
  for (const row of rows) {
    const id = String(row?.proposedId || "");
    if (!id || (row.rowStatus || "valid") !== "valid" || !selectedSet.has(id)) continue;
    selectedIds.push(id);
    if (row.action === "approve") {
      const edit = editsMap.get(id);
      if (!edit) continue;
      const patch = {};
      const origDef = String(row.definition || "");
      const origOut = String(row.outputForm || "");
      if (edit.definition !== undefined && edit.definition !== origDef) {
        patch.definition = edit.definition.trim();
      }
      if (edit.outputForm !== undefined && edit.outputForm !== origOut) {
        patch.outputForm = edit.outputForm.trim() || null;
      }
      if (Object.keys(patch).length) overrides[id] = patch;
    }
  }
  return Object.keys(overrides).length ? {selectedIds, overrides} : {selectedIds};
}

function renderRowStatusBadges(row) {
  const box = el("div", {className: "triage-badges"});
  if (row.rowStatus === "stale_revision") {
    box.append(node("span", "ops-pill is-danger", uiText("Устаревшая ревизия")));
  } else if (row.rowStatus === "conflict") {
    box.append(node("span", "ops-pill is-danger", uiText("Конфликт")));
  }
  if (row.scopeWidened) {
    box.append(node("span", "ops-pill is-warn", uiText("Расширение области")));
  }
  return box;
}

function renderRowConflicts(row) {
  if (!Array.isArray(row.conflicts) || !row.conflicts.length) return null;
  const text = row.conflicts
    .map(c => (typeof c === "string" ? c : c?.message || c?.code || ""))
    .filter(Boolean)
    .join("; ");
  return text ? node("p", "ops-warn-text", text) : null;
}

function createRowCheckbox(row, mutable, selectedSet, onChange) {
  const id = String(row.proposedId || "");
  const isValid = (row.rowStatus || "valid") === "valid";
  const check = el("input", {
    type: "checkbox",
    checked: isValid && selectedSet.has(id),
    disabled: !mutable || !isValid,
    "aria-label": `${uiText("Выбрать операцию")} ${row.term || id}`,
    dataset: {triageSelect: id},
  });
  check.addEventListener("change", () => {
    if (check.checked) selectedSet.add(id);
    else selectedSet.delete(id);
    onChange();
  });
  return check;
}

function renderApproveGroup(rows, {mutable, titleMap, selectedSet, editsMap, onChange}) {
  const details = el("details", {className: "triage-group", open: true, dataset: {triageGroup: "approve"}});
  details.setAttribute("open", "");
  details.append(el("summary", {className: "triage-group-summary"},
    node("strong", "", `${uiText("Утвердить в активный словарь")} (${rows.length})`)));
  if (!rows.length) {
    details.append(node("p", "muted ops-meta", uiText("Нет терминов на утверждение.")));
    return details;
  }
  const tbody = el("tbody", {});
  for (const row of rows) {
    const id = String(row.proposedId || "");
    const isValid = (row.rowStatus || "valid") === "valid";
    const tr = el("tr", {className: isValid ? "" : "triage-row-stale", dataset: {triageRow: id, triageStatus: row.rowStatus || "valid"}});
    const termTd = el("td", {className: "triage-term-col"},
      node("strong", "", row.term || id),
      renderRowStatusBadges(row));
    if (Array.isArray(row.aliases) && row.aliases.length) {
      termTd.append(node("p", "muted ops-meta", `${uiText("Алиасы")}: ${row.aliases.join(", ")}`));
    }
    const scopeLabel = formatScope(row.scope, row.scopeId, titleMap);
    const prevScope = row.scopeWidened ? formatOriginScope(row, titleMap) : "";
    const scopeText = prevScope ? `${prevScope} → ${scopeLabel}` : scopeLabel;
    termTd.append(node("p", "muted ops-meta", `${uiText("Область")}: ${scopeText}`));
    const conflictsEl = renderRowConflicts(row);
    if (conflictsEl) termTd.append(conflictsEl);

    const defTd = el("td", {});
    const editState = editsMap.get(id) || {definition: String(row.definition || ""), outputForm: String(row.outputForm || "")};
    editsMap.set(id, editState);
    const defInput = el("textarea", {
      className: "triage-inline-input",
      name: "definition",
      rows: 2,
      value: editState.definition,
      disabled: !mutable || !isValid,
      "aria-label": `${uiText("Значение")}: ${row.term || id}`,
      dataset: {triageField: "definition", triageId: id},
    });
    defInput.addEventListener("input", () => { editState.definition = defInput.value; });
    const outInput = el("input", {
      type: "text",
      className: "triage-inline-input",
      name: "outputForm",
      value: editState.outputForm,
      disabled: !mutable || !isValid,
      placeholder: uiText("В отчётах (необязательно)"),
      "aria-label": `${uiText("В отчётах")}: ${row.term || id}`,
      dataset: {triageField: "outputForm", triageId: id},
    });
    outInput.addEventListener("input", () => { editState.outputForm = outInput.value; });
    defTd.append(defInput, outInput);

    const metaTd = el("td", {});
    if (Array.isArray(row.sources) && row.sources.length) {
      metaTd.append(node("p", "muted ops-meta", `${uiText("Источники")}: ${row.sources.join(", ")}`));
    }
    if (row.rationale) metaTd.append(node("p", "ops-meta", row.rationale));

    tr.append(
      el("td", {className: "triage-check-col"}, createRowCheckbox(row, mutable, selectedSet, onChange)),
      termTd, defTd, metaTd,
    );
    tbody.append(tr);
  }
  const table = el("table", {className: "triage-table"},
    el("thead", {}, el("tr", {},
      node("th", "", uiText("Выбор")),
      node("th", "", uiText("Термин и область")),
      node("th", "", uiText("Значение и написание")),
      node("th", "", uiText("Основание и заметка")))),
    tbody);
  details.append(el("div", {className: "triage-table-wrap"}, table));
  return details;
}

function renderMergeAliasGroup(rows, {mutable, selectedSet, onChange}) {
  const details = el("details", {className: "triage-group", open: true, dataset: {triageGroup: "merge_alias"}});
  details.setAttribute("open", "");
  details.append(el("summary", {className: "triage-group-summary"},
    node("strong", "", `${uiText("Добавить алиасом к активному термину")} (${rows.length})`)));
  if (!rows.length) {
    details.append(node("p", "muted ops-meta", uiText("Нет терминов для объединения алиасом.")));
    return details;
  }
  const tbody = el("tbody", {});
  for (const row of rows) {
    const id = String(row.proposedId || "");
    const isValid = (row.rowStatus || "valid") === "valid";
    const tr = el("tr", {className: isValid ? "" : "triage-row-stale", dataset: {triageRow: id, triageStatus: row.rowStatus || "valid"}});
    const pairTd = el("td", {},
      node("strong", "", `${row.term || id} → ${row.targetActiveTerm || row.targetActiveId || ""}`),
      renderRowStatusBadges(row));
    if (row.targetActiveDefinition) pairTd.append(node("p", "muted ops-meta", row.targetActiveDefinition));
    const conflictsEl = renderRowConflicts(row);
    if (conflictsEl) pairTd.append(conflictsEl);

    const aliasTd = el("td", {});
    if (Array.isArray(row.aliasesToAdd) && row.aliasesToAdd.length) {
      aliasTd.append(node("p", "ops-meta", `+ ${row.aliasesToAdd.join(", ")}`));
    }
    if (Array.isArray(row.sourcesToAdd) && row.sourcesToAdd.length) {
      aliasTd.append(node("p", "muted ops-meta", `${uiText("Источники")}: ${row.sourcesToAdd.join(", ")}`));
    }
    const noteTd = el("td", {}, row.rationale ? node("p", "ops-meta", row.rationale) : "");
    tr.append(
      el("td", {className: "triage-check-col"}, createRowCheckbox(row, mutable, selectedSet, onChange)),
      pairTd, aliasTd, noteTd,
    );
    tbody.append(tr);
  }
  const table = el("table", {className: "triage-table"},
    el("thead", {}, el("tr", {},
      node("th", "", uiText("Выбор")),
      node("th", "", uiText("Кандидат → Активный термин")),
      node("th", "", uiText("Добавляемые алиасы")),
      node("th", "", uiText("Заметка агента")))),
    tbody);
  details.append(el("div", {className: "triage-table-wrap"}, table));
  return details;
}

function renderDeferGroup(rows, {mutable, selectedSet, onChange}) {
  const details = el("details", {className: "triage-group", dataset: {triageGroup: "defer"}});
  const previewNames = rows.slice(0, 5).map(r => r.term || r.proposedId).filter(Boolean).join(", ");
  const suffix = rows.length > 5 ? `${previewNames}…` : previewNames;
  details.append(el("summary", {className: "triage-group-summary"},
    node("strong", "", `${uiText("Убрать в бэклог")} (${rows.length})`),
    suffix ? node("span", "muted ops-meta", suffix) : null));
  if (!rows.length) {
    details.append(node("p", "muted ops-meta", uiText("Нет терминов для переноса в бэклог.")));
    return details;
  }
  const ul = el("ul", {className: "ops-list"});
  for (const row of rows) {
    const id = String(row.proposedId || "");
    const isValid = (row.rowStatus || "valid") === "valid";
    const li = el("li", {className: "triage-compact-row" + (isValid ? "" : " triage-row-stale"), dataset: {triageRow: id}});
    const info = el("div", {},
      node("strong", "", row.term || id),
      Number.isInteger(row.sourceCount)
        ? node("span", "muted ops-meta", ` · ${counted(row.sourceCount, [uiText("источник"), uiText("источника"), uiText("источников")])}`)
        : null,
      renderRowStatusBadges(row),
      row.rationale ? node("p", "muted ops-meta", row.rationale) : null,
      renderRowConflicts(row));
    li.append(createRowCheckbox(row, mutable, selectedSet, onChange), info);
    ul.append(li);
  }
  details.append(ul);
  return details;
}

function renderRejectGroup(rows, {mutable, selectedSet, onChange}) {
  const details = el("details", {className: "triage-group", dataset: {triageGroup: "reject"}});
  details.append(el("summary", {className: "triage-group-summary"},
    node("strong", "", `${uiText("Отклонить / в архив")} (${rows.length})`)));
  if (!rows.length) {
    details.append(node("p", "muted ops-meta", uiText("Нет терминов к отклонению.")));
    return details;
  }
  const byReason = new Map();
  for (const row of rows) {
    const code = row.reasonCode || "other";
    if (!byReason.has(code)) byReason.set(code, []);
    byReason.get(code).push(row);
  }
  const orderedCodes = [
    ...REJECT_REASON_ORDER.filter(c => byReason.has(c)),
    ...[...byReason.keys()].filter(c => !REJECT_REASON_ORDER.includes(c)),
  ];
  for (const code of orderedCodes) {
    const list = byReason.get(code);
    const groupBox = el("div", {className: "triage-reject-group", dataset: {rejectReason: code}});
    groupBox.append(node("h4", "attention-subhead", `${rejectReasonLabel(code)} (${list.length})`));
    const ul = el("ul", {className: "ops-list"});
    for (const row of list) {
      const id = String(row.proposedId || "");
      const isValid = (row.rowStatus || "valid") === "valid";
      const li = el("li", {className: "triage-compact-row" + (isValid ? "" : " triage-row-stale"), dataset: {triageRow: id}});
      const dupNote = row.duplicateOfActiveTerm
        ? node("span", "muted ops-meta", ` · ${uiText("дубль")}: ${row.duplicateOfActiveTerm}`)
        : null;
      const info = el("div", {},
        node("strong", "", row.term || id),
        dupNote,
        renderRowStatusBadges(row),
        row.rationale ? node("p", "muted ops-meta", row.rationale) : null,
        renderRowConflicts(row));
      li.append(createRowCheckbox(row, mutable, selectedSet, onChange), info);
      ul.append(li);
    }
    groupBox.append(ul);
    details.append(groupBox);
  }
  return details;
}

export function renderGlossaryTriageSection(detail, mutable, handlers) {
  const triage = detail.glossaryTriage || {};
  const groups = triage.groups || {};
  const approveRows = Array.isArray(groups.approve) ? groups.approve : [];
  const mergeRows = Array.isArray(groups.merge_alias) ? groups.merge_alias : [];
  const deferRows = Array.isArray(groups.defer) ? groups.defer : [];
  const rejectRows = Array.isArray(groups.reject) ? groups.reject : [];
  const totalOps = Number(triage.totalOperations ?? (approveRows.length + mergeRows.length + deferRows.length + rejectRows.length));
  const staleCount = Number(triage.staleCount || 0);

  const selectedSet = buildGlossaryTriageSelection(triage);
  const editsMap = new Map();
  const titleMap = buildScopeTitles(triage.directions, triage.projects);

  const wrap = el("div", {className: "triage-wrap", dataset: {glossaryTriage: "1"}});
  const summaryParts = [
    `${uiText("Всего операций: ")}${totalOps}`,
    `${uiText("Доступно к применению: ")}${triage.validCount ?? (totalOps - staleCount)}`,
    staleCount > 0 ? `${uiText("Устаревших строк: ")}${staleCount}` : "",
  ].filter(Boolean).join(" · ");
  wrap.append(node("p", "triage-summary", summaryParts));

  const commitBtn = button("", "button button-primary", () => {
    const payload = collectGlossaryTriageCommit(triage, selectedSet, editsMap);
    handlers.onCommit(detail.draftId, detail.reviewRevision, commitBtn, payload);
  });
  commitBtn.dataset.triageCommit = "1";

  const syncCommitButton = () => {
    const k = selectedSet.size;
    commitBtn.textContent = `${uiText("Применить выбранные")} (${k} ${uiText("из")} ${totalOps})`;
    commitBtn.disabled = !(mutable && detail.generation > 0 && detail.reviewRevision && k > 0);
  };

  const shared = {mutable, titleMap, selectedSet, editsMap, onChange: syncCommitButton};
  wrap.append(
    renderApproveGroup(approveRows, shared),
    renderMergeAliasGroup(mergeRows, shared),
    renderDeferGroup(deferRows, shared),
    renderRejectGroup(rejectRows, shared),
  );

  syncCommitButton();
  if (mutable) {
    wrap.append(el("div", {className: "triage-commit-bar"},
      commitBtn,
      node("span", "muted ops-meta", uiText("Снятые строки останутся в «На уточнении» без изменений."))));
  }
  return wrap;
}
