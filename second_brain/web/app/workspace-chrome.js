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
  main.addEventListener("click", event => {
    const row = event.target.closest("a[data-record-id]");
    if (!row || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const catalogReturn = {hash: location.hash, id: row.dataset.recordId, y: window.scrollY,
      listTop: row.closest(".record-list")?.scrollTop || 0};
    history.replaceState({...history.state, catalogReturn}, "");
  });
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
      const restore = history.state?.catalogReturn;
      main.focus({preventScroll: true});
      window.scrollTo(0, 0);
      await render();
      if (entry && entry === window.navigation.currentEntry && scrollPositions.has(entry)) {
        window.scrollTo(0, scrollPositions.get(entry));
      }
      if (restore && restore.hash === location.hash) {
        const row = [...main.querySelectorAll("a[data-record-id]")].find(link => link.dataset.recordId === restore.id);
        if (row) {
          window.scrollTo(0, restore.y);
          row.closest(".record-list").scrollTop = restore.listTop;
          row.focus({preventScroll: true});
        }
      }
    };
    if (!editorDialogOpen()) { navigate(); return; }
    // Older browsers deliver Back only after committing it. Restore the draft
    // above the destination so continuing the edit preserves a working Back link.
    history.pushState(null, "", event.oldURL);
    leaveEditor(() => history.back());
  });
}

function adaptMobileNavigation(utilities, navigation) {
  const narrow = window.matchMedia?.("(max-width: 680px)");
  if (!narrow) return;
  const tools = [...utilities.querySelectorAll(".about-link, .theme-switch, .language-switch")];
  const mobile = node("div", "workspace-mobile-tools");
  function adapt() {
    if (narrow.matches) {
      mobile.append(...tools);
      navigation.append(mobile);
    } else if (mobile.isConnected) {
      utilities.append(...tools);
      mobile.remove();
    }
  }
  narrow.addEventListener?.("change", adapt);
  adapt();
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
    adaptMobileNavigation(utilities, navigation);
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
    syncNav(nav) {
      syncActiveNav(sectionPicker, navigation, nav);
      updateBack(nav);
    }
  };
}
