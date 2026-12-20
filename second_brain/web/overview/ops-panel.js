import {uiLocale, uiText} from "../shared/i18n.js";
import {button, counted, labelled, link, node, notice, pageHead, section} from "../shared/dom.js";
import {detachOps, fetchOpDetail, fetchOps, gcOps, randomRequestId, recoverOps, undoOperation} from "../shared/api.js";
import {renderPager} from "../shared/pager.js";
import {showToast} from "../shared/toast.js";

const PAGE_SIZE = 20;
const DIFF_CHUNK = 16384;

export function opStatusInfo(status) {
  if (status === "COMMITTED") return {label: uiText("Подтверждена"), tone: "is-ok"};
  if (status === "PREPARED") return {label: uiText("Подготовлена"), tone: "is-warn"};
  if (status === "INCOMPLETE") return {label: uiText("Не завершена"), tone: "is-danger"};
  if (status === "ABORTED") return {label: uiText("Прервана"), tone: "is-info"};
  return {label: status || uiText("Неизвестно"), tone: "is-info"};
}

export function opCommandLabel(op) {
  if (op?.command === "close_with_cascade") return uiText("Каскадное закрытие");
  if (op?.command === "ops.undo") return uiText("Отмена операции");
  return op?.summary?.label || op?.command || uiText("Операция");
}

export function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return n + " " + uiText("Б");
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " " + uiText("КиБ");
  return (n / (1024 * 1024)).toFixed(2) + " " + uiText("МиБ");
}

function formatStamp(iso) {
  if (!iso) return "";
  const parsed = Date.parse(iso);
  return Number.isNaN(parsed) ? String(iso) : new Date(parsed).toLocaleString(uiLocale);
}

function renderBanner(tone, title, text) {
  const box = node("div", "ops-banner " + tone);
  box.setAttribute("role", tone === "is-danger" || tone === "is-warn" ? "alert" : "status");
  box.append(node("strong", "ops-banner-title", title));
  if (text) box.append(node("p", "ops-banner-text", text));
  return box;
}

function renderIncompleteItem(op, previewRevision, onKeepCurrent) {
  const card = node("div", "ops-incident-card");
  const head = node("div", "ops-row-head");
  head.append(
    node("strong", "", opCommandLabel(op)),
    node("span", "ops-pill is-danger", uiText("Не завершена"))
  );
  card.append(head);
  card.append(node("p", "muted ops-meta", [op.opId, op.targetKind, op.targetId, formatStamp(op.createdAt)].filter(Boolean).join(" · ")));

  const form = node("form", "ops-incident-form");
  const incidentInput = node("input");
  incidentInput.type = "text";
  incidentInput.name = "incidentId";
  incidentInput.value = op.opId || "";
  incidentInput.required = true;
  const revCode = node("code", "record-path", uiText("Ревизия сверки: ") + (previewRevision || "—"));
  const submit = button(uiText("Оставить текущее состояние"), "button button-secondary", null);
  submit.type = "submit";
  submit.disabled = !previewRevision;
  form.append(labelled(uiText("ID инцидента"), incidentInput), revCode, submit);
  form.addEventListener("submit", event => {
    event.preventDefault();
    onKeepCurrent(op.opId, incidentInput.value.trim(), previewRevision, submit);
  });
  card.append(form);
  return card;
}

