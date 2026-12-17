import {uiText} from "../shared/i18n.js";
import {dateText} from "./gantt-axis.js";
import {inspectorText} from "./gantt-detail-text.js";

export function eventCard(ui, item, {path, markdownLink, evidence, authorText, selectMember = null, onEditEvent = null}) {
  const {node, button} = ui;
  const card = node("article", "gantt-event");
  const heading = node("div", "gantt-event-head");
  const grouped = item.effects?.length > 1;
  const operation = !grouped && /^(сводка|прогноз|готовность|заметка|старт|план|риск(?: снят)?|зависимость) · /i.exec(item.text);
  if (operation) heading.append(node("strong", "gantt-event-kind", operation[1]));
  const date = node(item.date ? "time" : "span", "gantt-event-date", dateText(item.date));
  if (item.date) date.dateTime = item.date;
  heading.append(date);
  if (selectMember && !grouped) heading.append(button(item.taskTitle, "gantt-action", () => selectMember(item.taskId)));
  const author = authorText(item);
  if (author) heading.append(node("span", "gantt-byline", author));
  if (onEditEvent) heading.append(button(uiText("Исправить"), "gantt-action", event => onEditEvent(item, event.currentTarget)));
  card.append(heading);
  if (grouped) {
    const separateSources = item.effects.some(effect => effect.sources);
    for (const effect of item.effects) {
      card.append(selectMember ? button(effect.taskTitle, "gantt-action", () => selectMember(effect.taskId))
        : node("strong", "", effect.taskTitle));
      card.append(inspectorText(ui, "gantt-event-text", effect.text, effect.taskPath, markdownLink, {eventDate: item.date}));
      if (separateSources) card.append(evidence(effect.sources ? effect : item));
    }
    if (!separateSources) card.append(evidence(item));
    return card;
  }
  const body = inspectorText(ui, "gantt-event-text", item.text.slice(operation?.[0].length || 0),
    path, markdownLink, {journalEntry: !!operation, eventDate: item.date});
  card.append(body, evidence(item));
  return card;
}

export function workEvents(ui, settings) {
  const {node, button, notice} = ui;
  const {load} = settings;
  const section = node("details", "gantt-work-events");
  section.append(node("summary", "", uiText("События вложенных работ")));
  const events = node("div");
  const status = node("div", "gantt-byline");
  status.setAttribute("role", "status");
  let offset = 0, loading = false, loaded = false;
  const more = button(uiText("Показать ещё"), "gantt-action", next);
  more.hidden = true;
  section.append(events, status, more);
  section.addEventListener("toggle", () => {
    if (section.open && !loaded) next();
  });
  section.open = settings.open;

  async function next() {
    if (loading) return;
    loading = true;
    more.disabled = true;
    status.textContent = uiText("Загрузка событий…");
    try {
      const page = await load(offset);
      if (!section.isConnected) return;
      for (const item of page.items) {
        events.append(eventCard(ui, item, {...settings, path: item.taskPath}));
      }
      offset += page.items.length;
      loaded = true;
      status.textContent = page.total ? "" : uiText("У вложенных работ пока нет событий.");
      more.hidden = !page.truncated;
      more.textContent = uiText("Показать ещё");
    } catch (error) {
      if (!section.isConnected) return;
      status.replaceChildren(notice(error.message));
      more.textContent = uiText("Повторить загрузку");
      more.hidden = false;
    } finally {
      loading = false;
      more.disabled = false;
    }
  }
  return section;
}
