export function demoText(russian, english) {
  return globalThis.document?.documentElement?.lang === "en" ? english : russian;
}
