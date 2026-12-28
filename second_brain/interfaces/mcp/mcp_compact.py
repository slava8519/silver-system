"""Compact MCP payload transformers to reduce response size and avoid tool-output spilling."""

from __future__ import annotations

from typing import Any, Mapping

from .mcp_compact_metrics import (
    compact_delivery_metric,
    compact_kr_v21_fields,
    compact_reading,
)
from .mcp_excerpts import (
    DEFAULT_TEXT_LEN as DEFAULT_TEXT_LEN, SEARCH_SNIPPET_LEN as SEARCH_SNIPPET_LEN,
    clip_text as clip_text, clip_search_snippet as clip_search_snippet,
    compact_search_hits as compact_search_hits, compact_source as compact_source,
    compact_sources as compact_sources,
)


_ATTRIBUTION = ("author", "manual", "protected", "provenance", "acceptedByOwner", "dateEvidence",
                "reportedOn", "reportedEvidence", "splitParts", "splitFrom", "splitKey")


def compact_entry_sources(entry: Mapping[str, Any], *, include_identity: bool = False) -> list[dict[str, Any]]:
    """Two excerpts on one line may be the expression and anchor of a single date."""
    return compact_sources(entry.get("sources", []), include_identity=include_identity,
                           preserve_indices=bool(entry.get("dateEvidence") or entry.get("reportedEvidence")))


def _compact_update_entry(entry: dict[str, Any] | None, *, text_len: int = 360) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return entry
    out = {}
    for key in ("field", "entryId", "date", "updated", "line", "path", "archiveId", *_ATTRIBUTION):
        if key in entry and entry[key] is not None:
            out[key] = entry[key]
    if entry.get("field") == "event":
        # Neither the time of writing nor an Inbox arrival is an event date.
        out["date"] = entry.get("date")
    if "end" in entry and entry["end"] is not None and entry["end"] != entry.get("line"):
        out["end"] = entry["end"]
    if "text" in entry:
        out["text"] = clip_text(entry["text"], text_len)
    if entry.get("sources"):
        out["sources"] = compact_entry_sources(entry)
    return out


