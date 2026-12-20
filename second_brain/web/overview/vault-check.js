import {uiLocale, uiText} from "../shared/i18n.js";
import {renderPager} from "../shared/pager.js";
export function checkSummary(result, counted) {
  const issues = counted(result.issues.total, [uiText("замечание"), uiText("замечания"), uiText("замечаний")]);
  if (result.status === "incomplete") return uiText("Проверка завершена частично. Зафиксировано ") + issues + ".";
  if (result.status === "issues") return uiText("Проверка выявила ") + issues + ".";
  return result.scope === "source" ? uiText("Проверка разбора прошла без замечаний.") : uiText("Проверка прошла без замечаний.");
}

export function issueLocation(issue) {
  return issue.path + (issue.line > 0 ? uiText(" · строка ") + issue.line : "");
}

function formatSyncCounter(value, incomplete) {
  if (value === null || value === undefined) return uiText("неизвестно");
  return incomplete && value > 0 ? "≥ " + value : String(value);
}

export function renderSyncSummary(sync, node) {
  const incomplete = sync.complete === false;
  const anomalies = Number(sync.anomalies || 0);
  const uncertain = Number(sync.uncertain || 0);
  const toneClass = incomplete || anomalies > 0 ? "is-warn" : uncertain > 0 ? "is-info" : "is-ok";
  const statusLabel = incomplete
    ? uiText("Сверка связанных файлов: неполный охват")
    : anomalies > 0
      ? uiText("Сверка связанных файлов: найдены расхождения")
      : uncertain > 0
        ? uiText("Сверка связанных файлов: есть неоднозначные связи")
        : uiText("Сверка связанных файлов: расхождений нет");
  const box = node("div", "vault-check-sync " + toneClass);
  box.append(node("p", "vault-check-sync-status", statusLabel));
  const countsText = [
    uiText("Групп расхождений: ") + formatSyncCounter(sync.anomalies, incomplete),
    uiText("Конфликты копий: ") + formatSyncCounter(sync.conflicts, incomplete),
    uiText("Повреждённые файлы: ") + formatSyncCounter(sync.damaged, incomplete),
    uiText("Потерянные пары: ") + formatSyncCounter(sync.orphans, incomplete),
    uiText("Расхождения связей: ") + formatSyncCounter(sync.drift, incomplete),
    uiText("Неоднозначные связи: ") + formatSyncCounter(sync.uncertain, incomplete)
  ].join(" · ");
  box.append(node("p", "vault-check-sync-counts", countsText));
  if (Array.isArray(sync.incompleteFields) && sync.incompleteFields.length) {
    box.append(node("p", "muted vault-check-sync-incomplete", uiText("Неполный охват: ") + sync.incompleteFields.join(", ")));
  }
  return box;
}

function renderCheckWarnings(warnings, {node, button, openSource}) {
  const box = node("div", "vault-check-warnings");
  box.append(node("h3", "attention-subhead", uiText("Предупреждения сверки")));
  const list = node("ol", "vault-check-issues");
  for (const warning of warnings) {
    const item = node("li");
    if (typeof warning === "string") {
      item.append(node("span", "", warning));
    } else {
      item.append(node("span", "", warning.message || ""));
      if (warning.path) item.append(node("code", "record-path", issueLocation(warning)));
      if (openSource && warning.line > 0 && /\.md$/i.test(warning.path || "")) {
        item.append(button(uiText("Открыть в Obsidian"), "intake-action", () => openSource(warning.path, warning.line)));
      }
    }
    list.append(item);
  }
  box.append(list);
  return box;
}

