export {cardLinks, evidenceLink} from "./gantt-detail-facts.js";
export {projectInspector, rowInspector, rowInspector as taskInspector} from "./gantt-detail-panel.js";
export {mountTargetContextSkills} from "../personalization/context-card.js";

export function journalFor(api, planId, group) {
  const address = {kind: group.kind, id: group.id};
  if (planId != null) address.planId = planId;
  return {
    current: () => api("plan/row?" + new URLSearchParams({...address, limit: "5"})),
    workEvents: offset => api("plan/row/work-events?" + new URLSearchParams({...address, offset: String(offset), limit: "5"})),
    events: async offset => {
      const page = await api("plan/row/events?" + new URLSearchParams({...address, offset: String(offset), limit: "5"}));
      return {items: page.latest, revision: page.revision, truncated: page.truncated};
    },
    edit: payload => api("plan/row/edit", {...payload, ...address, planId}),
  };
}
