import {uiText} from "../shared/i18n.js";
import {button, el, labelled, node, notice, option} from "../shared/dom.js";
import {editorDialogOpen, openEditorDialog} from "../shared/editor-dialog.js";
import {
  buildTargetLabel,
  CONTEXT_OPERATIONS,
  contextMatches,
  contextOmittedReasons,
  contextOperations,
  contextPurposes,
  contextStatuses,
  contextVoteLabels,
  describeContextError,
} from "./context-labels.js";

export function buildCandidatesPayload({target, operation = "analyze", purpose = "owner", offset = 0, revision = null}) {
  const payload = {
    target,
    operation: CONTEXT_OPERATIONS.includes(operation) ? operation : "analyze",
    audience: "owner",
    purpose: purpose === "deliverable" ? "deliverable" : "owner",
  };
  if (offset > 0) {
    payload.offset = offset;
    if (revision) payload.revision = revision;
  } else if (revision) {
    payload.revision = revision;
  }
  return payload;
}

export function buildResolvePayload({target, operation = "analyze", purpose = "owner", revision, votes = {}}) {
  return {
    target,
    operation: CONTEXT_OPERATIONS.includes(operation) ? operation : "analyze",
    audience: "owner",
    purpose: purpose === "deliverable" ? "deliverable" : "owner",
    revision,
    votes,
  };
}

function renderChain(chain, targetTitles) {
  const box = el("div", {className: "ctx-chain"});
  box.append(node("span", "muted", uiText("Цепочка цели · ")));
  if (!Array.isArray(chain) || !chain.length) {
    box.append(node("span", "", "—"));
    return box;
  }
  chain.forEach((step, idx) => {
    if (idx > 0) box.append(node("span", "muted", " → "));
    box.append(node("span", "ctx-chain-step", buildTargetLabel(step, targetTitles)));
  });
  return box;
}

export function renderSimulationOutcome(container, response, candidateMap = new Map(), targetTitles = null) {
  container.replaceChildren();
  const status = response?.status || "none";
  const banner = el("div", {className: "ctx-sim-status"});
  if (status === "ok") {
    banner.append(node("strong", "", uiText("Результат моделирования · выбрано навыков: ") + (response.selected?.length || 0)));
  } else if (status === "none") {
    banner.append(node("strong", "", uiText("Подходящих навыков нет.")));
  } else if (status === "uncertain") {
    banner.append(notice(uiText("Выбор остановлен: одно из условий отмечено как «Неясно».")));
  } else if (status === "conflict") {
    banner.append(notice(uiText("Обнаружен конфликт двух навыков одной группы на одном уровне.")));
  } else if (status === "stale_revision") {
    banner.append(notice(uiText("Список кандидатов устарел. Обновите моделирование.")));
  } else if (contextStatuses[status]) {
    banner.append(notice(contextStatuses[status]));
  } else {
    banner.append(notice(describeContextError({payload: {code: status}})));
  }
  container.append(banner);

  if (Array.isArray(response?.selected) && response.selected.length) {
    const selectedWrap = el("div", {className: "ctx-sim-list"});
    selectedWrap.append(node("h3", "", uiText("Войдут в ответ")));
    for (const item of response.selected) {
      const card = el("article", {className: "ctx-sim-row"});
      const reason = item.reason === "always" ? contextMatches.always : uiText("Условие подошло");
      card.append(
        el("div", {className: "ctx-badges"},
          node("strong", "", `${item.title || item.skillId} · v${item.version}`),
          node("span", "ctx-badge", reason),
          node("span", "muted", buildTargetLabel(item.scope, targetTitles))),
      );
      if (item.body) card.append(node("pre", "ctx-sim-body", item.body));
      selectedWrap.append(card);
    }
    container.append(selectedWrap);
  }

  if (Array.isArray(response?.omitted) && response.omitted.length) {
    const omittedWrap = el("div", {className: "ctx-sim-list"});
    omittedWrap.append(node("h3", "", uiText("Не применены")));
    for (const entry of response.omitted) {
      const cand = candidateMap.get(entry.bindingId);
      const label = cand ? `${cand.title} · v${cand.version}` : entry.bindingId;
      const reason = contextOmittedReasons[entry.reason] || entry.reason;
      omittedWrap.append(el("p", {className: "muted"}, `${label} — ${reason}`));
    }
    container.append(omittedWrap);
  }
}

