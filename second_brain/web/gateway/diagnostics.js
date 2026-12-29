import {uiText} from "../shared/i18n.js";
import {node} from "../shared/dom.js";

const statusLabels = new Map([
  ["direct", uiText("Есть прямое подключение к Second Brain. Для локального CLI оно не требуется.")],
  ["legacy", uiText("Старый профиль с доступом к хранилищу. Нужен отдельный профиль внешних источников.")],
  ["stale", uiText("Устаревшая ревизия. Сверьте профиль внешних источников.")],
  ["gateway", uiText("Ревизия Gateway совпадает")],
  ["absent", uiText("В проекте нет подключения Gateway. Для локальной работы достаточно CLI.")],
  ["unchecked", uiText("Нужна ручная проверка")]
]);

const isolationLabels = new Map([
  ["separate_project", uiText("Изоляция: отдельный проект")],
  ["isolated_subagent", uiText("Изоляция: изолированный субагент")],
  ["role_subagent", uiText("Изоляция: ролевой субагент")],
  ["shared_workspace_subagent", uiText("Изоляция: субагент в общем пространстве")],
  ["none", uiText("Изоляция: нет")],
  ["mixed", uiText("Изоляция: смешанная")]
]);

const revisionStateLabels = new Map([
  ["match", uiText("ревизия совпадает")],
  ["stale", uiText("ревизия устарела")],
  ["unknown", uiText("ревизия неизвестна")]
]);

const bindingStateLabels = new Map([
  ["gateway", uiText("подключён Gateway")],
  ["direct", uiText("прямой доступ")],
  ["legacy", uiText("старый профиль")],
  ["stale", uiText("устарел")],
  ["unchecked", uiText("нужна проверка")],
  ["absent", uiText("отсутствует")]
]);

const scopeLabels = new Map([
  ["project", uiText("область: проект")],
  ["agent", uiText("область: агент")],
  ["user", uiText("область: пользователь")]
]);

const warningLabels = new Map([
  ["shared_parent_permissions", uiText("Субагент наследует права родительского сеанса клиента.")],
  ["unprotected_main_window", uiText("Основное окно клиента не защищено от прямого вызова или расширения прав.")],
  ["files_only", uiText("Проверены только конфигурационные файлы; живая сессия клиента не проверялась.")],
  ["hook_fallback_risk", uiText("Защита опирается на перехватчик (hook); возможен обход при отключении перехватчиков.")],
  ["unverified_client", uiText("Изоляция этого клиента не подтверждена в живом сеансе.")]
]);

const warningStates = new Set(["stale", "direct", "legacy", "unchecked"]);

function installStatusBanner(result) {
  const onPath = Boolean(result?.onPath);
  const foundInUserBin = Boolean(result?.foundInUserBin);
  if (onPath) {
    return node(
      "p",
      "gateway-install-status is-ok",
      uiText("Команда Gateway доступна в PATH панели. Проверка установки не подтверждает права источника или подключение.")
    );
  }
  if (foundInUserBin) {
    return node(
      "p",
      "gateway-install-status is-warn gateway-warning",
      uiText("Команда Gateway найдена в пользовательском каталоге bin, но отсутствует в PATH панели. Настройте PATH или укажите полный путь; наличие файла не подтверждает права источника или подключение.")
    );
  }
  return node(
    "p",
    "gateway-install-status is-missing gateway-warning",
    uiText("Команда Gateway не найдена в PATH панели и пользовательском каталоге bin. Укажите полный путь, добавьте в PATH или установите Gateway в окружение Python 3.11+. Проверка установки не подтверждает права источника или подключение.")
  );
}

function isolationTone(isolation, status) {
  if (isolation === "separate_project" || isolation === "isolated_subagent") return "is-ok";
  if (isolation === "mixed") return "is-danger";
  if (isolation === "role_subagent" || isolation === "shared_workspace_subagent") return "is-warn";
  if (isolation === "none") return status === "absent" ? "is-muted" : "is-warn";
  return "is-muted";
}

