import {uiText} from "../shared/i18n.js";
import {button, node} from "../shared/dom.js";
import {workspaceBack} from "./workspace-navigation.js";
import {mountThemeSwitch} from "../shared/theme.js";
import {mountCommandPalette} from "./command-palette.js";
import {editorDialogOpen, leaveEditor} from "../shared/editor-dialog.js";
import {showToast} from "../shared/toast.js";

export function syncActiveNav(sectionPicker, navigation, nav) {
  const navLinks = navigation.querySelectorAll("[data-page]");
  const currentLink = Array.from(navLinks).find(a => a.dataset.page === nav) || navLinks[0];
  for (const a of navLinks) {
    if (a === currentLink) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  sectionPicker.querySelector(".section-name").textContent = currentLink.textContent;
}

export function notifySaved(main, saved) {
  const message = [uiText("Изменения сохранены."), ...(saved?.projectUpdates?.warnings || [])].join(" ");
  showToast(message, {kind: "ok"});
  const trigger = main.querySelector("[data-edit-document]");
  if (!trigger) return;
  const status = node("span", "report-status");
  status.setAttribute("role", "status");
  trigger.after(status);
  status.textContent = message;
  trigger.focus({preventScroll: true});
}

function bindNavigationListeners(main, render) {
  document.querySelector(".skip-link").addEventListener("click", event => {
    event.preventDefault();
    main.focus();
  });
  const scrollPositions = new WeakMap();
  window.navigation?.addEventListener("navigate", event => {
    const current = window.navigation.currentEntry;
    if (current && event.hashChange) scrollPositions.set(current, window.scrollY);
    if (!editorDialogOpen() || !event.hashChange || !event.cancelable) return;
    event.preventDefault();
    const destination = event.destination;
    leaveEditor(() => {
      if (event.navigationType === "traverse") window.navigation.traverseTo(destination.key);
      else window.navigation.navigate(destination.url, {history: event.navigationType === "replace" ? "replace" : "push"});
    });
  });
  window.addEventListener("hashchange", event => {
    const navigate = async () => {
      const entry = window.navigation?.currentEntry;
      main.focus({preventScroll: true});
      window.scrollTo(0, 0);
      await render();
      if (entry && entry === window.navigation.currentEntry && scrollPositions.has(entry)) {
        window.scrollTo(0, scrollPositions.get(entry));
      }
    };
    if (!editorDialogOpen()) { navigate(); return; }
    // Older browsers deliver Back only after committing it. Restore the draft
    // above the destination so continuing the edit preserves a working Back link.
    history.pushState(null, "", event.oldURL);
    leaveEditor(() => history.back());
  });
}

export function mountWorkspaceChrome(main, {api, go, render}) {
  const sectionPicker = document.querySelector(".section-picker");
  const navigation = document.getElementById("workspace-nav");
  const closeNavigation = () => sectionPicker.setAttribute("aria-expanded", "false");
  sectionPicker.addEventListener("click", () => {
    const open = sectionPicker.getAttribute("aria-expanded") === "true";
    sectionPicker.setAttribute("aria-expanded", String(!open));
  });
  document.addEventListener("click", event => {
    if (!sectionPicker.contains(event.target)) closeNavigation();
  });
  sectionPicker.parentElement.addEventListener("focusout", event => {
    if (!event.currentTarget.contains(event.relatedTarget)) closeNavigation();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && sectionPicker.getAttribute("aria-expanded") === "true") {
      closeNavigation();
      sectionPicker.focus();
    }
  });
  const updateBack = workspaceBack(document.getElementById("workspace-back"));
  const utilities = document.querySelector(".masthead-utilities");
  const themeControl = utilities ? mountThemeSwitch(utilities, {node, button}) : null;
  if (utilities) {
    mountCommandPalette(utilities, {
      node, button, api, go,
      onToggleTheme: () => {
        if (!themeControl) return;
        themeControl.toggle();
      }
    });
  }
  bindNavigationListeners(main, render);
  return {
    closeNavigation,
    updateBack,
    syncNav: nav => syncActiveNav(sectionPicker, navigation, nav)
  };
}
