import {uiText} from "../shared/i18n.js";
import {button, el, link, node, notice} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {glossaryApply, glossaryPreview} from "../shared/api.js";
import {showToast} from "../shared/toast.js";
import {
  buildGlossaryPayload, buildScopeTitleMap, defaultGlossarySettings, describeGlossaryError,
  formatScopeLabel, glossaryActions, glossaryConsequenceText, glossaryEditorTitle,
  glossaryQuickFilterChips, isQueueOnlyProposal,
} from "./glossary-labels.js";
import {createPreviewTransaction} from "./preview-transaction.js";

export function renderCollisionBadge(item, onRejectDuplicate = null) {
  const col = item?.activeCollision;
  if (!col || typeof col !== "object") return null;
  const targetTerm = String(col.term || col.id || "");
  const activeHref = `#personalization?section=glossary&status=active&query=${encodeURIComponent(targetTerm)}`;
  const box = el("div", {className: "gl-collision-badge", dataset: {glCollision: "1"}});
  box.append(
    node("span", "gl-badge gl-badge-warn", `${uiText("Уже есть в активном словаре")}: ${targetTerm}`),
    link(uiText("Открыть активный"), activeHref, "text-link"),
  );
  if (onRejectDuplicate) {
    const rejectBtn = button(uiText("Отклонить дубль"), "pager-action gl-reject-dup-btn", () => onRejectDuplicate(rejectBtn));
    rejectBtn.dataset.glRejectDup = String(item.id || item.proposalId || "");
    box.append(rejectBtn);
  }
  return box;
}

export function renderStaleBadge(item, settings = null) {
  if (!item?.stale) return null;
  const cfg = defaultGlossarySettings(settings);
  const label = cfg.autoArchiveExpired
    ? uiText("Будет заархивировано по TTL")
    : `${uiText("Устарело")} (>${cfg.proposedTtlDays} ${uiText("дн.")})`;
  return el("span", {className: "gl-badge gl-badge-warn gl-stale-badge", dataset: {glStale: "1"}}, label);
}

export function renderQuickFilterBar({activeChip = "all", ttlDays = 45, counts = null, onChip}) {
  const bar = el("div", {
    className: "gl-filter-chips",
    role: "group",
    "aria-label": uiText("Быстрые фильтры словаря"),
  });
  const countMap = counts ? {
    all: counts.inbox ?? counts.all,
    single: counts.backlog,
    collisions: counts.collisions,
    stale: counts.stale,
    legacy: counts.legacyMigration,
  } : {};
  for (const chip of glossaryQuickFilterChips(ttlDays)) {
    const btn = button(chip.label, "gl-filter-chip", () => onChip?.(chip.key));
    btn.dataset.glChip = chip.key;
    btn.setAttribute("aria-pressed", String(activeChip === chip.key));
    const countVal = countMap[chip.key];
    if (Number.isInteger(countVal)) btn.append(node("span", "pref-count", countVal));
    bar.append(btn);
  }
  return bar;
}

export function renderOpResultBanner(result, action = "") {
  if (!result) return null;
  if (result.opId) {
    const count = result.archivedCount ?? result.deferredCount ?? result.appliedCount ?? null;
    let text = uiText("Изменения сохранены.");
    if (action === "bulk_archive" || action === "archive_stale") {
      text = count != null ? `${uiText("В архив перенесено терминов: ")}${count}` : uiText("Термины перенесены в архив.");
    } else if (action === "bulk_defer") {
      text = count != null ? `${uiText("Убрано в бэклог терминов: ")}${count}` : uiText("Термины убраны в бэклог.");
    }
    const opHref = "#ops?opId=" + encodeURIComponent(result.opId);
    return el("div", {className: "gl-op-banner", role: "status", dataset: {glOpId: result.opId}},
      node("span", "", `${text} (${result.opId})`),
      link(uiText("Отменить в журнале операций"), opHref, "text-link"));
  }
  const msg = action === "forget" ? uiText("Термин удалён из словаря.") : uiText("Изменения сохранены.");
  return el("p", {role: "status", className: "pref-saved"}, msg);
}

