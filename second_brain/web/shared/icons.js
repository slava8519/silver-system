// One coordinate system and stroke weight, including at the smaller toolbar sizes.
const paths = {
  undo: "M9 5 3 11l6 6M3 11h11a6 6 0 0 1 6 6v2",
  redo: "M15 5l6 6-6 6m6-6H10a6 6 0 0 0-6 6v2",
  overview: "M4 3h5q1 0 1 1v5q0 1-1 1H4q-1 0-1-1V4q0-1 1-1Zm11 0h5q1 0 1 1v5q0 1-1 1h-5q-1 0-1-1V4q0-1 1-1ZM4 14h5q1 0 1 1v5q0 1-1 1H4q-1 0-1-1v-5q0-1 1-1Zm11 0h5q1 0 1 1v5q0 1-1 1h-5q-1 0-1-1v-5q0-1 1-1Z",
  inbox: "M2 13l3.6-8a2 2 0 0 1 1.8-1.1h9.2A2 2 0 0 1 18.4 5L22 13v5q0 2-2 2H4q-2 0-2-2zM2 13h6l1.8 3h4.4l1.8-3h6",
  chart: "M3 3v16q0 2 2 2h16M7 6h7M11 11h10M7 16h10",
  table: "M3 5q0-2 2-2h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2ZM3 9h18M3 15h18M10 9v12",
  reports: "M4 20v-6m8 6V4m8 16V9",
  records: "M2 7h3v11q0 2 2 2h10v2H6q-4 0-4-4zM7 4q0-2 2-2h11q2 0 2 2v11q0 2-2 2H9q-2 0-2-2zM11 7h7m-7 4h4",
  layers: "M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",
  map: "M10 6a3 3 0 1 1-6 0 3 3 0 1 1 6 0Zm11 4a3 3 0 1 1-6 0 3 3 0 1 1 6 0Zm-9 8a3 3 0 1 1-6 0 3 3 0 1 1 6 0ZM10 7l5 2m1 3-5 4M7.5 9l1 6",
  environments: "M12 2l9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10",
  sliders: "M3 7h9m6 0h3m-3 0a3 3 0 1 1-6 0 3 3 0 1 1 6 0ZM3 17h3m6 0h9m-9 0a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z",
  search: "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5",
  user: "M16 7.5a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM4.5 21q0-6 7.5-6t7.5 6",
  users: "M12.5 8a3.7 3.7 0 1 1-7.4 0 3.7 3.7 0 1 1 7.4 0ZM2 20q0-5.3 6.8-5.3t6.8 5.3M16 4.5q3 .6 3 3.5t-3 3.5M18 15q4 .7 4 5",
  direction: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM17 7l-3.1 6.9L7 17l3.1-6.9z",
  target: "M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0ZM17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0Zm-5 0h.01",
  calendar: "M3 7q0-2 2-2h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2ZM3 10h18M7.5 3v4m9-4v4M8 15h.1m3.9 0h.1m3.9 0h.1",
  folder: "M2 6q0-2 2-2h5l3 3h8q2 0 2 2v9q0 2-2 2H4q-2 0-2-2zM2 10h20",
  file: "M14 2H6q-2 0-2 2v16q0 2 2 2h12q2 0 2-2V8zM14 2v6h6",
  copy: "M8 10q0-2 2-2h9q2 0 2 2v9q0 2-2 2h-9q-2 0-2-2zM15 5q0-3-3-3H5Q2 2 2 5v7q0 3 3 3",
  plug: "M9 2v6m6-6v6M5 8h14M6 8v3a6 6 0 0 0 12 0V8M12 17v5",
  "message-circle": "M4 17a9.5 9.5 0 1 1 3 3l-5 1z",
  "message-square": "M3 6q0-3 3-3h12q3 0 3 3v9q0 3-3 3H8l-5 4V6Z",
  history: "M3 4v6h6M3.3 10A9 9 0 1 1 4 16M12 7v5l3 2",
  upload: "M12 16V3L7 8m5-5 5 5M3 15v4q0 2 2 2h14q2 0 2-2v-4",
  paperclip: "M8.5 12.5l8-8a3.6 3.6 0 0 1 5 5L11 20a5.7 5.7 0 0 1-8-8l10-10M9 12l-2 2a1.7 1.7 0 0 0 2.5 2.5L18 8",
  lock: "M7 10V7a5 5 0 1 1 10 0v3M5 12q0-2 2-2h10q2 0 2 2v7q0 2-2 2H7q-2 0-2-2zM12 14v3",
  refresh: "M3 4v6h6M3.3 10A9 9 0 0 1 20 8M21 20v-6h-6m5.7 0A9 9 0 0 1 4 16",
  help: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM9 9a3 3 0 1 1 4.5 2.6Q12 12.5 12 14m0 3h.01",
  sidebar: "M2.5 6q0-2.5 2.5-2.5h14q2.5 0 2.5 2.5v12q0 2.5-2.5 2.5H5q-2.5 0-2.5-2.5zM9 4v16",
  menu: "M3 5h18M3 12h18M3 19h18",
  close: "M6 6l12 12M6 18 18 6",
  plus: "M4 12h16M12 4v16",
  check: "M3.5 12l5.5 5.5L20.5 6",
  "chevron-right": "M9 6l6 6-6 6",
  "chevron-down": "M6 9l6 6 6-6",
  "arrow-right": "M4 12h16m-7-7 7 7-7 7",
  "arrow-left": "M20 12H4m7-7-7 7 7 7",
  "arrow-up-right": "M6 18 18 6M6 6h12v12",
  sparkles: "M10 5Q10 13 2 13Q10 13 10 21Q10 13 18 13Q10 13 10 5ZM18 2v6m-3-3h6",
  bell: "M3 17q2-2 2-7a7 7 0 0 1 14 0q0 5 2 7H3Zm7 3q2 3 4 0",
  clock: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM12 6v6l4 2",
  auto: "M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0ZM12 3v18",
  light: "M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0ZM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5M19 5l-1.5 1.5M5 19l1.5-1.5M19 19l-1.5-1.5",
  dark: "M21 14a9.5 9.5 0 1 1-11-11 8.5 8.5 0 0 0 11 11Z",
  edit: "M4 16 17 3q1-1 2 0l2 2q1 1 0 2L8 20l-5 1zM14 6l4 4",
  globe: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM2 12h20M12 2a16 16 0 0 0 0 20 16 16 0 0 0 0-20Z",
  database: "M3 6a9 3.5 0 1 1 18 0 9 3.5 0 1 1-18 0Zm0 0v12a9 3.5 0 0 0 18 0V6M3 12a9 3.5 0 0 0 18 0",
  list: "M8 5h13M8 12h13M8 19h13M3 5h.2M3 12h.2M3 19h.2"
};
paths.project = paths.folder;
paths.note = paths["file-text"] = paths.file + "M8 12h8m-8 4h6";

/** @param {string} name @param {number} [size] @param {Document} [doc] */
export function icon(name, size = 18, doc = document) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = doc.createElementNS(ns, "svg");
  const path = doc.createElementNS(ns, "path");
  for (const [key, value] of Object.entries({
    class: "ui-icon", width: size, height: size, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": 1.75, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": true, focusable: false
  })) svg.setAttribute(key, String(value));
  path.setAttribute("d", paths[name] || paths.file);
  svg.append(path);
  return svg;
}
