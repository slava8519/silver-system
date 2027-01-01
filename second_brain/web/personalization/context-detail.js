import {uiText} from "../shared/i18n.js";
import {button, el, labelled, link, node, notice, option} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {obsidianOpenUrl} from "../shared/obsidian.js";
import {
  bindingSkillStatusLabel, buildTargetLabel, contextActions, contextCoverages, contextMatches, contextOrigins,
  contextPurposes, contextStatuses, describeContextError, formatContextDateTime, formatOperationsLabel,
  mergeTargetTitles,
} from "./context-labels.js";
import {openContextEditor} from "./context-editor.js";
import {renderContextDiff} from "./context-preview.js";
import {formatEscalationReason, renderAuditBadge, renderGateReportCard} from "./context-gate-passport.js";

export function appendDetailLifecycleActions(actions, ctx, detail, shownVer, session) {
  const isBinding = detail.kind === "context_binding";
  if (detail.kind === "context_proposal") {
    if (detail.status === "proposed") {
      actions.append(
        button(uiText("Принять"), "button button-primary", () => { session.close(); openContextEditor(ctx, "accept", {id: detail.id}); }),
        button(uiText("Уточнить и принять"), "button button-secondary", () => { session.close(); openContextEditor(ctx, "accept_edit", {id: detail.id}); }),
      );
    }
    if (detail.status === "proposed" || detail.status === "needs_review") {
      actions.append(button(uiText("Отклонить"), "button button-secondary", () => { session.close(); openContextEditor(ctx, "reject", {id: detail.id}); }));
    }
    if (detail.status !== "proposed") {
      actions.append(button(uiText("Забыть"), "pager-action pref-forget", () => { session.close(); openContextEditor(ctx, "forget", {id: detail.id, kind: detail.kind}); }));
    }
    return;
  }
  if (isBinding && detail.fields?.skillId && detail.skillStatus != null && detail.skillStatus !== "active") {
    actions.append(button(uiText("Открыть навык"), "button button-secondary", () => {
      session.close();
      openContextDetail(ctx, {id: detail.fields.skillId, kind: "context_skill", title: detail.skillTitle || detail.fields.skillId});
    }));
  }
  if (detail.status === "needs_review") {
    const scopeProblem = Boolean(detail.brokenScope || detail.scopeMismatch);
    for (const recMode of scopeProblem ? ["confirm_scope", "accept_edit", "return_approved"] : ["accept_edit", "return_approved"]) {
      if (recMode === "confirm_scope" && !isBinding) continue;
      actions.append(button(contextActions[recMode], "button button-secondary", () => {
        session.close();
        openContextEditor(ctx, "reconcile", {
          id: detail.id, kind: detail.kind,
          brokenScope: detail.brokenScope, scopeMismatch: detail.scopeMismatch, reconcileMode: recMode,
        });
      }));
    }
  } else if (detail.status === "revoked" || detail.status === "expired" || shownVer !== detail.version) {
    actions.append(button(uiText("Восстановить эту версию"), "button button-primary", () => {
      session.close();
      openContextEditor(ctx, "restore", {id: detail.id, version: shownVer, kind: detail.kind, validUntil: detail.fields?.validUntil});
    }));
  }
  if (detail.status === "active" || detail.status === "paused") {
    if (isBinding) {
      actions.append(
        button(uiText("Изменить связь"), "button button-secondary", () => {
          session.close();
          openContextEditor(ctx, "save_binding", {binding: {id: detail.id, revision: detail.revision, ...detail.fields}});
        }),
        button(uiText("Создать копию для этой карточки"), "button button-secondary", () => {
          session.close();
          openContextEditor(ctx, "fork", {binding: {id: detail.id, ...detail.fields}});
        }),
      );
    } else {
      actions.append(button(uiText("Изменить"), "button button-secondary", () => {
        session.close();
        openContextEditor(ctx, "save_skill", {
          skill: {
            id: detail.id, revision: detail.revision,
            title: detail.fields?.title, body: detail.body,
            specVersion: detail.fields?.specVersion || detail.specVersion || "",
          },
        });
      }));
    }
    const act = detail.status === "active" ? "pause" : "resume";
    actions.append(button(contextActions[act], "button button-secondary", () => {
      session.close();
      openContextEditor(ctx, act, {id: detail.id, kind: detail.kind});
    }));
  }
  if (detail.status !== "revoked") {
    actions.append(button(uiText("Отозвать"), "pager-action", () => { session.close(); openContextEditor(ctx, "revoke", {id: detail.id, kind: detail.kind}); }));
  }
  actions.append(button(uiText("Забыть"), "pager-action pref-forget", () => { session.close(); openContextEditor(ctx, "forget", {id: detail.id, kind: detail.kind}); }));
}

