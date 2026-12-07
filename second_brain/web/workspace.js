import {mountWorkspace} from "./app/workspace.js";

export {mountWorkspace};

if (typeof document !== "undefined" && document.getElementById?.("content") && document.querySelector?.(".section-picker")) {
  mountWorkspace();
}