async function fetchAllCandidates(request, baseQuery) {
  const all = [];
  let offset = 0;
  let revision = null;
  let first = null;
  while (true) {
    const res = await request("candidates", buildCandidatesPayload({...baseQuery, offset, revision}));
    if (!first) first = res;
    if (res.status !== "ok") return {...res, candidates: all};
    revision = res.revision;
    for (const row of res.candidates || []) all.push(row);
    if (res.nextOffset == null) return {...res, chain: first.chain || res.chain, candidates: all};
    offset = res.nextOffset;
  }
}

export function renderCandidateInputs(candidatesBox, candidates, targetTitles, voteSelects) {
  candidatesBox.replaceChildren();
  const list = el("div", {className: "ctx-sim-list"});
  list.append(node("h3", "", uiText("Кандидаты · ") + candidates.length));
  for (const cand of candidates) {
    const row = el("div", {className: "ctx-sim-row", dataset: {bindingId: cand.bindingId}});
    const meta = el("div", {className: "ctx-badges"},
      node("strong", "", `${cand.title} · v${cand.version}`),
      node("span", "ctx-badge", cand.match === "always" ? contextMatches.always : contextMatches.when),
      node("span", "muted", `${uiText("Уровень")} ${cand.depth} · ${uiText("Порядок")} ${cand.order}`),
      cand.group ? node("span", "ctx-badge", `${uiText("Группа правил")}: ${cand.group}`) : null,
      node("span", "muted", buildTargetLabel(cand.scope, targetTitles)));
    row.append(meta);
    if (cand.match === "when") {
      row.append(node("p", "ctx-condition", cand.condition || ""));
      const vote = el("select", {name: "vote-" + cand.bindingId, dataset: {voteBinding: cand.bindingId}});
      for (const [val, label] of Object.entries(contextVoteLabels)) vote.append(option(val, label));
      vote.value = "yes";
      voteSelects.set(cand.bindingId, vote);
      row.append(el("div", {className: "ctx-votes"}, labelled(uiText("Оценка условия"), vote)));
    }
    list.append(row);
  }
  candidatesBox.append(list);
}