export async function showVaultCheck(view, params, {node, link, button, section, api, pageHead, counted, openSource, rerun, pin}) {
  const pageSize = 10;
  const requested = Number(params.get("offset"));
  const offset = Number.isSafeInteger(requested) && requested > 0 ? requested : 0;
  const snapshot = params.get("snapshot") || "new";
  view.append(pageHead(uiText("Хранилище"), uiText("Проверка целостности"), button(uiText("Проверить снова"), "button button-secondary", rerun),
    link(uiText("Журнал операций"), "#ops", "button button-secondary"),
    link(uiText("К обзору"), "#overview", "text-link")));
  const status = node("p", "loading-state", snapshot === "new" ? uiText("Проверяем записи и источники…") : uiText("Открываем результат проверки…"));
  status.setAttribute("role", "status");
  view.append(status);
  let result;
  try {
    result = await api("check?" + new URLSearchParams({snapshot, limit: String(pageSize), offset: String(offset)}));
  } catch (error) {
    status.textContent = error.message;
    return;
  }
  function pageURL(index) {
    const query = new URLSearchParams();
    if (result.snapshot) query.set("snapshot", result.snapshot);
    if (index) query.set("offset", String(index));
    return result.snapshot || index ? "#check?" + query : "#check";
  }
  if (snapshot === "new" && result.snapshot) pin(pageURL(offset));
  status.textContent = checkSummary(result, counted);
  const panel = section(uiText("Результат проверки"));
  const time = node("time", "muted", uiText("Проверка завершена ") + new Date(result.checkedAt).toLocaleString(uiLocale));
  time.dateTime = result.checkedAt;
  panel.append(time);
  if (result.snapshotWarning) panel.append(node("p", "muted", result.snapshotWarning));
  const {cards, receipts, originals, rules} = result.checked;
  panel.append(node("p", "", [
    counted(cards, [uiText("карточка"), uiText("карточки"), uiText("карточек")]),
    counted(receipts, [uiText("квитанция разбора"), uiText("квитанции разбора"), uiText("квитанций разбора")]),
    counted(originals, [uiText("оригинал"), uiText("оригинала"), uiText("оригиналов")]),
    counted(rules, [uiText("правило направления"), uiText("правила направлений"), uiText("правил направлений")])
  ].join(" · ")));
  if (result.sync && typeof result.sync === "object") {
    panel.append(renderSyncSummary(result.sync, node));
  } else if (result.sync === null && result.scope === "vault") {
    panel.append(node("p", "muted vault-check-sync-legacy", uiText("Снимок создан по прежней схеме без сводки связанных файлов.")));
  }
  const {reportIssues, reportSources, unavailableReportSources, skippedReports} = result.checked;
  if (Number.isInteger(reportIssues)) {
    panel.append(node("p", "", [
      uiText("Выпусков проверено · ") + reportIssues, uiText("Оснований проверено · ") + reportSources,
      uiText("Недоступных оснований · ") + unavailableReportSources, uiText("Неполных проверок выпусков · ") + skippedReports
    ].join("  /  ")));
  }
  const {items, total, truncated} = result.issues;
  if (items.length) {
    const list = node("ol", "vault-check-issues");
    list.start = offset + 1;
    for (const issue of items) {
      const item = node("li");
      item.append(node("span", "", issue.message), node("code", "record-path", issueLocation(issue)));
      if (openSource && issue.line > 0 && /\.md$/i.test(issue.path)) {
        item.append(button(uiText("Открыть в Obsidian"), "intake-action", () => openSource(issue.path, issue.line)));
      }
      list.append(item);
    }
    panel.append(list);
  } else if (offset > 0) {
    panel.append(node("p", "empty-state", uiText("На этой странице замечаний нет.")));
  }
  const controls = renderPager({
    offset,
    limit: pageSize,
    total,
    shown: items.length,
    firstHref: offset ? pageURL(0) : "",
    firstLabel: uiText("К началу"),
    hasPrev: offset > pageSize,
    prevHref: pageURL(offset - pageSize),
    hasNext: truncated,
    nextHref: pageURL(offset + items.length),
    rangeText: items.length ? (offset + 1) + "–" + (offset + items.length) + uiText(" из ") + total : "",
    navClass: "pager",
    buttonClass: "text-link",
    rangeClass: "pager-range",
    ariaLabel: uiText("Страницы проверки"),
    nodeFn: node,
    linkFn: link
  });
  if (controls) panel.append(controls);
  if (Array.isArray(result.warnings) && result.warnings.length) {
    panel.append(renderCheckWarnings(result.warnings, {node, button, openSource}));
  }
  const opFindings = [
    ...(items || []).filter(item => typeof item?.code === "string" && item.code.startsWith("op_log.")),
    ...(Array.isArray(result.warnings) ? result.warnings.filter(w => typeof w?.code === "string" && w.code.startsWith("op_log.")) : [])
  ];
  if (opFindings.length) {
    const opsBox = node("div", "vault-check-ops is-warn");
    opsBox.append(
      node("p", "vault-check-sync-status", uiText("Обнаружены замечания локального журнала операций")),
      link(uiText("Открыть журнал операций"), "#ops", "text-link")
    );
    panel.append(opsBox);
  }
  view.append(panel);
}
