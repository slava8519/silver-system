import {uiText} from "../shared/i18n.js";
import {templateForm} from "./report-forms.js";
import {templateChanges} from "./report-template-changes.js";
import {route} from "./reports-catalog.js";
import {mountTargetContextSkills} from "../personalization/context-card.js";

const primary = "button button-primary", secondary = "button button-secondary";

export async function readTemplate(ui, catalog, formUI, view, id, version, vault) {
  const {node, link, button, notice} = ui;
  const item = await catalog.get("template", {id, ...(version ? {version} : {})});
  catalog.bar(view, "templates", vault, link(uiText("Создать отчёт по шаблону"), route("new", {template: id, version: item.version}), primary));
  catalog.crumb(view, "templates", uiText("Все шаблоны"));
  const layout = node("div", "report-reading");
  const paper = node("article", "report-paper");
  paper.append(node("span", "report-version", uiText("Версия ") + item.version), node("h2", "report-paper-title", item.title));
  if (item.audience) paper.append(node("h3", "report-caption", uiText("Для кого")), node("p", "report-value", item.audience));
  if (item.guidance?.length > 1400) {
    const guidance = node("details", "report-instructions report-long-guidance");
    guidance.append(node("summary", "", uiText("Правила выпуска")), node("p", "report-value", item.guidance));
    paper.append(guidance);
  } else if (item.guidance) paper.append(node("h3", "report-caption", uiText("Правила выпуска")), node("p", "report-value", item.guidance));
  paper.append(node("h3", "report-caption", uiText("Структура текста")), catalog.prose(vault, item.body, item.path));
  const aside = node("aside", "report-side");
  const versions = [...item.history].sort((a, b) => b.version - a.version);
  const current = item.latestVersion || versions[0]?.version || item.version;
  aside.append(node("h3", "", uiText("Версии шаблона")));
  for (const warning of item.warnings || []) aside.append(notice(warning.path + " — " + warning.reason));
  const history = node("ul", "report-history");
  for (const rev of versions) {
    const row = node("li");
    const a = link(uiText("Версия ") + rev.version + (rev.version === current ? uiText(" · текущая") : ""), route("template", {id, version: rev.version}), "text-link");
    if (rev.version === item.version) a.setAttribute("aria-current", "true");
    row.append(a); history.append(row);
  }
  aside.append(history);
  const changes = templateChanges(ui, catalog.get, item);
  if (changes) paper.append(changes);
  const edit = button(current === item.version ? uiText("Редактировать шаблон") : uiText("Взять за основу новой версии"), secondary, async () => {
    edit.disabled = true;
    try { await templateForm(view, formUI, vault, new URLSearchParams({id, version: item.version}), edit); }
    catch (error) { if (edit.isConnected) edit.after(notice(error.message)); }
    finally { edit.disabled = false; }
  });
  edit.dataset.editTemplate = "";
  if (versions.some(row => row.version === current)) aside.append(edit);
  if (current === item.version) aside.append(link(uiText("Создать серию"), route("new-series", {template: id}), secondary));
  layout.append(paper, aside); view.append(layout, catalog.prompt(vault, () => ({template: item})));
  const skillsHost = node("div");
  view.append(skillsHost);
  await mountTargetContextSkills(skillsHost, {
    api: ui.api,
    target: {kind: "report_template", id, version: Number(item.version) || 1},
    targetTitle: item.title || id,
    root: vault?.root || "",
    vaultName: vault?.name || "",
  });
}
