import {uiText} from "./workspace-language.js";
import {timelineDates} from "./gantt-axis.js";

const storageKey = "second-brain.gantt.layers.v1";
export const defaultLayerKeys = ["range", "now", "due"];
const keys = new Set([...defaultLayerKeys, ...Object.keys(timelineDates), "project", "relations", "notes", "legend"]);

export function iconSvg(paths, size = 15) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", "gantt-icon");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.5");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  for (const d of paths) {
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

export function readLayers() {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    if (Array.isArray(saved)) return new Set(saved.filter(key => keys.has(key)));
  } catch { /* Storage is optional in an embedded editor. */ }
  return new Set(defaultLayerKeys);
}

export function saveLayers(layers) {
  try { localStorage.setItem(storageKey, JSON.stringify([...layers])); } catch { /* Keep the session preference. */ }
}

export function isDefaultLayers(layers) {
  return layers.size === defaultLayerKeys.length && defaultLayerKeys.every(k => layers.has(k));
}

export function layerPicker(node, layers, cursorLabel, projectView, change, options = {}) {
  const trigger = node("button", "gantt-tool gantt-layer-trigger");
  trigger.type = "button";
  trigger.dataset.control = "display";
  trigger.setAttribute("aria-label", uiText("Вид диаграммы"));
  trigger.append(
    iconSvg(["M2.5 4.5h11", "M2.5 8h11", "M2.5 11.5h11", "M6 3v3", "M10.5 6.5v3", "M5 10v3"], 14),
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
      check.addEventListener("change", () => {
        if (check.checked) layers.add(key);
        else layers.delete(key);
        saveLayers(layers);
        change();
      });
      line.append(check, node("span", "", label));
      group.append(line);
    }
    panel.append(group);
    chartSections.push(group);
  }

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
