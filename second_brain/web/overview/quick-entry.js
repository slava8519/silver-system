import {uiText} from "../shared/i18n.js";
import {node, link, notice, button} from "../shared/dom.js";
import {icon} from "../shared/icons.js";
import {bindCaptureShortcut, captureURL, saveInboxText} from "../intake/capture.js";

// A stale tab may outlive the local server. Validate the root before handing over
// text and bind the POST too, in case the server changes between the requests.
async function saveDraft(api, {root, binding, text}) {
  return saveInboxText(async (path, payload) => {
    const vault = await api("planning-vault");
    if (!vault.binding || !root || vault.root !== root || (binding && binding !== vault.binding)) {
      throw new Error(uiText("Хранилище изменилось. Скопируйте текст и обновите страницу."));
    }
    return api(path, payload, vault.binding);
  }, text);
}

// Only in memory, scoped to this tab and vault. Navigation need not discard a half-written idea.
export function quickEntry(api, draft, onSaved) {
  const panel = node("section", "work-panel quick-entry");
  const heading = node("h2", "work-heading", uiText("Быстрая запись"));
  heading.prepend(icon("edit", 19));
  const form = node("form", "quick-form");
  const text = node("textarea");
  text.rows = 3;
  text.placeholder = uiText("Запишите мысль или вставьте текст…");
  text.setAttribute("aria-label", uiText("Текст для входящих"));
  const actions = node("div", "quick-actions");
  const save = button(uiText("Во входящие"), "button button-primary");
  save.type = "submit";
  bindCaptureShortcut(form, save);
  save.append(icon("arrow-right", 16));
  const files = link(uiText("Файлы и скриншоты"), "#inbox?view=capture", "quick-files");
  files.prepend(icon("paperclip", 16));
  actions.append(files, save);
  const feedback = node("div", "quick-feedback");
  feedback.setAttribute("role", "status");
  function sync() {
    text.value = draft.text;
    text.readOnly = save.disabled = draft.saving;
    feedback.replaceChildren();
    if (draft.error) feedback.append(notice(draft.error));
    if (draft.saved) {
      const label = draft.saved.alreadyProcessed
        ? uiText("Уже разобрано · ") + draft.saved.path : uiText("Сохранено во входящих");
      const href = captureURL(draft.saved);
      const receipt = href ? link(label, href) : node("span", "", label);
      receipt.prepend(icon("check", 16));
      receipt.title = draft.saved.path;
      feedback.append(receipt);
    }
  }
  // Only an outstanding save needs to reach a composer mounted after navigation.
  if (draft.saving) draft.pending = {sync, onSaved};
  sync();
  text.addEventListener("input", () => {
    draft.text = text.value;
    draft.error = draft.saved = "";
    feedback.replaceChildren();
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (draft.saving) return;
    draft.saving = true;
    draft.pending = {sync, onSaved};
    draft.text = text.value;
    draft.saved = draft.error = "";
    sync();
    try {
      const result = await saveDraft(api, draft);
      draft.text = "";
      draft.saved = result;
    } catch (error) {
      draft.error = error.message;
    }
    const target = draft.pending;
    delete draft.pending;
    draft.saving = false;
    target.sync();
    if (draft.saved) target.onSaved();
    if (panel.isConnected) text.focus();
  });
  form.append(text, actions);
  panel.append(heading, form, feedback);
  return panel;
}
