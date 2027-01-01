import {uiText} from "../shared/i18n.js";
import {button, el, link, node, notice} from "../shared/dom.js";
import {showToast} from "../shared/toast.js";
import {
  buildTargetLabel, contextActions, contextOrigins, contextStatuses,
  describeContextError, formatContextDateTime,
} from "./context-labels.js";
import {openContextEditor} from "./context-editor.js";
import {openContextDetail} from "./context-detail.js";
import {formatEscalationReason, renderAuditBadge, renderGatePassportStrip} from "./context-gate-passport.js";

export {openContextDetail, renderAuditBadge};

function renderConditionDiffLine(item) {
  const beforeCond = String(item.beforeCondition || "").trim();
  const afterCond = String(item.afterCondition || "").trim();
  const afterWhenNot = String(item.afterWhenNot || item.whenNot || "").trim();
  if (!beforeCond && !afterCond && !afterWhenNot) return null;
  const box = el("div", {className: "ctx-prop-cond-diff"});
  if (beforeCond && afterCond && beforeCond !== afterCond) {
    box.append(node("p", "ctx-meta", `${uiText("Когда")}: ${beforeCond} → ${afterCond}`));
  } else if (afterCond || beforeCond) {
    box.append(node("p", "ctx-meta", `${uiText("Когда")}: ${afterCond || beforeCond}`));
  }
  if (afterWhenNot) {
    box.append(node("p", "muted ctx-meta", `${uiText("Не применять (when_not)")}: ${afterWhenNot}`));
  }
  return box;
}

function renderBodySpoiler(item) {
  const beforeBody = String(item.beforeBody || "");
  const afterBody = String(item.afterBody || "");
  const snippet = String(item.snippet || "");
  if (!beforeBody && !afterBody && !snippet) return null;
  const spoiler = el("details", {className: "ctx-prop-spoiler", dataset: {ctxBodySpoiler: "1"}},
    node("summary", "", uiText("Показать текст навыка")));
  if (beforeBody && afterBody && beforeBody !== afterBody) {
    spoiler.append(el("div", {className: "pref-pair ctx-diff"},
      el("div", {}, node("span", "muted", uiText("Было")), node("pre", "ctx-sim-body", beforeBody)),
      el("div", {}, node("span", "muted", uiText("Стало")), node("pre", "ctx-sim-body", afterBody))));
  } else {
    spoiler.append(node("pre", "ctx-sim-body", afterBody || beforeBody || snippet));
  }
  return spoiler;
}

