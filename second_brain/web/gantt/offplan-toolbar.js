import {uiText} from "../shared/i18n.js";
import {fitWindow, zoomPeriod} from "./gantt-axis.js";
import {modeSwitch} from "./gantt-layers.js";
import {buildTimeGroup} from "./gantt-toolbar.js";

export function offplanFitWindow(data, today) {
  const pseudoRows = [];
  for (const proj of data.projects || []) {
    if (proj.projectStart || proj.due || proj.start || proj.end) {
      pseudoRows.push({start: proj.projectStart || proj.start, due: proj.due || proj.end});
    }
    for (const task of proj.tasks || []) pseudoRows.push(task);
  }
  for (const task of data.standaloneTasks || []) pseudoRows.push(task);
  for (const result of data.standaloneResults || []) pseudoRows.push({start: result.start, due: result.end});
  return fitWindow(pseudoRows, today);
}

export function offplanZoomPeriod(zoom, period, data, today) {
  if (zoom === "today" && !period?.zoom) {
    const size = period?.size || 30;
    return {start: today - Math.floor(size / 2), size, zoom: String(size)};
  }
  return zoomPeriod(zoom, period, () => offplanFitWindow(data, today), today);
}

export function buildOffplanToolbar(ctx) {
  const {ui, data, state, mode = "chart", tab = "gantt", suggestionsCount = 0, layerController, onSwitchView, onChangeFilter} = ctx;
  const {node, option} = ui;
  const toolbar = node("div", "gantt-toolbar offplan-toolbar");
  const mainTools = node("div", "gantt-toolbar-main");

  const activeTab = tab === "suggestions" ? "suggestions" : mode;
  mainTools.append(modeSwitch(ui, {
    label: uiText("Представление внеплановых работ"),
    selected: activeTab,
    suggestions: suggestionsCount,
    onSelect: key => onSwitchView?.(key),
  }));

  const dirSelect = node("select", "offplan-dir-filter");
  dirSelect.setAttribute("aria-label", uiText("Направление"));
  dirSelect.append(option("", uiText("Все направления")));
  for (const dir of data.directions || []) dirSelect.append(option(dir.id, dir.title));
  dirSelect.value = state.selectedDirection;
  dirSelect.title = dirSelect.selectedOptions?.[0]?.textContent || uiText("Направление");
  dirSelect.addEventListener("change", () => { state.selectedDirection = dirSelect.value; onChangeFilter?.(toolbar); });
  mainTools.append(dirSelect);

  if (tab !== "suggestions") {
    const addCheck = (checked, labelText, onToggle) => {
      const box = node("input"); box.type = "checkbox"; box.checked = checked;
      box.addEventListener("change", () => { onToggle(box.checked); onChangeFilter?.(toolbar); });
      const wrap = node("label", "gantt-toolbar-check");
      wrap.append(box, node("span", "", labelText));
      mainTools.append(wrap);
    };
    const sc = data.summary?.standaloneTaskCount || 0;
    const dc = data.summary?.completedProjectCount || 0;
    addCheck(state.includeStandalone, uiText("Самостоятельные задачи") + (sc ? " (" + sc + ")" : ""), v => { state.includeStandalone = v; });
    addCheck(state.includeCompleted, uiText("Завершённые") + (dc ? " (" + dc + ")" : ""), v => { state.includeCompleted = v; });
  }

  const endTools = node("div", "gantt-toolbar-end");
  if (tab !== "suggestions" && mode === "chart") {
    let nextPeriod = ctx.period;
    endTools.append(buildTimeGroup({
      ui, fitLabel: uiText("По данным"), period: ctx.period, setPeriod: next => { nextPeriod = next; },
      fit: () => offplanFitWindow(data, ctx.today), today: ctx.today, archive: null, closed: false, cursorLabel: uiText("Сегодня"),
      onUpdateChart: (action, control) => {
        action();
        if (ctx.onPeriodChange) ctx.onPeriodChange(nextPeriod, control);
        else ctx.onZoom?.(nextPeriod?.zoom || "fit");
      },
    }));
  }
  if (tab !== "suggestions" && layerController) {
    layerController.layerButton.classList.toggle("gantt-display-dock-only", mode !== "chart");
    layerController.syncPicker({dock: ctx.inspectorDock, mode, customized: layerController.isDisplayCustomized()});
    endTools.append(layerController.layerButton, layerController.layerPanel);
    toolbar.addEventListener("scroll", layerController.arrangePicker);
  }
  toolbar.append(mainTools, endTools);
  return toolbar;
}
