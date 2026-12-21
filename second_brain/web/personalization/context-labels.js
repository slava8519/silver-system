import {uiLocale, uiText} from "../shared/i18n.js";

export const CONTEXT_OPERATIONS = [
  "analyze",
  "answer",
  "change",
  "create",
  "intake",
  "prepare",
  "report",
];

export const TARGET_KINDS = [
  "vault",
  "direction",
  "project",
  "task",
  "note",
  "source",
  "person",
  "team",
  "plan",
  "objective",
  "key_result",
  "gantt_group",
  "weekly_review",
  "report_issue",
  "report_series",
  "report_template",
];

export const contextStatuses = {
  active: uiText("Действует"),
  paused: uiText("На паузе"),
  revoked: uiText("Отозвано"),
  expired: uiText("Срок истёк"),
  needs_review: uiText("Нужна сверка"),
  incompatible: uiText("Несовместимо"),
  proposed: uiText("Ждёт решения"),
  accepted: uiText("Принято"),
  rejected: uiText("Отклонено"),
};

export const contextOperations = {
  "*": uiText("Все действия"),
  analyze: uiText("Оценка и сравнение"),
  answer: uiText("Ответ по фактам"),
  change: uiText("Изменение карточки"),
  create: uiText("Создание карточки"),
  intake: uiText("Разбор входящих"),
  prepare: uiText("Подготовка материала"),
  report: uiText("Выпуск отчёта"),
};

export const contextCoverages = {
  self: uiText("Только выбранный объект"),
  subtree: uiText("Объект и дочерние"),
};

export const contextPurposes = {
  owner: uiText("Для ответа владельцу"),
  deliverable: uiText("Для внешнего результата"),
};

export const contextMatches = {
  always: uiText("Всегда"),
  when: uiText("При условии"),
};

export const contextOrigins = {
  owner_entry: uiText("Создано в панели"),
  agent_proposal: uiText("Предложение из чата"),
  owner_fork: uiText("Независимая копия"),
};

export const contextActions = {
  save_skill: uiText("Сохранить навык"),
  save_binding: uiText("Сохранить связь"),
  save_pair: uiText("Создать навык и связь"),
  fork: uiText("Создать копию для карточки"),
  pause: uiText("Приостановить"),
  resume: uiText("Возобновить"),
  revoke: uiText("Отозвать"),
  restore: uiText("Восстановить версию"),
  reconcile: uiText("Сверить"),
  accept_edit: uiText("Принять правку"),
  return_approved: uiText("Вернуть одобренное"),
  confirm_scope: uiText("Подтвердить область"),
  accept: uiText("Принять"),
  reject: uiText("Отклонить"),
  forget: uiText("Забыть"),
  configure: uiText("Применить режим"),
  propose: uiText("Предложено"),
};

export const contextOmittedReasons = {
  condition_false: uiText("Условие не подошло"),
  shadowed: uiText("Перекрыто более узким правилом"),
  duplicate: uiText("Повтор того же навыка"),
  conflict: uiText("Конфликт в одной группе"),
  uncertain: uiText("Требует уточнения"),
};

export const contextVoteLabels = {
  yes: uiText("Подходит"),
  no: uiText("Не подходит"),
  unclear: uiText("Неясно"),
};

export const contextTargetKinds = {
  vault: uiText("Всё хранилище"),
  direction: uiText("Направление"),
  project: uiText("Проект"),
  task: uiText("Задача"),
  note: uiText("Заметка"),
  source: uiText("Источник"),
  person: uiText("Человек"),
  team: uiText("Команда"),
  plan: uiText("План"),
  objective: uiText("Цель OKR"),
  key_result: uiText("Ключевой результат"),
  gantt_group: uiText("Группа Ганта"),
  weekly_review: uiText("Недельный обзор"),
  report_issue: uiText("Выпуск отчёта"),
  report_series: uiText("Серия отчётов"),
  report_template: uiText("Шаблон отчёта"),
};

