import {uiLocale, uiText} from "../shared/i18n.js";
import {button, counted, labelled, link, node, notice, pageHead, section} from "../shared/dom.js";
import {commitDraft, discardDraft, fetchDraftDiff, fetchDrafts, randomRequestId, resolveDraftItem, validateDraft} from "../shared/api.js";
import {renderPager} from "../shared/pager.js";
import {showToast} from "../shared/toast.js";

const PAGE_SIZE = 20;
const DIFF_CHUNK = 16384;

export function draftStatusInfo(status) {
  if (status === "open") return {label: uiText("Открыт"), tone: "is-info"};
  if (status === "validated") return {label: uiText("Проверен"), tone: "is-ok"};
  if (status === "conflicted") return {label: uiText("Конфликт"), tone: "is-danger"};
  if (status === "committing") return {label: uiText("Применяется"), tone: "is-warn"};
  if (status === "committed") return {label: uiText("Применён"), tone: "is-ok"};
  if (status === "discarded") return {label: uiText("Отклонён"), tone: "is-info"};
  return {label: status || uiText("Неизвестно"), tone: "is-info"};
}

export function draftKindLabel(draft) {
  if (draft?.kind === "weekly_review") return uiText("Недельный обзор");
  if (draft?.kind === "inbox_batch") return uiText("Пакет Входящих");
  return draft?.kind || uiText("Черновик");
}

export function draftInboxBadges(draft, scope) {
  const kind = draft?.kind || scope?.kind;
  if (kind !== "inbox_batch" || draft?.redacted || !scope || typeof scope !== "object") return [];
  const badges = [];
  if (Array.isArray(scope.windows) && scope.windows.length) {
    badges.push(counted(scope.windows.length, [uiText("окно"), uiText("окна"), uiText("окон")]));
  }
  if (typeof scope.archiveCopy === "boolean") {
    badges.push(scope.archiveCopy ? uiText("Архив: Archive/Inbox") : uiText("Архив: только оригинал"));
  }
  return badges;
}

export function draftGanttHref(scope) {
  if (!scope || typeof scope !== "object" || !scope.planId) return "";
  const q = new URLSearchParams({tab: "report"});
  if (scope.end) q.set("asOf", String(scope.end));
  if (scope.start) q.set("start", String(scope.start));
  return "#plan/" + encodeURIComponent(String(scope.planId)) + "?" + q;
}

function formatStamp(iso) {
  if (!iso) return "";
  const parsed = Date.parse(iso);
  return Number.isNaN(parsed) ? String(iso) : new Date(parsed).toLocaleString(uiLocale);
}

function renderBanner(tone, title, text, action = null) {
  const box = node("div", "ops-banner " + tone);
  box.setAttribute("role", tone === "is-danger" || tone === "is-warn" ? "alert" : "status");
  box.append(node("strong", "ops-banner-title", title));
  if (text) box.append(node("p", "ops-banner-text", text));
  if (action) box.append(action);
  return box;
}

function renderEntriesSection(panel, detail, entriesOffset, handlers) {
  const entries = Array.isArray(detail.entries) ? detail.entries : [];
  if (!entries.length && !entriesOffset) return;
  panel.append(node("h3", "attention-subhead", uiText("Затронутые файлы")));
  const list = node("ul", "ops-entries");
  for (const entry of entries) {
    const li = node("li", "");
    li.append(node("span", "ops-action-tag", entry.action || "update"), " ", node("code", "", entry.relPath || ""));
    if (entry.recordKind) li.append(node("span", "muted", " · " + entry.recordKind));
    if (entry.redacted) li.append(node("span", "muted", " (" + uiText("Личное") + ")"));
    list.append(li);
  }
  panel.append(list);
  const pager = renderPager({
    offset: entriesOffset,
    limit: detail.limit || PAGE_SIZE,
    total: detail.total || entries.length,
    shown: entries.length,
    hasPrev: entriesOffset > 0,
    onPrev: () => handlers.onEntriesPage(Math.max(0, entriesOffset - (detail.limit || PAGE_SIZE))),
    hasNext: Boolean(detail.truncated),
    onNext: () => handlers.onEntriesPage(detail.nextOffset ?? (entriesOffset + entries.length)),
    ariaLabel: uiText("Страницы файлов черновика"),
    nodeFn: node,
    buttonFn: button
  });
  if (pager) panel.append(pager);
}

