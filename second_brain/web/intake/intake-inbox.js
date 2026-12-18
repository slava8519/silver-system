import {uiText} from "../shared/i18n.js";
import {proposalInbox} from "../personalization/panel.js";
import {capturePanel} from "./capture.js";
import {showIntakeHistory} from "./intake-history.js";
import {copyControls} from "../shared/clipboard.js";
import {renderAiPromptCard} from "../shared/ai-prompt-card.js";
import {inboxNavigation, updateQuestionCount} from "./inbox-nav.js";
import {materialBrowser} from "./materials.js";

function reviewPrompt(helpers) {
  const {node} = helpers;
  const hint = node("p", "batch-instruction");
  hint.append(uiText("В чате хранилища напишите "), node("strong", "", uiText("«Разбери всё новое»")), ".");
  const copy = copyControls(helpers, [{
    label: uiText("Скопировать для чата"),
    text: () => uiText("Разбери всё новое в Inbox"),
    success: uiText("Запрос скопирован. Вставьте его в чат.")
  }]);
  return renderAiPromptCard({
    title: uiText("Разбор в Codex"),
    className: "ai-prompt-card batch-start",
    body: [hint],
    actions: [copy],
    nodeFn: node
  });
}

export async function openInboxView(helpers, state, batch, openIntakeForm, view, {params, vault, binding, directions}) {
  const {api, pageHead} = helpers;
  const path = params.get("path");
  if (path) {
    const identity = await api("planning-vault");
    const line = Number(params.get("line"));
    if (view.isConnected) await openIntakeForm(view, identity.name, directions, path, identity.binding,
      Number.isSafeInteger(line) && line > 0 ? line : null);
    return;
  }
  const mode = params.get("view");
  if (mode === "history") return showIntakeHistory(helpers, view, vault, binding, params);
  if (mode === "triage" || mode === "questions" || mode === "rules") {
    await batch.page(view, vault, mode === "questions" ? "triage" : mode, params);
    if (mode !== "rules" && params.get("resolved") !== "1" && binding) await proposalInbox(view, api, binding);
    return;
  }

  const nav = inboxNavigation(helpers, "");
  const cached = state.composers.get(binding);
  // Keep the search and loaded pages in the current tab only, next to the draft.
  const filters = cached?.filters || {};
  const browser = materialBrowser(helpers, binding, refresh, filters);
  let request = 0;
  async function refresh() {
    const sequence = ++request;
    try {
      const data = await api("inbox", undefined, binding);
      if (sequence !== request || !view.isConnected) return;
      updateQuestionCount(nav, helpers, data);
      browser.update(data.items);
    } catch (error) {
      if (sequence === request && view.isConnected) browser.error(error.message);
    }
  }

  let composer = cached?.composer;
  if (!composer) {
    const boundApi = (apiPath, payload) => api(apiPath, payload, binding);
    composer = capturePanel({...helpers, api: boundApi}, () => composer.dispatchEvent(new Event("inbox-saved", {bubbles: true})));
  }
  state.composers.set(binding, {composer, filters});
  view.addEventListener("inbox-saved", refresh);
  view.append(pageHead(vault, uiText("Входящие")), nav, composer, reviewPrompt(helpers), browser.panel);
  if (mode === "capture") composer.querySelector("textarea").focus();
  await refresh();
}
