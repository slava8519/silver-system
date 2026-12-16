import {uiText} from "./i18n.js";
import {isConflictError} from "./conflict.js";
import {editorDialogOpen, guardEditor, openEditorDialog} from "./editor-dialog.js";

// A card and a report have different write operations, but share a draft, revision
// check, conflict review and save lifecycle. Values are those of the displayed controls.
export function documentForm(ui, {form, fields, original, read, valuesOf, save, onSaved, dialog = null, cancel = null, reconcile = null,
  saveLabel = uiText("Сохранить")}) {
  if (editorDialogOpen()) return;
  const {node, button, notice} = ui;
  const entries = Object.entries(fields);
  const values = () => Object.fromEntries(entries.map(([key, field]) => [key, field.value]));
  let base = values(), revision = original?.revision, busy = false, reviewing = false;
  // An older template version can be chosen as the starting draft. Its intentional
  // differences from the current file must survive a later conflict.
  let mergeBase = original ? valuesOf(original) : base;
  const dirty = () => entries.some(([key, field]) => field.value !== base[key]) || Boolean(dialog?.isDirty?.());
  const feedback = node("div", "editor-feedback");
  const submit = node("button", "button button-primary", saveLabel);
  submit.type = "submit";
  const actions = node("div", "work-tools editor-actions");
  actions.append(submit);
  if (cancel) actions.append(cancel);
  else if (dialog) actions.append(button(uiText("Отменить"), "button button-secondary", () => session.requestClose()));
  form.append(feedback, actions);
  const session = dialog
    ? openEditorDialog({size:"full", ...dialog, content:form, isDirty:dirty, isBusy:() => busy})
    : guardEditor({content:form, isBusy:() => busy});

  async function compare() {
    const latest = await read();
    if (!form.isConnected) return;
    const current = valuesOf(latest);
    const differences = node("details", "editor-differences");
    differences.open = true;
    differences.append(node("summary", "", uiText("Текущая версия файла")));
    for (const [key, field] of entries) {
      if (current[key] === mergeBase[key]) continue;
      const label = field.labels?.[0]?.textContent || field.name;
      differences.append(node("strong", "", label), node("pre", "record-body", current[key] || uiText("Поле пусто")));
    }
    if (differences.childElementCount === 1) differences.append(node("p", "muted", uiText("Изменились другие данные файла.")));
    reviewing = true;
    feedback.append(differences, button(uiText("Сверил с файлом — продолжить правку"), "button button-secondary", () => {
      const warnings = [];
      for (const [key, field] of entries) {
        if (field.value === current[key] || mergeBase[key] === current[key]) continue;
        const change = field.value === mergeBase[key] ? {value: current[key]} :
          reconcile?.({key, draft: field.value, base: mergeBase[key], current: current[key]});
        if (change?.warning) warnings.push(notice(change.warning));
        if (change?.value !== undefined && change.value !== field.value) {
          field.value = change.value;
          field.dispatchEvent(new Event("input", {bubbles:true}));
        }
      }
      base = mergeBase = current;
      revision = latest.revision;
      reviewing = false;
      submit.disabled = false;
      feedback.replaceChildren(node("p", "muted", uiText("Проверьте текст и сохраните правку.")));
      if (warnings.length) feedback.append(...warnings, differences);
    }));
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (busy || reviewing) return;
    busy = true;
    submit.disabled = true;
    // Freeze both the fields and the formatting toolbar while this draft is being saved.
    form.inert = true;
    form.setAttribute("aria-busy", "true");
    submit.textContent = uiText("Сохранение…");
    feedback.replaceChildren();
    try {
      const result = await save(values(), base, revision);
      if (!form.isConnected) return;
      session.close();
      onSaved(result);
    } catch (error) {
      if (!form.isConnected) return;
      feedback.replaceChildren(notice(error.message));
      if (read && isConflictError(error)) {
        try { await compare(); }
        catch (readError) { feedback.append(notice(readError.message)); }
      }
      feedback.scrollIntoView({block:"nearest"});
    } finally {
      if (!form.isConnected) session.close();
      busy = false;
      form.inert = false;
      form.removeAttribute("aria-busy");
      submit.textContent = saveLabel;
      submit.disabled = reviewing;
      if (form.isConnected && !form.contains(document.activeElement)) {
        (feedback.querySelector("button") || submit).focus({preventScroll:true});
      }
    }
  });
  return session;
}
