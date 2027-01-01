import {uiText} from "../shared/i18n.js";
import {el, node} from "../shared/dom.js";

export const AUDIT_BADGE_CHAT_GATE = "chat_gate_verified";

const ESCALATION_LABELS = {
  scope_vault: () => uiText("Область vault"),
  purpose_deliverable: () => uiText("Внешний отчёт deliverable"),
  session_tainted: () => uiText("Сессия после чтения недоверенных данных"),
  interactive_disabled: () => uiText("Интерактивное применение отключено"),
  reviewer_disagreement: () => uiText("Спор критиков"),
  trigger_overlap: () => uiText("Пересечение триггеров"),
  skill_conflict: () => uiText("Конфликт навыков"),
  scope_requires_review: () => uiText("Область требует проверки"),
  security_escalate: () => uiText("Проверка безопасности"),
};

export function formatEscalationReason(code) {
  const key = String(code || "");
  return Object.hasOwn(ESCALATION_LABELS, key) ? ESCALATION_LABELS[key]() : key;
}

export function formatNetLiftPct(netLift) {
  const num = Number(netLift);
  if (!Number.isFinite(num)) return "";
  const pct = Math.abs(num) <= 1.0001 ? Math.round(num * 100) : Math.round(num);
  return pct > 0 ? `+${pct}%` : `${pct}%`;
}

export function formatRatePct(rate) {
  const num = Number(rate);
  if (!Number.isFinite(num)) return "";
  const pct = Math.abs(num) <= 1.0001 ? Math.round(num * 100) : Math.round(num);
  return `${pct}%`;
}

export function renderAuditBadge(auditBadge) {
  if (auditBadge !== AUDIT_BADGE_CHAT_GATE) return null;
  return el("span", {
    className: "ops-pill is-info ctx-audit-badge",
    dataset: {auditBadge: AUDIT_BADGE_CHAT_GATE},
  }, uiText("из чата · проверено гейтом"));
}

function gateChip(text, tone = "", extraDataset = null) {
  const cls = tone ? `ctx-gate-chip ${tone}` : "ctx-gate-chip";
  return el("span", extraDataset ? {className: cls, dataset: extraDataset} : {className: cls}, text);
}

function verdictTone(verdict) {
  const norm = String(verdict || "").toLowerCase();
  if (norm === "pass" || norm === "approved") return "is-ok";
  if (norm === "block" || norm === "reject" || norm === "rejected" || norm === "fail") return "is-danger";
  return "is-warn";
}

export function renderGatePassportStrip(gateReport, {fallbackBodyTokens = null} = {}) {
  const strip = el("div", {className: "ctx-gate-strip", dataset: {gatePassport: "1"}});
  if (!gateReport || typeof gateReport !== "object") {
    strip.append(gateChip(uiText("Без паспорта гейта (v1)"), "is-muted", {gateLegacy: "1"}));
    if (fallbackBodyTokens != null && Number.isFinite(Number(fallbackBodyTokens))) {
      strip.append(gateChip(`${uiText("Токены")} (${Math.trunc(Number(fallbackBodyTokens))}/500)`));
    }
    return strip;
  }

  const metrics = gateReport.metrics && typeof gateReport.metrics === "object" ? gateReport.metrics : {};
  const tokens = metrics.bodyTokens ?? gateReport.bodyTokens ?? fallbackBodyTokens;
  const maxTokens = metrics.maxTokens ?? 500;
  if (tokens != null && Number.isFinite(Number(tokens))) {
    const tNum = Math.trunc(Number(tokens));
    const tTone = tNum > maxTokens ? "is-danger" : tNum > 350 ? "is-warn" : "is-ok";
    strip.append(gateChip(`${uiText("Токены")} (${tNum}/${maxTokens})`, tTone, {gateMetric: "tokens"}));
  }

  const rules = metrics.atomicRules ?? gateReport.atomicRules;
  const maxRules = metrics.maxRules ?? 7;
  if (rules != null && Number.isFinite(Number(rules))) {
    const rNum = Math.trunc(Number(rules));
    const rTone = rNum > maxRules || rNum <= 0 ? "is-danger" : "is-ok";
    strip.append(gateChip(`${uiText("Правил")} (${rNum}/${maxRules})`, rTone, {gateMetric: "rules"}));
  }

  if (gateReport.clarityScore != null && Number.isFinite(Number(gateReport.clarityScore))) {
    const cNum = Math.round(Number(gateReport.clarityScore));
    strip.append(gateChip(`Clarity (${cNum}/100)`, cNum >= 80 ? "is-ok" : "is-warn", {gateMetric: "clarity"}));
  }

  if (gateReport.triggerF1 != null && Number.isFinite(Number(gateReport.triggerF1))) {
    const f1Num = Number(gateReport.triggerF1);
    strip.append(gateChip(`Trigger F1 (${f1Num.toFixed(2)})`, f1Num >= 0.85 ? "is-ok" : "is-warn", {gateMetric: "trigger_f1"}));
  }

  const ab = gateReport.abEval && typeof gateReport.abEval === "object" ? gateReport.abEval : null;
  if (ab && ab.netLift != null && Number.isFinite(Number(ab.netLift))) {
    const liftStr = formatNetLiftPct(ab.netLift);
    const okLift = Number(ab.netLift) > 0 && !(Number(ab.regressions) > 0);
    strip.append(gateChip(`A/B Net Lift (${liftStr})`, okLift ? "is-ok" : "is-danger", {gateMetric: "net_lift"}));
  }
  if (ab && Number(ab.regressions) > 0) {
    strip.append(gateChip(`${uiText("Регрессии")}: ${ab.regressions}`, "is-danger", {gateMetric: "regressions"}));
  }

  if (gateReport.securityVerdict) {
    const sec = String(gateReport.securityVerdict).toUpperCase();
    strip.append(gateChip(`Security: ${sec}`, verdictTone(sec), {gateMetric: "security"}));
  }

  if (gateReport.conflictStatus && gateReport.conflictStatus !== "none") {
    strip.append(gateChip(`${uiText("Конфликт")}: ${gateReport.conflictStatus}`, "is-warn", {gateMetric: "conflict"}));
  }

  return strip;
}

