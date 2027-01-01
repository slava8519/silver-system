import {uiText} from "../shared/i18n.js";
import {formatMediumDateTime} from "../shared/date-format.js";

export {formatMediumDateTime as formatContextDateTime};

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
  forgotten: uiText("Забыто"),
  configured: uiText("Настроено"),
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
  save_pack: uiText("Установить стартовый пакет"),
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
  accept_edited: uiText("Принять с уточнением"),
  reject: uiText("Отклонить"),
  forget: uiText("Забыть"),
  bulk_forget_proposals: uiText("Забыть выбранные"),
  interactive_apply: uiText("Применение из чата"),
  configure: uiText("Применить режим"),
  propose: uiText("Предложено"),
  scope_broken: uiText("Нарушена область"),
  reconcile_accept: uiText("Принята правка файла"),
  reconcile_return: uiText("Возвращён одобренный снимок"),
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

export function bindingSkillStatusLabel(skillStatus) {
  if (skillStatus === "paused") return uiText("На паузе (навык)");
  if (skillStatus === "revoked") return uiText("Отозван навык");
  if (skillStatus === "needs_review") return uiText("Требует сверки (навык)");
  return uiText("Недоступен навык");
}

export function mergeTargetTitles(map, serverTitles) {
  if (!serverTitles || typeof serverTitles !== "object") return map;
  const entries = serverTitles instanceof Map ? serverTitles.entries() : Object.entries(serverTitles);
  if (map instanceof Map) {
    for (const [k, v] of entries) {
      if (typeof v === "string" && v) map.set(k, v);
    }
    return map;
  }
  if (map && typeof map === "object") {
    for (const [k, v] of entries) {
      if (typeof v === "string" && v) map[k] = v;
    }
  }
  return map;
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
  if (typeof error?.payload?.message === "string" && error.payload.message.trim()) {
    return error.payload.message;
  }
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
    layer0_failed: uiText("Навык не прошёл базовый линтер формата skill-spec/v2."),
    body_hash_mismatch: uiText("Контрольная сумма текста навыка не совпала с паспортом гейта."),
    gate_threshold_not_met: uiText("Показатели качества гейта ниже минимального порога."),
    zero_net_lift: uiText("Слепой A/B-прогон не показал прироста: навык избыточен."),
    background_mode_forbidden: uiText("Прямое применение навыков запрещено в фоновом режиме."),
    interactive_disabled: uiText("Прямое применение навыков из чата отключено в настройках."),
  };
  if (Object.hasOwn(messages, code)) return messages[code];
  if (error?.payload?.error && typeof error.payload.error === "string") return error.payload.error;
  if (error?.status === 403) return uiText("Действие доступно только в авторизованной сессии владельца.");
  if (error?.status === 409) return uiText("Конфликт изменений. Обновите состояние и повторите проверку.");
  if (error?.status === 400) return uiText("Некорректные параметры запроса.");
  return error?.message || uiText("Не удалось выполнить запрос.");
}

export function buildSaveSkillPayload({id = null, revision = null, title, body, specVersion = ""}) {
  const skill = {title: String(title || "").trim(), body: String(body || "").replace(/\r\n?/g, "\n").replace(/\n+$/, "")};
  if (id) skill.id = id;
  if (id && revision) skill.revision = revision;
  if (specVersion) skill.specVersion = String(specVersion);
  return {action: "save_skill", skill};
}

export function buildSaveBindingPayload({
  id = null, revision = null, skillId, target, coverage = "self", operations = ["*"],
  purpose = "owner", match = "always", condition = "", whenNot = "", group = "", order = 100, validUntil = null,
}) {
  const cleanOps = operations.includes("*") ? ["*"] : [...new Set(operations)].sort();
  const binding = {
    skillId,
    target,
    coverage,
    operations: cleanOps,
    purpose,
    match,
    order: Number.isFinite(Number(order)) ? Math.trunc(Number(order)) : 100,
  };
  if (id) binding.id = id;
  if (id && revision) binding.revision = revision;
  if (match === "when") {
    binding.condition = String(condition || "").trim();
    const cleanWhenNot = String(whenNot || "").trim();
    if (cleanWhenNot) binding.whenNot = cleanWhenNot;
  }
  const cleanGroup = String(group || "").trim();
  if (cleanGroup) binding.group = cleanGroup;
  if (validUntil) binding.validUntil = validUntil;
  return {action: "save_binding", binding};
}

export function buildSavePairPayload({skill, binding}) {
  const {skillId: _sid, id: _bid, revision: _brev, ...bindingRest} = buildSaveBindingPayload({
    ...binding, skillId: "00000000-0000-4000-8000-000000000000",
  }).binding;
  const cleanSkill = buildSaveSkillPayload(skill).skill;
  delete cleanSkill.id;
  delete cleanSkill.revision;
  return {action: "save_pair", skill: cleanSkill, binding: bindingRest};
}

