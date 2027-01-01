import {todayLocalIso} from "../shared/date-format.js";
import {counted} from "../shared/dom.js";
import {uiLocale, uiText} from "../shared/i18n.js";
import {fetchOps, isOwnerSession} from "../shared/api.js";
import {dateText} from "../gantt/gantt-axis.js";
import {draftKindLabel, opCommandLabel} from "./ops-shared.js";
import {buildPersonalizationAttention, renderPersonalizationAttention} from "./overview-personalization.js";

function buildLinkedCheckModel(data) {
  const check = data.lastCheck && typeof data.lastCheck === "object" ? data.lastCheck : null;
  const sync = check && check.sync && typeof check.sync === "object" ? check.sync : null;
  const snapshotHref = check?.snapshot ? "#check?snapshot=" + encodeURIComponent(check.snapshot) : null;
  const anomalies = sync && Number.isInteger(sync.anomalies) ? sync.anomalies : null;
  const uncertain = sync && Number.isInteger(sync.uncertain) ? sync.uncertain : null;
  const issues = check ? Number(check.issuesTotal || 0) : 0;

  if (data.snapshotReadError) {
    return {
      state: "snapshot_error",
      tone: "warn",
      title: uiText("Проверить связанные файлы"),
      summary: uiText("Ошибка чтения снимка проверки"),
      anomalies: null,
      uncertain: null,
      checkedAt: null,
      snapshotHref: null,
      actionLabel: uiText("Проверить снова"),
      actionHref: "#check"
    };
  }
  if (!check) {
    return {
      state: "missing",
      tone: "info",
      title: uiText("Проверить связанные файлы"),
      summary: uiText("Полная проверка связанных файлов ещё не выполнялась."),
      anomalies: null,
      uncertain: null,
      checkedAt: null,
      snapshotHref: null,
      actionLabel: uiText("Проверить снова"),
      actionHref: "#check"
    };
  }
  if (check.scope !== "vault" || !sync || check.status === "incomplete" || sync.complete !== true) {
    const summary = check.scope !== "vault"
      ? uiText("Последний снимок охватывает только один источник.")
      : !sync
        ? uiText("Снимок выполнен по прежней схеме без сверки связанных файлов.")
        : uiText("Последняя проверка связанных файлов завершена не полностью.");
    return {
      state: check.scope !== "vault" ? "partial_scope" : !sync ? "legacy" : "incomplete",
      tone: "warn",
      title: uiText("Проверить связанные файлы"),
      summary,
      anomalies,
      uncertain,
      checkedAt: check.checkedAt || null,
      snapshotHref,
      actionLabel: uiText("Проверить снова"),
      actionHref: "#check"
    };
  }
  if ((anomalies !== null && anomalies > 0) || (uncertain !== null && uncertain > 0) || issues > 0) {
    const hasAnomaly = (anomalies !== null && anomalies > 0) || issues > 0;
    return {
      state: hasAnomaly ? "anomalies" : "uncertain",
      tone: hasAnomaly ? "warn" : "info",
      title: uiText("Проверить связанные файлы"),
      summary: hasAnomaly
        ? uiText("Обнаружены расхождения в связанных файлах.")
        : uiText("Есть неоднозначные связи файлов, требующие сверки."),
      anomalies: anomalies ?? 0,
      uncertain: uncertain ?? 0,
      checkedAt: check.checkedAt || null,
      snapshotHref: snapshotHref || "#check",
      actionLabel: uiText("Проверить снова"),
      actionHref: "#check"
    };
  }
  return {
    state: "clean",
    tone: "ok",
    title: uiText("Связанные файлы проверены"),
    summary: uiText("Расхождений в связанных файлах не обнаружено."),
    anomalies: 0,
    uncertain: 0,
    checkedAt: check.checkedAt || null,
    snapshotHref: snapshotHref || "#check",
    actionLabel: uiText("Проверить снова"),
    actionHref: "#check"
  };
}

