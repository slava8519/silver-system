import {renderTeamsDirectory} from "./teams-directory.js";
import {renderPersonTeams, renderTeamCard} from "./team-detail.js";

export function teamViews(ui) {
  const openTeamCard = (view, id, vault) => renderTeamCard(ui, view, id, vault);
  return {
    directory: (view, options, personRow) => renderTeamsDirectory(ui, openTeamCard, view, options, personRow),
    personTeams: (view, person) => renderPersonTeams(ui, view, person)
  };
}