export function openContextSimulation(ctx, target, initialOp = "analyze") {
  if (editorDialogOpen()) return null;
  const form = node("form", "pref-form ctx-sim-form");
  const headerNote = el("p", {className: "pref-caution"},
    node("strong", "", uiText("Ручное моделирование")), " · ",
    uiText("Проверка текущего выбора без записи и без обращения к ИИ."));
  const opSelect = el("select", {name: "simOperation"});
  for (const op of CONTEXT_OPERATIONS) opSelect.append(option(op, contextOperations[op]));
  opSelect.value = CONTEXT_OPERATIONS.includes(initialOp) ? initialOp : "analyze";
  const purposeSelect = el("select", {name: "simPurpose"});
  for (const [k, label] of Object.entries(contextPurposes)) purposeSelect.append(option(k, label));

  const controlsRow = el("div", {className: "pref-filters"},
    labelled(uiText("Действие"), opSelect),
    labelled(uiText("Назначение"), purposeSelect));
  const chainBox = el("div", {className: "ctx-chain-wrap"});
  const candidatesBox = el("div", {className: "ctx-sim-candidates"});
  const outcomeBox = el("div", {className: "ctx-sim-outcome", role: "status"});
  const runBtn = button(uiText("Смоделировать выбор"), "button button-primary");
  const reloadBtn = button(uiText("Обновить кандидатов"), "button button-secondary");
  const closeBtn = button(uiText("Закрыть"), "button button-secondary", () => session.requestClose());
  runBtn.disabled = true;

  form.append(headerNote, controlsRow, chainBox, candidatesBox,
    el("div", {className: "work-tools"}, runBtn, reloadBtn, closeBtn), outcomeBox);
  form.addEventListener("submit", event => event.preventDefault());

  const session = openEditorDialog({
    title: uiText("Почему так?"),
    context: buildTargetLabel(target, ctx.targetTitles),
    content: form,
    size: "full",
    trigger: ctx.trigger,
    initialFocus: () => opSelect,
  });

  let activeRevision = null;
  let currentCandidates = [];
  const voteSelects = new Map();
  let candSeq = 0;
  let resolveSeq = 0;
  let canSimulate = false;
  let resolving = false;

  async function loadCandidates() {
    const ticket = ++candSeq;
    resolveSeq += 1;
    canSimulate = false;
    resolving = false;
    activeRevision = null;
    runBtn.disabled = true;
    voteSelects.clear();
    candidatesBox.replaceChildren(node("p", "muted", uiText("Загружаем кандидатов…")));
    outcomeBox.replaceChildren();
    try {
      const res = await fetchAllCandidates(ctx.request, {
        target, operation: opSelect.value, purpose: purposeSelect.value,
      });
      if (ticket !== candSeq || !form.isConnected) return;
      chainBox.replaceChildren(res.chain ? renderChain(res.chain, ctx.targetTitles) : "");
      if (res.status !== "ok") {
        activeRevision = res.revision || null;
        currentCandidates = [];
        candidatesBox.replaceChildren();
        renderSimulationOutcome(outcomeBox, res, new Map(), ctx.targetTitles);
        return;
      }
      activeRevision = res.revision;
      currentCandidates = res.candidates || [];
      renderCandidateInputs(candidatesBox, currentCandidates, ctx.targetTitles, voteSelects);
      canSimulate = true;
      runBtn.disabled = false;
    } catch (error) {
      if (ticket !== candSeq || !form.isConnected) return;
      canSimulate = false;
      candidatesBox.replaceChildren(notice(describeContextError(error)));
    }
  }

  async function runSimulation() {
    if (!canSimulate || !activeRevision || resolving) return;
    const myCand = candSeq;
    const myResolve = ++resolveSeq;
    resolving = true;
    runBtn.disabled = true;
    outcomeBox.replaceChildren(node("p", "muted", uiText("Сверяем…")));
    const votes = {};
    for (const [bid, sel] of voteSelects.entries()) votes[bid] = sel.value;
    const candMap = new Map(currentCandidates.map(c => [c.bindingId, c]));
    try {
      const res = await ctx.request("resolve", buildResolvePayload({
        target, operation: opSelect.value, purpose: purposeSelect.value, revision: activeRevision, votes,
      }));
      if (myResolve !== resolveSeq || myCand !== candSeq || !canSimulate || !form.isConnected) return;
      renderSimulationOutcome(outcomeBox, res, candMap, ctx.targetTitles);
    } catch (error) {
      if (myResolve !== resolveSeq || myCand !== candSeq || !canSimulate || !form.isConnected) return;
      if (error?.payload?.status) {
        renderSimulationOutcome(outcomeBox, error.payload, candMap, ctx.targetTitles);
      } else {
        outcomeBox.replaceChildren(notice(describeContextError(error)));
      }
    } finally {
      if (myResolve === resolveSeq && myCand === candSeq) {
        resolving = false;
        if (form.isConnected) runBtn.disabled = !canSimulate || !activeRevision;
      }
    }
  }

  opSelect.addEventListener("change", loadCandidates);
  purposeSelect.addEventListener("change", loadCandidates);
  reloadBtn.addEventListener("click", loadCandidates);
  runBtn.addEventListener("click", runSimulation);
  loadCandidates();
  return session;
}
