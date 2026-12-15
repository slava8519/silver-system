import {uiText} from "../shared/i18n.js";
import {formatUtcDate} from "../shared/date-format.js";
import {renderShowMore} from "../shared/pager.js";

function sourceLink(ui, entry) {
  const source = entry.source;
  if (!source?.href) return null;
  const a = ui.link(uiText("Источник"), source.href, "direction-source");
  const location = source.path + (source.line ? uiText(" · строка ") + source.line : "");
  a.title = location;
  a.setAttribute("aria-label", uiText("Источник · ") + location);
  return a;
}

function directionCard(ui, area) {
  const {node, link, recordURL, counted} = ui;
  const card = node("article", "direction-state-card");
  const header = node("header", "direction-state-card-head");
  const heading = node("h3", "direction-name");
  const open = link(area.title, recordURL(area.id), "direction-open");
  const arrow = node("span", "direction-arrow", "→");
  arrow.setAttribute("aria-hidden", "true");
  open.append(arrow);
  heading.append(open);
  header.append(heading);
  const counts = [];
  if (area.projectCount) counts.push(counted(area.projectCount, [uiText("проект"), uiText("проекта"), uiText("проектов")]));
  if (area.taskCount) counts.push(counted(area.taskCount, [uiText("работа"), uiText("работы"), uiText("работ")]));
  if (area.deskCount) counts.push(area.deskCount + uiText(" на столе"));
  if (counts.length) header.append(node("span", "direction-counts", counts.join(" · ")));
  card.append(header);

  const briefs = area.briefs;
  if (!briefs.length && !area.latest && !area.hasUndated && !area.deskCount) {
    card.append(node("p", "empty-state direction-empty", uiText("Сводка и события пока не записаны.")));
    return card;
  }
  const summary = node("div", "direction-summary");
  const isDescription = briefs.length === 1 && briefs[0].kind === "description";
  const labelText = area.briefTotal > briefs.length ? uiText("Коротко · ") + briefs.length + uiText(" из ") + area.briefTotal : uiText("Коротко");
  summary.append(node("h4", "direction-label", isDescription ? uiText("О направлении") : labelText));
  for (const entry of briefs) {
    const line = node("p", "direction-fact");
    if (entry.record.id !== area.id) {
      const name = entry.source?.href
        ? link(entry.record.title, entry.source.href, "direction-origin")
        : node("strong", "direction-origin", entry.record.title);
      if (entry.source) name.title = entry.source.path + uiText(" · строка ") + entry.source.line;
      line.append(name, " — ");
    }
    line.append(entry.text);
    if (entry.record.id === area.id) {
      const source = sourceLink(ui, entry);
      if (source) line.append(" ", source);
    }
    if (!entry.source) line.append(" ", node("small", "direction-source-note", uiText("Источник недоступен")));
    summary.append(line);
  }
  if (!briefs.length) summary.append(node("p", "empty-state direction-empty", uiText("Сводка пока не записана.")));
  card.append(summary);

  const event = area.latest;
  const history = node("div", "direction-latest");
  const label = node("div", "direction-event-head");
  const headingText = area.sameDayTotal ? uiText("События за последнюю дату")
    : area.hasUndated && event?.date ? uiText("Последнее по дате") : uiText("Последнее событие");
  label.append(node("h4", "direction-label", headingText));
  if (event?.date) {
    const stamp = node("time", "direction-date", formatUtcDate(event.date, "short"));
    stamp.dateTime = event.date;
    label.append(stamp);
  } else if (event) label.append(node("span", "direction-date", uiText("Дата не указана")));
  history.append(label);
  if (event) {
    const entries = [event, ...(area.sameDay || [])];
    for (const entry of entries) {
      history.append(node("p", "direction-event-text", entry.text));
      const origin = node("div", "direction-evidence");
      if (entry.record.id !== area.id) origin.append(node("span", "", entry.record.title));
      const source = sourceLink(ui, entry);
      if (source) origin.append(source);
      if (origin.childElementCount) history.append(origin);
    }
    if (area.sameDayTotal + 1 > entries.length)
      history.append(node("p", "empty-state direction-empty", `${uiText("Показано ")}${entries.length}${uiText(" из ")}${area.sameDayTotal + 1}${uiText(" событий за дату.")}`));
  } else {
    history.append(node("p", "empty-state direction-empty", area.hasUndated
      ? uiText("У событий нет дат. Определить последнее пока нельзя.") : uiText("События пока не записаны.")));
  }
  card.append(history);
  return card;
}

export async function mountDirectionStates(panel, ui) {
  const {node, link, button, notice, api} = ui;
  const title = node("div", "direction-section");
  const list = node("div", "direction-state-list");
  const feedback = node("div", "direction-feedback");
  let offset = 0;
  const more = renderShowMore({
    label: uiText("Показать ещё"),
    className: "button button-secondary pager-more",
    hidden: true,
    onClick: () => load(true),
    buttonFn: button
  });
  title.append(list, feedback, more);
  panel.append(title);
  async function load(extend) {
    more.disabled = true;
    list.setAttribute("aria-busy", "true");
    feedback.replaceChildren();
    if (!offset) feedback.append(node("p", "loading-state direction-empty", uiText("Загружаем направления…")));
    try {
      const page = await api("direction-states?" + new URLSearchParams({offset: String(offset), limit: "5"}));
      if (!panel.isConnected) return;
      const cards = page.items.map(area => directionCard(ui, area));
      list.append(...cards);
      offset += cards.length;
      feedback.replaceChildren();
      if (!page.total) {
        feedback.append(node("p", "empty-state direction-empty", uiText("В хранилище пока нет направлений.")),
          link(uiText("Создать направление"), "#new/direction", "text-link"));
      }
      more.textContent = uiText("Показать ещё");
      more.hidden = !page.truncated;
      if (extend && cards.length) cards[0].querySelector("h3 a").focus();
    } catch (error) {
      feedback.replaceChildren(notice(error.message));
      more.textContent = uiText("Повторить загрузку");
      more.hidden = false;
    } finally {
      list.removeAttribute("aria-busy");
      more.disabled = false;
    }
  }
  await load(false);
}