export function selectableProposalIds(items = []) {
  return items
    .filter(item => item && item.status === "proposed" && !isQueueOnlyProposal(item) && item.id)
    .map(item => String(item.id));
}

export function renderBulkActionBar({
  items = [], selectedIds = new Set(), staleCount = 0,
  onToggleAll = null, onBulkArchive = null, onBulkDefer = null, onArchiveStale = null,
}) {
  const selectable = selectableProposalIds(items);
  const selectedItems = items.filter(item => item?.id && selectedIds.has(String(item.id)));
  const selectedCount = selectedItems.length;
  const showStaleBtn = staleCount > 0 && typeof onArchiveStale === "function";
  if (!selectable.length && !showStaleBtn) return null;

  const bar = el("div", {className: "gl-bulk-bar", dataset: {glBulkBar: "1"}});
  if (selectable.length && onToggleAll) {
    const allChecked = selectable.every(id => selectedIds.has(id));
    const check = el("input", {
      type: "checkbox", name: "glSelectAll", checked: allChecked, dataset: {glSelectAll: "1"},
    });
    check.addEventListener("change", () => onToggleAll(Boolean(check.checked), selectable));
    bar.append(el("label", {className: "gl-bulk-select-all"}, check, node("span", "", uiText("Выбрать все отфильтрованные"))));
  }
  const tools = el("div", {className: "work-tools"});
  if (selectedCount > 0) {
    if (onBulkArchive) {
      const archBtn = button(`${uiText("Отклонить / в архив")} (${selectedCount})`, "button button-secondary", () => onBulkArchive(selectedItems));
      archBtn.dataset.glBulkAction = "bulk_archive";
      tools.append(archBtn);
    }
    if (onBulkDefer) {
      const deferBtn = button(`${uiText("Убрать в бэклог")} (${selectedCount})`, "button button-secondary", () => onBulkDefer(selectedItems));
      deferBtn.dataset.glBulkAction = "bulk_defer";
      tools.append(deferBtn);
    }
  }
  if (showStaleBtn) {
    const staleBtn = button(`${uiText("Архивировать устаревшие сейчас")} (${staleCount})`, "button button-secondary", () => onArchiveStale());
    staleBtn.dataset.glBulkAction = "archive_stale";
    tools.append(staleBtn);
  }
  if (tools.childElementCount) bar.append(tools);
  return bar;
}

export async function quickRejectDuplicate(ctx, item, triggerBtn = null) {
  if (!item) return null;
  if (triggerBtn) triggerBtn.disabled = true;
  try {
    const queueOnly = isQueueOnlyProposal(item);
    const payload = queueOnly
      ? {action: "archive", id: item.proposalId || item.id || ""}
      : {action: "bulk_archive", ids: [String(item.id || "")], reason: "owner_archived"};
    const prev = await glossaryPreview({payload, revision: ctx.revision || ""}, ctx.api, ctx.binding);
    const nextRev = prev?.revision || ctx.revision || "";
    const result = await glossaryApply({payload, revision: nextRev, token: prev?.token}, ctx.api, ctx.binding);
    if (result?.revision) ctx.revision = result.revision;
    showToast(uiText("Дубль отклонён и перенесён в архив."), {kind: "ok"});
    await ctx.refresh?.(queueOnly ? "archive" : "bulk_archive", result);
    return result;
  } catch (error) {
    showToast(describeGlossaryError(error), {kind: "error"});
    if (triggerBtn && triggerBtn.isConnected) triggerBtn.disabled = false;
    return null;
  }
}

