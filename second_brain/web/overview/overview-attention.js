import {todayLocalIso} from "../shared/date-format.js";
import {uiText} from "../shared/i18n.js";
import {dateText} from "../gantt/gantt-axis.js";

export function buildAttentionModel(data) {
  const signals = [];
  if (data.inboxNew > 0) {
    signals.push({
      kind: "inbox",
      tone: "info",
      count: data.inboxNew,
      label: uiText("Новое во Входящих"),
      href: "#inbox"
    });
  }
  if (data.inboxQuestions > 0) {
    signals.push({
      kind: "questions",
      tone: "warn",
      count: data.inboxQuestions,
      label: uiText("Вопросы владельцу"),
      href: "#inbox?view=questions"
    });
  }
  if (data.ganttFeedback > 0) {
    signals.push({
      kind: "feedback",
      tone: "warn",
      count: data.ganttFeedback,
      label: uiText("Ручные правки Ганта"),
      href: data.feedbackPlanId ? "#plan/" + encodeURIComponent(data.feedbackPlanId) : "#activity?view=plans"
    });
  }
  if ((data.directionsNeedArchive || 0) > 0) {
    signals.push({
      kind: "direction_archive",
      tone: "info",
      count: data.directionsNeedArchive,
      label: uiText("История направлений к архивации"),
      href: data.archiveDirectionId ? "#record/" + encodeURIComponent(data.archiveDirectionId) + "?view=full" : "#records?type=direction"
    });
  }
  if (data.lastCheck) {
    const issues = Number(data.lastCheck.issuesTotal || 0);
    signals.push({
      kind: "check",
      tone: issues > 0 ? "warn" : "ok",
      count: issues,
      label: issues > 0 ? uiText("Замечания проверки") : uiText("Проверка хранилища"),
      valueText: issues > 0 ? String(issues) : uiText("ОК"),
      href: data.lastCheck.snapshot ? "#check?snapshot=" + encodeURIComponent(data.lastCheck.snapshot) : "#check"
    });
  }
  const today = todayLocalIso();
  const upcoming = (data.upcoming || []).map(item => ({
    ...item,
    href: item.planId
      ? "#plan/" + encodeURIComponent(item.planId) + "?task=" + encodeURIComponent(item.id)
      : item.projectId
        ? "#project-gantt/" + encodeURIComponent(item.projectId) + "?task=" + encodeURIComponent(item.id)
        : "/source/" + encodeURIComponent(item.id) + "?kind=task",
    external: !item.planId && !item.projectId,
    badge: item.state === "overdue" ? uiText("Просрочено")
      : item.state === "delay" ? uiText("Сдвиг")
      : item.kind === "milestone" ? uiText("Веха") : item.due === today ? uiText("Сегодня") : uiText("Скоро"),
    dateLabel: item.state === "delay" && item.forecast
      ? dateText(item.due) + " → " + dateText(item.forecast)
      : item.due ? dateText(item.due) : ""
  }));
  const incomplete = new Set(data.incompleteFields || []);
  const partial = data.complete === false || incomplete.size > 0;
  const fields = {inbox: "inboxNew", questions: "inboxQuestions", feedback: "ganttFeedback", direction_archive: "directionsNeedArchive"};
  for (const signal of signals) {
    if (incomplete.has(fields[signal.kind])) signal.valueText = "≥ " + signal.count;
  }
  const calm = !partial && data.inboxNew === 0 && data.inboxQuestions === 0 && data.ganttFeedback === 0
    && !(data.directionsNeedArchive > 0) && upcoming.length === 0;
  return {signals, upcoming, calm, partial};
}

const signalIcons = {inbox: "inbox", questions: "message-circle", feedback: "chart", direction_archive: "folder", check: "check"};

export function renderOverviewAttention({node, link, icon}, api) {
  const panel = node("section", "work-panel overview-attention");
  const head = node("div", "attention-head");
  const heading = node("h2", "work-heading", uiText("Требует внимания"));
  heading.id = "overview-attention-heading";
  panel.setAttribute("aria-labelledby", heading.id);
  if (icon) heading.prepend(icon("bell", 20));
  head.append(heading);
  const body = node("div", "attention-body");
  body.append(node("p", "loading-state attention-loading", uiText("Проверяем активные дела…")));
  panel.append(head, body);

  Promise.resolve()
    .then(() => api("overview/attention"))
    .then(data => {
      if (panel.isConnected === false) return;
      const model = buildAttentionModel(data || {});
      body.replaceChildren();
      if (model.partial) {
        const warning = node("p", "muted", uiText("Сводка неполная. Часть записей не удалось проверить."));
        warning.setAttribute("role", "status");
        warning.append(" ", link(uiText("Проверить хранилище"), "#check", "text-link"));
        body.append(warning);
      }
      if (model.signals.length) {
        const grid = node("div", "attention-signals");
        for (const sig of model.signals) {
          const item = link("", sig.href, "attention-signal is-" + sig.tone);
          if (icon) item.append(icon(signalIcons[sig.kind], 17));
          item.append(
            node("span", "attention-signal-label", sig.label),
            node("strong", "attention-signal-value", sig.valueText ?? String(sig.count))
          );
          if (icon) item.append(icon("chevron-right", 16));
          grid.append(item);
        }
        body.append(grid);
      }
      if (model.upcoming.length) {
        const sub = node("div", "attention-upcoming");
        sub.append(node("h3", "attention-subhead", uiText("Ближайшие сроки и сдвиги")));
        const list = node("ul", "attention-list");
        for (const task of model.upcoming) {
          const li = node("li", "attention-item");
          const row = link("", task.href, "attention-link");
          if (task.external) {
            row.target = "_blank";
            row.rel = "noopener";
          }
          const top = node("div", "attention-link-top");
          top.append(
            node("span", "attention-task-title", task.title)
          );
          if (task.planTitle) top.append(node("span", "attention-task-meta", task.planTitle));
          const date = node("span", "attention-date", task.dateLabel);
          date.prepend(node("span", "attention-badge is-" + task.state, task.badge));
          row.append(top, date);
          li.append(row);
          list.append(li);
        }
        sub.append(list);
        body.append(sub);
      }
      if (model.calm) {
        const calm = node("p", "empty-state attention-calm", uiText("Срочных задач и неразобранных входящих сейчас нет."));
        if (icon) calm.prepend(icon("check"));
        body.append(calm);
      }
      const actions = node("div", "attention-footer");
      if (data?.primaryPlanId) {
        actions.append(link(uiText("Открыть активный Гант →"), "#plan/" + encodeURIComponent(data.primaryPlanId), "text-link"));
      }
      if (!model.partial) {
        actions.append(link(data?.lastCheck ? uiText("Проверить хранилище") : uiText("Запустить проверку"), "#check", "text-link"));
      }
      if (actions.childElementCount) body.append(actions);
    })
    .catch(() => {
      if (panel.isConnected === false) return;
      body.replaceChildren(node("p", "empty-state", uiText("Сводка внимания временно недоступна.")));
    });

  return panel;
}
