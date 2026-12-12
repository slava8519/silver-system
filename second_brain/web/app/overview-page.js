import {uiText} from "../shared/i18n.js";
import {button, counted, link, node, notice, option, pageHead, recordURL, section} from "../shared/dom.js";
import {newLink, showCatalogWarnings, typeNames} from "./records-page.js";
import {mountDirectionStates} from "../overview/direction-states.js";
import {mountInboxActivity} from "../overview/inbox-activity.js";
import {renderOverviewAttention} from "../overview/overview-attention.js";
import {renderOverviewCommands} from "../overview/overview-commands.js";
import {renderOverviewFolders} from "../overview/overview-folders.js";

const overviewTitle = uiText("Обзор хранилища");

export async function overviewPage(main, {data, directions, api, render}) {
  main.append(pageHead(data.name, overviewTitle, link(uiText("Проверить хранилище"), "#check", "button button-secondary"),
    button(uiText("Обновить обзор"), "button button-secondary", render), newLink()));
  showCatalogWarnings(main, data);
  const stats = node("nav", "work-stats");
  stats.setAttribute("aria-label", uiText("Состав хранилища"));
  for (const [type, caption] of [["direction", uiText("Направления")], ["project", uiText("Проекты")], ["note", uiText("Заметки")], ["person", uiText("Люди")]]) {
    const href = type === "person" ? "#people" : "#records?type=" + type;
    const count = type === "person" ? data.peopleCount : data.records.filter(r => r.type === type).length;
    const metric = link("", href, "work-stat");
    metric.append(node("span", "metric-name", caption), node("strong", "metric-count", count));
    stats.append(metric);
  }

  const layout = node("div", "overview-layout");
  const primary = node("div", "overview-primary");
  const arrivals = section(uiText("Последние входящие"), "work-panel inbox-activity");
  const states = node("details", "work-panel overview-states");
  const stateSummary = node("summary", "work-heading", uiText("Состояние направлений"));
  stateSummary.append(node("span", "overview-total", directions.length));
  states.append(stateSummary);
  states.addEventListener("toggle", () => {
    if (states.open && states.childElementCount === 1) {
      mountDirectionStates(states, {node, link, button, notice, api, recordURL, counted});
    }
  });
  const sidebar = node("div", "overview-sidebar");
  const commandsFold = node("details", "work-panel overview-commands-fold");
  const analysis = node("div", "work-tools");
  analysis.append(link(uiText("Окружения"), "#records?type=note&view=environments", "text-link"),
    link(uiText("Сравнить записи"), "#records?view=compare", "text-link"));
  commandsFold.append(node("summary", "", uiText("Запросы для чата")), analysis, renderOverviewCommands({node, button}, data.root));
  sidebar.append(renderOverviewAttention({node, link}, api), commandsFold, renderOverviewFolders({node, counted}, data.folders));
  primary.append(arrivals, states);
  layout.append(primary, sidebar);
  main.append(stats, layout);
  await mountInboxActivity(arrivals, {node, link, button, option, notice, api});
}