export function renderContextProposalCard(ctx, item, {selectable = false, selected = false, onToggleSelect = null} = {}) {
  const id = String(item.id || item.proposalId || "");
  const card = el("article", {
    className: "ctx-card ctx-proposal-card",
    dataset: {status: item.status || "proposed", kind: "context_proposal", id},
  });
  const statusLabel = contextStatuses[item.status] || item.status;
  const actionLabel = contextActions[item.action] || item.action || uiText("Предложение");
  const reasons = Array.isArray(item.escalationReasons) ? item.escalationReasons.filter(Boolean) : [];

  // Line 1: Escalation reasons, target, title, and selection checkbox
  const line1 = el("div", {className: "ctx-prop-line1", dataset: {propLine: "1"}});
  const head = el("div", {className: "gl-card-head"});
  if (selectable && (item.status === "proposed" || item.status === "needs_review") && id) {
    const check = el("input", {
      type: "checkbox",
      className: "gl-select-check",
      checked: Boolean(selected),
      "aria-label": `${uiText("Выбрать предложение")} ${item.title || id}`,
      dataset: {ctxSelectId: id},
    });
    check.addEventListener("change", () => onToggleSelect?.(id, Boolean(check.checked)));
    head.append(check);
  }
  head.append(node("h3", "ctx-card-title", item.title || actionLabel));

  const badges = el("div", {className: "ctx-badges"},
    node("span", "ctx-badge", statusLabel),
    node("span", "ctx-badge", uiText("ситуативный навык")));
  if (item.specVersion === "skill-spec/v2") badges.append(node("span", "ctx-badge ctx-badge-v2", "v2"));
  else if (item.specVersion === "skill-spec/v1") badges.append(node("span", "ctx-badge ctx-badge-v1", uiText("v1 legacy")));
  for (const code of reasons) {
    badges.append(el("span", {
      className: "ctx-badge ctx-badge-escalate",
      dataset: {escalationReason: String(code)},
    }, formatEscalationReason(code)));
  }
  const metaParts = [
    item.target ? buildTargetLabel(item.target, ctx.targetTitles) : "",
    actionLabel,
    contextOrigins[item.origin] || item.origin,
    formatContextDateTime(item.createdAt),
  ].filter(Boolean);
  line1.append(badges, head);
  if (metaParts.length) line1.append(node("p", "muted ctx-meta", metaParts.join(" · ")));
  card.append(line1);

  // Line 2: GateReport passport strip (with graceful v1 fallback)
  const line2 = el("div", {className: "ctx-prop-line2", dataset: {propLine: "2"}},
    renderGatePassportStrip(item.gateReport, {fallbackBodyTokens: item.bodyTokens ?? null}));
  card.append(line2);

  // Line 3: Up to 2 summary bullets + compact Before/After condition diff + collapsible body spoiler
  const line3 = el("div", {className: "ctx-prop-line3", dataset: {propLine: "3"}});
  const bullets = Array.isArray(item.gateReport?.summaryBullets)
    ? item.gateReport.summaryBullets.filter(Boolean).slice(0, 2)
    : [];
  if (bullets.length) {
    const ul = el("ul", {className: "ctx-prop-bullets"});
    for (const b of bullets) ul.append(node("li", "", String(b)));
    line3.append(ul);
  } else if (item.snippet) {
    line3.append(node("p", "ctx-condition", String(item.snippet).slice(0, 200)));
  }
  const condDiff = renderConditionDiffLine(item);
  if (condDiff) line3.append(condDiff);
  const spoiler = renderBodySpoiler(item);
  if (spoiler) line3.append(spoiler);
  if (item.status === "needs_review") {
    line3.append(node("p", "pref-caution", uiText("Файл предложения изменён или повреждён. Простое принятие заблокировано; можно открыть полностью или отклонить.")));
  }
  if (line3.childElementCount) card.append(line3);

  // Line 4: Actions
  const tools = el("div", {className: "work-tools ctx-prop-line4", dataset: {propLine: "4"}});
  if (item.status === "proposed") {
    const acceptBtn = button(uiText("Принять"), "button button-primary", () => openContextEditor(ctx, "accept", {id, target: item.target}));
    acceptBtn.dataset.ctxAction = "accept";
    const editBtn = button(uiText("Уточнить и принять"), "button button-secondary", () => openContextEditor(ctx, "accept_edit", {id, target: item.target}));
    editBtn.dataset.ctxAction = "accept_edit";
    tools.append(acceptBtn, editBtn);
  }
  if (item.status === "proposed" || item.status === "needs_review") {
    const rejectBtn = button(uiText("Отклонить"), "button button-secondary", () => openContextEditor(ctx, "reject", {id, target: item.target}));
    rejectBtn.dataset.ctxAction = "reject";
    tools.append(rejectBtn);
  }
  const detailBtn = button(uiText("Открыть полностью"), "text-link", () => openContextDetail(ctx, item));
  detailBtn.dataset.ctxAction = "detail";
  tools.append(detailBtn);
  card.append(tools);
  return card;
}

export function renderMigrationDraftBanners(container, pendingDrafts) {
  if (!Array.isArray(pendingDrafts) || !pendingDrafts.length) return;
  for (const draft of pendingDrafts) {
    if (!draft?.draftId) continue;
    const href = "#drafts?draftId=" + encodeURIComponent(draft.draftId);
    const label = draft.summary
      ? `${uiText("Готов черновик миграции навыков")}: ${draft.summary} →`
      : `${uiText("Готов черновик миграции навыков")} →`;
    container.append(el("div", {className: "gl-triage-banner", dataset: {ctxMigrationBanner: draft.draftId}},
      node("span", "", label),
      link(uiText("Открыть в Черновиках"), href, "text-link")));
  }
}

export function renderContextOpResultBanner(result, action = "") {
  if (!result || !result.opId) return null;
  const count = result.forgottenCount ?? result.appliedCount ?? null;
  const text = action === "bulk_forget_proposals"
    ? (count != null ? `${uiText("Забыто предложений навыков: ")}${count}` : uiText("Выбранные предложения забыты."))
    : uiText("Изменения сохранены.");
  const opHref = "#ops?opId=" + encodeURIComponent(result.opId);
  return el("div", {className: "gl-op-banner", role: "status", dataset: {ctxOpId: result.opId}},
    node("span", "", `${text} (${result.opId})`),
    link(uiText("Отменить в журнале операций"), opHref, "text-link"));
}