def compact_project_updates(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Compact project_updates(read) while preserving top-level card revision and counts."""
    out = {k: v for k, v in payload.items() if k not in ("brief", "desk", "events")}
    out["brief"] = _compact_update_entry(payload.get("brief"), text_len=480)
    if "desk" in payload:
        out["desk"] = [_compact_update_entry(row, text_len=320) for row in payload["desk"]]
    out["events"] = [_compact_update_entry(row, text_len=320) for row in payload.get("events", ())]
    return out


def _period_event(event: Mapping[str, Any], text_len: int = 300) -> dict[str, Any]:
    fields = ("factId", "recordId", "recordType", "recordTitle", "path", "line", "entryId", "archiveId", *_ATTRIBUTION)
    row = {k: event[k] for k in fields if event.get(k) is not None}
    row["date"] = event.get("date")
    row["text"] = clip_text(event.get("text"), text_len)
    if event.get("sources"):
        row["sources"] = compact_entry_sources(event, include_identity=True)
    return row


def _project_effects(event: Mapping[str, Any], text_len: int) -> list[dict[str, Any]]:
    return [
        {**_period_event(effect, text_len), "directionId": effect["directionId"], "directionTitle": effect["directionTitle"]}
        for effect in event["effects"]
    ]


def compact_period_events(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Eliminate duplicate items/groups in period_events and shrink per-event source quotes."""
    groups = []
    for grp in payload.get("groups", ()):
        c_events = []
        for event in grp.get("events", ()):
            row = _period_event(event)
            if event.get("effects"):
                row["effects"] = _project_effects(event, 300)
            c_events.append(row)
        c_desk = []
        for dk in grp.get("desk", ()):
            row = {
                k: dk[k]
                for k in ("entryId", "date", "path", "line", *_ATTRIBUTION)
                if k in dk and dk[k] is not None
            }
            row["text"] = clip_text(dk.get("text"), 260)
            if dk.get("sources"):
                row["sources"] = compact_entry_sources(dk, include_identity=True)
            c_desk.append(row)
        entry = {
            "directionId": grp.get("directionId"),
            "directionTitle": grp.get("directionTitle"),
            "events": c_events,
        }
        if c_desk:
            entry["desk"] = c_desk
        groups.append(entry)
    return {**{k: v for k, v in payload.items() if k not in ("groups", "items")}, "groups": groups}


def compact_review_packet(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Compact person_review_packet by shrinking source quotes and long texts."""
    out = dict(payload)
    out["facts"] = [
        {**f, "text": clip_text(f.get("text"), 280)}
        for f in payload.get("facts", ())
    ]
    out["undatedFacts"] = [
        {**f, "text": clip_text(f.get("text"), 280)}
        for f in payload.get("undatedFacts", ())
    ]
    projects = []
    for proj in payload.get("projects", ()):
        p = {k: v for k, v in proj.items() if v is not None and k != "matchedEvents"}
        if "title" in p:
            p["title"] = clip_text(p["title"], 120)
        if "matchedEvents" in proj:
            p["matchedEvents"] = [
                {**ev, "text": clip_text(ev.get("text"), 180), "sources": compact_entry_sources(ev, include_identity=True)}
                for ev in proj["matchedEvents"]
            ]
        projects.append(p)
    out["projects"] = projects
    tasks = []
    for task in payload.get("tasks", ()):
        t = {k: v for k, v in task.items() if v is not None and k != "keyResults"}
        if "title" in t:
            t["title"] = clip_text(t["title"], 120)
        if task.get("keyResults"):
            t["keyResults"] = [
                {"id": kr["id"], "title": clip_text(kr.get("title"), 90)}
                for kr in task["keyResults"]
            ]
        tasks.append(t)
    out["tasks"] = tasks
    dir_events = []
    for ev in payload.get("directionEvents", ()):
        row = {k: v for k, v in ev.items() if k != "sources" and v is not None}
        row["text"] = clip_text(ev.get("text"), 240)
        if ev.get("sources"):
            row["sources"] = compact_entry_sources(ev, include_identity=True)
        dir_events.append(row)
    out["directionEvents"] = dir_events
    return out


def compact_unpackaged_activity(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Compact unpackaged_activity by shrinking per-item source quotes and text."""
    out = dict(payload)
    items = []
    for item in payload.get("items", ()):
        row = {k: v for k, v in item.items() if k != "sources" and v is not None}
        row["text"] = clip_text(item.get("text"), 220)
        if item.get("sources"):
            row["sources"] = compact_entry_sources(item)
        if item.get("effects"):
            row["effects"] = _project_effects(item, 220)
        items.append(row)
    out["items"] = items
    out["openDesk"] = [
        {k: (clip_text(v, 200) if k == "text" else v) for k, v in dk.items() if v is not None}
        for dk in payload.get("openDesk", ())
    ]
    return out


def compact_work_suggestions(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Compact work_suggestions while keeping actionable IDs and revisions for direct follow-up."""
    out = dict(payload)
    p_cands = []
    for cand in payload.get("projectCandidates", ()):
        row = {k: v for k, v in cand.items() if v is not None and k != "evidence"}
        if "evidence" in cand:
            row["evidence"] = [
                {
                    k: (clip_text(ev[k], 160) if k == "text" else ev[k])
                    for k in ("field", "entryId", "date", "text", "path", "line")
                    if k in ev and ev[k] is not None
                }
                for ev in cand["evidence"][:2]
            ]
        p_cands.append(row)
    out["projectCandidates"] = p_cands
    o_cands = []
    for cand in payload.get("okrCandidates", ()):
        row = {
            k: v
            for k, v in cand.items()
            if v is not None and k not in ("objectiveTitle", "planTitle")
        }
        for fld, lim in (("text", 180), ("suggestedTaskTitle", 120), ("taskTitle", 120), ("krTitle", 110), ("reason", 140)):
            if fld in row:
                row[fld] = clip_text(row[fld], lim)
        o_cands.append(row)
    out["okrCandidates"] = o_cands
    return out


def compact_offplan_gantt(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Compact offplan_gantt by stripping heavy nested fields while preserving timeline & IDs."""
    out = dict(payload)
    projects = []
    for proj in payload.get("projects", ()):
        row = {
            k: proj[k]
            for k in (
                "id", "title", "path", "direction", "directionTitle", "status",
                "projectStart", "due", "start", "end", "taskCount", "completedTaskCount", "resolution",
            )
            if k in proj and proj[k] is not None
        }
        if proj.get("brief"):
            row["brief"] = clip_text(proj["brief"], 160)
        if "tasks" in proj:
            row["tasks"] = [
                {
                    tk: (clip_text(t[tk], 110) if tk == "title" else t[tk])
                    for tk in ("id", "title", "path", "kind", "start", "due", "forecast", "completed", "status", "resolution")
                    if tk in t and t[tk] is not None
                }
                for t in proj["tasks"]
            ]
        projects.append(row)
    out["projects"] = projects
    for key in ("standaloneTasks", "items"):
        out[key] = [_compact_task_row(item) for item in payload.get(key, ())]
    out["standaloneResults"] = [
        {
            k: (clip_text(kr[k], 90) if k == "title" else kr[k])
            for k in ("id", "title", "direction", "projectIds", "taskIds", "missingTaskCount", "start", "end", "progress")
            if k in kr and kr[k] is not None
        }
        for kr in payload.get("standaloneResults", ())
    ]
    if "activeKeyResults" in payload:
        out["activeKeyResults"] = [
            {
                k: (clip_text(kr[k], 90) if k == "title" else kr[k])
                for k in ("id", "title", "planId", "objectiveId", "direction")
                if k in kr and kr[k] is not None
            }
            for kr in payload["activeKeyResults"]
        ]
    return out


def _compact_progress(prog: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(prog, dict):
        return prog
    out = {
        k: prog[k]
        for k in ("value", "status", "hasEstimates", "weighted", "coveredWeight", "excludedCount",
                  "cancelledCount", "readinessBasis", "awaitingAcceptance", "closedMonths",
                  "childValue", "childHasEstimates")
        if k in prog and prog[k] is not None
    }
    if "missingWeights" in prog:
        out["missingWeightCount"] = len(prog["missingWeights"])
    if "missingValues" in prog:
        out["missingValueCount"] = len(prog["missingValues"])
    return out


def _compact_measurement(meas: dict[str, Any] | None) -> dict[str, Any] | None:
    return meas if not isinstance(meas, dict) else compact_reading(meas)


def _compact_criterion(crit: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(crit, dict):
        return crit
    out = {
        k: crit[k]
        for k in ("id", "title", "shortLabel", "kind", "primary", "unit", "operator", "target",
                  "weight", "period", "mode", "ratio", "proportional", "monthlyTargets",
                  "status", "window", "met", "resolution")
        if k in crit and crit[k] is not None
    }
    if crit.get("baseline") is not None:
        out["baseline"] = _compact_measurement(crit["baseline"])
    cur = crit.get("current") or crit.get("measurement")
    if isinstance(cur, dict):
        out["current"] = _compact_measurement(cur)
    return out


def _compact_task_row(row: Mapping[str, Any]) -> dict[str, Any]:
    out = {
        k: row[k]
        for k in (
            "id", "title", "path", "project", "direction",
            "missing", "status", "start", "baseline", "due", "forecast", "completed", "exclusion", "resolution",
            "parentId", "snapshotLine",
        )
        if k in row and row[k] is not None
    }
    if row.get("kind") and row["kind"] != "task":
        out["kind"] = row["kind"]
    if isinstance(row.get("title"), str):
        out["title"] = clip_text(row["title"], 120)
    rd = row.get("readiness")
    if isinstance(rd, dict):
        out["readiness"] = {
            k: rd[k]
            for k in ("value", "kind", "date", "resolution")
            if k in rd and rd[k] is not None
        }
    return out


def compact_okr_board(board: Mapping[str, Any]) -> dict[str, Any]:
    """Compact full okr_read(board) (often 160-210 KB raw) into a dense ~12-18 KB tree."""
    plan = board.get("plan") or {}
    compact_plan = {
        k: plan[k]
        for k in ("id", "title", "path", "status", "period", "start", "end", "historical", "closedAt")
        if k in plan and plan[k] is not None
    }
    objectives = []
    for goal in board.get("objectives", ()):
        results = []
        for res in goal.get("results", ()):
            r_out = {
                k: res[k]
                for k in ("id", "title", "path", "unit", "target", "exclusion", "status", "assessment")
                if k in res and res[k] is not None
            }
            r_out.update(compact_kr_v21_fields(res))
            if res.get("measurement") is not None:
                r_out["measurement"] = _compact_measurement(res["measurement"])
            if res.get("progress") is not None:
                r_out["progress"] = _compact_progress(res["progress"])
            if res.get("criteria"):
                r_out["criteria"] = [_compact_criterion(c) for c in res["criteria"]]
            if res.get("contextProjects"):
                r_out["contextProjects"] = [
                    {k: p[k] for k in ("id", "title") if k in p}
                    for p in res["contextProjects"]
                ]
            if "taskIds" in res:
                r_out["taskIds"] = res["taskIds"]
                r_out["tasksTotal"] = len(res["taskIds"])
            results.append(r_out)
        g_out = {
            k: goal[k]
            for k in ("id", "title", "direction", "directionTitle", "path", "status", "exclusion")
            if k in goal and goal[k] is not None
        }
        if goal.get("progress") is not None:
            g_out["progress"] = _compact_progress(goal["progress"])
        if goal.get("metrics"):
            g_out["metrics"] = [compact_delivery_metric(m) for m in goal["metrics"]]
        g_out["results"] = results
        objectives.append(g_out)
    out = {
        "plan": compact_plan,
        "historical": board.get("historical"),
        "hierarchyRecorded": board.get("hierarchyRecorded"),
        "compact": True,
        "objectives": objectives,
        "items": [_compact_task_row(item) for item in board.get("items", ())],
        "gaps": board.get("gaps"),
    }
    if board.get("progress") is not None:
        out["progress"] = _compact_progress(board["progress"])
    return out


def compact_okr_show(record: Mapping[str, Any]) -> dict[str, Any]:
    """Compact okr_read(show) without section while keeping full revision, tasks, criteria, and recent history."""
    out = {
        k: v
        for k, v in record.items()
        if k not in ("measurement", "criteria", "history", "contextProjects", "tasks")
    }
    if record.get("measurement") is not None:
        out["measurement"] = _compact_measurement(record["measurement"])
    if "criteria" in record:
        out["criteria"] = [_compact_criterion(c) for c in record["criteria"]]
    if "contextProjects" in record:
        out["contextProjects"] = [
            {k: p[k] for k in ("id", "title", "path") if k in p}
            for p in record["contextProjects"]
        ]
    if "tasks" in record:
        out["tasks"] = [
            {k: t[k] for k in ("id", "title", "path", "project", "missing") if k in t}
            for t in record["tasks"]
        ]
    if "history" in record:
        hist = record["history"]
        out["historyTotal"] = len(hist)
        out["history"] = [_compact_measurement(h) for h in hist[-5:]]
    return out


def compact_objective_show(obj: Mapping[str, Any]) -> dict[str, Any]:
    """Compact okr_read(show) when an Objective ID is passed."""
    results = []
    for res in obj.get("keyResults", ()):
        r_out = {
            k: res[k]
            for k in ("id", "title", "path", "krKind", "unit", "target", "weight", "tasksTotal", "taskIds", "assessment")
            if k in res and res[k] is not None
        }
        if res.get("measurement") is not None:
            r_out["measurement"] = _compact_measurement(res["measurement"])
        if res.get("criteria"):
            r_out["criteria"] = [_compact_criterion(c) for c in res["criteria"]]
        results.append(r_out)
    return {
        "kind": "objective",
        "id": obj["id"],
        "title": obj["title"],
        "direction": obj.get("direction"),
        "directionTitle": obj.get("directionTitle"),
        "planId": obj.get("planId"),
        "path": obj.get("path"),
        "revision": obj.get("revision"),
        "keyResults": results,
        "keyResultsTotal": obj.get("keyResultsTotal", len(results)),
    }


def compact_plan_view(view: Mapping[str, Any]) -> dict[str, Any]:
    """Compact plan_read(view) (often >200 KB raw) by omitting giant nested feeds and duplicate tree."""
    out = {
        k: view[k]
        for k in ("id", "title", "path", "status", "period", "start", "end", "historical", "closedAt", "hierarchyRecorded")
        if k in view and view[k] is not None
    }
    out["compact"] = True
    if view.get("progress") is not None:
        out["progress"] = _compact_progress(view["progress"])
    if view.get("includedProjects"):
        out["includedProjects"] = [
            {k: p[k] for k in ("id", "title", "path") if k in p}
            for p in view["includedProjects"]
        ]
    if view.get("objectives") is not None:
        out["objectives"] = view["objectives"]
    if "items" in view:
        out["items"] = [_compact_task_row(item) for item in view["items"]]
    if "gaps" in view:
        out["gaps"] = view["gaps"]
    return out


def compact_project_gantt(view: Mapping[str, Any]) -> dict[str, Any]:
    """Compact plan_read(project_gantt) by shrinking project brief/events and task feeds."""
    out = {k: v for k, v in view.items() if k not in ("project", "items")}
    proj = view.get("project")
    if isinstance(proj, dict):
        p_out = {k: v for k, v in proj.items() if k not in ("projectUpdates", "brief", "desk", "events")}
        if isinstance(proj.get("projectUpdates"), dict):
            p_out["projectUpdates"] = compact_project_updates(proj["projectUpdates"])
        if "brief" in proj:
            p_out["brief"] = _compact_update_entry(proj["brief"], text_len=360) if isinstance(proj["brief"], dict) else clip_text(proj["brief"], 360)
        if "events" in proj and isinstance(proj["events"], list):
            p_out["events"] = [_compact_update_entry(e, text_len=280) for e in proj["events"][:5]]
        out["project"] = p_out
    if "items" in view:
        out["items"] = [_compact_task_row(item) for item in view["items"]]
    return out


def _compact_org_lead(lead: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(lead, dict):
        return lead
    out = {k: lead[k] for k in ("id", "name", "role", "missing") if k in lead and lead[k] is not None}
    if "name" in out:
        out["name"] = clip_text(out["name"], 90)
    if "role" in out:
        out["role"] = clip_text(out["role"], 70)
    return out


def _compact_org_tree_node(node: Mapping[str, Any]) -> dict[str, Any]:
    out = {
        k: node[k]
        for k in ("id", "name", "groupKind", "status", "memberCount", "totalSubtreeCount", "childCount", "truncatedChildren")
        if k in node and node[k] is not None
    }
    if node.get("summary"):
        out["summary"] = clip_text(node["summary"], 140)
    if node.get("leads"):
        out["leads"] = [_compact_org_lead(lead) for lead in node["leads"]]
    if "members" in node:
        out["members"] = [
            {
                k: (clip_text(m[k], 80) if k in ("name", "role", "focus") else m[k])
                for k in ("id", "name", "role", "focus", "status")
                if k in m and m[k] is not None
            }
            for m in node["members"]
        ]
    if node.get("children"):
        out["children"] = [_compact_org_tree_node(child) for child in node["children"]]
    return out


def compact_org_tree(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Compact org_tree by keeping counts, leads, clipped summaries, and nested tree structure."""
    return {
        "roots": [_compact_org_tree_node(root) for root in payload.get("roots", ())],
        "totalUnits": payload.get("totalUnits", 0),
        "totalPeople": payload.get("totalPeople", 0),
        "unassignedCount": payload.get("unassignedCount", 0),
    }


def compact_org_chain(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Compact org_chain by preserving IDs, paths, escalation links, and concise roles."""
    out = {"entityType": payload.get("entityType")}
    if payload.get("entityType") == "person":
        p = payload.get("person") or {}
        out["person"] = {
            k: (clip_text(p[k], 100) if k in ("name", "role", "focus") else p[k])
            for k in ("id", "name", "path", "role", "focus", "status", "placement")
            if k in p and p[k] is not None
        }
        if payload.get("manager") is not None:
            m = payload["manager"]
            out["manager"] = {
                k: m[k] for k in ("id", "name", "role", "path", "via", "viaTeamName", "missing")
                if k in m and m[k] is not None
            }
        if payload.get("explicitManager") is not None:
            em = payload["explicitManager"]
            out["explicitManager"] = {
                k: em[k] for k in ("id", "name", "role", "path", "missing")
                if k in em and em[k] is not None
            }
        out["orgPath"] = [
            {
                "id": n["id"],
                "name": clip_text(n["name"], 90),
                **({"groupKind": n["groupKind"]} if n.get("groupKind") else {}),
                "leads": [_compact_org_lead(l) for l in n.get("leads", ())],
            }
            for n in payload.get("orgPath", ())
        ]
        out["units"] = [
            {
                k: u[k] for k in ("id", "name", "groupKind", "isLead", "isMember", "orgPath")
                if k in u and u[k] is not None
            }
            for u in payload.get("units", ())
        ]
        out["escalationChain"] = [
            {
                k: e[k] for k in ("id", "name", "role", "via", "viaTeamName", "missing")
                if k in e and e[k] is not None
            }
            for e in payload.get("escalationChain", ())
        ]
        out["directReports"] = [
            {
                k: (clip_text(r[k], 90) if k in ("name", "role") else r[k])
                for k in ("id", "name", "role", "via")
                if k in r and r[k] is not None
            }
            for r in payload.get("directReports", ())
        ]
        if payload.get("ledUnits"):
            out["ledUnits"] = [
                {
                    "id": u["id"],
                    "name": clip_text(u["name"], 90),
                    "memberCount": u.get("memberCount", 0),
                    "totalSubtreeCount": u.get("totalSubtreeCount", 0),
                    "childUnits": [
                        {"id": c["id"], "name": clip_text(c["name"], 90), "memberCount": c.get("memberCount", 0)}
                        for c in u.get("childUnits", ())
                    ],
                }
                for u in payload["ledUnits"]
            ]
        if "peers" in payload:
            out["peers"] = [
                {k: r[k] for k in ("id", "name", "role") if k in r and r[k] is not None}
                for r in payload["peers"]
            ]
        return out

    # entityType == "team"
    t = payload.get("team") or {}
    out["team"] = {
        k: (clip_text(t[k], 140) if k == "summary" else t[k])
        for k in ("id", "name", "path", "groupKind", "status", "summary")
        if k in t and t[k] is not None
    }
    if payload.get("parent") is not None:
        out["parent"] = payload["parent"]
    out["leads"] = [_compact_org_lead(l) for l in payload.get("leads", ())]
    out["orgPath"] = [
        {
            "id": n["id"],
            "name": clip_text(n["name"], 90),
            **({"groupKind": n["groupKind"]} if n.get("groupKind") else {}),
            "leads": [_compact_org_lead(l) for l in n.get("leads", ())],
        }
        for n in payload.get("orgPath", ())
    ]
    out["escalationChain"] = [
        {k: e[k] for k in ("id", "name", "role", "viaTeamName", "missing") if k in e and e[k] is not None}
        for e in payload.get("escalationChain", ())
    ]
    out["childUnits"] = [
        {
            "id": c["id"],
            "name": clip_text(c["name"], 90),
            **({"groupKind": c["groupKind"]} if c.get("groupKind") else {}),
            "leads": [_compact_org_lead(l) for l in c.get("leads", ())],
            "memberCount": c.get("memberCount", 0),
            "totalSubtreeCount": c.get("totalSubtreeCount", 0),
        }
        for c in payload.get("childUnits", ())
    ]
    out["memberCount"] = payload.get("memberCount", 0)
    out["totalSubtreeCount"] = payload.get("totalSubtreeCount", 0)
    if "peers" in payload:
        out["peers"] = [
            {"id": s["id"], "name": clip_text(s["name"], 90), "leads": [_compact_org_lead(l) for l in s.get("leads", ())]}
            for s in payload["peers"]
        ]
    return out
