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

export async function showVaultCheck(view, params, {node, link, button, section, api, pageHead, counted, openSource, rerun, pin}) {
  const pageSize = 10;
  const requested = Number(params.get("offset"));
  const offset = Number.isSafeInteger(requested) && requested > 0 ? requested : 0;
  const snapshot = params.get("snapshot") || "new";
  view.append(pageHead(uiText("Хранилище"), uiText("Проверка целостности"), button(uiText("Проверить снова"), "button button-secondary", rerun),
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
  view.append(panel);
}
