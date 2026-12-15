import {uiText} from "../shared/i18n.js";
import {icon} from "../shared/icons.js";

export function inboxNavigation({node, link}, active) {
  const nav = node("nav", "inbox-nav");
  nav.setAttribute("aria-label", uiText("Входящие"));
  const tabs = [
    ["", "inbox", uiText("Материалы")],
    ["triage", "message-circle", uiText("Вопросы владельцу")],
    ["history", "history", uiText("История разбора")],
    ["rules", "sliders", uiText("Правила направлений")]
  ];
  for (const [mode, glyph, label] of tabs) {
    const tab = link("", mode ? "#inbox?view=" + mode : "#inbox", "inbox-tab");
    tab.append(icon(glyph, 16), node("span", "", label));
    if (mode === active) tab.setAttribute("aria-current", "page");
    nav.append(tab);
  }
  return nav;
}

export function updateQuestionCount(nav, {node}, {triageOpen = 0, technicalOpen = 0}) {
  const tab = nav.querySelector('a[href="#inbox?view=triage"]');
  const label = triageOpen ? uiText("Вопросы владельцу · ") + triageOpen : uiText("Вопросы владельцу");
  const parts = [icon("message-circle", 16), node("span", "", label)];
  tab.classList.toggle("has-questions", triageOpen > 0);
  if (technicalOpen) {
    parts.push(node("span", "inbox-technical", uiText("Технические проверки · ") + technicalOpen));
  }
  tab.replaceChildren(...parts);
}
