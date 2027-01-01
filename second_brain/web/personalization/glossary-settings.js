import {uiText} from "../shared/i18n.js";
import {button, el, labelled, node} from "../shared/dom.js";
import {icon} from "../shared/icons.js";
import {defaultGlossarySettings} from "./glossary-labels.js";
import {
  buildScopeSelect, buildToggleSwitch, openGlossaryEditor, openGlossaryLookupModal,
} from "./glossary-editor.js";

export {buildScopeSelect, openGlossaryEditor, openGlossaryLookupModal};

export function renderGlossaryHead(ctxRef) {
  const lookupBtn = button(uiText("Проверить поиск"), "button button-secondary", () => openGlossaryLookupModal(ctxRef));
  lookupBtn.dataset.glAction = "lookup";
  const createBtn = button(uiText("Добавить термин"), "button button-primary", () => openGlossaryEditor(ctxRef, "create"));
  createBtn.prepend(icon("plus", 17));
  createBtn.dataset.glAction = "create";
  return el("div", {className: "pref-bar"},
    node("h2", "work-heading", uiText("Словарь")),
    el("div", {className: "work-tools"}, lookupBtn, createBtn));
}

function buildConfigPayload(ctxRef, patch = {}) {
  const cur = defaultGlossarySettings(ctxRef.settings);
  return {
    enabled: Boolean(ctxRef.enabled),
    proposals: Boolean(ctxRef.proposals),
    inboxMinSources: cur.inboxMinSources,
    proposedTtlDays: cur.proposedTtlDays,
    autoArchiveExpired: cur.autoArchiveExpired,
    allowAgentRejectProposed: cur.allowAgentRejectProposed,
    ...patch,
  };
}

function modeSwitch(ctxRef, key, title, checked, disabled = false) {
  return buildToggleSwitch({
    title, checked, disabled, dataset: {glMode: key},
    onClick: () => openGlossaryEditor(ctxRef, "configure", buildConfigPayload(ctxRef, {[key]: !checked})),
  });
}

export function renderGlossarySettingsBar(switchesBar, ctxRef, data) {
  const settings = defaultGlossarySettings(data?.settings);
  ctxRef.settings = settings;

  const togglesRow = el("div", {className: "gl-settings-row"},
    el("div", {className: "gl-switch-item"},
      node("span", "", uiText("Использовать словарь")),
      modeSwitch(ctxRef, "enabled", uiText("Использовать словарь"), Boolean(data?.enabled))),
    el("div", {className: "gl-switch-item"},
      node("span", "", uiText("Предложения из чата")),
      modeSwitch(ctxRef, "proposals", uiText("Предложения из чата"), Boolean(data?.proposals), !data?.enabled)),
    el("div", {className: "gl-switch-item"},
      node("span", "", uiText("Авто-архивация по TTL")),
      modeSwitch(ctxRef, "autoArchiveExpired", uiText("Авто-архивация по TTL"), settings.autoArchiveExpired)),
    el("div", {className: "gl-switch-item"},
      node("span", "", uiText("Разрешить агенту отклонять предложенный шум")),
      modeSwitch(ctxRef, "allowAgentRejectProposed", uiText("Разрешить агенту отклонять предложенный шум"), settings.allowAgentRejectProposed)),
  );

  const minSourcesInput = el("input", {
    type: "number", name: "inboxMinSources", min: 1, max: 5, step: 1, value: String(settings.inboxMinSources),
  });
  const ttlInput = el("input", {
    type: "number", name: "proposedTtlDays", min: 0, max: 3650, step: 1, value: String(settings.proposedTtlDays),
  });
  const saveBtn = button(uiText("Сохранить настройки очереди"), "button button-secondary", null);
  saveBtn.type = "submit";
  saveBtn.dataset.glSaveSettings = "1";

  const numForm = el("form", {className: "gl-settings-form"},
    labelled(uiText("Порог попадания во Входящие (источников)"), minSourcesInput, "work-field gl-settings-field"),
    labelled(uiText("Срок жизни на уточнении (дней, 0 = выкл.)"), ttlInput, "work-field gl-settings-field"),
    saveBtn,
  );
  numForm.addEventListener("submit", ev => {
    ev.preventDefault();
    if (!numForm.reportValidity()) return;
    const minSrc = Math.max(1, Math.min(5, Number.parseInt(minSourcesInput.value, 10) || 2));
    const ttl = Math.max(0, Math.min(3650, Number.parseInt(ttlInput.value, 10) || 0));
    openGlossaryEditor(ctxRef, "configure", buildConfigPayload(ctxRef, {
      inboxMinSources: minSrc,
      proposedTtlDays: ttl,
    }));
  });

  const secNote = node("p", "muted gl-settings-note",
    uiText("Ограничение opt-in: агент может переводить только неподтверждённые (proposed) термины в архив с единым opId и откатом в журнале операций. Активный словарь не затрагивается."));

  switchesBar.replaceChildren(togglesRow, numForm, secNote);
}