function renderConflictsAndWarnings(panel, detail) {
  const conflicts = detail.externalConflicts?.length ? detail.externalConflicts : (detail.conflicts || []);
  if (conflicts.length) {
    panel.append(node("h3", "attention-subhead", uiText("Конфликты и расхождения")));
    const ul = node("ul", "ops-conflicts");
    for (const c of conflicts) {
      const li = node("li", "");
      li.append(node("strong", "", c.code || "conflict"), ": ", c.message || "");
      if (c.relPath) li.append(" ", node("code", "", c.relPath));
      ul.append(li);
    }
    panel.append(ul);
  }
  const warnings = Array.isArray(detail.warnings) ? detail.warnings : [];
  if (warnings.length) {
    panel.append(node("h3", "attention-subhead", uiText("Предупреждения")));
    const ul = node("ul", "draft-warnings");
    for (const w of warnings) {
      ul.append(node("li", "ops-meta", w.title || w.message || String(w)));
    }
    panel.append(ul);
  }
  return conflicts;
}

function renderReviewItemsSection(panel, detail, mutable, handlers) {
  const items = Array.isArray(detail.reviewItems) ? detail.reviewItems : [];
  if (!items.length) return;
  panel.append(node("h3", "attention-subhead", uiText("Пункты проверки")));
  const ul = node("ul", "ops-list");
  for (const item of items) {
    const li = node("li", "draft-review-item");
    const info = node("div", "");
    info.append(
      node("strong", "", item.title || item.itemId || ""),
      node("p", "muted ops-meta", [item.itemKind, item.status].filter(Boolean).join(" · "))
    );
    li.append(info);
    if (mutable && item.status === "open") {
      const btns = node("div", "draft-review-actions");
      const resolveBtn = button(uiText("Отметить решённым"), "button button-secondary", () =>
        handlers.onResolveItem(item.itemId, "resolved", resolveBtn));
      const dismissBtn = button(uiText("Отклонить пункт"), "button button-secondary", () =>
        handlers.onResolveItem(item.itemId, "dismissed", dismissBtn));
      btns.append(resolveBtn, dismissBtn);
      li.append(btns);
    }
    ul.append(li);
  }
  panel.append(ul);
}