function buildCheckSignal(data) {
  const check = data.lastCheck && typeof data.lastCheck === "object" ? data.lastCheck : null;
  if (!check || data.snapshotReadError) return null;
  const sync = check.sync && typeof check.sync === "object" ? check.sync : null;
  const issues = Number(check.issuesTotal || 0);
  const anomalies = sync && Number.isInteger(sync.anomalies) ? sync.anomalies : null;
  const uncertain = sync && Number.isInteger(sync.uncertain) ? sync.uncertain : null;
  const checkIncomplete = check.scope !== "vault" || check.status === "incomplete" || !sync || sync.complete !== true;
  let tone = "ok";
  let label = uiText("Проверка хранилища");
  let valueText = uiText("ОК");
  if (issues > 0 || (anomalies !== null && anomalies > 0)) {
    tone = "warn";
    label = uiText("Замечания проверки");
    valueText = String(issues > 0 ? issues : anomalies);
  } else if (checkIncomplete) {
    tone = "warn";
    valueText = uiText("Неполная");
  } else if (uncertain !== null && uncertain > 0) {
    tone = "info";
    valueText = String(uncertain);
  }
  return {
    kind: "check",
    tone,
    count: issues,
    label,
    valueText,
    href: check.snapshot ? "#check?snapshot=" + encodeURIComponent(check.snapshot) : "#check"
  };
}

function buildOpsModel(data) {
  const ops = data.ops && typeof data.ops === "object" ? data.ops : null;
  if (!ops) return null;
  if (ops.readError) {
    return {
      state: "read_error",
      tone: "warn",
      title: uiText("Журнал операций недоступен"),
      summary: uiText("Не удалось прочитать локальный журнал операций."),
      items: [],
      href: "#ops"
    };
  }
  const pendingCount = (ops.preparedCount || 0) + (ops.unresolvedIncompleteCount || 0) + (ops.pendingJournal ? 1 : 0);
  const needsRecovery = Boolean(ops.needsRecovery || ops.bindingMismatch || pendingCount > 0);
  return {
    state: needsRecovery ? "needs_recovery" : "ok",
    tone: needsRecovery ? "warn" : "ok",
    pendingCount,
    needsRecovery,
    items: Array.isArray(ops.items) ? ops.items.slice(0, 10) : [],
    href: "#ops"
  };
}

function buildDraftsModel(data, incomplete) {
  const raw = data.pendingDrafts && typeof data.pendingDrafts === "object" ? data.pendingDrafts : null;
  const hasError = Boolean(raw?.draftReadError) || (incomplete.has("pendingDrafts") && !(raw?.count > 0));
  if (!raw && !hasError) return null;
  const items = Array.isArray(raw?.items) ? raw.items.slice(0, 5) : [];
  if (hasError) {
    return {
      state: "read_error", tone: "warn", href: "#drafts", items,
      title: uiText("Черновики на проверке недоступны"),
      summary: raw?.draftReadError || uiText("Не удалось прочитать ожидающие черновики."),
      count: raw?.count ?? null, conflicts: raw?.conflicts ?? null
    };
  }
  const count = Number(raw.count || 0);
  const conflicts = Number(raw.conflicts || 0);
  return {
    state: conflicts > 0 ? "conflicts" : count > 0 ? "pending" : "empty",
    tone: conflicts > 0 ? "warn" : count > 0 ? "info" : "ok",
    count, conflicts, items, href: "#drafts"
  };
}

