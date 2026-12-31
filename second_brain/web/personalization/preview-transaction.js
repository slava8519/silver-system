import {uiText} from "../shared/i18n.js";
import {button, el, node, notice, option} from "../shared/dom.js";

const DEFAULT_CONFLICT_CODES = new Set(["stale_revision", "review_required", "conflict"]);

/**
 * Show an action error in `previewBox`, appending an "Обновить ревизию" button
 * when the error represents a revision conflict.
 */
export function showConflictRefreshError({
  previewBox,
  invalidate,
  error,
  describeError,
  conflictCodes = DEFAULT_CONFLICT_CODES,
  onConflict = null,
  onRefreshConflict = null,
}) {
  invalidate(false);
  previewBox.replaceChildren(notice(describeError(error)));
  const code = error?.payload?.code || error?.payload?.error || error?.code
    || (error?.status === 409 ? "conflict" : "") || error?.message || "";
  if (!conflictCodes.has(code) || !onRefreshConflict) return;
  onConflict?.(code);
  const refreshBtn = button(uiText("Обновить ревизию"), "pager-action", async () => {
    refreshBtn.disabled = true;
    try {
      await onRefreshConflict();
    } catch (err) {
      if (previewBox.isConnected) previewBox.replaceChildren(notice(describeError(err)));
    }
  });
  previewBox.append(refreshBtn);
}

/**
 * Shared preview -> one-time token -> apply transaction state machine for
 * personalization editors (context skills, glossary, starter packs).
 */
export function createPreviewTransaction({
  host,
  previewBox,
  getRevision,
  setRevision,
  buildPayload,
  requestPreview,
  requestApply,
  renderPreview,
  describeError,
  onApplied = null,
  onRefreshConflict = null,
  onConflict = null,
  onStateChange = null,
  isPreviewBlocked = () => false,
  isApplyBlocked = () => false,
  requireUnchangedOnError = false,
  conflictCodes = DEFAULT_CONFLICT_CODES,
  staleFormMessage = uiText("Форма изменилась во время проверки. Нажмите «Проверить изменения» снова."),
}) {
  const st = {
    previewing: false,
    applying: false,
    editSeq: 0,
    previewSeq: 0,
    reviewed: null,
  };

  function sync() {
    onStateChange?.(st);
  }

  function invalidate(bump = true) {
    if (bump) st.editSeq += 1;
    st.reviewed = null;
    sync();
  }

  function showError(error) {
    showConflictRefreshError({
      previewBox, invalidate, error, describeError, conflictCodes, onConflict, onRefreshConflict,
    });
  }

  async function runPreview() {
    if (isPreviewBlocked() || st.previewing || st.applying) return;
    const payload = buildPayload(true);
    if (!payload) return;
    const seqAtStart = st.editSeq;
    const mySeq = ++st.previewSeq;
    const payloadKey = JSON.stringify(payload);
    st.previewing = true;
    invalidate(false);
    previewBox.replaceChildren(node("span", "muted", uiText("Сверяем…")));
    try {
      const res = await requestPreview({payload, revision: getRevision()});
      if (!host.isConnected || mySeq !== st.previewSeq) return;
      if (seqAtStart !== st.editSeq || JSON.stringify(buildPayload(false)) !== payloadKey) {
        st.reviewed = null;
        previewBox.replaceChildren(node("p", "muted", staleFormMessage));
        return;
      }
      const nextRev = res?.revision || getRevision();
      setRevision(nextRev);
      st.reviewed = {payload, payloadKey, editSeq: seqAtStart, revision: nextRev, token: res?.token};
      renderPreview(res, payload);
    } catch (error) {
      if (host.isConnected && mySeq === st.previewSeq && (!requireUnchangedOnError || seqAtStart === st.editSeq)) {
        showError(error);
      }
    } finally {
      if (mySeq === st.previewSeq) {
        st.previewing = false;
        if (host.isConnected) sync();
      }
    }
  }

  async function runApply(event = null) {
    if (isApplyBlocked() || st.previewing || st.applying || !st.reviewed || (event && event.isTrusted === false)) return;
    if (st.reviewed.editSeq !== st.editSeq || JSON.stringify(buildPayload(false)) !== st.reviewed.payloadKey) {
      invalidate(false);
      return;
    }
    st.applying = true;
    sync();
    try {
      const result = await requestApply({
        payload: st.reviewed.payload,
        revision: st.reviewed.revision,
        token: st.reviewed.token,
      });
      await onApplied?.(result);
    } catch (error) {
      if (host.isConnected) showError(error);
    } finally {
      st.applying = false;
      if (host.isConnected) sync();
    }
  }

  return {
    state: st,
    invalidate,
    runPreview,
    runApply,
    showError,
    isBusy: () => st.previewing || st.applying,
    canApply: () => Boolean(!st.previewing && !st.applying && st.reviewed && st.reviewed.editSeq === st.editSeq),
  };
}

/**
 * Shared `.pref-switch` accessible toggle button for personalization mode switches.
 */
export function buildToggleSwitch({title, checked, disabled = false, dataset = {}, describedBy = "", onClick}) {
  const toggle = button("", "pref-switch", onClick);
  for (const [k, v] of Object.entries(dataset)) toggle.dataset[k] = v;
  toggle.setAttribute("role", "switch");
  toggle.setAttribute("aria-label", title);
  toggle.setAttribute("aria-checked", String(Boolean(checked)));
  if (describedBy) toggle.setAttribute("aria-describedby", describedBy);
  toggle.disabled = Boolean(disabled);
  const label = toggle.disabled && checked ? uiText("На паузе") : checked ? uiText("Вкл") : uiText("Выкл");
  toggle.append(node("span", "", label), el("i", {"aria-hidden": "true"}));
  return toggle;
}

/**
 * Populate a `<select>` with `{id, title}` scope items, optionally adding an "All" option.
 */
export function populateScopeSelect(select, items = [], {allLabel = "", preserveValue = false} = {}) {
  const prev = preserveValue ? select.value : "";
  select.replaceChildren();
  if (allLabel) select.append(option("", allLabel));
  for (const item of items) select.append(option(item.id, item.title || item.id));
  if (preserveValue && prev && items.some(item => item.id === prev)) select.value = prev;
  return select;
}

/**
 * Create a paired direction + project `<select>` control set populated from catalog lists.
 */
export function buildDirectionProjectSelects({
  directions = [],
  projects = [],
  dirName = "directionId",
  projName = "projectId",
  dirAllLabel = "",
  projAllLabel = "",
} = {}) {
  const dirSel = populateScopeSelect(el("select", {name: dirName}), directions, {allLabel: dirAllLabel});
  const projSel = populateScopeSelect(el("select", {name: projName}), projects, {allLabel: projAllLabel});
  return {dirSel, projSel};
}
