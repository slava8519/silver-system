import {uiText} from "../shared/i18n.js";
import {button, el, labelled, option} from "../shared/dom.js";
import {describeContextError} from "./context-labels.js";

const ELIGIBLE_STATUSES = new Set(["active", "paused"]);

function isEligibleSkill(row) {
  return Boolean(row && (!row.kind || row.kind === "context_skill") && (!row.status || ELIGIBLE_STATUSES.has(row.status)));
}

function mergeUniqueRows(existing, incoming, filterRow) {
  const seen = new Set(existing.map(r => r.id));
  const next = [...existing];
  for (const row of incoming) {
    if (row?.id && (!filterRow || filterRow(row)) && !seen.has(row.id)) {
      seen.add(row.id);
      next.push(row);
    }
  }
  return next;
}

/**
 * Shared async debounced search + paginated "Show more" picker controller
 * used by Context Skills (`mountSkillPicker`) and Glossary (`mountGlossaryMergePicker`).
 */
export function mountPaginatedPicker({
  search,
  select,
  moreBtn,
  fetchPage = null,
  filterRow = null,
  renderOptions,
  initialItems = [],
  onError = null,
  onLocalInput = null,
  debounceMs = 180,
  pageSize = 50,
}) {
  const isRemote = typeof fetchPage === "function";
  const st = {
    loaded: mergeUniqueRows([], initialItems, filterRow),
    nextOffset: null,
    loading: false,
    listSeq: 0,
    timer: null,
  };

  function syncMore() {
    if (!moreBtn) return;
    moreBtn.hidden = st.nextOffset == null;
    moreBtn.disabled = st.loading;
  }

  async function loadPage(offset = 0, append = false) {
    if (!isRemote) {
      renderOptions(st.loaded);
      return;
    }
    const mySeq = ++st.listSeq;
    st.loading = true;
    syncMore();
    try {
      const data = await fetchPage({query: search.value.trim(), offset, limit: pageSize});
      if (!select.isConnected || mySeq !== st.listSeq) return;
      const rows = (data?.items || []).filter(row => !filterRow || filterRow(row));
      st.loaded = append ? mergeUniqueRows(st.loaded, rows, filterRow) : mergeUniqueRows([], rows, filterRow);
      st.nextOffset = data?.nextOffset != null && data.nextOffset > offset ? data.nextOffset : null;
      renderOptions(st.loaded);
    } catch (err) {
      if (!select.isConnected || mySeq !== st.listSeq) return;
      st.nextOffset = null;
      onError?.(err);
    } finally {
      if (mySeq === st.listSeq) {
        st.loading = false;
        syncMore();
      }
    }
  }

  moreBtn?.addEventListener("click", () => {
    if (st.nextOffset != null && !st.loading) loadPage(st.nextOffset, true);
  });

  search.addEventListener("input", () => {
    if (st.timer != null) clearTimeout(st.timer);
    if (!isRemote) {
      onLocalInput ? onLocalInput() : renderOptions(st.loaded);
      return;
    }
    st.timer = setTimeout(() => {
      st.timer = null;
      if (select.isConnected) loadPage(0, false);
    }, debounceMs);
  });

  search.addEventListener("keydown", ev => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      if (st.timer != null) {
        clearTimeout(st.timer);
        st.timer = null;
      }
      loadPage(0, false);
    }
  });

  syncMore();
  return {
    getLoaded: () => st.loaded,
    loadPage,
    isLoading: () => st.loading,
  };
}

function visiblePickerSkills(st) {
  const q = st.search.value.trim();
  const loaded = st.pager.getLoaded();
  const base = !q && st.pinnedSkill ? mergeUniqueRows([st.pinnedSkill], loaded, isEligibleSkill) : [...loaded];
  if (!q && st.pinningId && !base.some(s => s.id === st.pinningId)) {
    base.unshift({id: st.pinningId, title: st.pinningId, version: 1, status: "active"});
  }
  if (typeof st.ctx.request !== "function" && q) {
    const low = q.toLowerCase();
    return base.filter(s => (s.title || "").toLowerCase().includes(low) || s.id.toLowerCase().includes(low));
  }
  return base;
}

function fillPickerOptions(st) {
  const visible = visiblePickerSkills(st);
  const prevSelected = st.selectedId;
  st.picker.replaceChildren();
  if (!visible.length) {
    st.picker.append(option("", uiText("Подходящих навыков не найдено")));
    st.picker.value = "";
    if (st.selectedId) {
      st.selectedId = "";
      st.loadedSkillId = "";
      st.previewBox.textContent = "";
    }
    return;
  }
  const hasSelected = Boolean(prevSelected && visible.some(s => s.id === prevSelected));
  if (!hasSelected) st.picker.append(option("", uiText("Выберите навык…")));
  for (const s of visible) {
    const ver = s.version != null ? ` · v${s.version}` : "";
    st.picker.append(option(s.id, `${s.title || s.id}${ver}`));
  }
  st.picker.value = hasSelected ? prevSelected : "";
  if (!hasSelected && st.selectedId) {
    st.selectedId = "";
    st.loadedSkillId = "";
    st.previewBox.textContent = "";
  }
}

