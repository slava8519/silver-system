import {uiText} from "../shared/i18n.js";
import {isConflictError, renderConflictAction} from "../shared/conflict.js";
import {documentForm} from "../shared/document-form.js";
import {markdownEditor} from "../shared/markdown-editor.js";
import {mountTargetContextSkills} from "../personalization/context-card.js";
import {copyControls, reportPlainText} from "../shared/report-document.js";
import {sourceList} from "./report-forms.js";
import {cardLinks, editionBadge, issueStatusNames, period, route} from "./reports-catalog.js";

const primary = "button button-primary", secondary = "button button-secondary";

function openIssueEdit(ui, catalog, issue, id, trigger, focusSources = false) {
  const {node, api} = ui;
  const form = node("form");
  const body = node("textarea");
  body.name = "body";
  body.value = issue.body;
  body.required = true;
  form.append(markdownEditor(ui, body, {label: uiText("Текст выпуска")}));
  const fields = {body};
  let getSources;
  const canEditSources = issue.kind === "report_issue" && issue.editorialStatus !== "posted";
  function sourceValues(current) {
    return JSON.stringify(current.sources.map(({keep, path, line, quote, claim}) => ({keep, path, line, quote, claim})));
  }
  if (canEditSources) {
    const holder = node("div"), model = node("input");
    model.type = "hidden"; model.name = uiText("Источники выпуска");
    model.value = sourceValues(issue);
    fields.sources = model;
    form.append(holder, model);
    const render = () => {
      const pending = getSources?.pending();
      holder.replaceChildren();
      getSources = sourceList(ui, holder, JSON.parse(model.value), () => {
        model.value = JSON.stringify(getSources(false));
      }, pending);
    };
    model.addEventListener("input", render);
    render();
  }
  documentForm(ui, {form, fields, original: issue,
    valuesOf: latest => ({body: latest.body.replace(/\r\n?/g, "\n"),
      ...(canEditSources ? {sources: sourceValues(latest)} : {})}),
    read: () => catalog.get("issue", {id}),
    save: (values, baseline, revision) => {
      const selected = getSources?.();
      return api("reports/edit", {id, revision, body: values.body,
        ...(selected && values.sources !== baseline.sources
          ? {sources: selected.map(item => item.keep ? {keep: item.keep} : item)} : {})});
    },
    onSaved: ui.refreshAfterEdit,
    dialog: {title: uiText("Редактировать отчёт"), context: issue.title, trigger, size: "full",
      isDirty: () => Boolean(getSources?.pending()),
      initialFocus: focusSources ? form.querySelector(".report-source-head button") : body}
  });
}

function renderIssueSources(ui, paper, aside, issue, openEdit) {
  const {node, link, button} = ui;
  const sources = issue.sources || [];
  const unavailable = sources.flatMap((source, i) => source.available === false ? [i + 1] : []);
  if (sources.length) {
    const group = node("details", "report-sources");
    group.open = unavailable.length > 0;
    group.append(node("summary", "", uiText("Источники · ") + sources.length +
      (unavailable.length ? uiText(" · недоступно ") + unavailable.length : "")));
    sources.forEach((source, i) => {
      const entry = node("div", "report-source");
      if (source.claim) entry.append(node("strong", "", source.claim));
      if (source.quote) entry.append(node("blockquote", "", source.quote));
      const label = source.path + uiText(" · строка ") + source.line;
      if (source.available !== false && source.href) entry.append(link(label, source.href, "text-link"));
      else {
        entry.append(node("small", "", uiText("Источник ") + (i + 1) + " · " + label + uiText(" · строка недоступна")));
        if (source.href) entry.append(link(uiText("Сохранённая цитата"), source.href, "text-link"));
      }
      group.append(entry);
    });
    paper.append(group);
  }
  if (!issue.evidenceWarning && issue.kind === "report_issue" && issue.editorialStatus !== "posted") {
    const editSources = button(uiText("Изменить источники"), secondary, () => openEdit(editSources, true));
    aside.append(editSources);
  }
  return unavailable;
}

function renderFinalizeAction(ui, catalog, view, aside, status, approvalNotice, issue, id, unavailable) {
  const {node, button, notice, api} = ui;
  const feedback = node("div");
  const finalize = button(unavailable.length ? uiText("Финализировать с недоступными источниками") : uiText("Финализировать выпуск"), primary, async () => {
    if (finalize.disabled) return;
    finalize.disabled = true;
    feedback.replaceChildren();
    try {
      const result = await api("reports/finalize", {id, revision: issue.revision, reviewedUnavailable: unavailable});
      issue.revision = result.revision;
      issue.editorialStatus = result.editorialStatus;
      status.textContent = issueStatusNames[result.editorialStatus];
      status.dataset.status = result.editorialStatus;
      approvalNotice.remove();
      const done = node("p", "report-status", unavailable.length ?
        uiText("Выпуск финализирован с оговоркой. Недоступные источники № ") + unavailable.join(", ") + "." : uiText("Выпуск финализирован."));
      done.setAttribute("role", "status");
      done.tabIndex = -1;
      finalize.replaceWith(done);
      done.focus({preventScroll: true});
      catalog.toast?.(done.textContent, {kind: "ok", doc: view?.ownerDocument || globalThis.document});
    } catch (error) {
      if (isConflictError(error)) {
        // The first request may have succeeded even if its response never reached this tab.
        try {
          const current = await catalog.get("issue", {id});
          if (!view.isConnected) return;
          if (current.editorialStatus === "final" || current.editorialStatus === "posted" || current.revision === issue.revision) {
            ui.go(route("issue", {id}));
            return;
          }
        } catch { /* The owner can retry the read using the action below. */ }
        renderConflictAction(feedback, error, {
          reloadLabel: uiText("Перечитать выпуск"),
          buttonClass: secondary,
          replace: false,
          noticeFn: notice,
          buttonFn: button,
          onReload: () => ui.go(route("issue", {id}))
        });
      } else {
        feedback.append(notice(error.message));
        finalize.disabled = false;
      }
    }
  });
  aside.append(finalize, feedback);
}

