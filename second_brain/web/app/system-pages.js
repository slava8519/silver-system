import {button, counted, link, node, pageHead, section} from "../shared/dom.js";
import {showVaultCheck} from "../overview/vault-check.js";
import {gatewayPage} from "../gateway/dashboard.js";

// Both diagnostic views read their own snapshots without fetching the vault catalogue.
export function systemPage(view, page, params, {api, go, pin}) {
  if (page === "gateway") return gatewayPage(view, params, api);
  return showVaultCheck(view, params, {node, link, button, section, api, pageHead, counted,
    openSource:null, rerun:() => go("#check"), pin});
}
