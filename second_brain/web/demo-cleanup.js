import {demoText} from "./demo-language.js";
import {workspaceLink} from "./obsidian-workspace.js";

const endpoint = "demo-cleanup";

function openWorkspace(result) {
  // A hash-only navigation would leave the old demo document and its scripts running.
  const receipt = {archive:result.archive, removeCount:result.removeCount, keepCount:result.keepCount};
  history.replaceState({...history.state, cleanupReceipt:receipt}, "", workspaceLink("/#overview", location.href));
  location.reload();
}

export function cleanupNotice(node) {
  const receipt = history.state?.cleanupReceipt;
  if (!receipt) return null;
  const state = {...history.state};
  delete state.cleanupReceipt;
  history.replaceState(state, "", location.href);
  const notice = node("div", "cleanup-receipt");
  notice.setAttribute("role", "status");
  notice.append(node("strong", "", demoText("Открыто рабочее хранилище.", "Your workspace is open.")));
  if (Number.isSafeInteger(receipt.removeCount) && Number.isSafeInteger(receipt.keepCount)) {
    notice.append(node("p", "", demoText("Учебных файлов в архиве — ", "Demo files archived: ") + receipt.removeCount
      + demoText(". Осталось в хранилище — ", ". Demo files kept: ") + receipt.keepCount + "."));
  }
  if (receipt.archive && receipt.removeCount !== 0) {
    const path = node("p", "", demoText("ZIP-архив в хранилище — ", "ZIP archive in the vault: "));
    path.append(node("code", "", receipt.archive));
    notice.append(path);
  }
  return notice;
}

export async function mountCleanup(host, api, node, {guide=false}={}) {
  host.hidden = true;
  try {
    const state = await api(endpoint);
    if (!host.isConnected) return;
    if (guide && state.cleaned) { openWorkspace(state); return; }
    if (!state.available || state.cleaned) return;
  } catch (error) {
    // A normal vault has no cleanup control. The guide can retry a failed preview.
    if (!guide || error.status === 404 || !host.isConnected) return;
  }
  function button(label, style, action) {
    const el = node("button", "button " + style, label);
    el.type = "button";
    el.addEventListener("click", action);
    return el;
  }
  const trigger = button(demoText("Убрать демоданные", "Remove demo data"), "button-secondary", open);
  trigger.setAttribute("aria-haspopup", "dialog");
  host.append(trigger);
  host.hidden = false;

  function open() {
    const dialog = node("dialog", "cleanup-dialog");
    const title = node("h2", "", demoText("Убрать демоданные?", "Remove demo data?"));
    title.id = "cleanup-title";
    dialog.setAttribute("aria-labelledby", title.id);
    const details = node("div", "cleanup-details");
    details.setAttribute("aria-live", "polite");
    const status = node("p", "cleanup-status");
    status.setAttribute("role", "status");
    const tools = node("div", "cleanup-actions");
    const cancel = button(demoText("Отмена", "Cancel"), "button-secondary", () => dialog.close());
    const retry = button(demoText("Обновить предпросмотр", "Refresh preview"), "button-secondary", preview);
    const apply = button(demoText("Перенести в архив и продолжить", "Archive and continue"), "button-primary", submit);
    cancel.autofocus = true;
    tools.append(cancel, retry, apply);
    dialog.append(title, details, status, tools);
    host.append(dialog);
    let revision, saving = false, unavailable = false;
    dialog.addEventListener("cancel", e => { if (saving) e.preventDefault(); });
    dialog.addEventListener("close", () => {
      dialog.remove();
      if (unavailable) host.hidden = true;
    }, {once:true});
    dialog.showModal();
    preview();

    function failure(error) {
      revision = null;
      apply.hidden = true;
      retry.hidden = false;
      status.classList.add("field-error");
      details.replaceChildren();
      status.textContent = error.status === 409
        ? error.message + demoText(" Обновите предпросмотр перед подтверждением.", " Refresh the preview before confirming.")
        : error.message;
    }
    async function preview() {
      revision = null;
      details.replaceChildren();
      retry.hidden = apply.hidden = true;
      status.classList.remove("field-error");
      status.textContent = demoText("Проверяем учебные файлы…", "Checking demo files…");
      try {
        const state = await api(endpoint);
        if (!dialog.open || !dialog.isConnected) return;
        if (state.cleaned) { openWorkspace(state); return; }
        if (!state.available) {
          unavailable = true;
          cancel.textContent = demoText("Закрыть", "Close");
          status.textContent = demoText("В этом хранилище нет учебных файлов для архива.", "This vault has no demo files to archive.");
          return;
        }
        if (typeof state.revision !== "string" || !state.revision ||
            ![state.removeCount, state.keepCount].every(n => Number.isSafeInteger(n) && n >= 0)) {
          throw new Error(demoText("Не удалось прочитать результат проверки учебных файлов.", "Could not read the demo file check result."));
        }
        const counts = node("dl", "cleanup-counts");
        for (const [label, value] of [[demoText("Учебных файлов в ZIP-архив", "Demo files to archive"),state.removeCount],[demoText("Учебных файлов останется", "Demo files to keep"),state.keepCount]]) {
          const row = node("div");
          row.append(node("dt", "", label), node("dd", "", value));
          counts.append(row);
        }
        details.append(node("p", "", demoText("После подтверждения откроется рабочее хранилище. Ваши записи сохранятся вместе с учебными файлами, которые вы изменили или связали со своими материалами.", "After confirmation, the workspace opens. Your records stay in the vault, along with demo files you edited or linked to your own material.")), counts);
        revision = state.revision;
        status.textContent = "";
        apply.textContent = state.removeCount ? demoText("Перенести в архив и продолжить", "Archive and continue") : demoText("Перейти к работе", "Open workspace");
        apply.hidden = false;
      } catch (error) {
        if (dialog.open && dialog.isConnected) failure(error);
      }
    }
    async function submit() {
      if (saving || !revision) return;
      saving = true;
      cancel.disabled = apply.disabled = true;
      status.textContent = demoText("Готовим рабочее хранилище…", "Preparing the workspace…");
      try {
        const result = await api(endpoint, {revision});
        if (!result.cleaned) throw new Error(demoText("Проверьте состояние хранилища в новом предпросмотре.", "Refresh the preview to check the vault again."));
        openWorkspace(result);
      } catch (error) {
        saving = false;
        cancel.disabled = apply.disabled = false;
        failure(error);
        retry.focus();
      }
    }
  }
}