export async function readIssue(ui, catalog, view, id, vault) {
  const {node, link, button} = ui;
  const issue = await catalog.get("issue", {id});
  view.classList.add("report-issue-detail");
  catalog.bar(view, "issues", vault, null, true);
  const layout = node("div", "report-reading");
  const paper = node("article", "report-paper");
  const aside = node("aside", "report-side");
  const stamp = period(issue.start, issue.end);
  paper.append(node("h1", "report-paper-title", issue.title));
  const status = editionBadge(ui, issue);
  if (issue.editorialStatus) paper.append(status);
  if (issue.releaseDate) paper.append(node("p", "report-meta", uiText("Дата выпуска ") + period(issue.releaseDate, issue.releaseDate)));
  if (stamp) paper.append(node("p", "report-meta", stamp));
  if (issue.asOf) paper.append(node("p", "report-meta", uiText("Данные на ") + period(issue.asOf, issue.asOf)));
  const documentView = catalog.prose(vault, issue.body, issue.path, issue.legacySnapshotLinks);
  const first = documentView.firstElementChild;
  if (first?.tagName === "H2" && first.textContent === issue.title) first.remove();
  const openEdit = (trigger, focusSources = false) => openIssueEdit(ui, catalog, issue, id, trigger, focusSources);
  const edit = button(uiText("Редактировать текст"), secondary, () => openEdit(edit));
  edit.dataset.editDocument = "";
  edit.disabled = Boolean(issue.evidenceWarning);
  const localCopy = issue.publicationState === "changed" || issue.publicationState === "unknown";
  paper.append(copyControls(ui, [
    {label: localCopy ? uiText("Скопировать локальный текст") : uiText("Скопировать текст"), primary: true, text: () => reportPlainText(issue.body), success: uiText("Текст выпуска скопирован.")},
    {label: localCopy ? uiText("Локальный Markdown") : "Markdown", ariaLabel: localCopy ? uiText("Скопировать локальный Markdown") : uiText("Скопировать Markdown"), text: () => issue.body, success: uiText("Markdown скопирован.")}
  ], [edit]), documentView);
  if (issue.publishedPath) {
    const original = node("details", "report-sources");
    original.append(node("summary", "", uiText("Открыть опубликованный текст")));
    paper.append(original);
    original.addEventListener("toggle", () => {
      if (original.open && original.childElementCount === 1) {
        original.append(catalog.prose(vault, issue.publishedBody ?? issue.body, issue.publishedPath));
      }
    });
  }
  aside.append(node("h3", "", uiText("Сведения о выпуске")));
  if (issue.evidenceWarning) aside.append(node("p", "report-meta", issue.evidenceWarning));
  if (issue.publicationState === "unknown") {
    aside.append(node("p", "report-meta", uiText("Публикация записана. Совпадение локального текста с опубликованной редакцией проверить не удалось.")));
  }
  if (issue.templateId || issue.seriesId) {
    const info = node("div", "report-side-note");
    if (issue.seriesId) info.append(link(issue.seriesTitle || uiText("Открыть серию"), route("series-detail", {id: issue.seriesId}), "text-link"));
    if (issue.templateId) info.append(link(uiText("Шаблон · версия ") + issue.templateVersion, route("template", {id: issue.templateId, version: issue.templateVersion}), "text-link"));
    if (issue.templateChanged) info.append(node("small", "muted", uiText("Файл этой версии шаблона изменился после сохранения выпуска.")));
    aside.append(info);
  }
  const unavailable = renderIssueSources(ui, paper, aside, issue, openEdit);
  const approvalNotice = node("p", "report-meta");
  if (issue.approvalState === "legacy") approvalNotice.textContent = uiText("Утверждение записано в прежней версии. Для проверки текущего текста утвердите эту редакцию.");
  if (issue.approvalState === "changed") approvalNotice.textContent = uiText("После утверждения выпуск изменён в Markdown. Сверьте эту редакцию перед финализацией.");
  if (approvalNotice.textContent) aside.append(approvalNotice);
  if (issue.finalizedUnavailable) aside.append(node("p", "report-meta",
    uiText("При финализации были недоступны источники № ") + issue.finalizedUnavailable + "."));
  if (issue.path) aside.append(cardLinks(ui, vault.root)(uiText("Открыть файл в Obsidian ↗"), issue.path));
  if (!issue.evidenceWarning && (issue.editorialStatus === "draft" || issue.approvalState === "legacy")) {
    renderFinalizeAction(ui, catalog, view, aside, status, approvalNotice, issue, id, unavailable);
  }
  layout.append(paper, aside);
  const skillsHost = node("div");
  view.append(layout, skillsHost);
  await mountTargetContextSkills(skillsHost, {
    api: ui.api,
    target: {kind: issue.kind === "weekly_review" ? "weekly_review" : "report_issue", id: issue.id || id},
    targetTitle: issue.title || id,
    root: vault?.root || "",
    vaultName: vault?.name || "",
  });
}
