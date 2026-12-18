import {uiText} from "../shared/i18n.js";
import {randomRequestId} from "../shared/api.js";
import {isConflictError} from "../shared/conflict.js";
import {rememberFocus, restoreFocus} from "../shared/dom.js";
import {readSessionJson, writeSessionJson} from "../shared/storage.js";
import {markdownEditor} from "../shared/markdown-editor.js";

const drafts = new Map();
const unpersisted = new Set();

function protectDrafts(event) {
  event.preventDefault();
  event.returnValue = "";
}

export function createReportEditor(ui, view, vault, heading, key) {
  const {node, labelled, notice, go, api} = ui;
  const form = node("form", "report-form");
  if (heading) form.append(node("h2", "report-form-title", heading));
  const feedback = node("div", "report-feedback");
  feedback.setAttribute("aria-live", "polite");
  view.append(form);
  // The same folder can be replaced while this tab and its session storage survive.
  const cacheKey = "second-brain:report-form:" + JSON.stringify([vault.root, vault.binding, key]);
  let draft = null;
  try {
    draft = drafts.has(cacheKey) ? JSON.parse(drafts.get(cacheKey)) : readSessionJson(cacheKey, null);
  } catch { /* Browser storage is optional. */ }
  const fields = {};
  function field(name, label, tag = "input", value = "", required = false) {
    const input = node(tag);
    input.name = name; input.required = required;
    if (tag === "textarea") input.rows = 4;
    input.value = draft?.fields[name] ?? value;
    fields[name] = input;
    if (name === "body") return {input, label: markdownEditor(ui, input, {label})};
    return {input, label: labelled(label, input)};
  }
  let requestId = draft?.requestId || randomRequestId();
  let sentSignature = draft?.sentSignature;
  let attempts = draft?.attempts || [];
  let retryRevision = draft?.retryRevision;
  const receipt = () => api("reports/issue-request?" + new URLSearchParams({requestId}));
  function watchDraft(extra) {
    function remember() {
      const values = Object.fromEntries(Object.entries(fields).map(([fieldKey, input]) => [fieldKey, input.value]));
      const payloadData = {fields: values, requestId, sentSignature, attempts, retryRevision, ...extra?.()};
      const saved = JSON.stringify(payloadData);
      drafts.set(cacheKey, saved);
      if (writeSessionJson(cacheKey, payloadData)) {
        unpersisted.delete(cacheKey);
        if (!unpersisted.size) window.removeEventListener("beforeunload", protectDrafts);
      } else {
        unpersisted.add(cacheKey);
        window.addEventListener("beforeunload", protectDrafts);
      }
      return saved;
    }
    form.addEventListener("input", remember);
    form.addEventListener("change", remember);
    return remember;
  }
  function finish(verb, endpoint, payload, target, settings = {}) {
    const remember = settings.remember || watchDraft();
    const submit = node("button", "button button-primary", verb);
    submit.type = "submit";
    const actions = node("div", "work-tools");
    const status = node("p", "report-status");
    status.setAttribute("role", "status");
    if (draft) status.textContent = uiText("Черновик восстановлен в этой вкладке.");
    actions.append(submit);
    if (settings.alternateSubmit) actions.append(settings.alternateSubmit);
    actions.append(status); form.append(feedback, actions);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      const previousFocus = rememberFocus(form);
      submit.disabled = true;
      // Keep the live status and error feedback exposed while the fields are locked.
      const locked = Array.from(form.children).filter(child => child !== actions && child !== feedback && !child.inert);
      for (const child of locked) child.inert = true;
      if (settings.alternateSubmit) settings.alternateSubmit.disabled = true;
      let knownIssue, sentOneOff = false;
      try {
        feedback.replaceChildren();
        const body = payload(event.submitter);
        status.textContent = event.submitter && event.submitter === settings.alternateSubmit
          ? uiText("Сохраняем готовый выпуск…") : settings.pendingLabel || uiText("Сохраняем…");
        const signature = JSON.stringify(body);
        const changed = sentSignature && sentSignature !== signature;
        if ((changed || attempts.length > 1) && endpoint === "issue" && !JSON.parse(sentSignature).seriesId) {
          knownIssue = await receipt();
          if (!form.isConnected) return;
          if (knownIssue.found && (body.seriesId || !knownIssue.canRevise || !attempts.includes(knownIssue.attempt))) {
            throw new Error(uiText("Этот выпуск уже сохранён. Откройте его, чтобы сверить и внести правку."));
          }
          if (knownIssue.found) retryRevision = knownIssue.revision;
          if (changed && knownIssue.found) attempts = [knownIssue.attempt];
        } else if (changed) {
          requestId = randomRequestId();
          attempts = []; retryRevision = undefined;
        }
        sentOneOff = endpoint === "issue" && !body.seriesId;
        if (sentOneOff && (!attempts.length || changed)) attempts = [...attempts, randomRequestId()];
        sentSignature = signature;
        const submitted = remember();
        const result = await api("reports/" + endpoint, body.id ? body : {...body, requestId,
          ...(sentOneOff && {draftAttempt: attempts.at(-1), retryRevision})});
        if (drafts.get(cacheKey) !== submitted) return;
        drafts.delete(cacheKey);
        writeSessionJson(cacheKey, null);
        unpersisted.delete(cacheKey);
        if (!unpersisted.size) window.removeEventListener("beforeunload", protectDrafts);
        if (form.isConnected) go(target(result));
      } catch (error) {
        if (!form.isConnected) return;
        feedback.replaceChildren(notice(error.message));
        if (sentOneOff && (!error.status || error.status >= 500 || isConflictError(error))) {
          knownIssue = await receipt().catch(() => null);
          if (!form.isConnected) return;
        }
        if (knownIssue?.found) {
          const open = ui.link(uiText("Открыть сохранённый выпуск"), ui.route("issue", {id: knownIssue.id}), "text-link");
          open.target = "_blank"; open.rel = "noopener";
          feedback.append(open);
        } else if (sentOneOff && !error.status && knownIssue) {
          feedback.append(notice(uiText("Выпуск пока не найден. Можно повторить сохранение.")));
        } else if (isConflictError(error) && settings.conflict) {
          try { await settings.conflict(feedback); } catch (readError) { feedback.append(notice(readError.message)); }
        }
        feedback.scrollIntoView({block: "nearest"});
      } finally {
        for (const child of locked) child.inert = false;
        status.textContent = "";
        submit.disabled = false;
        if (settings.alternateSubmit) settings.alternateSubmit.disabled = false;
        if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => feedback.querySelector("a,button") || submit});
      }
    });
  }
  return {field, form, draft, watchDraft, finish};
}
