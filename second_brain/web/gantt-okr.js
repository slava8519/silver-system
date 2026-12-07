import {uiText} from "./workspace-language.js";
import {boardURL} from "./gantt-okr-values.js";
import {cardPage} from "./gantt-okr-detail.js";
import {boardPage} from "./gantt-okr-board.js";
import {activityCatalog} from "./project-activity.js";

const catalogTitle = uiText("Цели и ключевые результаты");

export function okrLink(ui, planId) {
  return ui.link(planId ? catalogTitle : uiText("Проекты и Гант"), planId ? boardURL(planId) : "#activity", "text-link");
}

export async function openOKR(ui, view, id, planURL, planId = new URLSearchParams(location.hash.split("?")[1]).get("plan")) {
  if (id) return cardPage(ui, view, id, planId, planURL);
  if (planId) return boardPage(ui, view, planId, planURL, catalogTitle);
  return activityCatalog(ui, view);
}
