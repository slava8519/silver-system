import {uiText} from "../shared/i18n.js";
import {isConflictError} from "../shared/conflict.js";
import {rememberFocus, restoreFocus} from "../shared/dom.js";
import {readSessionJson, writeSessionJson} from "../shared/storage.js";
import {checkSummary, issueLocation} from "../overview/vault-check.js";
import {icon} from "../shared/icons.js";
import {mountTargetContextSkills} from "../personalization/context-card.js";

const kinds = {role: uiText("Роль"), fact: uiText("Факт"), observation: uiText("Наблюдение")};
const access = {personal: uiText("Личное"), shared: uiText("Для общего поиска")};
const personURL = id => "#person/" + encodeURIComponent(id);
const paramsFor = data => new URLSearchParams(data).toString();

export function personRow(helpers, person, direction) {
  const {node, link} = helpers;
  const row = link("", personURL(person.id) + (direction ? "?" + paramsFor({direction}) : ""), "list-row record-row directory-row");
  const copy = node("div", "record-main");
  const initials = person.name.trim().split(/\s+/).slice(0, 2).map(part => Array.from(part)[0]).join("");
  const avatar = node("span", "directory-avatar", initials.toUpperCase());
  avatar.setAttribute("aria-hidden", "true");
  avatar.dataset.tint = String(Array.from(person.id).reduce((sum, char) => sum + char.codePointAt(0), 0) % 4);
  copy.append(node("strong", "row-title", person.name));
  const details = [person.role, person.focus].filter(Boolean).join(" · ");
  if (details) copy.append(node("span", "directory-role", details));
  copy.append(node("span", "record-path", person.path));
  row.append(avatar, copy, icon("chevron-right", 16));
  return row;
}

function renderLastSaveBanner(helpers, panel, id, personal, lastSave, clearLastSave) {
  const {node, link, counted} = helpers;
  if (!lastSave || lastSave.id !== id) return;
  const status = node("p", "intake-success", lastSave.personal && !personal ? uiText("Разбор сохранён. Личные сведения доступны по кнопке выше.") : uiText("Разбор сохранён."));
  if (lastSave.remainingQueued) status.append(uiText(" Остальные строки ждут разбора в Codex."));
  if (lastSave.archiveIssue) status.append(uiText(" Перенос в архив отложен. ") + lastSave.archiveIssue.reason);
  status.append(" " + checkSummary(lastSave.check, counted));
  if (lastSave.check.status !== "ok") {
    const first = lastSave.check.issues.items[0];
    if (first) status.append(" " + first.message, node("code", "record-path", issueLocation(first)));
    status.append(" ", link(uiText("Проверить хранилище"), "#check", "text-link"));
  }
  status.setAttribute("role", "status");
  panel.prepend(status);
  clearLastSave();
}

function createCorrectionForm(helpers, ctx, fact, cancel) {
  const {node, button, labelled, notice, api} = helpers;
  const restored = ctx.getDraft()?.factId === fact.id ? ctx.getDraft() : null;
  let revision = restored?.revision || ctx.getCurrent().revision;
  const form = node("form", "fact-correction");
  const input = node("textarea");
  input.rows = 3;
  input.required = true;
  input.value = restored?.text ?? fact.text;
  function saveDraft() { ctx.remember({factId: fact.id, revision, text: input.value}); }
  input.addEventListener("input", saveDraft);
  const feedback = node("div", "editor-feedback");
  feedback.setAttribute("aria-live", "polite");
  const save = node("button", "button button-primary", uiText("Сохранить уточнение"));
  save.type = "submit";
  const controls = node("div", "work-tools");
  controls.append(save, button(uiText("Отмена"), "intake-action", cancel));
  form.append(labelled(uiText("Уточнённая формулировка"), input), feedback, controls);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (save.disabled) return;
    const previousFocus = rememberFocus(form);
    form.inert = save.disabled = true;
    saveDraft();
    const submitted = ctx.getDraft();
    feedback.replaceChildren();
    try {
      await api("person/correct", {id: ctx.id, factId: fact.id, revision, text: input.value.trim(), personal: ctx.personal}, ctx.binding);
      ctx.clearSubmitted(submitted);
      if (!form.isConnected) return;
      ctx.setCurrent(await api(ctx.endpoint, undefined, ctx.binding));
      renderPersonFacts(helpers, ctx, fact.id);
    } catch (error) {
      if (!form.isConnected) return;
      feedback.append(notice(error.message));
      if (!isConflictError(error)) { save.disabled = false; return; }
      try {
        const latest = await api(ctx.endpoint, undefined, ctx.binding);
        const updated = latest.facts.find(f => f.id === fact.id);
        if (!updated) { feedback.append(node("p", "muted", uiText("Сведение больше не доступно в этой области."))); return; }
        feedback.append(node("strong", "", uiText("Текущая формулировка в файле")), node("blockquote", "intake-quote", updated.text),
          button(uiText("Сверил с файлом — продолжить"), "button button-secondary", () => {
            revision = latest.revision;
            saveDraft();
            feedback.replaceChildren(node("p", "muted", uiText("Проверьте свой текст перед сохранением.")));
            save.disabled = false;
            input.focus();
          }));
      } catch (latestError) {
        feedback.append(notice(latestError.message));
        save.disabled = false;
      }
    } finally {
      form.inert = false;
      if (form.isConnected) {
        feedback.scrollIntoView?.({block: "nearest"});
        restoreFocus(previousFocus, {container: form, fallback: () => feedback.querySelector("button") || input});
      }
    }
  });
  return form;
}