export function renderGateReportCard(gateReport, {auditBadge = "", title = ""} = {}) {
  if (!gateReport || typeof gateReport !== "object") return null;
  const card = el("section", {className: "ctx-gate-card", dataset: {gateReportCard: "1"}});
  const head = el("div", {className: "ctx-gate-card-head"},
    node("strong", "", title || uiText("Паспорт гейта качества")));
  const badgeEl = renderAuditBadge(auditBadge);
  if (badgeEl) head.append(badgeEl);
  if (gateReport.verdict) {
    const vText = String(gateReport.verdict).toUpperCase();
    head.append(el("span", {className: `ops-pill ${verdictTone(vText)}`, dataset: {gateVerdict: vText}}, vText));
  }
  card.append(head, renderGatePassportStrip(gateReport));

  const ab = gateReport.abEval && typeof gateReport.abEval === "object" ? gateReport.abEval : null;
  const metaParts = [
    gateReport.gateVersion ? `${uiText("Версия гейта")}: ${gateReport.gateVersion}` : "",
    gateReport.executor ? `${uiText("Исполнитель")}: ${gateReport.executor}` : "",
    gateReport.iterations != null ? `${uiText("Итераций")}: ${gateReport.iterations}` : "",
    gateReport.triggerUnclearRate != null ? `Unclear: ${formatRatePct(gateReport.triggerUnclearRate)}` : "",
    ab?.scenariosRun != null ? `${uiText("Сценариев A/B")}: ${ab.scenariosRun}` : "",
    ab?.baselinePassRate != null && ab?.candidatePassRate != null
      ? `A/B: ${formatRatePct(ab.baselinePassRate)} → ${formatRatePct(ab.candidatePassRate)}`
      : "",
    ab?.tokenOverheadPct != null ? `${uiText("Оверхед токенов")}: +${Math.round(Number(ab.tokenOverheadPct))}%` : "",
  ].filter(Boolean);
  if (metaParts.length) card.append(node("p", "muted ops-meta", metaParts.join(" · ")));

  if (gateReport.bodyHash) {
    const hashText = String(gateReport.bodyHash);
    const code = node("code", "pref-version", `bodyHash: ${hashText}`);
    code.title = hashText;
    card.append(code);
  }

  const bullets = Array.isArray(gateReport.summaryBullets) ? gateReport.summaryBullets.filter(Boolean) : [];
  if (bullets.length) {
    const ul = el("ul", {className: "ctx-prop-bullets"});
    for (const line of bullets) ul.append(node("li", "", String(line)));
    card.append(ul);
  }
  return card;
}
