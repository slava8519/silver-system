import {uiLocale, uiText} from "../shared/i18n.js";

export const operations = {
  ask: uiText("Ответ на вопрос"),
  arrivals: uiText("Последние поступления"),
  retrospective: uiText("Ретроспектива"),
  glossary: uiText("Словарь"),
  workflow: uiText("Сценарий")
};
export const keys = {
  ask: ["answer.detail"],
  arrivals: ["arrivals.basis", "answer.detail"],
  retrospective: ["retrospective.order", "answer.detail"],
  glossary: ["glossary.term"],
  workflow: ["workflow.steps"]
};
export const aspects = {
  "answer.detail": uiText("Подробность"),
  "arrivals.basis": uiText("Порядок дат"),
  "retrospective.order": uiText("Порядок разделов"),
  "glossary.term": uiText("Термин"),
  "workflow.steps": uiText("Порядок проверок")
};
export const variants = {
  "answer.detail": ["brief", "standard", "detailed"],
  "arrivals.basis": ["meeting_first", "received_first", "both"],
  "retrospective.order": ["chronological", "risks_first", "decisions_first"]
};
export const values = {
  brief: uiText("Кратко"),
  standard: uiText("Обычно"),
  detailed: uiText("Подробно"),
  meeting_first: uiText("Сначала встречи"),
  received_first: uiText("Сначала поступления"),
  both: uiText("Обе даты рядом"),
  chronological: uiText("По хронологии"),
  risks_first: uiText("Сначала риски"),
  decisions_first: uiText("Сначала решения")
};
export const steps = {
  scope: uiText("Проверить область"),
  arrivals: uiText("Сверить поступления"),
  search: uiText("Найти материалы"),
  sources: uiText("Открыть источники"),
  review: uiText("Проверить выводы")
};
export const examples = {
  brief: uiText("Ключ в синем чехле. [1]"),
  standard: uiText("Запасной ключ в синем чехле. Так указано в памятке перед поездкой. [1]"),
  detailed: uiText("По памятке запасной ключ в синем чехле. [1] Более свежей записи нет. Перед поездкой стоит проверить, на месте ли ключ."),
  meeting_first: uiText("Встреча за 10 мая поступила 12 мая. Переписка за 11 мая уже учтена."),
  received_first: uiText("12 мая поступила запись встречи за 10 мая. Переписка за 11 мая уже учтена."),
  both: uiText("Встреча 10 мая · поступление 12 мая. Переписка за 11 мая учтена отдельно."),
  chronological: uiText("9 мая одобрили запуск. 10 мая выявили риск задержки. [1]"),
  risks_first: uiText("Риск задержки выявили 10 мая. Запуск одобрили 9 мая. [1]"),
  decisions_first: uiText("Решение о запуске приняли 9 мая. Риск задержки выявили 10 мая. [1]")
};
export const origins = {
  owner_entry: uiText("Вы выбрали в панели"),
  feedback: uiText("По вашим правкам за 30 дней"),
  agent_proposal: uiText("Предложение из чата")
};
export const states = {
  active: uiText("Действует"),
  paused: uiText("На паузе"),
  proposed: uiText("Ждёт решения"),
  rejected: uiText("Отклонено"),
  needs_review: uiText("Нужна сверка"),
  revoked: uiText("Отозвано"),
  superseded: uiText("Заменено"),
  expired: uiText("Срок истёк")
};
export const actions = {
  save: uiText("Сохранить"), accept: uiText("Принять"),
  reject: uiText("Отклонить"), pause: uiText("Приостановить"),
  resume: uiText("Возобновить"), revoke: uiText("Отозвать"),
  restore: uiText("Вернуть в предложения"),
  forget: uiText("Забыть"), signal: uiText("Отметить правку"),
  clear_signals: uiText("Удалить отметки"),
  configure: uiText("Применить")
};
export const scopeNames = {
  vault: uiText("Всё хранилище"),
  direction: uiText("Направление"),
  project: uiText("Проект")
};

export function scopeLabel(data, item) {
  if (item.scope === "vault") return scopeNames.vault;
  const list = item.scope === "project" ? data.projects : data.directions;
  const record = list.find(entry => entry.id === item.scope_id);
  return [scopeNames[item.scope], record?.title || item.scope_id].join(" · ");
}

export function valueLabel(item) {
  if (item.key === "glossary.term") return item.term + " — " + item.value;
  if (item.key === "workflow.steps") return item.value;
  return values[item.value] || "—";
}

export function example(item) {
  if (item.key === "workflow.steps") return item.steps?.map(step => steps[step]).join(" → ");
  if (item.key === "glossary.term") return valueLabel(item);
  return examples[item.value];
}

export function dateTime(utc) {
  return new Date(utc).toLocaleString(uiLocale, {dateStyle:"medium", timeStyle:"short"});
}

export function describeError(error) {
  const messages = {
    invalid_fields: uiText("Проверьте поля и обновите панель, если версия изменилась."),
    invalid_scope: uiText("Выберите существующее направление или проект."),
    invalid_value: uiText("Проверьте значение. Уберите ссылки, команды и личные данные."),
    invalid_date: uiText("Укажите будущую дату окончания."),
    invalid_transition: uiText("Это действие больше недоступно. Обновите список."),
    stale_revision: uiText("Данные изменились. Обновите список и сравните версии."),
    conflict: uiText("В этой области есть конфликт. Сверьте версии перед заменой."),
    damaged: uiText("Не удалось сверить файлы настроек. Откройте проверку хранилища."),
    disabled: uiText("Включите нужный режим в настройках персонализации."),
    duplicate: uiText("Такой вариант уже есть. Проверьте текущие настройки."),
    queue_full: uiText("Сначала разберите предложения во Входящих."),
    invalid_steps: uiText("Сверьте порядок проверок в сценарии."),
    alias_exists: uiText("Это имя уже есть у проекта. Используйте его псевдоним."),
    missing: uiText("Запись не найдена. Обновите список."),
    review_required: uiText("Срок просмотра истёк. Сверьте изменение заново.")
  };
  return Object.hasOwn(messages, error.message) ? messages[error.message] : error.message;
}