function renderRecoverySection(recovery, state, handlers) {
  const panel = section(uiText("Состояние журнала и восстановление"), "work-panel ops-recovery");
  if (recovery.dbError) {
    panel.append(renderBanner("is-danger", uiText("Локальный журнал операций недоступен или повреждён"), recovery.dbError));
  }
  if (recovery.bindingMismatch) {
    panel.append(renderBanner("is-warn", uiText("Привязка журнала не совпадает с каталогом хранилища"),
      uiText("Если хранилище восстановлено из резервной копии в ту же папку, отсоедините прежний локальный журнал.")));
  }
  if (recovery.pendingJournal) {
    panel.append(renderBanner("is-warn", uiText("Обнаружен незавершённый журнал файловой транзакции"),
      uiText("Запустите безопасное восстановление, чтобы завершить или откатить прерванную запись.")));
  }
  const summary = [
    uiText("Требуется восстановление: ") + (recovery.needsRecovery ? uiText("да") : uiText("нет")),
    uiText("Намерений PREPARED: ") + (recovery.prepared?.length || 0),
    uiText("Незавершённых INCOMPLETE: ") + (recovery.unresolvedIncompleteCount || 0),
    uiText("Чужих меток: ") + (recovery.foreignReceipts?.length || 0)
  ].join(" · ");
  panel.append(node("p", "ops-summary-line", summary));

  const tools = node("div", "work-tools ops-tools");
  const recoverBtn = button(uiText("Проверить и восстановить"), "button button-secondary", () => handlers.onRecover(recoverBtn));
  tools.append(recoverBtn);
  if (recovery.bindingMismatch) {
    const detachPreviewBtn = button(uiText("Проверить отсоединение"), "button button-secondary", () => handlers.onDetach(false, detachPreviewBtn));
    const detachApplyBtn = button(uiText("Отсоединить старый журнал"), "button button-primary", () => handlers.onDetach(true, detachApplyBtn));
    tools.append(detachPreviewBtn, detachApplyBtn);
  }
  const gcBtn = button(uiText("Оценить очистку"), "button button-secondary", () => handlers.onGcPreview(gcBtn));
  tools.append(gcBtn);
  panel.append(tools);

  if (state.detachInfo) {
    const d = state.detachInfo;
    const msg = d.detached
      ? uiText("Прежний журнал перенесён в архив: ") + d.archivedPath
      : d.exists
        ? uiText("Найдено операций: ") + d.operationCount + uiText(". Архивный путь: ") + d.archivedPath
        : uiText("Локальная база журнала ещё не создана.");
    panel.append(renderBanner(d.detached ? "is-ok" : "is-info", uiText("Отсоединение журнала"), msg));
  }

  if (state.gcPlan) {
    const gc = state.gcPlan;
    const gcBox = node("div", "ops-gc-box");
    const gcText = [
      uiText("Всего операций: ") + gc.totalOperations,
      uiText("Защищено: ") + gc.protectedCount,
      uiText("К очистке: ") + gc.pruneCount,
      uiText("Освободится: ") + formatBytes(gc.freedLogicalBytes)
    ].join(" · ");
    gcBox.append(node("p", "ops-summary-line", gcText));
    if (gc.budgetExceeded) {
      gcBox.append(node("p", "ops-warn-text", uiText("Защищённый набор превышает целевой лимит хранения.")));
    }
    if (gc.pruneCount > 0 && gc.previewRevision) {
      const applyGc = button(uiText("Очистить старые версии"), "button button-primary", () => handlers.onGcApply(gc.previewRevision, applyGc));
      gcBox.append(applyGc);
    }
    panel.append(gcBox);
  }

  const unresolved = (recovery.incomplete || []).filter(op => !op.resolution);
  if (unresolved.length) {
    panel.append(node("h3", "attention-subhead", uiText("Незавершённые инциденты (INCOMPLETE)")));
    for (const op of unresolved) {
      panel.append(renderIncompleteItem(op, recovery.previewRevision, handlers.onKeepCurrent));
    }
  }
  return panel;
}