export function buildForkPayload({bindingId, title, body}) {
  const cleanSkill = buildSaveSkillPayload({title, body}).skill;
  return {action: "fork", id: bindingId, skill: cleanSkill};
}

export function initEditorBaseSnapshot(mode, opts) {
  if (mode === "save_skill" && opts.skill) return {title: opts.skill.title || "", body: opts.skill.body ?? ""};
  if (mode === "save_binding" && opts.binding) {
    const b = opts.binding;
    return {
      skillId: b.skillId || "", target: b.target || null, coverage: b.coverage || "self",
      operations: Array.isArray(b.operations) ? [...b.operations] : ["*"], purpose: b.purpose || "owner",
      match: b.match || "when", condition: b.condition || "", whenNot: b.whenNot || "", group: b.group || "", order: b.order ?? 100, validUntil: b.validUntil ?? null,
    };
  }
  return null;
}

export function buildEditorPayload(mode, opts, st) {
  if (mode === "save_pair") return buildSavePairPayload({skill: st.skillSection.read(), binding: st.bindingCtl.read()});
  if (mode === "save_skill") return buildSaveSkillPayload({id: opts.skill?.id, revision: st.recordRevision || opts.skill?.revision, ...st.skillSection.read()});
  if (mode === "save_binding") return buildSaveBindingPayload({id: opts.binding?.id, revision: st.recordRevision || opts.binding?.revision, ...st.bindingCtl.read()});
  if (mode === "fork") return buildForkPayload({bindingId: opts.binding.id, ...st.skillSection.read()});
  if (mode === "configure") {
    const p = {action: "configure", enabled: Boolean(opts.enabled), proposals: Boolean(opts.proposals)};
    if (opts.allowInteractiveSkills !== undefined) p.allowInteractiveSkills = Boolean(opts.allowInteractiveSkills);
    return p;
  }
  if (mode === "bulk_forget_proposals") return {action: "bulk_forget_proposals", ids: Array.isArray(opts.ids) ? opts.ids : []};
  if (mode === "restore") {
    const p = {action: "restore", id: opts.id, version: opts.version};
    const r = st.restoreState?.read();
    if (r?.clear) p.validUntil = null;
    else if (r?.validUntil) p.validUntil = r.validUntil;
    return p;
  }
  if (mode === "reconcile") return {action: "reconcile", id: opts.id, mode: st.readReconcileMode ? st.readReconcileMode() : opts.reconcileMode};
  if (mode === "accept_edit") {
    const sub = st.acceptMeta?.subAction;
    const change = sub === "save_pair"
      ? buildSavePairPayload({skill: st.skillSection.read(), binding: st.bindingCtl.read()})
      : sub === "save_skill"
        ? buildSaveSkillPayload({id: st.acceptMeta.skillId, revision: st.acceptMeta.skillRev, ...st.skillSection.read()})
        : buildSaveBindingPayload({id: st.acceptMeta.bindingId, revision: st.acceptMeta.bindingRev, ...st.bindingCtl.read()});
    return {action: "accept", id: opts.id, change};
  }
  return {action: mode, id: opts.id};
}

export function collectExistingGroups(items = []) {
  const seen = new Set();
  for (const item of items) {
    if (item?.group && typeof item.group === "string" && item.group.trim()) seen.add(item.group.trim());
  }
  return [...seen].sort((a, b) => a.localeCompare(b));
}

export function consequenceText(mode, opts = {}) {
  const map = {
    configure: !opts.enabled
      ? uiText("Все ситуативные навыки и приём предложений из чата остановятся. Сохранённые карточки останутся.")
      : !opts.proposals && !opts.allowInteractiveSkills
        ? uiText("Действующие ситуативные навыки продолжат работать, но новые предложения из чата приниматься не будут.")
        : opts.allowInteractiveSkills
          ? uiText("Ситуативные навыки включены. Узкие owner-навыки (project/direction), прошедшие гейт в чистой сессии, смогут применяться напрямую с записью в журнале операций (ops undo). Область vault, deliverable и tainted-сессии всегда требуют подтверждения в панели.")
          : uiText("Ситуативные навыки и приём предложений из чата будут включены независимо от словаря и расписания."),
    bulk_forget_proposals: uiText("Выбранные предложения ситуативных навыков будут забыты единой операцией (opId), которую можно отменить в журнале операций."),
    pause: opts.kind === "context_skill"
      ? uiText("Навык и все его привязки перестанут применяться, пока вы его не возобновите. Собственный статус каждой привязки сохранится, а более общее правило сможет вступить в силу.")
      : uiText("Эта привязка перестанет применяться для выбранной области. Общий навык и соседние привязки продолжат работать; более общее правило может вступить в силу."),
    resume: opts.kind === "context_skill"
      ? uiText("Навык и его активные привязки снова начнут участвовать в подборе с сохранением текущих версий.")
      : uiText("Эта привязка снова начнёт действовать с сохранением текущей версии."),
    revoke: opts.kind === "context_skill"
      ? uiText("Навык и все его привязки будут отключены с сохранением истории и версий. Вернуть их можно только через восстановление версии навыка.")
      : uiText("Эта привязка будет отключена с сохранением истории и версий. Вернуть её можно только через восстановление версии."),
    forget: opts.kind === "context_skill"
      ? uiText("Навык, все его версии, связанные предложения и все привязки к нему будут удалены без возможности отмены.")
      : uiText("Привязка, её версии и связанные предложения будут удалены. Сам текст навыка сохранится в библиотеке."),
    fork: uiText("Будет создана независимая копия навыка для этой карточки с новым ID. Соседние привязки не изменятся."),
    reconcile: uiText("Сверка зафиксирует выбранное состояние между файлом в Obsidian и одобренной версией."),
    restore: uiText("Выбранный снимок будет восстановлен как новая версия без перезаписи истории."),
    accept: uiText("Предложение будет принято и станет действующей записью после вашей проверки."),
    accept_edit: uiText("Изменённый вариант предложения будет сохранён как действующая запись."),
    reject: uiText("Предложение будет отклонено. Действующие навыки и привязки не изменятся."),
  };
  return map[mode] || "";
}

