import {uiLocale, uiText} from "../shared/i18n.js";
import {button, counted, link, node, notice, option, recordURL, section} from "../shared/dom.js";
import {icon} from "../shared/icons.js";
import {showCatalogWarnings} from "./records-page.js";
import {mountDirectionStates} from "../overview/direction-states.js";
import {mountInboxActivity} from "../overview/inbox-activity.js";
import {renderOverviewAttention} from "../overview/overview-attention.js";
import {firstSteps, overviewTools, projectShortcuts, overviewComposer} from "../overview/overview-tools.js";

function intro(render) {
  const head = node("header", "overview-intro");
  const copy = node("div");
  const title = node("h1", "work-title", uiText("Обзор хранилища"));
  const refresh = button("", "icon-action refresh-overview", render);
  refresh.title = uiText("Обновить обзор");
  refresh.setAttribute("aria-label", refresh.title);
  refresh.append(icon("refresh", 17));
  const now = new Date();
  const day = new Intl.DateTimeFormat(uiLocale, {weekday:"long", day:"numeric", month:"long", year:"numeric"}).format(now);
  const date = node("time", "overview-date", day.charAt(0).toLocaleUpperCase(uiLocale) + day.slice(1));
  date.dateTime = now.toISOString();
  date.prepend(icon("calendar", 16));
  copy.append(title, refresh, date);
  head.append(copy);
  return head;
}

function inventory(data) {
  const stats = node("nav", "work-stats");
  stats.setAttribute("aria-label", uiText("Состав хранилища"));
  for (const [type, caption] of [["direction", uiText("Направления")], ["project", uiText("Проекты")],
    ["note", uiText("Заметки")], ["person", uiText("Люди")]]) {
    const href = type === "person" ? "#people" : "#records?type=" + type;
    const count = type === "person" ? data.peopleCount : data.records.filter(r => r.type === type).length;
    const metric = link("", href, "work-stat");
    const image = node("span", "metric-icon");
    image.append(icon(type === "person" ? "users" : type, 22));
    metric.append(image, node("strong", "metric-count", count), node("span", "metric-name", caption), icon("arrow-up-right", 16));
    stats.append(metric);
  }
  return stats;
}

function areaSummaries(directions, api) {
  const states = node("details", "work-panel overview-states");
  const title = node("summary", "work-heading", uiText("Состояние направлений"));
  title.prepend(icon("direction"));
  title.append(node("span", "overview-total", directions.length));
  states.append(title);
  states.addEventListener("toggle", () => {
    if (states.open && states.childElementCount === 1) {
      mountDirectionStates(states, {node, link, button, notice, api, recordURL, counted});
    }
  });
  return states;
}

export async function overviewPage(main, {data, directions, api, render, binding}) {
  main.append(intro(render));
  showCatalogWarnings(main, data);
  const layout = node("div", "overview-layout");
  const primary = node("div", "overview-primary");
  const sidebar = node("div", "overview-sidebar");
  const alerts = node("div");
  const arrivals = node("div");
  function refreshFeed() {
    if (!layout.isConnected) return;
    alerts.replaceChildren(renderOverviewAttention({node, link, icon}, api));
    const panel = section(uiText("Последние входящие"), "work-panel inbox-activity");
    panel.firstElementChild.prepend(icon("inbox", 20));
    arrivals.replaceChildren(panel);
    return mountInboxActivity(panel, {node, link, button, option, notice, api});
  }
  const empty = !data.records.length && !data.peopleCount && !data.warnings?.length && !data.warningTotal;
  if (empty) primary.append(firstSteps());
  else main.append(inventory(data));
  primary.append(alerts, arrivals);
  if (directions.length) primary.append(areaSummaries(directions, api));
  sidebar.append(overviewComposer(main, data.root, api, refreshFeed, binding));
  if (!empty) sidebar.append(projectShortcuts(data, directions));
  sidebar.append(overviewTools(data, api, binding));
  layout.append(primary, sidebar);
  main.append(layout);
  await refreshFeed();
}
