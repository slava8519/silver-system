import {uiText} from "../shared/i18n.js";
import {el, node} from "../shared/dom.js";
import {
  buildTargetLabel, contextMatches, formatSnapshotSummary, mergeTargetTitles,
} from "./context-labels.js";

export function renderContextDiff(leftLabel, leftText, rightLabel, rightText) {
  return el("div", {className: "pref-pair ctx-diff"},
    el("div", {}, node("span", "muted", leftLabel), node("pre", "ctx-sim-body", leftText || "—")),
    el("div", {}, node("span", "muted", rightLabel), node("pre", "ctx-sim-body", rightText || "—")));
}

export function renderFirstApprovalExample(wrap, ex, targetTitles) {
  if (!ex || typeof ex !== "object") return;
  const box = el("div", {className: "pref-example"});
  box.append(node("strong", "", uiText("Пример передачи клиенту")));
  const head = [ex.title, ex.version ? `v${ex.version}` : "", ex.skillId].filter(Boolean).join(" · ");
  if (head) box.append(node("p", "", head));
  const meta = [ex.scope ? buildTargetLabel(ex.scope, targetTitles) : "",
    ex.match === "always" ? contextMatches.always : (ex.condition || "")].filter(Boolean).join(" · ");
  if (meta) box.append(node("p", "muted", meta));
  if (ex.body) box.append(node("pre", "ctx-sim-body", ex.body.length > 280 ? ex.body.slice(0, 279) + "…" : ex.body));
  wrap.append(box);
}

export function renderForgetPlan(wrap, fp, opts) {
  if (!fp || typeof fp !== "object") return;
  const summary = el("div", {className: "pref-example"});
  summary.append(node("strong", "", uiText("Будет удалено безвозвратно")),
    node("p", "", [`${uiText("Записей")}: ${(fp.ids || []).length}`, `${uiText("Снимков версий")}: ${fp.versionsCount ?? 0}`,
      `${uiText("Привязок")}: ${fp.bindingsCount ?? 0}`, `${uiText("Предложений")}: ${fp.proposalsCount ?? 0}`].join(" · ")));
  if (opts?.kind === "context_binding") summary.append(node("p", "muted", uiText("Связанный ситуативный навык останется в библиотеке.")));
  wrap.append(summary);
}

export function renderContextPreview(box, mode, previewRes, targetTitles = null, opts = {}) {
  if (targetTitles && previewRes?.targetTitles) mergeTargetTitles(targetTitles, previewRes.targetTitles);
  box.replaceChildren();
  const wrap = el("div", {className: "pref-grid"});
  if (previewRes.firstApproval) {
    wrap.append(el("p", {className: "pref-caution"},
      uiText("Первое одобрение: ИИ-клиент получит текст навыка, область, ID и версию при подходящем запросе. Эти данные могут остаться в истории чата.")));
    renderFirstApprovalExample(wrap, previewRes.firstApprovalExample, targetTitles);
  }
  for (const w of previewRes.warnings || []) wrap.append(node("p", "pref-caution", w));
  if (previewRes.before?.diff?.approvedText != null || previewRes.before?.diff?.currentText != null) {
    wrap.append(renderContextDiff(
      uiText("Одобрено"), previewRes.before.diff.approvedText || "—",
      uiText("В файле"), previewRes.before.diff.currentText || "—",
    ));
  }
  if (previewRes.before?.forgetPlan) renderForgetPlan(wrap, previewRes.before.forgetPlan, opts);
  if (previewRes.before || previewRes.after) {
    const pair = el("div", {className: "pref-pair"},
      el("div", {}, node("span", "muted", uiText("Сейчас")), node("p", "", formatSnapshotSummary(previewRes.before, targetTitles))),
      el("div", {}, node("span", "muted", uiText("После")), node("p", "", formatSnapshotSummary(previewRes.after, targetTitles))));
    wrap.append(pair);
  }
  const affected = Array.isArray(previewRes.affected) ? previewRes.affected : [];
  const count = previewRes.affectedCount ?? affected.length;
  if (count > 0) {
    const open = ["save_skill", "forget", "reconcile", "pause", "revoke"].includes(mode);
    const details = el("details", {className: "ctx-affected", open},
      node("summary", "", uiText("Затронутые привязки и записи · ") + count));
    for (const entry of affected) {
      const label = typeof entry === "string"
        ? entry
        : [entry.title || entry.id, entry.target ? buildTargetLabel(entry.target, targetTitles) : "", entry.version ? `v${entry.version}` : ""].filter(Boolean).join(" · ");
      details.append(node("p", "muted", label));
    }
    wrap.append(details);
  }
  box.append(wrap);
}
