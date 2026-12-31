import {uiText} from "../shared/i18n.js";
import {showToast} from "../shared/toast.js";
import {icon} from "../shared/icons.js";

export const supportsOcr = path => /\.(?:png|jpe?g|webp|heic|heif|tiff?|bmp|gif|pdf)$/i.test(path);

/**
 * Build a shared OCR trigger button for an Inbox attachment path.
 * @param {{button: Function, api: Function}} helpers
 * @param {{path: string, binding?: string, onSuccess?: (out: any, btn: HTMLElement) => void | Promise<void>, onDone?: () => void | Promise<void>}} options
 * @returns {HTMLButtonElement}
 */
export function createOcrButton({button, api}, {path, binding, onSuccess, onDone}) {
  const title = uiText("Распознать текст (OCR)");
  const action = button(title, "intake-action", async () => {
    if (action.disabled) return;
    action.disabled = true;
    action.textContent = uiText("Распознаём текст…");
    let succeeded = false;
    try {
      const out = await api("inbox/ocr", {path}, binding);
      succeeded = true;
      showToast(uiText("Текст распознан и сохранён в Inbox"), {kind: "ok"});
      if (onSuccess) await onSuccess(out, action);
      if (onDone) await onDone();
    } catch (error) {
      showToast(error.message, {kind: "error"});
    } finally {
      if (!succeeded || action.isConnected) {
        action.disabled = false;
        action.textContent = title;
      }
    }
  });
  return action;
}
const boundPasteDocs = new WeakSet();

/** @param {{path: string, alreadyProcessed?: boolean, revision?: string}} saved */
export function captureURL(saved) {
  const text = /\.(?:md|txt)$/i.test(saved.path);
  if (saved.alreadyProcessed) {
    if (!saved.revision) return "";
    return (text ? "/original/" : "/attachment/") + encodeURIComponent(saved.revision);
  }
  return text ? "#inbox?" + new URLSearchParams({path: saved.path}) : "";
}

/** @param {HTMLFormElement} form @param {HTMLButtonElement} save */
export function bindCaptureShortcut(form, save) {
  save.setAttribute("aria-keyshortcuts", "Control+Enter Meta+Enter");
  save.title = /Mac|iPhone|iPad/.test(globalThis.navigator?.platform || "") ? "⌘ Enter" : "Ctrl + Enter";
  form.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.isComposing || !(event.metaKey || event.ctrlKey)) return;
    event.preventDefault();
    if (!save.disabled && !event.repeat) form.requestSubmit(save);
  });
}

/** @param {Function} api @param {string} text @param {string} [title] */
export async function saveInboxText(api, text, title = "") {
  if (!text.trim()) throw new Error(uiText("Введите текст для сохранения."));
  if (new Blob([text]).size > 1024 * 1024) throw new Error(uiText("Текст больше 1 МиБ. Выберите его как файл."));
  return api("inbox/text", {text, ...(title.trim() ? {title: title.trim()} : {})});
}

function bindPasteListener(doc) {
  if (!doc || boundPasteDocs.has(doc) || typeof doc.addEventListener !== "function") return;
  boundPasteDocs.add(doc);
  // A paste on the open Inbox can start at the page, a field, or the file picker.
  doc.addEventListener("paste", event => {
    const composer = doc.querySelector?.(".inbox-capture");
    if (!composer || !event.clipboardData) return;
    // Pasting into search or an open dialog must never start a file upload.
    if (!composer.contains(event.target) && event.target?.closest?.("input,textarea,[contenteditable=true],dialog")) return;
    const data = event.clipboardData;
    const plain = data.getData("text/plain");
    const editable = event.target?.closest?.("input:not([type=file]),textarea,[contenteditable=true]");
    let files = Array.from(data.files);
    if (!files.length) files = Array.from(data.items).filter(item => item.kind === "file").map(item => item.getAsFile()).filter(Boolean);
    // Office may also supply a bitmap of the selected text or cells.
    if (editable && plain) files = files.filter(file => !file.type.startsWith("image/"));
    if (files.length) composer.dispatchEvent(new CustomEvent("inbox-files", {detail: files}));
    if (editable && plain) return; // Keep native insertion, selection replacement and undo.
    if (!files.length && !plain) return;
    const draft = composer.querySelector("textarea");
    if (plain && draft.readOnly) return;
    event.preventDefault();
    if (plain) {
      const end = draft.value.length;
      draft.setRangeText((end ? "\n" : "") + plain, end, end, "end");
      draft.focus();
    }
  });
}

