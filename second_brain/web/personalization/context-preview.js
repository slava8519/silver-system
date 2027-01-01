import {uiText} from "../shared/i18n.js";
import {el, node} from "../shared/dom.js";
import {
  buildTargetLabel, contextMatches, contextStatuses, formatSnapshotSummary, mergeTargetTitles,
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
  if (ex.body) box.append(node("pre", "ctx-sim-body", ex.body));
  wrap.append(box);
}

function formatVersionList(versions) {
  if (!Array.isArray(versions) || !versions.length) return "—";
  return versions.map(v => `v${v}`).join(", ");
}

export function renderForgetPlan(wrap, fp, opts, targetTitles = null) {
  if (!fp || typeof fp !== "object") return;
  const summary = el("div", {className: "pref-example"});
  const ids = Array.isArray(fp.deleteIds) ? fp.deleteIds : (Array.isArray(fp.ids) ? fp.ids : []);
  const counts = [
    `${uiText("Записей")}: ${ids.length}`,
    `${uiText("Снимков версий")}: ${fp.versionsCount ?? 0}`,
    `${uiText("Привязок")}: ${fp.bindingsCount ?? 0}`,
    `${uiText("Предложений")}: ${fp.proposalsCount ?? 0}`,
  ];
  summary.append(node("strong", "", uiText("Будет удалено безвозвратно")), node("p", "", counts.join(" · ")));
  if (Array.isArray(fp.deletedSnapshots) && fp.deletedSnapshots.length) {
    summary.append(node("p", "muted", uiText("Удаляемые снимки")));
    for (const entry of fp.deletedSnapshots) {
      const kindLabel = entry.kind === "context_skill" ? uiText("Навык") : uiText("Привязка");
      summary.append(node("p", "muted", `${kindLabel} ${entry.id}: ${formatVersionList(entry.versions)}`));
    }
  }
  if (Array.isArray(fp.anonymizedSnapshots) && fp.anonymizedSnapshots.length) {
    summary.append(node("p", "muted", uiText("Обезличенные снимки переключённых привязок")));
    for (const entry of fp.anonymizedSnapshots) {
      const targetLabel = entry.target ? buildTargetLabel(entry.target, targetTitles) : entry.id;
      const cur = entry.currentVersion != null ? ` · ${uiText("Текущая версия")} v${entry.currentVersion}` : "";
      summary.append(node("p", "muted", `${targetLabel} (${entry.id})${cur} · ${uiText("Удалено")}: ${formatVersionList(entry.versions)}`));
    }
  }
  if (opts?.kind === "context_binding") summary.append(node("p", "muted", uiText("Связанный ситуативный навык останется в библиотеке.")));
  wrap.append(summary);
}

function formatComparisonSkill(skill) {
  if (!skill || typeof skill !== "object") return uiText("Ещё не создано");
  const head = [
    skill.title || "",
    skill.status ? (contextStatuses[skill.status] || skill.status) : "",
    skill.version != null ? `v${skill.version}` : "",
  ].filter(Boolean).join(" · ");
  return [head, skill.body || ""].filter(Boolean).join("\n\n");
}

function formatComparisonBinding(binding, targetTitles) {
  if (!binding || typeof binding !== "object") return uiText("Ещё не создано");
  return formatSnapshotSummary(binding, targetTitles);
}

export function renderComparisonBlock(wrap, comparison, targetTitles = null) {
  if (!comparison || typeof comparison !== "object") return;
  const box = el("div", {className: "ctx-comparison"});
  if (comparison.beforeSkill || comparison.afterSkill) {
    box.append(
      node("strong", "", uiText("Сравнение навыка")),
      renderContextDiff(
        uiText("Сейчас"), formatComparisonSkill(comparison.beforeSkill),
        uiText("После"), formatComparisonSkill(comparison.afterSkill),
      ),
    );
  }
  if (comparison.beforeBinding || comparison.afterBinding) {
    box.append(
      node("strong", "", uiText("Сравнение привязки")),
      renderContextDiff(
        uiText("Сейчас"), formatComparisonBinding(comparison.beforeBinding, targetTitles),
        uiText("После"), formatComparisonBinding(comparison.afterBinding, targetTitles),
      ),
    );
  }
  if (box.childElementCount > 0) wrap.append(box);
}

function renderBulkForgetPreview(wrap, previewRes, opts, targetTitles) {
  const list = Array.isArray(previewRes.items) && previewRes.items.length
    ? previewRes.items
    : (Array.isArray(opts.items) && opts.items.length ? opts.items : (Array.isArray(previewRes.affected) ? previewRes.affected : []));
  const count = Number.isInteger(previewRes.forgottenCount)
    ? previewRes.forgottenCount
    : (Number.isInteger(previewRes.count) ? previewRes.count : list.length);
  const box = el("div", {className: "pref-example"});
  box.append(node("strong", "", `${uiText("Затронуто предложений")}: ${count}`));
  if (list.length) {
    const ul = el("ul", {className: "gl-bulk-preview-list"});
    for (const entry of list.slice(0, 50)) {
      const label = typeof entry === "string"
        ? entry
        : [entry.title || entry.id, entry.target ? buildTargetLabel(entry.target, targetTitles) : ""].filter(Boolean).join(" · ");
      ul.append(node("li", "", label));
    }
    box.append(ul);
  }
  wrap.append(box);
}

export function renderContextPreview(box, mode, previewRes, targetTitles = null, opts = {}) {
  if (targetTitles && previewRes?.targetTitles) mergeTargetTitles(targetTitles, previewRes.targetTitles);
  box.replaceChildren();
  const wrap = el("div", {className: "pref-grid"});
  if (mode === "bulk_forget_proposals") renderBulkForgetPreview(wrap, previewRes, opts, targetTitles);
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
  if (previewRes.before?.forgetPlan) renderForgetPlan(wrap, previewRes.before.forgetPlan, opts, targetTitles);
  if (previewRes.comparison) renderComparisonBlock(wrap, previewRes.comparison, targetTitles);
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