export function renderBindingFieldsBox(statusEl, f, targetTitles) {
  const box = el("div", {className: "pref-example"},
    node("p", "", `${uiText("Область")}: ${buildTargetLabel(f.target, targetTitles)}`),
    node("p", "", `${uiText("Охват")}: ${contextCoverages[f.coverage] || f.coverage}`),
    node("p", "", `${uiText("Действие")}: ${formatOperationsLabel(f.operations)}`),
    node("p", "", `${uiText("Назначение результата")}: ${contextPurposes[f.purpose] || f.purpose || "owner"}`),
    node("p", "", `${uiText("Когда")}: ${f.match === "always" ? contextMatches.always : (f.condition || "")}`));
  if (f.match === "when" && f.whenNot) box.append(node("p", "", `${uiText("Когда НЕ применять (when_not)")}: ${f.whenNot}`));
  if (f.group) box.append(node("p", "", `${uiText("Группа правил")}: ${f.group}`));
  if (f.validUntil) box.append(node("p", "", `${uiText("До ")}${formatContextDateTime(f.validUntil)}`));
  statusEl.append(box);
}

export function openContextDetail(ctx, item) {
  if (editorDialogOpen()) return null;
  const content = el("div", {className: "pref-grid ctx-detail"});
  const statusEl = el("div", {className: "ctx-detail-body"}, node("p", "muted", uiText("Загружаем карточку…")));
  content.append(statusEl);
  const closeBtn = button(uiText("Закрыть"), "button button-secondary", () => session.requestClose());
  const kindLabel = item.kind === "context_skill" ? uiText("Ситуативный навык")
    : item.kind === "context_proposal" ? uiText("Предложение навыка") : uiText("Привязка навыка");
  const session = openEditorDialog({
    title: item.title || item.skillTitle || contextActions[item.action] || item.id,
    context: kindLabel,
    content,
    size: "full",
    trigger: ctx.trigger,
    isDirty: () => false,
  });

  let detailSeq = 0;
  async function loadVersion(version = null) {
    const seq = ++detailSeq;
    statusEl.replaceChildren(node("p", "muted", uiText("Загружаем карточку…")));
    try {
      const payload = version != null ? {id: item.id, version} : {id: item.id};
      const detail = await ctx.request("detail", payload);
      if (seq !== detailSeq || !content.isConnected) return;
      if (detail?.targetTitles) mergeTargetTitles(ctx.targetTitles, detail.targetTitles);
      renderDetailBody(detail, version);
    } catch (error) {
      if (seq === detailSeq && content.isConnected) statusEl.replaceChildren(notice(describeContextError(error)));
    }
  }

  function renderDetailBody(detail, requestedVersion) {
    statusEl.replaceChildren();
    const shownVer = Number(requestedVersion ?? detail.requestedVersion ?? detail.version ?? 1);
    const effStatusLabel = detail.kind === "context_binding" && detail.status === "active" && detail.skillStatus != null && detail.skillStatus !== "active"
      ? bindingSkillStatusLabel(detail.skillStatus)
      : (contextStatuses[detail.status] || detail.status);
    const meta = el("div", {className: "ctx-badges"},
      node("span", "ctx-badge", effStatusLabel),
      detail.version != null ? node("span", "muted", `v${detail.version}`) : null,
      node("span", "muted", contextOrigins[detail.origin] || detail.origin));
    const specVer = detail.specVersion || detail.fields?.specVersion || "";
    if (specVer) {
      const isV2 = specVer === "skill-spec/v2";
      meta.append(el("span", {className: isV2 ? "ctx-badge ctx-badge-v2" : "ctx-badge ctx-badge-v1"}, isV2 ? "v2" : uiText("v1 legacy")));
    }
    const approvedVia = detail.approvedVia || detail.fields?.approvedVia || "";
    const auditEl = renderAuditBadge(approvedVia);
    if (auditEl) meta.append(auditEl);
    const escReasons = detail.escalationReasons || detail.fields?.escalationReasons || [];
    if (Array.isArray(escReasons)) {
      for (const code of escReasons) {
        if (code) meta.append(el("span", {className: "ctx-badge ctx-badge-escalate"}, formatEscalationReason(code)));
      }
    }
    if (detail.cardPath && (ctx.root || ctx.vault)) {
      const href = ctx.root ? obsidianOpenUrl({root: ctx.root, path: detail.cardPath}) : obsidianOpenUrl({vault: ctx.vault, file: detail.cardPath});
      meta.append(link(uiText("Открыть в Obsidian ↗"), href, "text-link obsidian-open-link"));
    }
    statusEl.append(meta, node("code", "pref-version", `${detail.id} · ${detail.revision}`));
    const gateReport = detail.gateReport || detail.fields?.gateReport || null;
    if (gateReport) {
      const gateCard = renderGateReportCard(gateReport, {auditBadge: approvedVia});
      if (gateCard) statusEl.append(gateCard);
    }

    if (Array.isArray(detail.versions) && detail.versions.length > 0) {
      const verSel = el("select", {name: "detailVersion"});
      for (const v of [...detail.versions].sort((a, b) => b.version - a.version)) {
        const suffix = v.unavailable ? ` (${uiText("недоступна")})` : v.version === detail.version ? ` (${uiText("текущая")})` : "";
        const opt = option(String(v.version), `v${v.version}${suffix}`);
        if (v.unavailable) opt.disabled = true;
        verSel.append(opt);
      }
      verSel.value = String(shownVer);
      verSel.addEventListener("change", () => loadVersion(Number(verSel.value)));
      statusEl.append(labelled(uiText("Версия снимка"), verSel));
    }

    const change = detail.fields?.change;
    if (detail.kind === "context_proposal" && change) {
      statusEl.append(node("p", "muted", `${uiText("Действие")}: ${contextActions[change.action] || change.action}`));
      if (detail.baseRevision) statusEl.append(node("p", "muted", `${uiText("Базовая ревизия")}: ${detail.baseRevision.slice(0, 12)}…`));
      if (change.binding?.target) renderBindingFieldsBox(statusEl, change.binding, ctx.targetTitles);
    }
    if (detail.body != null) {
      statusEl.append(node("h3", "", uiText("Текст методики")), node("pre", "ctx-sim-body", detail.body));
    } else if (detail.fields?.target) {
      renderBindingFieldsBox(statusEl, detail.fields, ctx.targetTitles);
    }
    if (detail.kind === "context_proposal" && detail.status === "needs_review" && detail.currentText) {
      statusEl.append(node("p", "pref-caution", uiText("Файл предложения изменился или повреждён. Простое принятие заблокировано.")),
        node("pre", "ctx-sim-body", detail.currentText));
    } else if (shownVer !== detail.version && detail.selectedText != null && detail.approvedText != null) {
      statusEl.append(renderContextDiff(
        `${uiText("Выбранный снимок")} v${shownVer}`, detail.selectedText,
        `${uiText("Текущая версия")} v${detail.version}`, detail.approvedText,
      ));
    } else if (detail.approvedText && detail.currentText && detail.approvedText !== detail.currentText) {
      statusEl.append(renderContextDiff(
        uiText("Одобрено"), detail.approvedText,
        uiText("В файле"), detail.currentText,
      ));
    }

    const actions = el("div", {className: "work-tools"});
    appendDetailLifecycleActions(actions, ctx, detail, shownVer, session);
    actions.append(closeBtn);
    statusEl.append(actions);

    if (Array.isArray(detail.events) && detail.events.length) {
      const evBox = el("details", {className: "pref-details"}, node("summary", "", uiText("История изменений · ") + detail.events.length));
      for (const ev of [...detail.events].reverse()) {
        const label = contextActions[ev.action] || ev.action;
        const ver = ev.version ? ` · v${ev.version}` : "";
        evBox.append(node("p", "muted", `${formatContextDateTime(ev.at)} · ${label}${ver}`));
      }
      statusEl.append(evBox);
    }
  }

  loadVersion();
  return session;
}
