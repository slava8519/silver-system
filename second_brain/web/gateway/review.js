import {uiText, uiLocale} from "../shared/i18n.js";
import {node, button, labelled, notice} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {showToast} from "../shared/toast.js";

const secondary = "button button-secondary";

async function fingerprint(text) {
  // Hash exactly what Gateway supplied. Re-encoding JSON can change key order and number spelling.
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, "0")).join("");
}

function confirmIntent(content, item, confirm) {
  const input = node("textarea");
  input.rows = 4;
  input.autocomplete = "off";
  input.spellcheck = false;
  input.maxLength = 4 * 1024 * 1024 + 1024; // UTF-8 argument budget plus the tool name and JSON wrapper.
  input.dir = "ltr";
  const preview = node("pre", "gateway-preview");
  const hint = node("p", "muted", uiText("Сверьте номер запроса, объект, ревизию и все изменения с предпросмотром. Разрешение действует один раз в этом сеансе."));
  const message = node("p", "gateway-warning");
  message.setAttribute("role", "status");
  function inspect() {
    confirm.disabled = true;
    const value = input.value.trim();
    message.textContent = preview.textContent = "";
    if (!value) return;
    try {
      const data = JSON.parse(value);
      if (Array.isArray(data) && data.length === 2 && data[0] === item.tool && data[1] && typeof data[1] === "object") {
        preview.textContent = JSON.stringify(data, null, 2);
        confirm.disabled = false;
        return;
      }
    } catch {}
    message.textContent = uiText("Вставьте полную строку JSON для этого инструмента.");
  }
  input.addEventListener("input", inspect);
  confirm.disabled = true;
  content.append(hint, labelled(uiText("Строка JSON из ответа Gateway"), input), preview, message,
    node("p", "muted", uiText("Браузер сверяет запрос по отпечатку. Аргументы остаются в этом окне.")));
  return input;
}

function review(trigger, item, approve, save, updated) {
  if (editorDialogOpen()) return;
  const content = node("div", "dialog-form gateway-dialog");
  const title = approve ? uiText("Разрешить изменение?") : uiText("Сверить результат");
  const actions = node("div", "work-tools");
  const error = node("div");
  let busy = false;
  const cancel = button(uiText("Отмена"), secondary, () => dialog.requestClose());
  const confirm = button(approve ? uiText("Разрешить один раз") : uiText("Результат проверен"), "button button-primary", async () => {
    if (busy || confirm.disabled) return;
    busy = confirm.disabled = cancel.disabled = true;
    if (input) input.readOnly = true;
    try {
      const fields = input ? {confirmation:await fingerprint(input.value.trim())} : {};
      const state = await save({operation:item.id, ...fields});
      dialog.close();
      updated(state);
      showToast(approve ? uiText("Разрешено. Вернитесь в тот же сеанс клиента.") : uiText("Проверка отмечена."), {kind:"ok"});
    } catch (reason) {
      const conflict = uiText("Запрос изменился, истёк или не совпадает. Закройте окно и обновите список.");
      error.replaceChildren(notice(reason.status === 409 ? conflict : reason.message));
      cancel.disabled = busy = false;
      // Only a definitive validation rejection allows a retry without checking the ledger.
      if ([400, 422].includes(reason.status)) {
        if (input) input.readOnly = false;
        confirm.disabled = false;
      }
      cancel.focus();
    }
  });
  const input = approve ? confirmIntent(content, item, confirm) : null;
  if (!input) {
    content.append(node("p", "", uiText("Сопоставьте квитанцию со свежим чтением по ID, проверьте ревизию и историю карточки. До сверки не повторяйте запись.")),
      node("p", "muted", uiText("Отметка снимает запрет повтора этого запроса. Она не запускает запись и не меняет карточку.")));
  }
  actions.append(cancel, confirm);
  content.append(error, actions);
  const dialog = openEditorDialog({title, trigger, context:item.tool + " · " + item.id, content,
    size:"compact", initialFocus:input || cancel, isDirty:() => false, isBusy:() => busy});
}

export function reviewQueue(local, save, updated) {
  const panel = node("div", "gateway-review");
  const needsOwner = document.querySelector('meta[name="brain-vault"]')?.getAttribute("data-owner") === "0";
  if (local.unresolved) {
    panel.append(node("h3", "gateway-warning", uiText("Исход записи неизвестен") + " · " + local.unresolved),
      node("p", "", uiText("Проверьте записи по номеру операции. Повторять запрос сейчас опасно.")));
  }
  function entry(item, approve) {
    const row = node("div", "gateway-review-row");
    const date = new Date(approve ? item.expires : item.time).toLocaleString(uiLocale);
    const description = node("div");
    description.append(node("code", "", item.tool + " · " + item.id),
      node("p", "muted", (approve ? uiText("Запрос действует до ") : "") + date));
    row.append(description);
    if (item.approved) {
      row.append(node("span", "", uiText("Разрешено на один вызов")));
    } else if (!needsOwner) {
      const action = button(approve ? uiText("Сверить запрос") : uiText("Сверить результат"), secondary,
        () => review(action, item, approve, save, updated));
      action.dataset.action = approve ? "approve" : "reconcile";
      if (approve) action.dataset.confirmation = item.id;
      row.append(action);
    }
    panel.append(row);
  }
  if (needsOwner && (local.unknown.length || local.pending.some(item => !item.approved))) {
    panel.append(node("p", "gateway-warning", uiText("Для сверки нужны права владельца. Они доступны во вкладке, открытой через помощника в системном браузере.")));
  }
  for (const item of local.unknown) entry(item, false);
  if (local.pending.length) panel.append(node("h3", "", uiText("Запросы подтверждения")));
  for (const item of local.pending) entry(item, true);
  return panel;
}
