import {uiText} from "../shared/i18n.js";
import {node, link, button, recordURL} from "../shared/dom.js";
import {icon} from "../shared/icons.js";
import {readStorage, writeStorage} from "../shared/storage.js";

const pageIcons = {
  overview: "overview", inbox: "inbox", records: "layers", activity: "chart", people: "users",
  reports: "reports", map: "map", environments: "environments", personalization: "sliders"
};
const sidebarKey = "second-brain:sidebar";

function createMenu(utilities) {
  const box = node("div", "create-menu");
  const trigger = button(uiText("Создать"), "button button-primary create-trigger");
  trigger.setAttribute("aria-label", uiText("Создать"));
  trigger.prepend(icon("plus", 17));
  trigger.append(icon("chevron-down", 14));
  trigger.setAttribute("aria-expanded", "false");
  trigger.setAttribute("aria-controls", "create-options");
  const choices = node("div", "create-options");
  choices.id = "create-options";
  choices.hidden = true;
  for (const [image, label, href] of [
    ["inbox", uiText("Материал во входящие"), "#inbox?view=capture"],
    ["note", uiText("Заметка"), "#new/note"],
    ["project", uiText("Проект"), "#new/project"],
    ["direction", uiText("Направление"), "#new/direction"],
    ["environments", uiText("Окружение"), "#new/environment"]
  ]) {
    const option = link(label, href);
    option.prepend(icon(image));
    choices.append(option);
  }
  function show(open) {
    choices.hidden = !open;
    trigger.setAttribute("aria-expanded", String(open));
  }
  trigger.addEventListener("click", () => show(choices.hidden));
  box.addEventListener("keydown", event => {
    if (event.key === "Escape" && !choices.hidden) {
      event.preventDefault();
      show(false);
      trigger.focus();
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    show(true);
    const links = [...choices.children];
    const index = links.indexOf(event.target);
    const next = index < 0 && event.key === "ArrowUp" ? -1 : index + (event.key === "ArrowDown" ? 1 : -1);
    links[(next + links.length) % links.length].focus();
  });
  box.addEventListener("focusout", event => {
    if (event.relatedTarget && !box.contains(event.relatedTarget)) show(false);
  });
  document.addEventListener("click", event => {
    if (!trigger.contains(/** @type {Node} */ (event.target))) show(false);
  });
  box.append(trigger, choices);
  utilities.append(box);
  return () => show(false);
}

export function populateAreas(host, directions) {
  const header = node("div", "area-header");
  const add = link("", "#new/direction", "icon-action");
  add.title = uiText("Создать направление");
  add.setAttribute("aria-label", add.title);
  add.append(icon("plus", 16));
  header.append(link(uiText("Направления"), "#records?type=direction"), add);
  host.replaceChildren(header);
  for (const area of directions.slice(0, 6)) {
    const entry = link("", recordURL(area.id), "area-shortcut");
    entry.title = area.title;
    entry.append(node("span", "", area.title));
    host.append(entry);
  }
  if (directions.length > 6) {
    host.append(link(uiText("Все направления") + " · " + directions.length, "#records?type=direction", "area-more"));
  } else if (!directions.length) {
    host.append(link(uiText("Создать направление"), "#new/direction", "area-more"));
  }
}

function decorate(picker, nav, utilities) {
  for (const item of nav.querySelectorAll("[data-page]")) item.append(icon(pageIcons[item.dataset.page]));
  nav.querySelector(".about-link")?.prepend(icon("help"));
  utilities.querySelector(".language-switch")?.prepend(icon("globe", 16));
  const crumbs = document.querySelector(".vault-crumbs");
  crumbs.querySelector(".current-section").before(icon("chevron-right", 14));
  const back = document.getElementById("workspace-back");
  back.title = back.textContent;
  back.setAttribute("aria-label", back.title);
  back.replaceChildren(icon("arrow-left", 18));
  picker.prepend(icon("sidebar", 19), icon("menu", 19));
}

/** The same navigation is a persistent rail on desktop and a dismissible drawer on mobile. */
export function mountSidebar(picker, nav, utilities, api) {
  const rail = nav.querySelector(".rail-areas");
  const desktop = window.matchMedia?.("(min-width: 1201px)");
  const wide = () => Boolean(desktop?.matches);
  let collapsed = readStorage(sidebarKey) === "collapsed";
  let desktopMode;
  const expanded = () => picker.getAttribute("aria-expanded") === "true";
  function show(open) {
    // A media query can change before its JS listener fires. Never turn a desktop rail
    // into an overlay that intercepts the next click during a viewport resize.
    picker.dataset.drawer = String(!wide() && open);
    picker.setAttribute("aria-expanded", String(open));
    picker.title = wide()
      ? open ? uiText("Свернуть меню") : uiText("Развернуть меню")
      : open ? uiText("Закрыть меню") : uiText("Открыть меню");
    picker.setAttribute("aria-label", picker.title);
  }
  function sync() {
    if (desktopMode === wide()) return;
    desktopMode = wide();
    show(desktopMode && !collapsed);
  }
  const closeMenu = rail ? createMenu(utilities) : () => {};
  function close() {
    if (!wide()) show(false);
    closeMenu();
  }
  desktop?.addEventListener?.("change", sync);
  sync();
  picker.addEventListener("click", () => {
    // A click can arrive before the MediaQueryList change event on rotation.
    sync();
    if (wide()) {
      collapsed = expanded();
      writeStorage(sidebarKey, collapsed ? "collapsed" : null);
    }
    show(!expanded());
    if (!wide() && expanded()) nav.querySelector("[aria-current]")?.focus();
  });
  document.addEventListener("click", event => {
    if (wide() || picker.contains(event.target)) return;
    const target = /** @type {Element} */ (event.target);
    if (nav.contains(target) && !target.closest?.("a,button")) return;
    show(false);
  });
  picker.parentElement.addEventListener("focusout", event => {
    if (!wide() && event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) show(false);
  });
  document.addEventListener("keydown", event => {
    const target = /** @type {Element | null} */ (event.target);
    if (!wide() && event.key === "Escape" && expanded() && !event.defaultPrevented &&
        !target?.closest?.("dialog") && !document.querySelector("dialog[open]")) {
      close();
      picker.focus();
    }
  });

  /** @type {HTMLAnchorElement | null} */
  const vault = document.querySelector(".vault-name");
  let areaVersion = 0;
  function labelPage() {
    const label = document.querySelector("#content .work-head .work-vault");
    if (vault && label && label.textContent === vault.title) label.classList.add("repeated-vault");
  }
  function context({name, directions}) {
    if (!rail) return;
    if (name && vault) vault.title = vault.textContent = name;
    labelPage();
    if (directions) {
      populateAreas(rail, directions);
      areaVersion++;
    }
  }
  function refreshAreas() {
    if (!rail) return;
    const version = ++areaVersion;
    api("workspace/context?directions=1").then(data => {
      if (version === areaVersion) context(data);
    }).catch(() => { /* Keep the page and its normal navigation available. */ });
  }
  if (rail) {
    decorate(picker, nav, utilities);
    const dismiss = button("", "icon-action dismiss-rail", () => {
      picker.focus();
      close();
    });
    dismiss.setAttribute("aria-label", uiText("Закрыть меню"));
    dismiss.append(icon("close"));
    nav.querySelector(".brand-row").append(dismiss);
    if (location.hash && !/^#(overview|records|environments)(\?|$)/.test(location.hash)) {
      // The full catalog is not required for a bookmark (and can contain broken records).
      refreshAreas();
    }
  }
  return {close, context, labelPage, refreshAreas};
}