export function targetKey(target) {
  if (!target || typeof target !== "object") return "";
  if (target.kind === "vault") return "vault";
  if (target.kind === "source") return `source:${target.id || ""}:${target.sourceKey || ""}`;
  if (target.kind === "report_template") return `report_template:${target.id || ""}:${target.version ?? ""}`;
  return `${target.kind || ""}:${target.id || ""}`;
}

export function sameTarget(a, b) {
  return Boolean(a && b && targetKey(a) === targetKey(b));
}

export function buildTargetLabel(target, titleMap = null) {
  if (!target || typeof target !== "object") return "—";
  if (target.kind === "vault") return contextTargetKinds.vault;
  const kindLabel = contextTargetKinds[target.kind] || target.kind;
  const key = targetKey(target);
  const title = (titleMap instanceof Map ? titleMap.get(key) : titleMap?.[key]) || target.title || "";
  if (target.kind === "source") {
    const base = title || target.id || "";
    return `${kindLabel} · ${base} (${target.sourceKey || ""})`;
  }
  if (target.kind === "report_template") {
    const base = title || target.id || "";
    return `${kindLabel} · ${base} v${target.version ?? 1}`;
  }
  return `${kindLabel} · ${title || target.id || ""}`;
}

export function formatOperationsLabel(operations) {
  if (!Array.isArray(operations) || !operations.length) return "—";
  if (operations.length === 1 && operations[0] === "*") return contextOperations["*"];
  return operations.map(op => contextOperations[op] || op).join(", ");
}

export function formatContextDateTime(utc) {
  if (!utc) return "";
  const date = new Date(utc);
  if (!Number.isFinite(date.valueOf())) return String(utc);
  return date.toLocaleString(uiLocale, {dateStyle: "medium", timeStyle: "short"});
}

export function toLocalDateTimeInput(utc) {
  if (!utc) return "";
  const date = new Date(utc);
  if (!Number.isFinite(date.valueOf())) return "";
  return new Date(+date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
}

export function fromLocalDateTimeInput(localValue) {
  if (!localValue || !String(localValue).trim()) return null;
  const date = new Date(localValue);
  if (!Number.isFinite(date.valueOf())) return null;
  return date.toISOString().slice(0, 19) + "Z";
}

export function describeContextError(error) {
  const code = error?.payload?.code || error?.payload?.error || error?.message || "";
  const messages = {
    invalid_fields: uiText("Проверьте заполненные поля и ограничения длины."),
    invalid_decisions: uiText("Выберите решение для каждого условного правила."),
    invalid_scope: uiText("Выбранная цель недоступна или изменила принадлежность."),
    invalid_transition: uiText("Это действие недоступно для текущего статуса записи."),
    stale_revision: uiText("Состояние изменилось. Обновите данные, сохранив свой текст."),
    review_required: uiText("Просмотр устарел или уже использован. Выполните проверку заново."),
    conflict: uiText("Обнаружен конфликт версий или ID. Сверьте список перед повтором."),
    needs_review: uiText("Запись требует сверки после внешней правки или смены области."),
    incompatible: uiText("Формат карточки несовместим с текущей версией."),
    queue_full: uiText("Достигнут предел открытых предложений. Разберите очередь во Входящих."),
    damaged: uiText("Не удалось проверить целостность карточек ситуативных навыков."),
    disabled: uiText("Ситуативные навыки сейчас на паузе."),
    missing: uiText("Запись не найдена. Обновите список."),
    gone: uiText("Запись была забыта и больше недоступна."),
    over_budget: uiText("Превышен предел числа или объёма правил для одной цели."),
  };
  if (Object.hasOwn(messages, code)) return messages[code];
  if (error?.payload?.error && typeof error.payload.error === "string") return error.payload.error;
  if (error?.status === 403) return uiText("Действие доступно только в авторизованной сессии владельца.");
  if (error?.status === 409) return uiText("Конфликт изменений. Обновите состояние и повторите проверку.");
  if (error?.status === 400) return uiText("Некорректные параметры запроса.");
  return error?.message || uiText("Не удалось выполнить запрос.");
}
