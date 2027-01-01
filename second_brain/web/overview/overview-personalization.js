import {counted} from "../shared/dom.js";
import {uiText} from "../shared/i18n.js";

function normalizeBatchOp(raw) {
  if (!raw || typeof raw !== "object" || !raw.opId) return null;
  const count = Number(raw.count || 0);
  if (!(count > 0)) return null;
  return {opId: String(raw.opId), count, at: raw.at || null};
}

export function buildPersonalizationAttention(data) {
  const raw = data?.personalization && typeof data.personalization === "object" ? data.personalization : null;
  if (!raw) return null;
  const contextProposals = Number(raw.contextProposals || 0);
  const contextProposalLimit = Number(raw.contextProposalLimit || 50);
  const glossaryInbox = Number(raw.glossaryInbox || 0);
  const glossaryBacklog = Number(raw.glossaryBacklog || 0);
  const glossaryStale = Number(raw.glossaryStale || 0);
  const pendingGlossaryTriageDrafts = Number(raw.pendingGlossaryTriageDrafts || 0);
  const lastAutoArchive = normalizeBatchOp(raw.lastAutoArchive);
  const lastAgentReject = normalizeBatchOp(raw.lastAgentReject);

  const signals = [];
  if (contextProposals > 0) {
    signals.push({
      kind: "context_proposals",
      tone: "warn",
      count: contextProposals,
      valueText: `${contextProposals} / ${contextProposalLimit}`,
      label: uiText("Ситуативные навыки на проверке"),
      href: "#inbox?view=questions",
    });
  }
  if (glossaryInbox > 0) {
    signals.push({
      kind: "glossary_inbox",
      tone: "warn",
      count: glossaryInbox,
      label: uiText("Словарь на уточнении"),
      href: "#inbox?view=questions",
    });
  }

  return {
    contextProposals,
    contextProposalLimit,
    glossaryInbox,
    glossaryBacklog,
    glossaryStale,
    pendingGlossaryTriageDrafts,
    lastAutoArchive,
    lastAgentReject,
    signals,
    hasUrgent: contextProposals > 0 || glossaryInbox > 0,
  };
}

export function renderPersonalizationAttention({node, link}, pers) {
  if (!pers) return null;
  const chips = [];
  if (pers.glossaryBacklog > 0) {
    chips.push(link(
      `${uiText("Бэклог словаря")}: ${pers.glossaryBacklog}`,
      "#personalization?section=glossary&status=proposed&visibility=backlog",
      "attention-linked-badge is-info",
    ));
  }
  if (pers.glossaryStale > 0) {
    chips.push(link(
      `${uiText("Устаревшие термины")}: ${pers.glossaryStale}`,
      "#personalization?section=glossary&status=proposed",
      "attention-linked-badge is-info",
    ));
  }
  if (pers.pendingGlossaryTriageDrafts > 0) {
    chips.push(link(
      `${uiText("Черновик разбора словаря")}: ${pers.pendingGlossaryTriageDrafts}`,
      "#drafts",
      "attention-linked-badge is-info",
    ));
  }

  const undoRows = [];
  if (pers.lastAutoArchive) {
    const termsText = counted(pers.lastAutoArchive.count, [uiText("термин"), uiText("термина"), uiText("терминов")]);
    const row = node("div", "attention-pers-undo");
    row.dataset.persUndo = "auto_archive";
    row.append(
      node("span", "ops-meta", `${uiText("Авто-архивация словаря по TTL")}: ${termsText}`),
      link(uiText("Отменить"), "#ops?opId=" + encodeURIComponent(pers.lastAutoArchive.opId), "text-link"),
    );
    undoRows.push(row);
  }
  if (pers.lastAgentReject) {
    const termsText = counted(pers.lastAgentReject.count, [uiText("термин"), uiText("термина"), uiText("терминов")]);
    const row = node("div", "attention-pers-undo");
    row.dataset.persUndo = "agent_reject";
    row.append(
      node("span", "ops-meta", `${uiText("Агент отклонил предложенный шум")}: ${termsText}`),
      link(uiText("Отменить"), "#ops?opId=" + encodeURIComponent(pers.lastAgentReject.opId), "text-link"),
    );
    undoRows.push(row);
  }

  if (!chips.length && !undoRows.length) return null;
  const wrap = node("div", "attention-pers-strip");
  wrap.dataset.attentionPersonalization = "1";
  if (chips.length) {
    const chipRow = node("div", "attention-linked-badges");
    chipRow.append(...chips);
    wrap.append(chipRow);
  }
  for (const row of undoRows) wrap.append(row);
  return wrap;
}
