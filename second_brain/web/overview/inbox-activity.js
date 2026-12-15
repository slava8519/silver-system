import {uiText} from "../shared/i18n.js";
import {formatUtcDate} from "../shared/date-format.js";
import {renderShowMore} from "../shared/pager.js";
const kinds = {
  meeting: [uiText("Созвоны"), uiText("Созвон")], report: [uiText("Отчёты"), uiText("Отчёт")], thread: [uiText("Треды"), uiText("Тред")],
  recipe: [uiText("Рецепты"), uiText("Рецепт")], image: [uiText("Изображения"), uiText("Изображение")],
  attachment: [uiText("Вложения"), uiText("Вложение")], other: [uiText("Другие материалы"), uiText("Материал")]
};
const displayDate = value => formatUtcDate(value, "long");

export async function mountInboxActivity(panel, {node, link, button, option, notice, api}) {
  const head = node("div", "arrival-head");
  const filter = node("select", "arrival-filter");
  filter.setAttribute("aria-label", uiText("Вид входящих"));
  filter.append(option("", uiText("Все материалы")), ...Object.entries(kinds).map(([id, [label]]) => option(id, label)));
  head.append(panel.firstElementChild, filter);
  const latest = node("p", "arrival-latest");
  const list = node("div", "arrival-days");
  const feedback = node("div");
  feedback.setAttribute("role", "status");
  let offset = 0;
  let generation = 0;
  const more = renderShowMore({
    label: uiText("Предыдущие дни"),
    className: "arrival-more pager-more",
    hidden: true,
    onClick: () => load(),
    buttonFn: button
  });
  panel.append(head, latest, list, feedback, more);

  function source(item) {
    const name = item.href ? link(item.title, item.href, "text-link") : node("span", "", item.title);
    if (item.path) name.title = item.path;
    if (item.href?.startsWith("/attachment/")) name.download = "";
    return name;
  }

  function dayRow(day, kind) {
    const row = node("details", "arrival-day");
    const summary = node("summary");
    const title = node("strong", "", day.day ? displayDate(day.day) : uiText("Дата поступления неизвестна"));
    const counts = Object.entries(day.kinds).map(([id, n]) => kinds[id][0] + " · " + n);
    summary.append(title, node("span", "arrival-kinds", counts.join("   /   ")));
    summary.append(node("span", "arrival-example", day.example));
    const items = node("ul", "arrival-items");
    const errorBox = node("div");
    let shown = 0;
    const next = renderShowMore({
      label: uiText("Ещё материалы"),
      className: "arrival-more pager-more",
      hidden: true,
      onClick: () => loadItems(),
      buttonFn: button
    });
    row.append(summary, items, errorBox, next);
    let loading = false;
    async function loadItems() {
      if (loading) return;
      loading = true;
      next.disabled = true;
      items.setAttribute("aria-busy", "true");
      try {
        const page = await api("inbox/arrivals?" + new URLSearchParams({
          kind, day: day.day || "undated", offset: String(shown), limit: "10"
        }));
        if (!row.isConnected) return;
        errorBox.replaceChildren();
        for (const item of page.items) {
          const entry = node("li");
          const label = kinds[item.kind][1] + (item.meetingDate ? " · " + displayDate(item.meetingDate) : "");
          entry.append(source(item), node("small", "", label));
          if (!item.href && item.path) entry.append(node("code", "record-path", item.path));
          items.append(entry);
        }
        shown += page.items.length;
        next.textContent = uiText("Ещё материалы");
        next.hidden = !page.truncated;
      } catch (error) {
        errorBox.replaceChildren(notice(error.message));
        next.textContent = uiText("Повторить");
        next.hidden = false;
      } finally {
        next.disabled = false;
        loading = false;
        items.removeAttribute("aria-busy");
      }
    }
    row.addEventListener("toggle", () => { if (row.open && !shown) loadItems(); });
    return row;
  }

  async function load() {
    const current = generation;
    const kind = filter.value;
    more.disabled = true;
    list.setAttribute("aria-busy", "true");
    try {
      const page = await api("inbox/arrivals?" + new URLSearchParams({kind, offset: String(offset), limit: "3"}));
      if (!panel.isConnected || current !== generation) return;
      feedback.replaceChildren();
      if (!offset && page.latestMeeting) {
        const item = page.latestMeeting;
        latest.append(uiText("Последняя встреча с известной датой · "), node("strong", "", displayDate(item.meetingDate)), " · ", source(item));
      }
      list.append(...page.items.map(day => dayRow(day, kind)));
      offset += page.items.length;
      if (!page.total) feedback.append(node("p", "empty-state", kind ? uiText("Входящих этого вида пока нет.") : uiText("Материалов пока нет.")),
        link(uiText("Открыть входящие"), "#inbox", "text-link"));
      more.textContent = uiText("Предыдущие дни");
      more.hidden = !page.truncated;
    } catch (error) {
      if (current !== generation) return;
      feedback.replaceChildren(notice(error.message));
      more.textContent = uiText("Повторить загрузку");
      more.hidden = false;
    } finally {
      if (current === generation) {
        more.disabled = false;
        list.removeAttribute("aria-busy");
      }
    }
  }

  filter.addEventListener("change", () => {
    ++generation;
    offset = 0;
    list.replaceChildren();
    latest.replaceChildren();
    feedback.replaceChildren();
    more.hidden = true;
    load();
  });
  await load();
}
