"""Change one task's active-plan membership without moving or copying its card."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core import plan_transaction, state_store, storage
from ..okr import api as okr
from ..work import api as work
from .edit_preview import active_board, board_version, check_token, impact, results, task_context
from .schedule import payload_hash

Row = dict[str, Any]


def _history(root: Path, identifier: str) -> list[Row]:
    present, entries = state_store.get_domain(root, "plan", identifier, "membershipHistory")
    if not present:
        return []
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise storage.ConflictError("Проверьте историю состава плана.")
    return entries


def _remove_direct(root: Path, entry: work.CardEntry, task_id: str, domains: Row) -> bytes:
    path, original, plan, header = entry
    ids, by_id, _, legacy = work.membership_lines(plan["body"], root=root, record=plan, card_path=path)
    if task_id not in ids:
        return original
    lines = plan["body"].splitlines(keepends=True)
    if task_id in by_id:
        work.remove_member_line(root, path, lines, by_id[task_id], legacy=legacy, newline=storage.header_newline(header))
    _, stored = state_store.get_domain(root, "plan", plan["id"], "members")
    ids.remove(task_id)
    domains["members"] = work.build_members_state(root, path, lines, ids, existing_state=stored)
    return header + "".join(lines).encode()


def _detach(service: okr.KeyResults, entry: work.CardEntry, proposal: Row, event: Row) -> list[work.FileChange]:
    root = service.root
    path, before, plan, _ = entry
    task_id, plan_id = proposal["taskId"], plan["id"]
    changes: list[work.FileChange] = []
    for result in proposal["links"]:
        _, files = service.prepare_task_link(result["id"], task_id, plan_id=plan_id,
                                             revision=result["revision"], present=False)
        changes.extend(files)
    domains: Row = {"membershipHistory": [*_history(root, plan_id), event]}
    after = _remove_direct(root, entry, task_id, domains)
    parents = work.parent_links(plan["body"], root=root, plan_id=plan_id)
    if task_id in parents or task_id in parents.values():
        domains["parents"] = {k: v for k, v in parents.items() if task_id not in (k, v)}
    if proposal["excludedReason"] is not None:
        domains["scopeHistory"] = [*work.scope_history(plan, root=root),
            {"kind": "task", "id": task_id, "title": proposal["title"], "reason": None,
             "updated": event["updated"], "actor": event["actor"]}]
    if proposal["metricPoints"]:
        domains["metricBindings"] = [
            {**b, "points": [p for p in b["points"] if p["taskId"] != task_id]}
            for b in okr.metric_bindings(root, plan_id)]
    state, old, updated = state_store.prepare_domains(root, "plan", plan_id, domains)
    if state_store.effective_revision(root, "plan", plan_id, plan["md_revision"], state_bytes=old) != plan["revision"]:
        raise storage.ConflictError("Изменилось состояние плана. Повторите предпросмотр.")
    if after != before:
        changes.extend([(path, before, after), (state, old, updated, path)])
    else:
        changes.append((state, old, updated))
    return changes


def _proposal(service: okr.KeyResults, board: Row, target: Row | None, task: Row, present: bool, actor: str) -> Row:
    root = service.root
    key = task["id"]
    plan = board["plan"]
    path, record = service.active_plan(plan["id"])
    direct = key in work.membership(record["body"], root=root, record=record, card_path=path)[0]
    links = [{"id": kr["id"], "revision": kr["revision"]} for kr in results(board).values()
             if key in kr["taskIds"] or key in kr["taskWeights"]]
    already = bool(target and any(r["id"] == key for r in target["items"]))
    reason = next((e["reason"] for e in plan.get("exclusions", []) if (e["kind"], e["id"]) == ("task", key)), None)
    points = [{"resultId": b["resultId"], "criterionId": b["criterionId"], "target": p["target"]}
              for b in board.get("metricBindings", []) for p in b["points"] if p["taskId"] == key]
    proposed = deepcopy(board)
    context = task_context(root, board, key)
    if present:
        changed = not direct
        if not any(r["id"] == key for r in board["items"]):
            proposed["items"].append(task)
    else:
        changed = bool(direct or links or reason or points or context["parentId"] or context["children"])
        if target and not (direct or links) and not already:
            raise ValueError("Работа не входит в исходный план. Выберите прямое добавление.")
        proposed["items"] = [r for r in proposed["items"] if r["id"] != key]
        for row in proposed["items"]:
            if row.get("parentId") == key:
                row.pop("parentId")
        for kr in results(proposed).values():
            if key in kr["taskIds"] or key in kr["taskWeights"]:
                okr.project_task_link(kr, key, present=False)
        proposed["plan"]["exclusions"] = [
            e for e in plan.get("exclusions", []) if (e["kind"], e["id"]) != ("task", key)]
    # A new direct inclusion never adds a KR edge. Preserve any target decisions.
    score = target["progress"]["value"] if target else None
    proposal = {"id": plan["id"], "taskId": key, "title": task["title"], "revision": plan["revision"],
                "targetPlanId": target["plan"]["id"] if target else None, "targetAlreadyPresent": already,
                "targetRevision": target["plan"]["revision"] if target else None,
                "targetBefore": score, "targetAfter": score, "direct": direct, "present": present,
                "changed": changed, "applied": False, "links": links, "excludedReason": reason, "metricPoints": points,
                **context, **impact(root, board, proposed, key)}
    proposal["token"] = payload_hash([actor, proposal, board_version(board), board_version(target) if target else None])
    return proposal


def _commit(service: okr.KeyResults, proposal: Row, actor: str) -> Row:
    plan_id, target_id, task_id = proposal["id"], proposal["targetPlanId"], proposal["taskId"]
    store = service.planning
    entry = store.find("plan", plan_id)
    task_path, _, task, _ = store.find("task", task_id)
    if entry[2]["revision"] != proposal["revision"] or task["revision"] != proposal["taskRevision"]:
        raise storage.ConflictError("Изменился план или работа. Повторите предпросмотр.")
    event = {k: proposal[k] for k in ("taskId", "present", "targetPlanId", "token", "parentId", "metricPoints")}
    event.update(revision=proposal["revision"], targetRevision=proposal["targetRevision"],
                 updated=datetime.now(timezone.utc).isoformat(), actor=actor,
                 resultIds=[r["id"] for r in proposal["links"]], childIds=[r["id"] for r in proposal["children"]])
    changes: list[work.FileChange] = []
    if not proposal["present"]:
        changes.extend(_detach(service, entry, proposal, event))
    if target_id or proposal["present"]:
        destination = store.find("plan", target_id) if target_id else entry
        expected = proposal["targetRevision"] if target_id else proposal["revision"]
        if destination[2]["revision"] != expected:
            raise storage.ConflictError("Изменился выбранный план. Повторите предпросмотр.")
        if not proposal["targetAlreadyPresent"]:
            added = {**event, "present": True, "sourcePlanId": plan_id} if target_id else event
            changes.extend(store.prepare_inclusion(
                destination, task_path, task, None, expected, None,
                extra_domains={"membershipHistory": [*_history(service.root, target_id or plan_id), added]},
            ))
    plan_transaction.publish(service.root, changes)
    return {**proposal, "applied": True, "revision": store.find("plan", plan_id)[2]["revision"],
            "targetRevision": store.find("plan", target_id)[2]["revision"] if target_id else None}


def change_membership(
    root: Path, plan_id: str, task_id: str, *, present: bool, revision: str,
    target_plan_id: str | None = None, target_revision: str | None = None, token: str | None = None,
    actor: str = "ai",
) -> Row:
    """Preview by default. A token binds a write to both plans and the exact affected links."""
    if type(present) is not bool or actor not in ("manual", "ai"):
        raise ValueError("Укажите добавление или снятие работы и автора правки.")
    if (target_plan_id is None) != (target_revision is None) or (present and target_plan_id is not None):
        raise ValueError("Для переноса укажите ID и ревизию целевого плана при снятии работы.")
    if target_plan_id is not None and (not target_plan_id or target_plan_id == plan_id):
        raise ValueError("Выберите другой активный план.")
    if not revision or (token is not None and not token):
        raise ValueError("Укажите прочитанную ревизию и для записи токен предпросмотра.")
    service = okr.KeyResults(root)
    root = service.root
    with storage.vault_lock(root, write=False) if token is None else storage.write_lock(root):
        board = active_board(service, plan_id)
        target = active_board(service, target_plan_id) if target_plan_id else None
        stale = revision != board["plan"]["revision"] or bool(target and target_revision != target["plan"]["revision"])
        if stale:
            # An exact retry is a read of a successful receipt. Never detach newly re-added work.
            expected = dict(taskId=task_id, present=present, targetPlanId=target_plan_id, actor=actor,
                            revision=revision, targetRevision=target_revision, token=token)
            history = _history(root, plan_id)
            if not token or not history or any(history[-1].get(k) != v for k, v in expected.items()):
                raise storage.ConflictError("План изменился. Обновите данные и повторите предпросмотр.")
        task = service.planning.task(task_id)
        proposal = _proposal(service, board, target, task, present, actor)
        if stale:
            if proposal["changed"] or (target and not proposal["targetAlreadyPresent"]):
                raise storage.ConflictError("План изменился. Обновите данные и повторите предпросмотр.")
            return {**proposal, "token": token, "applied": True, "replayed": True}
        if token is None:
            return proposal
        check_token(token, proposal)
        if not proposal["changed"]:
            return {**proposal, "applied": True}
        return _commit(service, proposal, actor)
