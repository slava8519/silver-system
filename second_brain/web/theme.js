import {uiText} from "./workspace-language.js";

export const THEME_STORAGE_KEY = "second-brain:theme";
export const THEME_MODES = ["auto", "light", "dark"];

export function normalizeTheme(value) {
  return THEME_MODES.includes(value) ? value : "auto";
}

export function nextThemeMode(current) {
  const index = THEME_MODES.indexOf(normalizeTheme(current));
  return THEME_MODES[(index + 1) % THEME_MODES.length];
}

export function readThemePreference(storage = globalThis.localStorage) {
  try {
    return normalizeTheme(storage?.getItem?.(THEME_STORAGE_KEY));
  } catch {
    return "auto";
  }
}

export function writeThemePreference(mode, storage = globalThis.localStorage) {
  const normalized = normalizeTheme(mode);
  try {
    if (normalized === "auto") storage?.removeItem?.(THEME_STORAGE_KEY);
    else storage?.setItem?.(THEME_STORAGE_KEY, normalized);
  } catch {}
  return normalized;
}

export function resolvedDark(mode, matchMedia = globalThis.window?.matchMedia) {
  const normalized = normalizeTheme(mode);
  if (normalized === "dark") return true;
  if (normalized === "light") return false;
  try {
    return Boolean(matchMedia?.("(prefers-color-scheme: dark)")?.matches);
  } catch {
    return false;
  }
}

export function applyTheme(mode, doc = globalThis.document, matchMedia = globalThis.window?.matchMedia) {
  const normalized = normalizeTheme(mode);
  const root = doc?.documentElement;
  if (root?.dataset) {
    if (normalized === "auto") delete root.dataset.theme;
    else root.dataset.theme = normalized;
  }
  const dark = resolvedDark(normalized, matchMedia);
  const meta = doc?.querySelector?.('meta[name="theme-color"]');
  meta?.setAttribute?.("content", dark ? "#141916" : "#f8f8f3");
  return {mode: normalized, dark};
}

export function themeLabel(mode) {
  const normalized = normalizeTheme(mode);
  if (normalized === "light") return uiText("Светлая");
  if (normalized === "dark") return uiText("Тёмная");
  return uiText("Авто");
}

function themeIcon(mode) {
  const normalized = normalizeTheme(mode);
  if (normalized === "light") return "☀";
  if (normalized === "dark") return "☾";
  return "◐";
}

export function mountThemeSwitch(container, {node, button}) {
  let mode = readThemePreference();
  applyTheme(mode);
  const control = button("", "theme-switch", () => toggle());
  control.dataset.control = "theme";

  function sync() {
    const label = themeLabel(mode);
    control.replaceChildren(
      node("span", "theme-switch-icon", themeIcon(mode)),
      node("span", "theme-switch-label", label)
    );
    const title = uiText("Тема оформления: ") + label;
    control.title = title;
    control.setAttribute("aria-label", title);
    control.dataset.themeMode = mode;
  }

  function toggle() {
    mode = writeThemePreference(nextThemeMode(mode));
    applyTheme(mode);
    sync();
    return mode;
  }

  const media = globalThis.window?.matchMedia?.("(prefers-color-scheme: dark)");
  media?.addEventListener?.("change", () => {
    if (mode === "auto") applyTheme("auto");
  });
  sync();
  container?.append?.(control);
  return {element: control, toggle, getMode: () => mode};
}
