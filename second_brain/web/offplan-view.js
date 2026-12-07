import {uiText} from "./workspace-language.js";
import {todayDay} from "./gantt-axis.js";
import {boardURL} from "./gantt-okr-values.js";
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
  const {node, link, button, option, counted, go} = ui;
  view.classList.add("gantt-workspace", "offplan-workspace");
  const planSwitch = node("select", "gantt-plan-chooser");
  planSwitch.setAttribute("aria-label", uiText("Перейти к Ганту"));
  planSwitch.append(option("__offplan__", uiText("Проекты вне планов")));
  for (const p of data.activePlans || []) {
    planSwitch.append(option(p.id, p.hasOKR ? p.title + " · OKR" : p.title));
  }
  planSwitch.value = "__offplan__";
  planSwitch.addEventListener("change", () => {
    if (planSwitch.value && planSwitch.value !== "__offplan__") {
      go("#plan/" + encodeURIComponent(planSwitch.value));
    }
  });
  const createBtn = link(uiText("Создать проект"), "#new/project", "button button-primary");
  const refreshBtn = button(uiText("Обновить"), "button button-secondary", () => ctx.load(false));
  const head = ui.pageHead(
    data.name + " · " + uiText("Вне основной отчётности OKR"),
    uiText("Проекты вне планов"),
    planSwitch,
    createBtn,
    refreshBtn,
  );
  const back = link(uiText("← Проекты и Гант"), "#activity", "back-link");
  const okrQuick = (data.activePlans || []).find(p => p.hasOKR);
  const navRow = node("div", "work-tools gantt-navigation");
  navRow.append(back);
  if (okrQuick) navRow.append(link(uiText("OKR: ") + okrQuick.title, boardURL(okrQuick.id), "text-link"));
  const summaryBar = node("p", "gantt-context",
    counted(data.summary.offplanProjectCount, [uiText("внеплановый проект"), uiText("внеплановых проекта"), uiText("внеплановых проектов")])
    + " · "
    + counted(data.summary.offplanTaskCount, [uiText("работа"), uiText("работы"), uiText("работ")]),
  );
  const body = node("div", "offplan-body");
  view.replaceChildren(navRow, head, summaryBar, body);
  renderOffplanTimeline({
    ui, data, state, period: ctx.period, today: ctx.today,
    onChangeFilter: container => {
      syncOffplanUrl(state);
      ctx.load(true).catch(err => container.prepend(ui.notice(err.message)));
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