function renderDraftDetail(detail, summary, state, handlers) {
  const panel = section(uiText("Детали черновика"), "work-panel ops-detail");
  const info = draftStatusInfo(detail.status);
  const head = node("div", "ops-row-head");
  head.append(
    node("strong", "", draftKindLabel(summary || detail) + " · " + detail.draftId),
    node("span", "ops-pill " + info.tone, info.label),
    button(uiText("Скрыть детали"), "text-link", handlers.onClose)
  );
  panel.append(head);

  const modeLabel = detail.approvalMode === "owner_review" ? uiText("Проверка владельцем") : uiText("Интерактивный режим");
  const meta = [
    uiText("Поколение: ") + (detail.generation ?? 0),
    modeLabel,
    summary?.intent && !detail.redacted ? summary.intent : "",
    summary?.targetKey && !detail.redacted ? summary.targetKey : "",
    summary?.updatedAt ? formatStamp(summary.updatedAt) : ""
  ].filter(Boolean).join(" · ");
  panel.append(node("p", "muted ops-meta", meta));
  if (detail.reviewRevision) {
    panel.append(node("code", "record-path", uiText("Ревизия просмотра: ") + detail.reviewRevision));
  }
  if (detail.ownerReviewRequired) {
    panel.append(node("p", "ops-meta", uiText("Применение требует подтверждения владельца в веб-панели.")));
  }

  const scope = detail.scope || summary?.scope || null;
  const inboxBadges = draftInboxBadges(summary || detail, scope);
  if (inboxBadges.length) {
    const badgeRow = node("div", "draft-item-links");
    for (const label of inboxBadges) {
      badgeRow.append(node("span", "ops-pill is-info", label));
    }
    panel.append(badgeRow);
  }
  const ganttHref = draftGanttHref(scope);
  if (ganttHref) {
    const ganttRow = node("div", "draft-gantt-link");
    ganttRow.append(link(uiText("Открыть отчёт плана в Ганте"), ganttHref, "text-link"));
    if (scope?.start && scope?.end) {
      ganttRow.append(node("span", "muted ops-meta", scope.start + " – " + scope.end));
    }
    panel.append(ganttRow);
  }

  renderEntriesSection(panel, detail, state.entriesOffset, handlers);

  if (detail.diff) {
    panel.append(node("h3", "attention-subhead", uiText("Сравнение изменений")));
    if (detail.diff.suppressed) {
      panel.append(node("p", "muted", detail.diff.reason || uiText("Содержимое скрыто.")));
    } else if (state.diffText) {
      panel.append(node("pre", "ops-diff", state.diffText));
      if (detail.diff.truncated) {
        const more = button(uiText("Показать ещё (16 КиБ)"), "button button-secondary", () =>
          handlers.onMoreDiff(detail.diff.nextOffset, more));
        panel.append(more);
      }
    } else {
      panel.append(node("p", "muted", uiText("Текстовых отличий нет.")));
    }
  }

  const conflicts = renderConflictsAndWarnings(panel, detail);
  const mutable = !["committed", "discarded", "committing"].includes(detail.status);
  renderReviewItemsSection(panel, detail, mutable, handlers);

  const actions = node("div", "draft-actions");
  if (mutable) {
    const validateBtn = button(uiText("Проверить черновик"), "button button-secondary", () =>
      handlers.onValidate(detail.draftId, detail.generation, validateBtn));
    validateBtn.disabled = !(detail.generation > 0);
    const commitBtn = button(uiText("Одобрить и применить"), "button button-primary", () =>
      handlers.onCommit(detail.draftId, detail.reviewRevision, commitBtn));
    commitBtn.disabled = !(detail.status === "validated" && detail.generation > 0 && detail.reviewRevision && !conflicts.length);
    actions.append(validateBtn, commitBtn);

    const discardForm = node("form", "draft-discard-form");
    const reasonInput = node("input");
    reasonInput.type = "text";
    reasonInput.name = "reason";
    reasonInput.placeholder = uiText("Причина отклонения (необязательно)");
    const discardBtn = button(uiText("Отклонить черновик"), "button button-secondary", null);
    discardBtn.type = "submit";
    discardBtn.disabled = !detail.reviewRevision;
    discardForm.append(labelled(uiText("Причина отклонения"), reasonInput), discardBtn);
    discardForm.addEventListener("submit", event => {
      event.preventDefault();
      handlers.onDiscard(detail.draftId, detail.reviewRevision, reasonInput.value.trim(), discardBtn);
    });
    actions.append(discardForm);
  }
  if (detail.status === "committed" && summary?.committedOpId) {
    actions.append(link(uiText("Открыть операцию в журнале"), "#ops?opId=" + encodeURIComponent(summary.committedOpId), "text-link"));
  }
  if (actions.childElementCount) panel.append(actions);
  return panel;
}

