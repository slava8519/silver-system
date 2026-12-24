import {uiText} from "../shared/i18n.js";
import {button, el, labelled, option} from "../shared/dom.js";
import {describeContextError} from "./context-labels.js";

const ELIGIBLE_STATUSES = new Set(["active", "paused"]);

function isEligibleSkill(row) {
  return Boolean(row && (!row.kind || row.kind === "context_skill") && (!row.status || ELIGIBLE_STATUSES.has(row.status)));
}

function mergeUniqueSkills(existing, incoming) {
  const seen = new Set(existing.map(s => s.id));
  const next = [...existing];
  for (const row of incoming) {
    if (isEligibleSkill(row) && row.id && !seen.has(row.id)) {
      seen.add(row.id);
      next.push(row);
    }
  }
  return next;
}

function visiblePickerSkills(st) {
  const q = st.search.value.trim();
  const base = !q && st.pinnedSkill ? mergeUniqueSkills([st.pinnedSkill], st.loadedItems) : [...st.loadedItems];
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
  if (!hasSelected) {
    st.picker.append(option("", uiText("Выберите навык…")));
  }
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

function syncPickerMoreButton(st) {
  st.moreBtn.hidden = st.nextOffset == null;
  st.moreBtn.disabled = st.loadingPage;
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

async function loadPickerPage(st, offset = 0, append = false) {
  if (typeof st.ctx.request !== "function") {
    fillPickerOptions(st);
    return;
  }
  const mySeq = ++st.listSeq;
  st.loadingPage = true;
  syncPickerMoreButton(st);
  const q = st.search.value.trim();
  const payload = {kind: "context_skill", offset, limit: st.pageSize};
  if (q) payload.query = q;
  try {
    const data = await st.ctx.request("view", payload);
    if (!st.picker.isConnected || mySeq !== st.listSeq) return;
    const rows = (data?.items || []).filter(isEligibleSkill);
    st.loadedItems = append ? mergeUniqueSkills(st.loadedItems, rows) : mergeUniqueSkills([], rows);
    st.nextOffset = data?.nextOffset != null && data.nextOffset > offset ? data.nextOffset : null;
    const prev = st.selectedId;
    fillPickerOptions(st);
    if (prev !== st.selectedId) st.onSelectionChange?.();
  } catch {
    if (!st.picker.isConnected || mySeq !== st.listSeq) return;
    st.nextOffset = null;
  } finally {
    if (mySeq === st.listSeq) {
      st.loadingPage = false;
      syncPickerMoreButton(st);
    }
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
  const initialItems = (ctx.skills || []).filter(isEligibleSkill);
  const initialPinned = initialItems.find(s => s.id === initialSkillId) || null;
  const st = {
    ctx, search, picker, previewBox, moreBtn: null,
    initialSkillId, pageSize, onSelectionChange,
    loadedItems: initialItems,
    pinnedSkill: initialPinned,
    selectedId: initialSkillId || "",
    pinningId: initialSkillId && !initialPinned && typeof ctx.request === "function" ? initialSkillId : "",
    loadedSkillId: "",
    nextOffset: null,
    loadingPage: false,
    listSeq: 0,
    detailSeq: 0,
    debounceTimer: null,
  };
  st.moreBtn = button(uiText("Показать ещё"), "pager-action", () => {
    if (st.nextOffset != null && !st.loadingPage) loadPickerPage(st, st.nextOffset, true);
  });
  st.moreBtn.hidden = true;

  search.addEventListener("input", () => {
    if (st.debounceTimer != null) clearTimeout(st.debounceTimer);
    if (typeof ctx.request !== "function") {
      const prev = st.selectedId;
      fillPickerOptions(st);
      if (prev !== st.selectedId) onSelectionChange?.();
      return;
    }
    st.debounceTimer = setTimeout(() => {
      st.debounceTimer = null;
      if (picker.isConnected) loadPickerPage(st, 0, false);
    }, debounceMs);
  });
  search.addEventListener("keydown", ev => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      if (st.debounceTimer != null) {
        clearTimeout(st.debounceTimer);
        st.debounceTimer = null;
      }
      loadPickerPage(st, 0, false);
    }
  });
  picker.addEventListener("change", () => {
    st.selectedId = picker.value;
    st.pinningId = "";
    loadPickerDetail(st, st.selectedId);
  });

  form.append(el("div", {className: "pref-grid"},
    labelled(uiText("Поиск навыка"), search),
    labelled(uiText("Выбранный навык"), picker),
    el("div", {className: "ctx-picker-tools"}, st.moreBtn),
    previewBox));

  fillPickerOptions(st);
  if (typeof ctx.request === "function") {
    loadPickerPage(st, 0, false);
    if (initialSkillId) loadPickerDetail(st, initialSkillId, {pin: true});
  } else if (st.selectedId) {
    loadPickerDetail(st, st.selectedId);
  }

  return {
    search,
    picker,
    previewBox,
    moreBtn: st.moreBtn,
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
