(() => {
  try {
    const stored = localStorage.getItem("second-brain:theme");
    if (stored === "dark" || stored === "light") {
      document.documentElement.dataset.theme = stored;
    }
    const dark = stored === "dark" || (stored !== "light" && window.matchMedia?.("(prefers-color-scheme: dark)").matches);
    document.documentElement.dataset.resolvedTheme = dark ? "dark" : "light";
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", dark ? "#141916" : "#f8f8f3");
  } catch {}
})();
