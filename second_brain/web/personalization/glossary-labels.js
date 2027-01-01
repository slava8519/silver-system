import {uiText} from "../shared/i18n.js";
import {formatMediumDateTime} from "../shared/date-format.js";

export {formatMediumDateTime as formatGlossaryDateTime};

export const GLOSSARY_SCOPES = ["vault", "direction", "project"];
export const GLOSSARY_STATUSES = ["active", "proposed", "archived"];
export const GLOSSARY_RECONCILE_MODES = ["accept_card", "restore_state", "rebind_scope", "archive"];

export const glossaryTabLabels = {
  active: uiText("Подтверждённые"),
  proposed: uiText("На уточнении"),
  archived: uiText("Архив"),
};

export const glossaryStatuses = {
  active: uiText("Подтверждён"),
  proposed: uiText("На уточнении"),
  archived: uiText("Архив"),
  needs_review: uiText("Требует сверки"),
};

export const glossaryScopeNames = {
  vault: uiText("Всё хранилище"),
  direction: uiText("Направление"),
  project: uiText("Проект"),
};

export const glossaryOrigins = {
  owner_entry: uiText("Создано в панели"),
  owner_direct: uiText("Запрос владельца"),
  agent_proposal: uiText("Предложение из чата"),
  agent_intake: uiText("Разбор входящих"),
  legacy_migration: uiText("Из миграции"),
};

export const glossaryActions = {
  save: uiText("Сохранить термин"),
  accept: uiText("Принять термин"),
  merge_alias: uiText("Добавить алиасом"),
  archive: uiText("В архив"),
  restore: uiText("Восстановить"),
  reconcile: uiText("Сверить"),
  forget: uiText("Забыть"),
  configure: uiText("Применить режим"),
  bulk_archive: uiText("Отклонить / в архив"),
  bulk_defer: uiText("Убрать в бэклог"),
  archive_stale: uiText("Архивировать устаревшие"),
};

export function defaultGlossarySettings(raw = null) {
  const s = raw && typeof raw === "object" ? raw : {};
  return {
    inboxMinSources: Number.isInteger(s.inboxMinSources) ? s.inboxMinSources : 2,
    proposedTtlDays: Number.isInteger(s.proposedTtlDays) ? s.proposedTtlDays : 45,
    autoArchiveExpired: typeof s.autoArchiveExpired === "boolean" ? s.autoArchiveExpired : true,
    allowAgentRejectProposed: typeof s.allowAgentRejectProposed === "boolean" ? s.allowAgentRejectProposed : false,
  };
}

export function glossaryQuickFilterChips(ttlDays = 45) {
  const days = Number.isInteger(ttlDays) && ttlDays > 0 ? ttlDays : 45;
  return [
    {key: "all", label: uiText("Все")},
    {key: "multi", label: uiText("2+ источника")},
    {key: "single", label: uiText("1 источник (разовые)")},
    {key: "collisions", label: uiText("Дубли активных")},
    {key: "stale", label: `${uiText("Устаревшие")} (>${days} ${uiText("дн.")})`},
    {key: "legacy", label: uiText("Из миграции")},
  ];
}

export function applyQuickFilterToPayload(payload, chipKey, {defaultVisibility = "inbox"} = {}) {
  const out = {...payload};
  if (chipKey === "single") {
    out.visibility = "backlog";
    out.maxSources = 1;
  } else if (chipKey === "multi") {
    out.visibility = "all";
    out.minSources = 2;
  } else if (chipKey === "collisions") {
    out.visibility = "all";
    out.hasActiveCollision = true;
  } else if (chipKey === "stale") {
    out.visibility = "all";
    out.staleOnly = true;
  } else if (chipKey === "legacy") {
    out.visibility = "all";
    out.origin = "legacy_migration";
  } else if (defaultVisibility) {
    out.visibility = defaultVisibility;
  }
  return out;
}

export const glossaryReconcileModes = {
  accept_card: uiText("Принять правку из файла"),
  restore_state: uiText("Вернуть сохранённое состояние"),
  rebind_scope: uiText("Уточнить область"),
  archive: uiText("Отправить в архив"),
};

export const glossaryFieldLabels = {
  term: uiText("Термин"),
  scope: uiText("Область"),
  aliases: uiText("Алиасы"),
  definition: uiText("Значение"),
  outputForm: uiText("В отчётах"),
  sources: uiText("Источники"),
};

export function isQueueOnlyProposal(item) {
  return Boolean(item && (item.action === "add_alias" || (item.action === "save_term" && item.targetTermId)));
}

export function scopeCode(scope, scopeId = null) {
  if (!scope || scope === "vault") return "vault";
  return scopeId ? `${scope}:${scopeId}` : scope;
}

export function parseScopeCode(code) {
  if (!code || code === "vault") return {scope: "vault", scopeId: null};
  const idx = String(code).indexOf(":");
  if (idx < 1) return {scope: "vault", scopeId: null};
  return {scope: code.slice(0, idx), scopeId: code.slice(idx + 1) || null};
}

