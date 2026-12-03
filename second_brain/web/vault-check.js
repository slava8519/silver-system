import {uiLocale, uiText} from "./workspace-language.js";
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
  const status = node("p", "muted", snapshot === "new" ? uiText("Проверяем записи и источники…") : uiText("Открываем результат проверки…"));
  status.setAttribute("role", "status");
  view.append(status);
  let result;
  try {
    result = await api("check?" + new URLSearchParams({snapshot, limit:pageSize, offset}));
  } catch (error) {
    status.textContent = error.message;
    return;
  }
  function pageURL(index) {
    const query = new URLSearchParams();
    if (result.snapshot) query.set("snapshot", result.snapshot);
    if (index) query.set("offset", index);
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
    panel.append(node("p", "muted", uiText("На этой странице замечаний нет.")));
  }
  const controls = node("nav", "work-tools batch-pager");
  controls.setAttribute("aria-label", uiText("Страницы проверки"));
  if (offset) controls.append(link(uiText("К началу"), pageURL(0), "text-link"));
  if (offset > pageSize) controls.append(link(uiText("Назад"), pageURL(offset - pageSize), "text-link"));
  if (items.length) controls.append(node("span", "muted", (offset + 1) + "–" + (offset + items.length) + uiText(" из ") + total));
  if (truncated) controls.append(link(uiText("Дальше"), pageURL(offset + items.length), "text-link"));
  panel.append(controls);
  view.append(panel);
}
