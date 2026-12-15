import {issueForm, seriesForm, templateForm} from "./report-forms.js";
import {cadenceNames, createReportCatalog, issueStatusNames, period, reportRequestText, route, sections} from "./reports-catalog.js";
import {readIssue} from "./reports-issue.js";
import {readTemplate} from "./reports-template.js";
import {readSeries} from "./reports-series.js";

export {issueStatusNames, reportRequestText};

export function reportsView(ui) {
  const catalog = createReportCatalog(ui);
  const formUI = {...ui, route, get: catalog.get, all: catalog.all, prose: catalog.prose, prompt: catalog.prompt, period, cadenceNames, fillTemplateOptions: catalog.fillTemplateOptions};
  return async function show(view, page, params) {
    const vault = await ui.api("planning-vault");
    if (!view.isConnected) return;
    if (sections[page]) return catalog.catalog(view, page, vault, params);
    const id = params.get("id");
    if (page === "issue") return readIssue(ui, catalog, view, id, vault);
    if (page === "template") return readTemplate(ui, catalog, formUI, view, id, params.get("version"), vault);
    if (page === "edit-template" && id) {
      const version = params.get("version");
      history.replaceState(history.state, "", route("template", {id, version}));
      await readTemplate(ui, catalog, formUI, view, id, version, vault);
      if (view.isConnected) view.querySelector("[data-edit-template]")?.click();
      return;
    }
    if (page === "series-detail") return readSeries(ui, catalog, view, id, vault);
    const forms = {new: [issueForm, "issues"], "edit-template": [templateForm, "templates"], "new-series": [seriesForm, "series"]};
    if (!forms[page]) return catalog.catalog(view, "issues", vault);
    const [form, tab] = forms[page];
    catalog.bar(view, tab, vault); catalog.crumb(view, tab, sections[tab]);
    await form(view, formUI, vault, params);
  };
}