function renderContextBulkBar({items = [], selectedIds = new Set(), onToggleAll, onBulkForget}) {
  const selectable = items
    .filter(item => item && (item.status === "proposed" || item.status === "needs_review") && (item.id || item.proposalId))
    .map(item => String(item.id || item.proposalId));
  if (!selectable.length) return null;
  const selectedItems = items.filter(item => {
    const id = String(item?.id || item?.proposalId || "");
    return id && selectedIds.has(id);
  });
  const bar = el("div", {className: "gl-bulk-bar", dataset: {ctxBulkBar: "1"}});
  const allChecked = selectable.every(id => selectedIds.has(id));
  const check = el("input", {
    type: "checkbox",
    name: "ctxSelectAll",
    checked: allChecked,
    dataset: {ctxSelectAll: "1"},
  });
  check.addEventListener("change", () => onToggleAll?.(Boolean(check.checked), selectable));
  bar.append(el("label", {className: "gl-bulk-select-all"}, check, node("span", "", uiText("Выбрать все"))));
  if (selectedItems.length > 0) {
    const forgetBtn = button(
      `${uiText("Забыть выбранные")} (${selectedItems.length})`,
      "button button-secondary pref-forget",
      () => onBulkForget?.(selectedItems),
    );
    forgetBtn.dataset.ctxBulkAction = "bulk_forget_proposals";
    bar.append(el("div", {className: "work-tools"}, forgetBtn));
  }
  return bar;
}

export function notifyContextBulkApplied(action, result) {
  if (action === "bulk_forget_proposals" && result?.opId) {
    showToast(uiText("Выбранные предложения забыты."), {kind: "ok"});
  }
}

export function renderContextInboxSection(panel, ctxCtx, ctxData, ctxErr, {
  selectedIds = null, onSelectionChange = null, lastAction = "", lastResult = null, onRetry = null,
} = {}) {
  const ctxItems = ctxCtx.items || [];
  const openCount = Number.isInteger(ctxData?.openCount) ? ctxData.openCount : ctxItems.length;
  const limit = Number(ctxData?.proposalLimit || ctxData?.maxOpenProposals || ctxData?.limit || 20);
  const nearFull = limit > 0 && openCount / limit >= 0.8;
  const sub = el("section", {className: "pref-subpanel", dataset: {proposalSection: "context"}});
  const queueBadge = el("span", {
    className: nearFull ? "pref-count pref-count-warn" : "pref-count",
    dataset: {ctxQueueBadge: "1", ...(nearFull ? {queueWarn: "1"} : {})},
  }, `${openCount} / ${limit}`);
  const head = el("div", {className: "pref-bar"},
    el("h3", {className: "pref-subhead"}, uiText("Ситуативные навыки (правила поведения)"), " ", queueBadge),
    el("div", {className: "work-tools"},
      link(uiText("Ситуативные навыки"), "#personalization?section=context", "text-link")));
  sub.append(head);

  renderMigrationDraftBanners(sub, ctxData?.pendingMigrationDrafts);
  const opBanner = renderContextOpResultBanner(lastResult, lastAction);
  if (opBanner) sub.append(opBanner);

  if (ctxData && !ctxErr && !ctxData.enabled && ctxItems.length) {
    sub.append(node("p", "pref-caution", uiText("Ситуативные навыки на паузе. После принятия они не применятся, пока режим не включён.")));
  }
  if (ctxErr) {
    sub.append(el("div", {className: "gl-inbox-err"},
      notice(describeContextError(ctxErr)),
      button(uiText("Повторить"), "button button-secondary", () => onRetry?.())));
  } else if (!ctxItems.length) {
    sub.append(node("p", "empty-state", uiText("Открытых предложений ситуативных навыков сейчас нет.")));
  } else {
    const selectable = Boolean(selectedIds && onSelectionChange);
    if (selectable) {
      const bulkBar = renderContextBulkBar({
        items: ctxItems,
        selectedIds,
        onToggleAll: (checked, ids) => {
          const next = new Set(selectedIds);
          for (const id of ids) {
            if (checked) next.add(id);
            else next.delete(id);
          }
          onSelectionChange(next);
        },
        onBulkForget: chosen => openContextEditor(ctxCtx, "bulk_forget_proposals", {
          ids: chosen.map(c => String(c.id || c.proposalId || "")).filter(Boolean),
          items: chosen,
        }),
      });
      if (bulkBar) sub.append(bulkBar);
    }
    for (const item of ctxItems) {
      const id = String(item.id || item.proposalId || "");
      sub.append(renderContextProposalCard(ctxCtx, item, {
        selectable,
        selected: selectable && selectedIds.has(id),
        onToggleSelect: (selId, checked) => {
          const next = new Set(selectedIds);
          if (checked) next.add(selId);
          else next.delete(selId);
          onSelectionChange(next);
        },
      }));
    }
  }
  panel.append(sub);
}
