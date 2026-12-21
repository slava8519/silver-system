import {uiText} from "../shared/i18n.js";
import {todayLocalIso} from "../shared/date-format.js";
import {copyControls} from "../shared/report-document.js";
import {renderAiPromptCard} from "../shared/ai-prompt-card.js";
import {cadenceNames, period, route} from "./reports-catalog.js";
import {mountTargetContextSkills} from "../personalization/context-card.js";

const primary = "button button-primary";

export async function readSeries(ui, catalog, view, id, vault) {
  const {node, link} = ui;
  const series = await catalog.get("series", {id});
  let template, warning;
  try { template = await catalog.get("template", {id: series.templateId}); }
  catch (error) { warning = ui.notice(error.message); }
  catalog.bar(view, "series", vault, template && link(uiText("Подготовить выпуск"), route("new", {series: id}), primary));
  catalog.crumb(view, "series", uiText("Все серии"));
  const box = node("section", "report-series");
  box.append(node("h2", "report-paper-title", series.title));
  const meta = node("p", "report-meta", cadenceNames[series.cadence]);
  if (template) meta.append(" · ", link(template.title, route("template", {id: template.id}), "text-link"));
  box.append(meta);
  if (warning) box.append(warning);
  box.append(node("p", "report-next", uiText("Следующий период · ") + period(series.nextStart, series.nextEnd)));
  if (series.nextStart && series.nextStart > todayLocalIso()) {
    box.append(node("small", "muted", uiText("Период ещё не начался.")));
  }
  box.append(node("h3", "report-subhead", uiText("Выпуски серии")));
  view.append(box);
  await catalog.list(box, "issues", {seriesId: id});
  const skillsHost = node("div");
  view.append(skillsHost);
  await mountTargetContextSkills(skillsHost, {
    api: ui.api,
    target: {kind: "report_series", id},
    targetTitle: series.title || id,
    root: vault?.root || "",
    vaultName: vault?.name || "",
  });
  if (!template) return;
  const request = catalog.prompt(vault, () => ({template, series, start: series.nextStart, end: series.nextEnd}));
  view.append(request);
  const schedule = renderAiPromptCard({
    tag: "details",
    title: uiText("Настроить расписание в Codex"),
    description: uiText("Скопируйте запрос в чат Codex, чтобы выбрать время подготовки выпусков."),
    className: "ai-prompt-card report-schedule",
    actions: [copyControls(ui, [{
      label: uiText("Скопировать запрос для расписания"),
      text: () => [uiText("Настрой периодическую подготовку отчётов в Codex. Серия «") + series.title + uiText("», ID ") + id + ".",
        uiText("Периодичность: ") + cadenceNames[series.cadence] + uiText(". Начало первого периода: ") + series.start + ".",
        uiText("Уточни удобное время и часовой пояс. При каждом запуске проверяй, какой период завершился и ждёт выпуска. Сверяй факты с источниками и используй актуальную версию шаблона. Сохраняй готовый выпуск в этом хранилище."), "", uiText("Путь к хранилищу"), vault.root].join("\n"),
      success: uiText("Запрос для настройки расписания скопирован.")
    }])],
    nodeFn: node
  });
  view.append(schedule);
}