function renderOperationDetail(detail, undoPreview, handlers) {
  const op = detail.operation;
  const panel = section(uiText("Детали операции"), "work-panel ops-detail");
  const info = opStatusInfo(op.status);
  const head = node("div", "ops-row-head");
  head.append(node("strong", "", opCommandLabel(op) + " · #" + op.seq), node("span", "ops-pill " + info.tone, info.label));
  const closeBtn = button(uiText("Скрыть детали"), "text-link", handlers.onClose);
  head.append(closeBtn);
  panel.append(head);

  const meta = [
    "ID: " + op.opId,
    op.targetKind + ": " + op.targetId,
    op.interface,
    op.createdAt ? uiText("Создана: ") + formatStamp(op.createdAt) : "",
    op.committedAt ? uiText("Подтверждена: ") + formatStamp(op.committedAt) : "",
    op.undoesOpId ? uiText("Отменяет: ") + op.undoesOpId : ""
  ].filter(Boolean).join(" · ");
  panel.append(node("p", "muted ops-meta", meta));

  if (Array.isArray(op.entries) && op.entries.length) {
    panel.append(node("h3", "attention-subhead", uiText("Затронутые файлы")));
    const list = node("ul", "ops-entries");
    for (const entry of op.entries) {
      const li = node("li", "");
      li.append(node("span", "ops-action-tag", entry.action), " ", node("code", "", entry.relPath));
      if (entry.pairedPath) li.append(node("span", "muted", " ↔ " + entry.pairedPath));
      list.append(li);
    }
    panel.append(list);
  }

  if (detail.diff) {
    panel.append(node("h3", "attention-subhead", uiText("Сравнение изменений")));
    if (detail.diff.suppressed) {
      panel.append(node("p", "muted", detail.diff.reason || uiText("Содержимое скрыто.")));
    } else if (detail.diff.text) {
      panel.append(node("pre", "ops-diff", detail.diff.text));
      if (detail.diff.truncated) {
        const more = button(uiText("Показать ещё (16 КиБ)"), "button button-secondary", () => handlers.onMoreDiff(detail.diff.nextOffset, more));
        panel.append(more);
      }
    } else {
      panel.append(node("p", "muted", uiText("Текстовых отличий нет.")));
    }
  }

  panel.append(node("h3", "attention-subhead", uiText("Отмена операции")));
  if (undoPreview?.canUndo) {
    const revLine = node("p", "ops-meta", uiText("Ревизия отмены: ") + undoPreview.previewRevision + " · "
      + counted(undoPreview.entryCount || 0, [uiText("файл"), uiText("файла"), uiText("файлов")]));
    const undoBtn = button(uiText("Отменить операцию"), "button button-primary", () => handlers.onUndoApply(op.opId, undoPreview.previewRevision, undoBtn));
    panel.append(revLine, undoBtn);
  } else {
    const conflicts = undoPreview?.conflicts || detail.conflicts || [];
    if (conflicts.length) {
      const ul = node("ul", "ops-conflicts");
      for (const c of conflicts) {
        const li = node("li", "");
        li.append(node("strong", "", c.code || "conflict"), ": ", c.message || "");
        if (c.relPath) li.append(" ", node("code", "", c.relPath));
        ul.append(li);
      }
      panel.append(ul);
    } else {
      panel.append(node("p", "muted", uiText("Отмена для этой операции недоступна.")));
    }
  }
  return panel;
}

function renderOpsList(listing, offset, selectedId, pageURL) {
  const listPanel = section(uiText("История операций"), "work-panel ops-history");
  const items = listing.items || [];
  if (!items.length) {
    listPanel.append(node("p", "empty-state", uiText("Записей в журнале операций пока нет.")));
    return listPanel;
  }
  const list = node("ul", "ops-list");
  for (const op of items) {
    const row = node("li", "ops-item" + (op.opId === selectedId ? " is-selected" : ""));
    const info = opStatusInfo(op.status);
    const top = node("div", "ops-row-head");
    top.append(
      node("strong", "", "#" + op.seq + " · " + opCommandLabel(op)),
      node("span", "ops-pill " + info.tone, info.label)
    );
    const sub = [
      op.targetKind + ": " + op.targetId,
      formatStamp(op.committedAt || op.createdAt),
      op.summary?.entryCount != null ? counted(op.summary.entryCount, [uiText("файл"), uiText("файла"), uiText("файлов")]) : ""
    ].filter(Boolean).join(" · ");
    row.append(top, node("p", "muted ops-meta", sub), link(uiText("Подробнее"), pageURL(offset, op.opId), "text-link"));
    list.append(row);
  }
  listPanel.append(list);
  const pager = renderPager({
    offset,
    limit: PAGE_SIZE,
    total: listing.total || items.length,
    shown: items.length,
    firstHref: offset ? pageURL(0) : "",
    firstLabel: uiText("К началу"),
    hasPrev: offset > PAGE_SIZE,
    prevHref: pageURL(Math.max(0, offset - PAGE_SIZE)),
    hasNext: Boolean(listing.truncated),
    nextHref: pageURL(offset + items.length),
    rangeText: (offset + 1) + "–" + (offset + items.length) + uiText(" из ") + (listing.total || items.length),
    navClass: "pager",
    buttonClass: "text-link",
    rangeClass: "pager-range",
    ariaLabel: uiText("Страницы журнала операций"),
    nodeFn: node,
    linkFn: link
  });
  if (pager) listPanel.append(pager);
  return listPanel;
}