function renderBulkPreview(previewBox, mode, res, fallbackItems, ctx) {
  previewBox.replaceChildren();
  const list = Array.isArray(res?.items) && res.items.length ? res.items : fallbackItems;
  const count = Number.isInteger(res?.count) ? res.count : list.length;
  const titleMap = buildScopeTitleMap(ctx.directions, ctx.projects);
  const box = el("div", {className: "pref-example"});
  box.append(node("strong", "", `${uiText("Затронуто терминов")}: ${count}`));
  if (list.length) {
    const ul = el("ul", {className: "gl-bulk-preview-list"});
    for (const entry of list.slice(0, 50)) {
      const scopeTxt = formatScopeLabel(entry, titleMap);
      ul.append(el("li", {}, node("strong", "", entry.term || entry.id || ""), node("span", "muted", ` · ${scopeTxt}`)));
    }
    if (list.length > 50) {
      ul.append(node("li", "muted", `${uiText("И ещё терминов: ")}${list.length - 50}`));
    }
    box.append(ul);
  } else if (count === 0) {
    box.append(node("p", "muted", uiText("Подходящих терминов для операции нет.")));
  }
  previewBox.append(box);
}

export function openGlossaryBulkModal(ctx, mode, items = []) {
  if (editorDialogOpen()) return null;
  const ids = items.map(item => String(item?.id || "")).filter(Boolean);
  const form = node("form", "pref-form");
  const info = glossaryConsequenceText(mode, {ids});
  if (info) form.append(node("p", mode === "bulk_defer" ? "muted" : "pref-caution", info));

  const st = {revision: ctx.revision || "", count: ids.length};
  const previewBox = el("div", {className: "pref-preview", role: "status"});
  const applyBtn = button(glossaryActions[mode] || uiText("Применить"), "button button-primary");
  const cancelBtn = button(uiText("Отменить"), "button button-secondary", () => session.requestClose());
  applyBtn.dataset.glApply = mode;

  let tx = null;
  const syncButtons = () => {
    const busy = Boolean(tx?.isBusy());
    applyBtn.disabled = busy || !tx?.canApply() || st.count === 0;
    cancelBtn.disabled = Boolean(tx?.state.applying);
  };

  form.append(previewBox, el("div", {className: "work-tools"}, cancelBtn, applyBtn));
  form.addEventListener("submit", ev => ev.preventDefault());
  const session = openEditorDialog({
    title: glossaryEditorTitle(mode),
    context: ctx.vault || "",
    content: form,
    size: "compact",
    trigger: ctx.trigger,
    isDirty: () => false,
    isBusy: () => Boolean(tx?.isBusy()),
  });

  tx = createPreviewTransaction({
    host: form,
    previewBox,
    getRevision: () => st.revision,
    setRevision: rev => { st.revision = rev; },
    buildPayload: () => buildGlossaryPayload(mode, {ids, reason: "owner_archived"}),
    requestPreview: ({payload, revision}) => glossaryPreview({payload, revision}, ctx.api, ctx.binding),
    requestApply: ({payload, revision, token}) => glossaryApply({payload, revision, token}, ctx.api, ctx.binding),
    renderPreview: res => {
      st.count = Number.isInteger(res?.count)
        ? res.count
        : (Array.isArray(res?.items) ? res.items.length : (mode === "archive_stale" ? 1 : ids.length));
      renderBulkPreview(previewBox, mode, res, items, ctx);
    },
    describeError: describeGlossaryError,
    conflictCodes: new Set(["stale_revision", "conflict"]),
    onStateChange: syncButtons,
    onApplied: async result => {
      if (result?.revision) ctx.revision = result.revision;
      showToast(uiText("Массовая операция выполнена."), {kind: "ok"});
      await ctx.refresh?.(mode, result);
      session.close();
    },
    onRefreshConflict: async () => {
      await ctx.refresh?.();
      st.revision = ctx.revision || "";
      tx.runPreview();
    },
  });

  syncButtons();
  applyBtn.addEventListener("click", ev => tx.runApply(ev));
  tx.runPreview();
  return session;
}
