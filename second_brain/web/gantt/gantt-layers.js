import {uiText} from "../shared/i18n.js";
import {timelineDates} from "./gantt-axis.js";
import {icon} from "../shared/icons.js";
import {svgIcon} from "../shared/dom.js";
import {readJsonStorage, writeJsonStorage} from "../shared/storage.js";

const storageKey = "second-brain.gantt.layers.v1";
export const defaultLayerKeys = ["range", "now", "due"];
const keys = new Set([...defaultLayerKeys, ...Object.keys(timelineDates), "project", "relations", "notes", "legend"]);

export const iconSvg = svgIcon;

// Keep navigation outside the filters, including when a small screen hides them.
export function planModes(ui, intro, heading, actions) {
  const tabs = ui.node("div", "gantt-okr-modes");
  const more = ui.button("", "gantt-tool gantt-more-tools", () => {
    const open = intro.classList.toggle("gantt-tools-open");
    more.setAttribute("aria-expanded", String(open));
  });
  more.append(icon("sliders", 16), ui.node("span", "", uiText("Фильтры и действия")));
  more.title = uiText("Фильтры и действия");
  more.setAttribute("aria-label", more.title);
  more.setAttribute("aria-expanded", "false");
  intro.classList.add("gantt-plan-intro");
  heading.append(tabs, more, actions);
  return tabs;
}

export function krKindFilter(ui, value, onChange) {
  const select = ui.node("select", "gantt-okr-filter");
  select.dataset.control = "kr-kind";
  select.setAttribute("aria-label", uiText("Тип ключевого результата"));
  for (const [kind, label] of [
    ["", uiText("Все типы")], ["monthly_metric", uiText("Ежемесячные метрики")],
    ["quarterly_metric", uiText("Квартальные метрики")], ["deadline", uiText("Проектные КР")],
  ]) select.append(ui.option(kind, label));
  select.value = value || "";
  select.title = select.selectedOptions?.[0]?.textContent || select.getAttribute("aria-label");
  select.addEventListener("change", () => onChange(select));
  return select;
}

export function readLayers() {
  const saved = readJsonStorage(storageKey, null);
  if (Array.isArray(saved)) return new Set(saved.filter(key => keys.has(key)));
  return new Set(defaultLayerKeys);
}

export function saveLayers(layers) {
  writeJsonStorage(storageKey, [...layers]);
}

export function isDefaultLayers(layers) {
  return layers.size === defaultLayerKeys.length && defaultLayerKeys.every(k => layers.has(k));
}

/** @param {{label: string, selected: string, suggestions?: number, report?: boolean, onSelect: (mode: string) => void}} options */
export function modeSwitch(ui, options) {
  const {label, selected, suggestions, onSelect} = options;
  const box = ui.node("div", "gantt-mode-switch");
  box.setAttribute("role", "group");
  box.setAttribute("aria-label", label);
  const modes = [["chart", uiText("Гант"), "chart"], ["list", uiText("Таблица"), "table"]];
  if (options.report) modes.push(["report", uiText("Отчёт"), "reports"]);
  if (suggestions !== undefined) modes.push(["suggestions", uiText("Предложения"), "sparkles"]);
  for (const [mode, title, symbol] of modes) {
    const button = ui.button("", "", () => onSelect(mode));
    button.dataset.control = mode;
    button.title = title;
    button.setAttribute("aria-pressed", String(mode === selected));
    button.append(icon(symbol, 15), ui.node("span", "gantt-mode-name", title));
    if (mode === "suggestions" && suggestions > 0) button.append(ui.node("span", "gantt-tab-count", suggestions));
    box.append(button);
  }
  return box;
}

