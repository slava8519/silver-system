import {uiText} from "../shared/i18n.js";
import {copyControls} from "../shared/report-document.js";
import {renderAiPromptCard} from "../shared/ai-prompt-card.js";
import {icon} from "../shared/icons.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";

/**
 * @typedef {object} ReportPromptValues
 * @property {{id: string, title: string, version: number, body?: string} | null} [template]
 * @property {{id: string, title: string} | null} [series]
 * @property {string} [start]
 * @property {string} [end]
 * @property {string} [title]
 * @property {string} [asOf]
 * @property {string} [body]
 * @property {{path: string, line: number, quote?: string, claim?: string}[]} [sources]
 */

/**
 * @param {{root: string}} vault
 * @param {ReportPromptValues} values
 * @param {string} [scope]
 */
export function reportRequestText(vault, {template, series, start, end, title, asOf, body, sources = []}, scope = "") {
  const lines = [uiText("Подготовь черновик отчёта по записям этого хранилища.")];
  if (title) lines.push(uiText("Название выпуска: ") + title);
  if (template) lines.push(uiText("Шаблон «") + template.title + uiText("», ID ") + template.id + uiText(", версия ") + template.version + ".");
  if (series) lines.push(uiText("Серия «") + series.title + uiText("», ID ") + series.id + ".");
  if (scope.trim()) lines.push(uiText("Тема, направление или участник: ") + scope.trim());
  if (start || end) lines.push(uiText("Период: ") + [start, end].filter(Boolean).join(" — ") + ".");
  if (asOf) lines.push(uiText("Данные на ") + asOf + ".");
  if (body?.trim() && body.trim() !== template?.body?.trim()) lines.push("", uiText("Текст владельца"), body);
  if (sources.length) {
    lines.push("", uiText("Выбранные основания"));
    sources.forEach(source => {
      lines.push(source.path + uiText(" · строка ") + source.line);
      if (source.quote) lines.push(uiText("Цитата: ") + source.quote);
      if (source.claim) lines.push(uiText("Тезис: ") + source.claim);
    });
  }
  lines.push(uiText("Сверь факты и даты с источниками. Сохрани текст и основания в хранилище командой report-save с флагом --draft. Дай ссылку на черновик, чтобы я мог проверить и финализировать его в разделе «Отчёты»."), "", uiText("Путь к хранилищу"), vault.root);
  return lines.join("\n");
}

function previewPrompt(ui, trigger, copy) {
  if (editorDialogOpen()) return;
  const content = ui.node("div", "dialog-form report-request-review");
  const text = ui.node("textarea");
  text.readOnly = true;
  text.rows = 13;
  const snapshot = copy.text();
  text.value = snapshot;
  const close = ui.button(uiText("Закрыть"), "button button-secondary", () => session.close());
  content.append(ui.labelled(uiText("Текст для ИИ-клиента"), text),
    copyControls(ui, [{...copy, text: () => snapshot, primary: true}], [close]));
  const session = openEditorDialog({title: uiText("Предпросмотр запроса"), content, trigger, size: "compact"});
}

/** @param {() => ReportPromptValues} [values] */
export function reportPrompt(ui, vault, values = () => ({}), scope = ui.node("input")) {
  const make = () => reportRequestText(vault, values(), scope.value);
  const copy = {label: uiText("Скопировать запрос для Codex"), text: make, success: uiText("Запрос скопирован.")};
  const preview = ui.button(uiText("Предпросмотр запроса"), "button button-secondary", () => previewPrompt(ui, preview, copy));
  preview.setAttribute("aria-haspopup", "dialog");
  const panel = renderAiPromptCard({
    tag: "aside",
    title: uiText("Подготовить в Codex"),
    description: uiText("Скопируйте запрос в чат. Codex сохранит черновик с источниками. Вы сможете проверить и финализировать его в разделе «Выпуски»."),
    className: "ai-prompt-card report-prompt",
    headingTag: "h3",
    headingClass: "",
    body: [ui.labelled(uiText("Тема, направление или участник (по желанию)"), scope)],
    actions: [copyControls(ui, [copy], [preview])],
    nodeFn: ui.node
  });
  panel.querySelector("h3").prepend(icon("sparkles", 19));
  return panel;
}