async function loadPickerDetail(st, targetId, {pin = false} = {}) {
  if (!targetId) {
    st.loadedSkillId = "";
    st.previewBox.textContent = "";
    st.onSelectionChange?.();
    return;
  }
  if (typeof st.ctx.request !== "function") {
    const hit = visiblePickerSkills(st).find(s => s.id === targetId);
    st.loadedSkillId = targetId;
    st.previewBox.textContent = hit && hit.body != null ? hit.body : "";
    st.onSelectionChange?.();
    return;
  }
  const mySeq = ++st.detailSeq;
  st.loadedSkillId = "";
  st.previewBox.textContent = uiText("Загружаем текст навыка…");
  st.onSelectionChange?.();
  try {
    const d = await st.ctx.request("detail", {id: targetId});
    if (!st.picker.isConnected || mySeq !== st.detailSeq || st.picker.value !== targetId) return;
    if (pin) st.pinningId = "";
    if (d?.status && !ELIGIBLE_STATUSES.has(d.status)) {
      if (pin) {
        st.pinnedSkill = null;
        st.selectedId = "";
        fillPickerOptions(st);
      }
      st.loadedSkillId = "";
      st.previewBox.textContent = describeContextError({payload: {code: d.status === "needs_review" ? "needs_review" : "invalid_transition"}});
      st.onSelectionChange?.();
      return;
    }
    if (pin || targetId === st.initialSkillId) {
      st.pinnedSkill = {
        id: d?.id || targetId,
        title: d?.fields?.title || d?.title || targetId,
        version: d?.version ?? 1,
        status: d?.status || "active",
      };
      fillPickerOptions(st);
    }
    st.loadedSkillId = targetId;
    st.previewBox.textContent = d?.body || "";
    st.onSelectionChange?.();
  } catch (error) {
    if (!st.picker.isConnected || mySeq !== st.detailSeq || st.picker.value !== targetId) return;
    if (pin) st.pinningId = "";
    st.loadedSkillId = "";
    st.previewBox.textContent = describeContextError(error);
    st.onSelectionChange?.();
  }
}

export function mountSkillPicker(form, ctx, initialSkillId = "", {
  onSelectionChange = null,
  debounceMs = 180,
  pageSize = 50,
} = {}) {
  const search = el("input", {type: "search", name: "skillSearch", placeholder: uiText("Поиск навыка по названию…")});
  const picker = el("select", {name: "skillId", required: true});
  const previewBox = el("div", {className: "ctx-skill-preview muted"});
  const moreBtn = button(uiText("Показать ещё"), "pager-action");
  const initialItems = (ctx.skills || []).filter(isEligibleSkill);
  const initialPinned = initialItems.find(s => s.id === initialSkillId) || null;
  const st = {
    ctx, search, picker, previewBox, moreBtn, pager: null,
    initialSkillId, onSelectionChange,
    pinnedSkill: initialPinned,
    selectedId: initialSkillId || "",
    pinningId: initialSkillId && !initialPinned && typeof ctx.request === "function" ? initialSkillId : "",
    loadedSkillId: "",
    detailSeq: 0,
  };

  const syncAfterOptions = () => {
    const prev = st.selectedId;
    fillPickerOptions(st);
    if (prev !== st.selectedId) onSelectionChange?.();
  };

  st.pager = mountPaginatedPicker({
    search, select: picker, moreBtn, initialItems, filterRow: isEligibleSkill, debounceMs, pageSize,
    fetchPage: typeof ctx.request === "function"
      ? ({query, offset, limit}) => ctx.request("view", {kind: "context_skill", offset, limit, ...(query ? {query} : {})})
      : null,
    renderOptions: syncAfterOptions,
    onLocalInput: syncAfterOptions,
  });

  picker.addEventListener("change", () => {
    st.selectedId = picker.value;
    st.pinningId = "";
    loadPickerDetail(st, st.selectedId);
  });

  form.append(el("div", {className: "pref-grid"},
    labelled(uiText("Поиск навыка"), search),
    labelled(uiText("Выбранный навык"), picker),
    el("div", {className: "ctx-picker-tools"}, moreBtn),
    previewBox));

  fillPickerOptions(st);
  if (typeof ctx.request === "function") {
    st.pager.loadPage(0, false);
    if (initialSkillId) loadPickerDetail(st, initialSkillId, {pin: true});
  } else if (st.selectedId) {
    loadPickerDetail(st, st.selectedId);
  }

  return {
    search, picker, previewBox, moreBtn,
    read: () => picker.value,
    isReady: () => Boolean(picker.value && st.loadedSkillId === picker.value),
    setValue: nextId => {
      st.selectedId = nextId || "";
      st.pinningId = "";
      if (st.selectedId && !visiblePickerSkills(st).some(s => s.id === st.selectedId)) {
        st.pinnedSkill = {id: st.selectedId, title: st.selectedId, version: 1, status: "active"};
      }
      fillPickerOptions(st);
      if (st.selectedId) loadPickerDetail(st, st.selectedId);
      else {
        st.loadedSkillId = "";
        previewBox.textContent = "";
      }
    },
  };
}