export function layerPicker(node, layers, cursorLabel, projectView, change, options = {}) {
  const trigger = node("button", "gantt-tool gantt-layer-trigger");
  trigger.type = "button";
  trigger.dataset.control = "display";
  trigger.setAttribute("aria-label", uiText("Вид диаграммы"));
  trigger.append(
    icon("sliders", 15),
    node("span", "", uiText("Вид"))
  );
  const panel = node("div", "gantt-layer-picker");
  panel.popover = "auto";
  panel.setAttribute("role", "group");
  panel.setAttribute("aria-label", uiText("Вид диаграммы"));
  trigger.popoverTargetElement = panel;

  const groupRadios = [];
  if (options.grouping) {
    const groupField = node("fieldset", "gantt-picker-section gantt-picker-grouping");
    groupField.append(node("legend", "", uiText("Группировка")));
    const choices = [
      ...(options.grouping.hasTree ? [["tree", uiText("Дерево плана")]] : []),
      ["direction", uiText("По направлениям")],
      ["project", uiText("По проектам")],
      ["none", uiText("Без группировки")]
    ];
    for (const [value, label] of choices) {
      const line = node("label");
      const radio = node("input");
      radio.type = "radio";
      radio.name = "gantt-grouping";
      radio.value = value;
      radio.dataset.control = "group";
      radio.dataset.groupValue = value;
      radio.checked = options.grouping.value === value;
      radio.addEventListener("change", () => {
        if (radio.checked) options.grouping.onChange(value, radio);
      });
      line.append(radio, node("span", "", label));
      groupField.append(line);
      groupRadios.push(radio);
    }
    panel.append(groupField);
  }

  const dockButtons = [];
  if (options.dock) {
    const dockField = node("fieldset", "gantt-picker-section gantt-picker-dock");
    dockField.append(node("legend", "", uiText("Панель подробностей")));
    const segment = node("div", "gantt-dock-segment");
    segment.setAttribute("role", "group");
    segment.setAttribute("aria-label", uiText("Положение панели подробностей"));
    for (const [value, label] of [["side", uiText("Сбоку")], ["bottom", uiText("Снизу")]]) {
      const btn = node("button", "gantt-dock-option", label);
      btn.type = "button";
      btn.dataset.control = "inspector-dock";
      btn.dataset.dock = value;
      btn.setAttribute("aria-pressed", String(options.dock.value === value));
      btn.addEventListener("click", () => options.dock.onChange(value));
      segment.append(btn);
      dockButtons.push(btn);
    }
    dockField.append(segment);
    panel.append(dockField);
  }

  const chartSections = [];
  const toggles = new Map();
  const groups = [
    [uiText("Шкала"), [["range", uiText("Полосы готовности")], ["now", cursorLabel]]],
    [uiText("Даты работ и вех"), Object.entries(timelineDates)],
    [uiText("Дополнительно"), [...(projectView ? [["project", uiText("Границы проекта")]] : []),
      ["relations", uiText("Связи выбранной работы")], ["notes", uiText("Подписи и знаки статуса")], ["legend", uiText("Легенда")]]]
  ];
  for (const [title, items] of groups) {
    const group = node("fieldset", "gantt-picker-section gantt-picker-chart-section");
    group.append(node("legend", "", title));
    for (const [key, label] of items) {
      const line = node("label");
      const check = node("input");
      check.type = "checkbox";
      check.checked = layers.has(key);
      toggles.set(key, check);
      check.addEventListener("change", () => {
        if (check.checked) layers.add(key);
        else layers.delete(key);
        reset.disabled = isDefaultLayers(layers);
        saveLayers(layers);
        change();
      });
      line.append(check, node("span", "", label));
      group.append(line);
    }
    panel.append(group);
    chartSections.push(group);
  }

  const reset = node("button", "gantt-reset-layers", uiText("Сбросить"));
  reset.type = "button";
  reset.disabled = isDefaultLayers(layers);
  reset.setAttribute("aria-label", uiText("Сбросить") + " · " + uiText("Вид диаграммы"));
  reset.addEventListener("click", () => {
    layers.clear();
    for (const key of defaultLayerKeys) layers.add(key);
    for (const [key, toggle] of toggles) toggle.checked = layers.has(key);
    reset.disabled = true;
    saveLayers(layers);
    change();
    toggles.get("range").focus({preventScroll: true});
  });
  chartSections[0].append(reset);

  /** @param {{grouping?: string, dock?: string, mode?: string, customized?: boolean}} [settings] */
  function syncPicker({grouping, dock, mode, customized} = {}) {
    if (grouping !== undefined) {
      for (const radio of groupRadios) radio.checked = radio.value === grouping;
    }
    if (dock !== undefined) {
      for (const btn of dockButtons) btn.setAttribute("aria-pressed", String(btn.dataset.dock === dock));
    }
    if (mode !== undefined) {
      const hideChart = mode !== "chart";
      for (const section of chartSections) section.hidden = hideChart;
    }
    if (customized !== undefined) {
      trigger.classList.toggle("is-customized", Boolean(customized));
    }
  }

  panel.addEventListener("beforetoggle", event => {
    if (event.newState === "open") positionPicker(trigger, panel);
  });
  return [trigger, panel, syncPicker];
}

// A top-layer popover stays clear of the scrolling toolbar's clipping edge.
export function positionPicker(trigger, panel) {
  const rect = trigger.getBoundingClientRect();
  const margin = 8;
  const width = Math.min(268, document.documentElement.clientWidth - 2 * margin);
  panel.style.width = width + "px";
  panel.style.left = Math.max(margin, Math.min(rect.right - width, innerWidth - width - margin)) + "px";
  const below = innerHeight - rect.bottom, above = rect.top;
  panel.style.top = below >= above ? rect.bottom + 4 + "px" : "auto";
  panel.style.bottom = below >= above ? "auto" : innerHeight - rect.top + 4 + "px";
  panel.style.maxHeight = Math.max(40, Math.max(above, below) - margin - 4) + "px";
}
