import {uiText} from "../shared/i18n.js";
import {proposalInbox} from "../personalization/panel.js";
import {capturePanel} from "./capture.js";
import {showIntakeHistory} from "./intake-history.js";
import {showToast} from "../shared/toast.js";
import {renderAiPromptCard} from "../shared/ai-prompt-card.js";

const OCR_EXT = /\.(?:png|jpe?g|webp|heic|heif|tiff?|bmp|gif|pdf)$/i;
const paramsFor = data => new URLSearchParams(data).toString();

export async function openInboxView(helpers, state, batch, openIntakeForm, view, {params, vault, binding, directions}) {
  const {node, link, button, section, notice, api, pageHead} = helpers;
  const path = params.get("path");
  if (path) {
    const identity = await api("planning-vault");
    if (view.isConnected) await openIntakeForm(view, identity.name, directions, path, identity.binding);
    return;
  }
  const mode = params.get("view");
  if (mode === "history") return showIntakeHistory(helpers, view, vault, binding, params);
  if (mode === "triage" || mode === "questions" || mode === "rules") {
    await batch.page(view, vault, mode === "questions" ? "triage" : mode, params);
    if (mode !== "rules" && binding) await proposalInbox(view, api, binding);
    return;
  }
  view.append(pageHead(vault, uiText("Входящие")));
  const panel = section(uiText("Материалы во входящих"));
  const list = node("div", "inbox-materials");
  panel.append(list);
  const hint = node("p", "batch-instruction");
  hint.append(uiText("В чате хранилища напишите "), node("strong", "", uiText("«Разбери всё новое»")), ".");
  const controls = node("div", "work-tools");
  const questions = link(uiText("Вопросы владельцу"), "#inbox?view=triage", "button button-secondary");
  controls.append(questions, link(uiText("Правила направлений"), "#inbox?view=rules", "text-link"));
  controls.append(link(uiText("История разбора"), "#inbox?view=history", "text-link"));
  const review = renderAiPromptCard({
    title: uiText("Разбор в Codex"),
    className: "work-panel ai-prompt-card batch-start",
    body: [hint],
    actions: [controls],
    nodeFn: node
  });
  const bottom = node("div", "inbox-bottom");
  bottom.append(panel, review);
  let request = 0;
  async function refresh() {
    const sequence = ++request;
    try {
      const {items, triageOpen, technicalOpen} = await api("inbox");
      if (sequence !== request) return;
      const counts = [];
      if (triageOpen) counts.push(uiText("Вопросы владельцу · ") + triageOpen);
      if (technicalOpen) counts.push(uiText("Технические проверки · ") + technicalOpen);
      questions.textContent = counts.join(" / ") || uiText("Вопросы владельцу");
      list.replaceChildren();
      for (const item of items) {
        const row = item.attachment ? node("div", "list-row record-row") : link("", "#inbox?" + paramsFor({path: item.path}), "list-row record-row");
        const copy = node("div", "record-main");
        copy.append(node("strong", "row-title", item.path.split("/").pop()), node("span", "record-path", item.path));
        const status = item.remainingQueued ? uiText("Остальные строки ждут Codex") : item.processed ? uiText("Оригинал сохранён") : uiText("Ожидает разбора");
        const side = node("span", "record-side", item.attachment ? uiText("Вложение · ") + status : status);
        if (item.attachment && OCR_EXT.test(item.path)) {
          const ocrBtn = button(uiText("Распознать текст (OCR)"), "intake-action", async event => {
            event.preventDefault();
            event.stopPropagation();
            if (ocrBtn.disabled) return;
            ocrBtn.disabled = true;
            ocrBtn.textContent = uiText("Распознаём текст…");
            try {
              await api("inbox/ocr", {path: item.path}, binding);
              showToast(uiText("Текст распознан и сохранён в Inbox"), {kind: "ok"});
              await refresh();
            } catch (error) {
              ocrBtn.disabled = false;
              ocrBtn.textContent = uiText("Распознать текст (OCR)");
              showToast(error.message, {kind: "error"});
            }
          });
          side.append(" ", ocrBtn);
        }
        row.append(node("span", "type-icon " + (item.attachment ? "type-attachment" : "type-note"), item.attachment ? "◇" : "↳"), copy, side);
        list.append(row);
      }
      if (!items.length) list.append(node("p", "empty-state", uiText("Здесь появятся сохранённые материалы.")));
    } catch (error) {
      if (sequence === request) list.replaceChildren(notice(error.message), button(uiText("Обновить список"), "intake-action", refresh));
    }
  }
  let composer = state.composers.get(binding);
  if (!composer) {
    const boundApi = (apiPath, payload) => api(apiPath, payload, binding);
    composer = capturePanel({...helpers, api: boundApi}, () => composer.dispatchEvent(new Event("inbox-saved", {bubbles: true})));
    state.composers.set(binding, composer);
  }
  view.addEventListener("inbox-saved", refresh);
  view.append(composer, bottom);
  await refresh();
}
