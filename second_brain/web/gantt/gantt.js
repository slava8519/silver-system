import {copyText} from "../shared/clipboard.js";
import {
  DEFAULT_TITLE_COL_WIDTH, clampColumnWidth, ganttHash, ganttShareURL,
  hasPresentationParam, presentationMetrics, urlFor,
} from "./gantt-present.js";
import {readLayers} from "./gantt-layers.js";
import {openGanttChart} from "./gantt-view.js";
import {offplanGanttView} from "./offplan-gantt.js";
import {okrLink, openOKR} from "./gantt-okr.js";
import {activityCatalog} from "./project-activity.js";
import {openPlanReport} from "./gantt-report.js";

export {
  copyText,
  DEFAULT_TITLE_COL_WIDTH,
  clampColumnWidth,
  presentationMetrics,
  hasPresentationParam,
  ganttHash,
  ganttShareURL,
};

export function planningView(ui) {
  const layers = readLayers();
  let dispose = () => {};
  return async function open(view, id, selectedId, page) {
    dispose();
    dispose = () => {};
    if (page === "offplan-gantt") return offplanGanttView(ui, view, layers, {
      okrLink,
      setDispose: fn => { dispose = fn; },
    });
    if (page === "okr" || page === "activity" || (page === "project-gantt" && !id)) return openOKR(ui, view, id, urlFor);
    if (!id) return activityCatalog(ui, view, "plans");
    const query = new URLSearchParams(globalThis.location?.hash?.split("?")[1] || "");
    if (page === "plan" && query.get("tab") === "report") {
      return openPlanReport(ui, view, id, query, fn => { dispose = fn; });
    }
    return openGanttChart(ui, view, id, selectedId, page, layers, {
      okrLink,
      setDispose: fn => { dispose = fn; },
    });
  };
}