export function buildScopeTitleMap(directions = [], projects = []) {
  const map = new Map();
  for (const d of directions) {
    if (d?.id) map.set(`direction:${d.id}`, d.title || d.id);
  }
  for (const p of projects) {
    if (p?.id) map.set(`project:${p.id}`, p.title || p.id);
  }
  return map;
}

export function formatScopeLabel(item, titleMap = null) {
  const scope = item?.scope || "vault";
  if (scope === "vault") return glossaryScopeNames.vault;
  const scopeId = item?.scopeId || "";
  const key = `${scope}:${scopeId}`;
  const title = (titleMap instanceof Map ? titleMap.get(key) : titleMap?.[key]) || item?.scopeTitle || scopeId;
  const prefix = glossaryScopeNames[scope] || scope;
  return title ? `${prefix} · ${title}` : prefix;
}

export function formatAliasesPreview(aliases = [], limit = 4) {
  const list = Array.isArray(aliases) ? aliases.filter(Boolean) : [];
  if (list.length <= limit) return {visible: list, overflow: 0, rest: []};
  return {visible: list.slice(0, limit), overflow: list.length - limit, rest: list.slice(limit)};
}

export function parseLineList(raw) {
  if (!raw) return [];
  return String(raw)
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean);
}

export function formatLineList(items = []) {
  return Array.isArray(items) ? items.filter(Boolean).join("\n") : "";
}

export function buildGlossaryPayload(mode, formState = {}, item = null) {
  if (mode === "configure") {
    const out = {action: "configure", enabled: Boolean(formState.enabled), proposals: Boolean(formState.proposals)};
    if (formState.inboxMinSources !== undefined) out.inboxMinSources = Number(formState.inboxMinSources);
    if (formState.proposedTtlDays !== undefined) out.proposedTtlDays = Number(formState.proposedTtlDays);
    if (formState.autoArchiveExpired !== undefined) out.autoArchiveExpired = Boolean(formState.autoArchiveExpired);
    if (formState.allowAgentRejectProposed !== undefined) out.allowAgentRejectProposed = Boolean(formState.allowAgentRejectProposed);
    return out;
  }
  if (mode === "bulk_archive") {
    const ids = Array.isArray(formState.ids) ? formState.ids : (Array.isArray(item?.ids) ? item.ids : []);
    return {action: "bulk_archive", ids, reason: formState.reason || "owner_archived"};
  }
  if (mode === "bulk_defer") {
    const ids = Array.isArray(formState.ids) ? formState.ids : (Array.isArray(item?.ids) ? item.ids : []);
    return {action: "bulk_defer", ids};
  }
  if (mode === "archive_stale") {
    return {action: "archive_stale"};
  }
  if (mode === "archive") {
    return {action: "archive", id: item?.id || item?.proposalId || ""};
  }
  if (mode === "restore") {
    return {action: "restore", id: item?.id || ""};
  }
  if (mode === "forget") {
    return {action: "forget", id: item?.id || item?.proposalId || ""};
  }
  if (mode === "reconcile") {
    const recMode = formState.reconcileMode || "accept_card";
    const out = {action: "reconcile", id: item?.id || "", mode: recMode};
    if (recMode === "rebind_scope") {
      const parsed = parseScopeCode(formState.scopeCode);
      out.scope = parsed.scope;
      out.scopeId = parsed.scopeId;
    }
    return out;
  }
  if (mode === "merge_alias") {
    const out = {
      action: "merge_alias",
      targetTermId: formState.targetTermId || "",
      aliases: parseLineList(formState.aliasesText),
    };
    const srcId = item?.id || item?.proposalId;
    if (srcId) out.sourceId = srcId;
    return out;
  }
  const aliases = parseLineList(formState.aliasesText);
  if (mode === "accept" && item?.action === "add_alias") {
    return {action: "accept", id: item.proposalId || item.id || "", aliases};
  }
  const parsed = parseScopeCode(formState.scopeCode);
  const out = {
    action: mode === "accept" ? "accept" : "save",
    term: String(formState.term || "").trim(),
    aliases,
    definition: String(formState.definition || "").trim(),
    outputForm: String(formState.outputForm || "").trim() || null,
    sources: parseLineList(formState.sourcesText),
    scope: parsed.scope,
  };
  if (mode === "edit" || mode === "accept" || parsed.scopeId) out.scopeId = parsed.scopeId;
  if (mode === "edit" && item?.id) out.id = item.id;
  if (mode === "accept") out.id = item?.id || item?.proposalId || "";
  return out;
}

export function glossaryCardPath(item) {
  if (item?.path) return item.path;
  if (isQueueOnlyProposal(item)) {
    return item?.targetTermId ? `Settings/Glossary/${item.targetTermId}.md` : null;
  }
  const id = item?.id || item?.targetTermId || "";
  return id ? `Settings/Glossary/${id}.md` : null;
}

