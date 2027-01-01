import {uiLocale, uiText} from "../shared/i18n.js";
import {button, node} from "../shared/dom.js";

export const PAGE_SIZE = 20;
export const DIFF_CHUNK = 16384;

export function opCommandLabel(op) {
  if (op?.command === "close_with_cascade") return uiText("Каскадное закрытие");
  if (op?.command === "ops.undo") return uiText("Отмена операции");
  if (op?.command === "glossary.auto_archive") return uiText("Авто-архивация словаря по TTL");
  if (op?.command === "glossary.bulk_archive") return uiText("Массовая архивация словаря");
  if (op?.command === "glossary.bulk_defer") return uiText("Перенос терминов в бэклог");
  if (op?.command === "glossary.reject_proposed") return uiText("Отклонение предложений словаря");
  if (op?.command === "context.interactive_apply") return uiText("Применение навыка из чата");
  if (op?.command === "context.bulk_forget") return uiText("Массовое удаление предложений навыков");
  return op?.summary?.label || op?.command || uiText("Операция");
}

export function draftKindLabel(draft) {
  if (draft?.kind === "weekly_review") return uiText("Недельный обзор");
  if (draft?.kind === "inbox_batch") return uiText("Пакет Входящих");
  if (draft?.kind === "glossary_triage") return uiText("Разбор словаря");
  if (draft?.kind === "skill_migration") return uiText("Миграция навыков (v2)");
  return draft?.kind || uiText("Черновик");
}

export function formatOpsStamp(iso) {
  if (!iso) return "";
  const parsed = Date.parse(iso);
  return Number.isNaN(parsed) ? String(iso) : new Date(parsed).toLocaleString(uiLocale);
}

export function buildOverviewHash(route, params = {}) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "" && value !== 0) {
      query.set(key, String(value));
    }
  }
  return query.size ? `${route}?${query}` : route;
}

export function renderOpsBanner(tone, title, text, action = null) {
  const box = node("div", "ops-banner " + tone);
  box.setAttribute("role", tone === "is-danger" || tone === "is-warn" ? "alert" : "status");
  box.append(node("strong", "ops-banner-title", title));
  if (text) box.append(node("p", "ops-banner-text", text));
  if (action) box.append(action);
  return box;
}

export function renderOpsEntries(entries, {actionFallback = "", showRecordMeta = false} = {}) {
  const list = node("ul", "ops-entries");
  for (const entry of entries || []) {
    const li = node("li", "");
    li.append(node("span", "ops-action-tag", entry.action || actionFallback), " ", node("code", "", entry.relPath || ""));
    if (entry.pairedPath) li.append(node("span", "muted", " ↔ " + entry.pairedPath));
    if (showRecordMeta && entry.recordKind) li.append(node("span", "muted", " · " + entry.recordKind));
    if (showRecordMeta && entry.redacted) li.append(node("span", "muted", " (" + uiText("Личное") + ")"));
    list.append(li);
  }
  return list;
}

export function renderOpsConflicts(conflicts) {
  const items = Array.isArray(conflicts) ? conflicts : [];
  if (!items.length) return null;
  const ul = node("ul", "ops-conflicts");
  for (const c of items) {
    const li = node("li", "");
    li.append(node("strong", "", c.code || "conflict"), ": ", c.message || "");
    if (c.relPath) li.append(" ", node("code", "", c.relPath));
    ul.append(li);
  }
  return ul;
}

export function renderPagedDiff(panel, diff, {text = diff?.text || "", onMore} = {}) {
  if (!diff) return;
  panel.append(node("h3", "attention-subhead", uiText("Сравнение изменений")));
  if (diff.suppressed) {
    panel.append(node("p", "muted", diff.reason || uiText("Содержимое скрыто.")));
    return;
  }
  if (text) {
    panel.append(node("pre", "ops-diff", text));
    if (diff.truncated && onMore) {
      const more = button(uiText("Показать ещё (16 КиБ)"), "button button-secondary", () =>
        onMore(diff.nextOffset, more));
      panel.append(more);
    }
    return;
  }
  panel.append(node("p", "muted", uiText("Текстовых отличий нет.")));
}

export async function runBusyButton(btn, fn, onError) {
  if (btn) btn.disabled = true;
  try {
    await fn();
  } catch (error) {
    onError?.(error);
    if (btn) btn.disabled = false;
  }
}