export const contextEditorTitles = {
  save_pair: () => uiText("Создать навык для карточки"),
  save_pack: () => uiText("Установить стартовый пакет"),
  save_skill: opts => opts.skill ? uiText("Изменить навык во всех местах") : uiText("Новый ситуативный навык"),
  save_binding: opts => opts.binding ? uiText("Изменить связь") : uiText("Привязать существующий навык"),
  fork: () => uiText("Создать копию навыка для карточки"),
  pause: () => uiText("Приостановить запись"),
  resume: () => uiText("Возобновить запись"),
  revoke: () => uiText("Отозвать запись"),
  forget: () => uiText("Забыть запись"),
  bulk_forget_proposals: () => uiText("Забыть выбранные предложения"),
  configure: () => uiText("Изменить режим ситуативных навыков"),
  restore: () => uiText("Восстановить версию"),
  reconcile: () => uiText("Сверка внешней правки"),
  accept: () => uiText("Принять предложение"),
  accept_edit: () => uiText("Уточнить и принять предложение"),
  reject: () => uiText("Отклонить предложение"),
};

export function formatSnapshotSummary(snap, targetTitles) {
  if (!snap) return "—";
  if (typeof snap === "string") return snap;
  if (snap.skill || snap.binding) {
    return [snap.skill && formatSnapshotSummary(snap.skill, targetTitles),
      snap.binding && formatSnapshotSummary(snap.binding, targetTitles)].filter(Boolean).join(" · ");
  }
  const parts = [];
  if (snap.record) parts.push(formatSnapshotSummary(snap.record, targetTitles));
  if (Array.isArray(snap.records) && snap.records.length) {
    parts.push(snap.records.map(r => formatSnapshotSummary(r, targetTitles)).join("; "));
  }
  if (snap.title) parts.push(snap.title);
  else if (snap.skillId) parts.push(snap.skillId);
  const recordsShareStatus = Array.isArray(snap.records) && snap.records.length > 0 && snap.records.every(r => r?.status === snap.status);
  if (snap.status && !recordsShareStatus) parts.push(contextStatuses[snap.status] || snap.status);
  if (snap.version != null && !snap.record) parts.push(`v${snap.version}`);
  if (snap.target) parts.push(buildTargetLabel(snap.target, targetTitles));
  if (snap.match) parts.push(snap.match === "always" ? contextMatches.always : snap.condition || contextMatches.when);
  if (snap.whenNot) parts.push(`${uiText("Не применять")}: ${snap.whenNot}`);
  if (snap.specVersion) parts.push(String(snap.specVersion));
  if (snap.coverage) parts.push(contextCoverages[snap.coverage] || snap.coverage);
  if (Array.isArray(snap.operations) && snap.operations.length) parts.push(formatOperationsLabel(snap.operations));
  if (snap.purpose) parts.push(contextPurposes[snap.purpose] || snap.purpose);
  if (snap.group) parts.push(`${uiText("Группа правил")}: ${snap.group}`);
  if (snap.order != null) parts.push(`${uiText("Порядок")}: ${snap.order}`);
  if (snap.validUntil) parts.push(`${uiText("До ")}${formatMediumDateTime(snap.validUntil)}`);
  if (snap.brokenScope) parts.push(contextActions.scope_broken);
  if (snap.enabled !== undefined) parts.push(`${uiText("Навыки")}: ${snap.enabled ? uiText("Вкл") : uiText("Выкл")}`);
  if (snap.proposals !== undefined) parts.push(`${uiText("Предложения")}: ${snap.proposals ? uiText("Вкл") : uiText("Выкл")}`);
  if (snap.allowInteractiveSkills !== undefined) {
    parts.push(`${uiText("Прямое применение из чата")}: ${snap.allowInteractiveSkills ? uiText("Вкл") : uiText("Выкл")}`);
  }
  if (snap.body) parts.push(snap.body);
  return parts.join(" · ") || JSON.stringify(snap);
}
