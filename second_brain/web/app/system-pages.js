import {button, counted, link, node, pageHead, section} from "../shared/dom.js";
import {showDraftsPanel} from "../overview/drafts-panel.js";
import {showOpsPanel} from "../overview/ops-panel.js";
import {showVaultCheck} from "../overview/vault-check.js";
import {gatewayPage} from "../gateway/dashboard.js";
import {personalizationPage} from "../personalization/panel.js";

export function systemPage(view, page, params, {api, go, pin}) {
  if (page === "personalization") return personalizationPage(view, params, api);
  if (page === "gateway") return gatewayPage(view, params, api);
  if (page === "drafts") return showDraftsPanel(view, params, {api, go, pin});
  if (page === "ops" || (page === "check" && params?.get?.("view") === "ops")) {
    return showOpsPanel(view, params, {api, go, pin});
  }
  return showVaultCheck(view, params, {node, link, button, section, api, pageHead, counted,
    openSource:null, rerun:() => go("#check"), pin});
}