export function buildAttentionModel(data) {
  /** @type {Array<{kind: string, tone: string, count: number, label: string, href: string, valueText?: string}>} */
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
  const personalization = buildPersonalizationAttention(data);
  if (personalization?.signals?.length) signals.push(...personalization.signals);
  const checkSignal = buildCheckSignal(data);
  if (checkSignal) signals.push(checkSignal);
  const opsStatus = buildOpsModel(data);
  if (opsStatus?.state === "needs_recovery") {
    signals.push({
      kind: "ops_recovery",
      tone: "warn",
      count: Math.max(1, opsStatus.pendingCount),
      label: uiText("Незавершённые операции журнала"),
      href: "#ops"
    });
  }
  const incomplete = new Set(data.incompleteFields || []);
  const draftsStatus = buildDraftsModel(data, incomplete);
  if (draftsStatus && (draftsStatus.count > 0 || draftsStatus.conflicts > 0)) {
    signals.push({
      kind: "drafts",
      tone: draftsStatus.conflicts > 0 ? "warn" : "info",
      count: draftsStatus.count || draftsStatus.conflicts,
      label: uiText("Черновики на проверке"),
      href: "#drafts"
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
  const partial = data.complete === false || incomplete.size > 0;
  const fields = {inbox: "inboxNew", questions: "inboxQuestions", feedback: "ganttFeedback", direction_archive: "directionsNeedArchive", drafts: "pendingDrafts"};
  for (const signal of signals) {
    if (incomplete.has(fields[signal.kind])) signal.valueText = "≥ " + signal.count;
  }
  const check = data.lastCheck && typeof data.lastCheck === "object" ? data.lastCheck : null;
  const checkVerifiedCalm = Boolean(
    check
    && !data.snapshotReadError
    && check.scope === "vault"
    && check.status !== "incomplete"
    && Number(check.issuesTotal || 0) === 0
    && check.sync
    && check.sync.complete === true
  );
  const calm = !partial
    && data.inboxNew === 0 && data.inboxQuestions === 0 && data.ganttFeedback === 0
    && !(data.directionsNeedArchive > 0) && upcoming.length === 0 && checkVerifiedCalm
    && !opsStatus?.needsRecovery && opsStatus?.state !== "read_error"
    && !draftsStatus?.count && !draftsStatus?.conflicts && draftsStatus?.state !== "read_error"
    && !personalization?.hasUrgent;
  const linkedCheck = buildLinkedCheckModel(data);
  return {signals, upcoming, calm, partial, linkedCheck, opsStatus, draftsStatus, personalization};
}

const signalIcons = {
  inbox: "inbox", questions: "message-circle", feedback: "chart", direction_archive: "folder",
  check: "check", ops_recovery: "history", drafts: "file-text", context_proposals: "sparkles", glossary_inbox: "list",
};

function renderLinkedCheck({node, link, icon}, linked) {
  const toneClass = linked.tone === "warn" ? "is-warn" : linked.tone === "ok" ? "is-ok" : "is-info";
  const box = node("div", "attention-linked-check " + toneClass);
  const head = node("div", "attention-linked-head");
  const title = node("strong", "attention-linked-title", linked.title);
  if (icon) title.prepend(icon(linked.state === "clean" ? "check" : "folder", 15));
  head.append(title);
  if ((linked.anomalies || 0) > 0 || (linked.uncertain || 0) > 0) {
    const badges = node("span", "attention-linked-badges");
    const targetHref = linked.snapshotHref || "#check";
    if ((linked.anomalies || 0) > 0) {
      badges.append(link(
        counted(linked.anomalies, [uiText("группа расхождений"), uiText("группы расхождений"), uiText("групп расхождений")]),
        targetHref,
        "attention-linked-badge is-warn"
      ));
    }
    if ((linked.uncertain || 0) > 0) {
      badges.append(link(
        counted(linked.uncertain, [uiText("неопределённая группа"), uiText("неопределённые группы"), uiText("неопределённых групп")]),
        targetHref,
        "attention-linked-badge is-info"
      ));
    }
    head.append(badges);
  }
  box.append(head, node("p", "attention-linked-summary", linked.summary));
  if (linked.checkedAt) {
    const parsed = Date.parse(linked.checkedAt);
    if (!Number.isNaN(parsed)) {
      const time = node("time", "attention-linked-time", uiText("Проверка: ") + new Date(parsed).toLocaleString(uiLocale));
      time.dateTime = linked.checkedAt;
      box.append(time);
    }
  }
  const actions = node("div", "attention-linked-actions");
  if (linked.snapshotHref) actions.append(link(uiText("Открыть снимок"), linked.snapshotHref, "text-link"));
  actions.append(link(linked.actionLabel, linked.actionHref, "text-link"));
  box.append(actions);
  return box;
}

function renderAlertBox({node, link, icon}, iconName, titleText, summaryText, href, linkLabel) {
  const box = node("div", "attention-ops-alert is-warn");
  const head = node("div", "attention-linked-head");
  const title = node("strong", "attention-linked-title", titleText);
  if (icon) title.prepend(icon(iconName, 15));
  head.append(title);
  box.append(head, node("p", "attention-linked-summary", summaryText), link(linkLabel, href, "text-link"));
  return box;
}

function renderOpsStatus({node, link, icon}, opsStatus) {
  if (!opsStatus) return null;
  if (opsStatus.state === "read_error") {
    return renderAlertBox({node, link, icon}, "history", opsStatus.title, opsStatus.summary, opsStatus.href, uiText("Открыть журнал операций"));
  }
  if (!opsStatus.items?.length && !opsStatus.needsRecovery) return null;
  const box = node("div", "attention-ops");
  const head = node("div", "attention-linked-head");
  head.append(node("h3", "attention-subhead", uiText("Последние операции")), link(uiText("Журнал операций"), opsStatus.href, "text-link"));
  box.append(head);
  if (opsStatus.items?.length) {
    const list = node("ul", "attention-ops-list");
    for (const op of opsStatus.items.slice(0, 5)) {
      const li = node("li", "attention-ops-row");
      li.append(link("#" + op.seq + " · " + opCommandLabel(op), "#ops?opId=" + encodeURIComponent(op.opId), "text-link"), node("span", "muted", op.status || ""));
      list.append(li);
    }
    box.append(list);
  }
  return box;
}

function renderDraftsStatus({node, link, icon}, draftsStatus) {
  if (!draftsStatus) return null;
  if (draftsStatus.state === "read_error") {
    return renderAlertBox({node, link, icon}, "file-text", draftsStatus.title, draftsStatus.summary, draftsStatus.href, uiText("Открыть черновики"));
  }
  if (!draftsStatus.count && !draftsStatus.conflicts && !draftsStatus.items?.length) return null;
  const box = node("div", "attention-ops");
  const head = node("div", "attention-linked-head");
  const badges = node("span", "attention-linked-badges");
  badges.append(link(counted(draftsStatus.count, [uiText("черновик"), uiText("черновика"), uiText("черновиков")]), draftsStatus.href, "attention-linked-badge is-info"));
  if (draftsStatus.conflicts > 0) {
    badges.append(link(uiText("Конфликты: ") + draftsStatus.conflicts, draftsStatus.href, "attention-linked-badge is-warn"));
  }
  head.append(node("h3", "attention-subhead", uiText("Черновики на проверке")), badges, link(uiText("Открыть черновики"), draftsStatus.href, "text-link"));
  box.append(head);
  if (draftsStatus.items?.length) {
    const list = node("ul", "attention-ops-list");
    for (const draft of draftsStatus.items.slice(0, 5)) {
      const li = node("li", "attention-ops-row");
      const label = draft.summary || (draft.intent && !draft.redacted ? draft.intent : "") || (draft.kind ? draftKindLabel(draft) : draft.draftId || draftKindLabel(draft));
      li.append(link(label, "#drafts?draftId=" + encodeURIComponent(draft.draftId), "text-link"), node("span", "muted", draft.status || ""));
      list.append(li);
    }
    box.append(list);
  }
  return box;
}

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

  const ownerDenied = !isOwnerSession();
  let opsPromise = null;
  if (!ownerDenied) {
    try {
      opsPromise = Promise.resolve(fetchOps({limit: 5, personal: true}, api)).catch(err =>
        err && err.status !== 403
          ? {__opsReadError: err.message || uiText("Не удалось прочитать локальный журнал операций.")}
          : null
      );
    } catch (err) {
      opsPromise = err && err.status !== 403
        ? {__opsReadError: err.message || uiText("Не удалось прочитать локальный журнал операций.")}
        : null;
    }
  }
  Promise.all([api("overview/attention"), opsPromise])
    .then(([data, opsRes]) => {
      if (panel.isConnected === false) return;
      const ops = opsRes?.__opsReadError
        ? {readError: opsRes.__opsReadError}
        : Array.isArray(opsRes?.items)
          ? opsRes
          : null;
      const model = buildAttentionModel(ops ? {...(data || {}), ops} : (data || {}));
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
      const persBlock = renderPersonalizationAttention({node, link}, model.personalization);
      if (persBlock) body.append(persBlock);
      body.append(renderLinkedCheck({node, link, icon}, model.linkedCheck));
      const opsBlock = renderOpsStatus({node, link, icon}, model.opsStatus);
      if (opsBlock) body.append(opsBlock);
      const draftsBlock = renderDraftsStatus({node, link, icon}, model.draftsStatus);
      if (draftsBlock) body.append(draftsBlock);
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
      actions.append(link(uiText("Черновики на проверке"), "#drafts", "text-link"));
      actions.append(link(uiText("Журнал операций"), "#ops", "text-link"));
      if (actions.childElementCount) body.append(actions);
    })
    .catch(() => {
      if (panel.isConnected === false) return;
      body.replaceChildren(node("p", "empty-state", uiText("Сводка внимания временно недоступна.")));
    });

  return panel;
}