function captureForm(node) {
  const form = node("form", "capture-form");
  form.setAttribute("aria-label", uiText("Записать текст"));
  const title = node("input");
  title.name = "title";
  title.placeholder = uiText("Название (необязательно)");
  title.setAttribute("aria-label", title.placeholder);
  const text = node("textarea");
  text.name = "text";
  text.rows = 3;
  text.required = true;
  text.setAttribute("aria-label", uiText("Текст"));
  text.placeholder = uiText("Вставьте заметку или фрагмент переписки…");
  const feedback = node("div", "capture-feedback");
  feedback.setAttribute("aria-live", "polite");
  const save = node("button", "button button-primary", uiText("Сохранить текст"));
  save.type = "submit";
  bindCaptureShortcut(form, save);
  const actions = node("div", "capture-actions");
  actions.append(save, node("kbd", "", save.title));
  form.append(title, text, actions, feedback);
  return {form, title, text, feedback, save};
}

export function capturePanel({node, link, button, notice, api}, onSaved) {
  const grid = node("div", "work-panel inbox-capture");
  bindPasteListener(grid.ownerDocument || globalThis.document);
  const {form, title, text, feedback, save} = captureForm(node);
  form.addEventListener("input", () => feedback.replaceChildren());

  function receipt(saved) {
    const line = node("p", "capture-receipt");
    line.append(saved.alreadyProcessed ? uiText("Уже разобрано · ") : uiText("Сохранено · "));
    const path = node("code", "", saved.path);
    const href = captureURL(saved);
    if (href) {
      const source = link("", href, "text-link");
      if (href.startsWith("/attachment/")) source.download = "";
      source.append(path);
      line.append(source);
    } else line.append(path);
    if (!saved.alreadyProcessed && supportsOcr(saved.path)) {
      line.append(" ", createOcrButton({button, api}, {
        path: saved.path,
        onSuccess(out, ocrBtn) {
          ocrBtn.replaceWith(node("span", "capture-help", " · " + uiText("Текст: ") + out.path));
        },
        onDone: async () => { if (grid.isConnected) await onSaved(); },
      }));
    }
    return line;
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (save.disabled) return;
    feedback.replaceChildren();
    save.disabled = text.readOnly = title.readOnly = true;
    save.textContent = uiText("Сохраняем…");
    try {
      const saved = await saveInboxText(api, text.value, title.value);
      form.reset();
      feedback.append(receipt(saved));
      if (grid.isConnected) await onSaved();
    } catch (error) {
      feedback.append(notice(error.message));
      text.focus();
    } finally {
      save.disabled = text.readOnly = title.readOnly = false;
      save.textContent = uiText("Сохранить текст");
    }
  });

  const filesPanel = node("section", "capture-files");
  filesPanel.setAttribute("aria-label", uiText("Файлы и скриншоты"));
  const picker = node("input");
  picker.type = "file";
  picker.multiple = true;
  picker.hidden = true;
  const zone = button("", "capture-drop", () => picker.click());
  const badge = node("span", "capture-icon");
  badge.append(icon("upload", 20));
  const label = node("span");
  label.append(node("strong", "", uiText("Выбрать файлы")), " ", uiText("или перетащите их сюда"));
  zone.append(badge, label);
  const hint = node("span", "capture-help", uiText("Скриншот можно вставить из буфера. До 32 МиБ на файл."));
  zone.append(hint);
  const uploads = node("ul", "capture-uploads");
  uploads.setAttribute("aria-live", "polite");
  filesPanel.append(zone, picker);

  async function upload(file, row) {
    row.replaceChildren(node("span", "capture-help", uiText("Сохраняем ") + file.name + "…"));
    if (file.size > 32 * 1024 * 1024) {
      row.replaceChildren(notice(file.name + uiText(" — файл больше 32 МиБ.")));
      return;
    }
    try {
      const result = await api("inbox/file?" + new URLSearchParams({name: file.name}), file);
      row.replaceChildren(receipt(result));
    } catch (error) {
      row.replaceChildren(notice(file.name + " — " + error.message),
        button(uiText("Повторить загрузку"), "intake-action", async () => {
          if (await upload(file, row) && grid.isConnected) await onSaved();
        }));
      return;
    }
    return true;
  }

  async function addFiles(files) {
    let saved = false;
    for (const file of files) {
      const row = node("li");
      uploads.append(row);
      if (await upload(file, row)) saved = true;
    }
    if (saved && grid.isConnected) await onSaved();
  }

  picker.addEventListener("change", () => {
    const files = Array.from(picker.files);
    picker.value = "";
    addFiles(files);
  });
  grid.addEventListener("inbox-files", event => addFiles(event.detail));
  grid.addEventListener("dragover", event => {
    if (!event.dataTransfer?.types.includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    zone.classList.add("drag-over");
  });
  grid.addEventListener("dragleave", event => {
    if (!grid.contains(event.relatedTarget)) zone.classList.remove("drag-over");
  });
  grid.addEventListener("drop", event => {
    zone.classList.remove("drag-over");
    const files = Array.from(event.dataTransfer?.files || []);
    if (!files.length) return;
    event.preventDefault();
    addFiles(files);
  });
  grid.append(form, filesPanel, uploads);
  return grid;
}