function renderDraftsList(listing, offset, selectedId, pageURL) {
  const listPanel = section(uiText("Список черновиков"), "work-panel ops-history");
  const items = listing.items || [];
  if (!items.length) {
    listPanel.append(node("p", "empty-state", uiText("Черновиков пока нет.")));
    return listPanel;
  }
  const list = node("ul", "ops-list");
  for (const draft of items) {
    const row = node("li", "ops-item" + (draft.draftId === selectedId ? " is-selected" : ""));
    const info = draftStatusInfo(draft.status);
    const top = node("div", "ops-row-head");
    const titleText = draft.summary || (draft.intent && !draft.redacted ? draft.intent : "") || draftKindLabel(draft);
    top.append(node("strong", "", titleText), node("span", "ops-pill " + info.tone, info.label));
    for (const badge of draftInboxBadges(draft, draft.scope)) {
      top.append(node("span", "ops-pill is-info", badge));
    }
    const sub = [
      draft.draftId,
      uiText("Поколение: ") + (draft.generation ?? 0),
      draft.approvalMode || "",
      formatStamp(draft.updatedAt)
    ].filter(Boolean).join(" · ");
    const links = node("div", "draft-item-links");
    links.append(link(uiText("Открыть"), pageURL(offset, draft.draftId), "text-link"));
    if (draft.committedOpId) {
      links.append(link(uiText("Операция"), "#ops?opId=" + encodeURIComponent(draft.committedOpId), "text-link"));
    }
    row.append(top, node("p", "muted ops-meta", sub), links);
    list.append(row);
  }
  listPanel.append(list);
  const pager = renderPager({
    offset,
    limit: listing.limit || PAGE_SIZE,
    total: listing.total || items.length,
    shown: items.length,
    firstHref: offset ? pageURL(0, selectedId) : "",
    firstLabel: uiText("К началу"),
    hasPrev: offset > 0,
    prevHref: pageURL(Math.max(0, offset - (listing.limit || PAGE_SIZE)), selectedId),
    hasNext: Boolean(listing.truncated),
    nextHref: pageURL(offset + items.length, selectedId),
    rangeText: (offset + 1) + "–" + (offset + items.length) + uiText(" из ") + (listing.total || items.length),
    navClass: "pager",
    buttonClass: "text-link",
    rangeClass: "pager-range",
    ariaLabel: uiText("Страницы черновиков"),
    nodeFn: node,
    linkFn: link
  });
  if (pager) listPanel.append(pager);
  return listPanel;
}

