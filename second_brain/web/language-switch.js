// A hash route can change after the server renders the language link.
function readingSection() {
  if (window.scrollY < 48) return null;
  const bar = document.querySelector(".handbook > header, .about-masthead");
  if (!bar) return null;
  const visibleTop = Math.max(0, bar.getBoundingClientRect().bottom) + 32;
  /** @type {NodeListOf<HTMLElement>} */
  const sections = document.querySelectorAll(".handbook article :is(h1,h2,h3,h4)[id], .system-map[id], .about-article > section[id]");
  let current = null;
  for (const section of sections) {
    if (section.getBoundingClientRect().top > visibleTop) break;
    current = section;
  }
  return current?.dataset.alternateAnchor || current?.id;
}

function syncLanguageLink(event) {
  /** @type {HTMLAnchorElement | null} */
  const link = document.querySelector("[data-language-switch]");
  if (!link) return;
  const target = new URL(location.href);
  if (link.hreflang === "ru") target.pathname = target.pathname.replace(/^\/en(?:\/+|$)/, "/");
  target.searchParams.set("lang", link.hreflang);
  const section = event?.type === "click" && readingSection();
  target.hash = section || location.hash;
  link.href = target.pathname + target.search + target.hash;
}

syncLanguageLink();
window.addEventListener("hashchange", syncLanguageLink);
document.querySelector("[data-language-switch]")?.addEventListener("click", syncLanguageLink);