export function emptyGlossaryMessage(status, hasFilters = false) {
  if (hasFilters) return uiText("По этим фильтрам терминов не найдено.");
  if (status === "proposed") return uiText("Нет кандидатов на уточнении. Новые термины из чата появятся здесь и во Входящих.");
  if (status === "archived") return uiText("Архив словаря пуст. Снятые термины сохраняют историю и доступны для восстановления.");
  return uiText("В словаре пока нет подтверждённых терминов. Добавьте первый термин, алиас или правило написания.");
}

export function glossaryEditorTitle(mode, item = null) {
  const map = {
    create: uiText("Новый термин словаря"),
    edit: uiText("Изменить термин"),
    accept: uiText("Уточнить и принять термин"),
    merge_alias: uiText("Добавить как алиас к существующему термину"),
    archive: item?.status === "proposed" ? uiText("Отклонить кандидата") : uiText("Убрать термин в архив"),
    restore: uiText("Восстановить термин"),
    reconcile: uiText("Сверка карточки термина"),
    forget: uiText("Забыть термин навсегда"),
    configure: uiText("Изменить режим словаря"),
    bulk_archive: uiText("Отклонить и архивировать выбранные термины"),
    bulk_defer: uiText("Убрать выбранные термины в бэклог"),
    archive_stale: uiText("Архивировать устаревшие термины"),
  };
  return map[mode] || uiText("Словарь");
}

export function glossaryConsequenceText(mode, opts = {}) {
  const map = {
    configure: !opts.enabled
      ? uiText("Словарь и приём предложений по терминам остановятся. Сохранённые карточки останутся.")
      : !opts.proposals
        ? uiText("Подтверждённые термины продолжат использоваться, а новые предложения из чата приниматься не будут.")
        : opts.allowAgentRejectProposed
          ? uiText("Словарь включён. Агент сможет отклонять только неподтверждённый шум (proposed → архив) с единым opId и откатом в журнале операций.")
          : uiText("Словарь и приём предложений по терминам будут включены."),
    bulk_archive: uiText("Выбранные кандидаты будут перенесены в архив единой операцией (opId), которую можно полностью отменить в журнале операций."),
    bulk_defer: uiText("Выбранные кандидаты будут скрыты из Входящих в тихий бэклог без архивирования единой операцией (opId)."),
    archive_stale: uiText("Все устаревшие неподтверждённые термины старше срока TTL будут перенесены в архив единой операцией (opId) с возможностью отката."),
    accept: uiText("После подтверждения термин и его алиасы станут действующим справочником для ИИ в выбранной области."),
    merge_alias: uiText("Выбранные варианты станут алиасами существующего подтверждённого термина."),
    archive: opts?.status === "proposed"
      ? uiText("Кандидат будет отклонён и перенесён в архив словаря.")
      : uiText("Термин перестанет использоваться при подборе, но останется в архиве и в истории."),
    restore: uiText("Термин вернётся в подтверждённый словарь после проверки уникальности в области."),
    reconcile: uiText("Сверка зафиксирует выбранное состояние между карточкой в Obsidian и реестром словаря."),
    forget: uiText("Карточка термина, история событий и связанные квитанции будут удалены без возможности отмены."),
  };
  return map[mode] || "";
}

export function describeGlossaryError(error) {
  if (typeof error?.payload?.message === "string" && error.payload.message.trim()) {
    return error.payload.message;
  }
  const code = error?.payload?.code || error?.payload?.error || error?.message || "";
  const messages = {
    disabled: uiText("Словарь отключён для этого запроса или режима."),
    gone: uiText("Запись словаря была забыта и больше недоступна."),
    missing: uiText("Запись словаря не найдена. Обновите таблицу."),
    invalid_fields: uiText("Проверьте поля термина, алиасы, значение и ограничения длины."),
    invalid_scope: uiText("Выбранная область словаря не найдена или недоступна."),
    invalid_transition: uiText("Это действие недоступно для текущего статуса термина."),
    stale_revision: uiText("Словарь изменился. Обновите ревизию, сохранив введённый текст."),
    review_required: uiText("Предпросмотр устарел или уже использован. Проверьте изменение заново."),
    alias_exists: uiText("Такой алиас или термин уже используется в выбранной области."),
    duplicate: uiText("Термин с таким каноническим именем уже есть в выбранной области."),
    needs_review: uiText("Карточка термина была изменена вручную и требует сверки."),
    broken_scope: uiText("Связанное направление или проект в архиве. Сначала уточните область или архивируйте термин."),
    damaged: uiText("Не удалось проверить целостность файлов словаря. Запустите проверку хранилища."),
    queue_full: uiText("Достигнут предел открытых предложений словаря. Разберите очередь во Входящих."),
    conflict: uiText("Обнаружен конфликт версий словаря. Обновите список."),
  };
  if (Object.hasOwn(messages, code)) return messages[code];
  if (error?.status === 403) return uiText("Действие доступно только в авторизованной сессии владельца.");
  if (error?.status === 409) return uiText("Конфликт изменений словаря. Обновите список и повторите.");
  if (error?.status === 400) return uiText("Некорректные параметры запроса словаря.");
  return error?.message || uiText("Не удалось выполнить запрос.");
}
