"""One reviewed transaction for moving a result, its calendar and metric bindings.

Tasks remain canonical. A direct inclusion in either plan is an independent choice.
The receipt survives even when the result no longer participates in the source tree.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, Mapping

from ..core import plan_transaction, state_store, storage
from ..okr import api as okr
from ..work import api as work
from .dependencies import Dependencies
from .edit_preview import active_board, board_version, check_token, results
from .gantt_outcomes import delivery_context
from .schedule import payload_hash

Row = dict[str, Any]


def _offer(goal: Row, result_id: str) -> dict[str, str | None]:
    """Suggest one equal share, explicitly previewing proportional changes in the destination."""
    existing = {r["id"]: r["weight"] for r in goal["results"]}
    locked = {r["id"] for r in goal["results"] if r.get("exclusion")}
    active = {k: Decimal(v) for k, v in existing.items() if k not in locked and v is not None}
    with localcontext() as ctx:
        ctx.prec = 600
        available = Decimal(1) - sum(Decimal(existing[k] or "0") for k in locked)
        total = sum(active.values(), Decimal(0))
        if total > available or available <= 0:
            raise ValueError("Проверьте распределение весов в целевой цели.")
        share = (available / (len(existing) - len(locked) + 1)).quantize(Decimal("1e-15"))
        if share <= 0:
            raise ValueError("Согласуйте положительную долю в целевой цели.")
        # Do not silently fill unassigned weights, or change a deliberate zero.
        positive = [key for key, weight in active.items() if weight > 0]
        if total + share > available:
            left = available - share
            for key in positive:
                value = ((available - share) * active[key] / total).quantize(Decimal("1e-18"))
                if key == positive[-1]:
                    value = left
                if value <= 0:
                    raise ValueError("Согласуйте точные веса в целевой цели.")
                existing[key] = okr.parse_number(value)
                left -= value
        existing[result_id] = okr.parse_number(share)
    return existing


def _links(root: Path, source: Row, target: Row, result: Row) -> Row:
    tasks = set(result["taskIds"])
    bindings = [r for r in source.get("metricBindings", []) if r["resultId"] == result["id"]]
    points = {p["taskId"] for r in bindings for p in r["points"]}
    existing_points = {p["taskId"] for r in target.get("metricBindings", []) for p in r["points"]}
    if points & existing_points or any(b["resultId"] == result["id"] for b in target.get("metricBindings", [])):
        raise storage.ConflictError("В новом плане уже назначена контрольная точка. Сначала сверьте привязки.")
    source_items = {r["id"]: r for r in source["items"]}
    target_items = {r["id"]: r for r in target["items"]}
    children = {k: r["parentId"] for k, r in source_items.items() if r.get("parentId") in tasks}
    members = tasks | points | children.keys()
    if any(key not in source_items or source_items[key].get("missing") for key in members):
        raise storage.ConflictError("Сначала восстановите отсутствующие работы.")
    if any(target_items.get(k, {}).get("parentId") not in (None, parent) for k, parent in children.items()):
        raise storage.ConflictError("Конфликт иерархии работ в целевом плане.")
    if any(task in children for row in results(target).values() for task in row["taskIds"]):
        raise storage.ConflictError("В целевом плане вложенная работа уже связана с КР.")
    if any(target_items.get(k, {}).get("parentId") for k in tasks):
        raise storage.ConflictError("Конфликт иерархии работ в целевом плане.")
    work.check_parents({**{k: row["parentId"] for k, row in target_items.items() if row.get("parentId")}, **children})
    store = okr.KeyResults(root)
    path, plan = store.active_plan(source["plan"]["id"])
    direct = work.membership(plan["body"], root=root, record=plan, card_path=path)[0]
    retained = set(direct) | {k for r in results(source).values() if r["id"] != result["id"] for k in r["taskIds"]}
    return {"taskIds": result["taskIds"], "children": children, "pointIds": sorted(points),
            "metricBindings": bindings, "alreadyPresent": sorted(members & target_items.keys()),
            "workTitles": {key: source_items[key]["title"] for key in sorted(members)},
            "dependencies": Dependencies(root).edges_for(members), "sourceRetained": sorted(members & retained),
            "sourceExcluded": [k for k in sorted(members) if source_items[k].get("exclusion")],
            "targetExcluded": [k for k in sorted(members) if target_items.get(k, {}).get("exclusion")]}


def _preview(root: Path, source: Row, target: Row, result_id: str, goal_id: str, event: Row) -> Row:
    result = results(source).get(result_id)
    goal = next((g for g in target["objectives"] if g["id"] == goal_id), None)
    if not result or not goal or goal["direction"] != result["direction"]:
        raise ValueError("Проверьте исходный КР, целевой план, направление и цель.")
    if (result_id in results(target) or goal.get("exclusion") or any(
            row["kind"] == "key_result" and row["id"] == result_id for row in target["plan"].get("exclusions", []))):
        raise ValueError("Выберите активную цель без этого КР.")
    origin = next(g for g in source["objectives"] if g["id"] == result["objectiveId"])
    after = deepcopy(source)
    updated = next(g for g in after["objectives"] if g["id"] == origin["id"])
    updated["results"] = [r for r in updated["results"] if r["id"] != result_id]
    updated["normalizeResultWeights"] = True
    okr.enrich_board(root, {**after["plan"], "items": after["items"]}, after)
    destination = deepcopy(target)
    target_goal = next(g for g in destination["objectives"] if g["id"] == goal_id)
    weights = _offer(goal, result_id)
    for row in target_goal["results"]:
        row["weight"] = weights[row["id"]]
    incoming = {**result, "weight": weights[result_id], "objectiveId": goal_id, "outcome": event}
    incoming.pop("exclusion", None)
    target_goal["results"].append(incoming)
    links = _links(root, source, target, result)
    destination.setdefault("metricBindings", []).extend(links["metricBindings"])
    destination["items"].extend({k: v for k, v in r.items() if k != "exclusion"} for r in source["items"]
                                if r["id"] in result["taskIds"] and r["id"] not in links["alreadyPresent"])
    okr.enrich_board(root, {**destination["plan"], "items": destination["items"]}, destination)
    summary = delivery_context(root, source["plan"]["id"], source["objectives"])["composition"][origin["id"]]
    return {"id": source["plan"]["id"], "targetPlanId": target["plan"]["id"], "resultId": result_id,
            "title": result["title"], "objectiveId": origin["id"], "targetObjectiveId": goal_id,
            "revision": source["plan"]["revision"], "targetRevision": target["plan"]["revision"],
            "before": origin["progress"]["value"], "after": updated["progress"]["value"],
            "targetBefore": goal["progress"]["value"], "targetAfter": target_goal["progress"]["value"],
            "suggestedWeight": weights[result_id], "from": okr.commitment(result.get("outcome") or {}),
            "to": okr.commitment(event), "originalCount": summary["originalCount"],
            "activeCount": sum(not r.get("exclusion") for r in updated["results"]),
            "originalWeights": {r["id"]: r["weight"] for r in origin["results"]},
            "weightsTitles": {r["id"]: r["title"] for r in target_goal["results"]},
            "weightsBefore": {r["id"]: r["weight"] for r in goal["results"]},
            "weightsAfter": weights, "applied": False, **links}


def _card_changes(service: okr.KeyResults, move: Row, stamp: str) -> list[work.FileChange]:
    goal_id, moved = move["targetObjectiveId"], move["resultId"]
    goal, old_goal = service.objective(goal_id), service.objective(move["objectiveId"])
    changes: list[work.FileChange] = []
    for identifier, value in move["weightsAfter"].items():
        if identifier != moved and move["weightsBefore"][identifier] == value:
            continue
        path, data, record, header = service.find(identifier)
        history = okr.link_history(service.root, identifier)
        weights = okr.read_weights(record, root=service.root)
        prior = weights.get(("objective", goal_id), (None, None))[1]
        weights[("objective", goal_id)] = (None, value)
        history.append({"updated": stamp, "kind": "objectiveWeight", "id": goal_id,
                        "previousWeight": prior, "weight": value})
        state, old, updated = state_store.prepare_domains(service.root, "key_result", identifier, {
            "weights": okr.weights_to_state(weights), "linksHistory": history,
        })
        if identifier == moved:
            new_header = storage.patch_header(header, record, {"objective_id": goal_id, "objective": goal["title"]})
            old_link = storage.markdown_link(record["objective"], service.root / old_goal["path"], path.parent)
            new_link = storage.markdown_link(goal["title"], service.root / goal["path"], path.parent)
            lines = record["body"].splitlines(keepends=True)
            for i, line in enumerate(lines):
                if line.rstrip("\r\n") in (old_link, "Цель плана — " + old_link):
                    lines[i] = line.replace(old_link, new_link)
                    break
            else:
                newline = storage.header_newline(header)
                lines.append(newline + "Цель плана — " + new_link + newline)
            saved = new_header + "".join(lines).encode()
            okr.parse_key_result(path, saved)
            changes.extend([(path, data, saved), (state, old, updated, path)])
        else:
            changes.append((state, old, updated))
    return changes


def _plan_changes(
    service: okr.KeyResults, board: Row, move: Row, receipt: Row, stream: list[Row], *, incoming: bool,
) -> list[work.FileChange]:
    root, plan_id = service.root, board["plan"]["id"]
    path, before, plan, header = service.planning.find("plan", plan_id)
    key = "result/" + move["resultId"]
    bindings = board.get("metricBindings", [])
    domains: Row = {"resultTransfers": [*okr.transfer_events(root, plan_id), receipt]}
    lines = plan["body"].splitlines(keepends=True)
    parents = work.parent_links(plan["body"], root=root, plan_id=plan_id)
    if incoming:
        okr.check_initiatives(root, plan, move["taskIds"])
        domains["metricBindings"] = [*bindings, *move["metricBindings"]]
        domains["outcomeHistory"] = {**okr.outcome_events(root, plan_id), key: stream}
        members, end = work.membership(plan["body"], root=root, record=plan, card_path=path)
        extra = (set(move["pointIds"]) | move["children"].keys()) - set(move["alreadyPresent"]) - set(move["taskIds"])
        if extra:
            paths = {}
            for task_id in sorted(extra):
                task_path, _, task, _ = service.planning.find("task", task_id)
                paths[task_id] = task_path.relative_to(root).as_posix()
                work.insert_task(lines, end, task, task_path, path, storage.header_newline(header))
            _, current = state_store.get_domain(root, "plan", plan_id, "members")
            domains["members"] = work.build_members_state(root, path, lines, [*members, *sorted(extra)],
                                                           existing_state=current, extra_paths=paths)
        if move["children"]:
            domains["parents"] = {**parents, **move["children"]}
            work.check_parents(domains["parents"])
    else:
        domains["metricBindings"] = [b for b in bindings if b["resultId"] != move["resultId"]]
        direct = work.membership(plan["body"], root=root, record=plan, card_path=path)[0]
        retained = set(direct) | {k for r in results(board).values() if r["id"] != move["resultId"] for k in r["taskIds"]}
        detached = set(move["taskIds"]) - retained
        if any(k in detached or p in detached for k, p in parents.items()):
            domains["parents"] = {k: p for k, p in parents.items() if k not in detached and p not in detached}
    state, old, updated = state_store.prepare_domains(root, "plan", plan_id, domains)
    if state_store.effective_revision(root, "plan", plan_id, plan["md_revision"], state_bytes=old) != board["plan"]["revision"]:
        raise storage.ConflictError("План изменился. Повторите предпросмотр.")
    after = header + "".join(lines).encode()
    return [(state, old, updated)] if before == after else [(path, before, after), (state, old, updated, path)]


def transfer_result(
    root: Path, plan_id: str, result_id: str, *, target_plan_id: str, target_objective_id: str,
    revision: str, target_revision: str, reason: str, sources: list[Row], actor: str = "ai",
    customer_decision: bool = False, due: str | None = None, due_month: str | None = None,
    due_quarter: str | None = None, date_basis: Mapping[str, Any] | None = None, token: str | None = None,
) -> Row:
    """Preview and bind one explicit scope decision to both live plans, all cards and the cited decision."""
    for value in (plan_id, result_id, target_plan_id, target_objective_id, reason):
        okr.require_line(value, "значение переноса")
    if plan_id == target_plan_id or type(customer_decision) is not bool or actor not in ("ai", "manual"):
        raise ValueError("Проверьте выбранные планы, решение и автора переноса.")
    for value in (revision, target_revision):
        okr.valid_revision(value)
    service = okr.KeyResults(root)
    root = service.root
    with storage.vault_lock(root, write=False) if token is None else storage.write_lock(root):
        refs = okr.decision_sources(root, sources, actor=actor, customer=customer_decision, transfer=True,
                                     target=due or due_month or due_quarter)
        source = active_board(service, plan_id)
        target = active_board(service, target_plan_id)
        request = payload_hash([plan_id, result_id, target_plan_id, target_objective_id, revision, target_revision,
                                reason, refs, actor, customer_decision, due, due_month, due_quarter,
                                *([dict(date_basis)] if isinstance(date_basis, Mapping) else [date_basis] if date_basis is not None else [])])
        records = okr.transfer_events(root, plan_id)
        if revision != source["plan"]["revision"] or target_revision != target["plan"]["revision"]:
            if (token and any(r["token"] == token and r["request"] == request for r in records)
                    and results(target).get(result_id, {}).get("objectiveId") == target_objective_id
                    and result_id not in results(source)):
                return {"id": plan_id, "resultId": result_id, "applied": True, "replayed": True,
                        "revision": source["plan"]["revision"], "targetRevision": target["plan"]["revision"]}
            raise storage.ConflictError("Изменился исходный или целевой план. Повторите предпросмотр.")
        stream = okr.outcome_events(root, plan_id).get("result/" + result_id, [])
        earlier = okr.outcome_events(root, target_plan_id).get("result/" + result_id, [])
        if stream[:len(earlier)] != earlier:
            raise storage.ConflictError("В целевом плане уже есть другая история срока этого КР.")
        before = stream[-1] if stream else {}
        if before.get("completed") or before.get("confirmedOnTime"):
            raise storage.ConflictError("Сначала сверьте подтверждённую сдачу КР.")
        event = okr.prepare_outcome(root, {
            "actor": actor, "reason": reason.strip(), "sources": sources, "mode": before.get("mode", "deadline"),
            "due": due, "dueQuarter": due_quarter, "completed": None, "confirmedOnTime": False,
            "start": before.get("start"), "changedOn": date.today().isoformat(),
            **({"dueMonth": due_month} if due_month is not None else {}),
            **({"customerApproved": True} if customer_decision else {}),
            **({"date_basis": date_basis} if date_basis is not None else {}),
        }, before)
        move = _preview(root, source, target, result_id, target_objective_id, event)
        move["token"] = payload_hash([request, move, board_version(source), board_version(target)])
        if token is None:
            return move
        check_token(token, move)
        receipt = {k: move[k] for k in ("resultId", "title", "objectiveId", "targetPlanId", "targetObjectiveId",
                                         "from", "to", "token", "originalWeights", "weightsBefore", "weightsAfter",
                                         "taskIds", "children", "metricBindings")}
        receipt.update(sourcePlanId=plan_id, customerDecision=customer_decision, request=request,
                       actor=actor, sources=refs, reason=reason, changedOn=event["changedOn"])
        changes = _card_changes(service, move, datetime.now(timezone.utc).isoformat())
        changes += _plan_changes(service, source, move, receipt, [], incoming=False)
        changes += _plan_changes(service, target, move, receipt, [*stream, event], incoming=True)
        for state in (source, target):
            if board_version(active_board(service, state["plan"]["id"])) != board_version(state):
                raise storage.ConflictError("Изменились карточки. Обновите предпросмотр.")
        plan_transaction.publish(root, changes)
        return {**move, "applied": True, "revision": service.active_plan(plan_id)[1]["revision"],
                "targetRevision": service.active_plan(target_plan_id)[1]["revision"]}