function renderPersonFacts(helpers, ctx, focusFactId = null) {
  const {node, link, button, recordURL} = helpers;
  const current = ctx.getCurrent();
  ctx.list.replaceChildren();
  if (!current.facts.length) ctx.list.append(node("p", "empty-state", ctx.personal ? uiText("В этой области пока нет подтверждённых сведений.") : uiText("В этой области пока нет общих сведений.")));
  let resume;
  let restoredEdit;
  for (const fact of current.facts) {
    const card = node("article", "person-fact");
    const tags = node("div", "person-scope");
    tags.append(node("strong", "", kinds[fact.kind] || fact.kind));
    const area = ctx.directions.find(d => d.id === fact.direction);
    tags.append(area ? link(area.title, recordURL(area.id), "text-link") : node("span", "", uiText("Направление отсутствует")));
    tags.append(node("span", fact.visibility === "personal" ? "personal-mark" : "", access[fact.visibility]));
    const text = node("blockquote", "intake-quote", fact.text);
    const actions = node("div", "work-tools");
    const source = "/evidence/" + encodeURIComponent(ctx.id) + "/" + encodeURIComponent(fact.id) + (ctx.personal && fact.visibility === "personal" ? "?personal=1" : "");
    actions.append(link(uiText("Оригинал · строка ") + fact.line, source, "text-link"));
    const edit = button(uiText("Уточнить"), "intake-action", () => {
      edit.hidden = true;
      const otherEdits = [...ctx.list.querySelectorAll(".edit-person-fact")].filter(b => b !== edit);
      otherEdits.forEach(b => { b.disabled = true; });
      const editor = createCorrectionForm(helpers, ctx, fact, () => {
        ctx.remember(null);
        editor.remove();
        edit.hidden = false;
        otherEdits.forEach(b => { b.disabled = false; });
        restoreFocus(edit, {container: card});
      });
      card.append(editor);
      editor.querySelector("textarea").focus();
    });
    edit.classList.add("edit-person-fact");
    if (ctx.getDraft()?.factId === fact.id) resume = edit;
    if (fact.id === focusFactId) restoredEdit = edit;
    actions.append(edit);
    card.append(tags, text, actions);
    if (fact.history?.length) {
      const history = node("details", "person-history");
      history.append(node("summary", "", uiText("История формулировки")));
      const versions = node("ol");
      for (const change of fact.history) {
        const item = node("li");
        const changeLabels = {imported: uiText("При разборе"), corrected: uiText("После уточнения"), observed: uiText("После правки в файле")};
        item.append(node("small", "muted", changeLabels[change.action] || uiText("Формулировка")), node("p", "", change.text));
        versions.append(item);
      }
      history.append(versions);
      card.append(history);
    }
    ctx.list.append(card);
  }
  if (resume) resume.click();
  else if (restoredEdit) restoreFocus(restoredEdit, {container: ctx.list, afterFrame: true});
}

export async function openPersonPage(helpers, state, personTeams, view, {id, params, vault, binding, directions}) {
  const {node, link, section, api, pageHead} = helpers;
  const personal = params.get("personal") === "1";
  const direction = params.get("direction");
  const scope = direction ? {direction} : {};
  const args = {id, ...scope, ...(personal ? {personal: 1} : {})};
  const endpoint = "person?" + paramsFor(args);
  let current = await api(endpoint, undefined, binding);
  if (!view.isConnected) return;
  const draftKey = "second-brain:person-correction:" + JSON.stringify([binding, id, personal, direction]);
  let draft = state.correctionDrafts.get(draftKey);
  if (!draft) draft = readSessionJson(draftKey, null);
  function remember(value) {
    draft = value;
    if (value) state.correctionDrafts.set(draftKey, value);
    else state.correctionDrafts.delete(draftKey);
    writeSessionJson(draftKey, value || null);
  }
  const listURL = "#people" + (direction ? "?" + paramsFor(scope) : "");
  const changeScope = personal ? scope : {...scope, personal: 1};
  const toggle = link(personal ? uiText("Скрыть личные сведения") : uiText("Показать личные сведения"), personURL(id) + (Object.keys(changeScope).length ? "?" + paramsFor(changeScope) : ""), "button button-secondary");
  toggle.prepend(icon("lock", 16));
  if (personal) toggle.classList.add("personal-mark");
  const caption = direction ? directions.find(d => d.id === direction)?.title || uiText("Направление") : vault;
  view.append(pageHead(caption + uiText(" · Люди"), current.name, toggle, link(uiText("К списку"), listURL, "text-link")));
  const panel = section(uiText("Сведения о человеке"));
  panel.append(node("p", "record-path", current.path));
  if (personal) panel.append(node("p", "muted", uiText("Открыты общие и личные сведения.")));
  const layout = node("div", "profile-layout");
  layout.append(panel);
  view.append(layout);
  const list = node("div", "person-facts");
  panel.append(list);
  renderLastSaveBanner(helpers, panel, id, personal, state.getLastSave(), () => state.setLastSave(null));
  renderPersonFacts(helpers, {
    id, personal, endpoint, binding, directions, list, remember,
    clearSubmitted(submitted) {
      // The card can be reopened and edited again before the POST finishes.
      if (state.correctionDrafts.get(draftKey) === submitted) remember(null);
    },
    getCurrent: () => current,
    setCurrent: next => { current = next; },
    getDraft: () => draft
  });
  await personTeams(layout, current);
  const skillsHost = node("div");
  view.append(skillsHost);
  const boundApi = binding ? (ep, payload) => api(ep, payload, binding) : api;
  await mountTargetContextSkills(skillsHost, {
    api: boundApi,
    target: {kind: "person", id},
    targetTitle: current.name || id,
    vaultName: vault || "",
  });
}