export async function showOpsPanel(view, params, {api, go, pin}) {
  const offset = Math.max(0, Number.parseInt(params.get("offset") || "0", 10) || 0);
  const selectedId = params.get("opId") || "";
  const state = {banner: null, gcPlan: null, detachInfo: null, diffOffset: 0};

  const refreshBtn = button(uiText("Обновить"), "button button-secondary", () => load());
  const head = pageHead(uiText("Хранилище"), uiText("Журнал операций"), refreshBtn,
    link(uiText("Проверка хранилища"), "#check", "button button-secondary"),
    link(uiText("К обзору"), "#overview", "text-link"));
  const bannerHost = node("div", "ops-banner-host");
  const contentHost = node("div", "ops-content");
  view.replaceChildren(head, bannerHost, contentHost);

  function pageURL(nextOffset, nextOpId = selectedId) {
    const q = new URLSearchParams();
    if (nextOffset) q.set("offset", String(nextOffset));
    if (nextOpId) q.set("opId", nextOpId);
    return q.size ? "#ops?" + q : "#ops";
  }

  async function runAction(btn, fn) {
    if (btn) btn.disabled = true;
    try {
      await fn();
    } catch (error) {
      state.banner = renderBanner("is-danger", uiText("Не удалось выполнить действие"), error.message);
      bannerHost.replaceChildren(state.banner);
      if (btn) btn.disabled = false;
    }
  }

  async function load() {
    refreshBtn.disabled = true;
    contentHost.replaceChildren(node("p", "loading-state", uiText("Загружаем журнал операций…")));
    let listing, recovery;
    try {
      [listing, recovery] = await Promise.all([
        fetchOps({limit: PAGE_SIZE, offset, personal: true}, api),
        recoverOps({apply: false}, api)
      ]);
    } catch (error) {
      contentHost.replaceChildren(notice(error.message), button(uiText("Повторить"), "button button-secondary", load));
      refreshBtn.disabled = false;
      return;
    }
    refreshBtn.disabled = false;
    bannerHost.replaceChildren(...(state.banner ? [state.banner] : []));

    const nodes = [
      renderRecoverySection(recovery, state, {
        onRecover: btn => runAction(btn, async () => {
          const res = await recoverOps({apply: true}, api);
          state.banner = renderBanner(res.conflictError ? "is-warn" : "is-ok",
            res.conflictError || uiText("Проверка и восстановление выполнены."),
            uiText("Выполнено действий: ") + (res.actionsTaken?.length || 0));
          await load();
        }),
        onKeepCurrent: (opId, incidentId, previewRevision, btn) => runAction(btn, async () => {
          await recoverOps({resolution: "keep_current", incidentId, previewRevision, opId}, api);
          state.banner = renderBanner("is-ok", uiText("Инцидент отмечен как решённый (keep_current)."), opId);
          showToast(uiText("Состояние инцидента сохранено."), {kind: "ok"});
          await load();
        }),
        onDetach: (apply, btn) => runAction(btn, async () => {
          state.detachInfo = await detachOps({apply}, api);
          await load();
        }),
        onGcPreview: btn => runAction(btn, async () => {
          state.gcPlan = await gcOps({}, api);
          await load();
        }),
        onGcApply: (applyRevision, btn) => runAction(btn, async () => {
          const res = await gcOps({applyRevision}, api);
          state.gcPlan = res;
          state.banner = renderBanner("is-ok", uiText("Очистка журнала выполнена."),
            uiText("Удалено операций: ") + (res.prunedCount ?? res.pruneCount ?? 0));
          await load();
        })
      })
    ];

    if (selectedId) {
      try {
        const [detail, undoPreview] = await Promise.all([
          fetchOpDetail({opId: selectedId, diff: true, limit: DIFF_CHUNK, offset: state.diffOffset, personal: true}, api),
          undoOperation({opId: selectedId}, api).catch(() => null)
        ]);
        nodes.push(renderOperationDetail(detail, undoPreview, {
          onClose: () => go(pageURL(offset, "")),
          onMoreDiff: (nextOff, btn) => runAction(btn, async () => {
            state.diffOffset = nextOff;
            await load();
          }),
          onUndoApply: (opId, applyRevision, btn) => runAction(btn, async () => {
            const res = await undoOperation({opId, applyRevision, requestId: randomRequestId("undo")}, api);
            if (res.appliedPendingHistory || res.status === "applied_pending_history") {
              state.banner = renderBanner("is-warn", uiText("Отмена применена, журнал ожидает фиксации"),
                (res.warning || "") + " (" + res.opId + ")");
            } else {
              state.banner = renderBanner("is-ok", uiText("Операция отменена."), uiText("Новая запись: ") + res.opId);
              showToast(uiText("Операция отменена."), {kind: "ok"});
            }
            await load();
          })
        }));
      } catch (error) {
        nodes.push(notice(error.message));
      }
    }

    nodes.push(renderOpsList(listing, offset, selectedId, pageURL));
    contentHost.replaceChildren(...nodes);
    pin?.(pageURL(offset, selectedId));
  }

  await load();
}