export async function showDraftsPanel(view, params, {api, go, pin}) {
  const offset = Math.max(0, Number.parseInt(params.get("offset") || "0", 10) || 0);
  const selectedId = params.get("draftId") || "";
  const rawGen = params.get("generation");
  const requestedGen = rawGen !== null && rawGen !== "" && Number.isInteger(Number(rawGen)) ? Number(rawGen) : null;
  const state = {banner: null, entriesOffset: 0, diffOffset: 0, diffText: "", diffKey: ""};

  const refreshBtn = button(uiText("Обновить"), "button button-secondary", () => load());
  const head = pageHead(uiText("Хранилище"), uiText("Черновики на проверке"), refreshBtn,
    link(uiText("Журнал операций"), "#ops", "button button-secondary"),
    link(uiText("К обзору"), "#overview", "text-link"));
  const bannerHost = node("div", "ops-banner-host");
  const contentHost = node("div", "ops-content");
  view.replaceChildren(head, bannerHost, contentHost);

  function pageURL(nextOffset, nextDraftId = selectedId) {
    const q = new URLSearchParams();
    if (nextOffset) q.set("offset", String(nextOffset));
    if (nextDraftId) q.set("draftId", nextDraftId);
    return q.size ? "#drafts?" + q : "#drafts";
  }

  function errorBanner(error) {
    if (error?.status === 403) {
      return renderBanner("is-danger", uiText("Требуется сеанс владельца"),
        uiText("Откройте панель в авторизованном сеансе владельца для просмотра и подтверждения черновиков.") + (error.message ? " " + error.message : ""));
    }
    if (error?.status === 409) {
      const refreshAction = button(uiText("Обновить сравнение"), "button button-secondary", () => {
        state.diffOffset = 0;
        state.diffText = "";
        return load();
      });
      return renderBanner("is-warn", uiText("Конфликт или устаревшая ревизия просмотра"),
        error.message || uiText("Условия изменились. Обновите сравнение без потери черновика."), refreshAction);
    }
    return renderBanner("is-danger", uiText("Не удалось выполнить действие"), error?.message || "");
  }

  async function runAction(btn, fn) {
    if (btn) btn.disabled = true;
    try {
      await fn();
    } catch (error) {
      state.banner = errorBanner(error);
      bannerHost.replaceChildren(state.banner);
      if (btn) btn.disabled = false;
    }
  }

  async function load() {
    refreshBtn.disabled = true;
    contentHost.replaceChildren(node("p", "loading-state", uiText("Загружаем черновики…")));
    let listing;
    try {
      listing = await fetchDrafts({limit: PAGE_SIZE, offset}, api);
    } catch (error) {
      const msg = error?.status === 403
        ? uiText("Откройте панель в авторизованном сеансе владельца для просмотра и подтверждения черновиков.")
        : (error?.message || uiText("Не удалось загрузить черновики."));
      contentHost.replaceChildren(notice(msg), button(uiText("Повторить"), "button button-secondary", load));
      refreshBtn.disabled = false;
      return;
    }
    refreshBtn.disabled = false;
    bannerHost.replaceChildren(...(state.banner ? [state.banner] : []));

    const nodes = [];
    if (selectedId) {
      const summary = (listing.items || []).find(item => item.draftId === selectedId) || null;
      try {
        const detail = await fetchDraftDiff({
          draftId: selectedId, generation: requestedGen, limit: PAGE_SIZE,
          offset: state.entriesOffset, diffLimit: DIFF_CHUNK, diffOffset: state.diffOffset
        }, api);
        const key = `${detail.draftId}:${detail.generation}:${state.entriesOffset}`;
        if (state.diffOffset === 0 || state.diffKey !== key) {
          state.diffText = detail.diff?.text || "";
          state.diffKey = key;
        } else if (detail.diff?.text) {
          state.diffText += detail.diff.text;
        }
        nodes.push(renderDraftDetail(detail, summary, state, {
          onClose: () => go(pageURL(offset, "")),
          onEntriesPage: nextOff => {
            state.entriesOffset = nextOff;
            state.diffOffset = 0;
            state.diffText = "";
            return load();
          },
          onMoreDiff: (nextOff, btn) => runAction(btn, async () => {
            state.diffOffset = nextOff;
            await load();
          }),
          onValidate: (draftId, generation, btn) => runAction(btn, async () => {
            const res = await validateDraft({draftId, generation, persist: true}, api);
            state.diffOffset = 0;
            state.diffText = "";
            state.banner = res.ok
              ? renderBanner("is-ok", uiText("Черновик проверен."), uiText("Поколение готово к применению."))
              : renderBanner("is-warn", uiText("Проверка выявила конфликты."),
                  counted((res.conflicts || []).length, [uiText("конфликт"), uiText("конфликта"), uiText("конфликтов")]));
            await load();
          }),
          onCommit: (draftId, reviewRevision, btn) => runAction(btn, async () => {
            const res = await commitDraft({draftId, reviewRevision, requestId: randomRequestId("draft-commit")}, api);
            state.diffOffset = 0;
            state.diffText = "";
            if (res.appliedPendingHistory || res.status === "applied_pending_history") {
              const opHref = res.opId ? "#ops?opId=" + encodeURIComponent(res.opId) : "#ops";
              state.banner = renderBanner("is-warn", uiText("Изменения применены, журнал ожидает фиксации"),
                (res.warning || "") + (res.opId ? " (" + res.opId + ")" : ""),
                link(uiText("Открыть журнал операций"), opHref, "text-link"));
            } else {
              const extra = [res.opId ? uiText("Операция: ") + res.opId : "", res.searchWarning || "", res.cleanupWarning || ""].filter(Boolean).join(" · ");
              state.banner = renderBanner("is-ok", uiText("Черновик применён."), extra);
              showToast(uiText("Черновик применён."), {kind: "ok"});
            }
            await load();
          }),
          onDiscard: (draftId, reviewRevision, reason, btn) => runAction(btn, async () => {
            await discardDraft({draftId, reviewRevision, reason}, api);
            state.diffOffset = 0;
            state.diffText = "";
            state.banner = renderBanner("is-ok", uiText("Черновик отклонён."), reason || draftId);
            showToast(uiText("Черновик отклонён."), {kind: "ok"});
            await load();
          }),
          onResolveItem: (itemId, status, btn) => runAction(btn, async () => {
            await resolveDraftItem({draftId: detail.draftId, itemId, status, resolution: {}}, api);
            state.diffOffset = 0;
            state.diffText = "";
            state.banner = renderBanner("is-ok", uiText("Пункт проверки обновлён."), itemId);
            await load();
          })
        }));
      } catch (error) {
        nodes.push(errorBanner(error));
      }
    }

    nodes.push(renderDraftsList(listing, offset, selectedId, pageURL));
    contentHost.replaceChildren(...nodes);
    pin?.(pageURL(offset, selectedId));
  }

  await load();
}
