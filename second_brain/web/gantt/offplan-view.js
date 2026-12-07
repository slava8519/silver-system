import {uiText} from "../shared/i18n.js";
import {todayDay} from "./gantt-axis.js";
import {boardURL} from "./gantt-okr-values.js";
import {createPlanChooser} from "./gantt-toolbar.js";
import {offplanFitWindow, offplanZoomPeriod, renderOffplanTimeline} from "./offplan-timeline.js";
import {renderOffplanSuggestions} from "./offplan-suggestions.js";

function syncOffplanUrl(state) {
  const q = new URLSearchParams();
  if (state.selectedDirection) q.set("direction", state.selectedDirection);
  if (state.includeStandalone) q.set("standalone", "1");
  if (state.includeCompleted) q.set("completed", "1");
  const next = "#offplan-gantt" + (q.size ? "?" + q : "");
  if (next !== location.hash) history.replaceState(history.state, "", next);
}

function drawOffplanView(ctx) {
  const {ui, view, data, suggestions, state} = ctx;
  if (!view.isConnected || !data) return;
  const {node, link, button, counted, go} = ui;
  view.classList.add("gantt-workspace", "offplan-workspace");
  const planSwitch = createPlanChooser(ui, {
    items: data.activePlans || [],
    value: "__offplan__",
    ariaLabel: uiText("Перейти к Ганту"),
    onSelect: val => {
      if (val && val !== "__offplan__") go("#plan/" + encodeURIComponent(val));
    },
  });
  const titlePicker = node("div", "gantt-title-picker");
  titlePicker.append(node("h1", "work-title", uiText("Проекты вне планов")), planSwitch);
  const total = node("span", "gantt-total",
    counted(data.summary.offplanProjectCount, [uiText("внеплановый проект"), uiText("внеплановых проекта"), uiText("внеплановых проектов")])
    + " · "
    + counted(data.summary.offplanTaskCount, [uiText("работа"), uiText("работы"), uiText("работ")]),
  );
  const titleLine = node("div", "gantt-title-line");
  titleLine.append(titlePicker, total);
  const headActions = node("div", "gantt-head-actions");
  headActions.append(
    link(uiText("Создать проект"), "#new/project", "button button-primary"),
    button(uiText("Обновить"), "button button-secondary", () => ctx.load(false)),
  );
  const heading = node("div", "gantt-heading");
  heading.append(titleLine, headActions);

  const context = node("div", "gantt-plan-context");
  const vaultName = node("span", "gantt-vault-name",
    (data.name ? data.name + " · " : "") + uiText("Вне основной отчётности OKR"));
  const navRow = node("div", "work-tools gantt-navigation");
  navRow.append(link(uiText("← Проекты и Гант"), "#activity", "back-link"));
  const okrQuick = (data.activePlans || []).find(p => p.hasOKR);
  if (okrQuick) navRow.append(link(uiText("OKR: ") + okrQuick.title, boardURL(okrQuick.id), "text-link"));
  context.append(vaultName, navRow);

  const intro = node("header", "gantt-intro");
  intro.append(heading, context);

  const body = node("div", "offplan-body");
  view.replaceChildren(intro, body);
  renderOffplanTimeline({
    ui, data, state, period: ctx.period, today: ctx.today,
    onChangeFilter: container => {
      syncOffplanUrl(state);
      ctx.load(true).catch(err => container.prepend(ui.notice(err.message)));
    },
    onPeriodChange: (nextPeriod, control) => {
      ctx.period = nextPeriod;
      drawOffplanView(ctx);
      if (control) view.querySelector('[data-control="' + control + '"]')?.focus({preventScroll: true});
    },
    onZoom: z => {
      ctx.period = offplanZoomPeriod(z, ctx.period, data, ctx.today);
      drawOffplanView(ctx);
    },
    onReload: resetPeriod => ctx.load(resetPeriod),
    onDraw: () => drawOffplanView(ctx),
  }, body);
  renderOffplanSuggestions(ui, body, suggestions, resetPeriod => ctx.load(resetPeriod));
}

export async function offplanGanttView(ui, view) {
  const {api, node, notice} = ui;
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  const state = {
    selectedDirection: params.get("direction") || "",
    includeStandalone: params.get("standalone") === "1",
    includeCompleted: params.get("completed") === "1",
    collapsedDirs: new Set(),
  };
  const ctx = {
    ui, view, state, today: todayDay(), period: null, data: null, suggestions: null,
    async load(resetPeriod = false) {
      const q = new URLSearchParams();
      if (state.selectedDirection) q.set("direction", state.selectedDirection);
      if (state.includeStandalone) q.set("includeStandalone", "1");
      if (state.includeCompleted) q.set("includeCompleted", "1");
      const sq = new URLSearchParams({limit: "15"});
      if (state.selectedDirection) sq.set("direction", state.selectedDirection);
      const [ganttData, sugData] = await Promise.all([
        api("plan/offplan-gantt" + (q.size ? "?" + q : "")),
        api("plan/suggestions?" + sq).catch(() => ({projectCandidates: [], okrCandidates: []})),
      ]);
      if (!view.isConnected) return;
      ctx.data = ganttData;
      ctx.suggestions = sugData;
      if (!ctx.period || resetPeriod) ctx.period = offplanFitWindow(ganttData, ctx.today);
      drawOffplanView(ctx);
    },
  };

  view.replaceChildren(node("p", "gantt-context", uiText("Загрузка…")));
  try {
    await ctx.load(true);
  } catch (error) {
    if (view.isConnected) view.replaceChildren(notice(error.message));
  }
}