function renderBindingRow(binding) {
  const item = node("li", "gateway-binding-row");
  const identity = node("span", "gateway-binding-id");
  const hasEnv = typeof binding?.environment === "string" && binding.environment.length > 0;
  const hasName = typeof binding?.name === "string" && binding.name.length > 0;
  if (hasEnv) identity.append(node("strong", "", binding.environment));
  if (hasName) identity.append(node("code", "", binding.name));
  if (!hasEnv && !hasName) identity.append(node("span", "gateway-warning", uiText("Некорректная привязка")));
  item.append(identity);

  const metaParts = [];
  if (bindingStateLabels.has(binding?.state)) metaParts.push(bindingStateLabels.get(binding.state));
  if (revisionStateLabels.has(binding?.revisionState)) metaParts.push(revisionStateLabels.get(binding.revisionState));
  if (scopeLabels.has(binding?.scope)) metaParts.push(scopeLabels.get(binding.scope));
  if (metaParts.length) item.append(node("span", "gateway-binding-meta muted", metaParts.join(" · ")));
  return item;
}

function renderClientCard(clientName, entry) {
  const status = typeof entry?.status === "string" ? entry.status : "unchecked";
  const card = node("article", "gateway-client-card");
  const head = node("header", "gateway-client-head");
  head.append(node("strong", "", clientName));
  const badges = node("div", "gateway-client-badges");
  if (typeof entry?.isolation === "string" && isolationLabels.has(entry.isolation)) {
    badges.append(node("span", "gateway-pill " + isolationTone(entry.isolation, status), isolationLabels.get(entry.isolation)));
  }
  if (badges.childNodes.length) head.append(badges);
  card.append(head);

  const statusText = statusLabels.get(status) ?? statusLabels.get("unchecked");
  card.append(node("p", warningStates.has(status) ? "gateway-client-status gateway-warning" : "gateway-client-status", statusText));

  if (entry?.verification === "files_only") {
    card.append(node(
      "p",
      "gateway-verification-note muted",
      uiText("Проверка только по файлам: живые права сеанса клиента не подтверждены.")
    ));
  }

  if (Array.isArray(entry?.bindings) && entry.bindings.length) {
    const bindingsBox = node("div", "gateway-bindings-group");
    bindingsBox.append(node("p", "gateway-bindings-label muted", uiText("Привязки клиента")));
    const list = node("ul", "gateway-bindings");
    for (const binding of entry.bindings) {
      if (binding && typeof binding === "object") list.append(renderBindingRow(binding));
    }
    if (list.childNodes.length) {
      bindingsBox.append(list);
      card.append(bindingsBox);
    }
  }

  if (Array.isArray(entry?.warnings) && entry.warnings.length) {
    const list = node("ul", "gateway-client-warnings");
    for (const code of new Set(entry.warnings)) {
      const message = warningLabels.get(code) ?? uiText("Обнаружено предупреждение безопасности.");
      list.append(node("li", "gateway-warning", message));
    }
    if (list.childNodes.length) card.append(list);
  }

  return card;
}

function renderLegacyRow(clientName, state) {
  const status = typeof state === "string" ? state : "unchecked";
  const row = node("p", warningStates.has(status) ? "gateway-warning" : "");
  row.append(node("strong", "", clientName + " · "), statusLabels.get(status) ?? statusLabels.get("unchecked"));
  return row;
}

/**
 * Render offline gateway installation and client diagnostics.
 * Supports both new (`foundInUserBin`, `clients`) and legacy (`onPath`, `project`) payloads.
 * @param {Record<string, any>} result
 * @returns {HTMLElement}
 */
export function renderDiagnostics(result) {
  const block = node("section", "gateway-checks");
  block.append(installStatusBanner(result));

  const clients = result?.clients && typeof result.clients === "object" ? result.clients : null;
  const project = result?.project && typeof result.project === "object" ? result.project : {};
  const hasRichClients = Boolean(clients && Object.keys(clients).length);

  if (hasRichClients) {
    const list = node("div", "gateway-client-list");
    const seen = new Set();
    for (const [clientName, entry] of Object.entries(clients)) {
      seen.add(clientName);
      if (entry && typeof entry === "object") {
        list.append(renderClientCard(clientName, entry));
      } else {
        list.append(renderLegacyRow(clientName, project[clientName]));
      }
    }
    for (const [clientName, state] of Object.entries(project)) {
      if (!seen.has(clientName)) list.append(renderLegacyRow(clientName, state));
    }
    block.append(list);
  } else {
    for (const [clientName, state] of Object.entries(project)) {
      block.append(renderLegacyRow(clientName, state));
    }
  }

  block.append(node(
    "p",
    "muted",
    uiText("Проверены только файлы проекта в хранилище. Отдельно сверьте серверы, плагины и права в клиенте для расследований.")
  ));
  return block;
}
